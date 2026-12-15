"""Repository port for Stage 4 virtual savings targets.

Zero Django or DRF imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional, Protocol, Tuple

from .entities import ContributionRecord, TargetCategory, TargetRecord


class TargetRepository(Protocol):
    def get_member_available_balance(self, *, member_profile_id: int) -> Decimal: ...

    def get_member_unread_notifications(self, *, member_profile_id: int) -> int: ...

    def list_non_archived_for_member(
        self, *, member_profile_id: int
    ) -> Tuple[TargetRecord, ...]: ...

    def get_for_member(
        self, *, member_profile_id: int, target_id: int
    ) -> Optional[TargetRecord]: ...

    def create_target(
        self,
        *,
        member_profile_id: int,
        name: str,
        target_amount: int,
        category: TargetCategory,
        target_date: Optional[date],
        is_priority: bool,
        is_draft: bool,
    ) -> TargetRecord: ...

    def update_target(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        name: str,
        target_amount: int,
        category: TargetCategory,
        target_date: Optional[date],
        is_priority: bool,
        is_draft: bool,
    ) -> TargetRecord: ...

    def delete_draft(self, *, member_profile_id: int, target_id: int) -> None: ...

    def archive_target(self, *, member_profile_id: int, target_id: int) -> None: ...

    def add_contribution(
        self,
        *,
        member_profile_id: int,
        target_id: int,
        amount: int,
        note: Optional[str],
    ) -> Tuple[ContributionRecord, TargetRecord]: ...
