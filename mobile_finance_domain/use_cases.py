"""Pure-Python Stage 2 use cases for member-scoped financial reads.

Zero Django or DRF imports. All core money math is delegated through the
MemberFinanceReadRepository adapter to existing savings/reporting functions.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from .entities import (
    DashboardSummarySnapshot,
    HistoryPageSnapshot,
    HistorySummaryItem,
    HomeAnalyticsSnapshot,
    LedgerEntryView,
    MonthlySavingPoint,
    SavingsLedgerSnapshot,
    TransactionEntryView,
    TransactionReportSnapshot,
)
from .policies import (
    build_balance_series_point,
    compute_change_percent,
    compute_daily_running_balances,
    format_date_group,
    month_short_label,
    to_whole_ugx,
    validate_date_range,
    validate_history_period,
    validate_months_window,
    validate_pagination,
    validate_transaction_type,
)
from .repositories import MemberFinanceReadRepository


class GetMemberDashboardUseCase:
    """Build Flutter DashboardSummary payload for the authenticated member."""

    def __init__(
        self,
        repo: MemberFinanceReadRepository,
        today_provider: Callable[[], date] = date.today,
    ):
        self._repo = repo
        self._today_provider = today_provider

    def execute(self, *, member_profile_id: int) -> DashboardSummarySnapshot:
        today = self._today_provider()
        src = self._repo.get_dashboard_source(
            member_profile_id=member_profile_id, today=today
        )
        return DashboardSummarySnapshot(
            display_name=src.display_name,
            total_balance=to_whole_ugx(src.total_balance),
            change_percent=compute_change_percent(
                current_balance=src.total_balance,
                previous_balance=src.previous_cycle_total,
            ),
            withdrawals=to_whole_ugx(src.withdrawals),
            charges=to_whole_ugx(src.charges),
            deposits=to_whole_ugx(src.deposits),
            last_month=to_whole_ugx(src.brought_forward),
            this_month=to_whole_ugx(src.this_month),
            target_name=src.target_name,
            target_progress=src.target_progress,
            received_today=to_whole_ugx(src.received_today),
            withdrawn_today=to_whole_ugx(src.withdrawn_today),
            unread_notifications=src.unread_notifications,
        )


class GetMemberAnalyticsUseCase:
    """Build Flutter HomeAnalytics payload for the authenticated member."""

    def __init__(self, repo: MemberFinanceReadRepository):
        self._repo = repo

    def execute(
        self, *, member_profile_id: int, months: int = 6
    ) -> HomeAnalyticsSnapshot:
        window = validate_months_window(months)
        src = self._repo.get_analytics_source(
            member_profile_id=member_profile_id, months=window
        )
        ordered_cycles = sorted(src.cycles, key=lambda c: c.start_date)

        balance_series = tuple(
            build_balance_series_point(c) for c in ordered_cycles
        )
        monthly_savings = tuple(
            MonthlySavingPoint(
                month=month_short_label(c.start_date).upper(),
                amount=to_whole_ugx(c.savings),
            )
            for c in ordered_cycles
        )
        selected_month = src.selected_month
        if not selected_month and ordered_cycles:
            selected_month = month_short_label(ordered_cycles[-1].start_date)

        return HomeAnalyticsSnapshot(
            total_saving_this_month=to_whole_ugx(src.total_saving_this_month),
            balance=to_whole_ugx(src.balance),
            selected_month=selected_month,
            unread_notifications=src.unread_notifications,
            balance_series=balance_series,
            monthly_savings=monthly_savings,
        )


class GetMemberSavingsLedgerUseCase:
    """Build paginated savings deposit ledger for the authenticated member."""

    def __init__(self, repo: MemberFinanceReadRepository):
        self._repo = repo

    def execute(
        self,
        *,
        member_profile_id: int,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        cycle_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> SavingsLedgerSnapshot:
        date_filter = validate_date_range(date_from, date_to)
        page_req = validate_pagination(page=page, page_size=page_size)
        raw = self._repo.get_savings_ledger(
            member_profile_id=member_profile_id,
            date_filter=date_filter,
            cycle_id=cycle_id,
            page_request=page_req,
        )
        return SavingsLedgerSnapshot(
            total_amount=to_whole_ugx(raw.total_amount),
            unread_notifications=raw.unread_notifications,
            count=raw.total_count,
            page=page_req.page,
            page_size=page_req.page_size,
            entries=tuple(
                LedgerEntryView(
                    id=str(item.item_id),
                    date=item.entry_date.isoformat(),
                    amount=to_whole_ugx(item.amount),
                )
                for item in raw.items
            ),
        )


class GetMemberWithdrawalsLedgerUseCase:
    """Build paginated withdrawals ledger for the authenticated member."""

    def __init__(self, repo: MemberFinanceReadRepository):
        self._repo = repo

    def execute(
        self,
        *,
        member_profile_id: int,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        cycle_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> SavingsLedgerSnapshot:
        date_filter = validate_date_range(date_from, date_to)
        page_req = validate_pagination(page=page, page_size=page_size)
        raw = self._repo.get_withdrawals_ledger(
            member_profile_id=member_profile_id,
            date_filter=date_filter,
            cycle_id=cycle_id,
            page_request=page_req,
        )
        return SavingsLedgerSnapshot(
            total_amount=to_whole_ugx(raw.total_amount),
            unread_notifications=raw.unread_notifications,
            count=raw.total_count,
            page=page_req.page,
            page_size=page_req.page_size,
            entries=tuple(
                LedgerEntryView(
                    id=str(item.item_id),
                    date=item.entry_date.isoformat(),
                    amount=to_whole_ugx(item.amount),
                )
                for item in raw.items
            ),
        )


class GetMemberTransactionsUseCase:
    """Build paginated unified transaction feed (deposits + withdrawals)."""

    def __init__(
        self,
        repo: MemberFinanceReadRepository,
        today_provider: Callable[[], date] = date.today,
    ):
        self._repo = repo
        self._today_provider = today_provider

    def execute(
        self,
        *,
        member_profile_id: int,
        tx_type: Optional[str] = None,
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> TransactionReportSnapshot:
        validated_type = validate_transaction_type(tx_type)
        date_filter = validate_date_range(date_from, date_to)
        page_req = validate_pagination(page=page, page_size=page_size)
        today = self._today_provider()

        raw = self._repo.get_transactions(
            member_profile_id=member_profile_id,
            tx_type=validated_type,
            date_filter=date_filter,
            page_request=page_req,
        )
        entries = []
        for item in raw.items:
            is_withdrawal = item.tx_type == "withdrawal"
            prefix = "wd" if is_withdrawal else "dep"
            title = "Withdraw" if is_withdrawal else "Deposit"
            subtitle = (item.subtitle or "").strip() or None
            entries.append(
                TransactionEntryView(
                    id=f"{prefix}-{item.item_id}",
                    type="withdrawal" if is_withdrawal else "deposit",
                    title=title,
                    subtitle=subtitle,
                    amount=to_whole_ugx(item.amount),
                    date=item.entry_date.isoformat(),
                    date_group=format_date_group(item.entry_date, today=today),
                )
            )
        return TransactionReportSnapshot(
            unread_notifications=raw.unread_notifications,
            count=raw.total_count,
            page=page_req.page,
            page_size=page_req.page_size,
            entries=tuple(entries),
        )


class GetMemberHistoryUseCase:
    """Build daily/monthly/annual history summary cards matching admin figures."""

    def __init__(
        self,
        repo: MemberFinanceReadRepository,
        today_provider: Callable[[], date] = date.today,
    ):
        self._repo = repo
        self._today_provider = today_provider

    def execute(
        self,
        *,
        member_profile_id: int,
        period: Optional[str] = "monthly",
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
        page: int = 1,
        page_size: int = 24,
    ) -> HistoryPageSnapshot:
        validated_period = validate_history_period(period)
        date_filter = validate_date_range(date_from, date_to)
        page_req = validate_pagination(page=page, page_size=page_size)
        today = self._today_provider()

        if validated_period == "daily":
            all_items = self._build_daily(member_profile_id, date_filter, today)
        elif validated_period == "annual":
            all_items = self._build_annual(member_profile_id, date_filter, today)
        else:
            all_items = self._build_monthly(member_profile_id, date_filter, today)

        total_count = len(all_items)
        sliced = all_items[page_req.offset : page_req.offset + page_req.page_size]
        return HistoryPageSnapshot(
            period=validated_period,
            count=total_count,
            page=page_req.page,
            page_size=page_req.page_size,
            results=tuple(sliced),
        )

    def _build_daily(
        self, member_profile_id: int, date_filter, today: date
    ) -> List[HistorySummaryItem]:
        deltas = self._repo.get_all_daily_deltas(member_profile_id=member_profile_id)
        running_pairs = compute_daily_running_balances(deltas)

        filtered = []
        for delta, running in reversed(running_pairs):  # newest first
            if date_filter.date_from and delta.entry_date < date_filter.date_from:
                continue
            if date_filter.date_to and delta.entry_date > date_filter.date_to:
                continue
            filtered.append((delta, running))

        items: List[HistorySummaryItem] = []
        for idx, (delta, running) in enumerate(filtered):
            items.append(
                HistorySummaryItem(
                    id=f"day-{delta.entry_date.isoformat()}",
                    period_label=format_date_group(delta.entry_date, today=today),
                    as_of_date=delta.entry_date.isoformat(),
                    total_collected=to_whole_ugx(delta.deposits),
                    total_withdrawn=to_whole_ugx(delta.withdrawals),
                    charges=0,
                    closing_balance=to_whole_ugx(running),
                    initially_expanded=(idx < 2),
                )
            )
        return items

    def _build_monthly(
        self, member_profile_id: int, date_filter, today: date
    ) -> List[HistorySummaryItem]:
        cycles = self._repo.get_cycle_history(member_profile_id=member_profile_id)
        ordered = sorted(cycles, key=lambda c: c.start_date, reverse=True)

        filtered = []
        for c in ordered:
            as_of = c.end_date or today
            if date_filter.date_from and as_of < date_filter.date_from:
                continue
            if date_filter.date_to and c.start_date > date_filter.date_to:
                continue
            filtered.append(c)

        items: List[HistorySummaryItem] = []
        for idx, c in enumerate(filtered):
            as_of = c.end_date or today
            items.append(
                HistorySummaryItem(
                    id=f"cycle-{c.cycle_id}",
                    period_label=c.cycle_name,
                    as_of_date=as_of.isoformat(),
                    total_collected=to_whole_ugx(c.total_collected),
                    total_withdrawn=to_whole_ugx(c.total_withdrawn),
                    charges=to_whole_ugx(c.charges),
                    closing_balance=to_whole_ugx(c.closing_balance),
                    initially_expanded=(idx < 2),
                )
            )
        return items

    def _build_annual(
        self, member_profile_id: int, date_filter, today: date
    ) -> List[HistorySummaryItem]:
        cycles = self._repo.get_cycle_history(member_profile_id=member_profile_id)
        by_year: Dict[int, List] = {}
        for c in cycles:
            if date_filter.date_from and (c.end_date or today) < date_filter.date_from:
                continue
            if date_filter.date_to and c.start_date > date_filter.date_to:
                continue
            by_year.setdefault(c.start_date.year, []).append(c)

        items: List[HistorySummaryItem] = []
        for idx, year in enumerate(sorted(by_year.keys(), reverse=True)):
            year_cycles = sorted(by_year[year], key=lambda c: c.start_date)
            latest = year_cycles[-1]
            as_of = latest.end_date or today
            items.append(
                HistorySummaryItem(
                    id=f"year-{year}",
                    period_label=str(year),
                    as_of_date=as_of.isoformat(),
                    total_collected=to_whole_ugx(
                        sum((c.total_collected for c in year_cycles), Decimal("0.00"))
                    ),
                    total_withdrawn=to_whole_ugx(
                        sum((c.total_withdrawn for c in year_cycles), Decimal("0.00"))
                    ),
                    charges=to_whole_ugx(
                        sum((c.charges for c in year_cycles), Decimal("0.00"))
                    ),
                    closing_balance=to_whole_ugx(latest.closing_balance),
                    initially_expanded=(idx < 2),
                )
            )
        return items
