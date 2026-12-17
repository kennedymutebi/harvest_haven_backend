"""Tests for Django Channels WebSockets, JWT auth, on_commit publishing, and fallback polling."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.core.cache import cache
from django.db import transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from authentication.models import MemberProfile, User
from harvest_haven.asgi import application
from messaging.models import ChatMessage
from notifications.models import Notification
from realtime.events import publish_event
from savings.models import SavingsCycle, SavingsEntry, Withdrawal
from targets.models import SavingsTarget


def _create_admin(*, username='admin_rt', email='admin_rt@example.com', approved=True):
    return User.objects.create_user(
        username=username,
        email=email,
        password='StrongPassword123!',
        first_name='Admin',
        last_name='User',
        role='admin',
        is_active=True,
        is_staff=approved,
        is_admin_approved=approved,
    )


def _create_member(*, username, first_name='Jane', last_name='Doe', is_active=True, active_member=True):
    user = User(
        username=username,
        email=None,
        first_name=first_name,
        last_name=last_name,
        role='member',
        is_active=is_active,
    )
    user.set_password('StrongPassword123!')
    user.save()
    profile = MemberProfile.objects.create(
        user=user,
        is_active_member=active_member,
    )
    return user, profile


class RealtimeWebSocketTests(TransactionTestCase):
    """End-to-end ASGI WebSocket & event-publishing tests using InMemoryChannelLayer."""

    def setUp(self):
        self.admin = _create_admin()
        self.member_a, self.profile_a = _create_member(username='member_a', first_name='Alice', last_name='A')
        self.member_b, self.profile_b = _create_member(username='member_b', first_name='Bob', last_name='B')
        self.cycle = SavingsCycle.objects.create(
            name='December 2026',
            start_date=date(2026, 12, 1),
            status='active',
        )

    def _token(self, user) -> str:
        return str(AccessToken.for_user(user))

    def test_rejects_unauthenticated_and_invalid_tokens(self):
        async def _run():
            comm_none = WebsocketCommunicator(application, '/ws/realtime/')
            connected, code = await comm_none.connect()
            self.assertFalse(connected)
            self.assertEqual(code, 4401)

            comm_bad = WebsocketCommunicator(application, '/ws/realtime/?token=not-a-valid-jwt')
            connected, code = await comm_bad.connect()
            self.assertFalse(connected)
            self.assertEqual(code, 4401)

        async_to_sync(_run)()

    def test_rejects_unapproved_admin_and_inactive_member(self):
        unapproved = _create_admin(username='unapproved_admin', email='unapp@example.com', approved=False)
        inactive_user, _ = _create_member(username='inactive_m', is_active=False)
        unapproved_token = self._token(unapproved)
        inactive_token = self._token(inactive_user)

        async def _run():
            c1 = WebsocketCommunicator(application, f'/ws/realtime/?token={unapproved_token}')
            connected, _ = await c1.connect()
            self.assertFalse(connected)

            c2 = WebsocketCommunicator(application, f'/ws/realtime/?token={inactive_token}')
            connected, _ = await c2.connect()
            self.assertFalse(connected)

        async_to_sync(_run)()

    def test_member_connects_via_query_and_header_and_handles_ping(self):
        token = self._token(self.member_a)

        async def _run():
            # Query param auth
            comm = WebsocketCommunicator(application, f'/ws/realtime/?token={token}')
            connected, _ = await comm.connect()
            self.assertTrue(connected)
            hello = await comm.receive_json_from()
            self.assertEqual(hello['type'], 'connection_established')
            self.assertEqual(hello['data']['user_id'], self.member_a.pk)
            self.assertEqual(hello['data']['role'], 'member')

            await comm.send_json_to({'type': 'ping'})
            pong = await comm.receive_json_from()
            self.assertEqual(pong['type'], 'pong')
            self.assertIn('server_time', pong['data'])
            await comm.disconnect()

            # Authorization header auth
            comm_hdr = WebsocketCommunicator(
                application,
                '/ws/realtime/',
                headers=[(b'authorization', f'Bearer {token}'.encode('utf-8'))],
            )
            connected, _ = await comm_hdr.connect()
            self.assertTrue(connected)
            hello_hdr = await comm_hdr.receive_json_from()
            self.assertEqual(hello_hdr['type'], 'connection_established')
            await comm_hdr.disconnect()

        async_to_sync(_run)()

    def test_publish_event_respects_transaction_on_commit_and_group_isolation(self):
        token_a = self._token(self.member_a)
        token_b = self._token(self.member_b)
        token_admin = self._token(self.admin)

        async def _run():
            comm_a = WebsocketCommunicator(application, f'/ws/realtime/?token={token_a}')
            comm_b = WebsocketCommunicator(application, f'/ws/realtime/?token={token_b}')
            comm_admin = WebsocketCommunicator(application, f'/ws/realtime/?token={token_admin}')

            self.assertTrue((await comm_a.connect())[0])
            self.assertTrue((await comm_b.connect())[0])
            self.assertTrue((await comm_admin.connect())[0])
            await comm_a.receive_json_from()
            await comm_b.receive_json_from()
            await comm_admin.receive_json_from()

            # Rolled-back transaction must NOT emit any event
            def _do_rollback():
                try:
                    with transaction.atomic():
                        publish_event(
                            event_type='saving_created',
                            data={'id': '999', 'amount': 50000},
                            user_ids=(self.member_a.pk,),
                            include_admins=True,
                        )
                        raise RuntimeError('Simulated DB failure')
                except RuntimeError:
                    pass

            await sync_to_async(_do_rollback)()

            self.assertTrue(await comm_a.receive_nothing(timeout=0.2))
            self.assertTrue(await comm_admin.receive_nothing(timeout=0.2))

            # Committed transaction delivers to member A + admin, NOT member B
            def _do_commit():
                with transaction.atomic():
                    publish_event(
                        event_type='saving_created',
                        data={'id': '101', 'amount': 25000},
                        user_ids=(self.member_a.pk,),
                        include_admins=True,
                    )

            await sync_to_async(_do_commit)()

            ev_a = await comm_a.receive_json_from()
            ev_admin = await comm_admin.receive_json_from()
            self.assertEqual(ev_a['type'], 'saving_created')
            self.assertEqual(ev_a['data']['id'], '101')
            self.assertEqual(ev_admin['type'], 'saving_created')
            self.assertEqual(ev_admin['data']['id'], '101')
            self.assertTrue(await comm_b.receive_nothing(timeout=0.2))

            await comm_a.disconnect()
            await comm_b.disconnect()
            await comm_admin.disconnect()

        async_to_sync(_run)()

    def test_api_mutations_emit_realtime_events_to_member_and_admin(self):
        token_a = self._token(self.member_a)
        token_admin = self._token(self.admin)

        admin_client = APIClient()
        admin_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token_admin}')

        member_client = APIClient()
        member_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token_a}')

        async def _run():
            comm_a = WebsocketCommunicator(application, f'/ws/realtime/?token={token_a}')
            comm_admin = WebsocketCommunicator(application, f'/ws/realtime/?token={token_admin}')
            self.assertTrue((await comm_a.connect())[0])
            self.assertTrue((await comm_admin.connect())[0])
            await comm_a.receive_json_from()
            await comm_admin.receive_json_from()

            # 1. Admin records a saving -> emits notification_created + saving_created
            res = await sync_to_async(admin_client.post)(
                '/api/savings/',
                {
                    'member': self.profile_a.id,
                    'amount': '50000.00',
                    'date': '2026-12-16',
                    'send_sms': False,
                },
                format='json',
            )
            self.assertEqual(res.status_code, 201)

            member_events = [
                await comm_a.receive_json_from(),
                await comm_a.receive_json_from(),
            ]
            member_types = {e['type'] for e in member_events}
            self.assertEqual(member_types, {'notification_created', 'saving_created'})

            admin_ev = await comm_admin.receive_json_from()
            self.assertEqual(admin_ev['type'], 'saving_created')
            self.assertEqual(admin_ev['data']['amount'], 50000.0)

            # 2. Member sends chat message -> member gets chat_message_created,
            #    admin gets chat_message_created + admin_unread_updated
            res_msg = await sync_to_async(member_client.post)(
                '/api/mobile/messages/',
                {'text': 'Hello admin!'},
                format='json',
            )
            self.assertEqual(res_msg.status_code, 201)
            msg_ev_member = await comm_a.receive_json_from()
            admin_msg_events = [
                await comm_admin.receive_json_from(),
                await comm_admin.receive_json_from(),
            ]
            msg_ev_admin = next(
                e for e in admin_msg_events if e['type'] == 'chat_message_created'
            )
            self.assertEqual(msg_ev_member['type'], 'chat_message_created')
            self.assertEqual(msg_ev_member['data']['text'], 'Hello admin!')
            self.assertEqual(msg_ev_admin['type'], 'chat_message_created')
            self.assertEqual(msg_ev_admin['data']['sender_role'], 'member')

            # 3. Admin replies -> member gets chat_message_created + notification_created
            res_reply = await sync_to_async(admin_client.post)(
                f'/api/messages/conversations/{self.profile_a.id}/reply/',
                {'text': 'Received with thanks!'},
                format='json',
            )
            self.assertEqual(res_reply.status_code, 201)
            reply_events = [
                await comm_a.receive_json_from(),
                await comm_a.receive_json_from(),
            ]
            self.assertEqual(
                {e['type'] for e in reply_events},
                {'chat_message_created', 'notification_created'},
            )
            admin_reply_ev = await comm_admin.receive_json_from()
            self.assertEqual(admin_reply_ev['type'], 'chat_message_created')

            # 4. Member creates target -> member gets target_created
            res_target = await sync_to_async(member_client.post)(
                '/api/mobile/targets/',
                {
                    'name': 'School Fees',
                    'target_amount': 100000,
                    'category': 'education',
                    'is_priority': False,
                    'is_draft': False,
                },
                format='json',
            )
            self.assertEqual(res_target.status_code, 201)
            target_ev = await comm_a.receive_json_from()
            self.assertEqual(target_ev['type'], 'target_created')
            self.assertEqual(target_ev['data']['name'], 'School Fees')

            await comm_a.disconnect()
            await comm_admin.disconnect()

        async_to_sync(_run)()

    def test_admin_reply_delivers_chat_and_notification_to_member_user_group_with_distinct_ids(self):
        """Admin reply must target user_<member.user_id> (not profile_id) and deliver chat + alert."""
        # Create extra admin users first so the new member's user.pk != profile.pk
        _create_admin(username='extra_admin_1', email='extra1@example.com')
        _create_admin(username='extra_admin_2', email='extra2@example.com')
        member_user, member_profile = _create_member(
            username='distinct_member', first_name='Grace', last_name='Nambi'
        )
        self.assertNotEqual(member_user.pk, member_profile.pk)

        token_member = self._token(member_user)
        token_other = self._token(self.member_b)
        token_admin = self._token(self.admin)

        admin_client = APIClient()
        admin_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token_admin}')
        member_client = APIClient()
        member_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token_member}')

        async def _run():
            comm_member = WebsocketCommunicator(application, f'/ws/realtime/?token={token_member}')
            comm_other = WebsocketCommunicator(application, f'/ws/realtime/?token={token_other}')
            self.assertTrue((await comm_member.connect())[0])
            self.assertTrue((await comm_other.connect())[0])
            hello = await comm_member.receive_json_from()
            self.assertEqual(hello['data']['user_id'], member_user.pk)
            self.assertEqual(hello['data']['member_profile_id'], member_profile.pk)
            await comm_other.receive_json_from()

            res = await sync_to_async(admin_client.post)(
                f'/api/messages/conversations/{member_profile.pk}/reply/',
                {'text': 'Your deposit is verified!'},
                format='json',
            )
            self.assertEqual(res.status_code, 201)

            received = [
                await comm_member.receive_json_from(),
                await comm_member.receive_json_from(),
            ]
            by_type = {ev['type']: ev for ev in received}
            self.assertEqual(set(by_type.keys()), {'chat_message_created', 'notification_created'})

            chat_ev = by_type['chat_message_created']
            self.assertEqual(chat_ev['data']['sender_role'], 'admin')
            self.assertEqual(chat_ev['data']['member_id'], member_profile.pk)
            self.assertEqual(chat_ev['data']['text'], 'Your deposit is verified!')
            self.assertFalse(chat_ev['data']['is_read'])
            self.assertTrue(chat_ev['data']['created_at'])

            notif_ev = by_type['notification_created']
            self.assertEqual(notif_ev['data']['category'], 'alert')
            self.assertEqual(notif_ev['data']['unread_count'], 1)
            self.assertIn('Your deposit is verified!', notif_ev['data']['body'])

            # Other member must receive nothing
            self.assertTrue(await comm_other.receive_nothing(timeout=0.2))

            # Mobile messages endpoint returns the same admin reply
            thread_res = await sync_to_async(member_client.get)('/api/mobile/messages/')
            self.assertEqual(thread_res.status_code, 200)
            self.assertEqual(len(thread_res.data['messages']), 1)
            self.assertEqual(thread_res.data['messages'][0]['text'], 'Your deposit is verified!')
            self.assertFalse(thread_res.data['messages'][0]['is_from_me'])

            await comm_member.disconnect()
            await comm_other.disconnect()

        async_to_sync(_run)()


class FallbackUpdatesPollingTests(TransactionTestCase):
    """Tests for GET /api/mobile/updates/ and GET /api/realtime/updates/."""

    def setUp(self):
        self.admin = _create_admin(username='admin_poll', email='admin_poll@example.com')
        self.member, self.profile = _create_member(username='member_poll')
        self.cycle = SavingsCycle.objects.create(
            name='December 2026',
            start_date=date(2026, 12, 1),
            status='active',
        )
        self.admin_client = APIClient()
        self.admin_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.admin)}'
        )
        self.member_client = APIClient()
        self.member_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.member)}'
        )

    def test_mobile_updates_returns_only_records_after_updated_since(self):
        # Baseline call without updated_since
        base_res = self.member_client.get('/api/mobile/updates/')
        self.assertEqual(base_res.status_code, 200)
        self.assertFalse(base_res.data['has_changes'])
        since = (timezone.now() - timedelta(seconds=1)).isoformat()

        # Create records after `since`
        SavingsEntry.objects.create(
            member=self.profile,
            cycle=self.cycle,
            amount=Decimal('40000.00'),
            date=date(2026, 12, 16),
        )
        Withdrawal.objects.create(
            member=self.profile,
            cycle=self.cycle,
            amount=Decimal('10000.00'),
            date=date(2026, 12, 16),
            reason='Emergency',
        )
        Notification.objects.create(
            member=self.profile,
            category='saving',
            title='Deposit Recorded',
            body='UGX 40,000 recorded.',
        )
        ChatMessage.objects.create(
            member=self.profile,
            sender=self.admin,
            sender_role='admin',
            text='Hello from support',
        )
        SavingsTarget.objects.create(
            member=self.profile,
            name='Roofing',
            target_amount=200000,
        )

        res = self.member_client.get('/api/mobile/updates/', {'updated_since': since})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data['has_changes'])
        self.assertTrue(res.data['balance_changed'])
        self.assertEqual(len(res.data['savings']), 1)
        self.assertEqual(len(res.data['withdrawals']), 1)
        self.assertEqual(len(res.data['notifications']), 1)
        self.assertEqual(len(res.data['messages']), 1)
        self.assertEqual(len(res.data['targets']), 1)
        self.assertEqual(res.data['unread_notifications'], 1)

        # Polling with future timestamp returns no changes
        future = (timezone.now() + timedelta(minutes=5)).isoformat()
        res_empty = self.member_client.get('/api/mobile/updates/', {'updated_since': future})
        self.assertEqual(res_empty.status_code, 200)
        self.assertFalse(res_empty.data['has_changes'])
        self.assertEqual(res_empty.data['savings'], [])

    def test_admin_updates_returns_only_records_after_updated_since(self):
        since = (timezone.now() - timedelta(seconds=1)).isoformat()

        SavingsEntry.objects.create(
            member=self.profile,
            cycle=self.cycle,
            amount=Decimal('75000.00'),
            date=date(2026, 12, 16),
        )
        ChatMessage.objects.create(
            member=self.profile,
            sender=self.member,
            sender_role='member',
            text='Need statement',
        )

        res = self.admin_client.get('/api/realtime/updates/', {'updated_since': since})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data['has_changes'])
        self.assertTrue(res.data['dashboard_changed'])
        self.assertEqual(len(res.data['savings']), 1)
        self.assertEqual(len(res.data['messages']), 1)
        self.assertEqual(res.data['unread_messages_count'], 1)

    def test_updates_endpoints_enforce_permissions_and_validation(self):
        # Invalid timestamp -> 400
        self.assertEqual(
            self.member_client.get('/api/mobile/updates/', {'updated_since': 'not-a-date'}).status_code,
            400,
        )
        self.assertEqual(
            self.admin_client.get('/api/realtime/updates/', {'updated_since': 'bad'}).status_code,
            400,
        )
        # Role enforcement -> 403
        self.assertEqual(self.admin_client.get('/api/mobile/updates/').status_code, 403)
        self.assertEqual(self.member_client.get('/api/realtime/updates/').status_code, 403)
        # Unauthenticated -> 401
        anon = APIClient()
        self.assertEqual(anon.get('/api/mobile/updates/').status_code, 401)
        self.assertEqual(anon.get('/api/realtime/updates/').status_code, 401)


class ChatReadReceiptsAndUnreadCountTests(TransactionTestCase):
    """Tests for Phase B: live chat read/unread receipts and lightweight unread-count endpoints."""

    def setUp(self):
        self.admin = _create_admin(username='admin_pb', email='admin_pb@example.com')
        self.member, self.profile = _create_member(username='member_pb', first_name='Sam', last_name='K')
        self.admin_client = APIClient()
        self.admin_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.admin)}'
        )
        self.member_client = APIClient()
        self.member_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.member)}'
        )

    def test_member_unread_count_endpoint_tracks_create_read_and_read_all(self):
        # Starts at 0
        r0 = self.member_client.get('/api/mobile/notifications/unread-count/')
        self.assertEqual(r0.status_code, 200)
        self.assertEqual(r0.data['unread_count'], 0)

        # Admin sends two alerts -> unread_count becomes 2
        self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Alert 1', 'body': 'First', 'member_ids': [self.profile.id]},
            format='json',
        )
        self.admin_client.post(
            '/api/notifications/send/',
            {'title': 'Alert 2', 'body': 'Second', 'member_ids': [self.profile.id]},
            format='json',
        )
        r2 = self.member_client.get('/api/mobile/notifications/unread-count/')
        self.assertEqual(r2.data['unread_count'], 2)

        # Mark one read -> returns unread_count == 1
        notif_id = Notification.objects.filter(member=self.profile).first().pk
        mark_one = self.member_client.patch(f'/api/mobile/notifications/{notif_id}/read/')
        self.assertEqual(mark_one.status_code, 200)
        self.assertEqual(mark_one.data['unread_count'], 1)

        r1 = self.member_client.get('/api/mobile/notifications/unread-count/')
        self.assertEqual(r1.data['unread_count'], 1)

        # Mark all read -> unread_count == 0
        mark_all = self.member_client.post('/api/mobile/notifications/read-all/')
        self.assertEqual(mark_all.status_code, 200)
        self.assertEqual(mark_all.data['unread_count'], 0)

        r_zero = self.member_client.get('/api/mobile/notifications/unread-count/')
        self.assertEqual(r_zero.data['unread_count'], 0)

        # Admin cannot access member unread-count
        self.assertEqual(
            self.admin_client.get('/api/mobile/notifications/unread-count/').status_code,
            403,
        )

    def test_admin_unread_count_tracks_member_messages_and_read_receipts_live(self):
        token_member = str(AccessToken.for_user(self.member))
        token_admin = str(AccessToken.for_user(self.admin))

        async def _run():
            comm_member = WebsocketCommunicator(application, f'/ws/realtime/?token={token_member}')
            comm_admin = WebsocketCommunicator(application, f'/ws/realtime/?token={token_admin}')
            self.assertTrue((await comm_member.connect())[0])
            self.assertTrue((await comm_admin.connect())[0])
            await comm_member.receive_json_from()
            await comm_admin.receive_json_from()

            # 1. Member sends message -> admin unread count increments to 1
            res_send = await sync_to_async(self.member_client.post)(
                '/api/mobile/messages/', {'text': 'Hi support'}, format='json'
            )
            self.assertEqual(res_send.status_code, 201)
            self.assertIs(res_send.data['is_read'], False)

            admin_events = [
                await comm_admin.receive_json_from(),
                await comm_admin.receive_json_from(),
            ]
            self.assertEqual(
                {e['type'] for e in admin_events},
                {'chat_message_created', 'admin_unread_updated'},
            )
            unread_ev = next(e for e in admin_events if e['type'] == 'admin_unread_updated')
            self.assertEqual(unread_ev['data']['unread_messages'], 1)
            self.assertEqual(unread_ev['data']['unread_count'], 1)

            # Drain member's own chat_message_created echo
            await comm_member.receive_json_from()

            # Admin unread-count HTTP endpoint matches
            uc_res = await sync_to_async(self.admin_client.get)('/api/notifications/unread-count/')
            self.assertEqual(uc_res.status_code, 200)
            self.assertEqual(uc_res.data['unread_messages'], 1)
            self.assertEqual(uc_res.data['unread_count'], 1)

            # 2. Admin opens thread -> member receives chat_messages_read & admin unread drops to 0
            thread_res = await sync_to_async(self.admin_client.get)(
                f'/api/messages/conversations/{self.profile.id}/'
            )
            self.assertEqual(thread_res.status_code, 200)

            member_read_ev = await comm_member.receive_json_from()
            self.assertEqual(member_read_ev['type'], 'chat_messages_read')
            self.assertEqual(member_read_ev['data']['reader_role'], 'admin')

            admin_read_events = [
                await comm_admin.receive_json_from(),
                await comm_admin.receive_json_from(),
            ]
            admin_unread_after = next(
                e for e in admin_read_events if e['type'] == 'admin_unread_updated'
            )
            self.assertEqual(admin_unread_after['data']['unread_count'], 0)

            # 3. Admin replies -> member gets chat_message_created + notification_created
            reply_res = await sync_to_async(self.admin_client.post)(
                f'/api/messages/conversations/{self.profile.id}/reply/',
                {'text': 'All sorted!'},
                format='json',
            )
            self.assertEqual(reply_res.status_code, 201)
            reply_member_events = [
                await comm_member.receive_json_from(),
                await comm_member.receive_json_from(),
            ]
            self.assertEqual(
                {e['type'] for e in reply_member_events},
                {'chat_message_created', 'notification_created'},
            )
            # Drain admin's own chat_message_created echo
            await comm_admin.receive_json_from()

            # 4. Member calls POST /api/mobile/messages/read/ -> admin gets live read receipt
            mark_read_res = await sync_to_async(self.member_client.post)(
                '/api/mobile/messages/read/'
            )
            self.assertEqual(mark_read_res.status_code, 200)
            self.assertEqual(mark_read_res.data['updated'], 1)

            admin_receipt = await comm_admin.receive_json_from()
            self.assertEqual(admin_receipt['type'], 'chat_messages_read')
            self.assertEqual(admin_receipt['data']['reader_role'], 'member')

            await comm_member.disconnect()
            await comm_admin.disconnect()

        async_to_sync(_run)()

        # Member cannot call admin unread-count endpoint
        self.assertEqual(
            self.member_client.get('/api/notifications/unread-count/').status_code,
            403,
        )


class WithdrawalDashboardAndTimezoneTests(TransactionTestCase):
    """Tests for Problem A: withdrawals at 00:30 and 23:30 Africa/Kampala + on_commit cache/WS."""

    def setUp(self):
        cache.clear()
        self.admin = _create_admin(username='admin_wd', email='admin_wd@example.com')
        self.member, self.profile = _create_member(
            username='member_wd', first_name='Peter', last_name='Musoke'
        )
        self.cycle = SavingsCycle.objects.create(
            name='December 2026',
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            status='active',
        )
        SavingsEntry.objects.create(
            member=self.profile,
            cycle=self.cycle,
            amount=Decimal('100000.00'),
            date=date(2026, 12, 10),
            created_by=self.admin,
        )
        self.admin_client = APIClient()
        self.admin_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.admin)}'
        )
        self.member_client = APIClient()
        self.member_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.member)}'
        )

    def test_withdrawal_at_0030_and_2330_kampala_appears_on_dashboard_and_invalidates_cache_on_commit(self):
        from savings.views import get_members_savings_cache_version

        token_member = str(AccessToken.for_user(self.member))
        # 2026-12-16 21:30 UTC == 2026-12-17 00:30 Africa/Kampala (UTC+3)
        at_0030_kampala = datetime(2026, 12, 16, 21, 30, tzinfo=dt_timezone.utc)
        # 2026-12-17 20:30 UTC == 2026-12-17 23:30 Africa/Kampala (UTC+3)
        at_2330_kampala = datetime(2026, 12, 17, 20, 30, tzinfo=dt_timezone.utc)

        async def _run():
            comm_member = WebsocketCommunicator(application, f'/ws/realtime/?token={token_member}')
            self.assertTrue((await comm_member.connect())[0])
            await comm_member.receive_json_from()

            # 1) Withdrawal at 00:30 Africa/Kampala (previous calendar day in UTC!)
            with patch('django.utils.timezone.now', return_value=at_0030_kampala):
                self.assertEqual(timezone.localdate(), date(2026, 12, 17))
                ver_before = await sync_to_async(get_members_savings_cache_version)()

                res1 = await sync_to_async(self.admin_client.post)(
                    '/api/savings/withdrawals/',
                    {
                        'member': self.profile.id,
                        'amount': '15000.00',
                        'date': '2026-12-17',
                        'reason': 'Early morning cashout',
                    },
                    format='json',
                )
                self.assertEqual(res1.status_code, 201)

                ver_after = await sync_to_async(get_members_savings_cache_version)()
                self.assertGreater(ver_after, ver_before)

                # Realtime withdrawal_created + notification_created arrive on member WS
                evs1 = [
                    await comm_member.receive_json_from(),
                    await comm_member.receive_json_from(),
                ]
                by_type1 = {e['type']: e for e in evs1}
                self.assertEqual(set(by_type1.keys()), {'withdrawal_created', 'notification_created'})
                wd_ev1 = by_type1['withdrawal_created']
                self.assertEqual(wd_ev1['data']['balance']['total_balance'], 85000.0)
                self.assertEqual(wd_ev1['data']['balance']['withdrawn_today'], 15000.0)

                dash1 = await sync_to_async(self.member_client.get)('/api/mobile/dashboard/')
                self.assertEqual(dash1.status_code, 200)
                self.assertEqual(dash1.data['withdrawn_today'], 15000)
                self.assertEqual(dash1.data['total_balance'], 85000)
                self.assertEqual(dash1.data['withdrawals'], 15000)

                tx1 = await sync_to_async(self.member_client.get)('/api/mobile/transactions/')
                self.assertEqual(tx1.status_code, 200)
                self.assertEqual(tx1.data['entries'][0]['type'], 'withdrawal')
                self.assertEqual(tx1.data['entries'][0]['amount'], 15000)
                self.assertEqual(tx1.data['entries'][0]['date_group'], 'Today')

            # 2) Second withdrawal at 23:30 Africa/Kampala on the same Kampala date
            with patch('django.utils.timezone.now', return_value=at_2330_kampala):
                self.assertEqual(timezone.localdate(), date(2026, 12, 17))
                ver_before_2 = await sync_to_async(get_members_savings_cache_version)()

                res2 = await sync_to_async(self.admin_client.post)(
                    '/api/savings/withdrawals/',
                    {
                        'member': self.profile.id,
                        'amount': '10000.00',
                        'date': '2026-12-17',
                        'reason': 'Late night cashout',
                    },
                    format='json',
                )
                self.assertEqual(res2.status_code, 201)

                ver_after_2 = await sync_to_async(get_members_savings_cache_version)()
                self.assertGreater(ver_after_2, ver_before_2)

                evs2 = [
                    await comm_member.receive_json_from(),
                    await comm_member.receive_json_from(),
                ]
                by_type2 = {e['type']: e for e in evs2}
                self.assertEqual(set(by_type2.keys()), {'withdrawal_created', 'notification_created'})
                wd_ev2 = by_type2['withdrawal_created']
                self.assertEqual(wd_ev2['data']['balance']['total_balance'], 75000.0)
                self.assertEqual(wd_ev2['data']['balance']['withdrawn_today'], 25000.0)

                dash2 = await sync_to_async(self.member_client.get)('/api/mobile/dashboard/')
                self.assertEqual(dash2.status_code, 200)
                self.assertEqual(dash2.data['withdrawn_today'], 25000)
                self.assertEqual(dash2.data['total_balance'], 75000)
                self.assertEqual(dash2.data['withdrawals'], 25000)

                tx2 = await sync_to_async(self.member_client.get)('/api/mobile/transactions/')
                self.assertEqual(tx2.status_code, 200)
                today_wds = [
                    e for e in tx2.data['entries']
                    if e['type'] == 'withdrawal' and e['date_group'] == 'Today'
                ]
                self.assertEqual(len(today_wds), 2)
                self.assertEqual(sum(e['amount'] for e in today_wds), 25000)

            await comm_member.disconnect()

        async_to_sync(_run)()
