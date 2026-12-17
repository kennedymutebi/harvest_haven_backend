"""Framework-free unit tests for targets_domain (zero Django/DB).

Run with:
    python -m unittest discover -s targets_domain/tests -t . -v
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import unittest
from typing import Dict, List, Optional, Tuple

from targets_domain.entities import ContributionRecord, TargetCategory, TargetRecord
from targets_domain.policies import (
    TargetNotFoundError,
    TargetValidationError,
    allocate_balance_to_targets,
    apply_available_balance_cap,
    compute_progress,
    select_dashboard_primary_target,
    validate_whole_ugx_input,
)
from targets_domain.use_cases import (
    ContributeToTargetUseCase,
    CreateTargetUseCase,
    DeleteOrArchiveTargetUseCase,
    ListMemberTargetsUseCase,
    UpdateTargetUseCase,
)


class InMemoryTargetRepo:
    def __init__(self, available_by_member: Optional[Dict[int, Decimal]] = None):
        self.available_by_member = available_by_member or {1: Decimal("100000.00")}
        self.unread_by_member: Dict[int, int] = {1: 2}
        self.targets: Dict[int, TargetRecord] = {}
        self.contributions: List[ContributionRecord] = []
        self._next_target_id = 1
        self._next_contrib_id = 1
        self._clock = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)

    def get_member_available_balance(self, *, member_profile_id: int) -> Decimal:
        return self.available_by_member.get(member_profile_id, Decimal("0.00"))

    def get_member_unread_notifications(self, *, member_profile_id: int) -> int:
        return self.unread_by_member.get(member_profile_id, 0)

    def list_non_archived_for_member(self, *, member_profile_id: int) -> Tuple[TargetRecord, ...]:
        return tuple(
            t for t in self.targets.values()
            if t.member_id == member_profile_id and not t.is_archived
        )

    def get_for_member(self, *, member_profile_id: int, target_id: int) -> Optional[TargetRecord]:
        t = self.targets.get(target_id)
        if t is None or t.member_id != member_profile_id:
            return None
        return t

    def create_target(
        self, *, member_profile_id, name, target_amount, category, target_date, is_priority, is_draft
    ) -> TargetRecord:
        tid = self._next_target_id
        self._next_target_id += 1
        self._clock = self._clock + timedelta(minutes=1)
        rec = TargetRecord(
            target_id=tid,
            member_id=member_profile_id,
            name=name,
            target_amount=target_amount,
            stored_saved_amount=0,
            category=category,
            target_date=target_date,
            is_priority=is_priority,
            is_draft=is_draft,
            is_archived=False,
            created_at=self._clock,
        )
        self.targets[tid] = rec
        return rec

    def update_target(
        self, *, member_profile_id, target_id, name, target_amount, category, target_date, is_priority, is_draft
    ) -> TargetRecord:
        old = self.targets[target_id]
        updated = TargetRecord(
            target_id=old.target_id,
            member_id=old.member_id,
            name=name,
            target_amount=target_amount,
            stored_saved_amount=old.stored_saved_amount,
            category=category,
            target_date=target_date,
            is_priority=is_priority,
            is_draft=is_draft,
            is_archived=old.is_archived,
            created_at=old.created_at,
        )
        self.targets[target_id] = updated
        return updated

    def delete_draft(self, *, member_profile_id: int, target_id: int) -> None:
        del self.targets[target_id]

    def archive_target(self, *, member_profile_id: int, target_id: int) -> None:
        old = self.targets[target_id]
        self.targets[target_id] = TargetRecord(
            target_id=old.target_id,
            member_id=old.member_id,
            name=old.name,
            target_amount=old.target_amount,
            stored_saved_amount=old.stored_saved_amount,
            category=old.category,
            target_date=old.target_date,
            is_priority=old.is_priority,
            is_draft=old.is_draft,
            is_archived=True,
            created_at=old.created_at,
        )

    def add_contribution(self, *, member_profile_id, target_id, amount, note):
        cid = self._next_contrib_id
        self._next_contrib_id += 1
        contrib = ContributionRecord(
            contribution_id=cid,
            target_id=target_id,
            amount=amount,
            note=note,
            created_at=self._clock,
        )
        self.contributions.append(contrib)
        old = self.targets[target_id]
        updated = TargetRecord(
            target_id=old.target_id,
            member_id=old.member_id,
            name=old.name,
            target_amount=old.target_amount,
            stored_saved_amount=old.stored_saved_amount + amount,
            category=old.category,
            target_date=old.target_date,
            is_priority=old.is_priority,
            is_draft=old.is_draft,
            is_archived=old.is_archived,
            created_at=old.created_at,
        )
        self.targets[target_id] = updated
        return contrib, updated


class TargetsDomainTest(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryTargetRepo({1: Decimal("100000.00"), 2: Decimal("50000.00")})

    def test_whole_ugx_input_rejects_floats_bools_and_negatives(self):
        self.assertEqual(validate_whole_ugx_input(5000, field_name="amount"), 5000)
        for bad in (5000.5, True, False, 0, -100, "5000"):
            with self.subTest(bad=bad):
                with self.assertRaises(TargetValidationError):
                    validate_whole_ugx_input(bad, field_name="amount")

    def test_draft_create_publish_delete_and_archive_lifecycle(self):
        # Save draft (zero target_amount allowed for draft)
        draft = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1, name="Draft Goal", target_amount=0, is_draft=True
        )
        self.assertTrue(draft.is_draft)

        # Cannot publish draft while target_amount is 0
        with self.assertRaises(TargetValidationError):
            UpdateTargetUseCase(self.repo).execute(
                member_profile_id=1, target_id=int(draft.id), is_draft=False
            )

        # Publish draft with valid target_amount
        pub = UpdateTargetUseCase(self.repo).execute(
            member_profile_id=1, target_id=int(draft.id), target_amount=50000, is_draft=False
        )
        self.assertFalse(pub.is_draft)

        # Cannot revert published target back to draft
        with self.assertRaises(TargetValidationError):
            UpdateTargetUseCase(self.repo).execute(
                member_profile_id=1, target_id=int(pub.id), is_draft=True
            )

        # Delete draft hard-deletes; delete published archives
        draft2 = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1, name="Temp Draft", target_amount=10000, is_draft=True
        )
        res_del = DeleteOrArchiveTargetUseCase(self.repo).execute(
            member_profile_id=1, target_id=int(draft2.id)
        )
        self.assertEqual(res_del.action, "deleted")
        self.assertNotIn(int(draft2.id), self.repo.targets)

        res_arch = DeleteOrArchiveTargetUseCase(self.repo).execute(
            member_profile_id=1, target_id=int(pub.id)
        )
        self.assertEqual(res_arch.action, "archived")
        self.assertTrue(self.repo.targets[int(pub.id)].is_archived)

    def test_deterministic_decimal_allocation_priority_then_oldest_and_overflow_zero(self):
        # Create non-priority oldest first, then priority, then another non-priority, then overflow
        t_reg1 = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1,
            name="Regular Oldest",
            target_amount=50000,
            category="general",
            is_priority=False,
        )
        t_prio1 = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1,
            name="School Fees",
            target_amount=60000,
            category="education",
            target_date=date(2026, 12, 1),
            is_priority=True,
        )
        t_reg2 = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1,
            name="Emergency Fund",
            target_amount=40000,
            category="emergency",
            is_priority=False,
        )
        t_overflow = CreateTargetUseCase(self.repo).execute(
            member_profile_id=1,
            name="Vacation",
            target_amount=30000,
            category="general",
            is_priority=False,
        )

        # Available balance = 100,000.00:
        # Priority (School Fees, 60k) -> 60,000 (100%)
        # Regular Oldest (50k)        -> 40,000 (80%)
        # Emergency Fund (40k)        -> 0 (0%)
        # Vacation (30k)              -> 0 (0%)
        allocs = allocate_balance_to_targets(
            active_targets=tuple(self.repo.targets.values()),
            available_balance=Decimal("100000.00"),
        )
        self.assertEqual(allocs[int(t_prio1.id)], Decimal("60000.00"))
        self.assertEqual(allocs[int(t_reg1.id)], Decimal("40000.00"))
        self.assertEqual(allocs[int(t_reg2.id)], Decimal("0"))
        self.assertEqual(allocs[int(t_overflow.id)], Decimal("0"))
        self.assertEqual(sum(allocs.values(), Decimal("0")), Decimal("100000.00"))

        # Check exact Decimal precision with fractional UGX balance
        frac_allocs = allocate_balance_to_targets(
            active_targets=tuple(self.repo.targets.values()),
            available_balance=Decimal("60000.75"),
        )
        self.assertEqual(frac_allocs[int(t_prio1.id)], Decimal("60000"))
        self.assertEqual(frac_allocs[int(t_reg1.id)], Decimal("0.75"))
        self.assertEqual(frac_allocs[int(t_reg2.id)], Decimal("0"))
        self.assertEqual(
            compute_progress(saved_amount=Decimal("30000"), target_amount=Decimal("60000")),
            0.5,
        )

        # Manual contributions are rejected with a clear message
        with self.assertRaises(TargetValidationError) as ctx:
            ContributeToTargetUseCase(self.repo).execute(
                member_profile_id=1, target_id=int(t_prio1.id), amount=10000
            )
        self.assertIn("funded automatically", str(ctx.exception).lower())

        # Overview lists priority first, then oldest first, with exact saved_amount
        overview = ListMemberTargetsUseCase(self.repo).execute(member_profile_id=1)
        self.assertEqual(
            [t.id for t in overview.targets],
            [t_prio1.id, t_reg1.id, t_reg2.id, t_overflow.id],
        )
        by_id = {t.id: t for t in overview.targets}
        self.assertEqual(by_id[t_prio1.id].saved_amount, 60000)
        self.assertTrue(by_id[t_prio1.id].is_completed)
        self.assertEqual(by_id[t_prio1.id].progress, 1.0)
        self.assertEqual(by_id[t_reg1.id].saved_amount, 40000)
        self.assertEqual(by_id[t_reg1.id].progress, 0.8)
        self.assertEqual(by_id[t_reg2.id].saved_amount, 0)
        self.assertEqual(by_id[t_overflow.id].saved_amount, 0)
        self.assertEqual(overview.total_earmarked, 100000)

        # Status filter works on deterministic allocation
        completed_only = ListMemberTargetsUseCase(self.repo).execute(
            member_profile_id=1, status_filter="completed"
        )
        self.assertEqual([t.id for t in completed_only.targets], [t_prio1.id])

        # Simulate withdrawal dropping balance from 100k -> 30k: percentages drop, nothing deleted
        self.repo.available_by_member[1] = Decimal("30000.00")
        after_wd = ListMemberTargetsUseCase(self.repo).execute(member_profile_id=1)
        self.assertEqual(len(after_wd.targets), 4)
        after_by_id = {t.id: t for t in after_wd.targets}
        self.assertEqual(after_by_id[t_prio1.id].saved_amount, 30000)
        self.assertEqual(after_by_id[t_prio1.id].progress, 0.5)
        self.assertFalse(after_by_id[t_prio1.id].is_completed)
        self.assertEqual(after_by_id[t_reg1.id].saved_amount, 0)
        self.assertEqual(after_by_id[t_reg1.id].progress, 0.0)

        # Dashboard selects priority target with deterministic progress
        name, prog = select_dashboard_primary_target(
            active_targets=tuple(self.repo.targets.values()),
            available_balance=Decimal("30000.00"),
        )
        self.assertEqual(name, "School Fees")
        self.assertEqual(prog, 0.5)

        # Empty fallback
        self.assertEqual(
            select_dashboard_primary_target(active_targets=(), available_balance=Decimal("10000")),
            ("", 0.0),
        )


if __name__ == "__main__":
    unittest.main()
