"""Pure-Python validation, capping, underfunded detection, and dashboard selection.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .entities import TargetCategory, TargetRecord, TargetViewItem

TARGET_NAME_MAX_LENGTH = 100
CONTRIBUTION_NOTE_MAX_LENGTH = 255
VALID_STATUS_FILTERS = frozenset({"all", "in_progress", "completed"})


class TargetDomainError(Exception):
    """Base error for targets_domain."""


class TargetValidationError(TargetDomainError):
    """Raised when target input or contribution violates domain rules."""


class TargetNotFoundError(TargetDomainError):
    """Raised when a target does not exist or belongs to another member."""


class InsufficientEarmarkBalanceError(TargetValidationError):
    """Raised when contribution exceeds (available_balance - active_earmarks)."""


def to_whole_ugx(amount: Decimal) -> int:
    dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def validate_whole_ugx_input(
    value: object, *, field_name: str, allow_zero: bool = False
) -> int:
    """Strictly require whole UGX integer amounts (reject floats, bools, negatives)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TargetValidationError(
            f"'{field_name}' must be a whole-number UGX integer."
        )
    if allow_zero:
        if value < 0:
            raise TargetValidationError(f"'{field_name}' cannot be negative.")
    else:
        if value <= 0:
            raise TargetValidationError(f"'{field_name}' must be greater than 0.")
    return value


def validate_target_name(value: object) -> str:
    if not isinstance(value, str):
        raise TargetValidationError("'name' must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise TargetValidationError("'name' cannot be empty.")
    if len(cleaned) > TARGET_NAME_MAX_LENGTH:
        raise TargetValidationError(
            f"'name' must be at most {TARGET_NAME_MAX_LENGTH} characters."
        )
    return cleaned


def validate_category(value: object) -> TargetCategory:
    if value is None or (isinstance(value, str) and not value.strip()):
        return TargetCategory.GENERAL
    if not isinstance(value, str):
        raise TargetValidationError("'category' must be a string.")
    normalized = value.strip().lower()
    if normalized == "bills":
        normalized = "bills_and_debt"
    try:
        return TargetCategory(normalized)
    except ValueError as exc:
        allowed = ", ".join(c.value for c in TargetCategory)
        raise TargetValidationError(
            f"Invalid 'category'. Must be one of: {allowed}."
        ) from exc


def validate_status_filter(value: Optional[str]) -> str:
    normalized = (value or "all").strip().lower()
    if normalized not in VALID_STATUS_FILTERS:
        raise TargetValidationError(
            "Invalid 'status'. Must be one of: all, in_progress, completed."
        )
    return normalized


def validate_contribution_note(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TargetValidationError("'note' must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > CONTRIBUTION_NOTE_MAX_LENGTH:
        raise TargetValidationError(
            f"'note' must be at most {CONTRIBUTION_NOTE_MAX_LENGTH} characters."
        )
    return cleaned


def status_caption_for_category(category: TargetCategory) -> str:
    return "secured" if category == TargetCategory.EMERGENCY else "reached"


def compute_progress(*, saved_amount: int, target_amount: int) -> float:
    if target_amount <= 0 or saved_amount <= 0:
        return 0.0
    ratio = min(1.0, saved_amount / target_amount)
    return round(ratio, 4)


def apply_available_balance_cap(
    *,
    active_targets: Sequence[TargetRecord],
    available_balance: int,
) -> Dict[int, Tuple[int, bool]]:
    """Cap effective saved_amount across active targets against real available balance.

    Stored contributions are NEVER mutated. Available balance is allocated
    deterministically in order (priority targets first, then oldest created_at,
    then lowest target_id). Any target whose capped saved_amount < stored_saved
    is flagged `is_underfunded=True`.

    Returns dict[target_id -> (effective_saved_amount, is_underfunded)].
    """
    remaining = max(0, available_balance)
    ordered = sorted(
        active_targets,
        key=lambda t: (not t.is_priority, t.created_at, t.target_id),
    )
    allocations: Dict[int, Tuple[int, bool]] = {}
    for t in ordered:
        stored = max(0, t.stored_saved_amount)
        effective = min(stored, remaining)
        remaining -= effective
        is_underfunded = effective < stored
        allocations[t.target_id] = (effective, is_underfunded)
    return allocations


def to_target_view(
    record: TargetRecord,
    *,
    effective_saved: int,
    is_underfunded: bool,
) -> TargetViewItem:
    is_completed = (
        not record.is_draft
        and record.target_amount > 0
        and effective_saved >= record.target_amount
    )
    return TargetViewItem(
        id=str(record.target_id),
        name=record.name,
        saved_amount=effective_saved,
        target_amount=record.target_amount,
        category=record.category.value,
        target_date=record.target_date.isoformat() if record.target_date else None,
        is_priority=record.is_priority,
        is_draft=record.is_draft,
        status_caption=None if record.is_draft else status_caption_for_category(record.category),
        is_completed=is_completed,
        is_underfunded=is_underfunded,
        progress=compute_progress(
            saved_amount=effective_saved, target_amount=record.target_amount
        ),
    )


def select_dashboard_primary_target(
    *,
    active_targets: Sequence[TargetRecord],
    available_balance: int,
) -> Tuple[str, float]:
    """Return (target_name, target_progress) for priority (or first active) target.

    Falls back to ("", 0.0) when the member has no active published targets.
    """
    published = [t for t in active_targets if not t.is_draft and not t.is_archived]
    if not published:
        return "", 0.0
    ordered = sorted(
        published,
        key=lambda t: (not t.is_priority, t.created_at, t.target_id),
    )
    allocations = apply_available_balance_cap(
        active_targets=ordered, available_balance=available_balance
    )
    primary = ordered[0]
    effective_saved, _ = allocations[primary.target_id]
    return primary.name, compute_progress(
        saved_amount=effective_saved, target_amount=primary.target_amount
    )
