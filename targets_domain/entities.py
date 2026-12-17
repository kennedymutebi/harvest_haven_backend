"""Immutable domain entities for virtual savings targets (earmarks).

Zero Django or DRF imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Optional, Tuple


class TargetCategory(str, Enum):
    """Exact 4 categories expected by Flutter's TargetCategory enum."""

    EMERGENCY = "emergency"
    EDUCATION = "education"
    BILLS_AND_DEBT = "bills_and_debt"
    GENERAL = "general"


@dataclass(frozen=True)
class TargetRecord:
    target_id: int
    member_id: int
    name: str
    target_amount: int          # whole UGX
    stored_saved_amount: int    # sum of TargetContribution.amount (whole UGX)
    category: TargetCategory
    target_date: Optional[date]
    is_priority: bool
    is_draft: bool
    is_archived: bool
    created_at: datetime
    reached_notified_at: Optional[datetime] = None


@dataclass(frozen=True)
class TargetViewItem:
    id: str
    name: str
    saved_amount: int           # capped at real available balance (whole UGX)
    target_amount: int          # whole UGX
    category: str
    target_date: Optional[str]  # ISO YYYY-MM-DD or None
    is_priority: bool
    is_draft: bool
    status_caption: Optional[str]
    is_completed: bool
    is_underfunded: bool
    progress: float


@dataclass(frozen=True)
class TargetsOverviewSnapshot:
    unread_notifications: int
    available_balance: int
    total_earmarked: int
    targets: Tuple[TargetViewItem, ...]
    drafts: Tuple[TargetViewItem, ...]


@dataclass(frozen=True)
class ContributionRecord:
    contribution_id: int
    target_id: int
    amount: int
    note: Optional[str]
    created_at: datetime


@dataclass(frozen=True)
class ContributionResult:
    contribution: ContributionRecord
    target: TargetViewItem
    available_to_earmark: int


@dataclass(frozen=True)
class DeleteOrArchiveResult:
    target_id: str
    action: str  # "deleted" | "archived"
