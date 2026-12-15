"""
Read-only management command to audit User.role assignments and un-activated
member password invariants before enforcing role-based permissions.

Usage:
    python manage.py audit_user_roles
    python manage.py audit_user_roles --strict
"""

from django.core.management.base import BaseCommand, CommandError

from auth_domain.use_cases import AuditUserRolesUseCase
from authentication.infrastructure import DjangoUserAuditRepository


class Command(BaseCommand):
    help = (
        "Read-only audit of User.role assignments, admin staff flags, and "
        "un-activated member password safety."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--strict',
            action='store_true',
            help='Exit with an error if any critical invariant or review anomaly is found.',
        )

    def handle(self, *args, **options):
        report = AuditUserRolesUseCase(DjangoUserAuditRepository()).execute()

        self.stdout.write("=== Harvest Haven User Role Audit (READ-ONLY) ===")
        self.stdout.write(
            f"Total users: {report.total_users} | "
            f"Admins: {report.admin_count} | "
            f"Members: {report.member_count}"
        )

        self._write_section(
            "Admin-role users with is_staff=False (manual review)",
            report.admin_without_staff,
            warning=True,
        )
        self._write_section(
            "Member-role users with an email set (manual review)",
            report.member_with_email,
            warning=True,
        )
        self._write_section(
            "Member-role users with a usable password (CRITICAL before mobile activation)",
            report.member_with_usable_password,
            error=True,
        )
        self._write_section(
            "Member-role users with is_active=True (CRITICAL before mobile activation)",
            report.member_active_without_activation,
            error=True,
        )
        self._write_section(
            "Staff/superuser accounts missing role='admin' (CRITICAL)",
            report.staff_without_admin_role,
            error=True,
        )
        self._write_section(
            "Users with blank-string email instead of NULL (manual review)",
            report.blank_email_users,
            warning=True,
        )

        if options['strict'] and (
            report.has_critical_issues or report.has_manual_review_items
        ):
            raise CommandError(
                "audit_user_roles --strict failed: resolve the flagged records above."
            )

        if not report.has_critical_issues and not report.has_manual_review_items:
            self.stdout.write(self.style.SUCCESS("Audit clean: no anomalies detected."))

    def _write_section(self, title, records, *, warning=False, error=False):
        self.stdout.write(f"\n[{title}]: {len(records)}")
        for u in records:
            line = (
                f"  - id={u.user_id} username={u.username!r} "
                f"email={u.email!r} role={u.role.value} "
                f"is_staff={u.is_staff} is_superuser={u.is_superuser} "
                f"is_active={u.is_active} usable_password={u.has_usable_password} "
                f"membership_id={u.membership_id!r}"
            )
            if error:
                self.stdout.write(self.style.ERROR(line))
            elif warning:
                self.stdout.write(self.style.WARNING(line))
            else:
                self.stdout.write(line)
