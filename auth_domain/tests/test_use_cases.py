"""Framework-free unit tests for auth_domain.use_cases using in-memory fakes."""

from __future__ import annotations

import unittest
from typing import Dict, List, Optional, Sequence

from auth_domain.entities import (
    ApprovalAction,
    ApprovalRecord,
    ApprovalStatus,
    Role,
    UserAuthRecord,
)
from auth_domain.use_cases import (
    ApprovalNotFoundError,
    AuditUserRolesUseCase,
    InvalidApprovalActionError,
    InvalidRefreshTokenError,
    LogoutUserUseCase,
    PermissionDeniedError,
    ProcessApprovalUseCase,
)


class FakeUserAuditRepository:
    def __init__(self, users: Sequence[UserAuthRecord]):
        self._users = list(users)

    def list_all_users(self) -> Sequence[UserAuthRecord]:
        return list(self._users)


class FakeApprovalRepository:
    def __init__(self, records: Sequence[ApprovalRecord]):
        self._by_token: Dict[str, ApprovalRecord] = {r.token: r for r in records}
        self.decisions: List[dict] = []

    def get_pending_by_token(self, token: str) -> Optional[ApprovalRecord]:
        record = self._by_token.get(token)
        if record is None or record.status != ApprovalStatus.PENDING:
            return None
        return record

    def apply_decision(
        self,
        *,
        approval_id: int,
        action: ApprovalAction,
        reviewed_by: str,
        rejection_reason: Optional[str] = None,
    ) -> None:
        self.decisions.append(
            {
                "approval_id": approval_id,
                "action": action,
                "reviewed_by": reviewed_by,
                "rejection_reason": rejection_reason,
            }
        )


class FakeTokenBlacklistRepository:
    def __init__(self, valid_tokens: Sequence[str]):
        self._valid = set(valid_tokens)
        self.blacklisted: List[str] = []

    def blacklist_refresh_token(self, raw_token: str) -> None:
        if raw_token not in self._valid:
            raise InvalidRefreshTokenError("Token is invalid or already blacklisted.")
        self._valid.remove(raw_token)
        self.blacklisted.append(raw_token)


def _staff_actor() -> UserAuthRecord:
    return UserAuthRecord(
        user_id=1,
        username="boss",
        email="boss@example.com",
        role=Role.ADMIN,
        is_active=True,
        is_staff=True,
        is_superuser=True,
        is_admin_approved=True,
        has_usable_password=True,
    )


def _member_actor() -> UserAuthRecord:
    return UserAuthRecord(
        user_id=2,
        username="mem",
        email=None,
        role=Role.MEMBER,
        is_active=True,
        is_staff=False,
        is_superuser=False,
        is_admin_approved=True,
        has_usable_password=True,
        has_member_profile=True,
        membership_id="MEM001",
    )


class AuditUserRolesUseCaseTest(unittest.TestCase):
    def test_execute_returns_audit_report_from_repository(self):
        repo = FakeUserAuditRepository([_staff_actor()])
        report = AuditUserRolesUseCase(repo).execute()
        self.assertEqual(report.total_users, 1)
        self.assertEqual(report.admin_count, 1)
        self.assertFalse(report.has_critical_issues)


class ProcessApprovalUseCaseTest(unittest.TestCase):
    def setUp(self):
        self.pending = ApprovalRecord(
            approval_id=10,
            user_id=99,
            user_full_name="Jane Doe",
            token="tok-123",
            status=ApprovalStatus.PENDING,
        )
        self.repo = FakeApprovalRepository([self.pending])
        self.use_case = ProcessApprovalUseCase(self.repo)

    def test_staff_admin_can_approve_pending_user(self):
        result = self.use_case.execute(
            actor=_staff_actor(),
            token="tok-123",
            action="approve",
        )
        self.assertEqual(result.new_status, ApprovalStatus.APPROVED)
        self.assertEqual(result.reviewed_by, "boss@example.com")
        self.assertIsNone(result.rejection_reason)
        self.assertEqual(len(self.repo.decisions), 1)
        self.assertEqual(self.repo.decisions[0]["action"], ApprovalAction.APPROVE)

    def test_staff_admin_can_reject_with_default_or_custom_reason(self):
        result = self.use_case.execute(
            actor=_staff_actor(),
            token="tok-123",
            action="reject",
            reason="Incomplete details",
        )
        self.assertEqual(result.new_status, ApprovalStatus.REJECTED)
        self.assertEqual(result.rejection_reason, "Incomplete details")

    def test_non_staff_actor_is_denied(self):
        with self.assertRaises(PermissionDeniedError):
            self.use_case.execute(
                actor=_member_actor(),
                token="tok-123",
                action="approve",
            )
        self.assertEqual(self.repo.decisions, [])

    def test_invalid_action_rejected(self):
        with self.assertRaises(InvalidApprovalActionError):
            self.use_case.execute(
                actor=_staff_actor(),
                token="tok-123",
                action="delete",
            )

    def test_unknown_token_raises_not_found(self):
        with self.assertRaises(ApprovalNotFoundError):
            self.use_case.execute(
                actor=_staff_actor(),
                token="missing",
                action="approve",
            )


class LogoutUserUseCaseTest(unittest.TestCase):
    def test_blacklists_valid_refresh_token(self):
        repo = FakeTokenBlacklistRepository(["valid-refresh"])
        did_blacklist = LogoutUserUseCase(repo).execute("valid-refresh")
        self.assertTrue(did_blacklist)
        self.assertEqual(repo.blacklisted, ["valid-refresh"])

    def test_noop_when_no_token_provided(self):
        repo = FakeTokenBlacklistRepository(["valid-refresh"])
        self.assertFalse(LogoutUserUseCase(repo).execute(None))
        self.assertFalse(LogoutUserUseCase(repo).execute("   "))
        self.assertEqual(repo.blacklisted, [])

    def test_raises_on_invalid_or_reused_token(self):
        repo = FakeTokenBlacklistRepository(["valid-refresh"])
        uc = LogoutUserUseCase(repo)
        uc.execute("valid-refresh")
        with self.assertRaises(InvalidRefreshTokenError):
            uc.execute("valid-refresh")


if __name__ == "__main__":
    unittest.main()
