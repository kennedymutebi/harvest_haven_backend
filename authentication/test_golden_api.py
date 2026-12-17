"""
Golden API regression tests for existing Harvest Haven backend endpoints.

Captures current HTTP status codes and JSON response shapes (keys & structure,
no hardcoded secrets) across authentication, members, cycles, dashboard, and
savings BEFORE Stage 0 security/auth changes and future clean-architecture
refactors.

Run:
    python manage.py test authentication.test_golden_api --verbosity=2
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from authentication.models import (
    Collector,
    MemberProfile,
    PasswordResetToken,
    PendingApproval,
    User,
)
from savings.models import SavingsCycle, SavingsEntry


TEST_CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}


@override_settings(
    CACHES=TEST_CACHES,
    SESSION_ENGINE='django.contrib.sessions.backends.db',
)
class GoldenAPIBaselineTest(TestCase):
    """Status-code and JSON-key contract tests for all existing endpoints."""

    def setUp(self):
        self.client = APIClient()
        self.admin_password = 'AdminPass_Golden_123!'
        self.admin = User.objects.create_user(
            username='golden_admin',
            email='golden_admin@example.com',
            password=self.admin_password,
            first_name='Admin',
            last_name='User',
            is_staff=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.client.force_authenticate(user=self.admin)

        self.collector = Collector.objects.create(
            name='Golden Team',
            phone_number='+256700111222',
            created_by=self.admin,
        )

        member_user = User.objects.create(
            username='golden_member',
            email=None,
            first_name='Alice',
            last_name='Nakato',
            phone_number='+256700333444',
            is_admin_approved=True,
            is_active=False,
        )
        member_user.set_unusable_password()
        member_user.save()

        self.member = MemberProfile.objects.create(
            user=member_user,
            place_of_residence='Kampala',
            registered_by=self.admin,
            collector=self.collector,
        )

        self.closed_cycle = SavingsCycle.objects.create(
            name='July 2026',
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 31),
            status='closed',
        )
        self.active_cycle = SavingsCycle.objects.create(
            name='August 2026',
            start_date=date(2026, 8, 1),
            status='active',
        )
        self.entry_old = SavingsEntry.objects.create(
            member=self.member,
            cycle=self.closed_cycle,
            amount=Decimal('120000.00'),
            date=date(2026, 7, 10),
            created_by=self.admin,
        )
        self.entry_current = SavingsEntry.objects.create(
            member=self.member,
            cycle=self.active_cycle,
            amount=Decimal('50000.00'),
            date=date(2026, 8, 5),
            created_by=self.admin,
        )

    # ------------------------------------------------------------------
    # Authentication endpoints
    # ------------------------------------------------------------------

    def test_auth_login_golden_shape(self):
        anon = APIClient()
        resp = anon.post(
            '/api/auth/login/',
            {'email': self.admin.email, 'password': self.admin_password},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(resp.data.keys()), {'user', 'message', 'tokens'})
        self.assertEqual(set(resp.data['tokens'].keys()), {'access', 'refresh'})
        self.assertTrue(resp.data['tokens']['access'])
        self.assertTrue(resp.data['tokens']['refresh'])
        self.assertTrue(
            {
                'id', 'username', 'email', 'first_name', 'last_name',
                'phone_number', 'date_joined', 'is_admin_approved', 'profile',
            }.issubset(set(resp.data['user'].keys()))
        )

    def test_auth_login_rejects_unapproved_user(self):
        unapproved = User.objects.create_user(
            username='pending_admin',
            email='pending@example.com',
            password='PendingPass_123!',
            is_active=True,
            is_admin_approved=False,
        )
        resp = APIClient().post(
            '/api/auth/login/',
            {'email': unapproved.email, 'password': 'PendingPass_123!'},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('authentication.views.send_admin_approval_email')
    def test_auth_signup_golden_shape(self, mock_email):
        resp = APIClient().post(
            '/api/auth/signup/',
            {
                'username': 'new_admin',
                'email': 'new_admin@example.com',
                'password': 'StrongPassword_123!',
                'password2': 'StrongPassword_123!',
                'first_name': 'New',
                'last_name': 'Admin',
                'phone_number': '+256700555666',
                'place_of_residence': 'Entebbe',
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(set(resp.data.keys()), {'message', 'user'})
        self.assertFalse(resp.data['user']['is_admin_approved'])
        self.assertTrue(PendingApproval.objects.filter(user__email='new_admin@example.com').exists())
        mock_email.assert_called_once()

    def test_auth_check_status_golden_shape(self):
        resp = APIClient().post(
            '/api/auth/check-status/',
            {'email': self.admin.email},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(resp.data.keys()),
            {'email', 'is_admin_approved', 'can_login', 'approval_status', 'message'},
        )

    def test_auth_profile_get_and_patch_golden_shape(self):
        resp = self.client.get('/api/auth/profile/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(
            {
                'id', 'username', 'email', 'first_name', 'last_name',
                'phone_number', 'date_joined', 'is_admin_approved', 'profile',
            }.issubset(set(resp.data.keys()))
        )

        patch_resp = self.client.patch(
            '/api/auth/profile/',
            {'first_name': 'UpdatedAdmin'},
            format='json',
        )
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data['first_name'], 'UpdatedAdmin')

    def test_auth_change_password_golden_shape(self):
        resp = self.client.post(
            '/api/auth/change-password/',
            {
                'old_password': self.admin_password,
                'new_password': 'NewStrongPassword_456!',
                'new_password2': 'NewStrongPassword_456!',
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(resp.data.keys()), {'message'})

    @patch('authentication.views.send_password_reset_email')
    def test_auth_password_reset_flow_golden_shape(self, mock_email):
        req_resp = APIClient().post(
            '/api/auth/forgot-password/',
            {'email': self.admin.email},
            format='json',
        )
        self.assertEqual(req_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(req_resp.data.keys()), {'message'})
        mock_email.assert_called_once()

        token = PasswordResetToken.objects.filter(user=self.admin, is_used=False).first()
        self.assertIsNotNone(token)

        confirm_resp = APIClient().post(
            '/api/auth/reset-password/confirm/',
            {
                'token': str(token.token),
                'new_password': 'ResetPassword_789!',
                'confirm_password': 'ResetPassword_789!',
            },
            format='json',
        )
        self.assertEqual(confirm_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(confirm_resp.data.keys()), {'message'})

    def test_auth_collectors_golden_shape(self):
        list_resp = self.client.get('/api/auth/collectors/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        rows = list_resp.data['results'] if isinstance(list_resp.data, dict) else list_resp.data
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            set(rows[0].keys()),
            {'id', 'name', 'phone_number', 'is_active', 'created_at', 'members_count'},
        )

        members_resp = self.client.get(f'/api/auth/collectors/{self.collector.id}/members/')
        self.assertEqual(members_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(members_resp.data.keys()), {'collector', 'count', 'results'})
        self.assertEqual(
            set(members_resp.data['results'][0].keys()),
            {'id', 'name', 'membership_id', 'phone_number', 'is_active_member', 'collector_id'},
        )

    # ------------------------------------------------------------------
    # Members endpoints
    # ------------------------------------------------------------------

    def test_members_list_retrieve_and_savings_golden_shape(self):
        list_resp = self.client.get('/api/members/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(list_resp.data.keys()), {'count', 'next', 'previous', 'results'})
        self.assertEqual(
            set(list_resp.data['results'][0].keys()),
            {
                'id', 'membership_id', 'username', 'full_name', 'email', 'phone_number',
                'place_of_residence', 'date_joined', 'total_savings',
                'total_withdrawn', 'current_balance', 'is_active_member',
                'registered_by', 'collector_id', 'collector_name',
            },
        )

        detail_resp = self.client.get(f'/api/members/{self.member.id}/')
        self.assertEqual(detail_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(detail_resp.data.keys()),
            {
                'id', 'membership_id', 'username', 'email', 'first_name', 'last_name',
                'full_name', 'phone_number', 'place_of_residence', 'date_joined',
                'profile_picture', 'is_active_member', 'date_of_birth',
                'national_id', 'emergency_contact_name', 'emergency_contact_phone',
                'total_savings', 'current_balance', 'total_withdrawn',
                'total_savings_lifetime', 'total_withdrawn_lifetime',
                'registered_by', 'registered_by_name', 'collector_id',
                'collector_name', 'created_at', 'updated_at',
            },
        )

        savings_resp = self.client.get(f'/api/members/{self.member.id}/savings/')
        self.assertEqual(savings_resp.status_code, status.HTTP_200_OK)
        self.assertIsInstance(savings_resp.data, list)
        self.assertEqual(len(savings_resp.data), 2)

    @patch('savings.sms_service.SMSService.send_welcome_sms', return_value=(True, 'mocked'))
    def test_members_create_golden_shape(self, _mock_sms):
        resp = self.client.post(
            '/api/members/',
            {
                'first_name': 'Brian',
                'last_name': 'Kato',
                'phone_number': '0752682559',
                'place_of_residence': 'Wakiso',
                'collector': self.collector.id,
            },
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIn('membership_id', resp.data)
        self.assertEqual(resp.data['username'], 'briankato')
        self.assertEqual(resp.data['collector_id'], self.collector.id)

    # ------------------------------------------------------------------
    # Cycles endpoints
    # ------------------------------------------------------------------

    def test_cycles_endpoints_golden_shape(self):
        cycle_keys = {
            'id', 'name', 'start_date', 'end_date', 'status',
            'interest_rate', 'total_savings', 'total_withdrawals',
            'closing_balance', 'total_profit', 'member_count',
            'created_at', 'updated_at',
        }

        list_resp = self.client.get('/api/cycles/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(list_resp.data[0].keys()), cycle_keys)

        active_resp = self.client.get('/api/cycles/active/')
        self.assertEqual(active_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(active_resp.data.keys()), cycle_keys)

        preview_resp = self.client.get(f'/api/cycles/{self.active_cycle.id}/close_preview/')
        self.assertEqual(preview_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(preview_resp.data.keys()),
            {
                'cycle', 'opening_balance', 'total_saved', 'total_withdrawn',
                'closing_balance', 'total_fees', 'members_count',
            },
        )

        stats_resp = self.client.get('/api/cycles/statistics/')
        self.assertEqual(stats_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(stats_resp.data.keys()), {'total', 'active', 'upcoming', 'closed'})

    # ------------------------------------------------------------------
    # Dashboard endpoints
    # ------------------------------------------------------------------

    @patch('django.utils.timezone.localdate', return_value=date(2026, 8, 10))
    def test_dashboard_endpoints_golden_shape(self, _mock_today):
        stats_resp = self.client.get('/api/dashboard/stats/')
        self.assertEqual(stats_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(stats_resp.data.keys()),
            {
                'total_savings', 'total_profit', 'profit_margin',
                'active_members', 'new_members_this_month',
                'growth_percentage', 'current_cycle',
            },
        )

        trends_resp = self.client.get('/api/dashboard/trends/')
        self.assertEqual(trends_resp.status_code, status.HTTP_200_OK)
        self.assertIsInstance(trends_resp.data, list)

        weekly_resp = self.client.get('/api/dashboard/weekly-deposits/')
        self.assertEqual(weekly_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(weekly_resp.data), 7)
        self.assertEqual(set(weekly_resp.data[0].keys()), {'day', 'amount', 'deposits'})

        recent_resp = self.client.get('/api/dashboard/transactions/recent/')
        self.assertEqual(recent_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(recent_resp.data[0].keys()),
            {'member', 'type', 'amount', 'status', 'date', 'comment'},
        )

        top_resp = self.client.get('/api/dashboard/top-savers/')
        self.assertEqual(top_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(top_resp.data[0].keys()), {'rank', 'name', 'total_savings'})

    # ------------------------------------------------------------------
    # Savings, Withdrawals, Profit & Report JSON endpoints
    # ------------------------------------------------------------------

    @patch('django.utils.timezone.localdate', return_value=date(2026, 8, 10))
    def test_savings_entries_and_withdrawals_golden_shape(self, _mock_today):
        entries_resp = self.client.get('/api/savings/')
        self.assertEqual(entries_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(entries_resp.data[0].keys()),
            {
                'id', 'member', 'member_id', 'member_name', 'cycle',
                'cycle_name', 'cycle_status', 'amount', 'withdrawn_amount',
                'remaining_amount', 'date', 'comment', 'is_late_entry',
                'is_withdrawn_from', 'created_at', 'updated_at',
            },
        )

        withdraw_resp = self.client.post(
            '/api/savings/withdrawals/',
            {
                'member': self.member.id,
                'amount': '20000.00',
                'date': '2026-08-10',
                'reason': 'Golden test',
            },
            format='json',
        )
        self.assertEqual(withdraw_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            set(withdraw_resp.data.keys()),
            {
                'id', 'member', 'member_id', 'member_name', 'cycle', 'cycle_name',
                'amount', 'date', 'reason', 'allocations', 'created_by', 'created_at',
            },
        )

    def test_view_savings_profit_and_reports_golden_shape(self):
        list_resp = self.client.get('/api/savings/view-savings/members/')
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(list_resp.data.keys()), {'members', 'total_count', 'cycle_name'})

        detail_resp = self.client.get(f'/api/savings/view-savings/members/{self.member.id}/')
        self.assertEqual(detail_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(detail_resp.data.keys()),
            {
                'member', 'cycle', 'total_lifetime', 'total_withdrawn_lifetime',
                'net_balance_lifetime', 'net_balance', 'total_this_month',
                'total_withdrawn_this_month', 'balance_this_month',
                'carry_forward', 'brought_forward', 'monthly_charge',
                'collected_this_month', 'entries_count', 'entries', 'withdrawals',
            },
        )

        history_resp = self.client.get(f'/api/savings/view-savings/members/{self.member.id}/history/')
        self.assertEqual(history_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(history_resp.data.keys()), {'member', 'grand_total', 'total_cycles', 'history'})

        cycle_profit = self.client.get('/api/savings/profit/')
        self.assertEqual(cycle_profit.status_code, status.HTTP_200_OK)
        self.assertEqual(set(cycle_profit.data.keys()), {'cycle', 'total_profit', 'members_charged', 'results'})

        member_profit = self.client.get(f'/api/savings/members/{self.member.id}/profit/')
        self.assertEqual(member_profit.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(member_profit.data.keys()),
            {'member_id', 'member_name', 'membership_id', 'cycle', 'collected_this_month', 'charge'},
        )

        search_resp = self.client.get('/api/savings/members/search/?q=Alice')
        self.assertEqual(search_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(set(search_resp.data.keys()), {'results', 'count'})

        collector_sum = self.client.get(f'/api/savings/collectors/{self.collector.id}/summary/')
        self.assertEqual(collector_sum.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(collector_sum.data.keys()),
            {
                'collector', 'period', 'total_saved', 'total_withdrawn',
                'net_balance', 'total_profit', 'members_count', 'entries_count',
            },
        )

        report_cycle = self.client.get('/api/savings/report-data/cycle/')
        self.assertEqual(report_cycle.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(report_cycle.data.keys()),
            {'cycle_name', 'start_date', 'end_date', 'status', 'members'},
        )

        report_member = self.client.get(f'/api/savings/report-data/member/{self.member.id}/')
        self.assertEqual(report_member.status_code, status.HTTP_200_OK)
        self.assertEqual(set(report_member.data.keys()), {'member_name', 'membership_id', 'history'})

        report_collector = self.client.get(f'/api/savings/report-data/collector/{self.collector.id}/')
        self.assertEqual(report_collector.status_code, status.HTTP_200_OK)
        self.assertEqual(
            set(report_collector.data.keys()),
            {
                'collector_name', 'cycle_name', 'member_count', 'total_savings',
                'total_withdrawals', 'total_balance', 'amount_to_be_returned',
                'amount_carried_forward',
            },
        )

        report_all_collectors = self.client.get('/api/savings/report-data/collectors/')
        self.assertEqual(report_all_collectors.status_code, status.HTTP_200_OK)
        self.assertEqual(set(report_all_collectors.data.keys()), {'cycle_name', 'collectors'})
