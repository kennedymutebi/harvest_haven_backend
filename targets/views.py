"""Thin DRF APIViews for Stage 4 mobile virtual savings targets.

All endpoints inherit MobileAuthAPIView (MOBILE_AUTH_ENABLED kill switch -> 404),
require [IsAuthenticated, IsMemberRole] (admin -> 403, anon -> 401), and scope
strictly to `request.user.profile.id`.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from authentication.mobile_views import MobileAuthAPIView
from authentication.models import MemberProfile
from authentication.permissions import IsMemberRole
from harvest_haven.schema_serializers import (
    DetailErrorDocSerializer,
    MobileTargetArchiveResponseDocSerializer,
    MobileTargetContributeRequestDocSerializer,
    MobileTargetContributeResponseDocSerializer,
    MobileTargetCreateRequestDocSerializer,
    MobileTargetsListResponseDocSerializer,
    MobileTargetUpdateRequestDocSerializer,
    TargetItemDocSerializer,
)
from targets.infrastructure import (
    DjangoTargetRepository,
    reconcile_and_notify_reached_targets,
)
from realtime.events import emit_target_event
from targets_domain.policies import (
    InsufficientEarmarkBalanceError,
    TargetNotFoundError,
    TargetValidationError,
)
from targets_domain.use_cases import (
    ContributeToTargetUseCase,
    CreateTargetUseCase,
    DeleteOrArchiveTargetUseCase,
    ListMemberTargetsUseCase,
    UpdateTargetUseCase,
    _UNSET,
)


def _parse_optional_iso_date(raw) -> Optional[date]:
    if raw is None or raw == '':
        return None
    if not isinstance(raw, str):
        raise TargetValidationError("'target_date' must be an ISO date string YYYY-MM-DD or null.")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise TargetValidationError(
            "Invalid 'target_date'. Expected ISO format YYYY-MM-DD."
        ) from exc


def _format_target(item) -> dict:
    return {
        'id': item.id,
        'name': item.name,
        'saved_amount': item.saved_amount,
        'target_amount': item.target_amount,
        'category': item.category,
        'target_date': item.target_date,
        'is_priority': item.is_priority,
        'is_draft': item.is_draft,
        'status_caption': item.status_caption,
        'is_completed': item.is_completed,
        'is_underfunded': item.is_underfunded,
        'progress': item.progress,
    }


class MobileTargetsListCreateView(MobileAuthAPIView):
    """GET / POST /api/mobile/targets/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Targets'],
        summary='List member virtual savings targets and drafts',
        parameters=[
            OpenApiParameter('status', OpenApiTypes.STR, enum=['active', 'completed', 'draft'], description='Optional target status filter.'),
        ],
        responses={200: MobileTargetsListResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            snap = ListMemberTargetsUseCase(DjangoTargetRepository()).execute(
                member_profile_id=request.user.profile.id,
                status_filter=request.query_params.get('status'),
            )
        except TargetValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'unread_notifications': snap.unread_notifications,
                'available_balance': snap.available_balance,
                'total_earmarked': snap.total_earmarked,
                'targets': [_format_target(t) for t in snap.targets],
                'drafts': [_format_target(d) for d in snap.drafts],
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=['Mobile Targets'],
        summary='Create a virtual savings target or draft',
        request=MobileTargetCreateRequestDocSerializer,
        responses={201: TargetItemDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Create target request',
                value={
                    'name': 'School Fees',
                    'target_amount': 500000,
                    'category': 'education',
                    'target_date': '2026-09-01',
                    'is_priority': True,
                    'is_draft': False,
                },
                request_only=True,
            ),
        ],
    )
    def post(self, request):
        if not isinstance(request.data, dict):
            return Response(
                {'detail': 'Invalid JSON object payload.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            target_date = _parse_optional_iso_date(request.data.get('target_date'))
            with transaction.atomic():
                created = CreateTargetUseCase(DjangoTargetRepository()).execute(
                    member_profile_id=request.user.profile.id,
                    name=request.data.get('name'),
                    target_amount=request.data.get('target_amount'),
                    category=request.data.get('category', 'general'),
                    target_date=target_date,
                    is_priority=request.data.get('is_priority', False),
                    is_draft=request.data.get('is_draft', False),
                )
                formatted = _format_target(created)
                emit_target_event(
                    'created',
                    member_user_id=request.user.pk,
                    target_data=formatted,
                )
                if not created.is_draft:
                    reconcile_and_notify_reached_targets(
                        request.user.profile.id,
                        broadcast=True,
                        skip_broadcast_target_id=int(created.id),
                    )
        except TargetValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(formatted, status=status.HTTP_201_CREATED)


class MobileTargetDetailView(MobileAuthAPIView):
    """PATCH / DELETE /api/mobile/targets/<id>/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Targets'],
        summary='Update a savings target or publish a draft',
        request=MobileTargetUpdateRequestDocSerializer,
        responses={200: TargetItemDocSerializer, 400: DetailErrorDocSerializer, 404: DetailErrorDocSerializer},
    )
    def patch(self, request, target_id: int):
        if not isinstance(request.data, dict):
            return Response(
                {'detail': 'Invalid JSON object payload.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            kwargs = {}
            if 'name' in request.data:
                kwargs['name'] = request.data['name']
            if 'target_amount' in request.data:
                kwargs['target_amount'] = request.data['target_amount']
            if 'category' in request.data:
                kwargs['category'] = request.data['category']
            if 'target_date' in request.data:
                kwargs['target_date'] = _parse_optional_iso_date(request.data['target_date'])
            if 'is_priority' in request.data:
                kwargs['is_priority'] = request.data['is_priority']
            if 'is_draft' in request.data:
                kwargs['is_draft'] = request.data['is_draft']

            with transaction.atomic():
                updated = UpdateTargetUseCase(DjangoTargetRepository()).execute(
                    member_profile_id=request.user.profile.id,
                    target_id=target_id,
                    **kwargs,
                )
                formatted = _format_target(updated)
                emit_target_event(
                    'updated',
                    member_user_id=request.user.pk,
                    target_data=formatted,
                )
                if not updated.is_draft:
                    reconcile_and_notify_reached_targets(
                        request.user.profile.id,
                        broadcast=True,
                        skip_broadcast_target_id=int(updated.id),
                    )
        except TargetNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except TargetValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(formatted, status=status.HTTP_200_OK)

    @extend_schema(
        tags=['Mobile Targets'],
        summary='Delete a draft (204) or archive an active target (200)',
        responses={
            200: MobileTargetArchiveResponseDocSerializer,
            204: None,
            404: DetailErrorDocSerializer,
        },
    )
    def delete(self, request, target_id: int):
        try:
            with transaction.atomic():
                result = DeleteOrArchiveTargetUseCase(DjangoTargetRepository()).execute(
                    member_profile_id=request.user.profile.id,
                    target_id=target_id,
                )
                emit_target_event(
                    'deleted',
                    member_user_id=request.user.pk,
                    target_data={'id': str(result.target_id), 'action': result.action},
                )
                if result.action == 'archived':
                    reconcile_and_notify_reached_targets(
                        request.user.profile.id,
                        broadcast=True,
                    )
        except TargetNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)

        if result.action == 'deleted':
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(
            {'id': result.target_id, 'action': 'archived', 'is_archived': True},
            status=status.HTTP_200_OK,
        )


class MobileTargetContributeView(MobileAuthAPIView):
    """POST /api/mobile/targets/<id>/contribute/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Targets'],
        summary='Earmark available balance toward a virtual target',
        request=MobileTargetContributeRequestDocSerializer,
        responses={
            201: MobileTargetContributeResponseDocSerializer,
            400: DetailErrorDocSerializer,
            404: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Contribute request',
                value={'amount': 50000, 'note': 'September installment'},
                request_only=True,
            ),
        ],
    )
    def post(self, request, target_id: int):
        if not isinstance(request.data, dict):
            return Response(
                {'detail': 'Invalid JSON object payload.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                # Lock member row to serialize concurrent earmark checks for this member.
                MemberProfile.objects.select_for_update().get(pk=request.user.profile.id)
                result = ContributeToTargetUseCase(DjangoTargetRepository()).execute(
                    member_profile_id=request.user.profile.id,
                    target_id=target_id,
                    amount=request.data.get('amount'),
                    note=request.data.get('note'),
                )
                emit_target_event(
                    'contributed',
                    member_user_id=request.user.pk,
                    target_data={
                        'target': _format_target(result.target),
                        'available_to_earmark': result.available_to_earmark,
                        'amount': result.contribution.amount,
                    },
                )
        except TargetNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except (InsufficientEarmarkBalanceError, TargetValidationError) as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'contribution': {
                    'id': str(result.contribution.contribution_id),
                    'target_id': str(result.contribution.target_id),
                    'amount': result.contribution.amount,
                    'note': result.contribution.note,
                    'created_at': result.contribution.created_at.isoformat(),
                },
                'target': _format_target(result.target),
                'available_to_earmark': result.available_to_earmark,
            },
            status=status.HTTP_201_CREATED,
        )
