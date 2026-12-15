"""
Stage 1 Django integration tests for /api/mobile/ member auth & profile API
using admin-issued hashed activation and reset codes (no SMS in member auth),
audit logs, reset requests, kill switch, login throttles, and existing deposit
SMS_BACKEND control on SMSService.
"""

from datetime import date, timedelta
from decimal import Decimal
import logging
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import (
    AdminCodeAuditLog,
    Collector,
    MemberProfile,
    OTPToken,
    PasswordResetRequest,
    PasswordResetToken,
    User,
)
from savings.sms_service import SMSService


class MobileAuthBaseTestCase(TestCase):
    def setUp(self):
        cache.clear()

        self.admin = User.objects.create_user(
            username='stage1_admin',
            email='stage1_admin@example.com',
            password='AdminStrongPassword123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.collector = Collector.objects.create(name='Central Team', created_by=self.admin)
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(user=self.admin)

    def _create_unactivated_member(
        self,
        *,
        username: str = 'alice',
        first_name: str = 'Alice',
        last_name: str = 'Nakato',
        phone_number: str | None = '+256700123456',
    ) -> MemberProfile:
        user = User.objects.create(
            username=username,
            email=None,
            first_name=first_name,
            last_name=last_name,
            phone_number=phone_number,
            role=User.Role.MEMBER,
            is_admin_approved=True,
            is_active=False,
        )
        user.set_unusable_password()
        user.save()
        return MemberProfile.objects.create(
            user=user,
            collector=self.collector,
            registered_by=self.admin,
        )

    def _issue_activation_code(self, profile: MemberProfile) -> str:
        resp = self.admin_client.post(f'/api/members/{profile.id}/issue-activation-code/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return resp.data['activation_code']

    def _activate_member(self, profile: MemberProfile, password: str = 'MemberStrongPass123!'):
        code = self._issue_activation_code(profile)
        res = APIClient().post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': profile.user.username,
                'code': code,
                'password': password,
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        return res.data


class MobileActivationFlowTest(MobileAuthBaseTestCase):
    def test_request_code_sms_endpoint_is_removed(self):
        resp = APIClient().post(
            '/api/mobile/auth/register/request-code/',
            {'user_id': 'MEM001', 'username': 'alice'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    @patch('savings.sms_service.SMSService.send_sms')
    def test_one_step_admin_code_activation_hashed_audited_and_role_isolated(self, mock_send_sms):
        profile = self._create_unactivated_member()

        # Admin issues activation code — code MUST NOT be logged, stored hashed, and audited
        with self.assertLogs(level='INFO') as cm:
            logging.getLogger('authentication').info('sentinel')
            issue_resp = self.admin_client.post(
                f'/api/members/{profile.id}/issue-activation-code/'
            )
        self.assertEqual(issue_resp.status_code, status.HTTP_200_OK)
        code = issue_resp.data['activation_code']
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())
        for line in cm.output:
            self.assertNotIn(code, line)

        # Stored hashed in DB (plaintext never persisted)
        otp_row = OTPToken.objects.filter(user=profile.user, purpose='activation').latest('created_at')
        self.assertNotEqual(otp_row.otp, code)
        self.assertTrue(otp_row.otp.startswith('pbkdf2_sha256$'))

        # Audit row written without storing the code
        audit = AdminCodeAuditLog.objects.get(member=profile, purpose='activation')
        self.assertEqual(audit.issued_by_id, self.admin.id)

        client = APIClient()
        # 6-char numeric password rejected (min 8 chars enforced)
        weak = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code,
                'password': '123456',
            },
            format='json',
        )
        self.assertEqual(weak.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('password', weak.data)

        # Strong password completes activation
        ok = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code,
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED)
        self.assertEqual(set(ok.data.keys()), {'token', 'access', 'refresh', 'user'})
        self.assertEqual(
            set(ok.data['user'].keys()),
            {'id', 'membership_id', 'username', 'full_name', 'role'},
        )
        self.assertEqual(ok.data['user']['role'], 'member')
        mock_send_sms.assert_not_called()

        # Single-use / double activation blocked
        again = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code,
                'password': 'AnotherStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(again.status_code, status.HTTP_400_BAD_REQUEST)

        # Issuing activation code for an already-activated member is rejected
        reissue_active = self.admin_client.post(
            f'/api/members/{profile.id}/issue-activation-code/'
        )
        self.assertEqual(reissue_active.status_code, status.HTTP_400_BAD_REQUEST)

        # Activated member token gets 403 on admin endpoints AND admin code endpoints
        authed = APIClient()
        authed.credentials(HTTP_AUTHORIZATION=f"Bearer {ok.data['token']}")
        self.assertEqual(authed.get('/api/members/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            authed.post(f'/api/members/{profile.id}/issue-activation-code/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            authed.post(f'/api/members/{profile.id}/issue-reset-code/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            authed.get('/api/members/reset-requests/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_activation_code_expiry_5_attempt_lock_and_10_failure_lockout(self):
        profile = self._create_unactivated_member()
        client = APIClient()

        # Expired activation code rejected
        code_exp = self._issue_activation_code(profile)
        OTPToken.objects.filter(user=profile.user, purpose='activation').update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        expired_resp = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code_exp,
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(expired_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Fresh code: 5 wrong attempts lock that code even if correct code is supplied on 6th try
        code1 = self._issue_activation_code(profile)
        for _ in range(5):
            r = client.post(
                '/api/mobile/auth/register/',
                {
                    'user_id': profile.membership_id,
                    'username': 'alice',
                    'code': '000000',
                    'password': 'MemberStrongPass123!',
                },
                format='json',
            )
            self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)

        locked_otp = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code1,
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(locked_otp.status_code, status.HTTP_400_BAD_REQUEST)

        # 4 more failures bring total failures to 10 -> 24h activation lockout
        for _ in range(4):
            client.post(
                '/api/mobile/auth/register/',
                {
                    'user_id': profile.membership_id,
                    'username': 'alice',
                    'code': '000000',
                    'password': 'MemberStrongPass123!',
                },
                format='json',
            )
        profile.refresh_from_db()
        self.assertEqual(profile.activation_failed_attempts, 10)
        self.assertIsNotNone(profile.activation_locked_at)

        # Admin re-issuing a code unlocks member and allows activation
        code2 = self._issue_activation_code(profile)
        ok = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code2,
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED)

    def test_activation_wrong_username_never_increments_or_locks_member(self):
        profile = self._create_unactivated_member()
        code = self._issue_activation_code(profile)
        client = APIClient()

        for i in range(12):
            resp = client.post(
                '/api/mobile/auth/register/',
                {
                    'user_id': profile.membership_id,
                    'username': f'wrong_user_{i}',
                    'code': '000000',
                    'password': 'MemberStrongPass123!',
                },
                format='json',
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        profile.refresh_from_db()
        self.assertEqual(profile.activation_failed_attempts, 0)
        self.assertIsNone(profile.activation_failed_window_start)
        self.assertIsNone(profile.activation_locked_at)

        ok = client.post(
            '/api/mobile/auth/register/',
            {
                'user_id': profile.membership_id,
                'username': 'alice',
                'code': code,
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED)

    def test_admin_daily_limit_10_codes_per_member_enforced(self):
        profile = self._create_unactivated_member()
        for _ in range(10):
            r = self.admin_client.post(f'/api/members/{profile.id}/issue-activation-code/')
            self.assertEqual(r.status_code, status.HTTP_200_OK)
        self.assertEqual(AdminCodeAuditLog.objects.filter(member=profile).count(), 10)

        r11 = self.admin_client.post(f'/api/members/{profile.id}/issue-activation-code/')
        self.assertEqual(r11.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_issue_reset_code_rejected_for_non_activated_member(self):
        profile = self._create_unactivated_member()
        resp = self.admin_client.post(f'/api/members/{profile.id}/issue-reset-code/')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(AdminCodeAuditLog.objects.filter(member=profile).count(), 0)


class MobileLoginRefreshAndLogoutTest(MobileAuthBaseTestCase):
    def setUp(self):
        super().setUp()
        self.profile = self._create_unactivated_member()
        self.password = 'MemberStrongPass123!'
        self.auth_data = self._activate_member(self.profile, self.password)

    @override_settings(MOBILE_LOGIN_MAX_FAILURES=2)
    def test_login_throttle_per_username_and_ip_does_not_lock_out_real_member(self):
        client = APIClient()

        for _ in range(2):
            r = client.post(
                '/api/mobile/auth/login/',
                {'username': 'alice', 'password': 'WrongPassword123!'},
                format='json',
                REMOTE_ADDR='198.51.100.9',
            )
            self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)

        blocked = client.post(
            '/api/mobile/auth/login/',
            {'username': 'alice', 'password': self.password},
            format='json',
            REMOTE_ADDR='198.51.100.9',
        )
        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

        ok = client.post(
            '/api/mobile/auth/login/',
            {'username': 'alice', 'password': self.password},
            format='json',
            REMOTE_ADDR='203.0.113.5',
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertIn('token', ok.data)

    def test_admin_cannot_login_or_refresh_on_mobile_endpoints(self):
        client = APIClient()
        login_resp = client.post(
            '/api/mobile/auth/login/',
            {'username': self.admin.username, 'password': 'AdminStrongPassword123!'},
            format='json',
        )
        self.assertEqual(login_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        admin_refresh = str(RefreshToken.for_user(self.admin))
        refresh_resp = client.post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': admin_refresh},
            format='json',
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_mobile_token_refresh_rotates_and_rejects_inactive_member(self):
        client = APIClient()
        old_refresh = self.auth_data['refresh']

        refreshed = client.post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': old_refresh},
            format='json',
        )
        self.assertEqual(refreshed.status_code, status.HTTP_200_OK)
        self.assertEqual(set(refreshed.data.keys()), {'token', 'access', 'refresh'})

        replay = client.post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': old_refresh},
            format='json',
        )
        self.assertEqual(replay.status_code, status.HTTP_401_UNAUTHORIZED)

        self.profile.is_active_member = False
        self.profile.save(update_fields=['is_active_member'])
        denied = client.post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': refreshed.data['refresh']},
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_mobile_logout_blacklists_refresh_token(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.auth_data['token']}")
        logout_resp = client.post(
            '/api/mobile/auth/logout/',
            {'refresh': self.auth_data['refresh']},
            format='json',
        )
        self.assertEqual(logout_resp.status_code, status.HTTP_200_OK)

        refresh_resp = APIClient().post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': self.auth_data['refresh']},
            format='json',
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_401_UNAUTHORIZED)


class MobilePasswordResetAndIsolationTest(MobileAuthBaseTestCase):
    def setUp(self):
        super().setUp()
        self.profile = self._create_unactivated_member()
        self.password = 'MemberStrongPass123!'
        self.auth_data = self._activate_member(self.profile, self.password)

    @patch('savings.sms_service.SMSService.send_sms')
    def test_admin_issued_reset_flow_requests_audit_5_attempt_lock_expiry_and_revocation(
        self, mock_send_sms
    ):
        client = APIClient()

        # Unknown user_id returns identical 200 without sending SMS or creating request
        unk = client.post(
            '/api/mobile/auth/forgot-password/',
            {'user_id': 'MEM999'},
            format='json',
        )
        self.assertEqual(unk.status_code, status.HTTP_200_OK)
        self.assertEqual(unk.data['message'], 'Ask your SACCO admin for a reset code.')
        self.assertEqual(PasswordResetRequest.objects.count(), 0)

        # Known activated member gets IDENTICAL response and records ONE open request
        req1 = client.post(
            '/api/mobile/auth/forgot-password/',
            {'user_id': self.profile.membership_id},
            format='json',
        )
        req2 = client.post(
            '/api/mobile/auth/forgot-password/',
            {'user_id': self.profile.membership_id},
            format='json',
        )
        self.assertEqual(req1.status_code, status.HTTP_200_OK)
        self.assertEqual(req1.data, unk.data)
        self.assertEqual(req2.data, unk.data)
        self.assertEqual(PasswordResetRequest.objects.filter(status='open').count(), 1)
        mock_send_sms.assert_not_called()

        # Admin sees the open request with member name and membership_id
        list_resp = self.admin_client.get('/api/members/reset-requests/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(list_resp.data['count'], 1)
        row = list_resp.data['results'][0]
        self.assertEqual(row['member_id'], self.profile.id)
        self.assertEqual(row['membership_id'], self.profile.membership_id)
        self.assertEqual(row['member_name'], 'Alice Nakato')

        # Admin issues reset code -> never logged, stored hashed, audited, closes open request
        with self.assertLogs(level='INFO') as cm:
            logging.getLogger('authentication').info('sentinel')
            issue1 = self.admin_client.post(f'/api/members/{self.profile.id}/issue-reset-code/')
        self.assertEqual(issue1.status_code, status.HTTP_200_OK)
        code1 = issue1.data['reset_code']
        self.assertEqual(len(code1), 6)
        for line in cm.output:
            self.assertNotIn(code1, line)

        otp_row = OTPToken.objects.filter(
            user=self.profile.user, purpose='password_reset'
        ).latest('created_at')
        self.assertNotEqual(otp_row.otp, code1)
        self.assertTrue(otp_row.otp.startswith('pbkdf2_sha256$'))
        self.assertTrue(
            AdminCodeAuditLog.objects.filter(
                member=self.profile, purpose='password_reset', issued_by=self.admin
            ).exists()
        )

        # Open reset requests list is now empty (closed on issue)
        list_after = self.admin_client.get('/api/members/reset-requests/')
        self.assertEqual(list_after.status_code, status.HTTP_200_OK)
        self.assertEqual(list_after.data['count'], 0)

        # 5 wrong attempts lock out code1 even if correct code is sent on 6th try
        for _ in range(5):
            bad = client.post(
                '/api/mobile/auth/verify-code/',
                {'user_id': self.profile.membership_id, 'code': '000000'},
                format='json',
            )
            self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)
        locked_verify = client.post(
            '/api/mobile/auth/verify-code/',
            {'user_id': self.profile.membership_id, 'code': code1},
            format='json',
        )
        self.assertEqual(locked_verify.status_code, status.HTTP_400_BAD_REQUEST)

        # Admin issues a fresh code, then we verify expired code fails
        issue_exp = self.admin_client.post(f'/api/members/{self.profile.id}/issue-reset-code/')
        code_exp = issue_exp.data['reset_code']
        OTPToken.objects.filter(
            user=self.profile.user, purpose='password_reset', is_used=False
        ).update(expires_at=timezone.now() - timedelta(minutes=1))
        exp_verify = client.post(
            '/api/mobile/auth/verify-code/',
            {'user_id': self.profile.membership_id, 'code': code_exp},
            format='json',
        )
        self.assertEqual(exp_verify.status_code, status.HTTP_400_BAD_REQUEST)

        # Admin issues fresh code2; earlier code invalidated; code2 is single-use
        issue2 = self.admin_client.post(f'/api/members/{self.profile.id}/issue-reset-code/')
        code2 = issue2.data['reset_code']
        ver = client.post(
            '/api/mobile/auth/verify-code/',
            {'user_id': self.profile.membership_id, 'code': code2},
            format='json',
        )
        self.assertEqual(ver.status_code, status.HTTP_200_OK)
        reset_token = ver.data['reset_token']

        # Replaying code2 fails (single-use)
        replay_code = client.post(
            '/api/mobile/auth/verify-code/',
            {'user_id': self.profile.membership_id, 'code': code2},
            format='json',
        )
        self.assertEqual(replay_code.status_code, status.HTTP_400_BAD_REQUEST)

        # Mobile reset token MUST NOT work on admin email reset endpoint!
        cross_admin = client.post(
            '/api/auth/reset-password/confirm/',
            {
                'token': reset_token,
                'new_password': 'HackedPassword123!',
                'confirm_password': 'HackedPassword123!',
            },
            format='json',
        )
        self.assertEqual(cross_admin.status_code, status.HTTP_400_BAD_REQUEST)

        # Confirm on mobile endpoint succeeds and revokes old refresh token
        conf = client.post(
            '/api/mobile/auth/reset-password/',
            {'reset_token': reset_token, 'password': 'BrandNewPassword456!'},
            format='json',
        )
        self.assertEqual(conf.status_code, status.HTTP_200_OK)

        # Old refresh token was blacklisted
        old_refresh = client.post(
            '/api/mobile/auth/token/refresh/',
            {'refresh': self.auth_data['refresh']},
            format='json',
        )
        self.assertEqual(old_refresh.status_code, status.HTTP_401_UNAUTHORIZED)

        # Can log in with new password
        relogin = client.post(
            '/api/mobile/auth/login/',
            {'username': 'alice', 'password': 'BrandNewPassword456!'},
            format='json',
        )
        self.assertEqual(relogin.status_code, status.HTTP_200_OK)
        mock_send_sms.assert_not_called()

    def test_admin_email_reset_token_rejected_on_mobile_endpoint(self):
        admin_tok = PasswordResetToken.objects.create(
            user=self.admin, channel='admin_email'
        )
        member_admin_channel_tok = PasswordResetToken.objects.create(
            user=self.profile.user, channel='admin_email'
        )
        for tok in (admin_tok, member_admin_channel_tok):
            resp = APIClient().post(
                '/api/mobile/auth/reset-password/',
                {'reset_token': str(tok.token), 'password': 'NewPassword789!'},
                format='json',
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


class MobileProfileAndChangePasswordTest(MobileAuthBaseTestCase):
    def setUp(self):
        super().setUp()
        self.profile = self._create_unactivated_member()
        self.password = 'MemberStrongPass123!'
        self.auth_data = self._activate_member(self.profile, self.password)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.auth_data['token']}")

    def test_profile_get_and_patch_matches_flutter_contract(self):
        get_resp = self.client.get('/api/mobile/profile/')
        self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(get_resp.data.keys()),
            {
                'customer_id', 'full_name', 'username', 'email',
                'phone_number', 'avatar_id', 'avatar_url', 'language',
            },
        )
        self.assertEqual(get_resp.data['customer_id'], self.profile.membership_id)
        self.assertEqual(get_resp.data['avatar_id'], 'preset_green')
        self.assertIsNone(get_resp.data['avatar_url'])
        self.assertEqual(get_resp.data['language'], 'English')

        patch_resp = self.client.patch(
            '/api/mobile/profile/',
            {'avatar_id': 'preset_teal', 'language': 'Luganda'},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data['avatar_id'], 'preset_teal')
        self.assertEqual(patch_resp.data['language'], 'Luganda')

        bad_avatar = self.client.patch(
            '/api/mobile/profile/',
            {'avatar_id': 'preset_invalid'},
            format='json',
        )
        self.assertEqual(bad_avatar.status_code, status.HTTP_400_BAD_REQUEST)

        self.assertEqual(
            self.admin_client.get('/api/mobile/profile/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_profile_patch_rejects_urls_via_avatar_url_alias_and_stores_nothing(self):
        for bad_url in ('https://evil.example/a.png', 'http://x.co/a'):
            with self.subTest(avatar_url=bad_url):
                resp = self.client.patch(
                    '/api/mobile/profile/',
                    {'avatar_url': bad_url},
                    format='json',
                )
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.profile.refresh_from_db()
                self.assertEqual(self.profile.avatar_id, 'preset_green')
                self.assertFalse(bool(self.profile.profile_picture))

    def test_in_app_change_password(self):
        bad_curr = self.client.post(
            '/api/mobile/auth/change-password/',
            {'current_password': 'wrong', 'new_password': 'NewStrongPassword999!'},
            format='json',
        )
        self.assertEqual(bad_curr.status_code, status.HTTP_400_BAD_REQUEST)

        ok = self.client.post(
            '/api/mobile/auth/change-password/',
            {'current_password': self.password, 'new_password': 'NewStrongPassword999!'},
            format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_200_OK)


class DepositSmsBackendControlTest(MobileAuthBaseTestCase):
    """Existing deposit SMS (SMSService) continues to obey SMS_BACKEND unchanged."""

    @override_settings(SMS_BACKEND='fake', DEBUG=False, SMS_ENABLED=True)
    @patch('savings.sms_service.requests.post')
    def test_sms_service_mocks_when_backend_is_fake_even_with_debug_false(self, mock_post):
        ok, _ = SMSService.send_sms('+256700123456', 'Deposit confirmation')
        self.assertTrue(ok)
        mock_post.assert_not_called()

    @override_settings(
        SMS_BACKEND='egosms',
        DEBUG=True,
        SMS_ENABLED=True,
        EGOSMS_USERNAME='u',
        EGOSMS_PASSWORD='p',
    )
    @patch('savings.sms_service.requests.post')
    def test_deposit_sms_still_calls_egosms_when_backend_is_egosms(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"Status": "OK", "Cost": 35, "MsgFollowUpUniqueCode": "123"}'
        mock_resp.json.return_value = {'Status': 'OK', 'Cost': 35, 'MsgFollowUpUniqueCode': '123'}
        mock_post.return_value = mock_resp

        profile = self._create_unactivated_member(username='dep_mem')
        ok, _ = SMSService.send_savings_notification(
            member=profile, amount=Decimal('50000.00'), date=date(2026, 8, 5)
        )
        self.assertTrue(ok)
        mock_post.assert_called_once()


class MobileAuthKillSwitchTest(MobileAuthBaseTestCase):
    def setUp(self):
        super().setUp()
        self.unactivated = self._create_unactivated_member(username='ks_new')
        self.activated = self._create_unactivated_member(
            username='ks_active', phone_number='+256700777888'
        )
        self.auth_data = self._activate_member(self.activated, 'MemberStrongPass123!')

    @override_settings(MOBILE_AUTH_ENABLED=False)
    def test_kill_switch_false_returns_404_on_all_mobile_routes_and_admin_code_routes(self):
        anon = APIClient()
        member_client = APIClient()
        member_client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.auth_data['token']}")

        routes = [
            (anon, 'post', '/api/mobile/auth/register/', {'user_id': self.unactivated.membership_id, 'username': 'ks_new', 'code': '123456', 'password': 'MemberStrongPass123!'}),
            (anon, 'post', '/api/mobile/auth/login/', {'username': 'ks_active', 'password': 'MemberStrongPass123!'}),
            (anon, 'post', '/api/mobile/auth/token/refresh/', {'refresh': self.auth_data['refresh']}),
            (member_client, 'post', '/api/mobile/auth/logout/', {'refresh': self.auth_data['refresh']}),
            (anon, 'post', '/api/mobile/auth/forgot-password/', {'user_id': self.activated.membership_id}),
            (anon, 'post', '/api/mobile/auth/verify-code/', {'user_id': self.activated.membership_id, 'code': '123456'}),
            (anon, 'post', '/api/mobile/auth/reset-password/', {'reset_token': '00000000-0000-0000-0000-000000000000', 'password': 'BrandNewPassword123!'}),
            (member_client, 'post', '/api/mobile/auth/change-password/', {'current_password': 'MemberStrongPass123!', 'new_password': 'BrandNewPassword123!'}),
            (member_client, 'get', '/api/mobile/profile/', None),
            (member_client, 'patch', '/api/mobile/profile/', {'avatar_id': 'preset_teal'}),
            (self.admin_client, 'post', f'/api/members/{self.unactivated.id}/issue-activation-code/', None),
            (anon, 'post', f'/api/members/{self.unactivated.id}/issue-activation-code/', None),
            (self.admin_client, 'post', f'/api/members/{self.activated.id}/issue-reset-code/', None),
            (self.admin_client, 'get', '/api/members/reset-requests/', None),
        ]

        for client, method, url, payload in routes:
            with self.subTest(method=method, url=url):
                fn = getattr(client, method)
                resp = fn(url, payload, format='json') if payload is not None else fn(url)
                self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

        # Existing admin endpoints remain completely unaffected
        self.assertEqual(self.admin_client.get('/api/members/').status_code, status.HTTP_200_OK)

    @override_settings(MOBILE_AUTH_ENABLED=True)
    def test_kill_switch_true_allows_mobile_routes_and_admin_code_routes(self):
        issued = self.admin_client.post(f'/api/members/{self.unactivated.id}/issue-activation-code/')
        self.assertEqual(issued.status_code, status.HTTP_200_OK)

        anon = APIClient()
        activated = anon.post(
            '/api/mobile/auth/register/',
            {
                'user_id': self.unactivated.membership_id,
                'username': 'ks_new',
                'code': issued.data['activation_code'],
                'password': 'MemberStrongPass123!',
            },
            format='json',
        )
        self.assertEqual(activated.status_code, status.HTTP_201_CREATED)

        member_client = APIClient()
        member_client.credentials(HTTP_AUTHORIZATION=f"Bearer {activated.data['token']}")
        self.assertEqual(member_client.get('/api/mobile/profile/').status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.admin_client.get('/api/members/reset-requests/').status_code,
            status.HTTP_200_OK,
        )

    def test_mobile_auth_enabled_env_parser_accepts_true_1_yes_in_any_case(self):
        from harvest_haven.settings import read_mobile_auth_enabled

        for raw in ('true', 'True', 'TRUE', 'tRuE', '1', 'yes', 'Yes', 'YES', ' true ', ' 1 ', ' YES '):
            with self.subTest(truthy=raw):
                self.assertTrue(read_mobile_auth_enabled({'MOBILE_AUTH_ENABLED': raw}))

        self.assertFalse(read_mobile_auth_enabled({}))
        for raw in ('', 'false', 'False', 'FALSE', '0', 'no', 'NO', '2', 'random'):
            with self.subTest(falsy=raw):
                self.assertFalse(read_mobile_auth_enabled({'MOBILE_AUTH_ENABLED': raw}))
