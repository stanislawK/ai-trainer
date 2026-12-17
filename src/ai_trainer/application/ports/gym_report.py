"""Application port for reading gym schedule and goals for weekly reports (#743)."""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.goals import Goal
from ai_trainer.domain.report import GymSchedule


class GymReportReaderPort(Protocol):
    """Reads an athlete's gym schedule and gym/general goals for weekly reporting."""

    async def get_gym_schedule(self, user_id: UUID) -> GymSchedule | None:
        """The athlete's gym `sport_profiles` schedule, or `None` when not set."""
        ...

    async def list_gym_and_general_goals(self, user_id: UUID) -> Sequence[Goal]:
        """Active gym and general (`sport_id is None`) goals in stored order.

        All rows in `goals` are active until removed or edited, including goals whose
        `target_date` is already in the past (reported with negative `days_remaining`).
        """
        ...
