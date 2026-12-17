"""Stage 2 Django integration tests for /api/mobile/ member financial read API.

Covers:
- Parity with existing admin web endpoints + hand-calculated ground truth (2 members)
- Strict member isolation (Member A can never read Member B's data)
- RBAC (admin -> 403, anon -> 401) and MOBILE_AUTH_ENABLED kill switch (False -> 404)
- Africa/Kampala midnight boundary for "today" and `date_group`
- Filters (`from`, `to`, `cycle_id`, `type`, `period`, `months`), pagination, 400 validation
- Empty member & no-active-cycle safety + exact Flutter JSON key/type contracts
"""

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User
from savings.infrastructure import execute_withdrawal
from savings.models import SavingsCycle, SavingsEntry


STAGE2_ENDPOINTS = (
    '/api/mobile/dashboard/',
    '/api/mobile/analytics/',
    '/api/mobile/savings/',
    '/api/mobile/withdrawals/',
    '/api/mobile/transactions/',
    '/api/mobile/history/',
)


class Stage2FinanceBaseTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='s2_admin',
            email='s2_admin@example.com',
            password='AdminStrongPassword123!',
            first_name='Site',
            last_name='Admin',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.collector = Collector.objects.create(name='Central', created_by=self.admin)

        self.member_a = self._create_activated_member(
            username='alice_a', first_name='Alice', last_name='Nakato', phone='+256700111111'
        )
        self.member_b = self._create_activated_member(
            username='brian_b', first_name='Brian', last_name='Kato', phone='+256700222222'
        )

        # 3 cycles: Cycle 1 (closed), Cycle 2 (closed), Cycle 3 (active)
        self.cycle1 = SavingsCycle.objects.create(
            name='August 2026',
            start_date=date(2026, 8, 1),
            end_date=date(2026, 8, 31),
            status='closed',
        )
        self.cycle2 = SavingsCycle.objects.create(
            name='September 2026',
            start_date=date(2026, 9, 1),
            end_date=date(2026, 9, 30),
            status='closed',
        )
        self.cycle3 = SavingsCycle.objects.create(
            name='October 2026',
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
            status='active',
        )

        # ---- Member A fixtures (hand-calculated ground truth) ----
        SavingsEntry.objects.create(
            member=self.member_a, cycle=self.cycle1, amount=Decimal('100000.00'),
            date=date(2026, 8, 5), comment='Aug deposit', created_by=self.admin,
        )
        SavingsEntry.objects.create(
            member=self.member_a, cycle=self.cycle2, amount=Decimal('80000.00'),
            date=date(2026, 9, 10), comment='Sep deposit', created_by=self.admin,
        )
        SavingsEntry.objects.create(
            member=self.member_a, cycle=self.cycle3, amount=Decimal('60000.00'),
            date=date(2026, 10, 2), comment='Oct deposit 1', created_by=self.admin,
        )
        execute_withdrawal(
            member_id=self.member_a.id, cycle=self.cycle3, amount=Decimal('120000.00'),
            date=date(2026, 10, 4), reason='School fees', created_by=self.admin,
        )
        SavingsEntry.objects.create(
            member=self.member_a, cycle=self.cycle3, amount=Decimal('20000.00'),
            date=date(2026, 10, 5), comment='Oct deposit 2', created_by=self.admin,
        )
        execute_withdrawal(
            member_id=self.member_a.id, cycle=self.cycle3, amount=Decimal('10000.00'),
            date=date(2026, 10, 5), reason='Transport', created_by=self.admin,
        )

        # ---- Member B fixtures (gap band 65k -> 3k charge + late entry + partial FIFO) ----
        SavingsEntry.objects.create(
            member=self.member_b, cycle=self.cycle1, amount=Decimal('50000.00'),
            date=date(2026, 8, 20), is_late_entry=True, comment='Late Aug', created_by=self.admin,
        )
        SavingsEntry.objects.create(
            member=self.member_b, cycle=self.cycle3, amount=Decimal('65000.00'),
            date=date(2026, 10, 3), comment='Gap deposit', created_by=self.admin,
        )
        execute_withdrawal(
            member_id=self.member_b.id, cycle=self.cycle3, amount=Decimal('70000.00'),
            date=date(2026, 10, 4), reason='Medical', created_by=self.admin,
        )

        self.admin_client = self._jwt_client(self.admin)
        self.client_a = self._jwt_client(self.member_a.user)
        self.client_b = self._jwt_client(self.member_b.user)

    def _create_activated_member(self, *, username, first_name, last_name, phone) -> MemberProfile:
        user = User.objects.create(
            username=username,
            email=None,
            first_name=first_name,
            last_name=last_name,
            phone_number=phone,
            role=User.Role.MEMBER,
            is_admin_approved=True,
            is_active=True,
        )
        user.set_password('MemberStrongPassword123!')
        user.save()
        return MemberProfile.objects.create(
            user=user,
            collector=self.collector,
            registered_by=self.admin,
        )

    def _jwt_client(self, user: User) -> APIClient:
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client


class MobileAdminParityTest(Stage2FinanceBaseTestCase):
    """Compare mobile responses against BOTH admin web APIs and hand-calculated values."""

    @patch('django.utils.timezone.localdate', return_value=date(2026, 10, 5))
    def test_member_a_parity_with_admin_endpoints_and_hand_calculated_truth(self, _mock_today):
        # 1. Admin endpoints
        admin_detail = self.admin_client.get(f'/api/savings/view-savings/members/{self.member_a.id}/')
        admin_profit = self.admin_client.get(f'/api/savings/members/{self.member_a.id}/profit/')
        admin_history = self.admin_client.get(f'/api/savings/view-savings/members/{self.member_a.id}/history/')
        admin_stmt = self.admin_client.get(f'/api/savings/report-data/member/{self.member_a.id}/')
        for r in (admin_detail, admin_profit, admin_history, admin_stmt):
            self.assertEqual(r.status_code, status.HTTP_200_OK)

        # 2. Mobile endpoints
        mob_dash = self.client_a.get('/api/mobile/dashboard/')
        mob_analytics = self.client_a.get('/api/mobile/analytics/')
        mob_savings = self.client_a.get('/api/mobile/savings/')
        mob_withdrawals = self.client_a.get('/api/mobile/withdrawals/')
        mob_hist_m = self.client_a.get('/api/mobile/history/?period=monthly')
        mob_hist_d = self.client_a.get('/api/mobile/history/?period=daily')
        mob_hist_y = self.client_a.get('/api/mobile/history/?period=annual')
        for r in (mob_dash, mob_analytics, mob_savings, mob_withdrawals, mob_hist_m, mob_hist_d, mob_hist_y):
            self.assertEqual(r.status_code, status.HTTP_200_OK)

        # 3. Hand-calculated ground truth assertions for Member A
        d = mob_dash.data
        self.assertEqual(d['display_name'], 'Alice')
        self.assertEqual(d['total_balance'], 130000)
        self.assertEqual(d['last_month'], 50000)      # brought_forward
        self.assertEqual(d['this_month'], 80000)
        self.assertEqual(d['deposits'], 80000)
        self.assertEqual(d['withdrawals'], 130000)
        self.assertEqual(d['charges'], 3000)          # band 70k-90k on 80k gross
        self.assertEqual(d['received_today'], 20000)
        self.assertEqual(d['withdrawn_today'], 10000)
        self.assertEqual(d['target_name'], '')
        self.assertEqual(d['target_progress'], 0.0)
        self.assertEqual(d['unread_notifications'], 0)
        # change_percent: previous cycle closing balance (50k remaining) -> 130k = +160.0%
        self.assertEqual(d['change_percent'], 160.0)

        # 4. Exact parity: Mobile Dashboard == Admin MemberSavingsDetailView & MemberProfitView
        ad = admin_detail.data
        self.assertEqual(d['total_balance'], int(ad['net_balance']))
        self.assertEqual(d['last_month'], int(ad['brought_forward']))
        self.assertEqual(d['this_month'], int(ad['balance_this_month']))
        self.assertEqual(d['deposits'], int(ad['collected_this_month']))
        self.assertEqual(d['withdrawals'], int(ad['total_withdrawn_this_month']))
        self.assertEqual(d['charges'], int(ad['monthly_charge']))
        self.assertEqual(d['charges'], int(admin_profit.data['charge']))

        # 5. Ledgers default server-side to current Africa/Kampala month (Oct 2026)
        #    and honor explicit ?from=&to= for wider ranges.
        self.assertEqual(mob_savings.data['total_amount'], 80000)
        self.assertEqual(mob_withdrawals.data['total_amount'], 130000)
        mob_savings_all = self.client_a.get('/api/mobile/savings/?from=2026-08-01&to=2026-10-31')
        self.assertEqual(mob_savings_all.data['total_amount'], 260000)
        self.assertEqual(mob_savings_all.data['total_amount'], int(ad['total_lifetime']))
        mob_wd_all = self.client_a.get('/api/mobile/withdrawals/?from=2026-08-01&to=2026-10-31')
        self.assertEqual(mob_wd_all.data['total_amount'], 130000)
        self.assertEqual(mob_wd_all.data['total_amount'], int(ad['total_withdrawn_lifetime']))

        # 6. Monthly history parity with Admin MemberSavingsHistoryView & member_statement_json
        mob_months = mob_hist_m.data['results']
        adm_months = admin_history.data['history']
        stmt_months = admin_stmt.data['history']
        self.assertEqual(len(mob_months), len(adm_months))
        self.assertEqual(len(mob_months), len(stmt_months))
        for m_row, a_row, s_row in zip(mob_months, adm_months, stmt_months):
            self.assertEqual(m_row['period_label'], a_row['cycle_name'])
            self.assertEqual(m_row['total_collected'], int(a_row['total_saved']))
            self.assertEqual(m_row['total_withdrawn'], int(a_row['total_withdrawn']))
            self.assertEqual(m_row['closing_balance'], int(a_row['closing_balance']))
            self.assertEqual(m_row['closing_balance'], int(s_row['closing_balance']))

        # 7. Daily history: charges == 0, latest running closing_balance == 130000
        self.assertEqual(mob_hist_d.data['results'][0]['charges'], 0)
        self.assertEqual(mob_hist_d.data['results'][0]['closing_balance'], 130000)
        self.assertEqual(mob_hist_d.data['results'][0]['as_of_date'], '2026-10-05')

        # 8. Annual history: 2026 total_collected=260k, total_withdrawn=130k, closing=130k
        self.assertEqual(mob_hist_y.data['count'], 1)
        y2026 = mob_hist_y.data['results'][0]
        self.assertEqual(y2026['period_label'], '2026')
        self.assertEqual(y2026['total_collected'], 260000)
        self.assertEqual(y2026['total_withdrawn'], 130000)
        self.assertEqual(y2026['closing_balance'], 130000)
        # Charges: Aug (100k -> 4k) + Sep (80k -> 3k) + Oct (80k -> 3k) = 10,000
        self.assertEqual(y2026['charges'], 10000)

        # 9. Analytics parity
        self.assertEqual(mob_analytics.data['total_saving_this_month'], 80000)
        self.assertEqual(mob_analytics.data['balance'], 130000)
        self.assertEqual(mob_analytics.data['selected_month'], 'Oct')
        self.assertEqual(
            [p['month'] for p in mob_analytics.data['monthly_savings']],
            ['AUG', 'SEP', 'OCT'],
        )

    @patch('django.utils.timezone.localdate', return_value=date(2026, 10, 5))
    def test_member_b_parity_with_admin_endpoints_and_hand_calculated_truth(self, _mock_today):
        admin_detail = self.admin_client.get(f'/api/savings/view-savings/members/{self.member_b.id}/')
        admin_profit = self.admin_client.get(f'/api/savings/members/{self.member_b.id}/profit/')
        admin_history = self.admin_client.get(f'/api/savings/view-savings/members/{self.member_b.id}/history/')
        for r in (admin_detail, admin_profit, admin_history):
            self.assertEqual(r.status_code, status.HTTP_200_OK)

        mob_dash = self.client_b.get('/api/mobile/dashboard/')
        mob_savings = self.client_b.get('/api/mobile/savings/')
        mob_withdrawals = self.client_b.get('/api/mobile/withdrawals/')
        mob_hist_m = self.client_b.get('/api/mobile/history/?period=monthly')
        for r in (mob_dash, mob_savings, mob_withdrawals, mob_hist_m):
            self.assertEqual(r.status_code, status.HTTP_200_OK)

        d = mob_dash.data
        self.assertEqual(d['total_balance'], 45000)
        self.assertEqual(d['last_month'], 0)
        self.assertEqual(d['this_month'], 45000)
        self.assertEqual(d['deposits'], 65000)
        self.assertEqual(d['withdrawals'], 70000)
        self.assertEqual(d['charges'], 3000)  # gap 65k rounds up to 70k-90k band (3,000)
        self.assertEqual(d['received_today'], 0)
        self.assertEqual(d['withdrawn_today'], 0)

        ad = admin_detail.data
        self.assertEqual(d['total_balance'], int(ad['net_balance']))
        self.assertEqual(d['last_month'], int(ad['brought_forward']))
        self.assertEqual(d['this_month'], int(ad['balance_this_month']))
        self.assertEqual(d['deposits'], int(ad['collected_this_month']))
        self.assertEqual(d['withdrawals'], int(ad['total_withdrawn_this_month']))
        self.assertEqual(d['charges'], int(ad['monthly_charge']))
        self.assertEqual(d['charges'], int(admin_profit.data['charge']))

        self.assertEqual(mob_savings.data['total_amount'], 65000)
        mob_savings_all_b = self.client_b.get('/api/mobile/savings/?from=2026-08-01&to=2026-10-31')
        self.assertEqual(mob_savings_all_b.data['total_amount'], 115000)
        self.assertEqual(mob_savings_all_b.data['total_amount'], int(ad['total_lifetime']))
        self.assertEqual(mob_withdrawals.data['total_amount'], 70000)
        self.assertEqual(mob_withdrawals.data['total_amount'], int(ad['total_withdrawn_lifetime']))

        for m_row, a_row in zip(mob_hist_m.data['results'], admin_history.data['history']):
            self.assertEqual(m_row['total_collected'], int(a_row['total_saved']))
            self.assertEqual(m_row['total_withdrawn'], int(a_row['total_withdrawn']))
            self.assertEqual(m_row['closing_balance'], int(a_row['closing_balance']))


class MobileFinanceSecurityAndIsolationTest(Stage2FinanceBaseTestCase):
    @patch('django.utils.timezone.localdate', return_value=date(2026, 10, 5))
    def test_member_a_cannot_read_member_b_data_even_with_member_id_query_param(self, _mock_today):
        b_saving_ids = {
            str(pk) for pk in SavingsEntry.objects.filter(member=self.member_b).values_list('id', flat=True)
        }
        b_wd_ids = {
            str(pk) for pk in self.member_b.withdrawals.values_list('id', flat=True)
        }

        # Pass member_id=B on every endpoint — must be completely ignored!
        dash_a = self.client_a.get(f'/api/mobile/dashboard/?member_id={self.member_b.id}')
        self.assertEqual(dash_a.status_code, status.HTTP_200_OK)
        self.assertEqual(dash_a.data['total_balance'], 130000)
        self.assertEqual(dash_a.data['display_name'], 'Alice')

        ana_a = self.client_a.get(f'/api/mobile/analytics/?member_id={self.member_b.id}')
        self.assertEqual(ana_a.status_code, status.HTTP_200_OK)
        self.assertEqual(ana_a.data['balance'], 130000)

        sav_a = self.client_a.get(f'/api/mobile/savings/?member_id={self.member_b.id}')
        self.assertEqual(sav_a.status_code, status.HTTP_200_OK)
        self.assertEqual(sav_a.data['total_amount'], 80000)
        self.assertTrue(b_saving_ids.isdisjoint({e['id'] for e in sav_a.data['entries']}))

        wd_a = self.client_a.get(f'/api/mobile/withdrawals/?member_id={self.member_b.id}')
        self.assertEqual(wd_a.status_code, status.HTTP_200_OK)
        self.assertEqual(wd_a.data['total_amount'], 130000)
        self.assertTrue(b_wd_ids.isdisjoint({e['id'] for e in wd_a.data['entries']}))

        tx_a = self.client_a.get(f'/api/mobile/transactions/?member_id={self.member_b.id}')
        self.assertEqual(tx_a.status_code, status.HTTP_200_OK)
        tx_ids = {e['id'] for e in tx_a.data['entries']}
        self.assertTrue({f'dep-{i}' for i in b_saving_ids}.isdisjoint(tx_ids))
        self.assertTrue({f'wd-{i}' for i in b_wd_ids}.isdisjoint(tx_ids))

        hist_a = self.client_a.get(f'/api/mobile/history/?period=monthly&member_id={self.member_b.id}')
        self.assertEqual(hist_a.status_code, status.HTTP_200_OK)
        self.assertEqual(hist_a.data['results'][0]['closing_balance'], 130000)

    def test_admin_gets_403_and_anonymous_gets_401_on_all_stage2_endpoints(self):
        anon = APIClient()
        for url in STAGE2_ENDPOINTS:
            with self.subTest(url=url):
                self.assertEqual(self.admin_client.get(url).status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(anon.get(url).status_code, status.HTTP_401_UNAUTHORIZED)

    @override_settings(MOBILE_AUTH_ENABLED=False)
    def test_kill_switch_off_returns_404_on_all_stage2_endpoints(self):
        anon = APIClient()
        for url in STAGE2_ENDPOINTS:
            for client in (self.client_a, self.admin_client, anon):
                with self.subTest(url=url):
                    self.assertEqual(client.get(url).status_code, status.HTTP_404_NOT_FOUND)


class MobileTimezoneFiltersAndContractTest(Stage2FinanceBaseTestCase):
    def test_kampala_midnight_boundary_for_today_and_date_group(self):
        # 2026-10-04 20:59:59 UTC == 2026-10-04 23:59:59 Africa/Kampala (still Oct 4)
        before_midnight = datetime(2026, 10, 4, 20, 59, 59, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=before_midnight):
            dash1 = self.client_a.get('/api/mobile/dashboard/')
            tx1 = self.client_a.get('/api/mobile/transactions/?from=2026-10-04&to=2026-10-04')
        self.assertEqual(dash1.data['received_today'], 0)
        self.assertEqual(dash1.data['withdrawn_today'], 120000)
        self.assertEqual(tx1.data['entries'][0]['date_group'], 'Today')

        # 2026-10-04 21:30:00 UTC == 2026-10-05 00:30:00 Africa/Kampala (already Oct 5!)
        after_midnight = datetime(2026, 10, 4, 21, 30, 0, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=after_midnight):
            dash2 = self.client_a.get('/api/mobile/dashboard/')
            tx2 = self.client_a.get('/api/mobile/transactions/?from=2026-10-04&to=2026-10-05')
        self.assertEqual(dash2.data['received_today'], 20000)
        self.assertEqual(dash2.data['withdrawn_today'], 10000)
        groups_by_date = {e['date']: e['date_group'] for e in tx2.data['entries']}
        self.assertEqual(groups_by_date['2026-10-05'], 'Today')
        self.assertEqual(groups_by_date['2026-10-04'], 'Yesterday')

    def test_filters_pagination_validation_and_flutter_json_types(self):
        # Savings filter: total_amount follows filter
        filtered = self.client_a.get(
            f'/api/mobile/savings/?cycle_id={self.cycle3.id}&page=1&page_size=1'
        )
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(filtered.data['total_amount'], 80000)
        self.assertEqual(filtered.data['count'], 2)
        self.assertEqual(len(filtered.data['entries']), 1)
        self.assertIsNotNone(filtered.data['next'])
        self.assertIsNone(filtered.data['previous'])

        # Transactions type filter (with current month pinned to Oct 2026)
        with patch('django.utils.timezone.localdate', return_value=date(2026, 10, 5)):
            only_wd = self.client_a.get('/api/mobile/transactions/?type=withdrawal')
        self.assertEqual(only_wd.status_code, status.HTTP_200_OK)
        self.assertEqual(only_wd.data['count'], 2)
        self.assertTrue(all(e['type'] == 'withdrawal' for e in only_wd.data['entries']))

        # Server-side Africa/Kampala current-month default excludes earlier months
        # 2026-09-30 21:30 UTC == 2026-10-01 00:30 Africa/Kampala (already October!)
        oct1_eat = datetime(2026, 9, 30, 21, 30, 0, tzinfo=dt_timezone.utc)
        with patch('django.utils.timezone.now', return_value=oct1_eat):
            def_sav = self.client_a.get('/api/mobile/savings/')
            def_tx = self.client_a.get('/api/mobile/transactions/')
            past_month = self.client_a.get('/api/mobile/savings/?month=2026-08')
        self.assertEqual(def_sav.status_code, status.HTTP_200_OK)
        self.assertTrue(all(e['date'].startswith('2026-10-') for e in def_sav.data['entries']))
        self.assertEqual(def_sav.data['total_amount'], 80000)
        self.assertTrue(all(e['date'].startswith('2026-10-') for e in def_tx.data['entries']))
        self.assertEqual(past_month.status_code, status.HTTP_200_OK)
        self.assertEqual(past_month.data['total_amount'], 100000)
        self.assertTrue(all(e['date'].startswith('2026-08-') for e in past_month.data['entries']))

        # Invalid query params -> 400
        for bad_url in (
            '/api/mobile/savings/?from=2026-10-10&to=2026-10-01',
            '/api/mobile/savings/?from=not-a-date',
            '/api/mobile/savings/?page=0',
            '/api/mobile/transactions/?type=invalid',
            '/api/mobile/history/?period=weekly',
            '/api/mobile/analytics/?months=99',
        ):
            with self.subTest(bad_url=bad_url):
                self.assertEqual(self.client_a.get(bad_url).status_code, status.HTTP_400_BAD_REQUEST)

        # Flutter JSON contract type assertions on dashboard
        dash = self.client_a.get('/api/mobile/dashboard/').data
        expected_dash_types = {
            'display_name': str,
            'total_balance': int,
            'change_percent': float,
            'withdrawals': int,
            'charges': int,
            'deposits': int,
            'last_month': int,
            'this_month': int,
            'target_name': str,
            'target_progress': float,
            'received_today': int,
            'withdrawn_today': int,
            'unread_notifications': int,
        }
        self.assertEqual(set(dash.keys()), set(expected_dash_types.keys()))
        for key, typ in expected_dash_types.items():
            self.assertIsInstance(dash[key], typ, f'Key {key} expected {typ}')

    def test_empty_member_and_no_active_cycle_return_clean_200(self):
        empty_member = self._create_activated_member(
            username='empty_c', first_name='Clara', last_name='N', phone='+256700333333'
        )
        client_c = self._jwt_client(empty_member.user)

        for url in STAGE2_ENDPOINTS:
            resp = client_c.get(url)
            self.assertEqual(resp.status_code, status.HTTP_200_OK, url)

        # Close active cycle so no active cycle exists
        self.cycle3.status = 'closed'
        self.cycle3.save(update_fields=['status'])

        dash_a = self.client_a.get('/api/mobile/dashboard/')
        self.assertEqual(dash_a.status_code, status.HTTP_200_OK)
        self.assertEqual(dash_a.data['total_balance'], 130000)
        self.assertEqual(dash_a.data['deposits'], 0)
        self.assertEqual(dash_a.data['charges'], 0)
