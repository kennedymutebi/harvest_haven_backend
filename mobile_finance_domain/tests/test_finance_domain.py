"""Framework-free unit tests for mobile_finance_domain (zero Django/DB).

Run with:
    python -m unittest discover -s mobile_finance_domain/tests -t . -v
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import unittest

from mobile_finance_domain.entities import (
    AnalyticsSourceData,
    CycleAnalyticsSource,
    CycleHistorySource,
    DailyDelta,
    DashboardSourceData,
    DateRangeFilter,
    PageRequest,
    RawLedgerItem,
    RawLedgerPage,
    RawTransactionItem,
    RawTransactionPage,
)
from mobile_finance_domain.policies import (
    InvalidQueryError,
    build_balance_series_point,
    compute_change_percent,
    format_date_group,
    to_whole_ugx,
)
from mobile_finance_domain.use_cases import (
    GetMemberAnalyticsUseCase,
    GetMemberDashboardUseCase,
    GetMemberHistoryUseCase,
    GetMemberSavingsLedgerUseCase,
    GetMemberTransactionsUseCase,
    GetMemberWithdrawalsLedgerUseCase,
)


class FakeFinanceRepo:
    """In-memory stub implementing MemberFinanceReadRepository for pure tests."""

    def __init__(self):
        self.dashboard = DashboardSourceData(
            display_name="Alice",
            total_balance=Decimal("130000.00"),
            brought_forward=Decimal("50000.00"),
            this_month=Decimal("80000.00"),
            deposits=Decimal("80000.00"),
            withdrawals=Decimal("130000.00"),
            charges=Decimal("3000.00"),
            previous_cycle_total=Decimal("100000.00"),
            received_today=Decimal("20000.00"),
            withdrawn_today=Decimal("10000.00"),
        )
        self.analytics = AnalyticsSourceData(
            total_saving_this_month=Decimal("80000.00"),
            balance=Decimal("130000.00"),
            selected_month="Oct",
            cycles=(
                CycleAnalyticsSource(
                    cycle_id=1,
                    cycle_name="September 2026",
                    start_date=date(2026, 9, 1),
                    end_date=date(2026, 9, 30),
                    opening_balance=Decimal("100000.00"),
                    closing_balance=Decimal("180000.00"),
                    savings=Decimal("80000.00"),
                    daily_deltas=(
                        DailyDelta(date(2026, 9, 10), Decimal("80000.00"), Decimal("0.00")),
                    ),
                ),
                CycleAnalyticsSource(
                    cycle_id=2,
                    cycle_name="October 2026",
                    start_date=date(2026, 10, 1),
                    end_date=date(2026, 10, 31),
                    opening_balance=Decimal("180000.00"),
                    closing_balance=Decimal("130000.00"),
                    savings=Decimal("80000.00"),
                    daily_deltas=(
                        DailyDelta(date(2026, 10, 2), Decimal("60000.00"), Decimal("0.00")),
                        DailyDelta(date(2026, 10, 4), Decimal("0.00"), Decimal("120000.00")),
                        DailyDelta(date(2026, 10, 5), Decimal("20000.00"), Decimal("10000.00")),
                    ),
                ),
            ),
        )
        self.savings_page = RawLedgerPage(
            total_amount=Decimal("260000.00"),
            total_count=2,
            items=(
                RawLedgerItem(10, date(2026, 10, 5), Decimal("20000.00")),
                RawLedgerItem(9, date(2026, 10, 2), Decimal("60000.00")),
            ),
        )
        self.withdrawals_page = RawLedgerPage(
            total_amount=Decimal("130000.00"),
            total_count=1,
            items=(RawLedgerItem(4, date(2026, 10, 4), Decimal("120000.00")),),
        )
        self.transactions_page = RawTransactionPage(
            total_count=3,
            items=(
                RawTransactionItem(
                    5, "withdrawal", date(2026, 10, 5),
                    datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc),
                    Decimal("10000.00"), "Emergency",
                ),
                RawTransactionItem(
                    10, "deposit", date(2026, 10, 4),
                    datetime(2026, 10, 4, 8, 0, tzinfo=timezone.utc),
                    Decimal("20000.00"), "",
                ),
                RawTransactionItem(
                    9, "deposit", date(2026, 10, 1),
                    datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc),
                    Decimal("60000.00"), None,
                ),
            ),
        )
        self.cycle_history = (
            CycleHistorySource(
                cycle_id=2,
                cycle_name="October 2026",
                start_date=date(2026, 10, 1),
                end_date=date(2026, 10, 31),
                status="active",
                total_collected=Decimal("80000.00"),
                total_withdrawn=Decimal("130000.00"),
                charges=Decimal("3000.00"),
                closing_balance=Decimal("130000.00"),
            ),
            CycleHistorySource(
                cycle_id=1,
                cycle_name="September 2026",
                start_date=date(2026, 9, 1),
                end_date=date(2026, 9, 30),
                status="closed",
                total_collected=Decimal("80000.00"),
                total_withdrawn=Decimal("0.00"),
                charges=Decimal("3000.00"),
                closing_balance=Decimal("50000.00"),
            ),
        )
        self.daily_deltas = (
            DailyDelta(date(2026, 10, 2), Decimal("60000.00"), Decimal("0.00")),
            DailyDelta(date(2026, 10, 4), Decimal("0.00"), Decimal("20000.00")),
            DailyDelta(date(2026, 10, 5), Decimal("15000.00"), Decimal("5000.00")),
        )

    def get_dashboard_source(self, *, member_profile_id: int, today: date):
        return self.dashboard

    def get_analytics_source(self, *, member_profile_id: int, months: int):
        return self.analytics

    def get_savings_ledger(self, *, member_profile_id, date_filter, cycle_id, page_request):
        return self.savings_page

    def get_withdrawals_ledger(self, *, member_profile_id, date_filter, cycle_id, page_request):
        return self.withdrawals_page

    def get_transactions(self, *, member_profile_id, tx_type, date_filter, page_request):
        return self.transactions_page

    def get_cycle_history(self, *, member_profile_id: int):
        return self.cycle_history

    def get_all_daily_deltas(self, *, member_profile_id: int):
        return self.daily_deltas


class PoliciesTest(unittest.TestCase):
    def test_to_whole_ugx_rounds_half_up(self):
        self.assertEqual(to_whole_ugx(Decimal("1000.49")), 1000)
        self.assertEqual(to_whole_ugx(Decimal("1000.50")), 1001)
        self.assertEqual(to_whole_ugx(Decimal("0.00")), 0)

    def test_compute_change_percent(self):
        self.assertEqual(
            compute_change_percent(
                current_balance=Decimal("130000"),
                previous_balance=Decimal("100000"),
            ),
            30.0,
        )
        self.assertEqual(
            compute_change_percent(
                current_balance=Decimal("50000"),
                previous_balance=Decimal("0"),
            ),
            0.0,
        )

    def test_format_date_group_relative_to_today(self):
        today = date(2026, 10, 5)
        self.assertEqual(format_date_group(date(2026, 10, 5), today=today), "Today")
        self.assertEqual(format_date_group(date(2026, 10, 4), today=today), "Yesterday")
        self.assertEqual(format_date_group(date(2026, 10, 1), today=today), "01 Oct 2026")

    def test_balance_series_option_a_uses_eod_low_high_and_month_end_mid(self):
        cycle = CycleAnalyticsSource(
            cycle_id=2,
            cycle_name="October 2026",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
            opening_balance=Decimal("180000.00"),
            closing_balance=Decimal("130000.00"),
            savings=Decimal("80000.00"),
            daily_deltas=(
                DailyDelta(date(2026, 10, 2), Decimal("60000.00"), Decimal("0.00")),   # eod 240k
                DailyDelta(date(2026, 10, 4), Decimal("0.00"), Decimal("120000.00")),  # eod 120k
                DailyDelta(date(2026, 10, 5), Decimal("20000.00"), Decimal("10000.00")),  # eod 130k
            ),
        )
        point = build_balance_series_point(cycle)
        self.assertEqual(point.month, "Oct")
        self.assertEqual(point.low, 120000.0)
        self.assertEqual(point.mid, 130000.0)
        self.assertEqual(point.high, 240000.0)


class FinanceUseCasesTest(unittest.TestCase):
    def setUp(self):
        self.repo = FakeFinanceRepo()
        self.today = lambda: date(2026, 10, 5)

    def test_dashboard_use_case_applies_approved_decisions(self):
        snap = GetMemberDashboardUseCase(self.repo, today_provider=self.today).execute(
            member_profile_id=1
        )
        self.assertEqual(snap.display_name, "Alice")
        self.assertEqual(snap.total_balance, 130000)
        self.assertEqual(snap.last_month, 50000)  # brought_forward
        self.assertEqual(snap.this_month, 80000)
        self.assertEqual(snap.deposits, 80000)
        self.assertEqual(snap.withdrawals, 130000)
        self.assertEqual(snap.charges, 3000)
        self.assertEqual(snap.change_percent, 30.0)
        self.assertEqual(snap.target_name, "")
        self.assertEqual(snap.target_progress, 0.0)
        self.assertEqual(snap.received_today, 20000)
        self.assertEqual(snap.withdrawn_today, 10000)
        self.assertEqual(snap.unread_notifications, 0)

    def test_analytics_use_case_builds_series_and_validates_window(self):
        snap = GetMemberAnalyticsUseCase(self.repo).execute(member_profile_id=1, months=6)
        self.assertEqual(snap.total_saving_this_month, 80000)
        self.assertEqual(snap.balance, 130000)
        self.assertEqual(snap.selected_month, "Oct")
        self.assertEqual(snap.unread_notifications, 0)
        self.assertEqual([p.month for p in snap.balance_series], ["Sep", "Oct"])
        self.assertEqual([p.month for p in snap.monthly_savings], ["SEP", "OCT"])
        self.assertEqual(snap.balance_series[1].low, 120000.0)
        self.assertEqual(snap.balance_series[1].mid, 130000.0)
        self.assertEqual(snap.balance_series[1].high, 240000.0)

        with self.assertRaises(InvalidQueryError):
            GetMemberAnalyticsUseCase(self.repo).execute(member_profile_id=1, months=0)

    def test_savings_and_withdrawals_ledgers_and_validation(self):
        sav = GetMemberSavingsLedgerUseCase(self.repo).execute(member_profile_id=1)
        self.assertEqual(sav.total_amount, 260000)
        self.assertEqual(sav.entries[0].id, "10")
        self.assertEqual(sav.entries[0].date, "2026-10-05")
        self.assertEqual(sav.entries[0].amount, 20000)

        wd = GetMemberWithdrawalsLedgerUseCase(self.repo).execute(member_profile_id=1)
        self.assertEqual(wd.total_amount, 130000)
        self.assertEqual(wd.entries[0].id, "4")

        with self.assertRaises(InvalidQueryError):
            GetMemberSavingsLedgerUseCase(self.repo).execute(
                member_profile_id=1,
                date_from=date(2026, 10, 10),
                date_to=date(2026, 10, 1),
            )

    def test_transactions_use_case_prefixes_ids_and_groups_dates(self):
        rep = GetMemberTransactionsUseCase(self.repo, today_provider=self.today).execute(
            member_profile_id=1
        )
        self.assertEqual(rep.unread_notifications, 0)
        self.assertEqual([e.id for e in rep.entries], ["wd-5", "dep-10", "dep-9"])
        self.assertEqual([e.date_group for e in rep.entries], ["Today", "Yesterday", "01 Oct 2026"])
        self.assertEqual(rep.entries[0].subtitle, "Emergency")
        self.assertIsNone(rep.entries[1].subtitle)

        with self.assertRaises(InvalidQueryError):
            GetMemberTransactionsUseCase(self.repo, today_provider=self.today).execute(
                member_profile_id=1, tx_type="loan"
            )

    def test_history_daily_monthly_annual(self):
        uc = GetMemberHistoryUseCase(self.repo, today_provider=self.today)

        daily = uc.execute(member_profile_id=1, period="daily")
        self.assertEqual(daily.count, 3)
        # Newest first: Oct 5 (running 60k-20k+10k = 50k), Oct 4 (40k), Oct 2 (60k)
        self.assertEqual(daily.results[0].period_label, "Today")
        self.assertEqual(daily.results[0].as_of_date, "2026-10-05")
        self.assertEqual(daily.results[0].charges, 0)
        self.assertEqual(daily.results[0].closing_balance, 50000)
        self.assertEqual(daily.results[1].closing_balance, 40000)
        self.assertEqual(daily.results[2].closing_balance, 60000)

        monthly = uc.execute(member_profile_id=1, period="monthly")
        self.assertEqual(monthly.count, 2)
        self.assertEqual(monthly.results[0].as_of_date, "2026-10-31")
        self.assertEqual(monthly.results[0].charges, 3000)
        self.assertEqual(monthly.results[0].closing_balance, 130000)

        annual = uc.execute(member_profile_id=1, period="annual")
        self.assertEqual(annual.count, 1)
        self.assertEqual(annual.results[0].period_label, "2026")
        self.assertEqual(annual.results[0].total_collected, 160000)
        self.assertEqual(annual.results[0].total_withdrawn, 130000)
        self.assertEqual(annual.results[0].charges, 6000)
        self.assertEqual(annual.results[0].closing_balance, 130000)

        with self.assertRaises(InvalidQueryError):
            uc.execute(member_profile_id=1, period="weekly")


if __name__ == "__main__":
    unittest.main()
