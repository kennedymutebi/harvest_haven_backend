"""Pure-Python application use cases for Stage 4 virtual savings targets.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from .entities import (
    ContributionResult,
    DeleteOrArchiveResult,
    TargetViewItem,
    TargetsOverviewSnapshot,
)
from .policies import (
    TargetNotFoundError,
    TargetValidationError,
    allocate_balance_to_targets,
    to_target_view,
    to_whole_ugx,
    validate_category,
    validate_status_filter,
    validate_target_name,
    validate_whole_ugx_input,
)
from .repositories import TargetRepository

_UNSET = object()


class ListMemberTargetsUseCase:
    """List published targets (with optional status filter) + drafts for member."""

    def __init__(self, repo: TargetRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, status_filter: Optional[str] = "all"
    ) -> TargetsOverviewSnapshot:
        status_mode = validate_status_filter(status_filter)
        raw_available = self._repo.get_member_available_balance(
            member_profile_id=member_profile_id
        )
        available = max(0, to_whole_ugx(raw_available))
        unread = self._repo.get_member_unread_notifications(
            member_profile_id=member_profile_id
        )
        all_rows = self._repo.list_non_archived_for_member(
            member_profile_id=member_profile_id
        )

        published = [r for r in all_rows if not r.is_draft]
        drafts = [r for r in all_rows if r.is_draft]

        decimal_allocs = allocate_balance_to_targets(
            active_targets=published, available_balance=raw_available
        )
        total_earmarked = to_whole_ugx(sum(decimal_allocs.values(), Decimal("0")))

        ordered_published = sorted(
            published, key=lambda r: (not r.is_priority, r.created_at, r.target_id)
        )
        target_views = []
        for r in ordered_published:
            eff_saved = to_whole_ugx(decimal_allocs.get(r.target_id, Decimal("0")))
            view = to_target_view(
                r, effective_saved=eff_saved, is_underfunded=False
            )
            if status_mode == "in_progress" and view.is_completed:
                continue
            if status_mode == "completed" and not view.is_completed:
                continue
            target_views.append(view)

        ordered_drafts = sorted(drafts, key=lambda r: (r.created_at, r.target_id), reverse=True)
        draft_views = [
            to_target_view(r, effective_saved=0, is_underfunded=False)
            for r in ordered_drafts
        ]

        return TargetsOverviewSnapshot(
            unread_notifications=unread,
            available_balance=available,
            total_earmarked=total_earmarked,
            targets=tuple(target_views),
            drafts=tuple(draft_views),
        )


class CreateTargetUseCase:
    """Create a published virtual target or save a draft (`is_draft=True`)."""

    def __init__(self, repo: TargetRepository):
        self._repo = repo

    def execute(
        self,
        *,
        member_profile_id: int,
        name: object,
        target_amount: object,
        category: object = "general",
        target_date: Optional[date] = None,
        is_priority: object = False,
        is_draft: object = False,
    ) -> TargetViewItem:
        if not isinstance(is_priority, bool):
            raise TargetValidationError("'is_priority' must be a boolean.")
        if not isinstance(is_draft, bool):
            raise TargetValidationError("'is_draft' must be a boolean.")

        clean_name = validate_target_name(name)
        clean_amount = validate_whole_ugx_input(
            target_amount, field_name="target_amount", allow_zero=is_draft
        )
        clean_category = validate_category(category)

        created = self._repo.create_target(
            member_profile_id=member_profile_id,
            name=clean_name,
            target_amount=clean_amount,
            category=clean_category,
            target_date=target_date,
            is_priority=is_priority,
            is_draft=is_draft,
        )
        if created.is_draft:
            return to_target_view(created, effective_saved=0, is_underfunded=False)

        raw_available = self._repo.get_member_available_balance(
            member_profile_id=member_profile_id
        )
        published = [
            r
            for r in self._repo.list_non_archived_for_member(
                member_profile_id=member_profile_id
            )
            if not r.is_draft
        ]
        decimal_allocs = allocate_balance_to_targets(
            active_targets=published, available_balance=raw_available
        )
        eff_saved = to_whole_ugx(decimal_allocs.get(created.target_id, Decimal("0")))
        return to_target_view(created, effective_saved=eff_saved, is_underfunded=False)


class UpdateTargetUseCase:
    """Edit a target/draft or publish a draft (`is_draft: false`)."""

    def __init__(self, repo: TargetRepository):
        self._repo = repo

    def execute(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        name: object = _UNSET,
        target_amount: object = _UNSET,
        category: object = _UNSET,
        target_date: object = _UNSET,
        is_priority: object = _UNSET,
        is_draft: object = _UNSET,
    ) -> TargetViewItem:
        existing = self._repo.get_for_member(
            member_profile_id=member_profile_id, target_id=target_id
        )
        if existing is None or existing.is_archived:
            raise TargetNotFoundError("Target not found.")

        new_is_draft = existing.is_draft
        if is_draft is not _UNSET:
            if not isinstance(is_draft, bool):
                raise TargetValidationError("'is_draft' must be a boolean.")
            if not existing.is_draft and is_draft:
                raise TargetValidationError(
                    "Published targets cannot be converted back into drafts."
                )
            new_is_draft = is_draft

        new_name = existing.name if name is _UNSET else validate_target_name(name)
        raw_amount = existing.target_amount if target_amount is _UNSET else target_amount
        new_amount = validate_whole_ugx_input(
            raw_amount, field_name="target_amount", allow_zero=new_is_draft
        )
        new_category = (
            existing.category if category is _UNSET else validate_category(category)
        )
        new_date = existing.target_date if target_date is _UNSET else target_date
        if is_priority is _UNSET:
            new_priority = existing.is_priority
        else:
            if not isinstance(is_priority, bool):
                raise TargetValidationError("'is_priority' must be a boolean.")
            new_priority = is_priority

        updated = self._repo.update_target(
            member_profile_id=member_profile_id,
            target_id=target_id,
            name=new_name,
            target_amount=new_amount,
            category=new_category,
            target_date=new_date,
            is_priority=new_priority,
            is_draft=new_is_draft,
        )

        if updated.is_draft:
            return to_target_view(updated, effective_saved=0, is_underfunded=False)

        raw_available = self._repo.get_member_available_balance(
            member_profile_id=member_profile_id
        )
        published = [
            r
            for r in self._repo.list_non_archived_for_member(
                member_profile_id=member_profile_id
            )
            if not r.is_draft
        ]
        decimal_allocs = allocate_balance_to_targets(
            active_targets=published, available_balance=raw_available
        )
        eff_saved = to_whole_ugx(decimal_allocs.get(updated.target_id, Decimal("0")))
        return to_target_view(
            updated, effective_saved=eff_saved, is_underfunded=False
        )


class DeleteOrArchiveTargetUseCase:
    """Hard-delete a draft; archive a published target."""

    def __init__(self, repo: TargetRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, target_id: int
    ) -> DeleteOrArchiveResult:
        existing = self._repo.get_for_member(
            member_profile_id=member_profile_id, target_id=target_id
        )
        if existing is None or existing.is_archived:
            raise TargetNotFoundError("Target not found.")

        if existing.is_draft:
            self._repo.delete_draft(
                member_profile_id=member_profile_id, target_id=target_id
            )
            return DeleteOrArchiveResult(target_id=str(target_id), action="deleted")

        self._repo.archive_target(
            member_profile_id=member_profile_id, target_id=target_id
        )
        return DeleteOrArchiveResult(target_id=str(target_id), action="archived")


class ContributeToTargetUseCase:
    """Manual target contributions are retired; targets are funded deterministically
    from the member's available balance (priority first, then oldest first).
    """

    def __init__(self, repo: TargetRepository):
        self._repo = repo

    def execute(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        amount: object = None,
        note: object = None,
    ) -> ContributionResult:
        target = self._repo.get_for_member(
            member_profile_id=member_profile_id, target_id=target_id
        )
        if target is None or target.is_archived:
            raise TargetNotFoundError("Target not found.")
        raise TargetValidationError(
            "Targets are funded automatically from your available balance; "
            "manual contributions are no longer required."
        )
