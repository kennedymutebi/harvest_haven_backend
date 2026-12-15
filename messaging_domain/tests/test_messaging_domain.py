"""Framework-free unit tests for messaging_domain (zero Django/DB).

Run with:
    python -m unittest discover -s messaging_domain/tests -t . -v
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import unittest
from typing import Dict, List, Optional, Tuple

from messaging_domain.entities import (
    AdminConversationSummary,
    ChatMessageRecord,
    MessageSenderRole,
)
from messaging_domain.policies import (
    ConversationNotFoundError,
    MEMBER_MAX_MESSAGES_PER_HOUR,
    MESSAGE_MAX_LENGTH,
    MessageRateLimitError,
    MessageValidationError,
    build_message_preview,
    format_chat_date_label,
    validate_message_text,
)
from messaging_domain.use_cases import (
    GetAdminConversationThreadUseCase,
    GetMemberMessagesUseCase,
    ListAdminConversationsUseCase,
    SendAdminReplyUseCase,
    SendMemberMessageUseCase,
)


class InMemoryMessagingRepo:
    def __init__(self):
        self.members: Dict[int, Tuple[int, str, str]] = {
            1: (1, "MEM001", "Alice Nakato"),
            2: (2, "MEM002", "Brian Kato"),
        }
        self.unread_notifs: Dict[int, int] = {1: 2, 2: 0}
        self.messages: List[ChatMessageRecord] = []
        self._next_id = 1
        self.now = datetime(2026, 10, 5, 10, 0, tzinfo=timezone.utc)

    def get_member_unread_notifications(self, *, member_profile_id: int) -> int:
        return self.unread_notifs.get(member_profile_id, 0)

    def get_member_info(self, *, member_profile_id: int):
        return self.members.get(member_profile_id)

    def list_thread_page_oldest_first(
        self, *, member_profile_id: int, offset: int, limit: int
    ) -> Tuple[int, Tuple[ChatMessageRecord, ...]]:
        mine = [m for m in self.messages if m.member_id == member_profile_id]
        mine.sort(key=lambda m: (m.created_at, m.message_id), reverse=True)
        page_desc = mine[offset : offset + limit]
        page_asc = list(reversed(page_desc))
        return len(mine), tuple(page_asc)

    def mark_admin_replies_read_by_member(self, *, member_profile_id: int) -> int:
        changed = 0
        for idx, m in enumerate(self.messages):
            if m.member_id == member_profile_id and m.sender_role == MessageSenderRole.ADMIN and not m.is_read:
                self.messages[idx] = ChatMessageRecord(
                    message_id=m.message_id,
                    member_id=m.member_id,
                    sender_role=m.sender_role,
                    sender_user_id=m.sender_user_id,
                    sender_name=m.sender_name,
                    text=m.text,
                    is_read=True,
                    created_at=m.created_at,
                )
                changed += 1
        return changed

    def mark_member_messages_read_by_admin(self, *, member_profile_id: int) -> int:
        changed = 0
        for idx, m in enumerate(self.messages):
            if m.member_id == member_profile_id and m.sender_role == MessageSenderRole.MEMBER and not m.is_read:
                self.messages[idx] = ChatMessageRecord(
                    message_id=m.message_id,
                    member_id=m.member_id,
                    sender_role=m.sender_role,
                    sender_user_id=m.sender_user_id,
                    sender_name=m.sender_name,
                    text=m.text,
                    is_read=True,
                    created_at=m.created_at,
                )
                changed += 1
        return changed

    def count_member_messages_since(self, *, member_profile_id: int, since: datetime) -> int:
        return sum(
            1
            for m in self.messages
            if m.member_id == member_profile_id
            and m.sender_role == MessageSenderRole.MEMBER
            and m.created_at >= since
        )

    def create_member_message(self, *, member_profile_id: int, sender_user_id: int, text: str):
        self.now = self.now + timedelta(seconds=5)
        rec = ChatMessageRecord(
            message_id=self._next_id,
            member_id=member_profile_id,
            sender_role=MessageSenderRole.MEMBER,
            sender_user_id=sender_user_id,
            sender_name=self.members[member_profile_id][2],
            text=text,
            is_read=False,
            created_at=self.now,
        )
        self._next_id += 1
        self.messages.append(rec)
        return rec

    def create_admin_reply(self, *, member_profile_id: int, admin_user_id: int, text: str):
        self.now = self.now + timedelta(seconds=5)
        rec = ChatMessageRecord(
            message_id=self._next_id,
            member_id=member_profile_id,
            sender_role=MessageSenderRole.ADMIN,
            sender_user_id=admin_user_id,
            sender_name="Support Admin",
            text=text,
            is_read=False,
            created_at=self.now,
        )
        self._next_id += 1
        self.messages.append(rec)
        return rec

    def list_conversations(self, *, offset: int, limit: int):
        by_member: Dict[int, List[ChatMessageRecord]] = {}
        for m in self.messages:
            by_member.setdefault(m.member_id, []).append(m)
        summaries = []
        for mid, rows in by_member.items():
            rows_sorted = sorted(rows, key=lambda r: (r.created_at, r.message_id))
            last = rows_sorted[-1]
            unread = sum(
                1 for r in rows if r.sender_role == MessageSenderRole.MEMBER and not r.is_read
            )
            _, membership_id, member_name = self.members[mid]
            summaries.append(
                AdminConversationSummary(
                    member_id=mid,
                    membership_id=membership_id,
                    member_name=member_name,
                    unread_count=unread,
                    last_message_preview=build_message_preview(last.text),
                    last_message_sender=last.sender_role.value,
                    last_message_at=last.created_at,
                )
            )
        summaries.sort(key=lambda s: s.last_message_at, reverse=True)
        return len(summaries), tuple(summaries[offset : offset + limit])


class MessagingDomainTest(unittest.TestCase):
    def setUp(self):
        self.repo = InMemoryMessagingRepo()
        self.today = lambda: date(2026, 10, 5)
        self.clock = lambda: self.repo.now

    def test_text_validation_stores_verbatim_strips_control_chars_and_enforces_2000(self):
        self.assertEqual(validate_message_text("  Hi <support> & team\x00  "), "Hi <support> & team")
        self.assertEqual(len(validate_message_text("a" * MESSAGE_MAX_LENGTH)), MESSAGE_MAX_LENGTH)
        with self.assertRaises(MessageValidationError):
            validate_message_text("   \x00 ")
        with self.assertRaises(MessageValidationError):
            validate_message_text("a" * (MESSAGE_MAX_LENGTH + 1))

    def test_date_label_format(self):
        self.assertEqual(format_chat_date_label(date(2026, 10, 5), today=date(2026, 10, 5)), "Today")
        self.assertEqual(format_chat_date_label(date(2018, 10, 8), today=date(2026, 10, 5)), "8/10/2018")

    def test_thread_ordering_read_flags_conversations_and_rate_limit(self):
        send_uc = SendMemberMessageUseCase(
            self.repo, clock=self.clock, today_provider=self.today, max_per_hour=2
        )
        reply_uc = SendAdminReplyUseCase(self.repo, today_provider=self.today)
        mem_get = GetMemberMessagesUseCase(self.repo, today_provider=self.today)
        adm_list = ListAdminConversationsUseCase(self.repo)
        adm_thread = GetAdminConversationThreadUseCase(self.repo, today_provider=self.today)

        m1 = send_uc.execute(member_profile_id=1, sender_user_id=10, text="First question")
        self.assertTrue(m1.is_from_me)
        self.assertEqual(m1.date_label, "Today")

        m2 = send_uc.execute(member_profile_id=1, sender_user_id=10, text="Second question")
        self.assertTrue(m2.is_from_me)

        # 3rd message within 1 hour blocked by rate limit
        with self.assertRaises(MessageRateLimitError):
            send_uc.execute(member_profile_id=1, sender_user_id=10, text="Third blocked")

        # Admin conversation list shows unread_count == 2 for Member 1
        convs = adm_list.execute()
        self.assertEqual(convs.count, 1)
        self.assertEqual(convs.results[0].unread_count, 2)
        self.assertEqual(convs.results[0].membership_id, "MEM001")

        # Admin opens thread -> member messages marked read!
        thread = adm_thread.execute(member_profile_id=1)
        self.assertEqual([m.text for m in thread.messages], ["First question", "Second question"])
        self.assertEqual(adm_list.execute().results[0].unread_count, 0)

        # Admin replies -> initially unread by member; member loading thread marks it read!
        reply_uc.execute(member_profile_id=1, admin_user_id=99, text="We checked your balance.")
        self.assertFalse(self.repo.messages[-1].is_read)

        mem_page = mem_get.execute(member_profile_id=1)
        self.assertEqual(mem_page.unread_notifications, 2)
        self.assertEqual(
            [m.text for m in mem_page.messages],
            ["First question", "Second question", "We checked your balance."],
        )
        self.assertEqual([m.is_from_me for m in mem_page.messages], [True, True, False])
        self.assertTrue(self.repo.messages[-1].is_read)

        # Unknown member conversation raises not found
        with self.assertRaises(ConversationNotFoundError):
            adm_thread.execute(member_profile_id=999)


if __name__ == "__main__":
    unittest.main()
