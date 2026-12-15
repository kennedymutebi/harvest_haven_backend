"""
Stage 0 Part (a) Django tests:
- SimpleJWT token_blacklist + LogoutView refresh-token revocation & rotation
- User.role assignment in SignUpSerializer and CreateMemberSerializer
- Conservative role backfill logic
- Read-only `audit_user_roles` management command
"""

from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from authentication.migrations import (
    __name__ as _migrations_pkg,  # noqa: F401
)
from authentication.models import Collector, MemberProfile, PendingApproval, User


class LogoutAndTokenBlacklistTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.password = 'AdminPass_Blacklist_123!'
        self.admin = User.objects.create_user(
            username='logout_admin',
            email='logout_admin@example.com',
            password=self.password,
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )

    def _login(self):
        resp = self.client.post(
            '/api/auth/login/',
            {'email': self.admin.email, 'password': self.password},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return resp.data['tokens']['access'], resp.data['tokens']['refresh']

    def test_logout_blacklists_refresh_token_with_refresh_token_key(self):
        access, refresh = self._login()
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        logout_resp = self.client.post(
            '/api/auth/logout/',
            {'refresh_token': refresh},
            format='json',
        )
        self.assertEqual(logout_resp.status_code, status.HTTP_200_OK)

        refresh_resp = APIClient().post(
            '/api/auth/token/refresh/',
            {'refresh': refresh},
            format='json',
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_blacklists_refresh_token_with_refresh_key(self):
        access, refresh = self._login()
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        logout_resp = self.client.post(
            '/api/auth/logout/',
            {'refresh': refresh},
            format='json',
        )
        self.assertEqual(logout_resp.status_code, status.HTTP_200_OK)

        refresh_resp = APIClient().post(
            '/api/auth/token/refresh/',
            {'refresh': refresh},
            format='json',
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_rejects_invalid_refresh_token(self):
        access, _ = self._login()
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        resp = self.client.post(
            '/api/auth/logout/',
            {'refresh_token': 'not-a-valid-jwt'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_token_refresh_rotates_and_blacklists_previous_token(self):
        _, refresh1 = self._login()

        rotate_resp = APIClient().post(
            '/api/auth/token/refresh/',
            {'refresh': refresh1},
            format='json',
        )
        self.assertEqual(rotate_resp.status_code, status.HTTP_200_OK)
        self.assertIn('access', rotate_resp.data)
        self.assertIn('refresh', rotate_resp.data)
        self.assertNotEqual(rotate_resp.data['refresh'], refresh1)

        reuse_resp = APIClient().post(
            '/api/auth/token/refresh/',
            {'refresh': refresh1},
            format='json',
        )
        self.assertEqual(reuse_resp.status_code, status.HTTP_401_UNAUTHORIZED)


class RoleAssignmentAndBackfillTest(TestCase):
    @patch('authentication.views.send_admin_approval_email')
    def test_signup_assigns_admin_role(self, _mock_email):
        resp = APIClient().post(
            '/api/auth/signup/',
            {
                'username': 'signup_admin',
                'email': 'signup_admin@example.com',
                'password': 'StrongPassword_123!',
                'password2': 'StrongPassword_123!',
                'first_name': 'Jane',
                'last_name': 'Admin',
                'phone_number': '+256700777888',
                'place_of_residence': 'Kampala',
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(username='signup_admin')
        self.assertEqual(user.role, User.Role.ADMIN)

    @patch('savings.sms_service.SMSService.send_welcome_sms', return_value=(True, 'ok'))
    def test_create_member_assigns_member_role_inactive_and_unusable_password(self, _mock_sms):
        admin = User.objects.create_user(
            username='creator_admin',
            email='creator@example.com',
            password='StrongPassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_active=True,
            is_admin_approved=True,
        )
        collector = Collector.objects.create(name='North Team', created_by=admin)
        client = APIClient()
        client.force_authenticate(user=admin)

        resp = client.post(
            '/api/members/',
            {
                'first_name': 'Grace',
                'last_name': 'Namono',
                'phone_number': '0752682559',
                'collector': collector.id,
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        profile = MemberProfile.objects.select_related('user').get(id=resp.data['id'])
        self.assertEqual(profile.user.role, User.Role.MEMBER)
        self.assertFalse(profile.user.is_active)
        self.assertFalse(profile.user.has_usable_password())

    def test_conservative_backfill_function_classifies_users_accurately(self):
        from importlib import import_module

        mig = import_module('authentication.migrations.0008_backfill_user_roles')

        superuser = User.objects.create_user(
            username='su', email='su@example.com', password='StrongPassword_123!',
            is_superuser=True, is_staff=True, role=User.Role.MEMBER,
        )
        pending_user = User.objects.create_user(
            username='pend', email='pend@example.com', password='StrongPassword_123!',
            is_staff=False, is_superuser=False, role=User.Role.MEMBER,
        )
        PendingApproval.objects.create(user=pending_user)

        # Field member with is_admin_approved=True (like CreateMemberSerializer)
        # MUST remain role='member'!
        field_member = User.objects.create(
            username='field_mem', email=None, is_admin_approved=True,
            is_active=False, is_staff=False, is_superuser=False, role=User.Role.ADMIN,
        )
        field_member.set_unusable_password()
        field_member.save()

        mig.backfill_user_roles(apps, None)

        superuser.refresh_from_db()
        pending_user.refresh_from_db()
        field_member.refresh_from_db()

        self.assertEqual(superuser.role, User.Role.ADMIN)
        self.assertEqual(pending_user.role, User.Role.ADMIN)
        self.assertEqual(field_member.role, User.Role.MEMBER)


class AuditUserRolesCommandTest(TestCase):
    def test_clean_database_passes_strict_audit(self):
        User.objects.create_user(
            username='su_admin',
            email='su_admin@example.com',
            password='StrongPassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        mem = User.objects.create(
            username='clean_member',
            email=None,
            role=User.Role.MEMBER,
            is_active=False,
            is_admin_approved=True,
        )
        mem.set_unusable_password()
        mem.save()
        MemberProfile.objects.create(user=mem)

        out = StringIO()
        call_command('audit_user_roles', '--strict', stdout=out)
        output = out.getvalue()
        self.assertIn('Audit clean: no anomalies detected.', output)

    def test_flags_admin_without_staff_and_member_with_email(self):
        User.objects.create_user(
            username='non_staff_admin',
            email='nsa@example.com',
            password='StrongPassword_123!',
            role=User.Role.ADMIN,
            is_staff=False,
            is_superuser=False,
            is_active=True,
            is_admin_approved=True,
        )
        mem_with_email = User.objects.create(
            username='emailed_member',
            email='emailed@example.com',
            role=User.Role.MEMBER,
            is_active=False,
            is_admin_approved=True,
        )
        mem_with_email.set_unusable_password()
        mem_with_email.save()

        out = StringIO()
        call_command('audit_user_roles', stdout=out)
        output = out.getvalue()
        self.assertIn("username='non_staff_admin'", output)
        self.assertIn("username='emailed_member'", output)

        with self.assertRaises(CommandError):
            call_command('audit_user_roles', '--strict', stdout=StringIO())


# ============================================================================
# Stage 0 Part (b) Tests — Permissions, ApproveUserView, Throttling, Security
# ============================================================================

class MemberBlockedFromAllAdminEndpointsTest(TestCase):
    """A real member JWT must receive 403 Forbidden on every admin endpoint group."""

    def setUp(self):
        from datetime import date
        from decimal import Decimal
        from rest_framework_simplejwt.tokens import RefreshToken
        from savings.models import SavingsCycle, SavingsEntry

        self.admin = User.objects.create_user(
            username='staff_admin',
            email='staff_admin@example.com',
            password='AdminPassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.collector = Collector.objects.create(name='East Team', created_by=self.admin)

        self.member_user = User.objects.create_user(
            username='mobile_member',
            email='member@example.com',
            password='MemberPassword_123!',
            role=User.Role.MEMBER,
            is_staff=False,
            is_superuser=False,
            is_active=True,
            is_admin_approved=True,
        )
        self.member = MemberProfile.objects.create(
            user=self.member_user,
            collector=self.collector,
            registered_by=self.admin,
        )

        self.cycle = SavingsCycle.objects.create(
            name='August 2026',
            start_date=date(2026, 8, 1),
            status='active',
        )
        SavingsEntry.objects.create(
            member=self.member,
            cycle=self.cycle,
            amount=Decimal('50000.00'),
            date=date(2026, 8, 5),
            created_by=self.admin,
        )

        pending_user = User.objects.create_user(
            username='waiting_admin',
            email='waiting@example.com',
            password='WaitingPassword_123!',
            role=User.Role.ADMIN,
            is_admin_approved=False,
        )
        self.pending = PendingApproval.objects.create(user=pending_user)

        access_token = str(RefreshToken.for_user(self.member_user).access_token)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')

    def test_member_jwt_gets_403_on_all_admin_endpoint_groups(self):
        endpoints = [
            ('get', '/api/members/', None),
            ('post', '/api/members/', {'first_name': 'X', 'last_name': 'Y', 'collector': self.collector.id}),
            ('get', f'/api/members/{self.member.id}/', None),
            ('get', f'/api/members/{self.member.id}/savings/', None),
            ('get', '/api/cycles/', None),
            ('post', '/api/cycles/', {'start_date': '2026-09-01', 'status': 'upcoming'}),
            ('get', '/api/cycles/active/', None),
            ('post', f'/api/cycles/{self.cycle.id}/close/', {}),
            ('get', f'/api/cycles/{self.cycle.id}/close_preview/', None),
            ('get', '/api/cycles/statistics/', None),
            ('get', '/api/dashboard/stats/', None),
            ('get', '/api/dashboard/trends/', None),
            ('get', '/api/dashboard/weekly-deposits/', None),
            ('get', '/api/dashboard/transactions/recent/', None),
            ('get', '/api/dashboard/top-savers/', None),
            ('get', '/api/savings/', None),
            ('post', '/api/savings/', {'member': self.member.id, 'amount': '5000', 'date': '2026-08-10'}),
            ('post', '/api/savings/late-entry/', {'member': self.member.id, 'amount': '5000', 'date': '2026-08-10', 'cycle': self.cycle.id}),
            ('get', '/api/savings/withdrawals/', None),
            ('post', '/api/savings/withdrawals/', {'member': self.member.id, 'amount': '5000', 'date': '2026-08-10'}),
            ('get', '/api/savings/view-savings/members/', None),
            ('get', f'/api/savings/view-savings/members/{self.member.id}/', None),
            ('get', f'/api/savings/view-savings/members/{self.member.id}/history/', None),
            ('get', '/api/savings/profit/', None),
            ('get', f'/api/savings/members/{self.member.id}/profit/', None),
            ('get', '/api/savings/members/search/?q=a', None),
            ('get', f'/api/savings/collectors/{self.collector.id}/summary/', None),
            ('get', '/api/savings/export/cycle/', None),
            ('get', f'/api/savings/export/member/{self.member.id}/', None),
            ('get', f'/api/savings/export/collector/{self.collector.id}/', None),
            ('get', '/api/savings/export/collectors/', None),
            ('get', '/api/savings/export/cycle/pdf/', None),
            ('get', f'/api/savings/export/member/{self.member.id}/pdf/', None),
            ('get', f'/api/savings/export/collector/{self.collector.id}/pdf/', None),
            ('get', '/api/savings/report-data/cycle/', None),
            ('get', f'/api/savings/report-data/member/{self.member.id}/', None),
            ('get', f'/api/savings/report-data/collector/{self.collector.id}/', None),
            ('get', '/api/savings/report-data/collectors/', None),
            ('get', '/api/auth/collectors/', None),
            ('post', '/api/auth/collectors/', {'name': 'Rogue Team'}),
            ('get', f'/api/auth/collectors/{self.collector.id}/members/', None),
            ('post', f'/api/auth/approve-user/{self.pending.approval_token}/', {'action': 'approve'}),
        ]

        for method, path, payload in endpoints:
            with self.subTest(method=method.upper(), path=path):
                fn = getattr(self.client, method)
                resp = fn(path, payload, format='json') if payload is not None else fn(path)
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)


class AdminWebLoginAndRoleMethodsTest(TestCase):
    def setUp(self):
        self.admin_password = 'AdminWebLogin_123!'
        self.admin = User.objects.create_user(
            username='web_admin',
            email='web_admin@example.com',
            password=self.admin_password,
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.member_password = 'MemberWebLogin_123!'
        self.member = User.objects.create_user(
            username='emailed_member_login',
            email='emailed_member_login@example.com',
            password=self.member_password,
            role=User.Role.MEMBER,
            is_staff=False,
            is_superuser=False,
            is_active=True,
            is_admin_approved=True,
        )
        MemberProfile.objects.create(user=self.member)

    def test_admin_web_login_works_and_accesses_admin_endpoints(self):
        client = APIClient()
        resp = client.post(
            '/api/auth/login/',
            {'email': self.admin.email, 'password': self.admin_password},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['user']['role'], User.Role.ADMIN)
        access = resp.data['tokens']['access']
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        for path in ('/api/members/', '/api/cycles/', '/api/dashboard/stats/', '/api/savings/', '/api/auth/collectors/'):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, status.HTTP_200_OK)

    def test_member_account_rejected_at_admin_login(self):
        resp = APIClient().post(
            '/api/auth/login/',
            {'email': self.member.email, 'password': self.member_password},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_is_member_and_can_login_use_explicit_role_not_email_is_none(self):
        # Member with an email is still a member
        self.assertTrue(self.member.is_member())
        self.assertFalse(self.member.is_admin())
        self.assertTrue(self.member.can_login())

        # Admin even with a MemberProfile is NOT a member
        MemberProfile.objects.create(user=self.admin)
        self.assertFalse(self.admin.is_member())
        self.assertTrue(self.admin.is_admin())
        self.assertTrue(self.admin.can_login())


class ApproveUserViewSecurityTest(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_approver',
            email='staff_approver@example.com',
            password='StaffPassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.non_staff_admin = User.objects.create_user(
            username='plain_admin',
            email='plain_admin@example.com',
            password='PlainPassword_123!',
            role=User.Role.ADMIN,
            is_staff=False,
            is_superuser=False,
            is_active=True,
            is_admin_approved=True,
        )
        self.member = User.objects.create_user(
            username='member_caller',
            email=None,
            password='MemberPassword_123!',
            role=User.Role.MEMBER,
            is_active=True,
        )
        self.applicant = User.objects.create_user(
            username='applicant',
            email='applicant@example.com',
            password='ApplicantPassword_123!',
            first_name='Sam',
            last_name='Kato',
            role=User.Role.ADMIN,
            is_active=True,
            is_admin_approved=False,
        )
        MemberProfile.objects.create(user=self.applicant, place_of_residence='Kampala')
        self.approval = PendingApproval.objects.create(user=self.applicant)
        self.url = f'/api/auth/approve-user/{self.approval.approval_token}/'

    def test_get_is_rejected_with_405_and_does_not_mutate_state(self):
        client = APIClient()
        client.force_authenticate(user=self.staff)
        resp = client.get(f'{self.url}?action=approve')
        self.assertEqual(resp.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.status, 'pending')

    def test_anonymous_post_rejected_with_401(self):
        resp = APIClient().post(self.url, {'action': 'approve'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_member_and_non_staff_admin_post_rejected_with_403(self):
        for caller in (self.member, self.non_staff_admin):
            with self.subTest(caller=caller.username):
                client = APIClient()
                client.force_authenticate(user=caller)
                resp = client.post(self.url, {'action': 'approve'}, format='json')
                self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    @patch('authentication.views.send_approval_status_email')
    def test_staff_post_approves_and_records_authenticated_reviewer(self, mock_email):
        client = APIClient()
        client.force_authenticate(user=self.staff)
        resp = client.post(
            f'{self.url}?admin_email=spoofed@evil.com',
            {'action': 'approve'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.approval.refresh_from_db()
        self.applicant.refresh_from_db()
        self.assertEqual(self.approval.status, 'approved')
        self.assertEqual(self.approval.reviewed_by, self.staff.email)
        self.assertTrue(self.applicant.is_admin_approved)
        self.assertEqual(self.applicant.role, User.Role.ADMIN)
        mock_email.assert_called_once()

    @patch('authentication.views.send_approval_status_email')
    def test_staff_post_rejects_with_reason_and_prevents_reuse(self, mock_email):
        client = APIClient()
        client.force_authenticate(user=self.staff)
        resp = client.post(
            self.url,
            {'action': 'reject', 'reason': 'Not a SACCO officer'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.status, 'rejected')
        self.assertEqual(self.approval.rejection_reason, 'Not a SACCO officer')
        self.assertEqual(self.approval.reviewed_by, self.staff.email)
        mock_email.assert_called_once()

        # Replaying same token returns 404
        replay = client.post(self.url, {'action': 'approve'}, format='json')
        self.assertEqual(replay.status_code, status.HTTP_404_NOT_FOUND)

    def test_approval_email_links_to_django_admin_not_unauthenticated_get_endpoint(self):
        from django.core import mail
        from django.test import override_settings
        from authentication.utils import send_admin_approval_email

        with override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            send_admin_approval_email(self.applicant, self.approval)
            self.assertEqual(len(mail.outbox), 1)
            msg = mail.outbox[0]
            html_body = msg.alternatives[0][0]
            self.assertNotIn('/api/auth/approve-user/', msg.body)
            self.assertNotIn('/api/auth/approve-user/', html_body)
            self.assertIn('/admin/authentication/pendingapproval/', msg.body)
            self.assertIn('/admin/authentication/pendingapproval/', html_body)


class ThrottlingAndEnumerationProtectionTest(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.admin = User.objects.create_user(
            username='throttle_admin',
            email='throttle_admin@example.com',
            password='ThrottlePassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_active=True,
            is_admin_approved=True,
        )

    @patch('authentication.views.send_password_reset_email')
    def test_forgot_password_does_not_enumerate_unknown_emails(self, mock_email):
        client = APIClient()
        known = client.post(
            '/api/auth/forgot-password/',
            {'email': self.admin.email},
            format='json',
        )
        unknown = client.post(
            '/api/auth/forgot-password/',
            {'email': 'does_not_exist@example.com'},
            format='json',
        )
        self.assertEqual(known.status_code, status.HTTP_200_OK)
        self.assertEqual(unknown.status_code, status.HTTP_200_OK)
        self.assertEqual(known.data, unknown.data)
        mock_email.assert_called_once()

    def test_login_and_password_reset_throttling_enforced_when_configured(self):
        from django.core.cache import cache
        from rest_framework.throttling import ScopedRateThrottle

        cache.clear()
        with patch.dict(
            ScopedRateThrottle.THROTTLE_RATES,
            {'login': '2/min', 'password_reset': '2/min'},
        ):
            client = APIClient()
            for _ in range(2):
                r = client.post(
                    '/api/auth/login/',
                    {'email': self.admin.email, 'password': 'wrong-password'},
                    format='json',
                )
                self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
            r3 = client.post(
                '/api/auth/login/',
                {'email': self.admin.email, 'password': 'wrong-password'},
                format='json',
            )
            self.assertEqual(r3.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

            for _ in range(2):
                r = client.post(
                    '/api/auth/forgot-password/',
                    {'email': 'unknown@example.com'},
                    format='json',
                )
                self.assertEqual(r.status_code, status.HTTP_200_OK)
            r3_reset = client.post(
                '/api/auth/forgot-password/',
                {'email': 'unknown@example.com'},
                format='json',
            )
            self.assertEqual(r3_reset.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class MembersErrorHandlingSecurityTest(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.admin = User.objects.create_user(
            username='err_admin',
            email='err_admin@example.com',
            password='ErrPassword_123!',
            role=User.Role.ADMIN,
            is_staff=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_missing_member_returns_404_not_500(self):
        resp = self.client.get('/api/members/999999/')
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_invalid_member_create_returns_400_not_500(self):
        resp = self.client.post('/api/members/', {'first_name': ''}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('members.views.MemberViewSet.get_queryset', side_effect=RuntimeError('secret-db-internal-detail'))
    def test_unexpected_exception_does_not_leak_str_e(self, _mock_qs):
        resp = self.client.get('/api/members/')
        self.assertEqual(resp.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertNotIn('secret-db-internal-detail', str(resp.data))

