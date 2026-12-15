"""Read-only repository port for Stage 2 mobile financial use cases.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
from typing import Optional, Protocol, Tuple

from .entities import (
    AnalyticsSourceData,
    CycleHistorySource,
    DailyDelta,
    DashboardSourceData,
    DateRangeFilter,
    PageRequest,
    RawLedgerPage,
    RawTransactionPage,
)


class MemberFinanceReadRepository(Protocol):
    """Member-scoped read port backed by existing savings/reporting adapters."""

    def get_dashboard_source(
        self, *, member_profile_id: int, today: date
    ) -> DashboardSourceData: ...

    def get_analytics_source(
        self, *, member_profile_id: int, months: int
    ) -> AnalyticsSourceData: ...

    def get_savings_ledger(
        self,
        *,
        member_profile_id: int,
        date_filter: DateRangeFilter,
        cycle_id: Optional[int],
        page_request: PageRequest,
    ) -> RawLedgerPage: ...

    def get_withdrawals_ledger(
        self,
        *,
        member_profile_id: int,
        date_filter: DateRangeFilter,
        cycle_id: Optional[int],
        page_request: PageRequest,
    ) -> RawLedgerPage: ...

    def get_transactions(
        self,
        *,
        member_profile_id: int,
        tx_type: Optional[str],
        date_filter: DateRangeFilter,
        page_request: PageRequest,
    ) -> RawTransactionPage: ...

    def get_cycle_history(
        self, *, member_profile_id: int
    ) -> Tuple[CycleHistorySource, ...]: ...

    def get_all_daily_deltas(
        self, *, member_profile_id: int
    ) -> Tuple[DailyDelta, ...]: ...
