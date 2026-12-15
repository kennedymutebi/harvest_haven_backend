"""Pure-Python domain rules for roles, approvals, OTPs, activation, and audits.

Zero Django or DRF imports. Tested with plain `python -m unittest`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import hmac
import secrets
import string
from typing import Optional, Sequence, Tuple

from .entities import (
    MemberProfileRecord,
    OtpValidationResult,
    Role,
    RoleAuditReport,
    UserAuthRecord,
)

OTP_DEFAULT_LENGTH = 6
OTP_DEFAULT_MAX_ATTEMPTS = 5
ADMIN_ACTIVATION_CODE_EXPIRY_HOURS = 24
ADMIN_RESET_CODE_EXPIRY_HOURS = 2
ADMIN_MAX_CODES_PER_MEMBER_PER_DAY = 10
ACTIVATION_MAX_FAILURES_24H = 10
MIN_PASSWORD_LENGTH = 8
_OTP_HASH_ALGORITHM = "pbkdf2_sha256"
_OTP_HASH_ITERATIONS = 60000

ALLOWED_AVATAR_IDS = frozenset(
    {
        "preset_green",
        "preset_teal",
        "preset_lavender",
        "preset_amber",
    }
)
ALLOWED_LANGUAGES = frozenset({"English", "Luganda"})


def can_access_admin(user: UserAuthRecord) -> bool:
    """Return True if the authenticated user is allowed on SACCO admin endpoints."""
    if not user.is_active:
        return False
    return user.role == Role.ADMIN or user.is_staff or user.is_superuser


def can_access_member(user: UserAuthRecord) -> bool:
    """Return True if the authenticated user is allowed on member mobile endpoints."""
    return user.is_active and user.role == Role.MEMBER and user.has_member_profile


def can_admin_login(user: UserAuthRecord) -> bool:
    """Return True if a user is allowed to authenticate via the admin web login."""
    return (
        user.is_active
        and user.is_admin_approved
        and user.has_usable_password
        and (user.role == Role.ADMIN or user.is_staff or user.is_superuser)
    )


def can_approve_users(actor: UserAuthRecord) -> bool:
    """Only active staff/superuser admins may approve or reject registrations."""
    return actor.is_active and (actor.is_staff or actor.is_superuser)


def is_activation_locked(profile: MemberProfileRecord) -> bool:
    """True when too many failed activation attempts locked self-activation."""
    return profile.activation_locked_at is not None


def can_activate_member(
    user: UserAuthRecord,
    profile: MemberProfileRecord,
    *,
    allow_if_locked: bool = False,
) -> bool:
    """Return True if an admin-created member is eligible for mobile activation."""
    if user.role != Role.MEMBER:
        return False
    if not profile.is_active_member:
        return False
    if user.is_active or user.has_usable_password or profile.mobile_activated_at is not None:
        return False
    if not allow_if_locked and is_activation_locked(profile):
        return False
    return True


def can_member_login(user: UserAuthRecord, profile: MemberProfileRecord) -> bool:
    """Return True if an activated member may log in or refresh mobile tokens."""
    return (
        user.role == Role.MEMBER
        and user.is_active
        and user.has_usable_password
        and profile.is_active_member
    )


def evaluate_activation_failure(
    *,
    failed_attempts: int,
    window_start: Optional[datetime],
    now: datetime,
    max_failures: int = ACTIVATION_MAX_FAILURES_24H,
) -> Tuple[int, datetime, Optional[datetime]]:
    """Compute updated (failed_attempts, window_start, locked_at) over a 24h window."""
    if window_start is None or (now - window_start) >= timedelta(hours=24):
        new_attempts = 1
        new_window_start = now
    else:
        new_attempts = failed_attempts + 1
        new_window_start = window_start

    locked_at = now if new_attempts >= max_failures else None
    return new_attempts, new_window_start, locked_at


def validate_profile_update(
    *,
    avatar_id: Optional[str] = None,
    language: Optional[str] = None,
) -> None:
    """Validate member profile preference updates against strict allow-lists."""
    if avatar_id is not None and avatar_id not in ALLOWED_AVATAR_IDS:
        raise ValueError("Invalid avatar_id preset.")
    if language is not None and language not in ALLOWED_LANGUAGES:
        raise ValueError("Unsupported language selection.")


def decide_backfill_role(
    *,
    is_staff: bool,
    is_superuser: bool,
    has_pending_approval: bool,
) -> Role:
    """Conservative Stage-0 role backfill rule."""
    if is_staff or is_superuser or has_pending_approval:
        return Role.ADMIN
    return Role.MEMBER


def generate_otp_code(length: int = OTP_DEFAULT_LENGTH) -> str:
    """Cryptographically secure numeric OTP using the `secrets` module."""
    if length < 4:
        raise ValueError("OTP length must be at least 4 digits.")
    return "".join(secrets.choice(string.digits) for _ in range(length))


def generate_approval_token(num_bytes: int = 32) -> str:
    """Cryptographically secure URL-safe approval token."""
    if num_bytes < 16:
        raise ValueError("Approval token must use at least 16 random bytes.")
    return secrets.token_urlsafe(num_bytes)


def hash_otp_code(raw_code: str, *, salt: Optional[str] = None) -> str:
    """Hash a numeric OTP code using salted PBKDF2-SHA256 (stdlib only)."""
    cleaned = (raw_code or "").strip()
    if not cleaned:
        raise ValueError("OTP code cannot be empty.")
    salt_hex = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        cleaned.encode("utf-8"),
        salt_hex.encode("utf-8"),
        _OTP_HASH_ITERATIONS,
    ).hex()
    return f"{_OTP_HASH_ALGORITHM}${_OTP_HASH_ITERATIONS}${salt_hex}${digest}"


def verify_otp_code(stored_value: str, provided_code: str) -> bool:
    """Verify a submitted code against a hashed (or legacy plain) stored OTP."""
    stored = (stored_value or "").strip()
    provided = (provided_code or "").strip()
    if not stored or not provided:
        return False
    if stored.startswith(f"{_OTP_HASH_ALGORITHM}$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        _, iter_str, salt_hex, expected_hex = parts
        try:
            iterations = int(iter_str)
        except ValueError:
            return False
        computed_hex = hashlib.pbkdf2_hmac(
            "sha256",
            provided.encode("utf-8"),
            salt_hex.encode("utf-8"),
            iterations,
        ).hex()
        return hmac.compare_digest(expected_hex, computed_hex)
    return secrets.compare_digest(stored, provided)


def validate_otp_attempt(
    *,
    expected_code: str,
    provided_code: str,
    is_used: bool,
    is_expired: bool,
    attempts: int,
    max_attempts: int = OTP_DEFAULT_MAX_ATTEMPTS,
) -> OtpValidationResult:
    """Pure validation rule for an OTP verification attempt (supports hashed codes)."""
    if is_used:
        return OtpValidationResult(is_valid=False, reason="otp_already_used")
    if is_expired:
        return OtpValidationResult(is_valid=False, reason="otp_expired")
    if attempts >= max_attempts:
        return OtpValidationResult(is_valid=False, reason="max_attempts_exceeded")
    if not verify_otp_code(expected_code, provided_code):
        return OtpValidationResult(is_valid=False, reason="otp_mismatch")
    return OtpValidationResult(is_valid=True, reason=None)


def evaluate_role_audit(users: Sequence[UserAuthRecord]) -> RoleAuditReport:
    """Audit user records for role consistency and un-activated member safety."""
    admins = [u for u in users if u.role == Role.ADMIN]
    members = [u for u in users if u.role == Role.MEMBER]
    unactivated_members = [u for u in members if u.mobile_activated_at is None]

    admin_without_staff = tuple(
        u for u in admins if not u.is_staff and not u.is_superuser
    )
    member_with_email = tuple(
        u for u in members if u.email is not None and u.email.strip() != ""
    )
    member_with_usable_password = tuple(
        u for u in unactivated_members if u.has_usable_password
    )
    member_active_without_activation = tuple(
        u for u in unactivated_members if u.is_active
    )
    staff_without_admin_role = tuple(
        u for u in users if (u.is_staff or u.is_superuser) and u.role != Role.ADMIN
    )
    blank_email_users = tuple(
        u for u in users if u.email is not None and u.email.strip() == ""
    )

    return RoleAuditReport(
        total_users=len(users),
        admin_count=len(admins),
        member_count=len(members),
        admin_without_staff=admin_without_staff,
        member_with_email=member_with_email,
        member_with_usable_password=member_with_usable_password,
        member_active_without_activation=member_active_without_activation,
        staff_without_admin_role=staff_without_admin_role,
        blank_email_users=blank_email_users,
    )
