"""Framework-free unit tests for notifications_domain (zero Django/DB).

Run with:
    python -m unittest discover -s notifications_domain/tests -t . -v
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import unittest
from typing import Dict, List, Optional, Sequence, Tuple

from notifications_domain.entities import (
    AdminSendResult,
    AdminSentBatchRecord,
    NotificationCategory,
    NotificationRecord,
)
from notifications_domain.policies import (
    BODY_MAX_LENGTH,
    InvalidRecipientsError,
    MAX_MEMBER_IDS_PER_SEND,
    NotificationNotFoundError,
    TITLE_MAX_LENGTH,
    ValidationDomainError,
    format_notification_date_label,
    validate_admin_send_input,
    validate_plain_text,
)
from notifications_domain.use_cases import (
    CreateDepositNotificationUseCase,
    CreatePasswordChangedNotificationUseCase,
    CreateWithdrawalNotificationUseCase,
    ListAdminSentNotificationsUseCase,
    ListMemberNotificationsUseCase,
    MarkAllNotificationsReadUseCase,
    MarkNotificationReadUseCase,
    SendAdminNotificationUseCase,
)


class InMemoryNotificationRepo:
    def __init__(self, active_member_ids: Sequence[int] = (1, 2, 3)):
        self.active_member_ids = set(active_member_ids)
        self.records: List[NotificationRecord] = []
        self._next_id = 1
        self._clock = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)

    def _add(
        self,
        *,
        member_id: int,
        category: NotificationCategory,
        title: str,
        body: str,
        created_by_id: Optional[int] = None,
        batch_id: Optional[str] = None,
        created_at: Optional[datetime] = None,
    ) -> NotificationRecord:
        rec = NotificationRecord(
            notification_id=self._next_id,
            member_id=member_id,
            category=category,
            title=title,
            body=body,
            is_read=False,
            created_at=created_at or self._clock,
            created_by_id=created_by_id,
            batch_id=batch_id,
        )
        self._next_id += 1
        self.records.append(rec)
        return rec

    def list_for_member(self, *, member_profile_id: int, offset: int, limit: int):
        mine = [r for r in self.records if r.member_id == member_profile_id]
        mine.sort(key=lambda r: (r.created_at, r.notification_id), reverse=True)
        unread = sum(1 for r in mine if not r.is_read)
        return len(mine), unread, tuple(mine[offset : offset + limit])

    def count_unread(self, *, member_profile_id: int) -> int:
        return sum(
            1 for r in self.records if r.member_id == member_profile_id and not r.is_read
        )

    def mark_read(self, *, member_profile_id: int, notification_id: int):
        for idx, rec in enumerate(self.records):
            if rec.member_id == member_profile_id and rec.notification_id == notification_id:
                updated = NotificationRecord(
                    notification_id=rec.notification_id,
                    member_id=rec.member_id,
                    category=rec.category,
                    title=rec.title,
                    body=rec.body,
                    is_read=True,
                    created_at=rec.created_at,
                    created_by_id=rec.created_by_id,
                    batch_id=rec.batch_id,
                )
                self.records[idx] = updated
                return updated
        return None

    def mark_all_read(self, *, member_profile_id: int) -> int:
        changed = 0
        for idx, rec in enumerate(self.records):
            if rec.member_id == member_profile_id and not rec.is_read:
                self.records[idx] = NotificationRecord(
                    notification_id=rec.notification_id,
                    member_id=rec.member_id,
                    category=rec.category,
                    title=rec.title,
                    body=rec.body,
                    is_read=True,
                    created_at=rec.created_at,
                    created_by_id=rec.created_by_id,
                    batch_id=rec.batch_id,
                )
                changed += 1
        return changed

    def create_system_notification(
        self, *, member_profile_id: int, category: NotificationCategory, title: str, body: str
    ) -> NotificationRecord:
        return self._add(
            member_id=member_profile_id,
            category=category,
            title=title,
            body=body,
            created_by_id=None,
            batch_id=None,
        )

    def resolve_active_member_ids(
        self, requested_ids: Sequence[int]
    ) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
        valid = tuple(i for i in requested_ids if i in self.active_member_ids)
        invalid = tuple(i for i in requested_ids if i not in self.active_member_ids)
        return valid, invalid

    def get_all_active_member_ids(self) -> Tuple[int, ...]:
        return tuple(sorted(self.active_member_ids))

    def bulk_create_admin_alert(
        self,
        *,
        batch_id: str,
        created_by_user_id: int,
        member_ids: Sequence[int],
        category: NotificationCategory,
        title: str,
        body: str,
    ) -> AdminSendResult:
        for mid in member_ids:
            self._add(
                member_id=mid,
                category=category,
                title=title,
                body=body,
                created_by_id=created_by_user_id,
                batch_id=batch_id,
            )
        return AdminSendResult(
            batch_id=batch_id,
            category=category.value,
            title=title,
            body=body,
            recipient_count=len(member_ids),
            created_at=self._clock,
        )

    def list_admin_sent_batches(self, *, offset: int, limit: int):
        grouped: Dict[str, List[NotificationRecord]] = {}
        for r in self.records:
            if r.batch_id is not None:
                grouped.setdefault(r.batch_id, []).append(r)
        batches = []
        for bid, rows in grouped.items():
            first = rows[0]
            batches.append(
                AdminSentBatchRecord(
                    batch_id=bid,
                    category=first.category.value,
                    title=first.title,
                    body=first.body,
                    sent_by_id=first.created_by_id,
                    sent_by_name="Admin User",
                    sent_by_email="admin@example.com",
                    recipient_count=len(rows),
                    created_at=first.created_at,
                )
            )
        batches.sort(key=lambda b: b.created_at, reverse=True)
        return len(batches), tuple(batches[offset : offset + limit])


class NotificationPoliciesTest(unittest.TestCase):
    def test_plain_text_stores_verbatim_strips_control_chars_and_enforces_limits(self):
        self.assertEqual(validate_plain_text("  Hello!  ", field_name="title", max_length=20), "Hello!")
        self.assertEqual(
            validate_plain_text("Amount < 50,000 & > 10,000", field_name="body", max_length=500),
            "Amount < 50,000 & > 10,000",
        )
        self.assertEqual(
            validate_plain_text("<b>Alert</b>\x00\x07", field_name="title", max_length=120),
            "<b>Alert</b>",
        )
        with self.assertRaises(ValidationDomainError):
            validate_plain_text("   \x00\x1f ", field_name="title", max_length=20)
        with self.assertRaises(ValidationDomainError):
            validate_plain_text("x" * (TITLE_MAX_LENGTH + 1), field_name="title", max_length=TITLE_MAX_LENGTH)
        with self.assertRaises(ValidationDomainError):
            validate_plain_text("x" * (BODY_MAX_LENGTH + 1), field_name="body", max_length=BODY_MAX_LENGTH)

    def test_admin_send_input_validation_rules(self):
        # Broadcast requires confirm=True
        with self.assertRaises(ValidationDomainError):
            validate_admin_send_input(
                title="Meeting", body="Tomorrow at 10am", member_ids=None, send_all=True, confirm=False
            )
        # Cannot pass both all=True and member_ids
        with self.assertRaises(ValidationDomainError):
            validate_admin_send_input(
                title="Meeting", body="Tomorrow", member_ids=[1], send_all=True, confirm=True
            )
        # Cannot exceed 1000 member_ids
        with self.assertRaises(ValidationDomainError):
            validate_admin_send_input(
                title="Meeting",
                body="Tomorrow",
                member_ids=list(range(1, MAX_MEMBER_IDS_PER_SEND + 2)),
                send_all=False,
                confirm=False,
            )
        # Deduplicates valid member_ids
        title, body, ids, is_all = validate_admin_send_input(
            title="Notice", body="Check balance", member_ids=[2, 1, 2], send_all=False, confirm=False
        )
        self.assertEqual((title, body, ids, is_all), ("Notice", "Check balance", (2, 1), False))

    def test_date_label_format_matches_flutter(self):
        today = date(2026, 10, 12)
        self.assertEqual(format_notification_date_label(date(2026, 10, 12), today=today), "Today")
        self.assertEqual(format_notification_date_label(date(2026, 10, 5), today=today), "05/10")


class NotificationUseCasesTest(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryNotificationRepo(active_member_ids=(1, 2, 3))
        self.today = lambda: date(2026, 10, 5)

    def test_auto_event_use_cases_create_system_notifications_with_no_sender(self):
        dep = CreateDepositNotificationUseCase(self.repo).execute(
            member_profile_id=1, amount=Decimal("50000.00"), entry_date=date(2026, 10, 5)
        )
        wd = CreateWithdrawalNotificationUseCase(self.repo).execute(
            member_profile_id=1, amount=Decimal("20000.00"), entry_date=date(2026, 10, 5)
        )
        pw = CreatePasswordChangedNotificationUseCase(self.repo).execute(member_profile_id=1)

        self.assertEqual(dep.category, NotificationCategory.SAVING)
        self.assertEqual(wd.category, NotificationCategory.WITHDRAW)
        self.assertEqual(pw.category, NotificationCategory.ACCOUNT)
        for rec in (dep, wd, pw):
            self.assertIsNone(rec.created_by_id)
            self.assertIsNone(rec.batch_id)

    def test_admin_send_one_several_all_and_rejects_unknown_ids(self):
        uc = SendAdminNotificationUseCase(self.repo)

        # Unknown / inactive ID rejected with clear error
        with self.assertRaises(InvalidRecipientsError) as ctx:
            uc.execute(created_by_user_id=99, title="Hi", body="Body", member_ids=[1, 999])
        self.assertEqual(ctx.exception.invalid_ids, (999,))

        # Send to one
        r1 = uc.execute(created_by_user_id=99, title="One", body="Hello one", member_ids=[1])
        self.assertEqual(r1.recipient_count, 1)
        self.assertEqual(r1.category, "alert")

        # Send to several
        r2 = uc.execute(created_by_user_id=99, title="Several", body="Hello two", member_ids=[1, 2])
        self.assertEqual(r2.recipient_count, 2)

        # Broadcast to all active members
        r3 = uc.execute(created_by_user_id=99, title="All", body="Hello all", send_all=True, confirm=True)
        self.assertEqual(r3.recipient_count, 3)

        sent = ListAdminSentNotificationsUseCase(self.repo).execute()
        self.assertEqual(sent.count, 3)
        self.assertEqual(sorted(b.recipient_count for b in sent.results), [1, 2, 3])

    def test_member_list_and_mark_read_strictly_scoped_to_owner(self):
        SendAdminNotificationUseCase(self.repo).execute(
            created_by_user_id=99, title="For M1", body="Private", member_ids=[1]
        )
        SendAdminNotificationUseCase(self.repo).execute(
            created_by_user_id=99, title="For M2", body="Secret", member_ids=[2]
        )

        m1_page = ListMemberNotificationsUseCase(self.repo, today_provider=self.today).execute(
            member_profile_id=1
        )
        self.assertEqual(m1_page.count, 1)
        self.assertEqual(m1_page.unread_count, 1)
        self.assertEqual(m1_page.results[0].title, "For M1")
        self.assertEqual(m1_page.results[0].date_label, "Today")

        # Member 1 cannot mark Member 2's notification as read
        m2_id = self.repo.records[1].notification_id
        with self.assertRaises(NotificationNotFoundError):
            MarkNotificationReadUseCase(self.repo, today_provider=self.today).execute(
                member_profile_id=1, notification_id=m2_id
            )

        # Member 1 marks own notification read
        m1_id = self.repo.records[0].notification_id
        marked = MarkNotificationReadUseCase(self.repo, today_provider=self.today).execute(
            member_profile_id=1, notification_id=m1_id
        )
        self.assertTrue(marked.is_read)

        # Mark all read for Member 2
        updated_count = MarkAllNotificationsReadUseCase(self.repo).execute(member_profile_id=2)
        self.assertEqual(updated_count, 1)
        self.assertEqual(self.repo.count_unread(member_profile_id=2), 0)


if __name__ == "__main__":
    unittest.main()
