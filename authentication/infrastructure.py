"""
authentication/infrastructure.py

Thin Django/DRF adapters implementing `auth_domain` repository and service ports.
No business rules live here — only ORM, cache, and JWT translation.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import logging
from typing import List, Optional, Tuple
import uuid

from django.conf import settings
from django.contrib.auth.hashers import is_password_usable
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from auth_domain.entities import (
    ApprovalAction,
    ApprovalRecord,
    ApprovalStatus,
    AuthTokenPair,
    MemberProfileRecord,
    OpenResetRequestRecord,
    OtpPurpose,
    OtpTokenRecord,
    ResetTokenChannel,
    ResetTokenRecord,
    Role,
    UserAuthRecord,
)
from auth_domain.use_cases import (
    InvalidRefreshTokenError,
    WeakPasswordError,
)
from authentication.models import (
    AdminCodeAuditLog,
    MemberProfile,
    OTPToken,
    PasswordResetRequest,
    PasswordResetToken,
    PendingApproval,
    User,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# ORM -> domain object translation
# ---------------------------------------------------------------------------

def to_user_auth_record(
    user: User,
    *,
    has_pending_approval: bool = False,
) -> UserAuthRecord:
    """Convert an ORM User instance to a pure-Python UserAuthRecord."""
    try:
        profile = user.profile
        has_profile = True
        membership_id = profile.membership_id
        mobile_activated_at = profile.mobile_activated_at
    except Exception:
        has_profile = False
        membership_id = None
        mobile_activated_at = None

    raw_role = getattr(user, 'role', Role.MEMBER.value)
    role = Role.ADMIN if raw_role == Role.ADMIN.value else Role.MEMBER

    return UserAuthRecord(
        user_id=user.pk,
        username=user.username,
        email=user.email,
        role=role,
        is_active=bool(user.is_active),
        is_staff=bool(user.is_staff),
        is_superuser=bool(user.is_superuser),
        is_admin_approved=bool(user.is_admin_approved),
        has_usable_password=is_password_usable(user.password),
        has_member_profile=has_profile,
        membership_id=membership_id,
        has_pending_approval=has_pending_approval,
        mobile_activated_at=mobile_activated_at,
    )


def to_member_profile_record(user: User, profile: MemberProfile) -> MemberProfileRecord:
    """Convert ORM User + MemberProfile into a pure-Python MemberProfileRecord."""
    avatar_url = profile.profile_picture.url if profile.profile_picture else None
    full_name = user.get_full_name().strip() or user.username
    return MemberProfileRecord(
        user_id=user.pk,
        member_profile_id=profile.pk,
        membership_id=profile.membership_id,
        username=user.username,
        full_name=full_name,
        email=user.email,
        phone_number=user.phone_number,
        is_active_member=bool(profile.is_active_member),
        avatar_id=profile.avatar_id or 'preset_green',
        avatar_url=avatar_url,
        language=profile.preferred_language or 'English',
        mobile_activated_at=profile.mobile_activated_at,
        activation_failed_attempts=int(profile.activation_failed_attempts or 0),
        activation_failed_window_start=profile.activation_failed_window_start,
        activation_locked_at=profile.activation_locked_at,
    )


# ---------------------------------------------------------------------------
# Stage 0 Adapters
# ---------------------------------------------------------------------------

class DjangoUserAuditRepository:
    """Read-only ORM adapter for AuditUserRolesUseCase."""

    def list_all_users(self) -> List[UserAuthRecord]:
        pending_user_ids = set(
            PendingApproval.objects.values_list('user_id', flat=True)
        )
        queryset = User.objects.select_related('profile').order_by('id')
        return [
            to_user_auth_record(
                user,
                has_pending_approval=(user.pk in pending_user_ids),
            )
            for user in queryset
        ]


class SimpleJwtBlacklistRepository:
    """SimpleJWT adapter for LogoutUserUseCase."""

    def blacklist_refresh_token(self, raw_token: str) -> None:
        try:
            token = RefreshToken(raw_token)
            token.blacklist()
        except TokenError as exc:
            raise InvalidRefreshTokenError("Invalid or expired refresh token.") from exc
        except Exception as exc:
            raise InvalidRefreshTokenError("Failed to blacklist refresh token.") from exc


class DjangoApprovalRepository:
    """ORM adapter for ProcessApprovalUseCase (must be called inside transaction.atomic)."""

    def get_pending_by_token(self, token: str) -> Optional[ApprovalRecord]:
        approval = (
            PendingApproval.objects.select_for_update()
            .select_related('user')
            .filter(approval_token=token, status='pending')
            .first()
        )
        if approval is None:
            return None
        return ApprovalRecord(
            approval_id=approval.pk,
            user_id=approval.user_id,
            user_full_name=approval.user.get_full_name(),
            token=approval.approval_token,
            status=ApprovalStatus(approval.status),
        )

    def apply_decision(
        self,
        *,
        approval_id: int,
        action: ApprovalAction,
        reviewed_by: str,
        rejection_reason: Optional[str] = None,
    ) -> None:
        approval = (
            PendingApproval.objects.select_for_update()
            .select_related('user')
            .get(pk=approval_id)
        )
        approval.reviewed_at = timezone.now()
        approval.reviewed_by = reviewed_by
        if action == ApprovalAction.APPROVE:
            approval.status = 'approved'
            approval.user.is_admin_approved = True
            approval.user.role = User.Role.ADMIN
            approval.user.save(update_fields=['is_admin_approved', 'role'])
        else:
            approval.status = 'rejected'
            approval.rejection_reason = rejection_reason
        approval.save()


# ---------------------------------------------------------------------------
# Stage 1 Adapters — Mobile Member Auth, OTP/Reset, JWT, SMS, Throttles
# ---------------------------------------------------------------------------

class DjangoMemberAuthRepository:
    """ORM adapter for mobile member auth & profile use cases."""

    def __init__(self, *, lock_for_update: bool = False):
        self._lock_for_update = lock_for_update

    def _profile_qs(self):
        qs = MemberProfile.objects.select_related('user')
        if self._lock_for_update:
            qs = qs.select_for_update()
        return qs

    def _pair(self, profile: Optional[MemberProfile]) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        if profile is None:
            return None
        user = profile.user
        return to_user_auth_record(user), to_member_profile_record(user, profile)

    def get_by_username(self, username: str) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        profile = self._profile_qs().filter(user__username__iexact=username.strip()).first()
        return self._pair(profile)

    def get_by_membership_id(self, membership_id: str) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        profile = self._profile_qs().filter(membership_id__iexact=membership_id.strip()).first()
        return self._pair(profile)

    def get_by_user_id(self, user_id: int) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        profile = self._profile_qs().filter(user_id=user_id).first()
        return self._pair(profile)

    def get_by_member_profile_id(self, member_profile_id: int) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        profile = self._profile_qs().filter(pk=member_profile_id).first()
        return self._pair(profile)

    def verify_password(self, user_id: int, raw_password: str) -> bool:
        user = User.objects.filter(pk=user_id).first()
        if user is None:
            return False
        return user.check_password(raw_password)

    def validate_new_password(self, user_id: int, raw_password: str) -> None:
        user = User.objects.filter(pk=user_id).first()
        try:
            validate_password(raw_password, user=user)
        except DjangoValidationError as exc:
            raise WeakPasswordError(" ".join(exc.messages)) from exc

    def activate_member(
        self, user_id: int, raw_password: str, activated_at: datetime
    ) -> Tuple[UserAuthRecord, MemberProfileRecord]:
        profile = self._profile_qs().get(user_id=user_id)
        user = profile.user
        user.set_password(raw_password)
        user.is_active = True
        user.save(update_fields=['password', 'is_active'])

        profile.mobile_activated_at = activated_at
        profile.activation_failed_attempts = 0
        profile.activation_failed_window_start = None
        profile.activation_locked_at = None
        profile.save(
            update_fields=[
                'mobile_activated_at',
                'activation_failed_attempts',
                'activation_failed_window_start',
                'activation_locked_at',
                'updated_at',
            ]
        )
        return to_user_auth_record(user), to_member_profile_record(user, profile)

    def record_activation_failure(
        self,
        user_id: int,
        *,
        failed_attempts: int,
        window_start: datetime,
        locked_at: Optional[datetime],
    ) -> None:
        MemberProfile.objects.filter(user_id=user_id).update(
            activation_failed_attempts=failed_attempts,
            activation_failed_window_start=window_start,
            activation_locked_at=locked_at,
            updated_at=timezone.now(),
        )

    def clear_activation_lockout(self, user_id: int) -> None:
        MemberProfile.objects.filter(user_id=user_id).update(
            activation_failed_attempts=0,
            activation_failed_window_start=None,
            activation_locked_at=None,
            updated_at=timezone.now(),
        )

    def set_password(self, user_id: int, raw_password: str) -> None:
        user = User.objects.get(pk=user_id)
        user.set_password(raw_password)
        user.save(update_fields=['password'])

    def update_profile_preferences(
        self,
        user_id: int,
        *,
        avatar_id: Optional[str] = None,
        language: Optional[str] = None,
    ) -> MemberProfileRecord:
        with transaction.atomic():
            profile = self._profile_qs().select_for_update().get(user_id=user_id)
            updated_fields = ['updated_at']
            old_picture_name = None
            storage = profile.profile_picture.storage
            if avatar_id is not None:
                profile.avatar_id = avatar_id
                updated_fields.append('avatar_id')
                if profile.profile_picture:
                    old_picture_name = profile.profile_picture.name
                    profile.profile_picture = None
                    updated_fields.append('profile_picture')
            if language is not None:
                profile.preferred_language = language
                updated_fields.append('preferred_language')
            profile.save(update_fields=updated_fields)

            if old_picture_name:
                def _delete_old(name=old_picture_name, store=storage):
                    try:
                        store.delete(name)
                    except Exception:
                        logger.warning("Failed to delete old profile photo %s", name)
                transaction.on_commit(_delete_old)

            return to_member_profile_record(profile.user, profile)

    def update_profile_photo(
        self,
        user_id: int,
        *,
        filename: str,
        content_file: ContentFile,
    ) -> MemberProfileRecord:
        with transaction.atomic():
            profile = self._profile_qs().select_for_update().get(user_id=user_id)
            old_picture_name = (
                profile.profile_picture.name if profile.profile_picture else None
            )
            storage = profile.profile_picture.storage
            profile.profile_picture.save(filename, content_file, save=False)
            profile.save(update_fields=['profile_picture', 'updated_at'])
            new_picture_name = profile.profile_picture.name

            if old_picture_name and old_picture_name != new_picture_name:
                def _delete_old(name=old_picture_name, store=storage):
                    try:
                        store.delete(name)
                    except Exception:
                        logger.warning("Failed to delete replaced profile photo %s", name)
                transaction.on_commit(_delete_old)

            return to_member_profile_record(profile.user, profile)


class DjangoOtpResetRepository:
    """ORM adapter for OTPToken and PasswordResetToken persistence."""

    def __init__(self, *, lock_for_update: bool = False):
        self._lock_for_update = lock_for_update

    def invalidate_active_otps(self, user_id: int, purpose: OtpPurpose) -> None:
        OTPToken.objects.filter(
            user_id=user_id, purpose=purpose.value, is_used=False
        ).update(is_used=True)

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
        obj = OTPToken.objects.create(
            user_id=user_id,
            otp=code,
            purpose=purpose.value,
            otp_type=otp_type,
            max_attempts=max_attempts,
            expires_at=expires_at,
        )
        return self._to_otp_record(obj)

    def get_latest_active_otp(
        self, user_id: int, purpose: OtpPurpose
    ) -> Optional[OtpTokenRecord]:
        qs = OTPToken.objects.filter(
            user_id=user_id, purpose=purpose.value, is_used=False
        ).order_by('-created_at')
        if self._lock_for_update:
            qs = qs.select_for_update()
        obj = qs.first()
        return self._to_otp_record(obj) if obj else None

    def increment_otp_attempts(self, otp_id: int) -> int:
        obj = OTPToken.objects.get(pk=otp_id)
        obj.attempts += 1
        obj.save(update_fields=['attempts'])
        return obj.attempts

    def mark_otp_used(self, otp_id: int) -> None:
        OTPToken.objects.filter(pk=otp_id).update(is_used=True)

    def invalidate_active_reset_tokens(
        self, user_id: int, channel: ResetTokenChannel
    ) -> None:
        PasswordResetToken.objects.filter(
            user_id=user_id, channel=channel.value, is_used=False
        ).update(is_used=True)

    def create_reset_token(
        self, user_id: int, *, channel: ResetTokenChannel
    ) -> ResetTokenRecord:
        obj = PasswordResetToken.objects.create(
            user_id=user_id, channel=channel.value
        )
        return self._to_reset_record(obj)

    def get_reset_token(self, raw_token: str) -> Optional[ResetTokenRecord]:
        try:
            parsed_uuid = uuid.UUID(str(raw_token))
        except (ValueError, TypeError, AttributeError):
            return None
        qs = PasswordResetToken.objects.filter(token=parsed_uuid)
        if self._lock_for_update:
            qs = qs.select_for_update()
        obj = qs.first()
        return self._to_reset_record(obj) if obj else None

    def mark_reset_token_used(self, token_id: int) -> None:
        PasswordResetToken.objects.filter(pk=token_id).update(is_used=True)

    def count_admin_codes_issued_since(
        self, member_profile_id: int, *, since: datetime
    ) -> int:
        return AdminCodeAuditLog.objects.filter(
            member_id=member_profile_id,
            issued_at__gte=since,
        ).count()

    def record_admin_code_audit(
        self,
        *,
        member_profile_id: int,
        purpose: OtpPurpose,
        issued_by_user_id: int,
        issued_at: datetime,
        expires_at: datetime,
    ) -> None:
        AdminCodeAuditLog.objects.create(
            member_id=member_profile_id,
            purpose=purpose.value,
            issued_by_id=issued_by_user_id,
            issued_at=issued_at,
            expires_at=expires_at,
        )

    def record_open_reset_request(
        self, *, member_profile_id: int, requested_at: datetime
    ) -> None:
        exists = PasswordResetRequest.objects.filter(
            member_id=member_profile_id,
            status='open',
        ).exists()
        if not exists:
            PasswordResetRequest.objects.create(
                member_id=member_profile_id,
                status='open',
                requested_at=requested_at,
            )

    def close_open_reset_requests(
        self,
        *,
        member_profile_id: int,
        closed_by_user_id: int,
        closed_at: datetime,
    ) -> int:
        return PasswordResetRequest.objects.filter(
            member_id=member_profile_id,
            status='open',
        ).update(
            status='closed',
            closed_by_id=closed_by_user_id,
            closed_at=closed_at,
        )

    def list_open_reset_requests(self) -> List[OpenResetRequestRecord]:
        rows = (
            PasswordResetRequest.objects.filter(status='open')
            .select_related('member__user')
            .order_by('-requested_at', '-id')
        )
        result: List[OpenResetRequestRecord] = []
        for row in rows:
            user = row.member.user
            member_name = user.get_full_name().strip() or user.username
            result.append(
                OpenResetRequestRecord(
                    request_id=row.pk,
                    member_id=row.member_id,
                    membership_id=row.member.membership_id,
                    member_name=member_name,
                    requested_at=row.requested_at,
                    username=user.username,
                )
            )
        return result

    @staticmethod
    def _to_otp_record(obj: OTPToken) -> OtpTokenRecord:
        return OtpTokenRecord(
            otp_id=obj.pk,
            user_id=obj.user_id,
            code=obj.otp,
            purpose=OtpPurpose(obj.purpose),
            otp_type=obj.otp_type,
            is_used=bool(obj.is_used),
            is_expired=timezone.now() >= obj.expires_at,
            attempts=int(obj.attempts),
            max_attempts=int(obj.max_attempts),
            expires_at=obj.expires_at,
        )

    @staticmethod
    def _to_reset_record(obj: PasswordResetToken) -> ResetTokenRecord:
        return ResetTokenRecord(
            token_id=obj.pk,
            user_id=obj.user_id,
            token=str(obj.token),
            channel=ResetTokenChannel(obj.channel),
            is_used=bool(obj.is_used),
            is_expired=not obj.is_valid(),
        )


class SimpleJwtTokenIssuer:
    """SimpleJWT adapter implementing JwtTokenIssuerPort."""

    def issue_for_user(self, user_id: int) -> AuthTokenPair:
        user = User.objects.get(pk=user_id)
        refresh = RefreshToken.for_user(user)
        return AuthTokenPair(access=str(refresh.access_token), refresh=str(refresh))

    def revoke_all_for_user(self, user_id: int) -> None:
        for outstanding in OutstandingToken.objects.filter(user_id=user_id):
            BlacklistedToken.objects.get_or_create(token=outstanding)


def _hash_key(*parts: str) -> str:
    raw = "|".join(parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


class CacheLoginFailureThrottle:
    """Tracks failed login attempts per (normalized_username, client_ip) in cache.

    Never locks out a real member on their own IP if another IP brute-forces their username.
    """

    def __init__(
        self,
        *,
        max_failures: Optional[int] = None,
        window_seconds: Optional[int] = None,
    ):
        self._max_failures = (
            max_failures
            if max_failures is not None
            else getattr(settings, 'MOBILE_LOGIN_MAX_FAILURES', 10)
        )
        self._window_seconds = (
            window_seconds
            if window_seconds is not None
            else getattr(settings, 'MOBILE_LOGIN_FAILURE_WINDOW_SECONDS', 900)
        )

    def _cache_key(self, username: str, ip_address: str) -> str:
        digest = _hash_key(username.strip().lower(), ip_address.strip())
        return f"mobile_login_fail:{digest}"

    def is_blocked(self, *, username: str, ip_address: str) -> bool:
        if not self._max_failures or self._max_failures <= 0:
            return False
        count = cache.get(self._cache_key(username, ip_address), 0)
        return int(count) >= self._max_failures

    def record_failure(self, *, username: str, ip_address: str) -> int:
        key = self._cache_key(username, ip_address)
        current = int(cache.get(key, 0)) + 1
        cache.set(key, current, timeout=self._window_seconds)
        return current

    def clear_failures(self, *, username: str, ip_address: str) -> None:
        cache.delete(self._cache_key(username, ip_address))
