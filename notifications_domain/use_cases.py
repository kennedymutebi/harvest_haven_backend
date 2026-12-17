"""Pure-Python application use cases for Stage 3 notifications.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Callable, Iterable, Optional
import uuid

from .entities import (
    AdminSendResult,
    AdminSentNotificationsPage,
    MemberNotificationsPage,
    NotificationCategory,
    NotificationRecord,
    NotificationViewItem,
)
from .policies import (
    InvalidRecipientsError,
    NotificationNotFoundError,
    build_admin_reply_notification_content,
    build_deposit_notification_content,
    build_password_changed_notification_content,
    build_target_reached_notification_content,
    build_withdrawal_notification_content,
    format_notification_date_label,
    validate_admin_send_input,
    validate_pagination,
)
from .repositories import NotificationRepository


def _default_to_local_date(dt: datetime) -> date:
    return dt.date()


def _to_view_item(
    rec: NotificationRecord,
    *,
    today: date,
    to_local_date: Callable[[datetime], date],
) -> NotificationViewItem:
    return NotificationViewItem(
        id=str(rec.notification_id),
        category=rec.category.value,
        title=rec.title,
        body=rec.body,
        date_label=format_notification_date_label(
            to_local_date(rec.created_at), today=today
        ),
        is_read=rec.is_read,
        created_at=rec.created_at.isoformat(),
    )


class ListMemberNotificationsUseCase:
    """List paginated notifications for the authenticated member (newest first)."""

    def __init__(
        self,
        repo: NotificationRepository,
        *,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
    ):
        self._repo = repo
        self._today_provider = today_provider
        self._to_local_date = to_local_date

    def execute(
        self, *, member_profile_id: int, page: int = 1, page_size: int = 25
    ) -> MemberNotificationsPage:
        page, page_size = validate_pagination(page=page, page_size=page_size)
        offset = (page - 1) * page_size
        total_count, unread_count, records = self._repo.list_for_member(
            member_profile_id=member_profile_id, offset=offset, limit=page_size
        )
        today = self._today_provider()
        return MemberNotificationsPage(
            unread_count=unread_count,
            count=total_count,
            page=page,
            page_size=page_size,
            results=tuple(
                _to_view_item(r, today=today, to_local_date=self._to_local_date)
                for r in records
            ),
        )


class MarkNotificationReadUseCase:
    """Mark one notification as read strictly for its owning member."""

    def __init__(
        self,
        repo: NotificationRepository,
        *,
        today_provider: Callable[[], date] = date.today,
        to_local_date: Callable[[datetime], date] = _default_to_local_date,
    ):
        self._repo = repo
        self._today_provider = today_provider
        self._to_local_date = to_local_date

    def execute(
        self, *, member_profile_id: int, notification_id: int
    ) -> NotificationViewItem:
        updated = self._repo.mark_read(
            member_profile_id=member_profile_id, notification_id=notification_id
        )
        if updated is None:
            raise NotificationNotFoundError("Notification not found.")
        return _to_view_item(
            updated,
            today=self._today_provider(),
            to_local_date=self._to_local_date,
        )


class MarkAllNotificationsReadUseCase:
    """Mark all unread notifications for the authenticated member as read."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(self, *, member_profile_id: int) -> int:
        return self._repo.mark_all_read(member_profile_id=member_profile_id)


class SendAdminNotificationUseCase:
    """Admin-only dispatch of plain-text 'alert' notifications to selected or all active members."""

    def __init__(
        self,
        repo: NotificationRepository,
        *,
        batch_id_factory: Callable[[], str] = lambda: str(uuid.uuid4()),
    ):
        self._repo = repo
        self._batch_id_factory = batch_id_factory

    def execute(
        self,
        *,
        created_by_user_id: int,
        title: object,
        body: object,
        member_ids: Optional[Iterable[object]] = None,
        send_all: object = False,
        confirm: object = False,
    ) -> AdminSendResult:
        clean_title, clean_body, validated_ids, is_broadcast = validate_admin_send_input(
            title=title,
            body=body,
            member_ids=member_ids,
            send_all=send_all,
            confirm=confirm,
        )

        if is_broadcast:
            target_ids = self._repo.get_all_active_member_ids()
            if not target_ids:
                raise InvalidRecipientsError(
                    "No active members found to receive this notification."
                )
        else:
            valid_ids, invalid_ids = self._repo.resolve_active_member_ids(validated_ids)
            if invalid_ids:
                joined = ", ".join(str(i) for i in invalid_ids)
                raise InvalidRecipientsError(
                    f"Unknown or inactive member_ids: {joined}.",
                    invalid_ids=invalid_ids,
                )
            target_ids = valid_ids

        return self._repo.bulk_create_admin_alert(
            batch_id=self._batch_id_factory(),
            created_by_user_id=created_by_user_id,
            member_ids=target_ids,
            category=NotificationCategory.ALERT,
            title=clean_title,
            body=clean_body,
        )


class ListAdminSentNotificationsUseCase:
    """Paginated audit log of admin-sent notification batches."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(
        self, *, page: int = 1, page_size: int = 25
    ) -> AdminSentNotificationsPage:
        page, page_size = validate_pagination(page=page, page_size=page_size)
        offset = (page - 1) * page_size
        total_count, batches = self._repo.list_admin_sent_batches(
            offset=offset, limit=page_size
        )
        return AdminSentNotificationsPage(
            count=total_count,
            page=page,
            page_size=page_size,
            results=batches,
        )


class CreateDepositNotificationUseCase:
    """Auto-create a 'saving' notification when a deposit is recorded."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, amount: Decimal, entry_date: date
    ) -> NotificationRecord:
        category, title, body = build_deposit_notification_content(
            amount=amount, entry_date=entry_date
        )
        return self._repo.create_system_notification(
            member_profile_id=member_profile_id,
            category=category,
            title=title,
            body=body,
        )


class CreateWithdrawalNotificationUseCase:
    """Auto-create a 'withdraw' notification when a withdrawal is recorded."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, amount: Decimal, entry_date: date
    ) -> NotificationRecord:
        category, title, body = build_withdrawal_notification_content(
            amount=amount, entry_date=entry_date
        )
        return self._repo.create_system_notification(
            member_profile_id=member_profile_id,
            category=category,
            title=title,
            body=body,
        )


class CreatePasswordChangedNotificationUseCase:
    """Auto-create an 'account' notification when a member changes/resets password."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(self, *, member_profile_id: int) -> NotificationRecord:
        category, title, body = build_password_changed_notification_content()
        return self._repo.create_system_notification(
            member_profile_id=member_profile_id,
            category=category,
            title=title,
            body=body,
        )


class CreateAdminReplyNotificationUseCase:
    """Auto-create an 'alert' notification when an admin replies in support chat."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(self, *, member_profile_id: int, reply_preview: str) -> NotificationRecord:
        category, title, body = build_admin_reply_notification_content(
            reply_preview=reply_preview
        )
        return self._repo.create_system_notification(
            member_profile_id=member_profile_id,
            category=category,
            title=title,
            body=body,
        )


class CreateTargetReachedNotificationUseCase:
    """Auto-create a one-time 'finance' notification when a savings target reaches 100%."""

    def __init__(self, repo: NotificationRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, target_name: str, target_amount: int
    ) -> NotificationRecord:
        category, title, body = build_target_reached_notification_content(
            target_name=target_name, target_amount=target_amount
        )
        return self._repo.create_system_notification(
            member_profile_id=member_profile_id,
            category=category,
            title=title,
            body=body,
        )
