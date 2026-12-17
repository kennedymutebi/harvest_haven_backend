"""Lightweight updated_since fallback polling endpoints.

Used automatically by the mobile app and admin web app whenever the WebSocket
connection is disconnected, fetching only records created or updated after the
client's last ``updated_since`` ISO-8601 timestamp.
"""

from __future__ import annotations

from datetime import datetime

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.mobile_views import MobileAuthAPIView
from authentication.permissions import IsAdminRole, IsMemberRole
from messaging.models import ChatMessage
from notifications.models import Notification
from notifications_domain.policies import format_notification_date_label
from realtime.events import _member_balance_snapshot, get_admin_unread_counts
from savings.models import SavingsEntry, Withdrawal
from targets.infrastructure import DjangoTargetRepository
from targets.models import SavingsTarget
from targets_domain.use_cases import ListMemberTargetsUseCase


def _parse_updated_since(raw: str | None) -> tuple[datetime | None, str | None]:
    if raw is None or not str(raw).strip():
        return None, None
    parsed = parse_datetime(str(raw).strip())
    if parsed is None:
        return None, "Invalid 'updated_since'. Expected an ISO-8601 timestamp."
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed, None


class MobileUpdatesView(MobileAuthAPIView):
    """GET /api/mobile/updates/?updated_since=<ISO8601>"""

    permission_classes = [IsAuthenticated, IsMemberRole]

    @extend_schema(
        tags=['Mobile Finance'],
        summary='Incremental fallback polling for member updates since timestamp',
        parameters=[
            OpenApiParameter(
                'updated_since',
                OpenApiTypes.DATETIME,
                description='ISO-8601 timestamp; returns only records created or updated after this time.',
            ),
        ],
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        since, err = _parse_updated_since(request.query_params.get('updated_since'))
        if err:
            return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        today = timezone.localdate()
        member_profile_id = request.user.profile.id
        unread_notifications = Notification.objects.filter(
            member_id=member_profile_id, is_read=False
        ).count()

        if since is None:
            return Response(
                {
                    'server_time': now.isoformat(),
                    'unread_notifications': unread_notifications,
                    'has_changes': False,
                    'balance_changed': False,
                    'savings': [],
                    'withdrawals': [],
                    'notifications': [],
                    'messages': [],
                    'targets': [],
                },
                status=status.HTTP_200_OK,
            )

        savings_qs = SavingsEntry.objects.filter(
            member_id=member_profile_id
        ).filter(
            Q(created_at__gt=since) | Q(updated_at__gt=since)
        ).order_by('created_at', 'id')[:50]
        savings_list = [
            {
                'id': str(e.pk),
                'date': e.date.isoformat(),
                'amount': float(e.amount),
                'cycle_id': e.cycle_id,
                'updated_at': e.updated_at.isoformat(),
            }
            for e in savings_qs
        ]

        withdrawals_qs = Withdrawal.objects.filter(
            member_id=member_profile_id,
            created_at__gt=since,
        ).order_by('created_at', 'id')[:50]
        withdrawals_list = [
            {
                'id': str(w.pk),
                'date': w.date.isoformat(),
                'amount': float(w.amount),
                'reason': w.reason,
                'cycle_id': w.cycle_id,
                'created_at': w.created_at.isoformat(),
            }
            for w in withdrawals_qs
        ]

        notifications_qs = Notification.objects.filter(
            member_id=member_profile_id,
            created_at__gt=since,
        ).order_by('-created_at', '-id')[:50]
        notifications_list = [
            {
                'id': str(n.pk),
                'category': n.category,
                'title': n.title,
                'body': n.body,
                'date_label': format_notification_date_label(
                    timezone.localdate(n.created_at), today=today
                ),
                'is_read': bool(n.is_read),
                'created_at': n.created_at.isoformat(),
            }
            for n in notifications_qs
        ]

        messages_qs = ChatMessage.objects.filter(
            member_id=member_profile_id,
            created_at__gt=since,
        ).order_by('created_at', 'id')[:50]
        messages_list = [
            {
                'id': str(m.pk),
                'text': m.text,
                'sender_role': m.sender_role,
                'is_from_me': m.sender_role == 'member',
                'is_read': bool(m.is_read),
                'date_label': format_notification_date_label(
                    timezone.localdate(m.created_at), today=today
                ),
                'created_at': m.created_at.isoformat(),
            }
            for m in messages_qs
        ]

        changed_target_ids = list(
            SavingsTarget.objects.filter(
                member_id=member_profile_id,
                updated_at__gt=since,
            ).values_list('id', flat=True)[:50]
        )
        targets_list = []
        if changed_target_ids:
            snap = ListMemberTargetsUseCase(DjangoTargetRepository()).execute(
                member_profile_id=member_profile_id,
            )
            changed_set = {str(tid) for tid in changed_target_ids}
            for item in (*snap.targets, *snap.drafts):
                if str(item.id) in changed_set:
                    targets_list.append(
                        {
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
                    )

        balance_changed = bool(savings_list or withdrawals_list)
        has_changes = bool(
            balance_changed or notifications_list or messages_list or targets_list
        )
        balance_snapshot = (
            _member_balance_snapshot(member_profile_id) if balance_changed else None
        )

        return Response(
            {
                'server_time': now.isoformat(),
                'unread_notifications': unread_notifications,
                'has_changes': has_changes,
                'balance_changed': balance_changed,
                'balance': balance_snapshot,
                'savings': savings_list,
                'withdrawals': withdrawals_list,
                'notifications': notifications_list,
                'messages': messages_list,
                'targets': targets_list,
            },
            status=status.HTTP_200_OK,
        )


class AdminUpdatesView(APIView):
    """GET /api/realtime/updates/?updated_since=<ISO8601>"""

    permission_classes = [IsAuthenticated, IsAdminRole]

    @extend_schema(exclude=True)
    def get(self, request):
        since, err = _parse_updated_since(request.query_params.get('updated_since'))
        if err:
            return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        today = timezone.localdate()
        admin_counts = get_admin_unread_counts()
        unread_messages_count = admin_counts['unread_messages']

        if since is None:
            return Response(
                {
                    'server_time': now.isoformat(),
                    'has_changes': False,
                    'dashboard_changed': False,
                    'unread_count': admin_counts['unread_count'],
                    'unread_messages_count': unread_messages_count,
                    'open_reset_requests': admin_counts['open_reset_requests'],
                    'savings': [],
                    'withdrawals': [],
                    'messages': [],
                    'sent_notifications_count': 0,
                },
                status=status.HTTP_200_OK,
            )

        savings_qs = SavingsEntry.objects.select_related('member__user').filter(
            Q(created_at__gt=since) | Q(updated_at__gt=since)
        ).order_by('created_at', 'id')[:50]
        savings_list = [
            {
                'id': str(e.pk),
                'member_id': e.member_id,
                'membership_id': e.member.membership_id,
                'member_name': e.member.user.get_full_name() or e.member.user.username,
                'amount': float(e.amount),
                'date': e.date.isoformat(),
                'cycle_id': e.cycle_id,
                'updated_at': e.updated_at.isoformat(),
            }
            for e in savings_qs
        ]

        withdrawals_qs = Withdrawal.objects.select_related('member__user').filter(
            created_at__gt=since
        ).order_by('created_at', 'id')[:50]
        withdrawals_list = [
            {
                'id': str(w.pk),
                'member_id': w.member_id,
                'membership_id': w.member.membership_id,
                'member_name': w.member.user.get_full_name() or w.member.user.username,
                'amount': float(w.amount),
                'date': w.date.isoformat(),
                'reason': w.reason,
                'cycle_id': w.cycle_id,
                'created_at': w.created_at.isoformat(),
            }
            for w in withdrawals_qs
        ]

        messages_qs = ChatMessage.objects.select_related('member__user', 'sender').filter(
            created_at__gt=since
        ).order_by('created_at', 'id')[:50]
        messages_list = [
            {
                'id': str(m.pk),
                'member_id': m.member_id,
                'membership_id': m.member.membership_id,
                'member_name': m.member.user.get_full_name() or m.member.user.username,
                'sender_role': m.sender_role,
                'sender_id': str(m.sender_id) if m.sender_id else None,
                'sender_name': (
                    (m.sender.get_full_name() or m.sender.username)
                    if m.sender
                    else ('Admin' if m.sender_role == 'admin' else 'Member')
                ),
                'text': m.text,
                'is_read': bool(m.is_read),
                'date_label': format_notification_date_label(
                    timezone.localdate(m.created_at), today=today
                ),
                'created_at': m.created_at.isoformat(),
            }
            for m in messages_qs
        ]

        sent_notifications_count = (
            Notification.objects.filter(batch_id__isnull=False, created_at__gt=since)
            .values('batch_id')
            .distinct()
            .count()
        )

        dashboard_changed = bool(savings_list or withdrawals_list)
        has_changes = bool(
            dashboard_changed or messages_list or sent_notifications_count > 0
        )

        return Response(
            {
                'server_time': now.isoformat(),
                'has_changes': has_changes,
                'dashboard_changed': dashboard_changed,
                'unread_count': admin_counts['unread_count'],
                'unread_messages_count': unread_messages_count,
                'open_reset_requests': admin_counts['open_reset_requests'],
                'savings': savings_list,
                'withdrawals': withdrawals_list,
                'messages': messages_list,
                'sent_notifications_count': sent_notifications_count,
            },
            status=status.HTTP_200_OK,
        )
