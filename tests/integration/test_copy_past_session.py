"""PostgreSQL integration tests for copying a past gym session by date (ticket #953):
- AC1: Reuses `SqlAlchemyGymSessionReader.list_sessions_in_range`; user-scoped, gym-only.
- AC2: Round-trips all gym measures, machine settings, circuits/rounds, duration, RPE.
- AC3: Copied settled and `"Keep my name"` / typed-only entries never trigger EXERCISE_PURPOSE.
- AC4: Zero session rows written before confirm; confirm saves on target date with B16 continuity.
- AC5: Multiple sessions ask a choice card writing zero drafts/sessions before tap; answering
       creates a pre-settled copied draft.
"""

from collections.abc import Callable, Collection, Mapping
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.orm import AthleteMachineOrm, ExerciseOrm
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.gym_copy import GymPastSessionCopier
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.clarification import (
    ClarificationAnswered,
    SessionSettled,
    answer_clarification,
)
from ai_trainer.application.reply.copy_session import copy_past_session
from ai_trainer.application.reply.save import save
from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_OPTION_COPY_KEY,
    COPY_SESSION_PURPOSE,
    NEW_SESSION_OPTION,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    GYM_PAYLOAD_VERSION,
    Exercise,
    GymPayload,
    GymSet,
    Load,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, UserStatus
from tests.activity_support import STORES
from tests.chat_support import (
    MERGE_WINDOW,
    FailingDraftSettler,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedSafetyScreen,
)

_SOURCE_DAY = date(2026, 11, 6)
_TARGET_DAY = date(2027, 1, 15)
_SOURCE_MORNING = datetime(2026, 11, 6, 7, 30, tzinfo=UTC)  # 08:30 CET
_SOURCE_EVENING = datetime(2026, 11, 6, 17, 15, tzinfo=UTC)  # 18:15 CET
_TARGET_MORNING = datetime(2027, 1, 15, 7, 0, tzinfo=UTC)  # 08:00 CET
_TARGET_LATER = _TARGET_MORNING + timedelta(hours=3)


class _Clock:
    def __init__(self, at: datetime = _TARGET_LATER) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class _SpySettler(FailingDraftSettler):
    def __init__(self) -> None:
        self.settle_calls = 0
        self.next_question_calls = 0

    async def settle(
        self, user_id: UUID, payload: Mapping[str, JsonValue], *, pick: bool = True
    ) -> dict[str, JsonValue]:
        self.settle_calls += 1
        return dict(payload)

    async def next_question(
        self, user_id: UUID, payload: Mapping[str, JsonValue], *, settled: Collection[str] = ()
    ) -> Clarification | None:
        self.next_question_calls += 1
        return Clarification(
            question="Which exercise is this?",
            options=(ChoiceOption(id="keep", copy_key="keep"),),
            pending="log_session",
            subject="Bench",
        )


async def _create_user(factory: Callable[[], AsyncSession], suffix: str) -> UUID:
    users = SqlAlchemyUsersRepository(factory)
    user = await users.create(
        NewUser(
            sub=f"copy-sub-{suffix}-{uuid4()}",
            email=f"copy-{suffix}-{uuid4()}@example.com",
            name=f"Athlete {suffix}",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.id


def _services(
    factory: Callable[[], AsyncSession],
    user_id: UUID,
    clock: _Clock,
    *,
    settler: _SpySettler | None = None,
) -> tuple[
    ReplyServices,
    SqlAlchemyChatRepository,
    SqlAlchemySessionDraftRepository,
    SqlAlchemyGymSessionReader,
]:
    chat = SqlAlchemyChatRepository(factory)
    drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
    reader = SqlAlchemyGymSessionReader(factory)
    services = ReplyServices(
        chat=chat,
        conversations=SqlAlchemyConversationRepository(factory, clock=clock, retention_days=14),
        drafts=drafts,
        clarifications=SqlAlchemyClarificationRepository(factory),
        sessions=SqlAlchemyTrainingSessionRepository(factory, stores=STORES),
        sports=default_sport_registry(),
        profile=InMemoryProfile({user_id: [GYM_SPORT_ID, "climbing"]}),
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        clock=clock,
        history_turns=10,
        merge_window=MERGE_WINDOW,
        max_clarification_options=5,
        recent_sessions=10,
        settlers={GYM_SPORT_ID: settler} if settler is not None else {},
        copiers={GYM_SPORT_ID: GymPastSessionCopier(reader)},
    )
    return services, chat, drafts, reader


async def _save_confirmed_gym_session(
    factory: Callable[[], AsyncSession],
    user_id: UUID,
    *,
    occurred_on: date,
    logged_at: datetime,
    exercises: list[Exercise],
    duration_min: int | None = 50,
    rpe: int | None = 7,
) -> UUID:
    clock = _Clock(logged_at)
    conversations = SqlAlchemyConversationRepository(factory, clock=clock, retention_days=14)
    chat = SqlAlchemyChatRepository(factory)
    drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
    conv = await conversations.create(user_id, "Past gym", logged_at)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "gym session", logged_at)
    draft = SessionDraft(
        occurred_on=occurred_on,
        date_source="stated",
        timezone="Europe/Warsaw",
        duration_min=duration_min,
        rpe=rpe,
        payload=GymPayload(activities=exercises).model_dump(mode="json"),
    )
    stored = await drafts.add(
        user_id,
        conv.id,
        msg.id,
        GYM_SPORT_ID,
        draft,
        payload_version=GYM_PAYLOAD_VERSION,
        created_at=logged_at,
    )
    confirmed = await drafts.confirm(user_id, stored.id, confirmed_at=logged_at)
    assert confirmed.session_id is not None
    return confirmed.session_id


async def _save_confirmed_climbing_session(
    factory: Callable[[], AsyncSession],
    user_id: UUID,
    *,
    occurred_on: date,
    logged_at: datetime,
) -> UUID:
    clock = _Clock(logged_at)
    conversations = SqlAlchemyConversationRepository(factory, clock=clock, retention_days=14)
    chat = SqlAlchemyChatRepository(factory)
    drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
    conv = await conversations.create(user_id, "Past climb", logged_at)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "3 6A boulders", logged_at)
    draft = SessionDraft(
        occurred_on=occurred_on,
        date_source="stated",
        timezone="Europe/Warsaw",
        payload={
            "sport": "climbing",
            "activities": [
                {"kind": "boulder", "count": 3, "grade": {"original": "6A", "scale": "font"}}
            ],
        },
    )
    stored = await drafts.add(
        user_id, conv.id, msg.id, "climbing", draft, payload_version=1, created_at=logged_at
    )
    confirmed = await drafts.confirm(user_id, stored.id, confirmed_at=logged_at)
    assert confirmed.session_id is not None
    return confirmed.session_id


async def _count_rows(factory: Callable[[], AsyncSession], table: str, user_id: UUID) -> int:
    async with factory() as db:
        result = await db.execute(
            text(f"SELECT count(*) FROM {table} WHERE user_id = :uid"),
            {"uid": user_id},
        )
        return int(result.scalar_one())


async def test_copy_queries_only_authenticated_users_gym_sessions(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC1: Reuses `SqlAlchemyGymSessionReader.list_sessions_in_range` and isolates user + sport."""
    user_a = await _create_user(db_session_factory, "a")
    user_b = await _create_user(db_session_factory, "b")

    session_a = await _save_confirmed_gym_session(
        db_session_factory,
        user_a,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        exercises=[Exercise(name_as_typed="Bench press", measure="reps", sets=[GymSet(reps=8)])],
    )
    # Climbing session for user A on same date must be ignored.
    await _save_confirmed_climbing_session(
        db_session_factory, user_a, occurred_on=_SOURCE_DAY, logged_at=_SOURCE_EVENING
    )
    # Gym session for user B on same date must never leak to user A.
    await _save_confirmed_gym_session(
        db_session_factory,
        user_b,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        exercises=[Exercise(name_as_typed="Secret squat", measure="reps", sets=[GymSet(reps=5)])],
    )

    reader = SqlAlchemyGymSessionReader(db_session_factory)
    in_range = await reader.list_sessions_in_range(
        user_a, start_date=_SOURCE_DAY, end_date=_SOURCE_DAY
    )
    assert [s.span.id for s in in_range] == [session_a]

    copier = GymPastSessionCopier(reader)
    candidates = await copier.list_on_date(user_a, source_date=_SOURCE_DAY)
    assert [c.session_id for c in candidates] == [session_a]
    assert await copier.get_session(user_b, session_a) is None


async def test_copy_preserves_all_gym_measures_round_trip(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC2: Round-trips all gym measures, machine settings, circuits/rounds, duration, RPE."""
    user_id = await _create_user(db_session_factory, "measures")
    catalogue_id = uuid4()
    machine_id = uuid4()
    async with db_session_factory() as db:
        db.add(
            ExerciseOrm(
                id=catalogue_id,
                sport_id=GYM_SPORT_ID,
                owner_user_id=None,
                source="ai-trainer",
                source_ref=f"copy-test-{catalogue_id}",
                name="Dumbbell Bench Press",
                default_measure="load_reps",
                category="strength",
            )
        )
        db.add(
            AthleteMachineOrm(
                id=machine_id,
                user_id=user_id,
                label="Incline Bench 1",
                kind="bench",
                created_at=_SOURCE_MORNING,
                last_used_at=_SOURCE_MORNING,
            )
        )
        await db.commit()

    await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        duration_min=62,
        rpe=8,
        exercises=[
            Exercise(
                exercise_id=catalogue_id,
                name_as_typed="DB Bench",
                measure="load_reps",
                per_side=True,
                implements=2,
                rir=2,
                machine_id=machine_id,
                sets=[
                    GymSet(
                        reps=8,
                        load=Load(original="22.5 kg", value=22.5, unit="kg", kg=22.5),
                        incline_pct=15.0,
                    )
                ],
            ),
            Exercise(
                name_as_typed="Band pull-ups",
                measure="band_reps",
                sets=[GymSet(reps=10, band_label="red")],
            ),
            Exercise(
                name_as_typed="Erg rower",
                measure="distance_time",
                sets=[GymSet(duration_s=600, distance_m=2400.0, machine_level=5, watts=175)],
            ),
            Exercise(
                name_as_typed="KB swings",
                measure="reps",
                circuit=1,
                rounds=2,
                sets=[GymSet(reps=15), GymSet(reps=15)],
            ),
            Exercise(
                name_as_typed="Plank",
                measure="time",
                circuit=1,
                rounds=2,
                sets=[GymSet(duration_s=45), GymSet(duration_s=45)],
            ),
        ],
    )

    clock = _Clock(_TARGET_LATER)
    services, chat, drafts, reader = _services(db_session_factory, user_id, clock)
    conv = await services.conversations.create(user_id, "Copy chat", _TARGET_LATER)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "copy 6.11", _TARGET_LATER)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv.id,
        message=msg.text,
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_TARGET_LATER,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date="6.11",
        target_date=_TARGET_DAY,
        date_source="assumed_today",
        services=services,
    )
    done = await save(user_id, msg, [answer], services)
    [stored_draft] = done.drafts
    assert stored_draft.draft.copied_from == _SOURCE_DAY
    assert stored_draft.draft.occurred_on == _TARGET_DAY
    assert stored_draft.draft.duration_min == 62
    assert stored_draft.draft.rpe == 8

    confirmed = await drafts.confirm(user_id, stored_draft.id, confirmed_at=_TARGET_LATER)
    assert confirmed.session_id is not None
    reloaded = await reader.get_session(user_id, confirmed.session_id)
    assert reloaded is not None
    assert reloaded.span.occurred_on == _TARGET_DAY
    assert reloaded.duration_min == 62
    assert reloaded.rpe == 8
    assert len(reloaded.exercises) == 5
    assert reloaded.exercises[0].exercise_id == catalogue_id
    assert reloaded.exercises[0].per_side is True
    assert reloaded.exercises[0].implements == 2
    assert reloaded.exercises[0].rir == 2
    assert reloaded.exercises[0].machine_id == machine_id
    assert reloaded.exercises[0].sets[0].reps == 8
    assert reloaded.exercises[0].sets[0].load == Load(
        original="22.5 kg", value=22.5, unit="kg", kg=22.5
    )
    assert reloaded.exercises[0].sets[0].incline_pct == 15.0
    assert reloaded.labels["DB Bench"].name == "Dumbbell Bench Press"
    assert reloaded.exercises[1].sets[0].reps == 10
    assert reloaded.exercises[1].sets[0].band_label == "red"
    assert reloaded.exercises[2].sets[0].distance_m == 2400.0
    assert reloaded.exercises[2].sets[0].duration_s == 600
    assert reloaded.exercises[2].sets[0].machine_level == 5
    assert reloaded.exercises[2].sets[0].watts == 175
    assert reloaded.exercises[3].circuit == 1
    assert reloaded.exercises[3].rounds == 2
    assert [s.reps for s in reloaded.exercises[3].sets] == [15, 15]
    assert reloaded.exercises[4].circuit == 1
    assert reloaded.exercises[4].rounds == 2
    assert [s.duration_s for s in reloaded.exercises[4].sets] == [45, 45]


async def test_copied_keep_name_and_settled_entries_never_ask_exercise_question(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC3: Copied settled and typed-only/Keep-my-name entries never trigger EXERCISE_PURPOSE,
    including after answering a B16 same_session question."""
    user_id = await _create_user(db_session_factory, "presettled")
    catalogue_id = uuid4()
    async with db_session_factory() as db:
        db.add(
            ExerciseOrm(
                id=catalogue_id,
                sport_id=GYM_SPORT_ID,
                owner_user_id=None,
                source="ai-trainer",
                source_ref=f"presettled-{catalogue_id}",
                name="Barbell Squat",
                default_measure="load_reps",
                category="strength",
            )
        )
        await db.commit()

    # Source session on 6.11 with one settled exercise and one typed-only ("Keep my name") entry.
    await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        exercises=[
            Exercise(
                exercise_id=catalogue_id,
                name_as_typed="Squats",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=5,
                        load=Load(original="100 kg", value=100.0, unit="kg", kg=100.0),
                    )
                ],
            ),
            Exercise(
                exercise_id=None,
                name_as_typed="My weird shoulder drill",
                measure="reps",
                sets=[GymSet(reps=12)],
            ),
        ],
    )
    # Earlier session on target day outside merge window -> triggers B16 same_session question.
    await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_TARGET_DAY,
        logged_at=_TARGET_MORNING,
        exercises=[Exercise(name_as_typed="Warmup", measure="reps", sets=[GymSet(reps=10)])],
    )

    clock = _Clock(_TARGET_LATER)
    spy_settler = _SpySettler()
    services, chat, drafts, _ = _services(db_session_factory, user_id, clock, settler=spy_settler)
    conv = await services.conversations.create(user_id, "Copy chat", _TARGET_LATER)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "copy 6.11", _TARGET_LATER)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv.id,
        message=msg.text,
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_TARGET_LATER,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date="6.11",
        target_date=_TARGET_DAY,
        date_source="assumed_today",
        services=services,
    )
    done = await save(user_id, msg, [answer], services)
    assert spy_settler.settle_calls == 0
    assert spy_settler.next_question_calls == 0
    [same_session_q] = done.clarifications
    settled = await answer_clarification(
        user_id,
        same_session_q.id,
        [NEW_SESSION_OPTION],
        timezone="Europe/Warsaw",
        services=services,
    )
    assert isinstance(settled, SessionSettled)
    assert spy_settler.next_question_calls == 0

    shown = await services.clarifications.list_shown(user_id, conv.id)
    assert [q for q in shown if q.status == "open"] == []
    confirmed = await drafts.confirm(user_id, settled.draft.id, confirmed_at=_TARGET_LATER)
    assert confirmed.status == "confirmed"


async def test_copy_writes_nothing_before_confirm_and_saves_on_target_date_with_continuity(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC4: Zero session rows written before confirm; confirm saves on target date with B16
    same-session merge/choice continuity."""
    user_id = await _create_user(db_session_factory, "continuity")
    await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        exercises=[Exercise(name_as_typed="Deadlift", measure="reps", sets=[GymSet(reps=5)])],
    )
    # Earlier session on target day within merge window -> copied draft extends it.
    target_session_id = await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_TARGET_DAY,
        logged_at=_TARGET_MORNING,
        exercises=[Exercise(name_as_typed="Squat", measure="reps", sets=[GymSet(reps=5)])],
    )
    sessions_before = await _count_rows(db_session_factory, "training_sessions", user_id)

    within_window = _TARGET_MORNING + timedelta(minutes=10)
    clock = _Clock(within_window)
    services, chat, drafts, reader = _services(db_session_factory, user_id, clock)
    conv = await services.conversations.create(user_id, "Copy chat", within_window)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "copy 6.11", within_window)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv.id,
        message=msg.text,
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=within_window,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date="6.11",
        target_date=_TARGET_DAY,
        date_source="assumed_today",
        services=services,
    )
    done = await save(user_id, msg, [answer], services)
    [pending] = done.drafts
    # Nothing written to training_sessions before confirm.
    assert await _count_rows(db_session_factory, "training_sessions", user_id) == sessions_before
    assert pending.extends is not None
    assert pending.extends.id == target_session_id

    # Confirm merges into the target-day session.
    confirmed = await drafts.confirm(user_id, pending.id, confirmed_at=within_window)
    assert confirmed.session_id == target_session_id
    merged = await reader.get_session(user_id, target_session_id)
    assert merged is not None
    assert [e.name_as_typed for e in merged.exercises] == ["Squat", "Deadlift"]


async def test_answering_copy_choice_card_creates_pre_settled_draft(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC5 & ADR-0015 invariant 5: Multiple sessions on source date ask a choice card writing
    zero drafts and zero sessions before the tap; tapping creates the pre-settled copied draft."""
    user_id = await _create_user(db_session_factory, "multi")
    morning_id = await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_MORNING,
        exercises=[Exercise(name_as_typed="Bench", measure="reps", sets=[GymSet(reps=5)])],
    )
    evening_id = await _save_confirmed_gym_session(
        db_session_factory,
        user_id,
        occurred_on=_SOURCE_DAY,
        logged_at=_SOURCE_EVENING,
        exercises=[Exercise(name_as_typed="Deadlift", measure="reps", sets=[GymSet(reps=3)])],
    )
    drafts_before = await _count_rows(db_session_factory, "session_drafts", user_id)
    sessions_before = await _count_rows(db_session_factory, "training_sessions", user_id)

    clock = _Clock(_TARGET_LATER)
    spy_settler = _SpySettler()
    services, chat, drafts, _ = _services(db_session_factory, user_id, clock, settler=spy_settler)
    conv = await services.conversations.create(user_id, "Copy chat", _TARGET_LATER)
    msg = await chat.add(user_id, conv.id, ChatRole.USER, "copy 6.11", _TARGET_LATER)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv.id,
        message=msg.text,
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_TARGET_LATER,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date="6.11",
        target_date=_TARGET_DAY,
        date_source="assumed_today",
        services=services,
    )
    asked_done = await save(user_id, msg, [answer], services)
    assert asked_done.drafts == ()
    assert len(asked_done.clarifications) == 1
    [question] = asked_done.clarifications
    assert question.purpose == COPY_SESSION_PURPOSE
    assert [o.id for o in question.clarification.options] == [str(morning_id), str(evening_id)]
    assert all(o.copy_key == COPY_SESSION_OPTION_COPY_KEY for o in question.clarification.options)
    assert question.clarification.options[0].params == {"time": "08:30", "summary": "Bench"}
    assert question.clarification.options[1].params == {"time": "18:15", "summary": "Deadlift"}
    # ADR-0015 invariant 5: zero drafts and zero sessions written before the tap.
    assert await _count_rows(db_session_factory, "session_drafts", user_id) == drafts_before
    assert await _count_rows(db_session_factory, "training_sessions", user_id) == sessions_before

    # Tap the evening session.
    answered = await answer_clarification(
        user_id, question.id, [str(evening_id)], timezone="Europe/Warsaw", services=services
    )
    assert isinstance(answered, ClarificationAnswered)
    assert answered.clarification.status == "answered"
    assert len(answered.reply.drafts) == 1
    [copied_draft] = answered.reply.drafts
    assert copied_draft.draft.copied_from == _SOURCE_DAY
    assert copied_draft.draft.occurred_on == _TARGET_DAY
    assert spy_settler.settle_calls == 0
    assert spy_settler.next_question_calls == 0
    payload = GymPayload.model_validate(copied_draft.draft.payload)
    assert [e.name_as_typed for e in payload.activities] == ["Deadlift"]
    # Still zero new training_sessions before confirm.
    assert await _count_rows(db_session_factory, "training_sessions", user_id) == sessions_before

    confirmed = await drafts.confirm(user_id, copied_draft.id, confirmed_at=_TARGET_LATER)
    assert confirmed.session_id is not None
    assert (
        await _count_rows(db_session_factory, "training_sessions", user_id) == sessions_before + 1
    )
