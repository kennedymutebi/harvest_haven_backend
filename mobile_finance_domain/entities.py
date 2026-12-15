"""Immutable domain entities for mobile member financial read views.

Zero Django or DRF imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Tuple


@dataclass(frozen=True)
class DateRangeFilter:
    date_from: Optional[date] = None
    date_to: Optional[date] = None


@dataclass(frozen=True)
class PageRequest:
    page: int = 1
    page_size: int = 50

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


@dataclass(frozen=True)
class DashboardSourceData:
    """Raw Decimal figures retrieved from existing savings/reporting adapters."""

    display_name: str
    total_balance: Decimal
    brought_forward: Decimal
    this_month: Decimal
    deposits: Decimal
    withdrawals: Decimal
    charges: Decimal
    previous_cycle_total: Decimal
    received_today: Decimal
    withdrawn_today: Decimal
    unread_notifications: int = 0
    target_name: str = ""
    target_progress: float = 0.0


@dataclass(frozen=True)
class DashboardSummarySnapshot:
    display_name: str
    total_balance: int
    change_percent: float
    withdrawals: int
    charges: int
    deposits: int
    last_month: int
    this_month: int
    target_name: str
    target_progress: float
    received_today: int
    withdrawn_today: int
    unread_notifications: int = 0


@dataclass(frozen=True)
class DailyDelta:
    entry_date: date
    deposits: Decimal
    withdrawals: Decimal


@dataclass(frozen=True)
class CycleAnalyticsSource:
    cycle_id: int
    cycle_name: str
    start_date: date
    end_date: Optional[date]
    opening_balance: Decimal
    closing_balance: Decimal
    savings: Decimal
    daily_deltas: Tuple[DailyDelta, ...]


@dataclass(frozen=True)
class AnalyticsSourceData:
    total_saving_this_month: Decimal
    balance: Decimal
    selected_month: str
    cycles: Tuple[CycleAnalyticsSource, ...]
    unread_notifications: int = 0


@dataclass(frozen=True)
class MonthlyBalancePoint:
    month: str
    low: float
    mid: float
    high: float


@dataclass(frozen=True)
class MonthlySavingPoint:
    month: str
    amount: int


@dataclass(frozen=True)
class HomeAnalyticsSnapshot:
    total_saving_this_month: int
    balance: int
    selected_month: str
    unread_notifications: int
    balance_series: Tuple[MonthlyBalancePoint, ...]
    monthly_savings: Tuple[MonthlySavingPoint, ...]


@dataclass(frozen=True)
class RawLedgerItem:
    item_id: int
    entry_date: date
    amount: Decimal


@dataclass(frozen=True)
class RawLedgerPage:
    total_amount: Decimal
    total_count: int
    items: Tuple[RawLedgerItem, ...]
    unread_notifications: int = 0


@dataclass(frozen=True)
class LedgerEntryView:
    id: str
    date: str
    amount: int


@dataclass(frozen=True)
class SavingsLedgerSnapshot:
    total_amount: int
    unread_notifications: int
    count: int
    page: int
    page_size: int
    entries: Tuple[LedgerEntryView, ...]


@dataclass(frozen=True)
class RawTransactionItem:
    item_id: int
    tx_type: str  # "deposit" | "withdrawal"
    entry_date: date
    created_at: datetime
    amount: Decimal
    subtitle: Optional[str]


@dataclass(frozen=True)
class RawTransactionPage:
    total_count: int
    items: Tuple[RawTransactionItem, ...]
    unread_notifications: int = 0


@dataclass(frozen=True)
class TransactionEntryView:
    id: str
    type: str
    title: str
    subtitle: Optional[str]
    amount: int
    date: str
    date_group: str


@dataclass(frozen=True)
class TransactionReportSnapshot:
    unread_notifications: int
    count: int
    page: int
    page_size: int
    entries: Tuple[TransactionEntryView, ...]


@dataclass(frozen=True)
class CycleHistorySource:
    cycle_id: int
    cycle_name: str
    start_date: date
    end_date: Optional[date]
    status: str
    total_collected: Decimal
    total_withdrawn: Decimal
    charges: Decimal
    closing_balance: Decimal


@dataclass(frozen=True)
class HistorySummaryItem:
    id: str
    period_label: str
    as_of_date: Optional[str]
    total_collected: int
    total_withdrawn: int
    charges: int
    closing_balance: int
    initially_expanded: bool


@dataclass(frozen=True)
class HistoryPageSnapshot:
    period: str
    count: int
    page: int
    page_size: int
    results: Tuple[HistorySummaryItem, ...]
