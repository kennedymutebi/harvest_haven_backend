"""Thin DRF views for Stage 3 notifications (member + admin endpoints)."""

from __future__ import annotations

from urllib.parse import urlencode

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.mobile_views import MobileAuthAPIView
from authentication.permissions import IsAdminRole, IsMemberRole
from harvest_haven.schema_serializers import (
    AdminSendNotificationRequestDocSerializer,
    AdminSendNotificationResponseDocSerializer,
    AdminSentNotificationsListResponseDocSerializer,
    DetailErrorDocSerializer,
    MobileNotificationsListResponseDocSerializer,
    MobileNotificationsReadAllResponseDocSerializer,
    NotificationItemDocSerializer,
)
from notifications.infrastructure import DjangoNotificationRepository
from notifications_domain.policies import (
    InvalidRecipientsError,
    NotificationNotFoundError,
    ValidationDomainError,
)
from notifications_domain.use_cases import (
    ListAdminSentNotificationsUseCase,
    ListMemberNotificationsUseCase,
    MarkAllNotificationsReadUseCase,
    MarkNotificationReadUseCase,
    SendAdminNotificationUseCase,
)
from realtime.events import emit_notification_read, get_admin_unread_counts


def _parse_int(raw, field_name: str, *, default: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise ValidationDomainError(f"Invalid '{field_name}'. Expected an integer.") from exc


def _page_links(request, *, page: int, page_size: int, count: int):
    def _build(target_page: int) -> str:
        params = request.query_params.copy()
        params['page'] = str(target_page)
        params['page_size'] = str(page_size)
        return request.build_absolute_uri(f"{request.path}?{urlencode(params, doseq=True)}")

    next_url = _build(page + 1) if (page * page_size) < count else None
    prev_url = _build(page - 1) if page > 1 else None
    return next_url, prev_url


def _format_notification_item(item) -> dict:
    return {
        'id': item.id,
        'category': item.category,
        'title': item.title,
        'body': item.body,
        'date_label': item.date_label,
        'is_read': item.is_read,
        'created_at': item.created_at,
    }


# ---------------------------------------------------------------------------
# Member Mobile Endpoints (behind MOBILE_AUTH_ENABLED, member-only, own data)
# ---------------------------------------------------------------------------

class MobileNotificationListView(MobileAuthAPIView):
    """GET /api/mobile/notifications/ (newest first, paginated)"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Notifications'],
        summary='List member notifications (newest first)',
        parameters=[
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 25).'),
        ],
        responses={200: MobileNotificationsListResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=25)
            snap = ListMemberNotificationsUseCase(
                DjangoNotificationRepository(),
                today_provider=timezone.localdate,
                to_local_date=timezone.localdate,
            ).execute(
                member_profile_id=request.user.profile.id,
                page=page,
                page_size=page_size,
            )
        except ValidationDomainError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'unread_count': snap.unread_count,
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'results': [_format_notification_item(i) for i in snap.results],
            },
            status=status.HTTP_200_OK,
        )


class MobileNotificationMarkReadView(MobileAuthAPIView):
    """PATCH /api/mobile/notifications/<id>/read/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Notifications'],
        summary='Mark a single member notification as read',
        request=None,
        responses={200: NotificationItemDocSerializer, 404: DetailErrorDocSerializer},
    )
    def patch(self, request, notification_id: int):
        try:
            item = MarkNotificationReadUseCase(
                DjangoNotificationRepository(),
                today_provider=timezone.localdate,
                to_local_date=timezone.localdate,
            ).execute(
                member_profile_id=request.user.profile.id,
                notification_id=notification_id,
            )
        except NotificationNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)

        unread_count = DjangoNotificationRepository().count_unread(
            member_profile_id=request.user.profile.id
        )
        emit_notification_read(
            member_user_id=request.user.pk,
            notification_id=notification_id,
            unread_count=unread_count,
            all_read=False,
        )

        payload = _format_notification_item(item)
        payload['unread_count'] = unread_count
        return Response(payload, status=status.HTTP_200_OK)


class MobileNotificationUnreadCountView(MobileAuthAPIView):
    """GET /api/mobile/notifications/unread-count/ — lightweight unread badge count."""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Notifications'],
        summary='Get lightweight unread notification count for member',
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        unread_count = DjangoNotificationRepository().count_unread(
            member_profile_id=request.user.profile.id
        )
        return Response({'unread_count': unread_count}, status=status.HTTP_200_OK)


class MobileNotificationMarkAllReadView(MobileAuthAPIView):
    """POST /api/mobile/notifications/read-all/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Notifications'],
        summary='Mark all member notifications as read',
        request=None,
        responses={200: MobileNotificationsReadAllResponseDocSerializer},
    )
    def post(self, request):
        updated = MarkAllNotificationsReadUseCase(
            DjangoNotificationRepository()
        ).execute(member_profile_id=request.user.profile.id)
        emit_notification_read(
            member_user_id=request.user.pk,
            notification_id=None,
            unread_count=0,
            all_read=True,
        )
        return Response(
            {'updated': updated, 'unread_count': 0},
            status=status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# Admin Endpoints (admin-only, IsAdminRole; members get 403)
# ---------------------------------------------------------------------------

class AdminSendNotificationView(APIView):
    """POST /api/notifications/send/"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        tags=['Admin Notifications'],
        summary='Send an in-app alert notification to selected or all active members',
        request=AdminSendNotificationRequestDocSerializer,
        responses={201: AdminSendNotificationResponseDocSerializer, 400: DetailErrorDocSerializer},
        examples=[
            OpenApiExample(
                'Targeted alert',
                value={
                    'title': 'Annual General Meeting',
                    'body': 'Reminder: AGM starts at 10:00 AM this Saturday.',
                    'member_ids': [1, 2],
                },
                request_only=True,
            ),
            OpenApiExample(
                'Broadcast to all active members',
                value={
                    'title': 'Office Hours Update',
                    'body': 'Office closes at 4:00 PM on Friday.',
                    'all': True,
                    'confirm': True,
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
            result = SendAdminNotificationUseCase(
                DjangoNotificationRepository()
            ).execute(
                created_by_user_id=request.user.pk,
                title=request.data.get('title'),
                body=request.data.get('body'),
                member_ids=request.data.get('member_ids'),
                send_all=request.data.get('all', False),
                confirm=request.data.get('confirm', False),
            )
        except InvalidRecipientsError as exc:
            payload = {'detail': str(exc)}
            if exc.invalid_ids:
                payload['invalid_member_ids'] = list(exc.invalid_ids)
            return Response(payload, status=status.HTTP_400_BAD_REQUEST)
        except ValidationDomainError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'batch_id': result.batch_id,
                'category': result.category,
                'title': result.title,
                'body': result.body,
                'recipient_count': result.recipient_count,
                'created_at': result.created_at.isoformat(),
            },
            status=status.HTTP_201_CREATED,
        )


class AdminSentNotificationsListView(APIView):
    """GET /api/notifications/sent/ (paginated)"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        tags=['Admin Notifications'],
        summary='List admin-sent notification batches (paginated audit log)',
        parameters=[
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 25).'),
        ],
        responses={200: AdminSentNotificationsListResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=25)
            snap = ListAdminSentNotificationsUseCase(
                DjangoNotificationRepository()
            ).execute(page=page, page_size=page_size)
        except ValidationDomainError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'results': [
                    {
                        'batch_id': b.batch_id,
                        'category': b.category,
                        'title': b.title,
                        'body': b.body,
                        'sent_by': {
                            'id': b.sent_by_id,
                            'name': b.sent_by_name,
                            'email': b.sent_by_email,
                        },
                        'recipient_count': b.recipient_count,
                        'created_at': b.created_at.isoformat(),
                    }
                    for b in snap.results
                ],
            },
            status=status.HTTP_200_OK,
        )


class AdminNotificationUnreadCountView(APIView):
    """GET /api/notifications/unread-count/ — lightweight unread count for admin bell."""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        tags=['Admin Notifications'],
        summary='Get lightweight unread counts for admin notification bell',
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        return Response(get_admin_unread_counts(), status=status.HTTP_200_OK)
