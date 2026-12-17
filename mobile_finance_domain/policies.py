"""Pure-Python formatting, rounding, validation, and chart-series policies.

Zero Django or DRF imports. Does NOT duplicate any core SACCO balance/FIFO/charge math.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional, Tuple

from .entities import (
    CycleAnalyticsSource,
    DailyDelta,
    DateRangeFilter,
    MonthlyBalancePoint,
    PageRequest,
)

VALID_HISTORY_PERIODS = frozenset({"daily", "monthly", "annual"})
VALID_TRANSACTION_TYPES = frozenset({"deposit", "withdrawal"})

_MONTH_ABBR = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


class InvalidQueryError(ValueError):
    """Raised when a query filter or pagination parameter is invalid."""


def to_whole_ugx(amount: Decimal) -> int:
    """Convert Decimal UGX amount to whole integer at the API boundary (ROUND_HALF_UP)."""
    dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def compute_change_percent(
    *, current_balance: Decimal, previous_balance: Decimal
) -> float:
    """Percentage change from previous cycle closing balance to current balance."""
    if previous_balance <= Decimal("0"):
        return 0.0
    pct = ((current_balance - previous_balance) / previous_balance) * Decimal("100")
    return float(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def month_short_label(d: date) -> str:
    """Return 3-letter title-case month abbreviation, e.g. 'Oct'."""
    return _MONTH_ABBR[d.month - 1]


def format_date_group(entry_date: date, *, today: date) -> str:
    """Format TransactionReport section header relative to Kampala local `today`."""
    if entry_date == today:
        return "Today"
    if entry_date == today - timedelta(days=1):
        return "Yesterday"
    return f"{entry_date.day:02d} {month_short_label(entry_date)} {entry_date.year}"


def validate_date_range(
    date_from: Optional[date], date_to: Optional[date]
) -> DateRangeFilter:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise InvalidQueryError("'from' date cannot be after 'to' date.")
    return DateRangeFilter(date_from=date_from, date_to=date_to)


def month_bounds_for_date(ref_date: date) -> Tuple[date, date]:
    """Return (first_day, last_day) of ref_date's calendar month."""
    last_day = calendar.monthrange(ref_date.year, ref_date.month)[1]
    return date(ref_date.year, ref_date.month, 1), date(ref_date.year, ref_date.month, last_day)


def parse_month_string(raw: str) -> Tuple[date, date]:
    """Parse 'YYYY-MM' into (first_day, last_day) or raise InvalidQueryError."""
    text = str(raw).strip()
    parts = text.split("-")
    if len(parts) != 2 or len(parts[0]) != 4 or len(parts[1]) != 2:
        raise InvalidQueryError("Invalid 'month'. Expected format YYYY-MM.")
    try:
        year = int(parts[0])
        month = int(parts[1])
        if month < 1 or month > 12:
            raise ValueError("month out of range")
    except ValueError as exc:
        raise InvalidQueryError("Invalid 'month'. Expected format YYYY-MM.") from exc
    return month_bounds_for_date(date(year, month, 1))


def validate_pagination(
    *, page: int, page_size: int, max_page_size: int = 100
) -> PageRequest:
    if page < 1:
        raise InvalidQueryError("'page' must be at least 1.")
    if page_size < 1 or page_size > max_page_size:
        raise InvalidQueryError(
            f"'page_size' must be between 1 and {max_page_size}."
        )
    return PageRequest(page=page, page_size=page_size)


def validate_history_period(period: Optional[str]) -> str:
    normalized = (period or "monthly").strip().lower()
    if normalized not in VALID_HISTORY_PERIODS:
        raise InvalidQueryError(
            "Invalid 'period'. Must be one of: daily, monthly, annual."
        )
    return normalized


def validate_transaction_type(tx_type: Optional[str]) -> Optional[str]:
    if tx_type is None or not str(tx_type).strip():
        return None
    normalized = str(tx_type).strip().lower()
    if normalized not in VALID_TRANSACTION_TYPES:
        raise InvalidQueryError(
            "Invalid 'type'. Must be 'deposit' or 'withdrawal'."
        )
    return normalized


def validate_months_window(months: int) -> int:
    if months < 1 or months > 12:
        raise InvalidQueryError("'months' must be between 1 and 12.")
    return months


def build_balance_series_point(cycle: CycleAnalyticsSource) -> MonthlyBalancePoint:
    """Build Option-A balance_series point: end-of-day low/high, mid = month-end.

    Traces end-of-day running balances starting from `opening_balance` across
    chronological `daily_deltas` and ends at `closing_balance`.
    """
    running = cycle.opening_balance
    eod_balances = [running]
    for delta in sorted(cycle.daily_deltas, key=lambda item: item.entry_date):
        running = running + delta.deposits - delta.withdrawals
        eod_balances.append(running)
    eod_balances.append(cycle.closing_balance)

    low_val = min(eod_balances)
    high_val = max(eod_balances)
    mid_val = cycle.closing_balance

    # Clamp defensively so low <= mid <= high and non-negative for chart rendering.
    low_f = float(max(Decimal("0"), to_whole_ugx(low_val)))
    high_f = float(max(Decimal("0"), to_whole_ugx(high_val)))
    mid_f = float(max(Decimal("0"), to_whole_ugx(mid_val)))
    if mid_f < low_f:
        low_f = mid_f
    if mid_f > high_f:
        high_f = mid_f

    return MonthlyBalancePoint(
        month=month_short_label(cycle.start_date),
        low=low_f,
        mid=mid_f,
        high=high_f,
    )


def compute_daily_running_balances(
    daily_deltas: Iterable[DailyDelta],
) -> Tuple[Tuple[DailyDelta, Decimal], ...]:
    """Compute cumulative running balance (deposits - withdrawals) per day, oldest first."""
    running = Decimal("0.00")
    out = []
    for delta in sorted(daily_deltas, key=lambda d: d.entry_date):
        running = running + delta.deposits - delta.withdrawals
        out.append((delta, running))
    return tuple(out)
