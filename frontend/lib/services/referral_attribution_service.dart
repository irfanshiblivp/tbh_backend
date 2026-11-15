import 'dart:io' show Platform;
import 'package:flutter/foundation.dart' show kIsWeb, debugPrint;
import 'package:flutter/services.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:play_install_referrer/play_install_referrer.dart';
import 'api_service.dart';

/// Privacy-friendly, secure attribution service for The Baron Club.
/// Handles Google Play Install Referrer (Android) and TestFlight/App Store clipboard handoff (iOS).
class ReferralAttributionService {
  static const String _keyProcessed = 'install_attribution_processed';
  static const String _keyPendingCode = 'pending_referral_code';
  static const String _keyAttributedCode = 'attributed_referral_code';
  static const String _keyIsLocked = 'is_referral_locked';
  static const String _keySource = 'referral_attribution_source';

  static Future<void>? _initFuture;

  /// Starts or returns the initialization future, ensuring it runs once.
  static Future<void> ensureInitialized(ApiService api) {
    _initFuture ??= _runInit(api);
    return _initFuture!;
  }

  /// Fire-and-forget background initialization for startup.
  static void initialize(ApiService api) {
    ensureInitialized(api);
  }

  /// Runs once on first app launch after installation.
  /// Strictly non-blocking: never crashes or delays app startup.
  static Future<void> _runInit(ApiService api) async {
    if (kIsWeb) return;

    try {
      final prefs = await SharedPreferences.getInstance();

      // Check if install attribution was already processed
      final alreadyProcessed = prefs.getBool(_keyProcessed) ?? false;
      if (alreadyProcessed) {
        return;
      }

      String? extractedCode;
      String source = 'unknown';

      // 1. Android: Google Play Install Referrer
      if (Platform.isAndroid) {
        try {
          final ReferrerDetails details = await PlayInstallReferrer.installReferrer;
          final rawReferrer = details.installReferrer;
          if (rawReferrer != null && rawReferrer.isNotEmpty) {
            extractedCode = _parseReferralCode(rawReferrer);
            source = 'android_play_store';
          }
        } catch (e) {
          debugPrint("PlayInstallReferrer error (non-fatal): $e");
        }
      }

      // 2. iOS: TestFlight / App Store Deferred Landing Page Clipboard Handoff
      else if (Platform.isIOS) {
        try {
          final clipData = await Clipboard.getData(Clipboard.kTextPlain);
          final text = clipData?.text?.trim();
          if (text != null && text.isNotEmpty) {
            final parsed = _parseReferralCode(text);
            if (parsed != null) {
              extractedCode = parsed;
              source = 'ios_deferred_invite';
            }
          }
        } catch (e) {
          debugPrint("iOS deferred clipboard check error (non-fatal): $e");
        }
      }

      // If a code candidate was found, save pending attribution immediately so signup never races
      if (extractedCode != null && extractedCode.isNotEmpty) {
        await prefs.setString(_keyPendingCode, extractedCode);
        await prefs.setString(_keyAttributedCode, extractedCode);
        await prefs.setBool(_keyIsLocked, true);
        await prefs.setString(_keySource, source);

        try {
          final validation = await api.checkReferralCode(extractedCode);
          if (validation != null && validation['valid'] == true) {
            final validCode = validation['referral_code']?.toString() ?? extractedCode;
            await prefs.setString(_keyPendingCode, validCode);
            await prefs.setString(_keyAttributedCode, validCode);
            await prefs.setBool(_keyIsLocked, true);
            await prefs.setBool(_keyProcessed, true);
            debugPrint("Successfully attributed install referral code: $validCode via $source");
            return;
          } else if (validation != null && validation['valid'] == false) {
            // Server actively reported code is invalid: clear pending candidate
            await prefs.remove(_keyPendingCode);
            await prefs.remove(_keyAttributedCode);
            await prefs.setBool(_keyIsLocked, false);
            await prefs.setBool(_keyProcessed, true);
          } else {
            // Network error, offline, or timeout (validation is null): keep candidate intact for retry
            debugPrint("Network issue during install referral validation (candidate preserved)");
            return;
          }
        } catch (netErr) {
          // Network issue during validation: keep candidate intact so signup/refreshData can retry
          debugPrint("Network error validating install referral code (candidate preserved): $netErr");
          return;
        }
      } else {
        // Direct / Organic install: no referral found
        await prefs.setBool(_keyProcessed, true);
      }
    } catch (e) {
      debugPrint("ReferralAttributionService initialize error: $e");
    }
  }

  /// Parses and normalizes various URL formats and text to extract clean referral code:
  /// Handles complete URLs: https://thebaronclub.com/invite/IRFAN123,
  /// platform links: /invite/android/IRFAN123, /invite/ios/IRFAN123,
  /// query strings: referral_code=IRFAN123, ref=IRFAN123,
  /// and direct clean codes: IRFAN123, TBC123456.
  /// Rejects arbitrary text or invalid strings.
  static String? extractReferralCode(String raw) {
    if (raw.isEmpty) return null;
    try {
      final decoded = Uri.decodeComponent(raw).trim();

      // 1. Direct regex match for Baron Club invite URLs (e.g. https://thebaronclub.com/invite/CODE or /invite/android/CODE)
      final inviteUrlPattern = RegExp(
        r'(?:https?:\/\/[^\s\/]+)?\/invite\/(?:android\/|ios\/)?([a-zA-Z0-9\-_]+)',
        caseSensitive: false,
      );
      final urlMatch = inviteUrlPattern.firstMatch(decoded);
      if (urlMatch != null) {
        final candidate = urlMatch.group(1);
        if (candidate != null && _isValidCodeFormat(candidate)) {
          return candidate.toUpperCase();
        }
      }

      // 2. Query parameter formats (e.g. from Google Play Store referrer string: "referral_code=CODE")
      if (decoded.contains('=')) {
        final pairs = decoded.split('&');
        for (var pair in pairs) {
          final kv = pair.split('=');
          if (kv.length >= 2) {
            final key = kv[0].trim().toLowerCase();
            final val = kv[1].trim();
            if (['referral_code', 'referral', 'ref', 'code', 'utm_content'].contains(key)) {
              if (_isValidCodeFormat(val)) {
                return val.toUpperCase();
              }
            }
          }
        }
      }

      // 3. Direct clean code (alphanumeric, 3-20 characters, e.g. "IRFAN123", "TBC100234")
      // Ensure it does not contain whitespace, slashes, or special symbols
      if (!decoded.contains(' ') && !decoded.contains('/') && !decoded.contains('\\')) {
        final clean = decoded.replaceAll(RegExp(r'[^a-zA-Z0-9\-_]'), '');
        if (_isValidCodeFormat(clean)) {
          return clean.toUpperCase();
        }
      }
    } catch (_) {}
    return null;
  }

  static String? _parseReferralCode(String raw) => extractReferralCode(raw);

  static bool _isValidCodeFormat(String code) {
    if (code.isEmpty || code.length < 3 || code.length > 30) return false;
    // Exclude common analytics default values
    final lower = code.toLowerCase();
    if (lower == 'organic' || lower == 'not_set' || lower == 'google-play' || lower == 'direct') {
      return false;
    }
    return true;
  }

  /// Retrieves the pending referral code if user installed via an invite link
  static Future<String?> getPendingReferralCode() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(_keyPendingCode);
  }

  /// Retrieves the permanent attributed referral code from install referral link
  static Future<String?> getAttributedReferralCode() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(_keyAttributedCode) ?? prefs.getString(_keyPendingCode);
  }

  /// Checks if the current user's referral field is locked due to invite link attribution
  static Future<bool> isReferralLocked() async {
    final prefs = await SharedPreferences.getInstance();
    final attributed = prefs.getString(_keyAttributedCode);
    if (attributed != null && attributed.isNotEmpty) {
      return true;
    }
    return prefs.getBool(_keyIsLocked) ?? false;
  }

  /// Marks the pending referral code as resolved after successful registration
  static Future<void> markPendingResolved() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_keyPendingCode);
    // Note: _keyAttributedCode and _keyIsLocked remain permanently preserved for this install
  }
}

