"""Pure-Python validation, formatting, and rate-limit rules for messaging.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
import re
from typing import Tuple

MESSAGE_MAX_LENGTH = 2000
MEMBER_MAX_MESSAGES_PER_HOUR = 20
PREVIEW_MAX_LENGTH = 120
MAX_PAGE_SIZE = 100

# Strip ASCII control characters (keeping \n and \t); never HTML-escape text.
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class MessagingDomainError(Exception):
    """Base error for messaging_domain."""


class MessageValidationError(MessagingDomainError):
    """Raised when message text or pagination input is invalid."""


class MessageRateLimitError(MessagingDomainError):
    """Raised when a member exceeds 20 messages per hour."""


class ConversationNotFoundError(MessagingDomainError):
    """Raised when the requested member conversation does not exist."""


def validate_message_text(value: object) -> str:
    """Validate message text stored verbatim (strips control chars, not blank, <= 2000)."""
    if not isinstance(value, str):
        raise MessageValidationError("'text' must be a plain text string.")
    cleaned = _CONTROL_CHAR_RE.sub("", value).strip()
    if not cleaned:
        raise MessageValidationError("'text' cannot be empty.")
    if len(cleaned) > MESSAGE_MAX_LENGTH:
        raise MessageValidationError(
            f"'text' must be at most {MESSAGE_MAX_LENGTH} characters."
        )
    return cleaned


def validate_pagination(*, page: int, page_size: int) -> Tuple[int, int]:
    if page < 1:
        raise MessageValidationError("'page' must be at least 1.")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise MessageValidationError(
            f"'page_size' must be between 1 and {MAX_PAGE_SIZE}."
        )
    return page, page_size


def format_chat_date_label(entry_local_date: date, *, today: date) -> str:
    """Format Flutter ChatMessage date_label ('Today' or 'D/M/YYYY', e.g. '8/10/2018')."""
    if entry_local_date == today:
        return "Today"
    return f"{entry_local_date.day}/{entry_local_date.month}/{entry_local_date.year}"


def build_message_preview(text: str, max_length: int = PREVIEW_MAX_LENGTH) -> str:
    single_line = " ".join((text or "").split())
    if len(single_line) <= max_length:
        return single_line
    return single_line[: max_length - 3] + "..."
