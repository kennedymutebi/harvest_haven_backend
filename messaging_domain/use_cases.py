"""Pure-Python application use cases for Stage 5 messaging.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Callable

from .entities import (
    AdminChatMessageView,
    AdminConversationsPage,
    AdminThreadPage,
    ChatMessageRecord,
    MemberChatMessageView,
    MemberChatThreadPage,
    MessageSenderRole,
)
from .policies import (
    ConversationNotFoundError,
    MEMBER_MAX_MESSAGES_PER_HOUR,
    MessageRateLimitError,
    format_chat_date_label,
    validate_message_text,
    validate_pagination,
)
from .repositories import MessagingRepository


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_to_local_date(dt: datetime) -> date:
    return dt.date()


def _to_member_view(
    rec: ChatMessageRecord,
    *,
    today: date,
    to_local_date: Callable[[datetime], date],
) -> MemberChatMessageView:
    return MemberChatMessageView(
        id=str(rec.message_id),
        text=rec.text,
        is_from_me=(rec.sender_role == MessageSenderRole.MEMBER),
        date_label=format_chat_date_label(to_local_date(rec.created_at), today=today),
        created_at=rec.created_at.isoformat(),
        is_read=bool(rec.is_read),
    )


def _to_admin_view(
    rec: ChatMessageRecord,
    *,
    today: date,
    to_local_date: Callable[[datetime], date],
) -> AdminChatMessageView:
    return AdminChatMessageView(
        id=str(rec.message_id),
        text=rec.text,
        sender_role=rec.sender_role.value,
        sender_id=rec.sender_user_id,
        sender_name=rec.sender_name,
        is_read=rec.is_read,
        date_label=format_chat_date_label(to_local_date(rec.created_at), today=today),
        created_at=rec.created_at.isoformat(),
    )


class GetMemberMessagesUseCase:
    """Load member's own chat thread (oldest-to-newest in page) and mark admin replies read."""

    def __init__(
        self,
        repo: MessagingRepository,
        *,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
    ):
        self._repo = repo
        self._today_provider = today_provider
        self._to_local_date = to_local_date

    def execute(
        self, *, member_profile_id: int, page: int = 1, page_size: int = 50
    ) -> MemberChatThreadPage:
        page, page_size = validate_pagination(page=page, page_size=page_size)
        offset = (page - 1) * page_size

        self._repo.mark_admin_replies_read_by_member(
            member_profile_id=member_profile_id
        )
        total_count, records = self._repo.list_thread_page_oldest_first(
            member_profile_id=member_profile_id, offset=offset, limit=page_size
        )
        unread_notifications = self._repo.get_member_unread_notifications(
            member_profile_id=member_profile_id
        )
        today = self._today_provider()
        return MemberChatThreadPage(
            unread_notifications=unread_notifications,
            count=total_count,
            page=page,
            page_size=page_size,
            messages=tuple(
                _to_member_view(r, today=today, to_local_date=self._to_local_date)
                for r in records
            ),
        )


class SendMemberMessageUseCase:
    """Send a member message into own thread, enforcing max 20 messages/hour."""

    def __init__(
        self,
        repo: MessagingRepository,
        *,
        clock: Callable[[], datetime] = _utc_now,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
        max_per_hour: int = MEMBER_MAX_MESSAGES_PER_HOUR,
    ):
        self._repo = repo
        self._clock = clock
        self._today_provider = today_provider
        self._to_local_date = to_local_date
        self._max_per_hour = max_per_hour

    def execute(
        self, *, member_profile_id: int, sender_user_id: int, text: object
    ) -> MemberChatMessageView:
        clean_text = validate_message_text(text)

        window_start = self._clock() - timedelta(hours=1)
        recent_count = self._repo.count_member_messages_since(
            member_profile_id=member_profile_id, since=window_start
        )
        if recent_count >= self._max_per_hour:
            raise MessageRateLimitError(
                f"Message rate limit exceeded (max {self._max_per_hour} messages per hour). "
                "Please try again later."
            )

        created = self._repo.create_member_message(
            member_profile_id=member_profile_id,
            sender_user_id=sender_user_id,
            text=clean_text,
        )
        return _to_member_view(
            created,
            today=self._today_provider(),
            to_local_date=self._to_local_date,
        )


class ListAdminConversationsUseCase:
    """List paginated member conversations newest activity first."""

    def __init__(self, repo: MessagingRepository):
        self._repo = repo

    def execute(self, *, page: int = 1, page_size: int = 25) -> AdminConversationsPage:
        page, page_size = validate_pagination(page=page, page_size=page_size)
        offset = (page - 1) * page_size
        total_count, summaries = self._repo.list_conversations(
            offset=offset, limit=page_size
        )
        return AdminConversationsPage(
            count=total_count,
            page=page,
            page_size=page_size,
            results=summaries,
        )


class GetAdminConversationThreadUseCase:
    """Load a member's thread for admin and mark member-sent messages read."""

    def __init__(
        self,
        repo: MessagingRepository,
        *,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
    ):
        self._repo = repo
        self._today_provider = today_provider
        self._to_local_date = to_local_date

    def execute(
        self, *, member_profile_id: int, page: int = 1, page_size: int = 50
    ) -> AdminThreadPage:
        page, page_size = validate_pagination(page=page, page_size=page_size)
        member_info = self._repo.get_member_info(member_profile_id=member_profile_id)
        if member_info is None:
            raise ConversationNotFoundError("Member conversation not found.")

        self._repo.mark_member_messages_read_by_admin(
            member_profile_id=member_profile_id
        )
        offset = (page - 1) * page_size
        total_count, records = self._repo.list_thread_page_oldest_first(
            member_profile_id=member_profile_id, offset=offset, limit=page_size
        )
        today = self._today_provider()
        mid, membership_id, member_name = member_info
        return AdminThreadPage(
            member_id=mid,
            membership_id=membership_id,
            member_name=member_name,
            count=total_count,
            page=page,
            page_size=page_size,
            messages=tuple(
                _to_admin_view(r, today=today, to_local_date=self._to_local_date)
                for r in records
            ),
        )


class SendAdminReplyUseCase:
    """Admin replies into a member's thread, storing the replying admin."""

    def __init__(
        self,
        repo: MessagingRepository,
        *,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
    ):
        self._repo = repo
        self._today_provider = today_provider
        self._to_local_date = to_local_date

    def execute(
        self, *, member_profile_id: int, admin_user_id: int, text: object
    ) -> AdminChatMessageView:
        clean_text = validate_message_text(text)
        if self._repo.get_member_info(member_profile_id=member_profile_id) is None:
            raise ConversationNotFoundError("Member conversation not found.")

        created = self._repo.create_admin_reply(
            member_profile_id=member_profile_id,
            admin_user_id=admin_user_id,
            text=clean_text,
        )
        return _to_admin_view(
            created,
            today=self._today_provider(),
            to_local_date=self._to_local_date,
        )
