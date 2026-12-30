"""Unit tests for copying a past gym session by date (ticket #953):
- European day-first and EN/PL natural date parsing with past rollover (AC2)
- Full gym payload preservation on copied drafts (AC2)
- Pre-settled copied drafts skipping exercise clarification (AC3)
- Disambiguation choice card with time and pure-data summary/extra params (AC5)
- Not-found and gym-only fallback replies with zero model calls (AC6)
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.application.gym_copy import GymPastSessionCopier, build_copied_gym_draft
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply import SessionSettled
from ai_trainer.application.reply.clarification import (
    ClarificationAnswered,
    answer_clarification,
)
from ai_trainer.application.reply.copy_session import copy_past_session
from ai_trainer.application.reply.save import save
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_GYM_ONLY_TEMPLATE_ID,
    COPY_SESSION_NOT_FOUND_TEMPLATE_ID,
    COPY_SESSION_OPTION_COPY_KEY,
    COPY_SESSION_PURPOSE,
    COPY_SESSION_QUESTION_TEMPLATE_ID,
    NEW_SESSION_OPTION,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    UnknownOptionError,
)
from ai_trainer.domain.copy_date import parse_past_date
from ai_trainer.domain.exercises import ExerciseLabel
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    GYM_PAYLOAD_VERSION,
    Exercise,
    GymPayload,
    GymSet,
    Load,
)
from ai_trainer.domain.training import SessionDraft, SessionSpan
from tests.chat_support import (
    COPY_SESSION_GYM_ONLY_TEXT,
    COPY_SESSION_NOT_FOUND_TEXT,
    COPY_SESSION_QUESTION_TEXT,
    DRAFT_READY_TEXT,
    FailingDraftSettler,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    InMemoryTrainingSessions,
    ScriptedConversation,
    reply_services,
)


class _InMemoryGymReader:
    """In-memory `_GymSessionCopyReader` for unit tests."""

    def __init__(self, sessions: Sequence[tuple[UUID, StoredGymSession]] = ()) -> None:
        self._sessions = list(sessions)

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        return [s for owner, s in self._sessions if owner == user_id]

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        return next(
            (s for owner, s in self._sessions if owner == user_id and s.span.id == session_id),
            None,
        )

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        return [
            s
            for owner, s in self._sessions
            if owner == user_id and start_date <= s.span.occurred_on <= end_date
        ]


class _SpySettler(FailingDraftSettler):
    """Records whether `settle` or `next_question` was called."""

    def __init__(self) -> None:
        self.settle_calls = 0
        self.next_question_calls = 0

    async def settle(
        self, user_id: UUID, draft: SessionDraft, *, pick: bool = True
    ) -> SessionDraft:
        self.settle_calls += 1
        return draft

    async def next_question(
        self, user_id: UUID, draft: SessionDraft, *, settled: Collection[str] = ()
    ) -> Clarification | None:
        self.next_question_calls += 1
        return Clarification(
            question="Which exercise is this?",
            options=(ChoiceOption(id="keep", copy_key="keep"),),
            pending="log_session",
            subject="Bench press",
        )


def _reply_context(user_id: UUID, conversation_id: UUID, now: datetime) -> ReplyContext:
    return ReplyContext(
        user_id=user_id,
        conversation_id=conversation_id,
        message="copy my gym session from 6.11",
        history=(),
        athlete_sports=(GYM_SPORT_ID, "climbing"),
        goals=(),
        now=now,
        timezone="Europe/Warsaw",
    )


def _stored_session(
    *,
    occurred_on: date,
    logged_at: datetime,
    exercises: tuple[Exercise, ...],
    labels: Mapping[str, ExerciseLabel] | None = None,
    duration_min: int | None = 55,
    rpe: int | None = 8,
) -> StoredGymSession:
    return StoredGymSession(
        span=SessionSpan(
            id=uuid4(),
            occurred_on=occurred_on,
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        exercises=exercises,
        labels=dict(labels or {}),
        duration_min=duration_min,
        rpe=rpe,
    )


@pytest.mark.parametrize(
    ("text", "today", "expected"),
    [
        # AC2: partial European day-first rolls back across year boundary
        pytest.param("6.11", date(2027, 1, 15), date(2026, 11, 6), id="day-first-dot-rollover"),
        pytest.param("06.11", date(2027, 1, 15), date(2026, 11, 6), id="day-first-padded"),
        pytest.param("6/11", date(2027, 1, 15), date(2026, 11, 6), id="day-first-slash"),
        pytest.param("6-11", date(2027, 1, 15), date(2026, 11, 6), id="day-first-dash"),
        pytest.param("6.11", date(2026, 11, 6), date(2025, 11, 6), id="same-day-rolls-back-year"),
        pytest.param("6.11", date(2026, 11, 7), date(2026, 11, 6), id="earlier-same-year"),
        pytest.param("29.02", date(2026, 3, 1), date(2024, 2, 29), id="leap-day-rolls-back"),
        pytest.param("29.02", date(2024, 2, 29), date(2020, 2, 29), id="leap-day-on-leap-day"),
        # Full numeric and ISO
        pytest.param("6.11.2026", date(2027, 1, 15), date(2026, 11, 6), id="full-dmy-4digit"),
        pytest.param("6.11.26", date(2027, 1, 15), date(2026, 11, 6), id="full-dmy-2digit"),
        pytest.param("2026-11-06", date(2027, 1, 15), date(2026, 11, 6), id="iso-date"),
        # Relative English & Polish
        pytest.param("yesterday", date(2027, 1, 15), date(2027, 1, 14), id="en-yesterday"),
        pytest.param(
            "day before yesterday", date(2027, 1, 15), date(2027, 1, 13), id="en-day-before"
        ),
        pytest.param("wczoraj", date(2027, 1, 15), date(2027, 1, 14), id="pl-wczoraj"),
        pytest.param("przedwczoraj", date(2027, 1, 15), date(2027, 1, 13), id="pl-przedwczoraj"),
        # Natural English
        pytest.param("6 November", date(2027, 1, 15), date(2026, 11, 6), id="en-day-month"),
        pytest.param(
            "6th of November", date(2027, 1, 15), date(2026, 11, 6), id="en-ordinal-of-month"
        ),
        pytest.param("6 Nov", date(2027, 1, 15), date(2026, 11, 6), id="en-day-short-month"),
        pytest.param("November 6", date(2027, 1, 15), date(2026, 11, 6), id="en-month-day"),
        pytest.param(
            "Nov 6th 2025", date(2027, 1, 15), date(2025, 11, 6), id="en-month-ordinal-year"
        ),
        pytest.param(
            "Nov 6, 2026", date(2027, 1, 15), date(2026, 11, 6), id="en-month-day-comma-year"
        ),
        pytest.param(
            "November 6, 2026",
            date(2027, 1, 15),
            date(2026, 11, 6),
            id="en-full-month-day-comma-year",
        ),
        pytest.param(
            "6 November, 2026",
            date(2027, 1, 15),
            date(2026, 11, 6),
            id="en-day-month-comma-year",
        ),
        # Natural Polish (nominative, genitive, with and without diacritics)
        pytest.param("6 listopada", date(2027, 1, 15), date(2026, 11, 6), id="pl-genitive"),
        pytest.param("6. listopada", date(2027, 1, 15), date(2026, 11, 6), id="pl-ordinal-dot"),
        pytest.param("6 listopad", date(2027, 1, 15), date(2026, 11, 6), id="pl-nominative"),
        pytest.param("6 lis", date(2027, 1, 15), date(2026, 11, 6), id="pl-abbrev"),
        pytest.param(
            "6 października", date(2027, 1, 15), date(2026, 10, 6), id="pl-diacritics-genitive"
        ),
        pytest.param(
            "6 pazdziernika 2025", date(2027, 1, 15), date(2025, 10, 6), id="pl-ascii-year"
        ),
        # Invalid calendar dates and unrecognised input
        pytest.param("31.02", date(2027, 1, 15), None, id="invalid-feb-31"),
        pytest.param("32.11", date(2027, 1, 15), None, id="invalid-nov-32"),
        pytest.param("2026-02-29", date(2027, 1, 15), None, id="invalid-non-leap-iso"),
        pytest.param("not a date", date(2027, 1, 15), None, id="invalid-garbage"),
        pytest.param("", date(2027, 1, 15), None, id="empty"),
    ],
)
def test_parse_past_date_european_english_and_polish_rollover(
    text: str, today: date, expected: date | None
) -> None:
    assert parse_past_date(text, today=today) == expected


def test_build_copied_gym_draft_preserves_all_measures_and_metadata() -> None:
    ex_id = uuid4()
    machine_id = uuid4()
    exercises = (
        Exercise(
            exercise_id=ex_id,
            name_as_typed="DB Bench",
            measure="load_reps",
            per_side=True,
            implements=2,
            rir=2,
            machine_id=machine_id,
            sets=[
                GymSet(
                    reps=8,
                    load=Load(original="20 kg", value=20.0, unit="kg", kg=20.0),
                    incline_pct=15.0,
                )
            ],
        ),
        Exercise(
            name_as_typed="Pull-ups",
            measure="band_reps",
            sets=[GymSet(reps=10, band_label="red")],
        ),
        Exercise(
            name_as_typed="Rowing machine",
            measure="distance_time",
            sets=[
                GymSet(duration_s=600, distance_m=2500.0, machine_level=6, watts=180),
            ],
        ),
        Exercise(
            name_as_typed="Kettlebell swings",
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
    )
    stored = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=exercises,
        labels={"DB Bench": ExerciseLabel(name="Dumbbell Bench Press")},
        duration_min=65,
        rpe=8,
    )

    draft = build_copied_gym_draft(
        stored,
        target_date=date(2027, 1, 15),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
    )

    assert draft.occurred_on == date(2027, 1, 15)
    assert draft.date_source == "assumed_today"
    assert draft.timezone == "Europe/Warsaw"
    assert draft.copied_from == date(2026, 11, 6)
    assert draft.duration_min == 65
    assert draft.rpe == 8
    payload = GymPayload.model_validate(draft.payload)
    assert len(payload.activities) == 5
    assert payload.activities[0].exercise_id == ex_id
    assert payload.activities[0].per_side is True
    assert payload.activities[0].implements == 2
    assert payload.activities[0].rir == 2
    assert payload.activities[0].machine_id == machine_id
    assert payload.activities[0].sets[0].incline_pct == 15.0
    assert payload.activities[0].sets[0].load == Load(
        original="20 kg", value=20.0, unit="kg", kg=20.0
    )
    assert payload.activities[1].sets[0].band_label == "red"
    assert payload.activities[2].sets[0].distance_m == 2500.0
    assert payload.activities[2].sets[0].duration_s == 600
    assert payload.activities[2].sets[0].machine_level == 6
    assert payload.activities[2].sets[0].watts == 180
    assert payload.activities[3].circuit == 1
    assert payload.activities[3].rounds == 2
    assert payload.activities[4].circuit == 1
    assert payload.activities[4].rounds == 2


async def test_copied_draft_is_pre_settled_and_skips_exercise_clarification() -> None:
    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    message = await chat.add(
        user_id, conversation_id, ChatRole.USER, "copy my gym session from 6.11", now
    )
    settled_id = uuid4()
    stored = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=(
            Exercise(
                exercise_id=settled_id,
                name_as_typed="Bench",
                measure="load_reps",
                sets=[GymSet(reps=5, load=Load(original="80 kg", value=80.0, unit="kg", kg=80.0))],
            ),
            Exercise(
                exercise_id=None,
                name_as_typed="My custom stretch",
                measure="time",
                sets=[GymSet(duration_s=60)],
            ),
        ),
    )
    spy_settler = _SpySettler()
    sessions = InMemoryTrainingSessions()
    # Earlier same-day session outside merge window triggers B16 same_session question.
    earlier_id = uuid4()
    earlier_span = SessionSpan(
        id=earlier_id,
        occurred_on=date(2027, 1, 15),
        first_logged_at=datetime(2027, 1, 15, 6, 0, tzinfo=UTC),
        last_logged_at=datetime(2027, 1, 15, 6, 30, tzinfo=UTC),
    )
    sessions.latest[(user_id, GYM_SPORT_ID)] = earlier_span
    drafts = InMemoryDraftRepository()
    drafts.spans[earlier_id] = earlier_span
    clarifications = InMemoryClarificationRepository()
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        settlers={GYM_SPORT_ID: spy_settler},
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader([(user_id, stored)]))},
    )

    answer = await copy_past_session(
        _reply_context(user_id, conversation_id, now),
        sport_id=GYM_SPORT_ID,
        source_date=date(2026, 11, 6),
        services=services,
    )

    assert answer.pre_settled is True
    assert answer.text == DRAFT_READY_TEXT
    assert answer.draft is not None
    sport_id, draft, payload_version = answer.draft
    assert sport_id == GYM_SPORT_ID
    assert payload_version == GYM_PAYLOAD_VERSION
    assert draft.copied_from == date(2026, 11, 6)

    done = await save(user_id, message, [answer], services)
    assert len(done.drafts) == 1
    assert spy_settler.settle_calls == 0
    assert spy_settler.next_question_calls == 0
    # Answering the same_session question still never triggers EXERCISE_PURPOSE.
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
    assert [q for q in clarifications.all_of(user_id) if q.status == "open"] == []


async def test_multiple_sessions_return_choice_card_with_time_and_summary() -> None:
    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    morning = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 7, 15, tzinfo=UTC),  # 08:15 CET
        exercises=(
            Exercise(name_as_typed="squat", measure="reps", sets=[GymSet(reps=5)]),
            Exercise(name_as_typed="bench", measure="reps", sets=[GymSet(reps=5)]),
            Exercise(name_as_typed="row", measure="reps", sets=[GymSet(reps=8)]),
            Exercise(name_as_typed="plank", measure="time", sets=[GymSet(duration_s=60)]),
            Exercise(name_as_typed="curls", measure="reps", sets=[GymSet(reps=12)]),
        ),
        labels={"squat": ExerciseLabel(name="Barbell Squat")},
    )
    evening = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 17, 30, tzinfo=UTC),  # 18:30 CET
        exercises=(
            Exercise(name_as_typed="Deadlift", measure="reps", sets=[GymSet(reps=3)]),
            Exercise(name_as_typed="Pull-ups", measure="reps", sets=[GymSet(reps=8)]),
        ),
    )
    # Degenerate empty session is ignored.
    empty = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 12, 0, tzinfo=UTC),
        exercises=(),
    )
    services = reply_services(
        chat,
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, evening), (user_id, morning), (user_id, empty)])
            )
        },
    )

    answer = await copy_past_session(
        _reply_context(user_id, conversation_id, now),
        sport_id=GYM_SPORT_ID,
        source_date=date(2026, 11, 6),
        target_date=date(2027, 1, 15),
        date_source="assumed_today",
        services=services,
    )

    assert answer.draft is None
    assert answer.text == COPY_SESSION_QUESTION_TEXT
    assert answer.template.id == COPY_SESSION_QUESTION_TEMPLATE_ID
    assert answer.question_purpose == COPY_SESSION_PURPOSE
    assert answer.question is not None
    assert answer.question.allow_free_text is True
    assert answer.question.sport == GYM_SPORT_ID
    assert answer.question.context == {
        "source_date": "2026-11-06",
        "target_date": "2027-01-15",
        "date_source": "assumed_today",
    }
    assert len(answer.question.options) == 2
    first, second = answer.question.options
    assert first.id == str(morning.span.id)
    assert first.copy_key == COPY_SESSION_OPTION_COPY_KEY
    assert first.params == {"time": "08:15", "summary": "Barbell Squat, bench, row", "extra": "2"}
    assert second.id == str(evening.span.id)
    assert second.copy_key == COPY_SESSION_OPTION_COPY_KEY
    assert second.params == {"time": "18:30", "summary": "Deadlift, Pull-ups"}


async def test_no_matching_session_returns_not_found_and_non_gym_returns_gym_only_fallback() -> (
    None
):
    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    other_day = _stored_session(
        occurred_on=date(2026, 11, 5),
        logged_at=datetime(2026, 11, 5, 17, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Bench", measure="reps", sets=[GymSet(reps=5)]),),
    )
    conversation = ScriptedConversation()
    services = reply_services(
        chat,
        conversation=conversation,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader([(user_id, other_day)]))},
    )
    ctx = _reply_context(user_id, conversation_id, now)

    not_found = await copy_past_session(
        ctx, sport_id=GYM_SPORT_ID, source_date=date(2026, 11, 6), services=services
    )
    assert not_found.draft is None
    assert not_found.question is None
    assert not_found.text == COPY_SESSION_NOT_FOUND_TEXT
    assert not_found.template.id == COPY_SESSION_NOT_FOUND_TEMPLATE_ID

    gym_only = await copy_past_session(
        ctx, sport_id="climbing", source_date=date(2026, 11, 6), services=services
    )
    assert gym_only.draft is None
    assert gym_only.question is None
    assert gym_only.text == COPY_SESSION_GYM_ONLY_TEXT
    assert gym_only.template.id == COPY_SESSION_GYM_ONLY_TEMPLATE_ID

    # Neither path made any LLM call.
    assert conversation.routed == []
    assert conversation.extracted == []
    assert conversation.chitchatted == []


async def test_answer_copy_session_handles_deleted_session_and_invalid_context() -> None:
    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    message = await chat.add(
        user_id, conversation_id, ChatRole.USER, "copy my gym session from 6.11", now
    )
    missing_id = uuid4()
    other_id = uuid4()
    clarifications = InMemoryClarificationRepository()
    services = reply_services(
        chat,
        clarifications=clarifications,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader())},
    )

    # Deleted session between ask and tap -> explicit not_found reply, no draft.
    q_deleted = await clarifications.add(
        user_id,
        conversation_id,
        message.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question=COPY_SESSION_QUESTION_TEXT,
            options=(
                ChoiceOption(id=str(missing_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
                ChoiceOption(id=str(other_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
            context={
                "source_date": "2026-11-06",
                "target_date": "2027-01-15",
                "date_source": "assumed_today",
            },
        ),
        created_at=now,
    )
    answered = await answer_clarification(
        user_id, q_deleted.id, [str(missing_id)], timezone="Europe/Warsaw", services=services
    )
    assert isinstance(answered, ClarificationAnswered)
    assert answered.reply.drafts == ()
    assert answered.reply.messages[0].template_id == COPY_SESSION_NOT_FOUND_TEMPLATE_ID

    # Unknown option ID -> UnknownOptionError.
    q_bad_opt = await clarifications.add(
        user_id,
        conversation_id,
        message.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question=COPY_SESSION_QUESTION_TEXT,
            options=(
                ChoiceOption(id="not-a-uuid", copy_key=COPY_SESSION_OPTION_COPY_KEY),
                ChoiceOption(id=str(other_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
            context={
                "source_date": "2026-11-06",
                "target_date": "2027-01-15",
                "date_source": "assumed_today",
            },
        ),
        created_at=now,
    )
    with pytest.raises(UnknownOptionError):
        await answer_clarification(
            user_id, q_bad_opt.id, ["not-a-uuid"], timezone="Europe/Warsaw", services=services
        )

    # Missing copier or malformed context -> ClarificationNotFoundError.
    q_no_copier = await clarifications.add(
        user_id,
        conversation_id,
        message.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question=COPY_SESSION_QUESTION_TEXT,
            options=(
                ChoiceOption(id=str(missing_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
                ChoiceOption(id=str(other_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
            ),
            pending="log_session",
            sport="climbing",
            context={"target_date": "2027-01-15", "date_source": "assumed_today"},
        ),
        created_at=now,
    )
    with pytest.raises(ClarificationNotFoundError):
        await answer_clarification(
            user_id, q_no_copier.id, [str(missing_id)], timezone="Europe/Warsaw", services=services
        )

    bad_contexts: tuple[dict[str, JsonValue], ...] = (
        {"target_date": "bad-date", "date_source": "assumed_today"},
        {"date_source": "assumed_today"},
        {"target_date": "2027-01-15", "date_source": "unknown"},
    )
    for bad_context in bad_contexts:
        q_bad_ctx = await clarifications.add(
            user_id,
            conversation_id,
            message.id,
            COPY_SESSION_PURPOSE,
            Clarification(
                question=COPY_SESSION_QUESTION_TEXT,
                options=(
                    ChoiceOption(id=str(missing_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
                    ChoiceOption(id=str(other_id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
                ),
                pending="log_session",
                sport=GYM_SPORT_ID,
                context=bad_context,
            ),
            created_at=now,
        )
        with pytest.raises(ClarificationNotFoundError):
            await answer_clarification(
                user_id,
                q_bad_ctx.id,
                [str(missing_id)],
                timezone="Europe/Warsaw",
                services=services,
            )


def test_llm_conversation_loads_copy_session_fixed_replies() -> None:
    from pathlib import Path
    from typing import cast

    from ai_trainer.application.ports.llm_gateway import LlmGatewayPort
    from ai_trainer.domain.sports.registry import default_sport_registry
    from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry

    prompts_root = Path(__file__).resolve().parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
    sports = default_sport_registry()
    conversation = LlmConversation(
        registry=build_prompt_registry(prompts_root, sports),
        gateway=cast(LlmGatewayPort, object()),
        sports=sports,
        router_model="test",
        chitchat_model="test",
        extract_model="test",
        answer_model="test",
        history_turns=5,
    )

    q = conversation.copy_session_question()
    nf = conversation.copy_session_not_found()
    go = conversation.copy_session_gym_only()
    assert q.template.id == COPY_SESSION_QUESTION_TEMPLATE_ID
    assert q.text.strip()
    assert nf.template.id == COPY_SESSION_NOT_FOUND_TEMPLATE_ID
    assert nf.text.strip()
    assert go.template.id == COPY_SESSION_GYM_ONLY_TEMPLATE_ID
    assert go.text.strip()


async def test_copied_draft_attaches_card_and_disables_sport_switch() -> None:
    """AC4 & code review: copied drafts use SESSION_COPIED_TEMPLATE_ID so draft_cards()
    renders the card with Confirm/Edit/Discard and disables sport switching."""
    from ai_trainer.application.reply.change_sport import sports_to_switch_to
    from ai_trainer.domain.training import SESSION_COPIED_TEMPLATE_ID
    from ai_trainer.web.drafts import draft_cards

    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    source = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Squat", measure="reps", sets=[GymSet(reps=5)]),),
    )
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    reader = _InMemoryGymReader([(user_id, source)])
    services = reply_services(
        chat,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(reader)},
    )
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "copy 6.11", now)
    answer = await copy_past_session(
        _reply_context(user_id, conv_id, now),
        sport_id=GYM_SPORT_ID,
        source_date=date(2026, 11, 6),
        services=services,
    )
    assert answer.template.id == SESSION_COPIED_TEMPLATE_ID
    done = await save(user_id, msg, [answer], services)
    [assistant_msg] = done.messages
    [stored_draft] = done.drafts
    assert assistant_msg.template_id == SESSION_COPIED_TEMPLATE_ID
    assert stored_draft.template_id == SESSION_COPIED_TEMPLATE_ID

    cards = draft_cards(
        [msg, assistant_msg],
        [stored_draft],
        sports=services.sports,
        today=date(2027, 1, 15),
        athlete_sports=(GYM_SPORT_ID, "climbing"),
    )
    assert assistant_msg.id in cards
    assert len(cards[assistant_msg.id]) == 1
    assert cards[assistant_msg.id][0].draft.id == stored_draft.id
    assert cards[assistant_msg.id][0].switch_to == ()
    assert (
        sports_to_switch_to(
            (GYM_SPORT_ID, "climbing"),
            GYM_SPORT_ID,
            services.sports,
            template_id=SESSION_COPIED_TEMPLATE_ID,
        )
        == ()
    )


def test_copy_session_choice_card_template_renders_time_summary_and_extra() -> None:
    """AC5 & code review: copy_session_option renders time, summary, and optional extra count
    in choice_card.html without leaking raw session UUIDs."""
    from pathlib import Path

    from jinja2 import Environment, FileSystemLoader

    templates_dir = Path(__file__).resolve().parents[2] / "src" / "ai_trainer" / "web" / "templates"
    env = Environment(loader=FileSystemLoader(str(templates_dir)), autoescape=True)
    tmpl = env.from_string(
        '{% from "components/choice_card.html" import option_label, option_hint %}'
        "{{ option_label(opt) }}|{{ option_hint(opt) }}"
    )
    opt_plain = ChoiceOption(
        id=str(uuid4()),
        copy_key=COPY_SESSION_OPTION_COPY_KEY,
        params={"time": "09:00", "summary": "Bench Press, Squat"},
    )
    opt_extra = ChoiceOption(
        id=str(uuid4()),
        copy_key=COPY_SESSION_OPTION_COPY_KEY,
        params={"time": "18:30", "summary": "Deadlift, Row, Pull-up", "extra": "2"},
    )

    rendered_plain = tmpl.render(opt=opt_plain)
    rendered_extra = tmpl.render(opt=opt_extra)
    assert rendered_plain == "Session at 09:00|Bench Press, Squat"
    assert rendered_extra == "Session at 18:30|Deadlift, Row, Pull-up (+2 more)"
    assert opt_plain.id not in rendered_plain
    assert opt_extra.id not in rendered_extra


async def test_copy_past_session_resolves_string_dates_and_handles_invalid_date() -> None:
    """AC2: copy_past_session accepts natural/numeric date strings via parse_past_date + Clock,
    and returns copy_session_not_found on unparseable dates."""
    user_id = uuid4()
    now = datetime(2027, 1, 15, 10, 0, tzinfo=UTC)
    source = _stored_session(
        occurred_on=date(2026, 11, 6),
        logged_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
        exercises=(
            Exercise(
                name_as_typed="Bench",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=6,
                        load=Load(original="80 kg", value=80.0, unit="kg", kg=80.0),
                    )
                ],
            ),
        ),
    )
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    services = reply_services(
        chat,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader([(user_id, source)]))},
    )

    answer = await copy_past_session(
        _reply_context(user_id, conv_id, now),
        sport_id=GYM_SPORT_ID,
        source_date="6.11",
        services=services,
    )
    assert answer.draft is not None
    _, draft, _ = answer.draft
    assert draft.copied_from == date(2026, 11, 6)
    payload = GymPayload.model_validate(draft.payload)
    assert payload.activities[0].sets[0].load == Load(
        original="80 kg", value=80.0, unit="kg", kg=80.0
    )

    invalid = await copy_past_session(
        _reply_context(user_id, conv_id, now),
        sport_id=GYM_SPORT_ID,
        source_date="31.02",
        services=services,
    )
    assert invalid.draft is None
    assert invalid.template.id == COPY_SESSION_NOT_FOUND_TEMPLATE_ID
