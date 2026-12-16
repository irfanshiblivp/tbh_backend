from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient
from rest_framework import status
from django.utils import timezone
from app_api.models import User, Merchant, PrimeMembership, Payment, AppSetting, HeroBanner, FreePrimeRequest, Referral, ReferralLink, Voucher, ReferralPayout
import unittest

class UnmanagedModelTestMixin:
    """Helper to ensure unmanaged models have SQLite tables during tests."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connection
        from django.apps import apps
        with connection.schema_editor() as editor:
            for m in apps.get_app_config('app_api').get_models():
                try:
                    editor.create_model(m)
                except Exception:
                    pass

class SystemHealthTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_health_check_endpoint(self):
        response = self.client.get('/health/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('status', response.json())
        self.assertEqual(response.json()['status'], 'healthy')

    def test_api_health_check_endpoint(self):
        response = self.client.get('/api/health/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('database', response.json())


class SecurityAuthAndPrivilegeEscalationTests(UnmanagedModelTestMixin, TransactionTestCase):
    def setUp(self):
        User.objects.all().delete()
        self.client = APIClient()
        self.admin = User.objects.create_user(
            email='admin@thebaronclub.com',
            password='Password123!',
            name='Admin User',
            role='admin',
            phone='9999999991'
        )
        self.customer = User.objects.create_user(
            email='customer@example.com',
            password='Password123!',
            name='Regular Customer',
            role='customer',
            phone='9999999992'
        )

    def test_signup_prevents_role_escalation_to_admin(self):
        """Security: Users signing up must not be able to elevate themselves to admin or staff."""
        payload = {
            'name': 'Hacker User',
            'email': 'hacker@example.com',
            'password': 'SecurePassword123!',
            'phone': '9876543210',
            'role': 'admin' # Attempted privilege escalation
        }
        response = self.client.post('/api/auth/signup/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        
        user = User.objects.get(email='hacker@example.com')
        self.assertEqual(user.role, 'customer', "Role should default to customer, NOT admin!")

    def test_user_viewset_create_is_forbidden(self):
        """Security: Direct POST /api/users/ must be disabled."""
        self.client.force_authenticate(user=self.customer)
        response = self.client.post('/api/users/', {'name': 'New'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_user_cannot_modify_own_role_via_patch(self):
        """Security: Customers cannot update their own role or referral balance."""
        self.client.force_authenticate(user=self.customer)
        response = self.client.patch(
            f'/api/users/{self.customer.id}/',
            {'role': 'admin', 'referral_balance': '99999.00'},
            format='json'
        )
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.role, 'customer')
        self.assertEqual(float(self.customer.referral_balance), 0.0)

    def test_forgot_password_prevents_user_enumeration(self):
        """Security: Forgot password returns identical response for existing and non-existing emails."""
        response_existing = self.client.post('/api/auth/forgot-password/', {'email': 'customer@example.com'}, format='json')
        response_nonexisting = self.client.post('/api/auth/forgot-password/', {'email': 'unknown@example.com'}, format='json')
        
        self.assertEqual(response_existing.status_code, status.HTTP_200_OK)
        self.assertEqual(response_nonexisting.status_code, status.HTTP_200_OK)
        self.assertEqual(response_existing.json()['message'], response_nonexisting.json()['message'])

    def test_reset_password_enforces_minimum_length(self):
        """Security: Password reset must reject short or empty passwords."""
        response = self.client.post('/api/auth/reset-password/', {
            'email': 'customer@example.com',
            'otp': '123456',
            'password': 'short'
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('8 characters', response.json().get('error', ''))


class AccessControlAndPaymentSecurityTests(UnmanagedModelTestMixin, TransactionTestCase):
    def setUp(self):
        User.objects.all().delete()
        Payment.objects.all().delete()
        FreePrimeRequest.objects.all().delete()
        HeroBanner.objects.all().delete()
        self.client = APIClient()
        self.admin = User.objects.create_user(
            email='admin@thebaronclub.com',
            password='Password123!',
            name='Admin User',
            role='admin',
            phone='9999999991'
        )
        self.customer_a = User.objects.create_user(
            email='user_a@example.com',
            password='Password123!',
            name='Customer A',
            role='customer',
            phone='9999999993'
        )
        self.customer_b = User.objects.create_user(
            email='user_b@example.com',
            password='Password123!',
            name='Customer B',
            role='customer',
            phone='9999999994'
        )

    def test_hero_banner_creation_blocked_for_regular_user(self):
        """Security: Non-admin users cannot create or delete hero banners."""
        self.client.force_authenticate(user=self.customer_a)
        response = self.client.post('/api/hero-banners/', {}, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_merchant_creation_blocked_for_regular_customer(self):
        """Security: Customers cannot directly create merchant records."""
        self.client.force_authenticate(user=self.customer_a)
        response = self.client.post('/api/merchants/', {'business_name': 'Fake Merchant'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_free_prime_request_cannot_be_approved_by_customer(self):
        """Security: Customers cannot update or approve their own free prime request."""
        free_req = FreePrimeRequest.objects.create(user=self.customer_a, status='pending')
        self.client.force_authenticate(user=self.customer_a)
        
        # Attempt PATCH status to approved
        response = self.client.patch(f'/api/free-prime-requests/{free_req.id}/', {'status': 'approved'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        
        free_req.refresh_from_db()
        self.assertEqual(free_req.status, 'pending')

    def test_payment_verification_idor_protection(self):
        """Security: User B cannot verify a payment order created by User A."""
        payment = Payment.objects.create(
            user=self.customer_a,
            razorpay_order_id='order_test_12345',
            amount=99900,
            status='pending',
            purpose='prime_membership'
        )
        
        self.client.force_authenticate(user=self.customer_b)
        response = self.client.post('/api/auth/razorpay/verify/', {
            'razorpay_order_id': 'order_test_12345',
            'razorpay_payment_id': 'pay_test_99999',
            'razorpay_signature': 'invalid_or_fake_sig'
        }, format='json')
        
        # Fails signature or unauthorized
        self.assertIn(response.status_code, [status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN])

    @override_settings(DEBUG=False)
    def test_fake_purchase_prime_disabled_in_production(self):
        """Security: fake_purchase_prime must return 403 Forbidden in production for non-admins."""
        self.client.force_authenticate(user=self.customer_a)
        response = self.client.post('/api/users/fake_purchase_prime/', {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class ReferralSecurityAndIdempotencyTests(UnmanagedModelTestMixin, TransactionTestCase):
    def setUp(self):
        User.objects.all().delete()
        Referral.objects.all().delete()
        ReferralLink.objects.all().delete()
        PrimeMembership.objects.all().delete()
        self.client = APIClient()

        self.referrer = User.objects.create_user(
            email='referrer@example.com',
            password='Password123!',
            name='Referrer User',
            role='customer',
            phone='9999990001',
            referral_code='REFPROMO1'
        )
        self.referred_user = User.objects.create_user(
            email='referred@example.com',
            password='Password123!',
            name='Referred Friend',
            role='customer',
            phone='9999990002'
        )

    def test_ensure_user_referral_code_preserves_existing_code(self):
        """Referral-code generation: Must preserve existing referral codes without modification."""
        from app_api.serializers import ensure_user_referral_code
        code = ensure_user_referral_code(self.referrer)
        self.assertEqual(code, 'REFPROMO1')
        self.referrer.refresh_from_db()
        self.assertEqual(self.referrer.referral_code, 'REFPROMO1')

    def test_ensure_user_referral_code_handles_null_and_empty_string(self):
        """Referral-code generation: Safely assigns and persists unique code for empty or null fields."""
        from app_api.serializers import ensure_user_referral_code
        self.referred_user.referral_code = ''
        self.referred_user.save()

        code = ensure_user_referral_code(self.referred_user)
        self.assertIsNotNone(code)
        self.assertTrue(code.startswith('TBC'))
        self.referred_user.refresh_from_db()
        self.assertEqual(self.referred_user.referral_code, code)

    def test_link_user_referral_immutability(self):
        """Attribution Security: Accepted referral attribution is strictly immutable."""
        from app_api.views import link_user_referral
        second_referrer = User.objects.create_user(
            email='referrer2@example.com',
            password='Password123!',
            name='Second Referrer',
            role='customer',
            phone='9999990003',
            referral_code='REFPROMO2'
        )

        ref1 = link_user_referral(self.referred_user, self.referrer)
        self.assertIsNotNone(ref1)
        self.assertEqual(ref1.referrer_id, self.referrer.id)

        # Attempt to overwrite with second referrer
        ref2 = link_user_referral(self.referred_user, second_referrer)
        self.assertEqual(ref2.id, ref1.id)
        self.assertEqual(ref2.referrer_id, self.referrer.id)

    def test_credit_referral_reward_strict_idempotency_and_no_force_bypass(self):
        """Strict Reward Idempotency: Reward can never be paid more than once per user account."""
        from app_api.views import link_user_referral, credit_referral_reward
        from decimal import Decimal

        link_user_referral(self.referred_user, self.referrer)

        # First issuance: successfully credits ₹100
        awarded = credit_referral_reward(self.referred_user)
        self.assertEqual(awarded, Decimal('100.00'))
        self.referrer.refresh_from_db()
        self.assertEqual(Decimal(str(self.referrer.referral_balance)), Decimal('100.00'))

        # Second issuance: must return None and balance must remain ₹100
        second_attempt = credit_referral_reward(self.referred_user)
        self.assertIsNone(second_attempt)
        self.referrer.refresh_from_db()
        self.assertEqual(Decimal(str(self.referrer.referral_balance)), Decimal('100.00'))

        # Force bypass attempt: must NOT bypass idempotency
        force_attempt = credit_referral_reward(self.referred_user, force=True)
        self.assertIsNone(force_attempt)
        self.referrer.refresh_from_db()
        self.assertEqual(Decimal(str(self.referrer.referral_balance)), Decimal('100.00'))

    def test_historical_zero_amount_paid_marker_is_respected(self):
        """Strict Reward Idempotency: Historical record with reward_paid_at set cannot be rewarded again."""
        from app_api.views import link_user_referral, credit_referral_reward
        from decimal import Decimal

        ref = link_user_referral(self.referred_user, self.referrer)
        ref.reward_paid_at = timezone.now()
        ref.reward_amount = Decimal('0.00')
        ref.save()

        attempt = credit_referral_reward(self.referred_user)
        self.assertIsNone(attempt)
        self.referrer.refresh_from_db()
        self.assertEqual(Decimal(str(self.referrer.referral_balance or 0)), Decimal('0.00'))

    def test_check_referral_code_endpoint_enforces_attribution_lock(self):
        """API Validation: Prevents changing referral code if user already has an accepted attribution."""
        from app_api.views import link_user_referral
        link_user_referral(self.referred_user, self.referrer)

        second_referrer = User.objects.create_user(
            email='referrer3@example.com',
            password='Password123!',
            name='Third Referrer',
            role='customer',
            phone='9999990004',
            referral_code='REFPROMO3'
        )

        self.client.force_authenticate(user=self.referred_user)
        response = self.client.post('/api/auth/check-referral/', {'referral_code': 'REFPROMO3'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(response.json().get('valid', True))
        self.assertTrue(response.json().get('is_locked', False))

    def test_signup_creates_referral_attribution_and_locks(self):
        """Signup Attribution: Customer signing up with referral_code is linked to referrer."""
        payload = {
            'name': 'New Referred Customer',
            'email': 'new_referred@example.com',
            'password': 'SecurePassword123!',
            'phone': '9876543299',
            'role': 'customer',
            'referral_code': 'REFPROMO1'
        }
        response = self.client.post('/api/auth/signup/', payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        new_user = User.objects.get(email='new_referred@example.com')
        ref = Referral.objects.filter(referred=new_user).first()
        self.assertIsNotNone(ref)
        self.assertEqual(ref.referrer_id, self.referrer.id)

        # Verify serializer reports is_referral_locked as True and returns referred_by_code
        from app_api.serializers import UserSerializer
        data = UserSerializer(new_user).data
        self.assertTrue(data.get('is_referral_locked'))
        self.assertEqual(data.get('referred_by_code'), 'REFPROMO1')

    def test_ensure_user_referral_code_never_returns_unpersisted_or_colliding(self):
        """Referral-code generation: Never returns an unpersisted code and resolves collisions."""
        from app_api.serializers import ensure_user_referral_code
        test_user = User.objects.create_user(
            email='test_fallback@example.com',
            password='Password123!',
            name='Test Fallback',
            role='customer',
            phone='9999990099'
        )
        test_user.referral_code = None
        test_user.save()

        code = ensure_user_referral_code(test_user)
        self.assertIsNotNone(code)
        
        # Verify it is actually persisted in DB
        db_user = User.objects.get(id=test_user.id)
        self.assertEqual(db_user.referral_code, code)


class AccountDeletionAndComplianceTests(UnmanagedModelTestMixin, TransactionTestCase):
    def setUp(self):
        User.objects.all().delete()
        PrimeMembership.objects.all().delete()
        Voucher.objects.all().delete()
        Referral.objects.all().delete()
        ReferralLink.objects.all().delete()
        ReferralPayout.objects.all().delete()
        Payment.objects.all().delete()
        self.client = APIClient()

        self.user_to_delete = User.objects.create_user(
            email='delete_me@example.com',
            password='Password123!',
            name='Delete Me',
            role='customer',
            phone='9111111111'
        )

        self.other_user = User.objects.create_user(
            email='keep_me@example.com',
            password='Password123!',
            name='Keep Me',
            role='customer',
            phone='9222222222'
        )

    def test_account_deletion_unauthenticated_fails(self):
        """Unauthenticated calls to delete account endpoints must return 401 Unauthorized."""
        res1 = self.client.delete('/api/account/delete/')
        self.assertEqual(res1.status_code, status.HTTP_401_UNAUTHORIZED)

        res2 = self.client.delete('/api/profile/')
        self.assertEqual(res2.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_account_deletion_success_via_delete_endpoint(self):
        """Authenticated user can permanently delete their own account."""
        self.client.force_authenticate(user=self.user_to_delete)
        user_id = self.user_to_delete.id

        response = self.client.delete('/api/account/delete/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json().get('status'), 'success')

        # Verify user is completely removed from database
        self.assertFalse(User.objects.filter(id=user_id).exists())

        # Verify unauthenticated client cannot login with deleted credentials
        self.client.force_authenticate(user=None)
        login_res = self.client.post('/api/auth/login/', {
            'username': 'delete_me@example.com',
            'password': 'Password123!'
        })
        self.assertEqual(login_res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_account_deletion_cascades_and_preserves_other_users(self):
        """Deleting user purges their memberships and vouchers without affecting other users."""
        user_id = self.user_to_delete.id
        other_id = self.other_user.id

        now = timezone.now()
        PrimeMembership.objects.create(
            user=self.user_to_delete,
            source='payment',
            starts_at=now,
            expires_at=now + timezone.timedelta(days=365)
        )
        PrimeMembership.objects.create(
            user=self.other_user,
            source='payment',
            starts_at=now,
            expires_at=now + timezone.timedelta(days=365)
        )

        self.client.force_authenticate(user=self.user_to_delete)
        response = self.client.delete('/api/account/delete/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        # User's memberships are gone
        self.assertFalse(PrimeMembership.objects.filter(user_id=user_id).exists())
        # Other user's membership and user row are untouched
        self.assertTrue(PrimeMembership.objects.filter(user_id=other_id).exists())
        self.assertTrue(User.objects.filter(id=other_id).exists())

    def test_account_deletion_via_profile_endpoint(self):
        """DELETE /api/profile/ also performs complete account deletion."""
        self.client.force_authenticate(user=self.user_to_delete)
        user_id = self.user_to_delete.id

        response = self.client.delete('/api/profile/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(User.objects.filter(id=user_id).exists())

    def test_account_deletion_post_fallback(self):
        """POST /api/account/delete/ acts as fallback for DELETE."""
        self.client.force_authenticate(user=self.user_to_delete)
        user_id = self.user_to_delete.id

        response = self.client.post('/api/account/delete/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(User.objects.filter(id=user_id).exists())


class GuestBrowsingAndHardeningTests(UnmanagedModelTestMixin, TransactionTestCase):
    def setUp(self):
        User.objects.all().delete()
        Merchant.objects.all().delete()
        AppSetting.objects.all().delete()
        self.client = APIClient()

        self.admin = User.objects.create_user(
            email='admin_guest_test@thebaronclub.com',
            password='Password123!',
            name='Admin Test',
            role='admin',
            phone='9999998881'
        )
        self.staff = User.objects.create_user(
            email='staff_guest_test@thebaronclub.com',
            password='Password123!',
            name='Staff Onboarder',
            role='staff',
            phone='9999998882'
        )
        self.merchant_owner = User.objects.create_user(
            email='merchant_owner_test@thebaronclub.com',
            password='Password123!',
            name='Secret Owner Name',
            role='merchant',
            phone='9999998883'
        )
        self.merchant = Merchant.objects.create(
            user=self.merchant_owner,
            business_name='Public Cafe',
            category='Dining',
            address='123 Main St, Kochi, Kerala',
            status='active',
            discount_percent=20,
            license_document='merchant-licenses/secret_license.pdf',
            added_by=self.staff
        )
        AppSetting.objects.create(key='PRIME_PLAN_YEARLY', value='9999|999|All VIP perks')
        AppSetting.objects.create(key='CONTACT_EMAIL', value='support@thebaronclub.com')
        AppSetting.objects.create(key='last_customer_number', value='42')
        AppSetting.objects.create(key='referral_reward_amount', value='100')

    def test_guest_merchant_list_hides_sensitive_fields(self):
        resp = self.client.get('/api/merchants/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        data = resp.json()
        self.assertEqual(len(data), 1)
        item = data[0]
        self.assertEqual(item['business_name'], 'Public Cafe')
        for field in ('license_document', 'owner_name', 'added_by', 'added_by_name', 'user'):
            self.assertNotIn(field, item)

    def test_admin_merchant_list_retains_internal_fields(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get('/api/merchants/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        item = resp.json()[0]
        self.assertEqual(item['owner_name'], 'Secret Owner Name')
        self.assertEqual(item['added_by_name'], 'Staff Onboarder')
        self.assertIn('license_document', item)
        self.assertIn('user', item)

    def test_guest_settings_only_exposes_public_keys(self):
        resp = self.client.get('/api/settings/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        keys = {item['key'] for item in resp.json()}
        self.assertIn('PRIME_PLAN_YEARLY', keys)
        self.assertIn('CONTACT_EMAIL', keys)
        self.assertIn('GOOGLE_MAPS_API_KEY', keys)
        self.assertNotIn('last_customer_number', keys)
        self.assertNotIn('referral_reward_amount', keys)

    def test_admin_settings_sees_all_keys(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get('/api/settings/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        keys = {item['key'] for item in resp.json()}
        self.assertIn('last_customer_number', keys)
        self.assertIn('referral_reward_amount', keys)

    def test_guest_cannot_access_protected_endpoints(self):
        for url in (
            '/api/profile/',
            '/api/customer/transactions/',
            '/api/admin/notifications/',
            '/api/users/',
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED, f"Expected 401 for {url}")
        resp_order = self.client.post('/api/auth/razorpay/create-order/', {'purpose': 'prime_membership'}, format='json')
        self.assertEqual(resp_order.status_code, status.HTTP_401_UNAUTHORIZED)

