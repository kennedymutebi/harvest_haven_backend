"""Pure-Python application use cases behind repository interfaces.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .entities import (
    AdminIssuedActivationCode,
    AdminIssuedResetCode,
    ApprovalAction,
    ApprovalResult,
    ApprovalStatus,
    MemberProfileRecord,
    MobileAuthResult,
    OpenResetRequestRecord,
    OtpPurpose,
    ResetTokenChannel,
    Role,
    RoleAuditReport,
    UserAuthRecord,
)
from .policies import (
    ADMIN_ACTIVATION_CODE_EXPIRY_HOURS,
    ADMIN_MAX_CODES_PER_MEMBER_PER_DAY,
    ADMIN_RESET_CODE_EXPIRY_HOURS,
    OTP_DEFAULT_LENGTH,
    OTP_DEFAULT_MAX_ATTEMPTS,
    can_access_admin,
    can_activate_member,
    can_approve_users,
    can_member_login,
    evaluate_activation_failure,
    evaluate_role_audit,
    generate_otp_code,
    hash_otp_code,
    validate_otp_attempt,
    validate_profile_update,
)
from .repositories import (
    ApprovalRepository,
    JwtTokenIssuerPort,
    LoginFailureThrottlePort,
    MemberAuthRepository,
    OtpResetRepository,
    TokenBlacklistRepository,
    UserAuditRepository,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DomainError(Exception):
    """Base error raised by auth_domain use cases."""


class PermissionDeniedError(DomainError):
    """Raised when an actor lacks permission for a domain action."""


class ApprovalNotFoundError(DomainError):
    """Raised when a pending approval token does not exist or was already processed."""


class InvalidApprovalActionError(DomainError):
    """Raised when an unknown approval action string is provided."""


class InvalidRefreshTokenError(DomainError):
    """Raised when a refresh token cannot be parsed or blacklisted."""


class InvalidCredentialsError(DomainError):
    """Raised when login or current-password verification fails."""


class RateLimitExceededError(DomainError):
    """Raised when a per-(username, IP) or admin code issuance rate limit is exceeded."""


class ActivationError(DomainError):
    """Raised when member activation details, code, or eligibility are invalid."""


class WeakPasswordError(DomainError):
    """Raised when a new password fails password strength validation."""


class InvalidResetTokenError(DomainError):
    """Raised when a reset token is invalid, expired, used, or wrong channel/role."""


class InvalidOtpError(DomainError):
    """Raised when an OTP verification fails (wrong, expired, used, or locked)."""


class InvalidProfileUpdateError(DomainError):
    """Raised when profile preferences contain disallowed values."""


class MemberNotFoundError(DomainError):
    """Raised when a member record cannot be found."""


# ============================================================================
# Stage 0 Use Cases
# ============================================================================

class AuditUserRolesUseCase:
    """Read-only audit of all user roles and un-activated member invariants."""

    def __init__(self, repository: UserAuditRepository):
        self._repository = repository

    def execute(self) -> RoleAuditReport:
        users = self._repository.list_all_users()
        return evaluate_role_audit(users)


class ProcessApprovalUseCase:
    """Approve or reject a PendingApproval record as an authorized staff admin."""

    DEFAULT_REJECTION_REASON = "Your registration did not meet our requirements."

    def __init__(self, repository: ApprovalRepository):
        self._repository = repository

    def execute(
        self,
        *,
        actor: UserAuthRecord,
        token: str,
        action: str,
        reason: Optional[str] = None,
    ) -> ApprovalResult:
        if not can_approve_users(actor):
            raise PermissionDeniedError("Only staff administrators may process approvals.")

        normalized_action = (action or "").strip().lower()
        try:
            parsed_action = ApprovalAction(normalized_action)
        except ValueError as exc:
            raise InvalidApprovalActionError(
                'Invalid action. Use "approve" or "reject".'
            ) from exc

        record = self._repository.get_pending_by_token(token)
        if record is None or record.status != ApprovalStatus.PENDING:
            raise ApprovalNotFoundError("Invalid or already processed approval token.")

        reviewer = actor.email or actor.username
        rejection_reason: Optional[str] = None
        if parsed_action == ApprovalAction.REJECT:
            rejection_reason = (reason or "").strip() or self.DEFAULT_REJECTION_REASON
            new_status = ApprovalStatus.REJECTED
        else:
            new_status = ApprovalStatus.APPROVED

        self._repository.apply_decision(
            approval_id=record.approval_id,
            action=parsed_action,
            reviewed_by=reviewer,
            rejection_reason=rejection_reason,
        )

        return ApprovalResult(
            approval_id=record.approval_id,
            user_id=record.user_id,
            user_full_name=record.user_full_name,
            new_status=new_status,
            reviewed_by=reviewer,
            rejection_reason=rejection_reason,
        )


class LogoutUserUseCase:
    """Blacklist a refresh token (if supplied) when logging a user out."""

    def __init__(self, blacklist_repository: TokenBlacklistRepository):
        self._blacklist_repository = blacklist_repository

    def execute(self, refresh_token: Optional[str]) -> bool:
        """Returns True if a refresh token was blacklisted, False if none supplied."""
        if not refresh_token or not str(refresh_token).strip():
            return False
        self._blacklist_repository.blacklist_refresh_token(str(refresh_token).strip())
        return True


# ============================================================================
# Stage 1 Use Cases — Mobile Member Auth & Profile (Admin-Issued Hashed Codes)
# ============================================================================

class IssueAdminActivationCodeUseCase:
    """Admin-issued 6-digit hashed activation code (max 10 codes/member/day)."""

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        clock: Callable[[], datetime] = _utc_now,
        max_codes_per_day: int = ADMIN_MAX_CODES_PER_MEMBER_PER_DAY,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._clock = clock
        self._max_codes_per_day = max_codes_per_day

    def execute(
        self,
        *,
        actor: UserAuthRecord,
        member_profile_id: int,
    ) -> AdminIssuedActivationCode:
        if not can_access_admin(actor):
            raise PermissionDeniedError("Administrator access is required.")

        found = self._member_repo.get_by_member_profile_id(member_profile_id)
        if found is None:
            raise MemberNotFoundError("Member not found.")
        user, profile = found
        if not can_activate_member(user, profile, allow_if_locked=True):
            raise ActivationError("Member is not eligible for activation.")

        now = self._clock()
        issued_today = self._otp_repo.count_admin_codes_issued_since(
            profile.member_profile_id, since=now - timedelta(hours=24)
        )
        if issued_today >= self._max_codes_per_day:
            raise RateLimitExceededError(
                f"Daily limit reached: at most {self._max_codes_per_day} codes "
                "may be issued for this member within 24 hours."
            )

        self._member_repo.clear_activation_lockout(user.user_id)
        self._otp_repo.invalidate_active_otps(user.user_id, OtpPurpose.ACTIVATION)

        code = generate_otp_code(OTP_DEFAULT_LENGTH)
        hashed = hash_otp_code(code)
        expires_at = now + timedelta(hours=ADMIN_ACTIVATION_CODE_EXPIRY_HOURS)
        self._otp_repo.create_otp(
            user.user_id,
            code=hashed,
            purpose=OtpPurpose.ACTIVATION,
            otp_type="admin_issued",
            max_attempts=OTP_DEFAULT_MAX_ATTEMPTS,
            expires_at=expires_at,
        )
        self._otp_repo.record_admin_code_audit(
            member_profile_id=profile.member_profile_id,
            purpose=OtpPurpose.ACTIVATION,
            issued_by_user_id=actor.user_id,
            issued_at=now,
            expires_at=expires_at,
        )
        return AdminIssuedActivationCode(
            membership_id=profile.membership_id,
            code=code,
            expires_at=expires_at,
        )


class IssueAdminResetCodeUseCase:
    """Admin-issued 6-digit hashed reset code for an activated member (default 2h expiry)."""

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        clock: Callable[[], datetime] = _utc_now,
        expiry_hours: int = ADMIN_RESET_CODE_EXPIRY_HOURS,
        max_codes_per_day: int = ADMIN_MAX_CODES_PER_MEMBER_PER_DAY,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._clock = clock
        self._expiry_hours = expiry_hours
        self._max_codes_per_day = max_codes_per_day

    def execute(
        self,
        *,
        actor: UserAuthRecord,
        member_profile_id: int,
    ) -> AdminIssuedResetCode:
        if not can_access_admin(actor):
            raise PermissionDeniedError("Administrator access is required.")

        found = self._member_repo.get_by_member_profile_id(member_profile_id)
        if found is None:
            raise MemberNotFoundError("Member not found.")
        user, profile = found
        if not can_member_login(user, profile):
            raise ActivationError(
                "Reset codes can only be issued for active, activated members."
            )

        now = self._clock()
        issued_today = self._otp_repo.count_admin_codes_issued_since(
            profile.member_profile_id, since=now - timedelta(hours=24)
        )
        if issued_today >= self._max_codes_per_day:
            raise RateLimitExceededError(
                f"Daily limit reached: at most {self._max_codes_per_day} codes "
                "may be issued for this member within 24 hours."
            )

        self._otp_repo.invalidate_active_otps(user.user_id, OtpPurpose.PASSWORD_RESET)

        code = generate_otp_code(OTP_DEFAULT_LENGTH)
        hashed = hash_otp_code(code)
        expires_at = now + timedelta(hours=self._expiry_hours)
        self._otp_repo.create_otp(
            user.user_id,
            code=hashed,
            purpose=OtpPurpose.PASSWORD_RESET,
            otp_type="admin_issued",
            max_attempts=OTP_DEFAULT_MAX_ATTEMPTS,
            expires_at=expires_at,
        )
        self._otp_repo.record_admin_code_audit(
            member_profile_id=profile.member_profile_id,
            purpose=OtpPurpose.PASSWORD_RESET,
            issued_by_user_id=actor.user_id,
            issued_at=now,
            expires_at=expires_at,
        )
        self._otp_repo.close_open_reset_requests(
            member_profile_id=profile.member_profile_id,
            closed_by_user_id=actor.user_id,
            closed_at=now,
        )
        return AdminIssuedResetCode(
            membership_id=profile.membership_id,
            code=code,
            expires_at=expires_at,
        )


class RequestPasswordResetUseCase:
    """Record at most one open reset request for an activated member (NO SMS, no enumeration)."""

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._clock = clock

    def execute(self, *, user_id: str) -> None:
        normalized_id = (user_id or "").strip().upper()
        if not normalized_id:
            return

        found = self._member_repo.get_by_membership_id(normalized_id)
        if found is None:
            return
        user, profile = found
        if not can_member_login(user, profile):
            return

        self._otp_repo.record_open_reset_request(
            member_profile_id=profile.member_profile_id,
            requested_at=self._clock(),
        )


class ListOpenResetRequestsUseCase:
    """List open member password-reset requests for SACCO admins."""

    def __init__(self, otp_repo: OtpResetRepository):
        self._otp_repo = otp_repo

    def execute(self, *, actor: UserAuthRecord) -> tuple[OpenResetRequestRecord, ...]:
        if not can_access_admin(actor):
            raise PermissionDeniedError("Administrator access is required.")
        return tuple(self._otp_repo.list_open_reset_requests())


class ActivateMemberUseCase:
    """Step 2 of member activation: verify 6-digit code + set password atomically."""

    GENERIC_ERROR = "Invalid activation details or expired code."

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        token_issuer: JwtTokenIssuerPort,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._token_issuer = token_issuer
        self._clock = clock

    def execute(
        self,
        *,
        user_id: str,
        username: str,
        code: str,
        password: str,
    ) -> MobileAuthResult:
        normalized_id = (user_id or "").strip().upper()
        normalized_username = (username or "").strip().lower()
        found = self._member_repo.get_by_membership_id(normalized_id)
        if found is None:
            raise ActivationError(self.GENERIC_ERROR)

        user, profile = found
        if user.username.strip().lower() != normalized_username:
            raise ActivationError(self.GENERIC_ERROR)

        if not can_activate_member(user, profile):
            raise ActivationError(self.GENERIC_ERROR)

        otp = self._otp_repo.get_latest_active_otp(user.user_id, OtpPurpose.ACTIVATION)
        if otp is None:
            self._record_failure(user.user_id, profile)
            raise ActivationError(self.GENERIC_ERROR)

        check = validate_otp_attempt(
            expected_code=otp.code,
            provided_code=code,
            is_used=otp.is_used,
            is_expired=otp.is_expired or self._clock() >= otp.expires_at,
            attempts=otp.attempts,
            max_attempts=otp.max_attempts,
        )
        if not check.is_valid:
            if check.reason == "otp_mismatch":
                self._otp_repo.increment_otp_attempts(otp.otp_id)
            self._record_failure(user.user_id, profile)
            raise ActivationError(self.GENERIC_ERROR)

        self._member_repo.validate_new_password(user.user_id, password)

        self._otp_repo.mark_otp_used(otp.otp_id)
        _, activated_profile = self._member_repo.activate_member(
            user.user_id, password, self._clock()
        )
        tokens = self._token_issuer.issue_for_user(user.user_id)
        return MobileAuthResult(user=activated_profile, tokens=tokens)

    def _record_failure(self, user_id: int, profile: MemberProfileRecord) -> None:
        attempts, window_start, locked_at = evaluate_activation_failure(
            failed_attempts=profile.activation_failed_attempts,
            window_start=profile.activation_failed_window_start,
            now=self._clock(),
        )
        self._member_repo.record_activation_failure(
            user_id,
            failed_attempts=attempts,
            window_start=window_start,
            locked_at=locked_at,
        )


class MemberLoginUseCase:
    """Authenticate an activated SACCO member, tracking failures per (username, IP)."""

    GENERIC_ERROR = "Invalid username or password."

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        token_issuer: JwtTokenIssuerPort,
        login_throttle: LoginFailureThrottlePort,
    ):
        self._member_repo = member_repo
        self._token_issuer = token_issuer
        self._login_throttle = login_throttle

    def execute(
        self,
        *,
        username: str,
        password: str,
        ip_address: str,
    ) -> MobileAuthResult:
        normalized_username = (username or "").strip()
        if self._login_throttle.is_blocked(
            username=normalized_username, ip_address=ip_address
        ):
            raise RateLimitExceededError(
                "Too many failed login attempts. Please try again later."
            )

        found = self._member_repo.get_by_username(normalized_username)
        if found is None:
            self._login_throttle.record_failure(
                username=normalized_username, ip_address=ip_address
            )
            raise InvalidCredentialsError(self.GENERIC_ERROR)

        user, profile = found
        if not can_member_login(user, profile):
            self._login_throttle.record_failure(
                username=normalized_username, ip_address=ip_address
            )
            raise InvalidCredentialsError(self.GENERIC_ERROR)

        if not self._member_repo.verify_password(user.user_id, password):
            self._login_throttle.record_failure(
                username=normalized_username, ip_address=ip_address
            )
            raise InvalidCredentialsError(self.GENERIC_ERROR)

        self._login_throttle.clear_failures(
            username=normalized_username, ip_address=ip_address
        )
        tokens = self._token_issuer.issue_for_user(user.user_id)
        return MobileAuthResult(user=profile, tokens=tokens)


class VerifyResetOtpUseCase:
    """Step 2 of mobile password reset: verify 6-digit SMS OTP -> mobile reset_token."""

    GENERIC_ERROR = "Invalid or expired verification code."

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._clock = clock

    def execute(self, *, user_id: str, code: str) -> str:
        normalized_id = (user_id or "").strip().upper()
        found = self._member_repo.get_by_membership_id(normalized_id)
        if found is None:
            raise InvalidOtpError(self.GENERIC_ERROR)

        user, profile = found
        if not can_member_login(user, profile):
            raise InvalidOtpError(self.GENERIC_ERROR)

        otp = self._otp_repo.get_latest_active_otp(
            user.user_id, OtpPurpose.PASSWORD_RESET
        )
        if otp is None:
            raise InvalidOtpError(self.GENERIC_ERROR)

        check = validate_otp_attempt(
            expected_code=otp.code,
            provided_code=code,
            is_used=otp.is_used,
            is_expired=otp.is_expired or self._clock() >= otp.expires_at,
            attempts=otp.attempts,
            max_attempts=otp.max_attempts,
        )
        if not check.is_valid:
            if check.reason == "otp_mismatch":
                self._otp_repo.increment_otp_attempts(otp.otp_id)
            raise InvalidOtpError(self.GENERIC_ERROR)

        self._otp_repo.mark_otp_used(otp.otp_id)
        self._otp_repo.invalidate_active_reset_tokens(
            user.user_id, ResetTokenChannel.MOBILE_SMS
        )
        reset_record = self._otp_repo.create_reset_token(
            user.user_id, channel=ResetTokenChannel.MOBILE_SMS
        )
        return reset_record.token


class ConfirmPasswordResetUseCase:
    """Step 3 of mobile password reset: strictly requires mobile_sms token + role='member'."""

    GENERIC_ERROR = "Invalid or expired reset token."

    def __init__(
        self,
        member_repo: MemberAuthRepository,
        otp_repo: OtpResetRepository,
        token_issuer: JwtTokenIssuerPort,
    ):
        self._member_repo = member_repo
        self._otp_repo = otp_repo
        self._token_issuer = token_issuer

    def execute(self, *, reset_token: str, new_password: str) -> None:
        record = self._otp_repo.get_reset_token((reset_token or "").strip())
        if record is None or record.is_used or record.is_expired:
            raise InvalidResetTokenError(self.GENERIC_ERROR)
        if record.channel != ResetTokenChannel.MOBILE_SMS:
            raise InvalidResetTokenError(self.GENERIC_ERROR)

        found = self._member_repo.get_by_user_id(record.user_id)
        if found is None:
            raise InvalidResetTokenError(self.GENERIC_ERROR)

        user, profile = found
        if user.role != Role.MEMBER or not can_member_login(user, profile):
            raise InvalidResetTokenError(self.GENERIC_ERROR)

        self._member_repo.validate_new_password(user.user_id, new_password)
        self._member_repo.set_password(user.user_id, new_password)
        self._otp_repo.mark_reset_token_used(record.token_id)
        self._token_issuer.revoke_all_for_user(user.user_id)


class ChangeMemberPasswordUseCase:
    """In-app password change for an authenticated member."""

    def __init__(self, member_repo: MemberAuthRepository):
        self._member_repo = member_repo

    def execute(
        self,
        *,
        user_id: int,
        current_password: str,
        new_password: str,
    ) -> None:
        found = self._member_repo.get_by_user_id(user_id)
        if found is None:
            raise MemberNotFoundError("Member not found.")
        user, profile = found
        if not can_member_login(user, profile):
            raise InvalidCredentialsError("Account is not active.")
        if not self._member_repo.verify_password(user_id, current_password):
            raise InvalidCredentialsError("Current password is incorrect.")
        if current_password == new_password:
            raise WeakPasswordError("New password must be different from your current password.")
        self._member_repo.validate_new_password(user_id, new_password)
        self._member_repo.set_password(user_id, new_password)


class GetMemberProfileUseCase:
    """Retrieve authenticated member's mobile profile."""

    def __init__(self, member_repo: MemberAuthRepository):
        self._member_repo = member_repo

    def execute(self, *, user_id: int) -> MemberProfileRecord:
        found = self._member_repo.get_by_user_id(user_id)
        if found is None:
            raise MemberNotFoundError("Member profile not found.")
        return found[1]


class UpdateMemberProfileUseCase:
    """Update authenticated member's avatar_id and/or language preferences."""

    def __init__(self, member_repo: MemberAuthRepository):
        self._member_repo = member_repo

    def execute(
        self,
        *,
        user_id: int,
        avatar_id: Optional[str] = None,
        language: Optional[str] = None,
    ) -> MemberProfileRecord:
        try:
            validate_profile_update(avatar_id=avatar_id, language=language)
        except ValueError as exc:
            raise InvalidProfileUpdateError(str(exc)) from exc

        found = self._member_repo.get_by_user_id(user_id)
        if found is None:
            raise MemberNotFoundError("Member profile not found.")
        return self._member_repo.update_profile_preferences(
            user_id, avatar_id=avatar_id, language=language
        )
