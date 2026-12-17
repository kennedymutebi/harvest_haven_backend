"""Stage 4 Django integration tests for virtual savings targets (/api/mobile/targets/)."""

from datetime import date
from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User
from notifications.models import Notification
from savings.infrastructure import (
    execute_withdrawal,
    get_available_balance,
    get_member_balance,
    get_member_profit_for_cycle,
)
from savings.models import SavingsCycle, SavingsEntry, Withdrawal
from targets.models import SavingsTarget


class Stage4TargetsBaseTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='s4_admin',
            email='s4_admin@example.com',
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
        self.cycle = SavingsCycle.objects.create(
            name='October 2026',
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
            status='active',
        )

        self.member_a = self._create_member('s4_alice', 'Alice', 'Nakato', '+256700501111')
        self.member_b = self._create_member('s4_brian', 'Brian', 'Kato', '+256700502222')

        # Give Member A UGX 100,000 real balance; Member B UGX 50,000
        SavingsEntry.objects.create(
            member=self.member_a, cycle=self.cycle, amount=Decimal('100000.00'),
            date=date(2026, 10, 2), created_by=self.admin,
        )
        SavingsEntry.objects.create(
            member=self.member_b, cycle=self.cycle, amount=Decimal('50000.00'),
            date=date(2026, 10, 2), created_by=self.admin,
        )

        self.admin_client = self._jwt_client(self.admin)
        self.client_a = self._jwt_client(self.member_a.user)
        self.client_b = self._jwt_client(self.member_b.user)

    def _create_member(self, username, first_name, last_name, phone) -> MemberProfile:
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
            user=user, collector=self.collector, registered_by=self.admin
        )

    def _jwt_client(self, user: User) -> APIClient:
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client


class TargetsLifecycleAndEarmarkRulesTest(Stage4TargetsBaseTestCase):
    def test_draft_publish_edit_delete_archive_and_whole_number_validation(self):
        # 1. Save draft (is_draft=True)
        draft_resp = self.client_a.post(
            '/api/mobile/targets/',
            {
                'name': 'School Fees Draft',
                'target_amount': 0,
                'category': 'education',
                'target_date': '2026-12-15',
                'is_priority': True,
                'is_draft': True,
            },
            format='json',
        )
        self.assertEqual(draft_resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(draft_resp.data['is_draft'])
        draft_id = draft_resp.data['id']

        # Draft appears in drafts, NOT targets
        ov1 = self.client_a.get('/api/mobile/targets/')
        self.assertEqual(ov1.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ov1.data['targets']), 0)
        self.assertEqual(len(ov1.data['drafts']), 1)

        # Cannot contribute to a draft
        bad_contrib = self.client_a.post(
            f'/api/mobile/targets/{draft_id}/contribute/',
            {'amount': 5000},
            format='json',
        )
        self.assertEqual(bad_contrib.status_code, status.HTTP_400_BAD_REQUEST)

        # Whole-number amounts enforced (reject float/negative/zero)
        for bad_amt in (1000.5, 0, -500, '5000'):
            bad_create = self.client_a.post(
                '/api/mobile/targets/',
                {'name': 'Bad', 'target_amount': bad_amt},
                format='json',
            )
            self.assertEqual(bad_create.status_code, status.HTTP_400_BAD_REQUEST)

        # 2. Publish draft via PATCH
        pub = self.client_a.patch(
            f'/api/mobile/targets/{draft_id}/',
            {'name': 'School Fees 2026', 'target_amount': 60000, 'is_draft': False},
            format='json',
        )
        self.assertEqual(pub.status_code, status.HTTP_200_OK)
        self.assertFalse(pub.data['is_draft'])
        self.assertEqual(pub.data['name'], 'School Fees 2026')
        self.assertEqual(pub.data['target_date'], '2026-12-15')
        self.assertEqual(pub.data['status_caption'], 'reached')

        # 3. Create second draft and hard-delete it (204)
        draft2 = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Discard Me', 'target_amount': 5000, 'is_draft': True},
            format='json',
        )
        del_draft = self.client_a.delete(f"/api/mobile/targets/{draft2.data['id']}/")
        self.assertEqual(del_draft.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(SavingsTarget.objects.filter(pk=int(draft2.data['id'])).exists())

        # 4. Delete published target archives it (200, row retained with is_archived=True)
        arch = self.client_a.delete(f'/api/mobile/targets/{draft_id}/')
        self.assertEqual(arch.status_code, status.HTTP_200_OK)
        self.assertEqual(arch.data['action'], 'archived')
        self.assertTrue(SavingsTarget.objects.get(pk=int(draft_id)).is_archived)
        self.assertEqual(len(self.client_a.get('/api/mobile/targets/').data['targets']), 0)

    def test_deterministic_allocation_withdrawal_reallocation_and_retired_contribute(self):
        # Snapshot real SACCO ledger state before any target operations
        before_entries = SavingsEntry.objects.count()
        before_withdrawals = Withdrawal.objects.count()
        before_avail = get_available_balance(self.member_a.id)
        before_bal = get_member_balance(self.member_a.id, self.cycle)
        before_charge = get_member_profit_for_cycle(self.member_a.id, self.cycle).charge.amount

        # Member A has UGX 100,000 real balance.
        # Create regular target T_reg1 (50k), priority target T_prio (60k), regular T_overflow (40k).
        t_reg1 = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Emergency Fund', 'target_amount': 50000, 'category': 'emergency', 'is_priority': False},
            format='json',
        ).data
        # Immediately funded from 100k available -> 50k/50k (100%)
        self.assertEqual(t_reg1['saved_amount'], 50000)
        self.assertTrue(t_reg1['is_completed'])

        t_prio = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'School Fees', 'target_amount': 60000, 'category': 'education', 'is_priority': True},
            format='json',
        ).data
        # Priority target takes first 60k immediately -> 60k/60k (100%)
        self.assertEqual(t_prio['saved_amount'], 60000)
        self.assertTrue(t_prio['is_completed'])

        t_overflow = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Laptop', 'target_amount': 40000, 'category': 'general', 'is_priority': False},
            format='json',
        ).data
        # Priority took 60k, Emergency Fund took remaining 40k, so Laptop gets 0
        self.assertEqual(t_overflow['saved_amount'], 0)
        self.assertEqual(t_overflow['progress'], 0.0)

        # /contribute/ returns 400 with a clear message
        contrib_resp = self.client_a.post(
            f"/api/mobile/targets/{t_prio['id']}/contribute/",
            {'amount': 10000},
            format='json',
        )
        self.assertEqual(contrib_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('funded automatically', contrib_resp.data['detail'].lower())

        # Real SACCO balances, FIFO, entries, withdrawals, charges are 100% UNCHANGED!
        self.assertEqual(SavingsEntry.objects.count(), before_entries)
        self.assertEqual(Withdrawal.objects.count(), before_withdrawals)
        self.assertEqual(get_available_balance(self.member_a.id), before_avail)
        self.assertEqual(get_member_balance(self.member_a.id, self.cycle).total.amount, before_bal.total.amount)
        self.assertEqual(get_member_profit_for_cycle(self.member_a.id, self.cycle).charge.amount, before_charge)

        # Status filters reflect deterministic allocation
        self.assertEqual(
            [t['id'] for t in self.client_a.get('/api/mobile/targets/?status=completed').data['targets']],
            [t_prio['id']],
        )
        self.assertEqual(
            [t['id'] for t in self.client_a.get('/api/mobile/targets/?status=in_progress').data['targets']],
            [t_reg1['id'], t_overflow['id']],
        )

        # Real withdrawal of 30,000 drops available balance from 100k -> 70k
        wd_resp = self.admin_client.post(
            '/api/savings/withdrawals/',
            {
                'member': self.member_a.id,
                'amount': '30000.00',
                'date': '2026-10-05',
                'reason': 'Urgent',
            },
            format='json',
        )
        self.assertEqual(wd_resp.status_code, status.HTTP_201_CREATED)

        # Nothing deleted; priority T_prio stays 60k (100%), T_reg1 drops to 10k (20%), T_overflow stays 0
        ov = self.client_a.get('/api/mobile/targets/').data
        self.assertEqual(len(ov['targets']), 3)
        by_id = {t['id']: t for t in ov['targets']}
        self.assertEqual(by_id[t_prio['id']]['saved_amount'], 60000)
        self.assertEqual(by_id[t_prio['id']]['progress'], 1.0)
        self.assertEqual(by_id[t_reg1['id']]['saved_amount'], 10000)
        self.assertEqual(by_id[t_reg1['id']]['progress'], 0.2)
        self.assertEqual(by_id[t_overflow['id']]['saved_amount'], 0)
        self.assertEqual(sum(t['saved_amount'] for t in ov['targets']), 70000)

        # Deleting/archiving T_prio frees its 60k so T_reg1 becomes 50k (100%) and T_overflow becomes 20k (50%)
        arch = self.client_a.delete(f"/api/mobile/targets/{t_prio['id']}/")
        self.assertEqual(arch.status_code, status.HTTP_200_OK)
        ov2 = self.client_a.get('/api/mobile/targets/').data
        by_id2 = {t['id']: t for t in ov2['targets']}
        self.assertEqual(by_id2[t_reg1['id']]['saved_amount'], 50000)
        self.assertEqual(by_id2[t_reg1['id']]['progress'], 1.0)
        self.assertEqual(by_id2[t_overflow['id']]['saved_amount'], 20000)
        self.assertEqual(by_id2[t_overflow['id']]['progress'], 0.5)

        # Flutter JSON contract type checks
        sample = by_id2[t_reg1['id']]
        for key, typ in {
            'id': str,
            'name': str,
            'saved_amount': int,
            'target_amount': int,
            'category': str,
            'is_priority': bool,
            'is_draft': bool,
            'is_completed': bool,
            'is_underfunded': bool,
            'progress': float,
        }.items():
            self.assertIsInstance(sample[key], typ, f'Key {key}')

    def test_target_reached_notification_fires_once_only_no_duplicate_on_refill(self):
        # Member B has UGX 50,000; create target for 80,000 -> initially 62.5%, not reached
        created = self.client_b.post(
            '/api/mobile/targets/',
            {'name': 'Bicycle', 'target_amount': 80000, 'is_priority': True},
            format='json',
        ).data
        self.assertEqual(created['saved_amount'], 50000)
        self.assertFalse(created['is_completed'])
        target_obj = SavingsTarget.objects.get(pk=int(created['id']))
        self.assertIsNone(target_obj.reached_notified_at)
        self.assertEqual(
            Notification.objects.filter(member=self.member_b, title='Target reached').count(),
            0,
        )

        # Admin records +30,000 deposit -> available reaches 80,000 -> 100% -> 1 notification!
        dep1 = self.admin_client.post(
            '/api/savings/',
            {'member': self.member_b.id, 'amount': '30000.00', 'date': '2026-10-03'},
            format='json',
        )
        self.assertEqual(dep1.status_code, status.HTTP_201_CREATED)
        target_obj.refresh_from_db()
        first_notified_at = target_obj.reached_notified_at
        self.assertIsNotNone(first_notified_at)
        self.assertEqual(
            Notification.objects.filter(member=self.member_b, title='Target reached').count(),
            1,
        )

        # Admin withdraws 20,000 -> balance drops to 60,000 (75%), target stays intact
        wd = self.admin_client.post(
            '/api/savings/withdrawals/',
            {'member': self.member_b.id, 'amount': '20000.00', 'date': '2026-10-04', 'reason': 'Bills'},
            format='json',
        )
        self.assertEqual(wd.status_code, status.HTTP_201_CREATED)
        ov_mid = self.client_b.get('/api/mobile/targets/').data
        self.assertEqual(ov_mid['targets'][0]['saved_amount'], 60000)
        self.assertEqual(ov_mid['targets'][0]['progress'], 0.75)

        # Admin deposits +25,000 -> refills balance to 85,000 (100% again) -> NO duplicate notification!
        dep2 = self.admin_client.post(
            '/api/savings/',
            {'member': self.member_b.id, 'amount': '25000.00', 'date': '2026-10-05'},
            format='json',
        )
        self.assertEqual(dep2.status_code, status.HTTP_201_CREATED)
        target_obj.refresh_from_db()
        self.assertEqual(target_obj.reached_notified_at, first_notified_at)
        self.assertEqual(
            Notification.objects.filter(member=self.member_b, title='Target reached').count(),
            1,
        )

    def test_dashboard_uses_priority_or_first_active_target_with_fallback(self):
        # Fallback when no targets exist
        d0 = self.client_a.get('/api/mobile/dashboard/').data
        self.assertEqual(d0['target_name'], '')
        self.assertEqual(d0['target_progress'], 0.0)

        # Member A has 100k; non-priority target of 400k -> 25% progress deterministically
        self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Rainy Day', 'target_amount': 400000, 'is_priority': False},
            format='json',
        )
        d1 = self.client_a.get('/api/mobile/dashboard/').data
        self.assertEqual(d1['target_name'], 'Rainy Day')
        self.assertEqual(d1['target_progress'], 0.25)

        # Priority target of 200k overrides first active target -> 100k / 200k = 50%
        self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Tuition', 'target_amount': 200000, 'is_priority': True},
            format='json',
        )
        d2 = self.client_a.get('/api/mobile/dashboard/').data
        self.assertEqual(d2['target_name'], 'Tuition')
        self.assertEqual(d2['target_progress'], 0.5)


class TargetsSecurityAndIsolationTest(Stage4TargetsBaseTestCase):
    def test_ownership_isolation_admin_403_and_kill_switch_404(self):
        b_target = self.client_b.post(
            '/api/mobile/targets/',
            {'name': 'Brian Goal', 'target_amount': 30000},
            format='json',
        ).data
        b_id = b_target['id']

        # Member A cannot see, edit, delete, or contribute to Member B's target
        self.assertEqual(self.client_a.get('/api/mobile/targets/').data['targets'], [])
        self.assertEqual(
            self.client_a.patch(f'/api/mobile/targets/{b_id}/', {'name': 'Stolen'}, format='json').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client_a.delete(f'/api/mobile/targets/{b_id}/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client_a.post(f'/api/mobile/targets/{b_id}/contribute/', {'amount': 5000}, format='json').status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Admin gets 403 and anonymous gets 401 on all targets endpoints
        anon = APIClient()
        calls = (
            ('get', '/api/mobile/targets/', None),
            ('post', '/api/mobile/targets/', {'name': 'X', 'target_amount': 1000}),
            ('patch', f'/api/mobile/targets/{b_id}/', {'name': 'Y'}),
            ('delete', f'/api/mobile/targets/{b_id}/', None),
            ('post', f'/api/mobile/targets/{b_id}/contribute/', {'amount': 1000}),
        )
        for method, url, payload in calls:
            fn_admin = getattr(self.admin_client, method)
            fn_anon = getattr(anon, method)
            r_admin = fn_admin(url, payload, format='json') if payload else fn_admin(url)
            r_anon = fn_anon(url, payload, format='json') if payload else fn_anon(url)
            self.assertEqual(r_admin.status_code, status.HTTP_403_FORBIDDEN, f'{method} {url}')
            self.assertEqual(r_anon.status_code, status.HTTP_401_UNAUTHORIZED, f'{method} {url}')

        # Kill switch off -> 404 on every endpoint
        with override_settings(MOBILE_AUTH_ENABLED=False):
            for method, url, payload in calls:
                fn_b = getattr(self.client_b, method)
                resp = fn_b(url, payload, format='json') if payload else fn_b(url)
                self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND, f'{method} {url}')
