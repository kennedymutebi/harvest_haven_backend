"""Repository port for Stage 3 notifications.

Zero Django or DRF imports.
"""

from __future__ import annotations

from typing import Optional, Protocol, Sequence, Tuple

from .entities import (
    AdminSendResult,
    AdminSentBatchRecord,
    NotificationCategory,
    NotificationRecord,
)


class NotificationRepository(Protocol):
    def list_for_member(
        self, *, member_profile_id: int, offset: int, limit: int
    ) -> Tuple[int, int, Tuple[NotificationRecord, ...]]:
        """Return (total_count, unread_count, page_items) newest first."""
        ...

    def count_unread(self, *, member_profile_id: int) -> int: ...

    def mark_read(
        self, *, member_profile_id: int, notification_id: int
    ) -> Optional[NotificationRecord]: ...

    def mark_all_read(self, *, member_profile_id: int) -> int: ...

    def create_system_notification(
        self,
        *,
        member_profile_id: int,
        category: NotificationCategory,
        title: str,
        body: str,
    ) -> NotificationRecord: ...

    def resolve_active_member_ids(
        self, requested_ids: Sequence[int]
    ) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
        """Return (valid_active_ids, unknown_or_inactive_ids)."""
        ...

    def get_all_active_member_ids(self) -> Tuple[int, ...]: ...

    def bulk_create_admin_alert(
        self,
        *,
        batch_id: str,
        created_by_user_id: int,
        member_ids: Sequence[int],
        category: NotificationCategory,
        title: str,
        body: str,
    ) -> AdminSendResult: ...

    def list_admin_sent_batches(
        self, *, offset: int, limit: int
    ) -> Tuple[int, Tuple[AdminSentBatchRecord, ...]]: ...
