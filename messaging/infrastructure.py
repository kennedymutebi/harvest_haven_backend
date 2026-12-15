"""Django ORM adapter implementing MessagingRepository for Stage 5."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

from django.db.models import Count, Max, Q
from django.utils import timezone

from authentication.models import MemberProfile
from messaging.models import ChatMessage
from messaging_domain.entities import (
    AdminConversationSummary,
    ChatMessageRecord,
    MessageSenderRole,
)
from messaging_domain.policies import build_message_preview
from notifications.infrastructure import DjangoNotificationRepository


def _user_display_name(user, fallback: str = 'Support') -> str:
    if user is None:
        return fallback
    full = (user.get_full_name() or '').strip()
    return full or user.username or fallback


def _to_record(obj: ChatMessage) -> ChatMessageRecord:
    fallback = 'Member' if obj.sender_role == 'member' else 'Support Admin'
    return ChatMessageRecord(
        message_id=obj.pk,
        member_id=obj.member_id,
        sender_role=MessageSenderRole(obj.sender_role),
        sender_user_id=obj.sender_id,
        sender_name=_user_display_name(obj.sender, fallback=fallback),
        text=obj.text,
        is_read=bool(obj.is_read),
        created_at=obj.created_at,
    )


class DjangoMessagingRepository:
    """ORM implementation of MessagingRepository."""

    def get_member_unread_notifications(self, *, member_profile_id: int) -> int:
        return DjangoNotificationRepository().count_unread(
            member_profile_id=member_profile_id
        )

    def get_member_info(
        self, *, member_profile_id: int
    ) -> Optional[Tuple[int, str, str]]:
        member = (
            MemberProfile.objects.select_related('user')
            .filter(pk=member_profile_id)
            .first()
        )
        if member is None:
            return None
        return (
            member.pk,
            member.membership_id,
            _user_display_name(member.user, fallback=member.membership_id),
        )

    def list_thread_page_oldest_first(
        self, *, member_profile_id: int, offset: int, limit: int
    ) -> Tuple[int, Tuple[ChatMessageRecord, ...]]:
        qs = ChatMessage.objects.filter(member_id=member_profile_id).select_related('sender')
        total_count = qs.count()
        # Page 1 selects the latest `limit` messages, then reverses to oldest-to-newest.
        desc_rows = list(qs.order_by('-created_at', '-id')[offset : offset + limit])
        desc_rows.reverse()
        return total_count, tuple(_to_record(obj) for obj in desc_rows)

    def mark_admin_replies_read_by_member(self, *, member_profile_id: int) -> int:
        return ChatMessage.objects.filter(
            member_id=member_profile_id,
            sender_role='admin',
            is_read=False,
        ).update(is_read=True, read_at=timezone.now())

    def mark_member_messages_read_by_admin(self, *, member_profile_id: int) -> int:
        return ChatMessage.objects.filter(
            member_id=member_profile_id,
            sender_role='member',
            is_read=False,
        ).update(is_read=True, read_at=timezone.now())

    def count_member_messages_since(
        self, *, member_profile_id: int, since: datetime
    ) -> int:
        return ChatMessage.objects.filter(
            member_id=member_profile_id,
            sender_role='member',
            created_at__gte=since,
        ).count()

    def create_member_message(
        self, *, member_profile_id: int, sender_user_id: int, text: str
    ) -> ChatMessageRecord:
        obj = ChatMessage.objects.create(
            member_id=member_profile_id,
            sender_id=sender_user_id,
            sender_role='member',
            text=text,
            is_read=False,
            created_at=timezone.now(),
        )
        obj = ChatMessage.objects.select_related('sender').get(pk=obj.pk)
        return _to_record(obj)

    def create_admin_reply(
        self, *, member_profile_id: int, admin_user_id: int, text: str
    ) -> ChatMessageRecord:
        obj = ChatMessage.objects.create(
            member_id=member_profile_id,
            sender_id=admin_user_id,
            sender_role='admin',
            text=text,
            is_read=False,
            created_at=timezone.now(),
        )
        obj = ChatMessage.objects.select_related('sender').get(pk=obj.pk)
        return _to_record(obj)

    def list_conversations(
        self, *, offset: int, limit: int
    ) -> Tuple[int, Tuple[AdminConversationSummary, ...]]:
        grouped_qs = (
            ChatMessage.objects.values('member_id')
            .annotate(
                last_at=Max('created_at'),
                last_id=Max('id'),
                unread_count=Count(
                    'id', filter=Q(sender_role='member', is_read=False)
                ),
            )
            .order_by('-last_at', '-last_id')
        )
        total_count = grouped_qs.count()
        page_rows = list(grouped_qs[offset : offset + limit])
        if not page_rows:
            return total_count, ()

        member_ids = [r['member_id'] for r in page_rows]
        last_ids = [r['last_id'] for r in page_rows]

        members_by_id = {
            m.pk: m
            for m in MemberProfile.objects.filter(pk__in=member_ids).select_related('user')
        }
        last_msgs_by_id = {
            msg.pk: msg
            for msg in ChatMessage.objects.filter(pk__in=last_ids)
        }

        summaries = []
        for row in page_rows:
            member = members_by_id.get(row['member_id'])
            last_msg = last_msgs_by_id.get(row['last_id'])
            if member is None or last_msg is None:
                continue
            summaries.append(
                AdminConversationSummary(
                    member_id=member.pk,
                    membership_id=member.membership_id,
                    member_name=_user_display_name(
                        member.user, fallback=member.membership_id
                    ),
                    unread_count=int(row['unread_count']),
                    last_message_preview=build_message_preview(last_msg.text),
                    last_message_sender=last_msg.sender_role,
                    last_message_at=last_msg.created_at,
                )
            )
        return total_count, tuple(summaries)
