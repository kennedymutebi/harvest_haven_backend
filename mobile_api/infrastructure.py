"""Django ORM adapter implementing MemberFinanceReadRepository.

Delegates ALL core balance, cycle-summary, lifetime-history, and tiered-charge
math to existing `savings.infrastructure` and `savings.reporting` functions.
Never rewrites money math. Every query is strictly scoped to `member_profile_id`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from django.db.models import CharField, F, Sum, Value

from authentication.models import MemberProfile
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
from mobile_finance_domain.policies import month_short_label
from notifications.infrastructure import DjangoNotificationRepository
from targets.infrastructure import get_dashboard_primary_target_summary
from savings.infrastructure import (
    get_available_balance,
    get_member_balance,
    get_member_profit_for_cycle,
)
from savings.models import SavingsCycle, SavingsEntry, Withdrawal
from savings.reporting import get_member_cycle_summary, get_member_lifetime_history


class DjangoMemberFinanceReadRepository:
    """Member-scoped read adapter backed by existing savings/reporting services."""

    @staticmethod
    def _get_member(member_profile_id: int) -> MemberProfile:
        return MemberProfile.objects.select_related('user').get(pk=member_profile_id)

    @staticmethod
    def _display_name(member: MemberProfile) -> str:
        user = member.user
        first = (user.first_name or '').strip()
        if first:
            return first
        full = (user.get_full_name() or '').strip()
        return full or user.username

    @staticmethod
    def _unread_count(member_profile_id: int) -> int:
        return DjangoNotificationRepository().count_unread(
            member_profile_id=member_profile_id
        )

    def get_dashboard_source(
        self, *, member_profile_id: int, today: date
    ) -> DashboardSourceData:
        member = self._get_member(member_profile_id)
        active_cycle = SavingsCycle.objects.filter(status='active').first()

        if active_cycle is not None:
            summary = get_member_cycle_summary(member, active_cycle)
            profit_line = get_member_profit_for_cycle(member.id, active_cycle)

            total_balance = summary['closing_balance']
            brought_forward = summary['opening_balance']
            this_month = summary['this_month']
            deposits = summary['savings']
            withdrawals = summary['withdrawals']
            charges = profit_line.charge.amount

            prev_cycle = active_cycle.previous_cycle()
            if prev_cycle is not None:
                previous_cycle_total = get_member_balance(
                    member.id, prev_cycle
                ).total.amount
            else:
                previous_cycle_total = Decimal('0.00')
        else:
            available = get_available_balance(member.id)
            total_balance = available
            brought_forward = available
            this_month = Decimal('0.00')
            deposits = Decimal('0.00')
            withdrawals = Decimal('0.00')
            charges = Decimal('0.00')
            previous_cycle_total = Decimal('0.00')

        received_today = (
            SavingsEntry.objects.filter(member_id=member.id, date=today)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        withdrawn_today = (
            Withdrawal.objects.filter(member_id=member.id, date=today)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )

        target_name, target_progress = get_dashboard_primary_target_summary(
            member_profile_id=member.id,
            available_balance=get_available_balance(member.id),
        )

        return DashboardSourceData(
            display_name=self._display_name(member),
            total_balance=total_balance,
            brought_forward=brought_forward,
            this_month=this_month,
            deposits=deposits,
            withdrawals=withdrawals,
            charges=charges,
            previous_cycle_total=previous_cycle_total,
            received_today=received_today,
            withdrawn_today=withdrawn_today,
            unread_notifications=self._unread_count(member.id),
            target_name=target_name,
            target_progress=target_progress,
        )

    def get_analytics_source(
        self, *, member_profile_id: int, months: int
    ) -> AnalyticsSourceData:
        member = self._get_member(member_profile_id)
        active_cycle = SavingsCycle.objects.filter(status='active').first()

        if active_cycle is not None:
            active_summary = get_member_cycle_summary(member, active_cycle)
            total_saving_this_month = active_summary['savings']
            balance = active_summary['closing_balance']
            selected_month = month_short_label(active_cycle.start_date)
        else:
            total_saving_this_month = Decimal('0.00')
            balance = get_available_balance(member.id)
            selected_month = ''

        # Most recent `months` cycles where member has activity (plus active cycle if present).
        lifetime_summaries = get_member_lifetime_history(member)
        summaries_by_cycle_id = {s['cycle'].id: s for s in lifetime_summaries}
        if active_cycle is not None and active_cycle.id not in summaries_by_cycle_id:
            summaries_by_cycle_id[active_cycle.id] = active_summary

        ordered_summaries = sorted(
            summaries_by_cycle_id.values(),
            key=lambda s: s['cycle'].start_date,
            reverse=True,
        )[:months]
        ordered_summaries.reverse()  # chronological order for charts

        cycle_ids = [s['cycle'].id for s in ordered_summaries]

        # Group member's daily deposits and withdrawals per cycle in 2 queries total.
        dep_rows = (
            SavingsEntry.objects.filter(member_id=member.id, cycle_id__in=cycle_ids)
            .values('cycle_id', 'date')
            .annotate(total=Sum('amount'))
        )
        wd_rows = (
            Withdrawal.objects.filter(member_id=member.id, cycle_id__in=cycle_ids)
            .values('cycle_id', 'date')
            .annotate(total=Sum('amount'))
        )

        deltas_by_cycle: Dict[int, Dict[date, List[Decimal]]] = {}
        for row in dep_rows:
            bucket = deltas_by_cycle.setdefault(row['cycle_id'], {}).setdefault(
                row['date'], [Decimal('0.00'), Decimal('0.00')]
            )
            bucket[0] += row['total'] or Decimal('0.00')
        for row in wd_rows:
            bucket = deltas_by_cycle.setdefault(row['cycle_id'], {}).setdefault(
                row['date'], [Decimal('0.00'), Decimal('0.00')]
            )
            bucket[1] += row['total'] or Decimal('0.00')

        cycle_sources: List[CycleAnalyticsSource] = []
        for s in ordered_summaries:
            cycle = s['cycle']
            day_map = deltas_by_cycle.get(cycle.id, {})
            daily_deltas = tuple(
                DailyDelta(entry_date=d, deposits=vals[0], withdrawals=vals[1])
                for d, vals in sorted(day_map.items())
            )
            cycle_sources.append(
                CycleAnalyticsSource(
                    cycle_id=cycle.id,
                    cycle_name=cycle.name,
                    start_date=cycle.start_date,
                    end_date=cycle.end_date,
                    opening_balance=s['opening_balance'],
                    closing_balance=s['closing_balance'],
                    savings=s['savings'],
                    daily_deltas=daily_deltas,
                )
            )

        return AnalyticsSourceData(
            total_saving_this_month=total_saving_this_month,
            balance=balance,
            selected_month=selected_month,
            cycles=tuple(cycle_sources),
            unread_notifications=self._unread_count(member.id),
        )

    def _query_ledger(
        self,
        model_cls,
        *,
        member_profile_id: int,
        date_filter: DateRangeFilter,
        cycle_id: Optional[int],
        page_request: PageRequest,
    ) -> RawLedgerPage:
        qs = model_cls.objects.filter(member_id=member_profile_id)
        if cycle_id is not None:
            qs = qs.filter(cycle_id=cycle_id)
        if date_filter.date_from is not None:
            qs = qs.filter(date__gte=date_filter.date_from)
        if date_filter.date_to is not None:
            qs = qs.filter(date__lte=date_filter.date_to)

        agg = qs.aggregate(total=Sum('amount'))
        total_amount = agg['total'] or Decimal('0.00')
        total_count = qs.count()

        rows = (
            qs.order_by('-date', '-created_at', '-id')
            .values_list('id', 'date', 'amount')[
                page_request.offset : page_request.offset + page_request.page_size
            ]
        )
        items = tuple(
            RawLedgerItem(item_id=row[0], entry_date=row[1], amount=row[2])
            for row in rows
        )
        return RawLedgerPage(
            total_amount=total_amount,
            total_count=total_count,
            items=items,
            unread_notifications=self._unread_count(member_profile_id),
        )

    def get_savings_ledger(
        self,
        *,
        member_profile_id: int,
        date_filter: DateRangeFilter,
        cycle_id: Optional[int],
        page_request: PageRequest,
    ) -> RawLedgerPage:
        return self._query_ledger(
            SavingsEntry,
            member_profile_id=member_profile_id,
            date_filter=date_filter,
            cycle_id=cycle_id,
            page_request=page_request,
        )

    def get_withdrawals_ledger(
        self,
        *,
        member_profile_id: int,
        date_filter: DateRangeFilter,
        cycle_id: Optional[int],
        page_request: PageRequest,
    ) -> RawLedgerPage:
        return self._query_ledger(
            Withdrawal,
            member_profile_id=member_profile_id,
            date_filter=date_filter,
            cycle_id=cycle_id,
            page_request=page_request,
        )

    def get_transactions(
        self,
        *,
        member_profile_id: int,
        tx_type: Optional[str],
        date_filter: DateRangeFilter,
        page_request: PageRequest,
    ) -> RawTransactionPage:
        def _apply_dates(qs):
            if date_filter.date_from is not None:
                qs = qs.filter(date__gte=date_filter.date_from)
            if date_filter.date_to is not None:
                qs = qs.filter(date__lte=date_filter.date_to)
            return qs

        dep_base = _apply_dates(SavingsEntry.objects.filter(member_id=member_profile_id))
        wd_base = _apply_dates(Withdrawal.objects.filter(member_id=member_profile_id))

        dep_qs = (
            dep_base.order_by()
            .annotate(
                tx_type=Value('deposit', output_field=CharField()),
                subtitle_text=F('comment'),
            )
            .values('id', 'tx_type', 'date', 'created_at', 'amount', 'subtitle_text')
        )
        wd_qs = (
            wd_base.order_by()
            .annotate(
                tx_type=Value('withdrawal', output_field=CharField()),
                subtitle_text=F('reason'),
            )
            .values('id', 'tx_type', 'date', 'created_at', 'amount', 'subtitle_text')
        )

        if tx_type == 'deposit':
            total_count = dep_base.count()
            combined = dep_qs.order_by('-date', '-created_at', '-id')
        elif tx_type == 'withdrawal':
            total_count = wd_base.count()
            combined = wd_qs.order_by('-date', '-created_at', '-id')
        else:
            total_count = dep_base.count() + wd_base.count()
            combined = dep_qs.union(wd_qs, all=True).order_by(
                '-date', '-created_at', '-id'
            )

        rows = list(
            combined[page_request.offset : page_request.offset + page_request.page_size]
        )
        items = tuple(
            RawTransactionItem(
                item_id=row['id'],
                tx_type=row['tx_type'],
                entry_date=row['date'],
                created_at=row['created_at'],
                amount=row['amount'],
                subtitle=row['subtitle_text'],
            )
            for row in rows
        )
        return RawTransactionPage(
            total_count=total_count,
            items=items,
            unread_notifications=self._unread_count(member_profile_id),
        )

    def get_cycle_history(
        self, *, member_profile_id: int
    ) -> Tuple[CycleHistorySource, ...]:
        member = self._get_member(member_profile_id)
        summaries = get_member_lifetime_history(member)

        results: List[CycleHistorySource] = []
        for s in summaries:
            cycle = s['cycle']
            profit_line = get_member_profit_for_cycle(member.id, cycle)
            results.append(
                CycleHistorySource(
                    cycle_id=cycle.id,
                    cycle_name=cycle.name,
                    start_date=cycle.start_date,
                    end_date=cycle.end_date,
                    status=cycle.status,
                    total_collected=s['savings'],
                    total_withdrawn=s['withdrawals'],
                    charges=profit_line.charge.amount,
                    closing_balance=s['closing_balance'],
                )
            )
        return tuple(results)

    def get_all_daily_deltas(
        self, *, member_profile_id: int
    ) -> Tuple[DailyDelta, ...]:
        dep_rows = (
            SavingsEntry.objects.filter(member_id=member_profile_id)
            .values('date')
            .annotate(total=Sum('amount'))
        )
        wd_rows = (
            Withdrawal.objects.filter(member_id=member_profile_id)
            .values('date')
            .annotate(total=Sum('amount'))
        )

        by_date: Dict[date, List[Decimal]] = {}
        for row in dep_rows:
            bucket = by_date.setdefault(
                row['date'], [Decimal('0.00'), Decimal('0.00')]
            )
            bucket[0] += row['total'] or Decimal('0.00')
        for row in wd_rows:
            bucket = by_date.setdefault(
                row['date'], [Decimal('0.00'), Decimal('0.00')]
            )
            bucket[1] += row['total'] or Decimal('0.00')

        return tuple(
            DailyDelta(entry_date=d, deposits=vals[0], withdrawals=vals[1])
            for d, vals in sorted(by_date.items())
        )
