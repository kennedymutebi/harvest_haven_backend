"""Framework-free unit tests for auth_domain.policies (no Django, no DB)."""

from __future__ import annotations

import unittest

from auth_domain.entities import Role, UserAuthRecord
from auth_domain.policies import (
    OTP_DEFAULT_LENGTH,
    OTP_DEFAULT_MAX_ATTEMPTS,
    can_access_admin,
    can_access_member,
    can_admin_login,
    can_approve_users,
    decide_backfill_role,
    evaluate_role_audit,
    generate_approval_token,
    generate_otp_code,
    validate_otp_attempt,
)


def make_user(
    *,
    user_id: int = 1,
    username: str = "u1",
    email: str | None = None,
    role: Role = Role.MEMBER,
    is_active: bool = False,
    is_staff: bool = False,
    is_superuser: bool = False,
    is_admin_approved: bool = True,
    has_usable_password: bool = False,
    has_member_profile: bool = True,
    membership_id: str | None = "MEM001",
    has_pending_approval: bool = False,
) -> UserAuthRecord:
    return UserAuthRecord(
        user_id=user_id,
        username=username,
        email=email,
        role=role,
        is_active=is_active,
        is_staff=is_staff,
        is_superuser=is_superuser,
        is_admin_approved=is_admin_approved,
        has_usable_password=has_usable_password,
        has_member_profile=has_member_profile,
        membership_id=membership_id,
        has_pending_approval=has_pending_approval,
    )


class AccessPoliciesTest(unittest.TestCase):
    def test_can_access_admin_cases(self):
        cases = [
            ("active admin role", make_user(role=Role.ADMIN, is_active=True), True),
            ("active staff", make_user(role=Role.MEMBER, is_active=True, is_staff=True), True),
            ("active superuser", make_user(role=Role.MEMBER, is_active=True, is_superuser=True), True),
            ("inactive admin", make_user(role=Role.ADMIN, is_active=False, is_staff=True), False),
            ("active member", make_user(role=Role.MEMBER, is_active=True), False),
            ("active member with email", make_user(role=Role.MEMBER, email="m@example.com", is_active=True), False),
        ]
        for label, user, expected in cases:
            with self.subTest(label=label):
                self.assertEqual(can_access_admin(user), expected)

    def test_can_access_member_cases(self):
        cases = [
            ("active member with profile", make_user(role=Role.MEMBER, is_active=True, has_member_profile=True), True),
            ("active member without profile", make_user(role=Role.MEMBER, is_active=True, has_member_profile=False), False),
            ("inactive member", make_user(role=Role.MEMBER, is_active=False, has_member_profile=True), False),
            ("admin with profile", make_user(role=Role.ADMIN, is_active=True, has_member_profile=True), False),
        ]
        for label, user, expected in cases:
            with self.subTest(label=label):
                self.assertEqual(can_access_member(user), expected)

    def test_can_admin_login_requires_admin_active_approved_and_password(self):
        good = make_user(
            role=Role.ADMIN,
            email="admin@example.com",
            is_active=True,
            is_admin_approved=True,
            has_usable_password=True,
        )
        self.assertTrue(can_admin_login(good))
        self.assertFalse(can_admin_login(make_user(role=Role.MEMBER, is_active=True, is_admin_approved=True, has_usable_password=True)))
        self.assertFalse(can_admin_login(make_user(role=Role.ADMIN, is_active=True, is_admin_approved=False, has_usable_password=True)))
        self.assertFalse(can_admin_login(make_user(role=Role.ADMIN, is_active=False, is_admin_approved=True, has_usable_password=True)))
        self.assertFalse(can_admin_login(make_user(role=Role.ADMIN, is_active=True, is_admin_approved=True, has_usable_password=False)))

    def test_can_approve_users_requires_active_staff_or_superuser(self):
        self.assertTrue(can_approve_users(make_user(role=Role.ADMIN, is_active=True, is_staff=True)))
        self.assertTrue(can_approve_users(make_user(role=Role.ADMIN, is_active=True, is_superuser=True)))
        self.assertFalse(can_approve_users(make_user(role=Role.ADMIN, is_active=True, is_staff=False, is_superuser=False)))
        self.assertFalse(can_approve_users(make_user(role=Role.ADMIN, is_active=False, is_staff=True)))
        self.assertFalse(can_approve_users(make_user(role=Role.MEMBER, is_active=True)))


class BackfillPolicyTest(unittest.TestCase):
    def test_conservative_backfill_role_table(self):
        cases = [
            ("superuser", False, True, False, Role.ADMIN),
            ("staff", True, False, False, Role.ADMIN),
            ("pending_approval_only", False, False, True, Role.ADMIN),
            ("regular_member", False, False, False, Role.MEMBER),
        ]
        for label, is_staff, is_superuser, has_pending, expected in cases:
            with self.subTest(label=label):
                self.assertEqual(
                    decide_backfill_role(
                        is_staff=is_staff,
                        is_superuser=is_superuser,
                        has_pending_approval=has_pending,
                    ),
                    expected,
                )


class OtpAndTokenPolicyTest(unittest.TestCase):
    def test_generate_otp_code_defaults_to_6_digits(self):
        code = generate_otp_code()
        self.assertEqual(len(code), OTP_DEFAULT_LENGTH)
        self.assertTrue(code.isdigit())

    def test_generate_otp_code_rejects_short_length(self):
        with self.assertRaises(ValueError):
            generate_otp_code(3)

    def test_generate_approval_token_is_urlsafe_and_unique(self):
        t1 = generate_approval_token()
        t2 = generate_approval_token()
        self.assertNotEqual(t1, t2)
        self.assertGreaterEqual(len(t1), 32)
        with self.assertRaises(ValueError):
            generate_approval_token(8)

    def test_validate_otp_attempt_rules(self):
        ok = validate_otp_attempt(
            expected_code="123456",
            provided_code="123456",
            is_used=False,
            is_expired=False,
            attempts=0,
        )
        self.assertTrue(ok.is_valid)
        self.assertIsNone(ok.reason)

        failure_cases = [
            ("already_used", dict(expected_code="123456", provided_code="123456", is_used=True, is_expired=False, attempts=0), "otp_already_used"),
            ("expired", dict(expected_code="123456", provided_code="123456", is_used=False, is_expired=True, attempts=0), "otp_expired"),
            ("max_attempts", dict(expected_code="123456", provided_code="123456", is_used=False, is_expired=False, attempts=OTP_DEFAULT_MAX_ATTEMPTS), "max_attempts_exceeded"),
            ("wrong_code", dict(expected_code="123456", provided_code="654321", is_used=False, is_expired=False, attempts=1), "otp_mismatch"),
            ("empty_code", dict(expected_code="123456", provided_code="", is_used=False, is_expired=False, attempts=0), "otp_mismatch"),
        ]
        for label, kwargs, expected_reason in failure_cases:
            with self.subTest(label=label):
                res = validate_otp_attempt(**kwargs)
                self.assertFalse(res.is_valid)
                self.assertEqual(res.reason, expected_reason)


class RoleAuditPolicyTest(unittest.TestCase):
    def test_clean_database_has_no_issues(self):
        users = [
            make_user(
                user_id=1,
                username="superadmin",
                email="admin@example.com",
                role=Role.ADMIN,
                is_active=True,
                is_staff=True,
                is_superuser=True,
                has_usable_password=True,
                has_member_profile=False,
                membership_id=None,
            ),
            make_user(
                user_id=2,
                username="alice",
                email=None,
                role=Role.MEMBER,
                is_active=False,
                has_usable_password=False,
            ),
        ]
        report = evaluate_role_audit(users)
        self.assertEqual(report.total_users, 2)
        self.assertEqual(report.admin_count, 1)
        self.assertEqual(report.member_count, 1)
        self.assertFalse(report.has_critical_issues)
        self.assertFalse(report.has_manual_review_items)

    def test_detects_all_review_and_critical_anomalies(self):
        users = [
            make_user(user_id=1, username="admin_no_staff", email="a@x.com", role=Role.ADMIN, is_active=True, is_staff=False, has_usable_password=True),
            make_user(user_id=2, username="member_with_email", email="m@x.com", role=Role.MEMBER, is_active=False, has_usable_password=False),
            make_user(user_id=3, username="member_with_pw", email=None, role=Role.MEMBER, is_active=True, has_usable_password=True),
            make_user(user_id=4, username="staff_wrong_role", email="s@x.com", role=Role.MEMBER, is_active=True, is_staff=True, has_usable_password=True),
            make_user(user_id=5, username="blank_email", email="   ", role=Role.MEMBER, is_active=False, has_usable_password=False),
        ]
        report = evaluate_role_audit(users)
        self.assertTrue(report.has_critical_issues)
        self.assertTrue(report.has_manual_review_items)
        self.assertEqual([u.user_id for u in report.admin_without_staff], [1])
        self.assertEqual([u.user_id for u in report.member_with_email], [2, 4])
        self.assertEqual([u.user_id for u in report.member_with_usable_password], [3, 4])
        self.assertEqual([u.user_id for u in report.member_active_without_activation], [3, 4])
        self.assertEqual([u.user_id for u in report.staff_without_admin_role], [4])
        self.assertEqual([u.user_id for u in report.blank_email_users], [5])


if __name__ == "__main__":
    unittest.main()
