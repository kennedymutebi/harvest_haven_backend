from datetime import date as dt_date, timedelta
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDay, TruncMonth
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.models import MemberProfile
from authentication.permissions import IsAdminRole
from mobile_finance_domain.policies import (
    InvalidQueryError,
    month_bounds_for_date,
    parse_month_string,
)
from savings.infrastructure import get_balances_for_members, get_cycle_total_profit
from savings.models import SavingsCycle, SavingsEntry, Withdrawal


def _compute_sacco_balance_totals(active_cycle):
    """Compute exact SACCO-wide balance totals from real SavingsEntry & Withdrawal records.

    Guarantees:
    - lifetime_savings == brought_forward + net_this_month
    - lifetime_savings == Sum(SavingsEntry.amount - SavingsEntry.withdrawn_amount)
    """
    if active_cycle is None:
        lifetime = (
            SavingsEntry.objects.aggregate(
                total=Sum(F('amount') - F('withdrawn_amount'))
            )['total']
            or Decimal('0.00')
        )
        return {
            'savings_this_month': Decimal('0.00'),
            'withdrawn_this_month': Decimal('0.00'),
            'brought_forward': lifetime,
            'net_this_month': Decimal('0.00'),
            'lifetime_savings': lifetime,
        }

    member_ids = list(
        SavingsEntry.objects.values_list('member_id', flat=True).distinct()
    )
    balances = get_balances_for_members(member_ids, active_cycle)
    brought_forward = sum(
        (b.brought_forward.amount for b in balances.values()), Decimal('0.00')
    )
    net_this_month = sum(
        (b.this_month.amount for b in balances.values()), Decimal('0.00')
    )
    lifetime_savings = brought_forward + net_this_month
    savings_this_month = active_cycle.total_savings()
    withdrawn_this_month = active_cycle.total_withdrawals()
    return {
        'savings_this_month': savings_this_month,
        'withdrawn_this_month': withdrawn_this_month,
        'brought_forward': brought_forward,
        'net_this_month': net_this_month,
        'lifetime_savings': lifetime_savings,
    }


class DashboardView(APIView):
    """Main dashboard statistics"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        active_cycle = SavingsCycle.objects.filter(status='active').first()
        active_members = MemberProfile.objects.filter(is_active_member=True).count()
        current_month_start = timezone.localtime().replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        new_members = MemberProfile.objects.filter(
            date_joined__gte=current_month_start
        ).count()

        totals = _compute_sacco_balance_totals(active_cycle)

        if not active_cycle:
            return Response({
                'error': 'No active cycle found',
                'total_savings': 0,
                'total_profit': 0,
                'profit_margin': 0,
                'active_members': active_members,
                'new_members_this_month': new_members,
                'growth_percentage': 0,
            })

        total_savings = totals['savings_this_month']
        total_profit = get_cycle_total_profit(active_cycle)

        last_cycle = SavingsCycle.objects.filter(
            status='closed'
        ).order_by('-end_date', '-start_date').first()

        growth_percentage = 0
        if last_cycle:
            last_total = last_cycle.total_savings()
            if last_total > 0:
                growth_percentage = ((total_savings - last_total) / last_total) * 100

        return Response({
            'total_savings': float(total_savings),
            'total_profit': float(total_profit),
            'profit_margin': float(active_cycle.interest_rate),
            'active_members': active_members,
            'new_members_this_month': new_members,
            'growth_percentage': round(float(growth_percentage), 1),
            'current_cycle': {
                'id': active_cycle.id,
                'name': active_cycle.name,
                'start_date': active_cycle.start_date,
                'end_date': active_cycle.end_date,
            },
        })


class DashboardBalancesView(APIView):
    """Authoritative SACCO-wide balance breakdown summed from real records.

    GET /api/dashboard/balances/
    """

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        active_cycle = SavingsCycle.objects.filter(status='active').first()
        totals = _compute_sacco_balance_totals(active_cycle)
        return Response({
            'savings_this_month': float(totals['savings_this_month']),
            'withdrawn_this_month': float(totals['withdrawn_this_month']),
            'brought_forward': float(totals['brought_forward']),
            'net_this_month': float(totals['net_this_month']),
            'lifetime_savings': float(totals['lifetime_savings']),
        })


class SavingsTrendView(APIView):
    """Savings and profit trend by MONTH (last 7 months)"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        seven_months_ago = timezone.localdate() - timedelta(days=210)

        monthly_data = (
            SavingsEntry.objects.filter(date__gte=seven_months_ago)
            .annotate(month=TruncMonth('date'))
            .values('month')
            .annotate(total_savings=Sum('amount'))
            .order_by('month')
        )

        trend_data = []
        for item in monthly_data:
            month_date = item['month']
            # Match both closed cycles and the currently open active cycle (end_date is NULL).
            cycle = (
                SavingsCycle.objects.filter(start_date__lte=month_date)
                .filter(Q(end_date__gte=month_date) | Q(end_date__isnull=True))
                .order_by('-start_date')
                .first()
            )

            savings = item['total_savings'] or 0
            profit = float(get_cycle_total_profit(cycle)) if cycle else 0.0

            trend_data.append({
                'month': month_date.strftime('%b'),
                'savings': float(savings),
                'profit': round(profit, 2),
            })

        return Response(trend_data)


class WeeklyDepositView(APIView):
    """DAILY deposit activity for current week"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        active_cycle = SavingsCycle.objects.filter(status='active').first()

        if not active_cycle:
            return Response([])

        today = timezone.localdate()
        week_start = today - timedelta(days=today.weekday())

        daily_data = (
            SavingsEntry.objects.filter(
                cycle=active_cycle,
                date__gte=week_start,
            )
            .annotate(day=TruncDay('date'))
            .values('day')
            .annotate(
                total=Sum('amount'),
                count=Count('id'),
            )
            .order_by('day')
        )

        result = []
        days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

        for i in range(7):
            day_date = week_start + timedelta(days=i)
            day_data = next((d for d in daily_data if d['day'] == day_date), None)

            result.append({
                'day': days[i],
                'amount': float(day_data['total']) if day_data else 0,
                'deposits': day_data['count'] if day_data else 0,
            })

        return Response(result)


class RecentTransactionsView(APIView):
    """Recent transactions list (last 10 deposits + withdrawals in current Africa/Kampala month by default)"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        month_raw = request.query_params.get('month')
        from_raw = request.query_params.get('from')
        to_raw = request.query_params.get('to')

        date_from = None
        date_to = None
        try:
            if from_raw and str(from_raw).strip():
                date_from = dt_date.fromisoformat(str(from_raw).strip())
            if to_raw and str(to_raw).strip():
                date_to = dt_date.fromisoformat(str(to_raw).strip())
            if month_raw and str(month_raw).strip():
                m_from, m_to = parse_month_string(month_raw)
                date_from = date_from or m_from
                date_to = date_to or m_to
            if date_from and date_to and date_from > date_to:
                return Response(
                    {'error': "'from' date cannot be after 'to' date."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except (ValueError, InvalidQueryError) as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if date_from is None and date_to is None:
            date_from, date_to = month_bounds_for_date(timezone.localdate())

        deposits_qs = SavingsEntry.objects.select_related('member__user')
        withdrawals_qs = Withdrawal.objects.select_related('member__user')
        if date_from is not None:
            deposits_qs = deposits_qs.filter(date__gte=date_from)
            withdrawals_qs = withdrawals_qs.filter(date__gte=date_from)
        if date_to is not None:
            deposits_qs = deposits_qs.filter(date__lte=date_to)
            withdrawals_qs = withdrawals_qs.filter(date__lte=date_to)

        deposits = deposits_qs.order_by('-date', '-created_at')[:10]
        withdrawals = withdrawals_qs.order_by('-date', '-created_at')[:10]

        combined = []
        for txn in deposits:
            combined.append((
                txn.date,
                txn.created_at,
                {
                    'member': {
                        'first_name': txn.member.user.first_name,
                        'last_name': txn.member.user.last_name,
                    },
                    'type': 'Deposit',
                    'amount': float(txn.amount),
                    'status': 'completed',
                    'date': txn.date.isoformat(),
                    'comment': txn.comment or '',
                },
            ))

        for wd in withdrawals:
            combined.append((
                wd.date,
                wd.created_at,
                {
                    'member': {
                        'first_name': wd.member.user.first_name,
                        'last_name': wd.member.user.last_name,
                    },
                    'type': 'Withdrawal',
                    'amount': float(wd.amount),
                    'status': 'completed',
                    'date': wd.date.isoformat(),
                    'comment': wd.reason or '',
                },
            ))

        combined.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return Response([item for _, _, item in combined[:10]])


class TopSaversView(APIView):
    """Top 5 savers leaderboard"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        active_cycle = SavingsCycle.objects.filter(status='active').first()

        if not active_cycle:
            return Response([])

        top_savers = (
            SavingsEntry.objects.filter(cycle=active_cycle)
            .values(
                'member__user__first_name',
                'member__user__last_name',
                'member__id',
            )
            .annotate(total_savings=Sum('amount'))
            .order_by('-total_savings')[:5]
        )

        result = []
        for idx, saver in enumerate(top_savers, start=1):
            result.append({
                'rank': idx,
                'name': f"{saver['member__user__first_name']} {saver['member__user__last_name']}",
                'total_savings': float(saver['total_savings']),
            })

        return Response(result)
