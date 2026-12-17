"""Pure-Python validation, plain-text rules, and message builders for notifications.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Iterable, Optional, Tuple

from .entities import NotificationCategory

TITLE_MAX_LENGTH = 120
BODY_MAX_LENGTH = 500
MAX_MEMBER_IDS_PER_SEND = 1000
MAX_PAGE_SIZE = 100

# Strip ASCII control characters (keeping \n and \t) without mutating printable text.
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class NotificationDomainError(Exception):
    """Base domain error for notifications."""


class ValidationDomainError(NotificationDomainError):
    """Raised when notification payload or query input violates domain rules."""


class InvalidRecipientsError(ValidationDomainError):
    """Raised when requested recipient IDs include unknown or inactive members."""

    def __init__(self, message: str, *, invalid_ids: Tuple[int, ...] = ()):
        super().__init__(message)
        self.invalid_ids = invalid_ids


class NotificationNotFoundError(NotificationDomainError):
    """Raised when a notification does not exist or belongs to another member."""


def validate_plain_text(value: object, *, field_name: str, max_length: int) -> str:
    """Validate plain text stored verbatim (strips control chars only; no HTML escaping)."""
    if not isinstance(value, str):
        raise ValidationDomainError(f"'{field_name}' must be a plain text string.")
    cleaned = _CONTROL_CHAR_RE.sub("", value).strip()
    if not cleaned:
        raise ValidationDomainError(f"'{field_name}' cannot be empty.")
    if len(cleaned) > max_length:
        raise ValidationDomainError(
            f"'{field_name}' must be at most {max_length} characters."
        )
    return cleaned


def validate_admin_send_input(
    *,
    title: object,
    body: object,
    member_ids: Optional[Iterable[object]],
    send_all: object,
    confirm: object,
) -> Tuple[str, str, Optional[Tuple[int, ...]], bool]:
    """Validate admin notification dispatch input and return normalized tuple."""
    clean_title = validate_plain_text(
        title, field_name="title", max_length=TITLE_MAX_LENGTH
    )
    clean_body = validate_plain_text(
        body, field_name="body", max_length=BODY_MAX_LENGTH
    )

    if send_all is not None and not isinstance(send_all, bool):
        raise ValidationDomainError("'all' must be a boolean.")
    is_broadcast = bool(send_all)

    has_member_ids = member_ids is not None
    if is_broadcast and has_member_ids:
        raise ValidationDomainError(
            "Provide either 'member_ids' or 'all: true', not both."
        )
    if not is_broadcast and not has_member_ids:
        raise ValidationDomainError(
            "Provide either a non-empty 'member_ids' list or 'all: true'."
        )

    if is_broadcast:
        if confirm is not True:
            raise ValidationDomainError(
                "Broadcast to all active members requires 'confirm: true'."
            )
        return clean_title, clean_body, None, True

    if not isinstance(member_ids, (list, tuple)):
        raise ValidationDomainError("'member_ids' must be a list of member IDs.")
    if len(member_ids) == 0:
        raise ValidationDomainError("'member_ids' cannot be empty.")
    if len(member_ids) > MAX_MEMBER_IDS_PER_SEND:
        raise ValidationDomainError(
            f"'member_ids' cannot exceed {MAX_MEMBER_IDS_PER_SEND} recipients per request."
        )

    deduped = []
    seen = set()
    for raw_id in member_ids:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            raise ValidationDomainError(
                "'member_ids' must contain positive integer member IDs only."
            )
        if raw_id not in seen:
            seen.add(raw_id)
            deduped.append(raw_id)

    return clean_title, clean_body, tuple(deduped), False


def validate_pagination(*, page: int, page_size: int) -> Tuple[int, int]:
    if page < 1:
        raise ValidationDomainError("'page' must be at least 1.")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise ValidationDomainError(
            f"'page_size' must be between 1 and {MAX_PAGE_SIZE}."
        )
    return page, page_size


def format_notification_date_label(entry_local_date: date, *, today: date) -> str:
    """Format notification date_label matching Flutter's 'Today' / 'DD/MM' format."""
    if entry_local_date == today:
        return "Today"
    return f"{entry_local_date.day:02d}/{entry_local_date.month:02d}"


def _format_ugx(amount: Decimal) -> str:
    whole = int(Decimal(str(amount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"UGX {whole:,}"


def build_deposit_notification_content(
    *, amount: Decimal, entry_date: date
) -> Tuple[NotificationCategory, str, str]:
    return (
        NotificationCategory.SAVING,
        "Saving Recorded",
        f"Your deposit of {_format_ugx(amount)} on {entry_date.isoformat()} has been recorded.",
    )


def build_withdrawal_notification_content(
    *, amount: Decimal, entry_date: date
) -> Tuple[NotificationCategory, str, str]:
    return (
        NotificationCategory.WITHDRAW,
        "Withdrawal Processed",
        f"A withdrawal of {_format_ugx(amount)} on {entry_date.isoformat()} has been processed.",
    )


def build_password_changed_notification_content() -> Tuple[NotificationCategory, str, str]:
    return (
        NotificationCategory.ACCOUNT,
        "Password Changed",
        "Your account password was changed successfully. Contact an admin if this was not you.",
    )


def build_admin_reply_notification_content(
    *, reply_preview: str
) -> Tuple[NotificationCategory, str, str]:
    cleaned = _CONTROL_CHAR_RE.sub("", reply_preview or "").strip()
    if len(cleaned) > 120:
        cleaned = cleaned[:117] + "..."
    body = f"Support replied: {cleaned}" if cleaned else "You have a new reply from Harvest Haven support."
    return (NotificationCategory.ALERT, "New Support Reply", body[:BODY_MAX_LENGTH])


def build_target_reached_notification_content(
    *, target_name: str, target_amount: int
) -> Tuple[NotificationCategory, str, str]:
    clean_name = _CONTROL_CHAR_RE.sub("", target_name or "").strip() or "Savings Target"
    body = f"Congratulations! You reached your {clean_name} target of UGX {int(target_amount):,}."
    return (NotificationCategory.FINANCE, "Target reached", body[:BODY_MAX_LENGTH])
