"""Django ORM adapter implementing TargetRepository for Stage 4 virtual targets.

Reads member available balance strictly via `savings.infrastructure.get_available_balance`
(never modifies SavingsEntry, Withdrawal, FIFO, or charges).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import logging
from typing import List, Optional, Tuple

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from authentication.models import MemberProfile
from notifications.infrastructure import DjangoNotificationRepository
from notifications_domain.use_cases import CreateTargetReachedNotificationUseCase
from realtime.events import emit_target_event
from savings.infrastructure import get_available_balance
from targets.models import SavingsTarget, TargetContribution
from targets_domain.entities import (
    ContributionRecord,
    TargetCategory,
    TargetRecord,
)
from targets_domain.policies import (
    allocate_balance_to_targets,
    select_dashboard_primary_target,
    to_target_view,
    to_whole_ugx,
)

logger = logging.getLogger(__name__)


def _to_target_record(obj: SavingsTarget, *, stored_saved: Optional[int] = None) -> TargetRecord:
    if stored_saved is None:
        agg = getattr(obj, 'stored_saved_total', None)
        if agg is not None:
            stored_saved = int(agg)
        else:
            stored_saved = int(
                obj.contributions.aggregate(total=Coalesce(Sum('amount'), 0))['total'] or 0
            )
    return TargetRecord(
        target_id=obj.pk,
        member_id=obj.member_id,
        name=obj.name,
        target_amount=int(obj.target_amount),
        stored_saved_amount=int(stored_saved),
        category=TargetCategory(obj.category),
        target_date=obj.target_date,
        is_priority=bool(obj.is_priority),
        is_draft=bool(obj.is_draft),
        is_archived=bool(obj.is_archived),
        created_at=obj.created_at,
        reached_notified_at=obj.reached_notified_at,
    )


class DjangoTargetRepository:
    """ORM implementation of TargetRepository."""

    def get_member_available_balance(self, *, member_profile_id: int) -> Decimal:
        return get_available_balance(member_profile_id)

    def get_member_unread_notifications(self, *, member_profile_id: int) -> int:
        return DjangoNotificationRepository().count_unread(
            member_profile_id=member_profile_id
        )

    def list_non_archived_for_member(
        self, *, member_profile_id: int
    ) -> Tuple[TargetRecord, ...]:
        qs = (
            SavingsTarget.objects.filter(
                member_id=member_profile_id, is_archived=False
            )
            .annotate(stored_saved_total=Coalesce(Sum('contributions__amount'), 0))
            .order_by('-is_priority', 'created_at', 'id')
        )
        return tuple(_to_target_record(obj) for obj in qs)

    def get_for_member(
        self, *, member_profile_id: int, target_id: int
    ) -> Optional[TargetRecord]:
        obj = (
            SavingsTarget.objects.filter(
                pk=target_id, member_id=member_profile_id
            )
            .annotate(stored_saved_total=Coalesce(Sum('contributions__amount'), 0))
            .first()
        )
        return _to_target_record(obj) if obj else None

    def create_target(
        self,
        *,
        member_profile_id: int,
        name: str,
        target_amount: int,
        category: TargetCategory,
        target_date: Optional[date],
        is_priority: bool,
        is_draft: bool,
    ) -> TargetRecord:
        obj = SavingsTarget.objects.create(
            member_id=member_profile_id,
            name=name,
            target_amount=target_amount,
            category=category.value,
            target_date=target_date,
            is_priority=is_priority,
            is_draft=is_draft,
            created_at=timezone.now(),
        )
        return _to_target_record(obj, stored_saved=0)

    def update_target(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        name: str,
        target_amount: int,
        category: TargetCategory,
        target_date: Optional[date],
        is_priority: bool,
        is_draft: bool,
    ) -> TargetRecord:
        obj = SavingsTarget.objects.get(pk=target_id, member_id=member_profile_id)
        obj.name = name
        obj.target_amount = target_amount
        obj.category = category.value
        obj.target_date = target_date
        obj.is_priority = is_priority
        obj.is_draft = is_draft
        obj.save(
            update_fields=[
                'name',
                'target_amount',
                'category',
                'target_date',
                'is_priority',
                'is_draft',
                'updated_at',
            ]
        )
        return _to_target_record(obj)

    def delete_draft(self, *, member_profile_id: int, target_id: int) -> None:
        SavingsTarget.objects.filter(
            pk=target_id, member_id=member_profile_id, is_draft=True
        ).delete()

    def archive_target(self, *, member_profile_id: int, target_id: int) -> None:
        SavingsTarget.objects.filter(
            pk=target_id, member_id=member_profile_id
        ).update(is_archived=True, archived_at=timezone.now())

    def add_contribution(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        amount: int,
        note: Optional[str],
    ) -> Tuple[ContributionRecord, TargetRecord]:
        target_obj = SavingsTarget.objects.get(
            pk=target_id, member_id=member_profile_id
        )
        contrib_obj = TargetContribution.objects.create(
            target=target_obj,
            amount=amount,
            note=note,
            created_at=timezone.now(),
        )
        contrib_rec = ContributionRecord(
            contribution_id=contrib_obj.pk,
            target_id=target_obj.pk,
            amount=int(contrib_obj.amount),
            note=contrib_obj.note,
            created_at=contrib_obj.created_at,
        )
        return contrib_rec, _to_target_record(target_obj)


def get_dashboard_primary_target_summary(
    *, member_profile_id: int, available_balance: Decimal
) -> Tuple[str, float]:
    """Resolve (target_name, target_progress) for Stage 2 Dashboard."""
    repo = DjangoTargetRepository()
    active_targets = repo.list_non_archived_for_member(
        member_profile_id=member_profile_id
    )
    return select_dashboard_primary_target(
        active_targets=active_targets,
        available_balance=available_balance,
    )


def _format_target_view_dict(item) -> dict:
    return {
        'id': item.id,
        'name': item.name,
        'saved_amount': item.saved_amount,
        'target_amount': item.target_amount,
        'category': item.category,
        'target_date': item.target_date,
        'is_priority': item.is_priority,
        'is_draft': item.is_draft,
        'status_caption': item.status_caption,
        'is_completed': item.is_completed,
        'is_underfunded': item.is_underfunded,
        'progress': item.progress,
    }


def reconcile_and_notify_reached_targets(
    member_profile_id: int,
    *,
    broadcast: bool = True,
    skip_broadcast_target_id: Optional[int] = None,
) -> List[dict]:
    """Deterministically evaluate active published targets for a member under row locks.

    - Fires a one-time 'Target reached' notification for any target that reaches 100%
      and still has `reached_notified_at=None` (never duplicates on refill or later calls).
    - Optionally broadcasts `target_updated` realtime events via `transaction.on_commit`.
    """
    with transaction.atomic():
        member = (
            MemberProfile.objects.select_for_update()
            .filter(pk=member_profile_id)
            .values('id', 'user_id')
            .first()
        )
        if not member:
            return []

        objs = list(
            SavingsTarget.objects.select_for_update()
            .filter(
                member_id=member_profile_id,
                is_archived=False,
                is_draft=False,
            )
            .order_by('-is_priority', 'created_at', 'id')
        )
        if not objs:
            return []

        records = [_to_target_record(obj, stored_saved=0) for obj in objs]
        available = get_available_balance(member_profile_id)
        decimal_allocs = allocate_balance_to_targets(
            active_targets=records, available_balance=available
        )

        now = timezone.now()
        notif_repo = DjangoNotificationRepository()
        formatted_items: List[dict] = []

        for obj, rec in zip(objs, records):
            allocated = decimal_allocs.get(obj.pk, Decimal("0"))
            target_dec = Decimal(obj.target_amount)

            if (
                target_dec > Decimal("0")
                and allocated >= target_dec
                and obj.reached_notified_at is None
            ):
                obj.reached_notified_at = now
                obj.save(update_fields=['reached_notified_at', 'updated_at'])
                CreateTargetReachedNotificationUseCase(notif_repo).execute(
                    member_profile_id=member_profile_id,
                    target_name=obj.name,
                    target_amount=int(obj.target_amount),
                )

            view = to_target_view(
                rec,
                effective_saved=to_whole_ugx(allocated),
                is_underfunded=False,
            )
            item_dict = _format_target_view_dict(view)
            formatted_items.append(item_dict)

            if broadcast and member['user_id'] and obj.pk != skip_broadcast_target_id:
                emit_target_event(
                    'updated',
                    member_user_id=member['user_id'],
                    target_data=item_dict,
                )

        return formatted_items


def safe_reconcile_member_targets(
    member_profile_id: int, *, broadcast: bool = True
) -> None:
    """Fail-safe target reconciliation & one-time reached notification hook for deposits/withdrawals."""
    try:
        reconcile_and_notify_reached_targets(
            member_profile_id, broadcast=broadcast
        )
    except Exception:
        logger.exception(
            "Failed to reconcile member targets (member_profile_id=%s)",
            member_profile_id,
        )
