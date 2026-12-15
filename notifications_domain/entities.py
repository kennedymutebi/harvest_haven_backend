"""Immutable domain entities for Stage 3 notifications.

Zero Django or DRF imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional, Tuple


class NotificationCategory(str, Enum):
    """Exact 5 notification categories expected by Flutter's NotificationCategory enum."""

    SAVING = "saving"
    FINANCE = "finance"
    ALERT = "alert"
    ACCOUNT = "account"
    WITHDRAW = "withdraw"


@dataclass(frozen=True)
class NotificationRecord:
    notification_id: int
    member_id: int
    category: NotificationCategory
    title: str
    body: str
    is_read: bool
    created_at: datetime
    created_by_id: Optional[int] = None
    batch_id: Optional[str] = None


@dataclass(frozen=True)
class NotificationViewItem:
    id: str
    category: str
    title: str
    body: str
    date_label: str
    is_read: bool
    created_at: str


@dataclass(frozen=True)
class MemberNotificationsPage:
    unread_count: int
    count: int
    page: int
    page_size: int
    results: Tuple[NotificationViewItem, ...]


@dataclass(frozen=True)
class AdminSendResult:
    batch_id: str
    category: str
    title: str
    body: str
    recipient_count: int
    created_at: datetime


@dataclass(frozen=True)
class AdminSentBatchRecord:
    batch_id: str
    category: str
    title: str
    body: str
    sent_by_id: Optional[int]
    sent_by_name: str
    sent_by_email: Optional[str]
    recipient_count: int
    created_at: datetime


@dataclass(frozen=True)
class AdminSentNotificationsPage:
    count: int
    page: int
    page_size: int
    results: Tuple[AdminSentBatchRecord, ...]
