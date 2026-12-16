from rest_framework import serializers
from .models import (
    User, Category, Merchant, PrimeMembership, Payment, Voucher, AppSetting,
    ReferralPayout, HeroBanner, FreePrimeRequest
)
from django.utils import timezone

class AppSettingSerializer(serializers.ModelSerializer):
    class Meta:
        model = AppSetting
        fields = '__all__'

def ensure_user_referral_code(user):
    """
    Thread-safe, atomic helper ensuring a unique referral code for a user.
    - Preserves any existing referral code without changes.
    - Uses database row-locking (select_for_update) to prevent concurrent generation.
    - Handles NULL and empty-string referral codes safely.
    - Wrapped in savepoints (transaction.atomic) to handle IntegrityError without poisoning outer transactions.
    - Enforces uniqueness at database level and never returns an unpersisted or conflicting code.
    """
    if getattr(user, 'referral_code', None) and str(user.referral_code).strip():
        return user.referral_code

    import random
    from django.db import transaction, IntegrityError
    from django.db.models import Q

    with transaction.atomic():
        u = User.objects.select_for_update().filter(id=user.id).first()
        if not u:
            return None
        if u.referral_code and str(u.referral_code).strip():
            user.referral_code = u.referral_code
            return u.referral_code

        unset_condition = Q(id=u.id) & (Q(referral_code__isnull=True) | Q(referral_code=''))

        attempts = 0
        while attempts < 30:
            if attempts < 15:
                code = f"TBC{random.randint(100000, 999999)}"
            elif attempts < 25:
                code = f"TBC{random.randint(10000000, 99999999)}"
            else:
                code = f"TBC{random.randint(1000000000, 9999999999)}"

            if User.objects.filter(referral_code=code).exists():
                attempts += 1
                continue

            try:
                with transaction.atomic():
                    updated = User.objects.filter(unset_condition).update(referral_code=code)
                    if updated:
                        u.refresh_from_db(fields=['referral_code'])
                        if u.referral_code and str(u.referral_code).strip():
                            user.referral_code = u.referral_code
                            return u.referral_code
            except IntegrityError:
                attempts += 1
                continue

        # Deterministic fallback: only returned if successfully persisted and unique
        fallback_candidates = [
            f"TBC{u.id:06d}",
            f"TBC{u.id:06d}A",
            f"TBC{u.id:06d}B",
            f"TBC{u.id:06d}C",
        ]
        for fallback in fallback_candidates:
            if not User.objects.filter(referral_code=fallback).exists():
                try:
                    with transaction.atomic():
                        updated = User.objects.filter(unset_condition).update(referral_code=fallback)
                        if updated:
                            u.refresh_from_db(fields=['referral_code'])
                            if u.referral_code and str(u.referral_code).strip():
                                user.referral_code = u.referral_code
                                return u.referral_code
                except IntegrityError:
                    continue

        u.refresh_from_db(fields=['referral_code'])
        if u.referral_code and str(u.referral_code).strip():
            user.referral_code = u.referral_code
            return u.referral_code

        return None


class UserSerializer(serializers.ModelSerializer):
    referral_code = serializers.SerializerMethodField()
    customer_id = serializers.SerializerMethodField()
    is_prime = serializers.SerializerMethodField()
    prime_starts_at = serializers.SerializerMethodField()
    prime_expires_at = serializers.SerializerMethodField()
    signup_method = serializers.SerializerMethodField()
    is_referral_locked = serializers.SerializerMethodField()
    referred_by_code = serializers.SerializerMethodField()
    referred_membership_count = serializers.SerializerMethodField()
    free_prime_requested = serializers.SerializerMethodField()
    
    def get_referral_code(self, obj):
        if obj.role == 'customer':
            return ensure_user_referral_code(obj) or obj.referral_code
        return obj.referral_code

    def get_customer_id(self, obj):
        if not obj.customer_number:
            return "—"
        if obj.created_at:
            ym = obj.created_at.strftime('%y%m')
        else:
            ym = timezone.now().strftime('%y%m')
        return f"TBC{ym}-{obj.customer_number:05d}"
    
    class Meta:
        model = User
        fields = (
            'id', 'name', 'email', 'role', 'phone', 'profile_picture', 
            'status', 'referral_balance', 'referral_total_earned', 'referral_code',
            'bank_account_holder_name', 'bank_account_number', 'bank_ifsc', 
            'bank_name', 'bank_upi_id', 'customer_number', 'customer_id', 'created_at',
            'is_prime', 'prime_starts_at', 'prime_expires_at', 'email_verified_at', 'state',
            'signup_method', 'is_referral_locked', 'referred_by_code', 'referred_membership_count', 'free_prime_requested'
        )
        read_only_fields = (
            'role', 'status', 'referral_balance', 'referral_total_earned', 
            'customer_number', 'email_verified_at', 'referral_code'
        )

    def get_is_prime(self, obj):
        now = self.context.get('now') or timezone.now()
        prime_map = self.context.get('prime_map')
        if prime_map is not None:
            m = prime_map.get(obj.id)
            return bool(m and m.expires_at and m.expires_at > now)
        return PrimeMembership.objects.filter(user=obj, expires_at__gt=now).exists()

    def get_prime_starts_at(self, obj):
        prime_map = self.context.get('prime_map')
        if prime_map is not None:
            m = prime_map.get(obj.id)
            return m.starts_at.isoformat() if m and m.starts_at else None
        membership = PrimeMembership.objects.filter(user=obj).order_by('-expires_at').first()
        return membership.starts_at.isoformat() if membership and membership.starts_at else None

    def get_prime_expires_at(self, obj):
        prime_map = self.context.get('prime_map')
        if prime_map is not None:
            m = prime_map.get(obj.id)
            return m.expires_at.isoformat() if m and m.expires_at else None
        membership = PrimeMembership.objects.filter(user=obj).order_by('-expires_at').first()
        return membership.expires_at.isoformat() if membership and membership.expires_at else None

    def get_signup_method(self, obj):
        referred_by_map = self.context.get('referred_by_map')
        if referred_by_map is not None:
            if obj.id in referred_by_map:
                code = referred_by_map.get(obj.id)
                return f"Referral ({code})" if code else "Referral"
            return "Direct"
        from .models import Referral
        ref = Referral.objects.filter(referred=obj).select_related('referrer').first()
        if ref:
            code = (ref.referrer.referral_code if ref.referrer else None) or (f"TBC{ref.referrer.id}" if ref.referrer else "User")
            return f"Referral ({code})"
        return "Direct"

    def get_is_referral_locked(self, obj):
        from .models import Referral
        return Referral.objects.filter(referred=obj).exists()

    def get_referred_by_code(self, obj):
        from .models import Referral
        ref = Referral.objects.filter(referred=obj).select_related('referrer').first()
        if ref and ref.referrer:
            return ref.referrer.referral_code or f"TBC{ref.referrer.id}"
        return None

    def get_referred_membership_count(self, obj):
        ref_count_map = self.context.get('ref_count_map')
        if ref_count_map is not None:
            return ref_count_map.get(obj.id, 0)
        from .models import Referral, PrimeMembership
        referral_user_ids = Referral.objects.filter(referrer=obj).values_list('referred_id', flat=True).distinct()
        return PrimeMembership.objects.filter(user_id__in=referral_user_ids).values('user_id').distinct().count()

    def get_free_prime_requested(self, obj):
        free_req_map = self.context.get('free_req_map')
        if free_req_map is not None:
            return free_req_map.get(obj.id, 'none')
        from .models import FreePrimeRequest
        req = FreePrimeRequest.objects.filter(user=obj).order_by('-created_at').first()
        if req:
            return req.status
        return 'none'

class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = '__all__'

class MerchantSerializer(serializers.ModelSerializer):
    category_name = serializers.ReadOnlyField(source='category')
    owner_name = serializers.ReadOnlyField(source='user.name')
    state = serializers.ReadOnlyField(source='user.state')
    added_by_name = serializers.ReadOnlyField(source='added_by.name')
    city = serializers.SerializerMethodField()
    
    class Meta:
        model = Merchant
        fields = [
            'id', 'user', 'business_name', 'category', 'description', 
            'address', 'logo', 'card_image', 'discount_percent', 'discount_type',
            'status', 'created_at', 'updated_at', 'category_name', 'owner_name',
            'latitude', 'longitude', 'license_document', 'state', 'city',
            'added_by', 'added_by_name'
        ]
        read_only_fields = ['created_at', 'updated_at', 'category_name', 'owner_name', 'state', 'user', 'logo', 'card_image', 'license_document', 'added_by', 'added_by_name']

    def get_city(self, obj):
        if not obj.address:
            return ""
        parts = [p.strip() for p in obj.address.split(',')]
        if len(parts) >= 3:
            return parts[-3]
        elif len(parts) == 2:
            return parts[0]
        return ""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None) if request else None
        is_privileged = bool(
            user
            and getattr(user, 'is_authenticated', False)
            and (
                getattr(user, 'role', None) in ('admin', 'staff')
                or getattr(user, 'is_superuser', False)
                or instance.user_id == user.id
            )
        )
        if not is_privileged:
            for sensitive_field in ('license_document', 'owner_name', 'added_by', 'added_by_name', 'user'):
                data.pop(sensitive_field, None)
        return data

class PrimeMembershipSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrimeMembership
        fields = '__all__'

class PaymentSerializer(serializers.ModelSerializer):
    user_name = serializers.ReadOnlyField(source='user.name')
    user_email = serializers.ReadOnlyField(source='user.email')
    
    class Meta:
        model = Payment
        fields = '__all__'

class VoucherSerializer(serializers.ModelSerializer):
    user_name = serializers.ReadOnlyField(source='user.name')
    merchant_name = serializers.ReadOnlyField(source='merchant_profile.business_name')
    
    class Meta:
        model = Voucher
        fields = '__all__'

class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=True)
class ReferralPayoutSerializer(serializers.ModelSerializer):
    user_details = UserSerializer(source='user', read_only=True)
    referred_users = serializers.SerializerMethodField()
    
    class Meta:
        model = ReferralPayout
        fields = '__all__'

    def get_referred_users(self, obj):
        from .models import Referral, PrimeMembership
        referrals = Referral.objects.filter(referrer=obj.user).select_related('referred')
        result = []
        for ref in referrals:
            referred_user = ref.referred
            is_prime = PrimeMembership.objects.filter(user=referred_user, expires_at__gt=timezone.now()).exists()
            result.append({
                'name': referred_user.name,
                'email': referred_user.email,
                'created_at': referred_user.created_at.isoformat() if referred_user.created_at else None,
                'is_prime': is_prime,
                'reward_amount': str(ref.reward_amount) if ref.reward_amount else None,
                'reward_paid_at': ref.reward_paid_at.isoformat() if ref.reward_paid_at else None
            })
        return result

class HeroBannerSerializer(serializers.ModelSerializer):
    image = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = HeroBanner
        fields = ['id', 'image', 'created_at', 'updated_at']

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        if instance.image:
            request = self.context.get('request')
            if request:
                url = request.build_absolute_uri(instance.image.url)
            else:
                url = f'https://api.thebaronclub.com{instance.image.url}'
            rep['image'] = url.replace('/storage/', '/app-storage/')
        else:
            rep['image'] = None
        return rep


class FreePrimeRequestSerializer(serializers.ModelSerializer):
    user_details = UserSerializer(source='user', read_only=True)
    referred_membership_count = serializers.SerializerMethodField()

    class Meta:
        model = FreePrimeRequest
        fields = '__all__'
        read_only_fields = ('user', 'status', 'created_at', 'updated_at')

    def get_referred_membership_count(self, obj):
        from .models import Referral, PrimeMembership
        referrals = Referral.objects.filter(referrer=obj.user).select_related('referred')
        count = 0
        for ref in referrals:
            if PrimeMembership.objects.filter(user=ref.referred).exists():
                count += 1
        return count

