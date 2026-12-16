"""Framework-free domain entities and value objects for authentication & RBAC."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional, Tuple


class Role(str, Enum):
    ADMIN = "admin"
    MEMBER = "member"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalAction(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


class OtpPurpose(str, Enum):
    LOGIN = "login"
    PASSWORD_RESET = "password_reset"
    ACTIVATION = "activation"


class ResetTokenChannel(str, Enum):
    ADMIN_EMAIL = "admin_email"
    MOBILE_SMS = "mobile_sms"


@dataclass(frozen=True)
class UserAuthRecord:
    """Minimal framework-independent view of a User for policy & audit logic."""

    user_id: int
    username: str
    email: Optional[str]
    role: Role
    is_active: bool
    is_staff: bool
    is_superuser: bool
    is_admin_approved: bool
    has_usable_password: bool
    has_member_profile: bool = False
    membership_id: Optional[str] = None
    has_pending_approval: bool = False
    mobile_activated_at: Optional[datetime] = None


@dataclass(frozen=True)
class MemberProfileRecord:
    """Minimal framework-independent view of a MemberProfile for mobile auth."""

    user_id: int
    member_profile_id: int
    membership_id: str
    username: str
    full_name: str
    email: Optional[str]
    phone_number: Optional[str]
    is_active_member: bool
    avatar_id: str = "preset_green"
    avatar_url: Optional[str] = None
    language: str = "English"
    mobile_activated_at: Optional[datetime] = None
    activation_failed_attempts: int = 0
    activation_failed_window_start: Optional[datetime] = None
    activation_locked_at: Optional[datetime] = None


@dataclass(frozen=True)
class OtpTokenRecord:
    otp_id: int
    user_id: int
    code: str
    purpose: OtpPurpose
    otp_type: str
    is_used: bool
    is_expired: bool
    attempts: int
    max_attempts: int
    expires_at: datetime


@dataclass(frozen=True)
class ResetTokenRecord:
    token_id: int
    user_id: int
    token: str
    channel: ResetTokenChannel
    is_used: bool
    is_expired: bool


@dataclass(frozen=True)
class AuthTokenPair:
    access: str
    refresh: str


@dataclass(frozen=True)
class MobileAuthResult:
    user: MemberProfileRecord
    tokens: AuthTokenPair


@dataclass(frozen=True)
class AdminIssuedActivationCode:
    membership_id: str
    code: str
    expires_at: datetime


@dataclass(frozen=True)
class AdminIssuedResetCode:
    membership_id: str
    code: str
    expires_at: datetime


@dataclass(frozen=True)
class OpenResetRequestRecord:
    request_id: int
    member_id: int
    membership_id: str
    member_name: str
    requested_at: datetime
    username: str = ""


@dataclass(frozen=True)
class ApprovalRecord:
    """Minimal framework-independent view of a PendingApproval row."""

    approval_id: int
    user_id: int
    user_full_name: str
    token: str
    status: ApprovalStatus


@dataclass(frozen=True)
class ApprovalResult:
    """Outcome of approving or rejecting a pending user request."""

    approval_id: int
    user_id: int
    user_full_name: str
    new_status: ApprovalStatus
    reviewed_by: str
    rejection_reason: Optional[str] = None


@dataclass(frozen=True)
class OtpValidationResult:
    """Outcome of checking a submitted OTP code."""

    is_valid: bool
    reason: Optional[str] = None


@dataclass(frozen=True)
class RoleAuditReport:
    """Structured output of auditing all users' roles and activation invariants."""

    total_users: int
    admin_count: int
    member_count: int
    admin_without_staff: Tuple[UserAuthRecord, ...]
    member_with_email: Tuple[UserAuthRecord, ...]
    member_with_usable_password: Tuple[UserAuthRecord, ...]
    member_active_without_activation: Tuple[UserAuthRecord, ...]
    staff_without_admin_role: Tuple[UserAuthRecord, ...]
    blank_email_users: Tuple[UserAuthRecord, ...]

    @property
    def has_critical_issues(self) -> bool:
        """True when invariants that could lock out admins or expose un-activated
        member accounts are violated."""
        return bool(
            self.staff_without_admin_role
            or self.member_with_usable_password
            or self.member_active_without_activation
        )

    @property
    def has_manual_review_items(self) -> bool:
        """True when records require manual admin review before enforcement."""
        return bool(
            self.admin_without_staff
            or self.member_with_email
            or self.blank_email_users
        )
