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


def compute_progress(
    *, saved_amount: int | Decimal, target_amount: int | Decimal
) -> float:
    saved_dec = saved_amount if isinstance(saved_amount, Decimal) else Decimal(str(saved_amount))
    target_dec = target_amount if isinstance(target_amount, Decimal) else Decimal(str(target_amount))
    if target_dec <= Decimal("0") or saved_dec <= Decimal("0"):
        return 0.0
    ratio = min(Decimal("1"), saved_dec / target_dec)
    return float(ratio.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def allocate_balance_to_targets(
    *,
    active_targets: Sequence[TargetRecord],
    available_balance: Decimal | int,
) -> Dict[int, Decimal]:
    """Deterministically allocate available balance across active published targets.

    Rules (Decimal-only):
    - Priority targets (`is_priority=True`) are funded first, oldest first.
    - Remaining targets follow in creation order (`created_at`, `target_id`).
    - Each target receives `min(remaining, target_amount)`; targets beyond the
      available balance receive `Decimal("0")`.
    - Drafts and archived targets receive `Decimal("0")`.
    """
    avail_dec = (
        available_balance
        if isinstance(available_balance, Decimal)
        else Decimal(str(available_balance))
    )
    remaining = max(Decimal("0"), avail_dec)
    published = [t for t in active_targets if not t.is_draft and not t.is_archived]
    ordered = sorted(
        published,
        key=lambda t: (not t.is_priority, t.created_at, t.target_id),
    )
    allocations: Dict[int, Decimal] = {}
    for t in ordered:
        need = max(Decimal("0"), Decimal(t.target_amount))
        allocated = min(remaining, need)
        remaining -= allocated
        allocations[t.target_id] = allocated
    for t in active_targets:
        allocations.setdefault(t.target_id, Decimal("0"))
    return allocations


def apply_available_balance_cap(
    *,
    active_targets: Sequence[TargetRecord],
    available_balance: int | Decimal,
) -> Dict[int, Tuple[int, bool]]:
    """Compute deterministic effective saved_amount per target from available_balance.

    Never reads drifting stored contribution sums; `is_underfunded` is always False.
    Returns dict[target_id -> (effective_saved_amount_ugx, is_underfunded)].
    """
    decimal_allocs = allocate_balance_to_targets(
        active_targets=active_targets,
        available_balance=available_balance,
    )
    return {
        tid: (to_whole_ugx(amount), False)
        for tid, amount in decimal_allocs.items()
    }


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
    available_balance: int | Decimal,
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
    allocations = allocate_balance_to_targets(
        active_targets=ordered, available_balance=available_balance
    )
    primary = ordered[0]
    allocated = allocations[primary.target_id]
    return primary.name, compute_progress(
        saved_amount=allocated, target_amount=primary.target_amount
    )
