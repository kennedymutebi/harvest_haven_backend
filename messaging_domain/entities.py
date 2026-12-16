"""Immutable domain entities for Stage 5 messaging.

Zero Django or DRF imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional, Tuple


class MessageSenderRole(str, Enum):
    MEMBER = "member"
    ADMIN = "admin"


@dataclass(frozen=True)
class ChatMessageRecord:
    message_id: int
    member_id: int
    sender_role: MessageSenderRole
    sender_user_id: Optional[int]
    sender_name: str
    text: str
    is_read: bool
    created_at: datetime


@dataclass(frozen=True)
class MemberChatMessageView:
    id: str
    text: str
    is_from_me: bool
    date_label: str
    created_at: str
    is_read: bool = False


@dataclass(frozen=True)
class MemberChatThreadPage:
    unread_notifications: int
    count: int
    page: int
    page_size: int
    messages: Tuple[MemberChatMessageView, ...]


@dataclass(frozen=True)
class AdminChatMessageView:
    id: str
    text: str
    sender_role: str
    sender_id: Optional[int]
    sender_name: str
    is_read: bool
    date_label: str
    created_at: str


@dataclass(frozen=True)
class AdminConversationSummary:
    member_id: int
    membership_id: str
    member_name: str
    unread_count: int
    last_message_preview: str
    last_message_sender: str
    last_message_at: datetime


@dataclass(frozen=True)
class AdminConversationsPage:
    count: int
    page: int
    page_size: int
    results: Tuple[AdminConversationSummary, ...]


@dataclass(frozen=True)
class AdminThreadPage:
    member_id: int
    membership_id: str
    member_name: str
    count: int
    page: int
    page_size: int
    messages: Tuple[AdminChatMessageView, ...]
