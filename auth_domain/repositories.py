"""Repository and service interfaces (ports) for auth_domain use cases."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, Sequence, Tuple

from .entities import (
    ApprovalAction,
    ApprovalRecord,
    AuthTokenPair,
    MemberProfileRecord,
    OpenResetRequestRecord,
    OtpPurpose,
    OtpTokenRecord,
    ResetTokenChannel,
    ResetTokenRecord,
    UserAuthRecord,
)


class UserAuditRepository(Protocol):
    """Read-only port for loading user auth records during role audits."""

    def list_all_users(self) -> Sequence[UserAuthRecord]:
        ...


class ApprovalRepository(Protocol):
    """Port for reading and updating pending admin registration approvals."""

    def get_pending_by_token(self, token: str) -> Optional[ApprovalRecord]:
        ...

    def apply_decision(
        self,
        *,
        approval_id: int,
        action: ApprovalAction,
        reviewed_by: str,
        rejection_reason: Optional[str] = None,
    ) -> None:
        ...


class TokenBlacklistRepository(Protocol):
    """Port for blacklisting a refresh token on logout."""

    def blacklist_refresh_token(self, raw_token: str) -> None:
        ...


class MemberAuthRepository(Protocol):
    """Port for reading and mutating member auth & profile state."""

    def get_by_username(
        self, username: str
    ) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        ...

    def get_by_membership_id(
        self, membership_id: str
    ) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        ...

    def get_by_user_id(
        self, user_id: int
    ) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        ...

    def get_by_member_profile_id(
        self, member_profile_id: int
    ) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        ...

    def verify_password(self, user_id: int, raw_password: str) -> bool:
        ...

    def validate_new_password(self, user_id: int, raw_password: str) -> None:
        ...

    def activate_member(
        self, user_id: int, raw_password: str, activated_at: datetime
    ) -> Tuple[UserAuthRecord, MemberProfileRecord]:
        ...

    def record_activation_failure(
        self,
        user_id: int,
        *,
        failed_attempts: int,
        window_start: datetime,
        locked_at: Optional[datetime],
    ) -> None:
        ...

    def clear_activation_lockout(self, user_id: int) -> None:
        ...

    def set_password(self, user_id: int, raw_password: str) -> None:
        ...

    def update_profile_preferences(
        self,
        user_id: int,
        *,
        avatar_id: Optional[str] = None,
        language: Optional[str] = None,
    ) -> MemberProfileRecord:
        ...


class OtpResetRepository(Protocol):
    """Port for OTP tokens and password-reset tokens."""

    def invalidate_active_otps(self, user_id: int, purpose: OtpPurpose) -> None:
        ...

    def create_otp(
        self,
        user_id: int,
        *,
        code: str,
        purpose: OtpPurpose,
        otp_type: str,
        max_attempts: int,
        expires_at: datetime,
    ) -> OtpTokenRecord:
        ...

    def get_latest_active_otp(
        self, user_id: int, purpose: OtpPurpose
    ) -> Optional[OtpTokenRecord]:
        ...

    def increment_otp_attempts(self, otp_id: int) -> int:
        ...

    def mark_otp_used(self, otp_id: int) -> None:
        ...

    def invalidate_active_reset_tokens(
        self, user_id: int, channel: ResetTokenChannel
    ) -> None:
        ...

    def create_reset_token(
        self, user_id: int, *, channel: ResetTokenChannel
    ) -> ResetTokenRecord:
        ...

    def get_reset_token(self, raw_token: str) -> Optional[ResetTokenRecord]:
        ...

    def mark_reset_token_used(self, token_id: int) -> None:
        ...

    def count_admin_codes_issued_since(
        self, member_profile_id: int, *, since: datetime
    ) -> int:
        ...

    def record_admin_code_audit(
        self,
        *,
        member_profile_id: int,
        purpose: OtpPurpose,
        issued_by_user_id: int,
        issued_at: datetime,
        expires_at: datetime,
    ) -> None:
        ...

    def record_open_reset_request(
        self, *, member_profile_id: int, requested_at: datetime
    ) -> None:
        ...

    def close_open_reset_requests(
        self,
        *,
        member_profile_id: int,
        closed_by_user_id: int,
        closed_at: datetime,
    ) -> int:
        ...

    def list_open_reset_requests(self) -> Sequence[OpenResetRequestRecord]:
        ...


class JwtTokenIssuerPort(Protocol):
    """Port for issuing and revoking JWT token pairs."""

    def issue_for_user(self, user_id: int) -> AuthTokenPair:
        ...

    def revoke_all_for_user(self, user_id: int) -> None:
        ...


class LoginFailureThrottlePort(Protocol):
    """Port for tracking failed logins per (username, ip_address)."""

    def is_blocked(self, *, username: str, ip_address: str) -> bool:
        ...

    def record_failure(self, *, username: str, ip_address: str) -> int:
        ...

    def clear_failures(self, *, username: str, ip_address: str) -> None:
        ...
