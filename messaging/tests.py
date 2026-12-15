"""Stage 5 Django integration tests for member + admin support messaging."""

from unittest.mock import patch

from django.db import DatabaseError, transaction
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from authentication.models import Collector, MemberProfile, User
from messaging.models import ChatMessage
from notifications.models import Notification


class Stage5MessagingBaseTestCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='s5_admin',
            email='s5_admin@example.com',
            password='AdminStrongPassword123!',
            first_name='Grace',
            last_name='Support',
            role=User.Role.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            is_admin_approved=True,
        )
        self.collector = Collector.objects.create(name='Central', created_by=self.admin)

        self.member_a = self._create_member('s5_alice', 'Alice', 'Nakato', '+256700601111')
        self.member_b = self._create_member('s5_brian', 'Brian', 'Kato', '+256700602222')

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


class MessagingFlowReadFlagsAndNotificationTest(Stage5MessagingBaseTestCase):
    def test_end_to_end_thread_ordering_read_flags_conversations_and_reply_notification(self):
        # Member A sends two messages (plain text stored verbatim, control chars stripped)
        m1 = self.client_a.post(
            '/api/mobile/messages/',
            {'text': 'Hello <support> & team\x00'},
            format='json',
        )
        self.assertEqual(m1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(m1.data['text'], 'Hello <support> & team')
        self.assertIs(m1.data['is_from_me'], True)
        self.assertEqual(m1.data['date_label'], 'Today')

        m2 = self.client_a.post(
            '/api/mobile/messages/',
            {'text': 'Please verify my Oct 5 deposit.'},
            format='json',
        )
        self.assertEqual(m2.status_code, status.HTTP_201_CREATED)

        # Member B sends one newer message -> B should appear first in admin conversations
        self.client_b.post(
            '/api/mobile/messages/',
            {'text': 'Need help with my PIN'},
            format='json',
        )

        convs = self.admin_client.get('/api/messages/conversations/')
        self.assertEqual(convs.status_code, status.HTTP_200_OK)
        self.assertEqual(convs.data['count'], 2)
        self.assertEqual(
            [c['member_id'] for c in convs.data['results']],
            [self.member_b.id, self.member_a.id],
        )
        conv_a = convs.data['results'][1]
        self.assertEqual(conv_a['membership_id'], self.member_a.membership_id)
        self.assertEqual(conv_a['member_name'], 'Alice Nakato')
        self.assertEqual(conv_a['unread_count'], 2)
        self.assertEqual(conv_a['last_message_preview'], 'Please verify my Oct 5 deposit.')

        # Admin opens Member A's thread -> oldest-to-newest & marks member messages read!
        thread_a = self.admin_client.get(f'/api/messages/conversations/{self.member_a.id}/')
        self.assertEqual(thread_a.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [m['text'] for m in thread_a.data['messages']],
            ['Hello <support> & team', 'Please verify my Oct 5 deposit.'],
        )
        convs_after = self.admin_client.get('/api/messages/conversations/').data['results']
        unread_map = {c['member_id']: c['unread_count'] for c in convs_after}
        self.assertEqual(unread_map[self.member_a.id], 0)
        self.assertEqual(unread_map[self.member_b.id], 1)

        # Admin replies to Member A -> stores replying admin AND creates 'alert' notification!
        reply = self.admin_client.post(
            f'/api/messages/conversations/{self.member_a.id}/reply/',
            {'text': 'Confirmed! Your deposit is posted.'},
            format='json',
        )
        self.assertEqual(reply.status_code, status.HTTP_201_CREATED)
        self.assertEqual(reply.data['sender_role'], 'admin')
        self.assertEqual(reply.data['sender_id'], self.admin.id)
        self.assertEqual(reply.data['sender_name'], 'Grace Support')

        reply_obj = ChatMessage.objects.get(pk=int(reply.data['id']))
        self.assertEqual(reply_obj.sender_id, self.admin.id)
        self.assertFalse(reply_obj.is_read)

        # Verify 'alert' notification created for Member A (and NOT Member B)
        notifs_a = Notification.objects.filter(member=self.member_a, category='alert')
        self.assertEqual(notifs_a.count(), 1)
        self.assertEqual(Notification.objects.filter(member=self.member_b).count(), 0)

        # Member A loads thread -> sees unread_notifications == 1, oldest-to-newest, & marks reply read!
        mem_thread = self.client_a.get('/api/mobile/messages/?page=1&page_size=2')
        self.assertEqual(mem_thread.status_code, status.HTTP_200_OK)
        self.assertEqual(mem_thread.data['unread_notifications'], 1)
        self.assertEqual(mem_thread.data['count'], 3)
        self.assertIsNotNone(mem_thread.data['next'])
        # Page 1 has the 2 latest messages in oldest-to-newest order!
        self.assertEqual(
            [m['text'] for m in mem_thread.data['messages']],
            ['Please verify my Oct 5 deposit.', 'Confirmed! Your deposit is posted.'],
        )
        self.assertEqual([m['is_from_me'] for m in mem_thread.data['messages']], [True, False])

        # Page 2 has the oldest message
        mem_page2 = self.client_a.get('/api/mobile/messages/?page=2&page_size=2')
        self.assertEqual([m['text'] for m in mem_page2.data['messages']], ['Hello <support> & team'])

        # Admin reply is now marked read by member
        reply_obj.refresh_from_db()
        self.assertTrue(reply_obj.is_read)

        # Exact Flutter ChatMessageModel keys/types
        sample = mem_thread.data['messages'][0]
        for key, typ in {'id': str, 'text': str, 'is_from_me': bool, 'date_label': str}.items():
            self.assertIsInstance(sample[key], typ, f'Key {key}')

    def test_reply_notification_hook_db_error_never_loses_admin_reply(self):
        with patch(
            'notifications.infrastructure.Notification.objects.create',
            side_effect=DatabaseError('Simulated notification failure'),
        ):
            with transaction.atomic():
                with self.assertLogs('notifications.infrastructure', level='ERROR') as cm:
                    reply = self.admin_client.post(
                        f'/api/messages/conversations/{self.member_a.id}/reply/',
                        {'text': 'Important reply that must persist'},
                        format='json',
                    )
                self.assertEqual(reply.status_code, status.HTTP_201_CREATED)
                self.assertTrue(any('reply' in line.lower() for line in cm.output))

        # Reply persisted cleanly even though the notification savepoint rolled back
        self.assertEqual(
            ChatMessage.objects.filter(
                member=self.member_a, sender_role='admin', sender=self.admin
            ).count(),
            1,
        )


class MessagingSecurityValidationAndRateLimitTest(Stage5MessagingBaseTestCase):
    def test_member_isolation_admin_403_and_kill_switch_404(self):
        # Member B sends a secret message
        self.client_b.post('/api/mobile/messages/', {'text': 'Brian secret'}, format='json')

        # Member A cannot see B's messages or post into B's thread even with member_id param/field
        get_a = self.client_a.get(f'/api/mobile/messages/?member_id={self.member_b.id}')
        self.assertEqual(get_a.status_code, status.HTTP_200_OK)
        self.assertEqual(get_a.data['messages'], [])

        post_a = self.client_a.post(
            '/api/mobile/messages/',
            {'text': 'From Alice', 'member_id': self.member_b.id},
            format='json',
        )
        self.assertEqual(post_a.status_code, status.HTTP_201_CREATED)
        # Stored strictly under Member A, NOT Member B
        self.assertEqual(ChatMessage.objects.filter(member=self.member_a).count(), 1)
        self.assertEqual(ChatMessage.objects.filter(member=self.member_b).count(), 1)

        # Member token gets 403 on all admin messaging endpoints
        self.assertEqual(
            self.client_a.get('/api/messages/conversations/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_a.get(f'/api/messages/conversations/{self.member_b.id}/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client_a.post(
                f'/api/messages/conversations/{self.member_b.id}/reply/',
                {'text': 'Hijack'},
                format='json',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Admin gets 403 and anonymous gets 401 on member mobile endpoints
        anon = APIClient()
        self.assertEqual(self.admin_client.get('/api/mobile/messages/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.admin_client.post('/api/mobile/messages/', {'text': 'Hi'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(anon.get('/api/mobile/messages/').status_code, status.HTTP_401_UNAUTHORIZED)

        # Unknown member conversation returns 404 for admin
        self.assertEqual(
            self.admin_client.get('/api/messages/conversations/999999/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.admin_client.post(
                '/api/messages/conversations/999999/reply/', {'text': 'Hi'}, format='json'
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Kill switch off -> 404 on member routes
        with override_settings(MOBILE_AUTH_ENABLED=False):
            self.assertEqual(self.client_a.get('/api/mobile/messages/').status_code, status.HTTP_404_NOT_FOUND)
            self.assertEqual(
                self.client_a.post('/api/mobile/messages/', {'text': 'Hi'}, format='json').status_code,
                status.HTTP_404_NOT_FOUND,
            )

    def test_blank_and_too_long_text_rejected_and_20_per_hour_rate_limit(self):
        # Blank & > 2000 rejected for both member and admin
        for bad_text in ('', '   \x00  ', 'x' * 2001):
            self.assertEqual(
                self.client_a.post('/api/mobile/messages/', {'text': bad_text}, format='json').status_code,
                status.HTTP_400_BAD_REQUEST,
            )
            self.assertEqual(
                self.admin_client.post(
                    f'/api/messages/conversations/{self.member_a.id}/reply/',
                    {'text': bad_text},
                    format='json',
                ).status_code,
                status.HTTP_400_BAD_REQUEST,
            )

        # Send 20 messages within 1 hour -> all 201; 21st -> 429!
        for i in range(20):
            r = self.client_a.post(
                '/api/mobile/messages/', {'text': f'Message #{i + 1}'}, format='json'
            )
            self.assertEqual(r.status_code, status.HTTP_201_CREATED)

        r21 = self.client_a.post(
            '/api/mobile/messages/', {'text': 'Message #21 blocked'}, format='json'
        )
        self.assertEqual(r21.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn('20', r21.data['detail'])

        # Member B is unaffected by Member A's rate limit
        rb = self.client_b.post(
            '/api/mobile/messages/', {'text': 'Brian still allowed'}, format='json'
        )
        self.assertEqual(rb.status_code, status.HTTP_201_CREATED)
