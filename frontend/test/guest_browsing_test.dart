import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:frontend/providers/app_state.dart';
import 'package:frontend/screens/transactions_screen.dart';
import 'package:frontend/screens/profile_screen.dart';
import 'package:frontend/screens/home_screen.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  Widget wrapWithAppState(Widget child, AppState state) {
    return ChangeNotifierProvider<AppState>.value(
      value: state,
      child: MaterialApp(home: child),
    );
  }

  testWidgets('HomeScreen displays GUEST and Sign In / Register prompt when logged out', (tester) async {
    final state = AppState();
    await tester.pumpWidget(wrapWithAppState(const HomeScreen(), state));
    await tester.pump();

    expect(find.text('GUEST'), findsOneWidget);
    expect(find.text('Not a member yet? Sign In / Register'), findsOneWidget);
  });

  testWidgets('TransactionsScreen displays guest sign-in prompt when logged out', (tester) async {
    final state = AppState();
    await tester.pumpWidget(wrapWithAppState(const TransactionsScreen(), state));
    await tester.pump();

    expect(find.text('Sign In to View Transactions'), findsOneWidget);
    expect(find.text('SIGN IN / REGISTER'), findsOneWidget);
    expect(find.text('No Transactions Yet'), findsNothing);
  });

  testWidgets('ProfileScreen displays guest view and hides account-only options when logged out', (tester) async {
    final state = AppState();
    await tester.pumpWidget(wrapWithAppState(const ProfileScreen(), state));
    await tester.pump();

    expect(find.text('GUEST'), findsOneWidget);
    expect(find.text('Not a member yet? Sign In / Register'), findsOneWidget);
    expect(find.text('SIGN IN / REGISTER'), findsOneWidget);
    expect(find.text('Contact Us'), findsOneWidget);
    expect(find.text('Edit Profile'), findsNothing);
    expect(find.text('Logout'), findsNothing);
    expect(find.text('Delete Account'), findsNothing);
  });
}
