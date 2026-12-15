"""Stage 3 Django integration tests for member + admin notifications."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User
from notifications.models import Notification
from savings.models import SavingsCycle, SavingsEntry


class Stage3NotificationsBaseTestCase(TestCase):
    def setUp(self):
        mail.outbox.clear()

        self.admin = User.objects.create_user(
            username='s3_admin',
            email='s3_admin@example.com',
            password='AdminStrongPassword123!',
            first_name='Sarah',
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

        self.member_a = self._create_member('s3_alice', 'Alice', 'Nakato', '+256700401111')
        self.member_b = self._create_member('s3_brian', 'Brian', 'Kato', '+256700402222')
        self.member_c = self._create_member('s3_clara', 'Clara', 'Namono', '+256700403333')
        self.inactive_member = self._create_member(
            's3_inactive', 'Dan', 'Old', '+256700404444', is_active_member=False
        )

        self.admin_client = self._jwt_client(self.admin)
        self.client_a = self._jwt_client(self.member_a.user)
        self.client_b = self._jwt_client(self.member_b.user)
        self.client_c = self._jwt_client(self.member_c.user)

    def _create_member(
        self, username, first_name, last_name, phone, *, is_active_member=True
    ) -> MemberProfile:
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
            is_active_member=is_active_member,
        )

    def _jwt_client(self, user: User) -> APIClient:
        client = APIClient()
        token = str(RefreshToken.for_user(user).access_token)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client


class AdminNotificationsTest(Stage3NotificationsBaseTestCase):
    @patch('savings.sms_service.SMSService.send_sms')
    def test_admin_send_to_one_several_and_broadcast_all_with_audit_list(self, mock_send_sms):
        # 1. Send to one member
        r1 = self.admin_client.post(
            '/api/notifications/send/',
            {
                'title': 'Single Notice',
                'body': 'Please bring your passbook tomorrow.',
                'member_ids': [self.member_a.id],
            },
            format='json',
        )
        self.assertEqual(r1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r1.data['category'], 'alert')
        self.assertEqual(r1.data['recipient_count'], 1)

        # 2. Send to several members
        r2 = self.admin_client.post(
            '/api/notifications/send/',
            {
                'title': 'Group Update',
                'body': 'Monthly meeting is on Saturday.',
                'member_ids': [self.member_a.id, self.member_b.id],
            },
            format='json',
        )
        self.assertEqual(r2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(r2.data['recipient_count'], 2)

        # 3. Broadcast to all active members (bulk_create in one transaction; skips inactive)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            r3 = self.admin_client.post(
                '/api/notifications/send/',
                {
                    'title': 'SACCO Announcement',
                    'body': 'Office closes at 4pm Friday.',
                    'all': True,
                    'confirm': True,
                },
                format='json',
            )
        self.assertEqual(r3.status_code, status.HTTP_201_CREATED)
        insert_queries = [q['sql'] for q in ctx if 'INSERT' in q['sql'].upper()]
        self.assertEqual(len(insert_queries), 1, f"Expected single bulk_create INSERT, got: {insert_queries}")
        self.assertEqual(r3.data['recipient_count'], 3)  # A, B, C only; inactive skipped!
        self.assertEqual(
            Notification.objects.filter(member=self.inactive_member).count(), 0
        )

        # Verify created_by is stored on all admin-sent rows
        self.assertEqual(
            Notification.objects.filter(created_by=self.admin).count(), 6
        )

        # No SMS or email sent
        mock_send_sms.assert_not_called()
        self.assertEqual(mail.outbox, [])

        # Admin sent audit list matches what was sent (paginated)
        sent = self.admin_client.get('/api/notifications/sent/?page=1&page_size=2')
        self.assertEqual(sent.status_code, status.HTTP_200_OK)
        self.assertEqual(sent.data['count'], 3)
        self.assertEqual(len(sent.data['results']), 2)
        self.assertIsNotNone(sent.data['next'])

        sent_all = self.admin_client.get('/api/notifications/sent/?page=1&page_size=10')
        titles_and_counts = {
            row['title']: (row['recipient_count'], row['sent_by']['id'], row['sent_by']['email'])
            for row in sent_all.data['results']
        }
        self.assertEqual(
            titles_and_counts,
            {
                'Single Notice': (1, self.admin.id, self.admin.email),
                'Group Update': (2, self.admin.id, self.admin.email),
                'SACCO Announcement': (3, self.admin.id, self.admin.email),
            },
        )

    def test_broadcast_without_confirm_and_invalid_payloads_rejected(self):
        # Broadcast without confirm=true rejected
        no_confirm = self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Broadcast', 'body': 'Hello all', 'all': True},
            format='json',
        )
        self.assertEqual(no_confirm.status_code, status.HTTP_400_BAD_REQUEST)

        # Unknown member ID rejected with clear error
        unknown = self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Hi', 'body': 'Body', 'member_ids': [self.member_a.id, 999999]},
            format='json',
        )
        self.assertEqual(unknown.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(unknown.data.get('invalid_member_ids'), [999999])

        # Inactive member ID rejected
        inactive = self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Hi', 'body': 'Body', 'member_ids': [self.inactive_member.id]},
            format='json',
        )
        self.assertEqual(inactive.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(inactive.data.get('invalid_member_ids'), [self.inactive_member.id])

        # Over-length title/body and both all+member_ids rejected
        for bad_body in (
            {'title': 'x' * 121, 'body': 'Plain', 'member_ids': [self.member_a.id]},
            {'title': 'Plain', 'body': 'y' * 501, 'member_ids': [self.member_a.id]},
            {'title': 'Both', 'body': 'Body', 'member_ids': [self.member_a.id], 'all': True, 'confirm': True},
        ):
            with self.subTest(bad_body=bad_body):
                resp = self.admin_client.post('/api/notifications/send/', bad_body, format='json')
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        self.assertEqual(Notification.objects.count(), 0)

        # Plain text stored verbatim (no HTML escaping); control chars stripped
        verbatim_resp = self.admin_client.post(
            '/api/notifications/send/',
            {
                'title': 'Fee < 5,000\x00',
                'body': '<b>Reminder</b>: deposit > 10,000 & < 60,000\x07',
                'member_ids': [self.member_a.id],
            },
            format='json',
        )
        self.assertEqual(verbatim_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(verbatim_resp.data['title'], 'Fee < 5,000')
        self.assertEqual(
            verbatim_resp.data['body'],
            '<b>Reminder</b>: deposit > 10,000 & < 60,000',
        )
        saved = Notification.objects.get(member=self.member_a)
        self.assertEqual(saved.title, 'Fee < 5,000')
        self.assertEqual(saved.body, '<b>Reminder</b>: deposit > 10,000 & < 60,000')

    def test_member_gets_403_on_admin_notification_endpoints(self):
        r_send = self.client_a.post(
            '/api/notifications/send/',
            {'title': 'Hack', 'body': 'Spam', 'all': True, 'confirm': True},
            format='json',
        )
        self.assertEqual(r_send.status_code, status.HTTP_403_FORBIDDEN)

        r_sent = self.client_a.get('/api/notifications/sent/')
        self.assertEqual(r_sent.status_code, status.HTTP_403_FORBIDDEN)


class MemberNotificationsAndIsolationTest(Stage3NotificationsBaseTestCase):
    def test_member_isolation_read_read_all_and_flutter_contract(self):
        # Send distinct alerts to A and B
        self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Private A1', 'body': 'Only for Alice 1', 'member_ids': [self.member_a.id]},
            format='json',
        )
        self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Private A2', 'body': 'Only for Alice 2', 'member_ids': [self.member_a.id]},
            format='json',
        )
        self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Secret B', 'body': 'Only for Brian', 'member_ids': [self.member_b.id]},
            format='json',
        )

        # Member A sees only A's notifications (newest first)
        list_a = self.client_a.get('/api/mobile/notifications/')
        self.assertEqual(list_a.status_code, status.HTTP_200_OK)
        self.assertEqual(list_a.data['count'], 2)
        self.assertEqual(list_a.data['unread_count'], 2)
        self.assertEqual([r['title'] for r in list_a.data['results']], ['Private A2', 'Private A1'])

        # Exact Flutter keys/types
        first = list_a.data['results'][0]
        self.assertTrue(
            {'id', 'category', 'title', 'body', 'date_label', 'is_read'}.issubset(set(first.keys()))
        )
        self.assertIsInstance(first['id'], str)
        self.assertEqual(first['category'], 'alert')
        self.assertEqual(first['date_label'], 'Today')
        self.assertIs(first['is_read'], False)

        # Member B sees only B's notification
        list_b = self.client_b.get('/api/mobile/notifications/')
        self.assertEqual(list_b.data['count'], 1)
        self.assertEqual(list_b.data['results'][0]['title'], 'Secret B')
        b_notif_id = list_b.data['results'][0]['id']

        # Member A cannot mark Member B's notification read (404)
        cross = self.client_a.patch(f'/api/mobile/notifications/{b_notif_id}/read/')
        self.assertEqual(cross.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Notification.objects.get(pk=int(b_notif_id)).is_read)

        # Member A marks one own notification read
        a_first_id = list_a.data['results'][0]['id']
        marked = self.client_a.patch(f'/api/mobile/notifications/{a_first_id}/read/')
        self.assertEqual(marked.status_code, status.HTTP_200_OK)
        self.assertIs(marked.data['is_read'], True)
        self.assertEqual(self.client_a.get('/api/mobile/notifications/').data['unread_count'], 1)

        # Member A marks all read; B remains unread
        read_all = self.client_a.post('/api/mobile/notifications/read-all/')
        self.assertEqual(read_all.status_code, status.HTTP_200_OK)
        self.assertEqual(read_all.data['updated'], 1)
        self.assertEqual(read_all.data['unread_count'], 0)
        self.assertEqual(self.client_b.get('/api/mobile/notifications/').data['unread_count'], 1)

        # Members cannot create or delete notifications
        self.assertEqual(
            self.client_a.post('/api/mobile/notifications/', {'title': 'X', 'body': 'Y'}, format='json').status_code,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def test_admin_gets_403_and_kill_switch_off_gives_404_on_member_routes(self):
        notif = Notification.objects.create(
            member=self.member_a, category='finance', title='Finance', body='Update'
        )
        member_routes = (
            ('get', '/api/mobile/notifications/'),
            ('patch', f'/api/mobile/notifications/{notif.id}/read/'),
            ('post', '/api/mobile/notifications/read-all/'),
        )
        for method, url in member_routes:
            self.assertEqual(getattr(self.admin_client, method)(url).status_code, status.HTTP_403_FORBIDDEN)

        with override_settings(MOBILE_AUTH_ENABLED=False):
            for method, url in member_routes:
                self.assertEqual(getattr(self.client_a, method)(url).status_code, status.HTTP_404_NOT_FOUND)


class AutoNotificationHooksAndUnreadCountTest(Stage3NotificationsBaseTestCase):
    def test_deposit_withdrawal_password_change_create_notifications_and_update_stage2_unread(self):
        # 1. Admin records deposit -> auto 'saving' notification (created_by=None)
        dep = self.admin_client.post(
            '/api/savings/',
            {
                'member': self.member_a.id,
                'amount': '50000.00',
                'date': '2026-10-05',
                'comment': 'Weekly save',
                'send_sms': False,
            },
            format='json',
        )
        self.assertEqual(dep.status_code, status.HTTP_201_CREATED)

        # 2. Admin records withdrawal -> auto 'withdraw' notification (created_by=None)
        wd = self.admin_client.post(
            '/api/savings/withdrawals/',
            {
                'member': self.member_a.id,
                'amount': '10000.00',
                'date': '2026-10-05',
                'reason': 'Transport',
            },
            format='json',
        )
        self.assertEqual(wd.status_code, status.HTTP_201_CREATED)

        # 3. Member changes password -> auto 'account' notification (created_by=None)
        cp = self.client_a.post(
            '/api/mobile/auth/change-password/',
            {
                'current_password': 'MemberStrongPassword123!',
                'new_password': 'BrandNewStrongPassword456!',
            },
            format='json',
        )
        self.assertEqual(cp.status_code, status.HTTP_200_OK)

        # Verify all 3 auto-generated notifications exist with created_by=None
        notifs = list(Notification.objects.filter(member=self.member_a))
        self.assertEqual(len(notifs), 3)
        self.assertEqual({n.category for n in notifs}, {'saving', 'withdraw', 'account'})
        self.assertTrue(all(n.created_by_id is None and n.batch_id is None for n in notifs))

        # Auto notifications do NOT clutter admin sent list
        self.assertEqual(self.admin_client.get('/api/notifications/sent/').data['count'], 0)

        # Stage 2 endpoints reflect real unread_notifications == 3!
        for url in (
            '/api/mobile/dashboard/',
            '/api/mobile/analytics/',
            '/api/mobile/savings/',
            '/api/mobile/withdrawals/',
            '/api/mobile/transactions/',
        ):
            with self.subTest(url=url):
                resp = self.client_a.get(url)
                self.assertEqual(resp.status_code, status.HTTP_200_OK)
                self.assertEqual(resp.data['unread_notifications'], 3)

        # After read-all, Stage 2 unread_notifications drops to 0
        self.client_a.post('/api/mobile/notifications/read-all/')
        self.assertEqual(
            self.client_a.get('/api/mobile/dashboard/').data['unread_notifications'], 0
        )

    def test_notification_hook_db_error_in_savepoint_never_rolls_back_deposit_or_withdrawal(self):
        from django.db import DatabaseError, transaction

        with patch(
            'notifications.infrastructure.Notification.objects.create',
            side_effect=DatabaseError('Simulated notification DB failure'),
        ):
            with transaction.atomic():
                with self.assertLogs('notifications.infrastructure', level='ERROR') as cm1:
                    dep = self.admin_client.post(
                        '/api/savings/',
                        {
                            'member': self.member_a.id,
                            'amount': '40000.00',
                            'date': '2026-10-05',
                            'send_sms': False,
                        },
                        format='json',
                    )
                self.assertEqual(dep.status_code, status.HTTP_201_CREATED)
                self.assertTrue(any('deposit' in line.lower() for line in cm1.output))

            # Deposit still exists and outer atomic block committed cleanly!
            self.assertEqual(SavingsEntry.objects.filter(member=self.member_a).count(), 1)

            with transaction.atomic():
                with self.assertLogs('notifications.infrastructure', level='ERROR') as cm2:
                    wd = self.admin_client.post(
                        '/api/savings/withdrawals/',
                        {
                            'member': self.member_a.id,
                            'amount': '15000.00',
                            'date': '2026-10-05',
                            'reason': 'Cash',
                        },
                        format='json',
                    )
                self.assertEqual(wd.status_code, status.HTTP_201_CREATED)
                self.assertTrue(any('withdrawal' in line.lower() for line in cm2.output))

            # Both deposit and withdrawal still exist after the savepoint rollback!
            self.assertEqual(SavingsEntry.objects.filter(member=self.member_a).count(), 1)
            self.assertEqual(self.member_a.withdrawals.count(), 1)
