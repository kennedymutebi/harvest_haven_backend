"""WebSocket consumer for live member and admin updates."""

from __future__ import annotations

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from realtime.events import ADMIN_GROUP, user_group_name


@database_sync_to_async
def _resolve_user_connection_meta(user) -> dict:
    is_admin = bool(user.is_admin())
    profile = getattr(user, 'profile', None)
    return {
        'user_id': user.pk,
        'role': 'admin' if is_admin else 'member',
        'is_admin': is_admin,
        'member_profile_id': profile.id if profile is not None else None,
    }


class RealtimeConsumer(AsyncJsonWebsocketConsumer):
    """Single multiplexed WebSocket connection per authenticated client.

    - Every authenticated user joins ``user_<user.id>``.
    - Admins additionally join ``admins``.
    """

    groups_joined: list[str]

    async def connect(self):
        user = self.scope.get('user')
        if not user or not getattr(user, 'is_authenticated', False):
            await self.close(code=4401)
            return

        meta = await _resolve_user_connection_meta(user)
        self.groups_joined = [user_group_name(meta['user_id'])]
        if meta['is_admin']:
            self.groups_joined.append(ADMIN_GROUP)

        for group in self.groups_joined:
            await self.channel_layer.group_add(group, self.channel_name)

        await self.accept()
        await self.send_json(
            {
                'type': 'connection_established',
                'data': {
                    'user_id': meta['user_id'],
                    'role': meta['role'],
                    'member_profile_id': meta['member_profile_id'],
                    'server_time': timezone.now().isoformat(),
                },
                'timestamp': timezone.now().isoformat(),
            }
        )

    async def disconnect(self, close_code):
        for group in getattr(self, 'groups_joined', []):
            await self.channel_layer.group_discard(group, self.channel_name)
        self.groups_joined = []

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        if content.get('type') == 'ping':
            now_iso = timezone.now().isoformat()
            await self.send_json(
                {
                    'type': 'pong',
                    'data': {'server_time': now_iso},
                    'timestamp': now_iso,
                }
            )

    async def realtime_event(self, event: dict):
        """Forward a group-broadcast realtime event to the connected client."""
        await self.send_json(
            {
                'type': event['event_type'],
                'data': event.get('data', {}),
                'timestamp': event.get('timestamp') or timezone.now().isoformat(),
            }
        )
