"""Repository port for Stage 5 messaging.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, Tuple

from .entities import AdminConversationSummary, ChatMessageRecord


class MessagingRepository(Protocol):
    def get_member_unread_notifications(self, *, member_profile_id: int) -> int: ...

    def get_member_info(
        self, *, member_profile_id: int
    ) -> Optional[Tuple[int, str, str]]:
        """Return (member_id, membership_id, member_name) or None."""
        ...

    def list_thread_page_oldest_first(
        self, *, member_profile_id: int, offset: int, limit: int
    ) -> Tuple[int, Tuple[ChatMessageRecord, ...]]:
        """Return (total_count, page_messages_oldest_to_newest).

        Page 1 (offset=0) selects the newest `limit` messages and returns them
        sorted oldest-to-newest within the page (matching Flutter ChatPage).
        """
        ...

    def mark_admin_replies_read_by_member(self, *, member_profile_id: int) -> int: ...

    def mark_member_messages_read_by_admin(self, *, member_profile_id: int) -> int: ...

    def count_member_messages_since(
        self, *, member_profile_id: int, since: datetime
    ) -> int: ...

    def create_member_message(
        self, *, member_profile_id: int, sender_user_id: int, text: str
    ) -> ChatMessageRecord: ...

    def create_admin_reply(
        self, *, member_profile_id: int, admin_user_id: int, text: str
    ) -> ChatMessageRecord: ...

    def list_conversations(
        self, *, offset: int, limit: int
    ) -> Tuple[int, Tuple[AdminConversationSummary, ...]]: ...
