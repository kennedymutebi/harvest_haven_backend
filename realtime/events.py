"""Fail-safe realtime event publisher backed by transaction.on_commit().

All public helpers enqueue their channel-layer group_send inside
``transaction.on_commit()`` so no event is ever emitted for rolled-back writes,
and channel/Redis failures are caught and logged without breaking business logic.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import logging
from typing import Iterable, Optional, Sequence
import uuid

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

ADMIN_GROUP = 'admins'


def user_group_name(user_id: int) -> str:
    return f'user_{int(user_id)}'


def _serialize_scalar(val):
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, uuid.UUID):
        return str(val)
    return val


def _sanitize_for_channel_layer(value):
    """Recursively convert values to msgpack/JSON-safe primitives for channels_redis."""
    if isinstance(value, dict):
        return {str(k): _sanitize_for_channel_layer(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_for_channel_layer(v) for v in value]
    return _serialize_scalar(value)


def _send_to_groups(groups: Sequence[str], *, event_type: str, data: dict, timestamp: str) -> None:
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    payload = {
        'type': 'realtime.event',
        'event_type': event_type,
        'data': data,
        'timestamp': timestamp,
    }
    send = async_to_sync(channel_layer.group_send)
    for group in groups:
        try:
            send(group, payload)
        except Exception:
            logger.exception(
                "Failed to publish realtime event '%s' to group '%s'",
                event_type,
                group,
            )


def publish_event(
    *,
    event_type: str,
    data: dict,
    user_ids: Iterable[int] = (),
    include_admins: bool = False,
) -> None:
    """Schedule a small realtime event to fire after the current DB transaction commits."""
    unique_groups: list[str] = []
    seen: set[str] = set()
    for uid in user_ids:
        if uid is None:
            continue
        grp = user_group_name(uid)
        if grp not in seen:
            seen.add(grp)
            unique_groups.append(grp)
    if include_admins and ADMIN_GROUP not in seen:
        seen.add(ADMIN_GROUP)
        unique_groups.append(ADMIN_GROUP)

    if not unique_groups:
        return

    timestamp = timezone.now().isoformat()
    frozen_groups = tuple(unique_groups)
    frozen_data = _sanitize_for_channel_layer(dict(data))

    def _dispatch():
        _send_to_groups(
            frozen_groups,
            event_type=event_type,
            data=frozen_data,
            timestamp=timestamp,
        )

    transaction.on_commit(_dispatch)


def _member_balance_snapshot(member_profile_id: int) -> Optional[dict]:
    """Compute a lightweight live balance snapshot (Decimal-safe, Africa/Kampala today)."""
    try:
        from django.db.models import Sum

        from savings.infrastructure import get_available_balance, get_balances_for_members
        from savings.models import SavingsCycle, SavingsEntry, Withdrawal

        today = timezone.localdate()
        active_cycle = SavingsCycle.objects.filter(status='active').first()

        received_today = (
            SavingsEntry.objects.filter(member_id=member_profile_id, date=today)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        withdrawn_today = (
            Withdrawal.objects.filter(member_id=member_profile_id, date=today)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )

        if not active_cycle:
            available = get_available_balance(member_profile_id)
            return {
                'total_balance': float(available),
                'this_month': 0.0,
                'brought_forward': float(available),
                'deposits': 0.0,
                'withdrawals': 0.0,
                'received_today': float(received_today),
                'withdrawn_today': float(withdrawn_today),
            }

        balances = get_balances_for_members([member_profile_id], active_cycle)
        bal = balances.get(member_profile_id)
        if not bal:
            return None

        deposits = (
            SavingsEntry.objects.filter(member_id=member_profile_id, cycle=active_cycle)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        withdrawals = (
            Withdrawal.objects.filter(member_id=member_profile_id, cycle=active_cycle)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        return {
            'total_balance': float(bal.total.amount),
            'this_month': float(bal.this_month.amount),
            'brought_forward': float(bal.brought_forward.amount),
            'deposits': float(deposits),
            'withdrawals': float(withdrawals),
            'received_today': float(received_today),
            'withdrawn_today': float(withdrawn_today),
        }
    except Exception:
        logger.exception(
            "Failed to build balance snapshot for member_profile_id=%s",
            member_profile_id,
        )
        return None


def _member_full_name(member) -> str:
    user = getattr(member, 'user', None)
    if user is None:
        return ''
    name = f"{(user.first_name or '').strip()} {(user.last_name or '').strip()}".strip()
    return name or (user.username or '')


def emit_saving_event(
    action: str,
    *,
    entry_id: int,
    member_profile_id: int,
    member_user_id: Optional[int],
    member_name: str,
    membership_id: str,
    amount,
    entry_date,
    cycle_id: Optional[int],
) -> None:
    """Publish saving_created / saving_updated / saving_deleted after commit."""
    event_type = f'saving_{action}'
    balance = _member_balance_snapshot(member_profile_id)
    data = {
        'id': str(entry_id),
        'action': action,
        'member_id': member_profile_id,
        'member_name': member_name,
        'membership_id': membership_id,
        'amount': _serialize_scalar(amount),
        'date': entry_date.isoformat() if hasattr(entry_date, 'isoformat') else str(entry_date),
        'cycle_id': cycle_id,
    }
    if balance is not None:
        data['balance'] = balance

    publish_event(
        event_type=event_type,
        data=data,
        user_ids=(member_user_id,) if member_user_id else (),
        include_admins=True,
    )


def emit_saving_entry_event(action: str, entry) -> None:
    member = entry.member
    emit_saving_event(
        action,
        entry_id=entry.pk,
        member_profile_id=entry.member_id,
        member_user_id=getattr(member, 'user_id', None),
        member_name=_member_full_name(member),
        membership_id=getattr(member, 'membership_id', ''),
        amount=entry.amount,
        entry_date=entry.date,
        cycle_id=entry.cycle_id,
    )


def emit_withdrawal_event(withdrawal) -> None:
    """Publish withdrawal_created after commit."""
    member = withdrawal.member
    balance = _member_balance_snapshot(withdrawal.member_id)
    data = {
        'id': str(withdrawal.pk),
        'member_id': withdrawal.member_id,
        'member_name': _member_full_name(member),
        'membership_id': getattr(member, 'membership_id', ''),
        'amount': _serialize_scalar(withdrawal.amount),
        'date': withdrawal.date.isoformat() if hasattr(withdrawal.date, 'isoformat') else str(withdrawal.date),
        'reason': withdrawal.reason,
        'cycle_id': withdrawal.cycle_id,
    }
    if balance is not None:
        data['balance'] = balance

    publish_event(
        event_type='withdrawal_created',
        data=data,
        user_ids=(getattr(member, 'user_id', None),) if getattr(member, 'user_id', None) else (),
        include_admins=True,
    )


def emit_notification_created(
    *,
    notification_id: int,
    member_user_id: Optional[int],
    category: str,
    title: str,
    body: str,
    date_label: str,
    created_at,
    unread_count: Optional[int] = None,
) -> None:
    """Publish notification_created to a single member after commit."""
    if not member_user_id:
        return
    data = {
        'id': str(notification_id),
        'category': category,
        'title': title,
        'body': body,
        'date_label': date_label,
        'is_read': False,
        'created_at': _serialize_scalar(created_at),
    }
    if unread_count is not None:
        data['unread_count'] = int(unread_count)

    publish_event(
        event_type='notification_created',
        data=data,
        user_ids=(member_user_id,),
        include_admins=False,
    )


def emit_admin_notification_sent(
    *,
    batch_id: str,
    category: str,
    title: str,
    body: str,
    recipient_count: int,
    created_at,
    recipient_user_ids: Sequence[int] = (),
) -> None:
    """Notify recipients of an admin alert AND notify connected admins."""
    created_iso = _serialize_scalar(created_at)
    if recipient_user_ids:
        publish_event(
            event_type='notification_created',
            data={
                'id': batch_id,
                'batch_id': batch_id,
                'category': category,
                'title': title,
                'body': body,
                'date_label': 'Today',
                'is_read': False,
                'created_at': created_iso,
            },
            user_ids=recipient_user_ids,
            include_admins=False,
        )

    publish_event(
        event_type='admin_notification_sent',
        data={
            'batch_id': batch_id,
            'category': category,
            'title': title,
            'body': body,
            'recipient_count': recipient_count,
            'created_at': created_iso,
        },
        include_admins=True,
    )


def emit_notification_read(
    *,
    member_user_id: Optional[int],
    notification_id: Optional[int] = None,
    unread_count: int,
    all_read: bool = False,
) -> None:
    if not member_user_id:
        return
    publish_event(
        event_type='notification_read',
        data={
            'id': str(notification_id) if notification_id is not None else None,
            'all': bool(all_read),
            'unread_count': int(unread_count),
        },
        user_ids=(member_user_id,),
        include_admins=False,
    )


def emit_chat_message_created(
    *,
    message_id: str,
    member_profile_id: int,
    member_user_id: Optional[int],
    membership_id: str,
    member_name: str,
    sender_role: str,
    sender_id: Optional[int | str],
    sender_name: str,
    text: str,
    date_label: str,
    created_at: str,
    is_read: bool = False,
) -> None:
    """Publish chat_message_created to BOTH the member and the admins group."""
    data = {
        'id': str(message_id),
        'member_id': int(member_profile_id),
        'membership_id': membership_id,
        'member_name': member_name,
        'sender_role': sender_role,
        'sender_id': sender_id,
        'sender_name': sender_name,
        'text': text,
        'is_read': bool(is_read),
        'date_label': date_label,
        'created_at': _serialize_scalar(created_at),
    }
    publish_event(
        event_type='chat_message_created',
        data=data,
        user_ids=(int(member_user_id),) if member_user_id is not None else (),
        include_admins=True,
    )


def emit_target_event(
    action: str,
    *,
    member_user_id: Optional[int],
    target_data: dict,
) -> None:
    """Publish target_created / target_updated / target_deleted / target_contributed."""
    if not member_user_id:
        return
    publish_event(
        event_type=f'target_{action}',
        data=target_data,
        user_ids=(member_user_id,),
        include_admins=False,
    )


def emit_cycle_event(action: str, *, cycle_id: int, name: str, status: str) -> None:
    publish_event(
        event_type='cycle_updated',
        data={
            'id': cycle_id,
            'name': name,
            'status': status,
            'action': action,
        },
        include_admins=True,
    )


def emit_chat_messages_read(
    *,
    member_profile_id: int,
    member_user_id: Optional[int],
    reader_role: str,
) -> None:
    """Notify both sides that messages in a thread were read by member or admin."""
    publish_event(
        event_type='chat_messages_read',
        data={
            'member_id': member_profile_id,
            'reader_role': reader_role,
        },
        user_ids=(member_user_id,) if member_user_id else (),
        include_admins=True,
    )


def get_admin_unread_counts() -> dict:
    """Lightweight counts for the admin notification bell badge."""
    from authentication.models import PasswordResetRequest
    from messaging.models import ChatMessage

    unread_messages = ChatMessage.objects.filter(
        sender_role='member', is_read=False
    ).count()
    open_reset_requests = PasswordResetRequest.objects.filter(
        status='open'
    ).count()
    return {
        'unread_count': unread_messages + open_reset_requests,
        'unread_messages': unread_messages,
        'open_reset_requests': open_reset_requests,
    }


def emit_admin_unread_updated() -> None:
    """Broadcast updated admin unread counts to the admins group after commit."""
    def _publish_after_commit():
        try:
            counts = get_admin_unread_counts()
            _send_to_groups(
                (ADMIN_GROUP,),
                event_type='admin_unread_updated',
                data=counts,
                timestamp=timezone.now().isoformat(),
            )
        except Exception:
            logger.exception("Failed to emit admin_unread_updated")

    transaction.on_commit(_publish_after_commit)
