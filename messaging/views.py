"""Thin DRF views for Stage 5 support messaging (member + admin endpoints)."""

from __future__ import annotations

from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.mobile_views import MobileAuthAPIView
from authentication.models import MemberProfile
from authentication.permissions import IsAdminRole, IsMemberRole
from harvest_haven.schema_serializers import (
    AdminChatMessageDocSerializer,
    AdminConversationsListResponseDocSerializer,
    AdminConversationThreadResponseDocSerializer,
    DetailErrorDocSerializer,
    MemberChatMessageDocSerializer,
    MessageTextRequestDocSerializer,
    MobileMessagesListResponseDocSerializer,
)
from messaging.infrastructure import DjangoMessagingRepository
from messaging_domain.policies import (
    ConversationNotFoundError,
    MEMBER_MAX_MESSAGES_PER_HOUR,
    MessageRateLimitError,
    MessageValidationError,
)
from messaging_domain.use_cases import (
    GetAdminConversationThreadUseCase,
    GetMemberMessagesUseCase,
    ListAdminConversationsUseCase,
    SendAdminReplyUseCase,
    SendMemberMessageUseCase,
)
from notifications.infrastructure import safe_notify_admin_reply
from realtime.events import (
    emit_admin_unread_updated,
    emit_chat_message_created,
    emit_chat_messages_read,
)


def _parse_int(raw, field_name: str, *, default: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise MessageValidationError(f"Invalid '{field_name}'. Expected an integer.") from exc


def _page_links(request, *, page: int, page_size: int, count: int):
    def _build(target_page: int) -> str:
        params = request.query_params.copy()
        params['page'] = str(target_page)
        params['page_size'] = str(page_size)
        return request.build_absolute_uri(f"{request.path}?{urlencode(params, doseq=True)}")

    next_url = _build(page + 1) if (page * page_size) < count else None
    prev_url = _build(page - 1) if page > 1 else None
    return next_url, prev_url


def _format_member_message(msg) -> dict:
    return {
        'id': msg.id,
        'text': msg.text,
        'is_from_me': msg.is_from_me,
        'is_read': msg.is_read,
        'date_label': msg.date_label,
        'created_at': msg.created_at,
    }


def _format_admin_message(msg) -> dict:
    return {
        'id': msg.id,
        'text': msg.text,
        'sender_role': msg.sender_role,
        'sender_id': msg.sender_id,
        'sender_name': msg.sender_name,
        'is_read': msg.is_read,
        'date_label': msg.date_label,
        'created_at': msg.created_at,
    }


# ---------------------------------------------------------------------------
# Member Mobile Endpoint (behind MOBILE_AUTH_ENABLED, member-only, own thread)
# ---------------------------------------------------------------------------

class MobileMessagesView(MobileAuthAPIView):
    """GET / POST /api/mobile/messages/"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Messages'],
        summary='Get member support thread (marks admin replies as read)',
        parameters=[
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 50).'),
        ],
        responses={200: MobileMessagesListResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=50)
            snap = GetMemberMessagesUseCase(
                DjangoMessagingRepository(),
                today_provider=timezone.localdate,
                to_local_date=timezone.localdate,
            ).execute(
                member_profile_id=request.user.profile.id,
                page=page,
                page_size=page_size,
            )
        except MessageValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        emit_chat_messages_read(
            member_profile_id=request.user.profile.id,
            member_user_id=request.user.pk,
            reader_role='member',
        )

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
                'messages': [_format_member_message(m) for m in snap.messages],
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        tags=['Mobile Messages'],
        summary='Send a support message (max 20/hour)',
        request=MessageTextRequestDocSerializer,
        responses={
            201: MemberChatMessageDocSerializer,
            400: DetailErrorDocSerializer,
            429: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Member message',
                value={'text': 'Hello, please confirm my October deposit.'},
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
        max_per_hour = getattr(
            settings, 'MOBILE_MESSAGES_MAX_PER_HOUR', MEMBER_MAX_MESSAGES_PER_HOUR
        )
        try:
            with transaction.atomic():
                profile = MemberProfile.objects.select_for_update().select_related('user').get(
                    pk=request.user.profile.id
                )
                created = SendMemberMessageUseCase(
                    DjangoMessagingRepository(),
                    clock=timezone.now,
                    today_provider=timezone.localdate,
                    to_local_date=timezone.localdate,
                    max_per_hour=max_per_hour,
                ).execute(
                    member_profile_id=request.user.profile.id,
                    sender_user_id=request.user.pk,
                    text=request.data.get('text'),
                )
                member_name = profile.user.get_full_name() or profile.user.username
                emit_chat_message_created(
                    message_id=created.id,
                    member_profile_id=profile.id,
                    member_user_id=profile.user_id,
                    membership_id=profile.membership_id,
                    member_name=member_name,
                    sender_role='member',
                    sender_id=str(request.user.pk),
                    sender_name=member_name,
                    text=created.text,
                    date_label=created.date_label,
                    created_at=created.created_at,
                )
                emit_admin_unread_updated()
        except MessageRateLimitError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except MessageValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(_format_member_message(created), status=status.HTTP_201_CREATED)


class MobileMessagesMarkReadView(MobileAuthAPIView):
    """POST /api/mobile/messages/read/ — mark admin replies read while viewing chat."""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Messages'],
        summary='Mark all admin replies in member thread as read',
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        updated = DjangoMessagingRepository().mark_admin_replies_read_by_member(
            member_profile_id=request.user.profile.id
        )
        if updated > 0:
            emit_chat_messages_read(
                member_profile_id=request.user.profile.id,
                member_user_id=request.user.pk,
                reader_role='member',
            )
        return Response({'updated': updated}, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Admin Messaging Endpoints (IsAdminRole; member tokens get 403)
# ---------------------------------------------------------------------------

class AdminConversationsListView(APIView):
    """GET /api/messages/conversations/"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        operation_id='messages_conversations_list',
        tags=['Admin Messages'],
        summary='List member support conversations (newest activity first)',
        parameters=[
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 25).'),
        ],
        responses={200: AdminConversationsListResponseDocSerializer, 400: DetailErrorDocSerializer},
    )
    def get(self, request):
        try:
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=25)
            snap = ListAdminConversationsUseCase(
                DjangoMessagingRepository()
            ).execute(page=page, page_size=page_size)
        except MessageValidationError as exc:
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
                        'member_id': c.member_id,
                        'membership_id': c.membership_id,
                        'member_name': c.member_name,
                        'unread_count': c.unread_count,
                        'last_message_preview': c.last_message_preview,
                        'last_message_sender': c.last_message_sender,
                        'last_message_at': c.last_message_at.isoformat(),
                    }
                    for c in snap.results
                ],
            },
            status=status.HTTP_200_OK,
        )


class AdminConversationThreadView(APIView):
    """GET /api/messages/conversations/<member_id>/"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        operation_id='messages_conversations_detail',
        tags=['Admin Messages'],
        summary='View a member support conversation thread',
        parameters=[
            OpenApiParameter('page', OpenApiTypes.INT, description='Page number (default 1).'),
            OpenApiParameter('page_size', OpenApiTypes.INT, description='Page size (default 50).'),
        ],
        responses={
            200: AdminConversationThreadResponseDocSerializer,
            400: DetailErrorDocSerializer,
            404: DetailErrorDocSerializer,
        },
    )
    def get(self, request, member_id: int):
        try:
            page = _parse_int(request.query_params.get('page'), 'page', default=1)
            page_size = _parse_int(request.query_params.get('page_size'), 'page_size', default=50)
            snap = GetAdminConversationThreadUseCase(
                DjangoMessagingRepository(),
                today_provider=timezone.localdate,
                to_local_date=timezone.localdate,
            ).execute(
                member_profile_id=member_id,
                page=page,
                page_size=page_size,
            )
        except ConversationNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except MessageValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        member_user_id = (
            MemberProfile.objects.filter(pk=member_id)
            .values_list('user_id', flat=True)
            .first()
        )
        emit_chat_messages_read(
            member_profile_id=member_id,
            member_user_id=member_user_id,
            reader_role='admin',
        )
        emit_admin_unread_updated()

        next_url, prev_url = _page_links(
            request, page=snap.page, page_size=snap.page_size, count=snap.count
        )
        return Response(
            {
                'member_id': snap.member_id,
                'membership_id': snap.membership_id,
                'member_name': snap.member_name,
                'count': snap.count,
                'page': snap.page,
                'page_size': snap.page_size,
                'next': next_url,
                'previous': prev_url,
                'messages': [_format_admin_message(m) for m in snap.messages],
            },
            status=status.HTTP_200_OK,
        )


class AdminConversationReplyView(APIView):
    """POST /api/messages/conversations/<member_id>/reply/"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(
        tags=['Admin Messages'],
        summary='Reply to a member conversation (creates in-app alert notification)',
        request=MessageTextRequestDocSerializer,
        responses={
            201: AdminChatMessageDocSerializer,
            400: DetailErrorDocSerializer,
            404: DetailErrorDocSerializer,
        },
        examples=[
            OpenApiExample(
                'Admin reply',
                value={'text': 'Your October deposit of UGX 50,000 is confirmed.'},
                request_only=True,
            ),
        ],
    )
    def post(self, request, member_id: int):
        if not isinstance(request.data, dict):
            return Response(
                {'detail': 'Invalid JSON object payload.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            with transaction.atomic():
                created = SendAdminReplyUseCase(
                    DjangoMessagingRepository(),
                    today_provider=timezone.localdate,
                    to_local_date=timezone.localdate,
                ).execute(
                    member_profile_id=member_id,
                    admin_user_id=request.user.pk,
                    text=request.data.get('text'),
                )
                profile = MemberProfile.objects.select_related('user').filter(pk=member_id).first()
                if profile is not None:
                    member_name = profile.user.get_full_name() or profile.user.username
                    emit_chat_message_created(
                        message_id=created.id,
                        member_profile_id=profile.id,
                        member_user_id=profile.user_id,
                        membership_id=profile.membership_id,
                        member_name=member_name,
                        sender_role='admin',
                        sender_id=created.sender_id,
                        sender_name=created.sender_name,
                        text=created.text,
                        date_label=created.date_label,
                        created_at=created.created_at,
                    )
        except ConversationNotFoundError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_404_NOT_FOUND)
        except MessageValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        # Savepoint-isolated safe hook: creates 'alert' notification, never fails reply!
        safe_notify_admin_reply(
            member_profile_id=member_id,
            reply_preview=created.text,
        )

        return Response(_format_admin_message(created), status=status.HTTP_201_CREATED)
