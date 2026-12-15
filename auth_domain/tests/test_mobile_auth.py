"""Framework-free TDD unit tests for Stage 1 mobile auth & profile domain/use cases.

All member activation and password-reset codes are admin-issued, hashed at rest,
single-use, time-limited, and audited — zero SMS in member auth.

Zero Django imports, zero database. Run with:
    python -m unittest discover -s auth_domain/tests -t . -v
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest
from typing import Dict, List, Optional, Tuple

from auth_domain.entities import (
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
from auth_domain.policies import (
    ACTIVATION_MAX_FAILURES_24H,
    ADMIN_ACTIVATION_CODE_EXPIRY_HOURS,
    ADMIN_MAX_CODES_PER_MEMBER_PER_DAY,
    ADMIN_RESET_CODE_EXPIRY_HOURS,
    ALLOWED_AVATAR_IDS,
    ALLOWED_LANGUAGES,
    MIN_PASSWORD_LENGTH,
    can_activate_member,
    can_member_login,
    evaluate_activation_failure,
    evaluate_role_audit,
    hash_otp_code,
    is_activation_locked,
    validate_profile_update,
    verify_otp_code,
)
from auth_domain.use_cases import (
    ActivateMemberUseCase,
    ActivationError,
    ChangeMemberPasswordUseCase,
    ConfirmPasswordResetUseCase,
    GetMemberProfileUseCase,
    InvalidCredentialsError,
    InvalidOtpError,
    InvalidProfileUpdateError,
    InvalidResetTokenError,
    IssueAdminActivationCodeUseCase,
    IssueAdminResetCodeUseCase,
    ListOpenResetRequestsUseCase,
    MemberLoginUseCase,
    MemberNotFoundError,
    PermissionDeniedError,
    RateLimitExceededError,
    RequestPasswordResetUseCase,
    UpdateMemberProfileUseCase,
    VerifyResetOtpUseCase,
    WeakPasswordError,
)


def _now() -> datetime:
    return datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)


def _make_member_pair(
    *,
    user_id: int = 10,
    username: str = "alice",
    membership_id: str = "MEM001",
    phone_number: Optional[str] = "+256700123456",
    email: Optional[str] = None,
    role: Role = Role.MEMBER,
    is_active: bool = False,
    is_active_member: bool = True,
    has_usable_password: bool = False,
    mobile_activated_at: Optional[datetime] = None,
    activation_failed_attempts: int = 0,
    activation_failed_window_start: Optional[datetime] = None,
    activation_locked_at: Optional[datetime] = None,
) -> Tuple[UserAuthRecord, MemberProfileRecord]:
    user = UserAuthRecord(
        user_id=user_id,
        username=username,
        email=email,
        role=role,
        is_active=is_active,
        is_staff=False,
        is_superuser=False,
        is_admin_approved=True,
        has_usable_password=has_usable_password,
        has_member_profile=True,
        membership_id=membership_id,
        mobile_activated_at=mobile_activated_at,
    )
    profile = MemberProfileRecord(
        user_id=user_id,
        member_profile_id=user_id * 10,
        membership_id=membership_id,
        username=username,
        full_name="Alice Nakato",
        email=email,
        phone_number=phone_number,
        is_active_member=is_active_member,
        avatar_id="preset_green",
        avatar_url=None,
        language="English",
        mobile_activated_at=mobile_activated_at,
        activation_failed_attempts=activation_failed_attempts,
        activation_failed_window_start=activation_failed_window_start,
        activation_locked_at=activation_locked_at,
    )
    return user, profile


class InMemoryMemberRepo:
    def __init__(
        self,
        pairs: List[Tuple[UserAuthRecord, MemberProfileRecord]],
        passwords: Optional[Dict[int, str]] = None,
    ):
        self.users: Dict[int, UserAuthRecord] = {u.user_id: u for u, _ in pairs}
        self.profiles: Dict[int, MemberProfileRecord] = {p.user_id: p for _, p in pairs}
        self.passwords: Dict[int, str] = dict(passwords or {})

    def get_by_username(self, username: str) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        target = username.strip().lower()
        for uid, u in self.users.items():
            if u.username.lower() == target and uid in self.profiles:
                return u, self.profiles[uid]
        return None

    def get_by_membership_id(self, membership_id: str) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        target = membership_id.strip().upper()
        for uid, p in self.profiles.items():
            if p.membership_id.upper() == target:
                return self.users[uid], p
        return None

    def get_by_user_id(self, user_id: int) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        if user_id not in self.users or user_id not in self.profiles:
            return None
        return self.users[user_id], self.profiles[user_id]

    def get_by_member_profile_id(
        self, member_profile_id: int
    ) -> Optional[Tuple[UserAuthRecord, MemberProfileRecord]]:
        for uid, p in self.profiles.items():
            if p.member_profile_id == member_profile_id:
                return self.users[uid], p
        return None

    def verify_password(self, user_id: int, raw_password: str) -> bool:
        return self.passwords.get(user_id) == raw_password

    def validate_new_password(self, user_id: int, raw_password: str) -> None:
        if len(raw_password) < MIN_PASSWORD_LENGTH or raw_password.isdigit():
            raise WeakPasswordError(
                "Password must be at least 8 characters and not entirely numeric."
            )

    def activate_member(
        self, user_id: int, raw_password: str, activated_at: datetime
    ) -> Tuple[UserAuthRecord, MemberProfileRecord]:
        u = self.users[user_id]
        p = self.profiles[user_id]
        self.passwords[user_id] = raw_password
        new_u = UserAuthRecord(
            user_id=u.user_id,
            username=u.username,
            email=u.email,
            role=u.role,
            is_active=True,
            is_staff=u.is_staff,
            is_superuser=u.is_superuser,
            is_admin_approved=u.is_admin_approved,
            has_usable_password=True,
            has_member_profile=True,
            membership_id=u.membership_id,
            mobile_activated_at=activated_at,
        )
        new_p = MemberProfileRecord(
            user_id=p.user_id,
            member_profile_id=p.member_profile_id,
            membership_id=p.membership_id,
            username=p.username,
            full_name=p.full_name,
            email=p.email,
            phone_number=p.phone_number,
            is_active_member=p.is_active_member,
            avatar_id=p.avatar_id,
            avatar_url=p.avatar_url,
            language=p.language,
            mobile_activated_at=activated_at,
            activation_failed_attempts=0,
            activation_failed_window_start=None,
            activation_locked_at=None,
        )
        self.users[user_id] = new_u
        self.profiles[user_id] = new_p
        return new_u, new_p

    def record_activation_failure(
        self,
        user_id: int,
        *,
        failed_attempts: int,
        window_start: datetime,
        locked_at: Optional[datetime],
    ) -> None:
        p = self.profiles[user_id]
        self.profiles[user_id] = MemberProfileRecord(
            user_id=p.user_id,
            member_profile_id=p.member_profile_id,
            membership_id=p.membership_id,
            username=p.username,
            full_name=p.full_name,
            email=p.email,
            phone_number=p.phone_number,
            is_active_member=p.is_active_member,
            avatar_id=p.avatar_id,
            avatar_url=p.avatar_url,
            language=p.language,
            mobile_activated_at=p.mobile_activated_at,
            activation_failed_attempts=failed_attempts,
            activation_failed_window_start=window_start,
            activation_locked_at=locked_at,
        )

    def clear_activation_lockout(self, user_id: int) -> None:
        p = self.profiles[user_id]
        self.profiles[user_id] = MemberProfileRecord(
            user_id=p.user_id,
            member_profile_id=p.member_profile_id,
            membership_id=p.membership_id,
            username=p.username,
            full_name=p.full_name,
            email=p.email,
            phone_number=p.phone_number,
            is_active_member=p.is_active_member,
            avatar_id=p.avatar_id,
            avatar_url=p.avatar_url,
            language=p.language,
            mobile_activated_at=p.mobile_activated_at,
            activation_failed_attempts=0,
            activation_failed_window_start=None,
            activation_locked_at=None,
        )

    def set_password(self, user_id: int, raw_password: str) -> None:
        self.passwords[user_id] = raw_password

    def update_profile_preferences(
        self,
        user_id: int,
        *,
        avatar_id: Optional[str] = None,
        language: Optional[str] = None,
    ) -> MemberProfileRecord:
        p = self.profiles[user_id]
        updated = MemberProfileRecord(
            user_id=p.user_id,
            member_profile_id=p.member_profile_id,
            membership_id=p.membership_id,
            username=p.username,
            full_name=p.full_name,
            email=p.email,
            phone_number=p.phone_number,
            is_active_member=p.is_active_member,
            avatar_id=avatar_id if avatar_id is not None else p.avatar_id,
            avatar_url=p.avatar_url,
            language=language if language is not None else p.language,
            mobile_activated_at=p.mobile_activated_at,
            activation_failed_attempts=p.activation_failed_attempts,
            activation_failed_window_start=p.activation_failed_window_start,
            activation_locked_at=p.activation_locked_at,
        )
        self.profiles[user_id] = updated
        return updated


class InMemoryOtpResetRepo:
    def __init__(self, member_repo: Optional[InMemoryMemberRepo] = None):
        self._member_repo = member_repo
        self._next_otp_id = 1
        self._next_reset_id = 1
        self._next_req_id = 1
        self.otps: List[OtpTokenRecord] = []
        self.reset_tokens: Dict[str, ResetTokenRecord] = {}
        self.audit_logs: List[dict] = []
        self.reset_requests: List[dict] = []

    def invalidate_active_otps(self, user_id: int, purpose: OtpPurpose) -> None:
        self.otps = [
            OtpTokenRecord(
                otp_id=o.otp_id,
                user_id=o.user_id,
                code=o.code,
                purpose=o.purpose,
                otp_type=o.otp_type,
                is_used=True if (o.user_id == user_id and o.purpose == purpose) else o.is_used,
                is_expired=o.is_expired,
                attempts=o.attempts,
                max_attempts=o.max_attempts,
                expires_at=o.expires_at,
            )
            for o in self.otps
        ]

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
        rec = OtpTokenRecord(
            otp_id=self._next_otp_id,
            user_id=user_id,
            code=code,
            purpose=purpose,
            otp_type=otp_type,
            is_used=False,
            is_expired=False,
            attempts=0,
            max_attempts=max_attempts,
            expires_at=expires_at,
        )
        self._next_otp_id += 1
        self.otps.append(rec)
        return rec

    def get_latest_active_otp(self, user_id: int, purpose: OtpPurpose) -> Optional[OtpTokenRecord]:
        matches = [
            o for o in self.otps if o.user_id == user_id and o.purpose == purpose and not o.is_used
        ]
        return matches[-1] if matches else None

    def increment_otp_attempts(self, otp_id: int) -> int:
        for i, o in enumerate(self.otps):
            if o.otp_id == otp_id:
                new_attempts = o.attempts + 1
                self.otps[i] = OtpTokenRecord(
                    otp_id=o.otp_id,
                    user_id=o.user_id,
                    code=o.code,
                    purpose=o.purpose,
                    otp_type=o.otp_type,
                    is_used=o.is_used,
                    is_expired=o.is_expired,
                    attempts=new_attempts,
                    max_attempts=o.max_attempts,
                    expires_at=o.expires_at,
                )
                return new_attempts
        return 0

    def mark_otp_used(self, otp_id: int) -> None:
        for i, o in enumerate(self.otps):
            if o.otp_id == otp_id:
                self.otps[i] = OtpTokenRecord(
                    otp_id=o.otp_id,
                    user_id=o.user_id,
                    code=o.code,
                    purpose=o.purpose,
                    otp_type=o.otp_type,
                    is_used=True,
                    is_expired=o.is_expired,
                    attempts=o.attempts,
                    max_attempts=o.max_attempts,
                    expires_at=o.expires_at,
                )

    def invalidate_active_reset_tokens(self, user_id: int, channel: ResetTokenChannel) -> None:
        for tok, rec in list(self.reset_tokens.items()):
            if rec.user_id == user_id and rec.channel == channel and not rec.is_used:
                self.reset_tokens[tok] = ResetTokenRecord(
                    token_id=rec.token_id,
                    user_id=rec.user_id,
                    token=rec.token,
                    channel=rec.channel,
                    is_used=True,
                    is_expired=rec.is_expired,
                )

    def create_reset_token(self, user_id: int, *, channel: ResetTokenChannel) -> ResetTokenRecord:
        tok = f"reset-{self._next_reset_id}"
        rec = ResetTokenRecord(
            token_id=self._next_reset_id,
            user_id=user_id,
            token=tok,
            channel=channel,
            is_used=False,
            is_expired=False,
        )
        self._next_reset_id += 1
        self.reset_tokens[tok] = rec
        return rec

    def get_reset_token(self, raw_token: str) -> Optional[ResetTokenRecord]:
        return self.reset_tokens.get(raw_token)

    def mark_reset_token_used(self, token_id: int) -> None:
        for tok, rec in list(self.reset_tokens.items()):
            if rec.token_id == token_id:
                self.reset_tokens[tok] = ResetTokenRecord(
                    token_id=rec.token_id,
                    user_id=rec.user_id,
                    token=rec.token,
                    channel=rec.channel,
                    is_used=True,
                    is_expired=rec.is_expired,
                )

    def count_admin_codes_issued_since(
        self, member_profile_id: int, *, since: datetime
    ) -> int:
        return sum(
            1
            for row in self.audit_logs
            if row["member_profile_id"] == member_profile_id and row["issued_at"] >= since
        )

    def record_admin_code_audit(
        self,
        *,
        member_profile_id: int,
        purpose: OtpPurpose,
        issued_by_user_id: int,
        issued_at: datetime,
        expires_at: datetime,
    ) -> None:
        self.audit_logs.append(
            {
                "member_profile_id": member_profile_id,
                "purpose": purpose,
                "issued_by_user_id": issued_by_user_id,
                "issued_at": issued_at,
                "expires_at": expires_at,
            }
        )

    def record_open_reset_request(
        self, *, member_profile_id: int, requested_at: datetime
    ) -> None:
        if any(
            r["member_profile_id"] == member_profile_id and r["status"] == "open"
            for r in self.reset_requests
        ):
            return
        membership_id = f"MEM{member_profile_id}"
        member_name = "Unknown"
        if self._member_repo is not None:
            found = self._member_repo.get_by_member_profile_id(member_profile_id)
            if found is not None:
                membership_id = found[1].membership_id
                member_name = found[1].full_name
        self.reset_requests.append(
            {
                "request_id": self._next_req_id,
                "member_profile_id": member_profile_id,
                "membership_id": membership_id,
                "member_name": member_name,
                "requested_at": requested_at,
                "status": "open",
                "closed_by_user_id": None,
                "closed_at": None,
            }
        )
        self._next_req_id += 1

    def close_open_reset_requests(
        self,
        *,
        member_profile_id: int,
        closed_by_user_id: int,
        closed_at: datetime,
    ) -> int:
        closed = 0
        for r in self.reset_requests:
            if r["member_profile_id"] == member_profile_id and r["status"] == "open":
                r["status"] = "closed"
                r["closed_by_user_id"] = closed_by_user_id
                r["closed_at"] = closed_at
                closed += 1
        return closed

    def list_open_reset_requests(self) -> List[OpenResetRequestRecord]:
        open_rows = [r for r in self.reset_requests if r["status"] == "open"]
        open_rows.sort(key=lambda r: (r["requested_at"], r["request_id"]), reverse=True)
        return [
            OpenResetRequestRecord(
                request_id=r["request_id"],
                member_id=r["member_profile_id"],
                membership_id=r["membership_id"],
                member_name=r["member_name"],
                requested_at=r["requested_at"],
            )
            for r in open_rows
        ]


class InMemoryTokenIssuer:
    def __init__(self):
        self.revoked_users: List[int] = []

    def issue_for_user(self, user_id: int) -> AuthTokenPair:
        return AuthTokenPair(access=f"access-{user_id}", refresh=f"refresh-{user_id}")

    def revoke_all_for_user(self, user_id: int) -> None:
        self.revoked_users.append(user_id)


class InMemoryLoginThrottle:
    def __init__(self, max_failures: int = 3):
        self.max_failures = max_failures
        self.counts: Dict[Tuple[str, str], int] = {}

    def is_blocked(self, *, username: str, ip_address: str) -> bool:
        key = (username.strip().lower(), ip_address)
        return self.counts.get(key, 0) >= self.max_failures

    def record_failure(self, *, username: str, ip_address: str) -> int:
        key = (username.strip().lower(), ip_address)
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def clear_failures(self, *, username: str, ip_address: str) -> None:
        self.counts.pop((username.strip().lower(), ip_address), None)


class MobileDomainPoliciesTest(unittest.TestCase):
    def test_otp_hashing_and_verification(self):
        h1 = hash_otp_code("482910")
        h2 = hash_otp_code("482910")
        self.assertNotEqual(h1, "482910")
        self.assertNotEqual(h1, h2)  # unique random salt each time
        self.assertTrue(h1.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_otp_code(stored_value=h1, provided_code="482910"))
        self.assertFalse(verify_otp_code(stored_value=h1, provided_code="000000"))

    def test_can_activate_member_rules(self):
        u, p = _make_member_pair()
        self.assertTrue(can_activate_member(u, p))

        u_active, p_active = _make_member_pair(
            is_active=True, has_usable_password=True, mobile_activated_at=_now()
        )
        self.assertFalse(can_activate_member(u_active, p_active))

        u_locked, p_locked = _make_member_pair(activation_locked_at=_now())
        self.assertTrue(is_activation_locked(p_locked))
        self.assertFalse(can_activate_member(u_locked, p_locked))

        u_admin, p_admin = _make_member_pair(role=Role.ADMIN)
        self.assertFalse(can_activate_member(u_admin, p_admin))

    def test_can_member_login_rules(self):
        u, p = _make_member_pair(
            is_active=True, has_usable_password=True, mobile_activated_at=_now()
        )
        self.assertTrue(can_member_login(u, p))

        for label, kwargs in [
            ("unactivated", dict(is_active=False, has_usable_password=False)),
            (
                "deactivated_profile",
                dict(is_active=True, has_usable_password=True, is_active_member=False),
            ),
            ("admin_role", dict(role=Role.ADMIN, is_active=True, has_usable_password=True)),
        ]:
            with self.subTest(label=label):
                u2, p2 = _make_member_pair(**kwargs)
                self.assertFalse(can_member_login(u2, p2))

    def test_activation_failure_locks_at_10_within_24h_and_resets_after_24h(self):
        t0 = _now()
        attempts, start, locked = 0, None, None
        for i in range(1, ACTIVATION_MAX_FAILURES_24H):
            attempts, start, locked = evaluate_activation_failure(
                failed_attempts=attempts,
                window_start=start,
                now=t0 + timedelta(minutes=i),
            )
            self.assertEqual(attempts, i)
            self.assertIsNone(locked)

        attempts, start, locked = evaluate_activation_failure(
            failed_attempts=attempts,
            window_start=start,
            now=t0 + timedelta(hours=2),
        )
        self.assertEqual(attempts, ACTIVATION_MAX_FAILURES_24H)
        self.assertIsNotNone(locked)

        attempts2, start2, locked2 = evaluate_activation_failure(
            failed_attempts=9,
            window_start=t0,
            now=t0 + timedelta(hours=25),
        )
        self.assertEqual(attempts2, 1)
        self.assertEqual(start2, t0 + timedelta(hours=25))
        self.assertIsNone(locked2)

    def test_validate_profile_update_enforces_allow_lists(self):
        for preset in ALLOWED_AVATAR_IDS:
            for lang in ALLOWED_LANGUAGES:
                validate_profile_update(avatar_id=preset, language=lang)
        with self.assertRaises(ValueError):
            validate_profile_update(avatar_id="preset_hacker", language=None)
        with self.assertRaises(ValueError):
            validate_profile_update(avatar_id=None, language="Klingon")

    def test_role_audit_allows_legitimately_activated_mobile_member(self):
        activated_u, _ = _make_member_pair(
            is_active=True,
            has_usable_password=True,
            mobile_activated_at=_now(),
        )
        report = evaluate_role_audit([activated_u])
        self.assertFalse(report.has_critical_issues)


class AdminIssuedActivationUseCasesTest(unittest.TestCase):
    def setUp(self):
        self.pair = _make_member_pair()
        self.repo = InMemoryMemberRepo([self.pair])
        self.otp_repo = InMemoryOtpResetRepo(self.repo)
        self.tokens = InMemoryTokenIssuer()
        self.admin_actor = UserAuthRecord(
            user_id=1,
            username="super",
            email="super@example.com",
            role=Role.ADMIN,
            is_active=True,
            is_staff=True,
            is_superuser=True,
            is_admin_approved=True,
            has_usable_password=True,
        )

    def test_one_step_activation_with_hashed_admin_code_and_audit_log(self):
        admin_uc = IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now)
        issued = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)
        self.assertEqual(len(issued.code), 6)
        self.assertEqual(
            issued.expires_at,
            _now() + timedelta(hours=ADMIN_ACTIVATION_CODE_EXPIRY_HOURS),
        )

        # Code is stored HASHED (not plaintext) and an audit row is recorded
        stored = self.otp_repo.otps[-1]
        self.assertNotEqual(stored.code, issued.code)
        self.assertTrue(stored.code.startswith("pbkdf2_sha256$"))
        self.assertEqual(len(self.otp_repo.audit_logs), 1)
        self.assertEqual(self.otp_repo.audit_logs[0]["purpose"], OtpPurpose.ACTIVATION)
        self.assertEqual(self.otp_repo.audit_logs[0]["issued_by_user_id"], 1)

        # Complete activation in one step
        act_uc = ActivateMemberUseCase(self.repo, self.otp_repo, self.tokens, clock=_now)
        res = act_uc.execute(
            user_id="MEM001", username="alice", code=issued.code, password="StrongPassword123"
        )
        self.assertEqual(res.user.membership_id, "MEM001")
        self.assertEqual(res.tokens.access, "access-10")

        # Single-use / double activation blocked; admin cannot issue another activation code
        with self.assertRaises(ActivationError):
            act_uc.execute(
                user_id="MEM001", username="alice", code=issued.code, password="AnotherPassword123"
            )
        with self.assertRaises(ActivationError):
            admin_uc.execute(actor=self.admin_actor, member_profile_id=100)

    def test_activation_code_expires_and_reissue_invalidates_previous_code(self):
        admin_uc = IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now)
        first = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)
        second = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)

        act_now = ActivateMemberUseCase(self.repo, self.otp_repo, self.tokens, clock=_now)
        # First code invalidated by reissue
        with self.assertRaises(ActivationError):
            act_now.execute(
                user_id="MEM001", username="alice", code=first.code, password="StrongPassword123"
            )

        # Second code rejected after 24h expiry
        expired_clock = lambda: _now() + timedelta(hours=ADMIN_ACTIVATION_CODE_EXPIRY_HOURS + 1)
        act_late = ActivateMemberUseCase(self.repo, self.otp_repo, self.tokens, clock=expired_clock)
        with self.assertRaises(ActivationError):
            act_late.execute(
                user_id="MEM001", username="alice", code=second.code, password="StrongPassword123"
            )

    def test_activation_locks_at_5_wrong_code_attempts_and_10_total_failures_until_admin_reissues(self):
        admin_uc = IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now)
        act_uc = ActivateMemberUseCase(self.repo, self.otp_repo, self.tokens, clock=_now)

        issued1 = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)
        # 5 wrong attempts lock this code
        for _ in range(5):
            with self.assertRaises(ActivationError):
                act_uc.execute(
                    user_id="MEM001", username="alice", code="000000", password="StrongPassword123"
                )
        # Even correct code fails once attempts == 5
        with self.assertRaises(ActivationError):
            act_uc.execute(
                user_id="MEM001", username="alice", code=issued1.code, password="StrongPassword123"
            )
        # 4 more failures reach 10 total -> 24h activation lockout
        for _ in range(4):
            with self.assertRaises(ActivationError):
                act_uc.execute(
                    user_id="MEM001", username="alice", code="000000", password="StrongPassword123"
                )
        _, profile = self.repo.get_by_membership_id("MEM001")
        self.assertIsNotNone(profile.activation_locked_at)

        # Admin re-issuing a code clears the lockout and allows activation
        issued2 = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)
        res = act_uc.execute(
            user_id="MEM001", username="alice", code=issued2.code, password="StrongPassword123"
        )
        self.assertEqual(res.user.membership_id, "MEM001")

    def test_activation_wrong_username_never_increments_or_locks(self):
        admin_uc = IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now)
        act_uc = ActivateMemberUseCase(self.repo, self.otp_repo, self.tokens, clock=_now)
        issued = admin_uc.execute(actor=self.admin_actor, member_profile_id=100)

        for i in range(12):
            with self.assertRaises(ActivationError):
                act_uc.execute(
                    user_id="MEM001",
                    username=f"stranger{i}",
                    code="000000",
                    password="StrongPassword123",
                )

        _, profile = self.repo.get_by_membership_id("MEM001")
        self.assertEqual(profile.activation_failed_attempts, 0)
        self.assertIsNone(profile.activation_locked_at)

        res = act_uc.execute(
            user_id="MEM001", username="alice", code=issued.code, password="StrongPassword123"
        )
        self.assertEqual(res.user.membership_id, "MEM001")

    def test_non_admin_cannot_issue_activation_or_reset_code_or_list_requests(self):
        member_actor, _ = self.pair
        with self.assertRaises(PermissionDeniedError):
            IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now).execute(
                actor=member_actor, member_profile_id=100
            )
        with self.assertRaises(PermissionDeniedError):
            IssueAdminResetCodeUseCase(self.repo, self.otp_repo, clock=_now).execute(
                actor=member_actor, member_profile_id=100
            )
        with self.assertRaises(PermissionDeniedError):
            ListOpenResetRequestsUseCase(self.otp_repo).execute(actor=member_actor)

    def test_admin_daily_limit_of_10_codes_per_member(self):
        admin_uc = IssueAdminActivationCodeUseCase(self.repo, self.otp_repo, clock=_now)
        for _ in range(ADMIN_MAX_CODES_PER_MEMBER_PER_DAY):
            admin_uc.execute(actor=self.admin_actor, member_profile_id=100)
        with self.assertRaises(RateLimitExceededError):
            admin_uc.execute(actor=self.admin_actor, member_profile_id=100)

    def test_reset_code_rejected_for_non_activated_member(self):
        reset_uc = IssueAdminResetCodeUseCase(self.repo, self.otp_repo, clock=_now)
        with self.assertRaises(ActivationError):
            reset_uc.execute(actor=self.admin_actor, member_profile_id=100)


class MobileLoginAndAdminResetUseCasesTest(unittest.TestCase):
    def setUp(self):
        self.member_pair = _make_member_pair(
            is_active=True,
            has_usable_password=True,
            mobile_activated_at=_now(),
        )
        self.admin_pair = _make_member_pair(
            user_id=2,
            username="admin_user",
            membership_id="MEM999",
            role=Role.ADMIN,
            is_active=True,
            has_usable_password=True,
        )
        self.admin_actor = UserAuthRecord(
            user_id=1,
            username="super",
            email="super@example.com",
            role=Role.ADMIN,
            is_active=True,
            is_staff=True,
            is_superuser=True,
            is_admin_approved=True,
            has_usable_password=True,
        )
        self.repo = InMemoryMemberRepo(
            [self.member_pair, self.admin_pair],
            passwords={10: "OldPassword123", 2: "AdminPassword123"},
        )
        self.otp_repo = InMemoryOtpResetRepo(self.repo)
        self.tokens = InMemoryTokenIssuer()
        self.login_throttle = InMemoryLoginThrottle(max_failures=2)

    def test_login_throttle_is_per_username_and_ip_pair(self):
        uc = MemberLoginUseCase(self.repo, self.tokens, self.login_throttle)

        for _ in range(2):
            with self.assertRaises(InvalidCredentialsError):
                uc.execute(username="alice", password="wrong", ip_address="1.1.1.1")

        with self.assertRaises(RateLimitExceededError):
            uc.execute(username="alice", password="OldPassword123", ip_address="1.1.1.1")

        res = uc.execute(username="alice", password="OldPassword123", ip_address="2.2.2.2")
        self.assertEqual(res.user.membership_id, "MEM001")

    def test_login_rejects_admin_role(self):
        uc = MemberLoginUseCase(self.repo, self.tokens, self.login_throttle)
        with self.assertRaises(InvalidCredentialsError):
            uc.execute(username="admin_user", password="AdminPassword123", ip_address="2.2.2.2")

    def test_reset_request_open_once_closed_on_issue_and_hashed_code_flow(self):
        req_uc = RequestPasswordResetUseCase(self.repo, self.otp_repo, clock=_now)
        list_uc = ListOpenResetRequestsUseCase(self.otp_repo)
        issue_uc = IssueAdminResetCodeUseCase(self.repo, self.otp_repo, clock=_now)
        ver_uc = VerifyResetOtpUseCase(self.repo, self.otp_repo, clock=_now)
        conf_uc = ConfirmPasswordResetUseCase(self.repo, self.otp_repo, self.tokens)

        # Unknown user_id is a silent no-op (no enumeration)
        req_uc.execute(user_id="UNKNOWN999")
        self.assertEqual(list_uc.execute(actor=self.admin_actor), ())

        # Known activated member creates exactly ONE open request even if called twice
        req_uc.execute(user_id="MEM001")
        req_uc.execute(user_id="MEM001")
        open_reqs = list_uc.execute(actor=self.admin_actor)
        self.assertEqual(len(open_reqs), 1)
        self.assertEqual(open_reqs[0].membership_id, "MEM001")

        # Admin issues reset code -> 2h expiry, hashed, audited, closes open request
        issued = issue_uc.execute(actor=self.admin_actor, member_profile_id=100)
        self.assertEqual(len(issued.code), 6)
        self.assertEqual(
            issued.expires_at, _now() + timedelta(hours=ADMIN_RESET_CODE_EXPIRY_HOURS)
        )
        self.assertEqual(list_uc.execute(actor=self.admin_actor), ())
        self.assertTrue(self.otp_repo.otps[-1].code.startswith("pbkdf2_sha256$"))
        self.assertEqual(len(self.otp_repo.audit_logs), 1)
        self.assertEqual(self.otp_repo.audit_logs[0]["purpose"], OtpPurpose.PASSWORD_RESET)

        # Expired code rejected
        ver_late = VerifyResetOtpUseCase(
            self.repo,
            self.otp_repo,
            clock=lambda: _now() + timedelta(hours=ADMIN_RESET_CODE_EXPIRY_HOURS + 1),
        )
        with self.assertRaises(InvalidOtpError):
            ver_late.execute(user_id="MEM001", code=issued.code)

        # Channel isolation: admin_email token and admin user token rejected
        admin_channel_tok = self.otp_repo.create_reset_token(
            10, channel=ResetTokenChannel.ADMIN_EMAIL
        )
        with self.assertRaises(InvalidResetTokenError):
            conf_uc.execute(reset_token=admin_channel_tok.token, new_password="NewPassword123")

        admin_user_tok = self.otp_repo.create_reset_token(2, channel=ResetTokenChannel.MOBILE_SMS)
        with self.assertRaises(InvalidResetTokenError):
            conf_uc.execute(reset_token=admin_user_tok.token, new_password="NewPassword123")

        # Verify code -> single-use -> confirm reset -> revokes sessions
        reset_tok = ver_uc.execute(user_id="MEM001", code=issued.code)
        with self.assertRaises(InvalidOtpError):
            ver_uc.execute(user_id="MEM001", code=issued.code)

        conf_uc.execute(reset_token=reset_tok, new_password="NewPassword123")
        self.assertEqual(self.repo.passwords[10], "NewPassword123")
        self.assertEqual(self.tokens.revoked_users, [10])

    def test_change_password_and_profile_update(self):
        cp_uc = ChangeMemberPasswordUseCase(self.repo)
        with self.assertRaises(InvalidCredentialsError):
            cp_uc.execute(user_id=10, current_password="wrong", new_password="NewPassword123")
        cp_uc.execute(user_id=10, current_password="OldPassword123", new_password="NewPassword123")
        self.assertEqual(self.repo.passwords[10], "NewPassword123")

        prof = GetMemberProfileUseCase(self.repo).execute(user_id=10)
        self.assertEqual(prof.avatar_id, "preset_green")

        upd_uc = UpdateMemberProfileUseCase(self.repo)
        updated = upd_uc.execute(user_id=10, avatar_id="preset_teal", language="Luganda")
        self.assertEqual(updated.avatar_id, "preset_teal")
        self.assertEqual(updated.language, "Luganda")

        with self.assertRaises(InvalidProfileUpdateError):
            upd_uc.execute(user_id=10, avatar_id="invalid_avatar")
        with self.assertRaises(MemberNotFoundError):
            GetMemberProfileUseCase(self.repo).execute(user_id=999)


if __name__ == "__main__":
    unittest.main()
