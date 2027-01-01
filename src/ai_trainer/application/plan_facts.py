"""What is already known about an athlete for a new plan (ADR-0043, PRD 0019 B57, #1081): what they
confirmed in their profile, and what their request says. It writes nothing."""

import asyncio
from collections.abc import Mapping
from datetime import date
from uuid import UUID

from pydantic import JsonValue

from ai_trainer.application.ports.onboarding import ConfirmedProfilePort, OnboardingReaderPort
from ai_trainer.domain.athlete_profile import about_you_from_read
from ai_trainer.domain.onboarding import AnswerStatus, OnboardingAnswer, OnboardingStep
from ai_trainer.domain.plan_inputs import (
    PlanInputChanges,
    PlanInputs,
    goal_for,
    joined_limits,
    stated_weeks,
)
from ai_trainer.domain.sport_profile import SportProfile, sport_from_read
from ai_trainer.domain.users import User

type _Found = Mapping[OnboardingStep, dict[str, JsonValue]]


class PlanFacts:
    def __init__(self, *, profiles: ConfirmedProfilePort, reader: OnboardingReaderPort) -> None:
        self._profiles = profiles
        self._reader = reader

    async def confirmed(self, user_id: UUID, sport_id: str, *, today: date) -> PlanInputs:
        """What the profile says, which is never an unconfirmed onboarding answer (ADR-0042)."""
        profile = await self._profiles.get_profile(user_id)
        sport = (await self._profiles.list_sport_profiles(user_id)).get(sport_id, SportProfile())
        goal = goal_for(await self._profiles.list_goals(user_id), sport_id, today=today)
        return PlanInputs(
            sport_id=sport_id,
            goal_text=goal.text if goal else None,
            goal_target_date=goal.target_date if goal else None,
            level=sport.level,
            limits=profile.limits if profile else None,
            sessions_per_week=sport.sessions_per_week,
            session_minutes=sport.session_minutes,
            preferred_days=sport.preferred_days,
        )

    async def read(
        self, user: User, inputs: PlanInputs, text: str | None, *, today: date
    ) -> PlanInputs:
        """`inputs` with what `text` says, and what an earlier text said where its read failed.
        A read that fails again keeps its text in `unread`."""
        texts = dict(inputs.unread)
        if text is not None and text.strip():
            for step in OnboardingStep:
                texts[step] = f"{texts[step]}\n{text}" if step in texts else text
        reads = await asyncio.gather(
            *(
                self._reader.read(
                    user.id,
                    OnboardingAnswer(
                        step=step,
                        sport_id=None if step is OnboardingStep.ABOUT_YOU else inputs.sport_id,
                        text=words,
                        revision=1,
                        status=AnswerStatus.PENDING,
                    ),
                    sport_id=inputs.sport_id,
                    timezone=user.timezone,
                )
                for step, words in texts.items()
            )
        )
        results = dict(zip(texts, reads, strict=True))
        found = {step: read for step, read in results.items() if read is not None}
        changes = _stated(inputs, found, today=today)
        if text is not None and (weeks := stated_weeks(text)) is not None:
            changes["weeks_count"] = weeks
        unread = {step: texts[step] for step, read in results.items() if read is None}
        return inputs.changed(changes).model_copy(update={"unread": unread})


def _stated(inputs: PlanInputs, found: _Found, *, today: date) -> PlanInputChanges:
    """What the reads found: it wins over what was known, except limits, which are joined."""
    sport = sport_from_read(
        inputs.sport_id,
        goals=found.get(OnboardingStep.GOALS),
        level=found.get(OnboardingStep.LEVEL),
        schedule=found.get(OnboardingStep.SCHEDULE),
    )
    read = sport.profile
    limits = about_you_from_read(found.get(OnboardingStep.ABOUT_YOU, {})).limits
    changes: PlanInputChanges = {"limits": joined_limits(inputs.limits, limits)}
    if sport.goals:
        goal = sport.goals[0]
        changes["goal_text"] = goal.text
        past = goal.target_date is not None and goal.target_date < today
        changes["goal_target_date"] = None if past else goal.target_date
    if read.level is not None:
        changes["level"] = read.level
    if read.preferred_days:
        changes["preferred_days"] = read.preferred_days
    if read.sessions_per_week is not None or read.preferred_days:
        # Days named without a number are the number.
        changes["sessions_per_week"] = read.sessions_per_week
    if read.session_minutes is not None:
        changes["session_minutes"] = read.session_minutes
    return changes
