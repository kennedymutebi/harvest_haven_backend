"""Stage 4 Django integration tests for virtual savings targets (/api/mobile/targets/)."""

from datetime import date
from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User
from savings.infrastructure import (
    execute_withdrawal,
    get_available_balance,
    get_member_balance,
    get_member_profit_for_cycle,
)
from savings.models import SavingsCycle, SavingsEntry, Withdrawal
from targets.models import SavingsTarget, TargetContribution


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

    def test_contributions_never_change_real_balances_and_handle_underfunded_capping(self):
        # Snapshot real SACCO ledger state before any target contributions
        before_entries = SavingsEntry.objects.count()
        before_withdrawals = Withdrawal.objects.count()
        before_avail = get_available_balance(self.member_a.id)
        before_bal = get_member_balance(self.member_a.id, self.cycle)
        before_charge = get_member_profit_for_cycle(self.member_a.id, self.cycle).charge.amount

        # Create priority target T1 (60k) and regular target T2 (50k)
        t1 = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'School Fees', 'target_amount': 60000, 'category': 'education', 'is_priority': True},
            format='json',
        ).data
        t2 = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Emergency Fund', 'target_amount': 50000, 'category': 'emergency', 'is_priority': False},
            format='json',
        ).data

        # Contribute 60k to T1 -> completed!
        c1 = self.client_a.post(
            f"/api/mobile/targets/{t1['id']}/contribute/",
            {'amount': 60000, 'note': 'Term 3 fee'},
            format='json',
        )
        self.assertEqual(c1.status_code, status.HTTP_201_CREATED)
        self.assertTrue(c1.data['target']['is_completed'])
        self.assertEqual(c1.data['target']['saved_amount'], 60000)
        self.assertEqual(c1.data['available_to_earmark'], 40000)

        # Reject fractional contribution
        frac = self.client_a.post(
            f"/api/mobile/targets/{t2['id']}/contribute/",
            {'amount': 500.5},
            format='json',
        )
        self.assertEqual(frac.status_code, status.HTTP_400_BAD_REQUEST)

        # Reject contribution exceeding remaining unearmarked balance (45k > 40k)
        over = self.client_a.post(
            f"/api/mobile/targets/{t2['id']}/contribute/",
            {'amount': 45000},
            format='json',
        )
        self.assertEqual(over.status_code, status.HTTP_400_BAD_REQUEST)

        # Contribute 40k to T2 -> total earmarked = 100k
        c2 = self.client_a.post(
            f"/api/mobile/targets/{t2['id']}/contribute/",
            {'amount': 40000, 'note': 'Rainy day'},
            format='json',
        )
        self.assertEqual(c2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(c2.data['available_to_earmark'], 0)

        # Real SACCO balances, FIFO, entries, withdrawals, charges are 100% UNCHANGED!
        self.assertEqual(SavingsEntry.objects.count(), before_entries)
        self.assertEqual(Withdrawal.objects.count(), before_withdrawals)
        self.assertEqual(get_available_balance(self.member_a.id), before_avail)
        self.assertEqual(get_member_balance(self.member_a.id, self.cycle).total.amount, before_bal.total.amount)
        self.assertEqual(get_member_profit_for_cycle(self.member_a.id, self.cycle).charge.amount, before_charge)

        # Status filters work
        self.assertEqual(
            [t['id'] for t in self.client_a.get('/api/mobile/targets/?status=completed').data['targets']],
            [t1['id']],
        )
        self.assertEqual(
            [t['id'] for t in self.client_a.get('/api/mobile/targets/?status=in_progress').data['targets']],
            [t2['id']],
        )

        # Now a real withdrawal of 30,000 drops available balance from 100k -> 70k!
        execute_withdrawal(
            member_id=self.member_a.id, cycle=self.cycle, amount=Decimal('30000.00'),
            date=date(2026, 10, 5), reason='Urgent', created_by=self.admin,
        )

        # Stored contributions are NEVER modified (still 60k and 40k in DB)
        self.assertEqual(
            TargetContribution.objects.get(target_id=int(t1['id'])).amount, 60000
        )
        self.assertEqual(
            TargetContribution.objects.get(target_id=int(t2['id'])).amount, 40000
        )

        # Displayed saved_amount is capped at 70k (priority T1=60k ok, T2=10k & is_underfunded=True)
        ov = self.client_a.get('/api/mobile/targets/').data
        by_id = {t['id']: t for t in ov['targets']}
        self.assertEqual(by_id[t1['id']]['saved_amount'], 60000)
        self.assertFalse(by_id[t1['id']]['is_underfunded'])
        self.assertEqual(by_id[t2['id']]['saved_amount'], 10000)
        self.assertTrue(by_id[t2['id']]['is_underfunded'])
        self.assertEqual(sum(t['saved_amount'] for t in ov['targets']), 70000)

        # Flutter JSON contract type checks
        sample = by_id[t1['id']]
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

    def test_dashboard_uses_priority_or_first_active_target_with_fallback(self):
        # Fallback when no targets exist
        d0 = self.client_a.get('/api/mobile/dashboard/').data
        self.assertEqual(d0['target_name'], '')
        self.assertEqual(d0['target_progress'], 0.0)

        # Non-priority active target -> picked as first active
        first = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Rainy Day', 'target_amount': 40000, 'is_priority': False},
            format='json',
        ).data
        self.client_a.post(
            f"/api/mobile/targets/{first['id']}/contribute/",
            {'amount': 10000},
            format='json',
        )
        d1 = self.client_a.get('/api/mobile/dashboard/').data
        self.assertEqual(d1['target_name'], 'Rainy Day')
        self.assertEqual(d1['target_progress'], 0.25)

        # Priority target overrides first active target
        prio = self.client_a.post(
            '/api/mobile/targets/',
            {'name': 'Tuition', 'target_amount': 50000, 'is_priority': True},
            format='json',
        ).data
        self.client_a.post(
            f"/api/mobile/targets/{prio['id']}/contribute/",
            {'amount': 25000},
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
