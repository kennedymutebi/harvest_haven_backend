"""Tests for admin dashboard stats, balance accuracy, recent transactions, trends, and cache invalidation."""

from __future__ import annotations

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from authentication.models import MemberProfile, User
from savings.models import SavingsCycle, SavingsEntry


class DashboardAccuracyTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='dash_admin',
            email='dash_admin@example.com',
            password='StrongPassword123!',
            first_name='Admin',
            last_name='Dash',
            role='admin',
            is_active=True,
            is_staff=True,
            is_admin_approved=True,
        )
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.admin)}'
        )

        # Member 1 (registered by admin)
        u1 = User(
            username='dash_m1',
            email=None,
            first_name='Alice',
            last_name='One',
            role='member',
            is_active=True,
        )
        u1.set_password('StrongPassword123!')
        u1.save()
        self.member1 = MemberProfile.objects.create(
            user=u1,
            registered_by=self.admin,
            is_active_member=True,
        )

        # Member 2 (no collector, different registrar)
        other_admin = User.objects.create_user(
            username='dash_admin_2',
            email='dash_admin_2@example.com',
            password='StrongPassword123!',
            first_name='Other',
            last_name='Admin',
            role='admin',
            is_active=True,
            is_staff=True,
            is_admin_approved=True,
        )
        u2 = User(
            username='dash_m2',
            email=None,
            first_name='Bob',
            last_name='Two',
            role='member',
            is_active=True,
        )
        u2.set_password('StrongPassword123!')
        u2.save()
        self.member2 = MemberProfile.objects.create(
            user=u2,
            registered_by=other_admin,
            collector=None,
            is_active_member=True,
        )

        self.prev_cycle = SavingsCycle.objects.create(
            name='November 2026',
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
            status='closed',
        )
        self.active_cycle = SavingsCycle.objects.create(
            name='December 2026',
            start_date=date(2026, 12, 1),
            end_date=None,
            status='active',
        )

    def test_dashboard_totals_equal_sum_of_real_records_after_deposits_and_withdrawals(self):
        # Previous cycle savings: 100,000 for member1
        SavingsEntry.objects.create(
            member=self.member1,
            cycle=self.prev_cycle,
            amount=Decimal('100000.00'),
            date=date(2026, 11, 15),
        )

        # Active cycle deposits via real API (50,000 for member1 + 30,000 for member2)
        r1 = self.client.post(
            '/api/savings/',
            {'member': self.member1.id, 'amount': '50000.00', 'date': '2026-12-10', 'send_sms': False},
            format='json',
        )
        self.assertEqual(r1.status_code, 201)
        r2 = self.client.post(
            '/api/savings/',
            {'member': self.member2.id, 'amount': '30000.00', 'date': '2026-12-12', 'send_sms': False},
            format='json',
        )
        self.assertEqual(r2.status_code, 201)

        # FIFO withdrawal of 40,000 for member1 (draws from November's 100,000 -> leaves 60,000 B/F)
        rw = self.client.post(
            '/api/savings/withdrawals/',
            {'member': self.member1.id, 'amount': '40000.00', 'date': '2026-12-16', 'reason': 'School'},
            format='json',
        )
        self.assertEqual(rw.status_code, 201)

        stats_res = self.client.get('/api/dashboard/stats/')
        self.assertEqual(stats_res.status_code, 200)
        self.assertEqual(stats_res.data['total_savings'], 80000.0)

        res = self.client.get('/api/dashboard/balances/')
        self.assertEqual(res.status_code, 200)
        data = res.data

        # Gross deposits in active cycle = 50,000 + 30,000 = 80,000
        self.assertEqual(data['savings_this_month'], 80000.0)
        # Gross withdrawals in active cycle = 40,000
        self.assertEqual(data['withdrawn_this_month'], 40000.0)
        # Brought forward = 100,000 - 40,000 = 60,000
        self.assertEqual(data['brought_forward'], 60000.0)
        # Net this month = 80,000
        self.assertEqual(data['net_this_month'], 80000.0)
        # Lifetime balance = 60,000 + 80,000 = 140,000 == Sum(amount - withdrawn_amount)
        self.assertEqual(data['lifetime_savings'], 140000.0)
        self.assertEqual(
            data['brought_forward'] + data['net_this_month'],
            data['lifetime_savings'],
        )

    def test_recent_transactions_includes_both_deposits_and_withdrawals(self):
        # Past-month deposit in November must NOT leak into December's default recent list
        SavingsEntry.objects.create(
            member=self.member1,
            cycle=self.prev_cycle,
            amount=Decimal('99000.00'),
            date=date(2026, 11, 20),
        )
        self.client.post(
            '/api/savings/',
            {'member': self.member1.id, 'amount': '25000.00', 'date': '2026-12-10', 'send_sms': False},
            format='json',
        )
        self.client.post(
            '/api/savings/withdrawals/',
            {'member': self.member1.id, 'amount': '10000.00', 'date': '2026-12-16', 'reason': 'Emergency'},
            format='json',
        )

        # 2026-11-30 21:30 UTC == 2026-12-01 00:30 Africa/Kampala -> current month is December!
        dec1_eat = datetime(2026, 11, 30, 21, 30, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=dec1_eat):
            res = self.client.get('/api/dashboard/transactions/recent/')
            sav_res = self.client.get('/api/savings/')
            wd_res = self.client.get('/api/savings/withdrawals/')
            nov_res = self.client.get('/api/savings/?from=2026-11-01&to=2026-11-30')

        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 2)
        self.assertTrue(all(row['date'].startswith('2026-12-') for row in res.data))
        self.assertEqual(sav_res.status_code, 200)
        self.assertEqual(len(sav_res.data), 1)
        self.assertEqual(sav_res.data[0]['date'], '2026-12-10')
        self.assertEqual(wd_res.status_code, 200)
        self.assertEqual(len(wd_res.data), 1)
        self.assertEqual(nov_res.status_code, 200)
        self.assertEqual(len(nov_res.data), 1)
        self.assertEqual(nov_res.data[0]['date'], '2026-11-20')
        self.assertEqual(len(res.data), 2)
        self.assertEqual(res.data[0]['type'], 'Withdrawal')
        self.assertEqual(res.data[0]['amount'], 10000.0)
        self.assertEqual(res.data[0]['comment'], 'Emergency')
        self.assertEqual(res.data[1]['type'], 'Deposit')
        self.assertEqual(res.data[1]['amount'], 25000.0)

    def test_trends_includes_profit_for_active_cycle_with_null_end_date(self):
        self.client.post(
            '/api/savings/',
            {'member': self.member1.id, 'amount': '50000.00', 'date': '2026-12-15', 'send_sms': False},
            format='json',
        )
        res = self.client.get('/api/dashboard/trends/')
        self.assertEqual(res.status_code, 200)
        dec_point = next((row for row in res.data if row['month'] == 'Dec'), None)
        self.assertIsNotNone(dec_point)
        self.assertEqual(dec_point['savings'], 50000.0)
        self.assertGreater(dec_point['profit'], 0.0)

    def test_members_with_savings_cache_invalidates_immediately_on_new_deposit(self):
        # Prime cache before any deposits
        first = self.client.get('/api/savings/view-savings/members/')
        self.assertEqual(first.status_code, 200)
        m1_before = next(m for m in first.data['members'] if m['id'] == self.member1.id)
        self.assertEqual(float(m1_before['this_month']), 0.0)

        # Record deposit
        self.client.post(
            '/api/savings/',
            {'member': self.member1.id, 'amount': '35000.00', 'date': '2026-12-16', 'send_sms': False},
            format='json',
        )

        # Subsequent read must NOT return stale cached 0.0
        second = self.client.get('/api/savings/view-savings/members/')
        self.assertEqual(second.status_code, 200)
        m1_after = next(m for m in second.data['members'] if m['id'] == self.member1.id)
        self.assertEqual(float(m1_after['this_month']), 35000.0)
