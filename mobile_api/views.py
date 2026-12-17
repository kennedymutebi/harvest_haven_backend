"""Thin DRF APIViews for Stage 2 member-scoped financial read endpoints.

All endpoints:
- Inherit MobileAuthAPIView (gated by MOBILE_AUTH_ENABLED -> 404 when False).
- Require [IsAuthenticated, IsMemberRole] (admin -> 403, anon -> 401).
- Scope strictly to `request.user.profile.id` (never read member_id from client).
- Delegate business logic to `mobile_finance_domain` use cases.
"""

from __future__ import annotations

from datetime import date
from typing import Optional
from urllib.parse import urlencode

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from authentication.mobile_views import MobileAuthAPIView
from authentication.permissions import IsMemberRole
from harvest_haven.schema_serializers import (
    DetailErrorDocSerializer,
    MobileAnalyticsResponseDocSerializer,
    MobileDashboardResponseDocSerializer,
    MobileHistoryResponseDocSerializer,
    MobileLedgerResponseDocSerializer,
    MobileTransactionsResponseDocSerializer,
)
from mobile_api.infrastructure import DjangoMemberFinanceReadRepository
from mobile_finance_domain.policies import (
    InvalidQueryError,
    month_bounds_for_date,
    parse_month_string,
)
from mobile_finance_domain.use_cases import (
    GetMemberAnalyticsUseCase,
    GetMemberDashboardUseCase,
    GetMemberHistoryUseCase,
    GetMemberSavingsLedgerUseCase,
    GetMemberTransactionsUseCase,
    GetMemberWithdrawalsLedgerUseCase,
)


def _parse_iso_date(raw: Optional[str], field_name: str) -> Optional[date]:
    if raw is None or not str(raw).strip():
        return None
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError as exc:
        raise InvalidQueryError(
            f"Invalid '{field_name}' date. Expected ISO format YYYY-MM-DD."
        ) from exc


def _resolve_date_range_with_current_month_default(
    request, *, has_cycle_filter: bool = False
) -> tuple[Optional[date], Optional[date]]:
    """Resolve explicit ?month= / ?from= / ?to= or enforce Africa/Kampala current month."""
    month_raw = request.query_params.get('month')
    date_from = _parse_iso_date(request.query_params.get('from'), 'from')
    date_to = _parse_iso_date(request.query_params.get('to'), 'to')

    if month_raw is not None and str(month_raw).strip():
        m_from, m_to = parse_month_string(month_raw)
        if date_from is None:
            date_from = m_from
        if date_to is None:
            date_to = m_to
        return date_from, date_to

    if date_from is None and date_to is None and not has_cycle_filter:
        return month_bounds_for_date(timezone.localdate())

    return date_from, date_to


def _parse_int(raw: Optional[str], field_name: str, *, default: Optional[int]) -> Optional[int]:
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise InvalidQueryError(f"Invalid '{field_name}'. Expected an integer.") from exc


def _page_links(request, *, page: int, page_size: int, count: int):
    def _build(target_page: int) -> str:
        params = request.query_params.copy()
        params['page'] = str(target_page)
        params['page_size'] = str(page_size)
        return request.build_absolute_uri(f"{request.path}?{urlencode(params, doseq=True)}")

    next_url = _build(page + 1) if (page * page_size) < count else None
    prev_url = _build(page - 1) if page > 1 else None
    return next_url, prev_url


class _MemberFinanceBaseView(MobileAuthAPIView):
    permission_classes = [IsAuthenticated, IsMemberRole]

    def _member_profile_id(self, request) -> int:
        return request.user.profile.id


class MobileDashboardView(_MemberFinanceBaseView):
    """GET /api/mobile/dashboard/"""

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member dashboard summary',
        responses={200: MobileDashboardResponseDocSerializer},
        examples=[
            OpenApiExample(
                'Dashboard response',
                value={
                    'display_name': 'Alice Nakato',
                    'total_balance': 450000,
                    'change_percent': 12.5,
                    'withdrawals': 50000,
                    'charges': 5000,
                    'deposits': 200000,
                    'last_month': 300000,
                    'this_month': 150000,
                    'target_name': 'School Fees',
                    'target_progress': 0.5,
                    'received_today': 20000,
                    'withdrawn_today': 0,
                    'unread_notifications': 2,
                },
                response_only=True,
                status_codes=['200'],
            ),
        ],
    )
    def get(self, request):
        snap = GetMemberDashboardUseCase(
            repo=DjangoMemberFinanceReadRepository(),
            today_provider=timezone.localdate,
        ).execute(member_profile_id=self._member_profile_id(request))

        return Response(
            {
                'display_name': snap.display_name,
                'total_balance': snap.total_balance,
                'change_percent': snap.change_percent,
                'withdrawals': snap.withdrawals,
                'charges': snap.charges,
                'deposits': snap.deposits,
                'last_month': snap.last_month,
                'this_month': snap.this_month,
                'target_name': snap.target_name,
                'target_progress': snap.target_progress,
                'received_today': snap.received_today,
                'withdrawn_today': snap.withdrawn_today,
                'unread_notifications': snap.unread_notifications,
            },
            status=status.HTTP_200_OK,
        )


class MobileAnalyticsView(_MemberFinanceBaseView):
    """GET /api/mobile/analytics/"""

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member balance series and monthly savings analytics',
        parameters=[
            OpenApiParameter('months', OpenApiTypes.INT, description='Number of months (1-24, default 6).'),
        ],
        responses={200: MobileAnalyticsResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            months = _parse_int(request.query_params.get('months'), 'months', default=6)
            snap = GetMemberAnalyticsUseCase(
                repo=DjangoMemberFinanceReadRepository(),
            ).execute(
                member_profile_id=self._member_profile_id(request),
                months=months,
            )
        except InvalidQueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'total_saving_this_month': snap.total_saving_this_month,
                'balance': snap.balance,
                'selected_month': snap.selected_month,
                'unread_notifications': snap.unread_notifications,
                'balance_series': [
                    {
                        'month': p.month,
                        'low': p.low,
                        'mid': p.mid,
                        'high': p.high,
                    }
                    for p in snap.balance_series
                ],
                'monthly_savings': [
                    {'month': p.month, 'amount': p.amount}
                    for p in snap.monthly_savings
                ],
            },
            status=status.HTTP_200_OK,
        )


class _MobileLedgerBaseView(_MemberFinanceBaseView):
    use_case_cls = None

    def get(self, request):
        try:
            cycle_id = _parse_int(request.query_params.get('cycle_id'), 'cycle_id', default=None)
            if cycle_id is not None and cycle_id < 1:
                raise InvalidQueryError("Invalid 'cycle_id'. Must be positive.")
            date_from, date_to = _resolve_date_range_with_current_month_default(
                request, has_cycle_filter=(cycle_id is not None)
            )
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=50)

            snap = self.use_case_cls(
                repo=DjangoMemberFinanceReadRepository(),
            ).execute(
                member_profile_id=self._member_profile_id(request),
                date_from=date_from,
                date_to=date_to,
                cycle_id=cycle_id,
                page=page,
                page_size=page_size,
            )
        except InvalidQueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'total_amount': snap.total_amount,
                'unread_notifications': snap.unread_notifications,
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'entries': [
                    {'id': e.id, 'date': e.date, 'amount': e.amount}
                    for e in snap.entries
                ],
            },
            status=status.HTTP_200_OK,
        )


class MobileSavingsLedgerView(_MobileLedgerBaseView):
    """GET /api/mobile/savings/"""

    use_case_cls = GetMemberSavingsLedgerUseCase

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member paginated savings deposits ledger',
        parameters=[
            OpenApiParameter('month', OpenApiTypes.STR, description='Month filter (YYYY-MM). Defaults to current Africa/Kampala month.'),
            OpenApiParameter('from', OpenApiTypes.DATE, description='Start date (YYYY-MM-DD).'),
            OpenApiParameter('to', OpenApiTypes.DATE, description='End date (YYYY-MM-DD).'),
            OpenApiParameter('cycle_id', OpenApiTypes.INT, description='Filter by savings cycle ID.'),
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 50).'),
        ],
        responses={200: MobileLedgerResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        return super().get(request)


class MobileWithdrawalsLedgerView(_MobileLedgerBaseView):
    """GET /api/mobile/withdrawals/"""

    use_case_cls = GetMemberWithdrawalsLedgerUseCase

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member paginated withdrawals ledger',
        parameters=[
            OpenApiParameter('month', OpenApiTypes.STR, description='Month filter (YYYY-MM). Defaults to current Africa/Kampala month.'),
            OpenApiParameter('from', OpenApiTypes.DATE, description='Start date (YYYY-MM-DD).'),
            OpenApiParameter('to', OpenApiTypes.DATE, description='End date (YYYY-MM-DD).'),
            OpenApiParameter('cycle_id', OpenApiTypes.INT, description='Filter by savings cycle ID.'),
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 50).'),
        ],
        responses={200: MobileLedgerResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        return super().get(request)


class MobileTransactionsView(_MemberFinanceBaseView):
    """GET /api/mobile/transactions/"""

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member unified deposits and withdrawals transactions feed',
        parameters=[
            OpenApiParameter('type', OpenApiTypes.STR, enum=['deposit', 'withdrawal'], description='Optional transaction type filter.'),
            OpenApiParameter('month', OpenApiTypes.STR, description='Month filter (YYYY-MM). Defaults to current Africa/Kampala month.'),
            OpenApiParameter('from', OpenApiTypes.DATE, description='Start date (YYYY-MM-DD).'),
            OpenApiParameter('to', OpenApiTypes.DATE, description='End date (YYYY-MM-DD).'),
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 50).'),
        ],
        responses={200: MobileTransactionsResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            tx_type = request.query_params.get('type')
            date_from, date_to = _resolve_date_range_with_current_month_default(request)
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=50)

            snap = GetMemberTransactionsUseCase(
                repo=DjangoMemberFinanceReadRepository(),
                today_provider=timezone.localdate,
            ).execute(
                member_profile_id=self._member_profile_id(request),
                tx_type=tx_type,
                date_from=date_from,
                date_to=date_to,
                page=page,
                page_size=page_size,
            )
        except InvalidQueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'unread_notifications': snap.unread_notifications,
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'entries': [
                    {
                        'id': e.id,
                        'type': e.type,
                        'title': e.title,
                        'subtitle': e.subtitle,
                        'amount': e.amount,
                        'date': e.date,
                        'date_group': e.date_group,
                    }
                    for e in snap.entries
                ],
            },
            status=status.HTTP_200_OK,
        )


class MobileHistoryView(_MemberFinanceBaseView):
    """GET /api/mobile/history/"""

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Member daily or monthly savings history summaries',
        parameters=[
            OpenApiParameter('period', OpenApiTypes.STR, enum=['daily', 'monthly'], description='Grouping period (default monthly).'),
            OpenApiParameter('from', OpenApiTypes.DATE, description='Start date (YYYY-MM-DD).'),
            OpenApiParameter('to', OpenApiTypes.DATE, description='End date (YYYY-MM-DD).'),
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 24).'),
        ],
        responses={200: MobileHistoryResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            period = request.query_params.get('period')
            date_from = _parse_iso_date(request.query_params.get('from'), 'from')
            date_to = _parse_iso_date(request.query_params.get('to'), 'to')
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=24)

            snap = GetMemberHistoryUseCase(
                repo=DjangoMemberFinanceReadRepository(),
                today_provider=timezone.localdate,
            ).execute(
                member_profile_id=self._member_profile_id(request),
                period=period,
                date_from=date_from,
                date_to=date_to,
                page=page,
                page_size=page_size,
            )
        except InvalidQueryError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'period': snap.period,
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'results': [
                    {
                        'id': item.id,
                        'period_label': item.period_label,
                        'as_of_date': item.as_of_date,
                        'total_collected': item.total_collected,
                        'total_withdrawn': item.total_withdrawn,
                        'charges': item.charges,
                        'closing_balance': item.closing_balance,
                        'initially_expanded': item.initially_expanded,
                    }
                    for item in snap.results
                ],
            },
            status=status.HTTP_200_OK,
        )
