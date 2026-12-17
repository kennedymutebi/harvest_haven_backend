"""Django ORM adapter & fail-safe event hooks for Stage 3 notifications."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import logging
from typing import Optional, Sequence, Tuple
import uuid

from django.db import transaction
from django.db.models import Count, Min
from django.utils import timezone

from authentication.models import MemberProfile
from notifications.models import Notification
from notifications_domain.entities import (
    AdminSendResult,
    AdminSentBatchRecord,
    NotificationCategory,
    NotificationRecord,
)
from notifications_domain.use_cases import (
    CreateAdminReplyNotificationUseCase,
    CreateDepositNotificationUseCase,
    CreatePasswordChangedNotificationUseCase,
    CreateTargetReachedNotificationUseCase,
    CreateWithdrawalNotificationUseCase,
)
from notifications_domain.policies import format_notification_date_label
from realtime.events import (
    emit_admin_notification_sent,
    emit_notification_created,
)

logger = logging.getLogger(__name__)


def _to_record(obj: Notification) -> NotificationRecord:
    return NotificationRecord(
        notification_id=obj.pk,
        member_id=obj.member_id,
        category=NotificationCategory(obj.category),
        title=obj.title,
        body=obj.body,
        is_read=bool(obj.is_read),
        created_at=obj.created_at,
        created_by_id=obj.created_by_id,
        batch_id=str(obj.batch_id) if obj.batch_id else None,
    )


class DjangoNotificationRepository:
    """ORM implementation of NotificationRepository."""

    def list_for_member(
        self, *, member_profile_id: int, offset: int, limit: int
    ) -> Tuple[int, int, Tuple[NotificationRecord, ...]]:
        qs = Notification.objects.filter(member_id=member_profile_id)
        total_count = qs.count()
        unread_count = qs.filter(is_read=False).count()
        rows = qs.order_by('-created_at', '-id')[offset : offset + limit]
        return total_count, unread_count, tuple(_to_record(obj) for obj in rows)

    def count_unread(self, *, member_profile_id: int) -> int:
        return Notification.objects.filter(
            member_id=member_profile_id, is_read=False
        ).count()

    def mark_read(
        self, *, member_profile_id: int, notification_id: int
    ) -> Optional[NotificationRecord]:
        obj = Notification.objects.filter(
            pk=notification_id, member_id=member_profile_id
        ).first()
        if obj is None:
            return None
        if not obj.is_read:
            obj.is_read = True
            obj.read_at = timezone.now()
            obj.save(update_fields=['is_read', 'read_at'])
        return _to_record(obj)

    def mark_all_read(self, *, member_profile_id: int) -> int:
        return Notification.objects.filter(
            member_id=member_profile_id, is_read=False
        ).update(is_read=True, read_at=timezone.now())

    def create_system_notification(
        self,
        *,
        member_profile_id: int,
        category: NotificationCategory,
        title: str,
        body: str,
    ) -> NotificationRecord:
        obj = Notification.objects.create(
            member_id=member_profile_id,
            category=category.value,
            title=title,
            body=body,
            created_by=None,
            batch_id=None,
            created_at=timezone.now(),
        )
        user_id = (
            MemberProfile.objects.filter(pk=member_profile_id)
            .values_list('user_id', flat=True)
            .first()
        )
        unread_count = Notification.objects.filter(
            member_id=member_profile_id, is_read=False
        ).count()
        emit_notification_created(
            notification_id=obj.pk,
            member_user_id=user_id,
            category=obj.category,
            title=obj.title,
            body=obj.body,
            date_label=format_notification_date_label(
                timezone.localdate(obj.created_at), today=timezone.localdate()
            ),
            created_at=obj.created_at,
            unread_count=unread_count,
        )
        return _to_record(obj)

    def resolve_active_member_ids(
        self, requested_ids: Sequence[int]
    ) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
        active_set = set(
            MemberProfile.objects.filter(
                pk__in=requested_ids, is_active_member=True
            ).values_list('id', flat=True)
        )
        valid = tuple(i for i in requested_ids if i in active_set)
        invalid = tuple(i for i in requested_ids if i not in active_set)
        return valid, invalid

    def get_all_active_member_ids(self) -> Tuple[int, ...]:
        return tuple(
            MemberProfile.objects.filter(is_active_member=True)
            .order_by('id')
            .values_list('id', flat=True)
        )

    def bulk_create_admin_alert(
        self,
        *,
        batch_id: str,
        created_by_user_id: int,
        member_ids: Sequence[int],
        category: NotificationCategory,
        title: str,
        body: str,
    ) -> AdminSendResult:
        batch_uuid = uuid.UUID(batch_id)
        now = timezone.now()
        objs = [
            Notification(
                member_id=mid,
                category=category.value,
                title=title,
                body=body,
                is_read=False,
                created_by_id=created_by_user_id,
                batch_id=batch_uuid,
                created_at=now,
            )
            for mid in member_ids
        ]
        with transaction.atomic():
            Notification.objects.bulk_create(objs, batch_size=500)
            recipient_user_ids = list(
                MemberProfile.objects.filter(pk__in=member_ids)
                .values_list('user_id', flat=True)
            )
            emit_admin_notification_sent(
                batch_id=str(batch_uuid),
                category=category.value,
                title=title,
                body=body,
                recipient_count=len(objs),
                created_at=now,
                recipient_user_ids=recipient_user_ids,
            )

        return AdminSendResult(
            batch_id=str(batch_uuid),
            category=category.value,
            title=title,
            body=body,
            recipient_count=len(objs),
            created_at=now,
        )

    def list_admin_sent_batches(
        self, *, offset: int, limit: int
    ) -> Tuple[int, Tuple[AdminSentBatchRecord, ...]]:
        grouped_qs = (
            Notification.objects.filter(batch_id__isnull=False)
            .values(
                'batch_id',
                'category',
                'title',
                'body',
                'created_by_id',
                'created_by__first_name',
                'created_by__last_name',
                'created_by__username',
                'created_by__email',
            )
            .annotate(
                recipient_count=Count('id'),
                sent_at=Min('created_at'),
            )
            .order_by('-sent_at', '-batch_id')
        )
        total_count = grouped_qs.count()
        rows = list(grouped_qs[offset : offset + limit])

        items = []
        for row in rows:
            first = (row.get('created_by__first_name') or '').strip()
            last = (row.get('created_by__last_name') or '').strip()
            full_name = f"{first} {last}".strip() or (row.get('created_by__username') or 'Admin')
            items.append(
                AdminSentBatchRecord(
                    batch_id=str(row['batch_id']),
                    category=row['category'],
                    title=row['title'],
                    body=row['body'],
                    sent_by_id=row['created_by_id'],
                    sent_by_name=full_name,
                    sent_by_email=row.get('created_by__email'),
                    recipient_count=int(row['recipient_count']),
                    created_at=row['sent_at'],
                )
            )
        return total_count, tuple(items)


# ---------------------------------------------------------------------------
# Fail-safe auto-notification helpers (NEVER break deposit/withdrawal/auth!)
# ---------------------------------------------------------------------------

def safe_notify_deposit_recorded(
    *, member_profile_id: int, amount: Decimal, entry_date: date
) -> None:
    """Create deposit notification inside its own savepoint; never breaks deposit."""
    try:
        with transaction.atomic():
            CreateDepositNotificationUseCase(DjangoNotificationRepository()).execute(
                member_profile_id=member_profile_id,
                amount=amount,
                entry_date=entry_date,
            )
    except Exception:
        logger.exception(
            "Failed to create auto-notification for deposit (member_profile_id=%s)",
            member_profile_id,
        )


def safe_notify_withdrawal_recorded(
    *, member_profile_id: int, amount: Decimal, entry_date: date
) -> None:
    """Create withdrawal notification inside its own savepoint; never breaks withdrawal."""
    try:
        with transaction.atomic():
            CreateWithdrawalNotificationUseCase(DjangoNotificationRepository()).execute(
                member_profile_id=member_profile_id,
                amount=amount,
                entry_date=entry_date,
            )
    except Exception:
        logger.exception(
            "Failed to create auto-notification for withdrawal (member_profile_id=%s)",
            member_profile_id,
        )


def safe_notify_password_changed(*, member_profile_id: int) -> None:
    """Create password-change notification inside its own savepoint; never breaks auth."""
    try:
        with transaction.atomic():
            CreatePasswordChangedNotificationUseCase(DjangoNotificationRepository()).execute(
                member_profile_id=member_profile_id,
            )
    except Exception:
        logger.exception(
            "Failed to create auto-notification for password change (member_profile_id=%s)",
            member_profile_id,
        )


def safe_notify_admin_reply(*, member_profile_id: int, reply_preview: str) -> None:
    """Create 'alert' notification for an admin reply inside its own savepoint; never fails reply."""
    try:
        with transaction.atomic():
            CreateAdminReplyNotificationUseCase(DjangoNotificationRepository()).execute(
                member_profile_id=member_profile_id,
                reply_preview=reply_preview,
            )
    except Exception:
        logger.exception(
            "Failed to create auto-notification for admin reply (member_profile_id=%s)",
            member_profile_id,
        )


def safe_notify_target_reached(
    *, member_profile_id: int, target_name: str, target_amount: int
) -> None:
    """Create one-time 'Target reached' notification inside its own savepoint."""
    try:
        with transaction.atomic():
            CreateTargetReachedNotificationUseCase(DjangoNotificationRepository()).execute(
                member_profile_id=member_profile_id,
                target_name=target_name,
                target_amount=target_amount,
            )
    except Exception:
        logger.exception(
            "Failed to create target-reached notification (member_profile_id=%s)",
            member_profile_id,
        )
