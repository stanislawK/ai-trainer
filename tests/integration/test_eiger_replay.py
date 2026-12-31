"""The owner's EIGER lead session, replayed from the arrival to two confirmed batches in one
climbing session, on PostgreSQL (PRD 0015 B1, B16, B29, ADR-0014, ADR-0027, #1029). The messages
are read from `evals/field/climbing/2026-12-27-eiger.md` and each batch's scripted output from
`evals/smoke/climbing.extract.yaml`. `clean` is the opener and the batches; `corrected` starts
from the opener's mistaken exercise card and the athlete's typed correction."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic_ai import models
from sqlalchemy import func, select

from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ExerciseAliasOrm,
    ExerciseOrm,
    GymExerciseEntryOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.adapters.venue_proposal_repository import SqlAlchemyVenueProposalRepository
from ai_trainer.application.drafts import confirm_draft
from ai_trainer.application.exercise_resolution import ResolveExercises
from ai_trainer.application.reply import ReplyDone, abandon_clarification, answer_clarification
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.clarification import StoredClarification
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.training import SessionDraft, StoredDraft
from tests.chat_support import FixedClock, InMemoryProfile
from tests.integration.test_climbing_gym_grades import _GymClimber
from tests.integration.test_climbing_named_gym import _Climber
from tests.integration.test_eiger_arrival import Factory
from tests.integration.test_eiger_correction import _LIMITS, _gym_log, _routed
from tests.integration.test_eiger_directory import _EIGER_ROW, _entry
from tests.picker_support import ScriptedPicker

_EVALS = Path(__file__).parents[2] / "evals"
_OPENER, _CORRECTION, _FIRST, _SECOND = (
    line.removeprefix("**You:** ")
    for line in (_EVALS / "field/climbing/2026-12-27-eiger.md").read_text().splitlines()
    if line.startswith("**You:** ")
)
_EXTRACTED: dict[str, dict[str, Any]] = {
    case["inputs"]["deps"]["message"]: case["expected_output"]
    for case in yaml.safe_load((_EVALS / "smoke/climbing.extract.yaml").read_text())["cases"]
}
# Sunday 27 December, 19:00 in Warsaw; each of the recording's turns is a minute later.
_EVENING = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)

_PATHS = pytest.mark.parametrize("corrected", [False, True], ids=["clean", "corrected"])


class _Clock(FixedClock):
    at = _EVENING

    def now(self) -> datetime:
        return self.at


class _CountedMatching(ResolveExercises):
    """The gym's real exercise matching, counting the drafts it is asked to settle."""

    calls = 0

    async def settle(
        self, user_id: UUID, draft: SessionDraft, *, pick: bool = True
    ) -> SessionDraft:
        self.calls += 1
        return await super().settle(user_id, draft, pick=pick)


def _on_top_rope(message: str) -> dict[str, Any]:
    """The batch as a model that heard no kind may read it, so an inherited lead would show."""
    output = _EXTRACTED[message]
    return {**output, "activities": [{**a, "kind": "top_rope"} for a in output["activities"]]}


def _climbs(payload: object) -> list[tuple[str, str, str | None, int]]:
    return [
        (climb.grade.original, climb.kind, climb.style, climb.count)
        for climb in ClimbingPayload.model_validate(payload).climbs
        if climb.grade is not None
    ]


def _onsights(*grades: str) -> list[tuple[str, str, str | None, int]]:
    return [(grade, "lead", "onsight", 1) for grade in grades]


class _Replay:
    """One athlete sending the recording's messages through the application handlers."""

    def __init__(self, ada: _Climber, clock: _Clock) -> None:
        self.ada = ada
        self.clock = clock
        factory = ada.base.factory
        self.picker = ScriptedPicker()
        self.matching = _CountedMatching(
            SqlAlchemyExerciseRepository(factory),
            self.picker,
            question=ada.services.conversation.exercise_question,
            limits=_LIMITS,
        )
        ada.services = replace(
            ada.services,
            profile=InMemoryProfile({ada.user_id: ["climbing", "gym", "cycling"]}),
            settlers={"gym": self.matching},
            venue_proposals=SqlAlchemyVenueProposalRepository(factory),
            venue_directory=SqlAlchemyVenueDirectoryRepository(factory),
        )

    @classmethod
    async def create(cls, factory: Factory) -> _Replay:
        clock = _Clock()
        base = await _GymClimber.create(factory, f"eiger-replay-{uuid4()}")
        base.clock = clock
        base.conversations = SqlAlchemyConversationRepository(
            factory, clock=clock, retention_days=14
        )
        base.gyms = MyGyms(base.venues, clock)
        directory = SqlAlchemyVenueDirectoryRepository(factory)
        await directory.upsert_many([_entry(*_EIGER_ROW)], fetched_at=_EVENING)
        replay = cls(_Climber(base), clock)
        await replay.new_chat()
        return replay

    async def new_chat(self) -> None:
        base = self.ada.base
        chat = await base.conversations.create(self.ada.user_id, "EIGER", self.clock.now())
        base.conversation_id = chat.id

    async def say(
        self, turn: int, text: str, output: dict[str, Any], kind: str, sport: str | None = None
    ) -> ReplyDone:
        """Sends `text` at `turn` minutes into the evening; the router reads it as `kind`."""
        self.clock.at = _EVENING + timedelta(minutes=turn)
        self.ada.services = replace(self.ada.services, fast_router=_routed(kind, sport))
        return await self.ada.send(text, output, self.clock.at)

    async def batch(
        self, turn: int, message: str, output: dict[str, Any] | None = None
    ) -> StoredDraft:
        done = await self.say(
            turn, message, output or _EXTRACTED[message], "log_session", "climbing"
        )
        [draft] = done.drafts
        return draft

    async def arrive(self, *, corrected: bool) -> StoredClarification:
        """The turns before the first batch, up to the question whether to use the gym. The
        router reads the opener as a gym log, as it did in the recording, so an opener that code
        no longer reads as an arrival reaches exercise matching."""
        if corrected:
            await self._mistake()
            done = await self.say(1, _CORRECTION, {}, "chitchat")
        else:
            done = await self.say(0, _OPENER, _gym_log("lead climbing"), "log_session", "gym")
        [question] = done.clarifications
        assert question.purpose == "venue_proposal"
        return question

    async def _mistake(self) -> None:
        """The opener read as a gym log, as before #1026, with a shared exercise on its card."""
        async with self.ada.base.factory() as session:
            session.add(
                ExerciseOrm(
                    sport_id="gym",
                    source="wger",
                    source_ref=f"replay-{uuid4()}",
                    name="Lead climbing wall",
                    default_measure="reps",
                )
            )
            await session.commit()
        proposals = self.ada.services.venue_proposals
        self.ada.services = replace(self.ada.services, venue_proposals=None)
        done = await self.say(0, _OPENER, _gym_log("lead climbing"), "log_session", "gym")
        self.ada.services = replace(self.ada.services, venue_proposals=proposals)
        assert [question.purpose for question in done.clarifications] == ["exercise"]

    async def use_gym(self, question: StoredClarification) -> None:
        await answer_clarification(
            self.ada.user_id,
            question.id,
            ["confirm"],
            timezone="Europe/Warsaw",
            services=self.ada.services,
        )

    async def confirm(self, draft: StoredDraft) -> None:
        await confirm_draft(
            self.ada.user_id, draft.id, drafts=self.ada.base.drafts, clock=self.clock
        )

    async def run(self, *, corrected: bool) -> None:
        """The whole recording, both batches confirmed. The first one's output hears no kind, so
        its lead comes only from the confirmed arrival, which a later batch doesn't inherit."""
        await self.use_gym(await self.arrive(corrected=corrected))
        await self.confirm(await self.batch(2, _FIRST, _on_top_rope(_FIRST)))
        await self.confirm(await self.batch(3, _SECOND))

    async def sessions(self) -> Sequence[TrainingSessionOrm]:
        async with self.ada.base.factory() as session:
            found = await session.scalars(
                select(TrainingSessionOrm).where(TrainingSessionOrm.user_id == self.ada.user_id)
            )
            return found.all()

    async def gyms(self) -> Sequence[AthleteVenueOrm]:
        async with self.ada.base.factory() as session:
            found = await session.scalars(
                select(AthleteVenueOrm).where(AthleteVenueOrm.user_id == self.ada.user_id)
            )
            return found.all()

    async def sources(self) -> int:
        owner = TrainingSessionSourceOrm.user_id
        async with self.ada.base.factory() as session:
            return await session.scalar(select(func.count()).where(owner == self.ada.user_id)) or 0

    async def gym_drafts(self) -> list[str]:
        """The status of each draft the athlete has in the gym sport."""
        async with self.ada.base.factory() as session:
            found = await session.scalars(
                select(SessionDraftOrm.status).where(
                    SessionDraftOrm.user_id == self.ada.user_id, SessionDraftOrm.sport_id == "gym"
                )
            )
            return list(found.all())


# AC 1 (#1029)
@_PATHS
async def test_eiger_replay_writes_no_session_before_each_confirm(
    db_session_factory: Factory, corrected: bool
) -> None:
    replay = await _Replay.create(db_session_factory)

    await replay.use_gym(await replay.arrive(corrected=corrected))
    assert await replay.sessions() == []

    first = await replay.batch(2, _FIRST)
    assert await replay.sessions() == []
    await replay.confirm(first)
    [session] = await replay.sessions()

    second = await replay.batch(3, _SECOND)
    assert second.extends is not None
    assert second.extends.id == session.id
    assert [grade for grade, *_ in _climbs(second.draft.payload)] == ["Vi.1+", "vi.2", "vi.3"]
    [pending] = await replay.sessions()
    assert len(_climbs(pending.payload)) == 3
    await replay.confirm(second)

    await replay.confirm(first)
    await replay.confirm(second)
    [saved] = await replay.sessions()
    assert (len(_climbs(saved.payload)), await replay.sources()) == (6, 2)


# AC 2 (#1029)
@_PATHS
async def test_eiger_replay_reads_back_one_gym_and_six_lead_onsights(
    db_session_factory: Factory, corrected: bool
) -> None:
    replay = await _Replay.create(db_session_factory)

    await replay.run(corrected=corrected)

    [gym] = await replay.gyms()
    assert (gym.name, gym.disciplines) == ("Eiger", ["lead"])
    assert (gym.boulder_grading, gym.route_grading) == (None, None)
    [session] = await replay.sessions()
    assert (session.sport_id, session.occurred_on) == ("climbing", date(2026, 12, 27))
    assert session.athlete_venue_id == gym.id
    assert await replay.sources() == 2
    assert _climbs(session.payload) == _onsights("vi", "vi+", "vi.1", "Vi.1+", "vi.2", "vi.3")
    assert len(ClimbingPayload.model_validate(session.payload).activities) == 6


# AC 3 (#1029)
@_PATHS
async def test_eiger_replay_leaves_no_gym_exercise_or_alias(
    db_session_factory: Factory, corrected: bool
) -> None:
    replay = await _Replay.create(db_session_factory)

    await replay.run(corrected=corrected)

    owners = (ExerciseOrm.owner_user_id, ExerciseAliasOrm.user_id, GymExerciseEntryOrm.user_id)
    async with db_session_factory() as session:
        for owner in owners:
            found = await session.scalar(select(func.count()).where(owner == replay.ada.user_id))
            assert found == 0, str(owner)
    assert await replay.gym_drafts() == (["discarded"] if corrected else [])


# AC 3 (#1029)
async def test_eiger_replay_clean_path_never_matches_an_exercise(
    db_session_factory: Factory,
) -> None:
    replay = await _Replay.create(db_session_factory)

    await replay.run(corrected=False)

    assert (replay.matching.calls, replay.picker.asked) == (0, [])


# AC 4 (#1029)
@_PATHS
async def test_eiger_replay_cancelled_proposal_reaches_no_chat(
    db_session_factory: Factory, corrected: bool
) -> None:
    replay = await _Replay.create(db_session_factory)
    question = await replay.arrive(corrected=corrected)

    await abandon_clarification(replay.ada.user_id, question.id, services=replay.ada.services)

    assert (await replay.gyms(), await replay.sessions()) == ([], [])
    here = await replay.batch(2, _FIRST, _on_top_rope(_FIRST))
    await replay.new_chat()
    elsewhere = await replay.batch(3, _FIRST, _on_top_rope(_FIRST))
    for draft in (here, elsewhere):
        assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (None, None)
        assert {kind for _, kind, *_ in _climbs(draft.draft.payload)} == {"top_rope"}
    assert (await replay.gyms(), await replay.sessions()) == ([], [])


# AC 4 (#1029)
async def test_eiger_replay_confirmed_proposal_stays_in_its_chat(
    db_session_factory: Factory,
) -> None:
    replay = await _Replay.create(db_session_factory)
    await replay.use_gym(await replay.arrive(corrected=False))

    await replay.new_chat()

    base = replay.ada.base
    assert await base.clarifications.list_shown(replay.ada.user_id, base.conversation_id) == []
    draft = await replay.batch(2, _FIRST, _on_top_rope(_FIRST))
    assert draft.athlete_venue_id is None
    assert {kind for _, kind, *_ in _climbs(draft.draft.payload)} == {"top_rope"}


# AC 4 (#1029)
@_PATHS
async def test_eiger_replay_calls_only_the_scripted_gateway(
    db_session_factory: Factory, corrected: bool
) -> None:
    replay = await _Replay.create(db_session_factory)

    await replay.run(corrected=corrected)

    assert models.ALLOW_MODEL_REQUESTS is False
    # One extraction per batch, and the mistaken one the corrected path starts from.
    offered = [run["output_type"] for run in replay.ada.gateway.runs]
    # A template that may ask offers its question beside the extraction.
    extracted = [(o[0] if isinstance(o, tuple) else o).__name__ for o in offered]
    assert extracted == ["GymExtraction"] * corrected + ["ClimbingExtraction"] * 2
    assert replay.ada.gateway.streams == []
