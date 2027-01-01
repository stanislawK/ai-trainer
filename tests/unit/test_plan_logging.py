"""Unit tests for PlanLoggingService and sport prefill_draft_payload hooks (ticket #1083)."""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.plan_logging import PlanLoggingService
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation
from ai_trainer.domain.exercise_simple_texts import (
    CardHowtoSource,
    SimpleTextStatus,
    StoredSimpleText,
    source_sha256,
)
from ai_trainer.domain.exercises import ExerciseDetail
from ai_trainer.domain.media import MediaAsset, MediaDelivery, MediaKind, MediaRights
from ai_trainer.domain.plans import (
    DifficultyFeedback,
    LinkableSession,
    PlanSession,
    PlanSessionDetail,
    PlanSessionNotFoundError,
)
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.domain.training import (
    PLAN_LOGGED_TEMPLATE_ID,
    SessionDraft,
    SessionNotFoundError,
    StoredDraft,
)

NOW = datetime(2027, 4, 15, 10, 0, tzinfo=UTC)
USER_A = UUID("00000000-0000-0000-0000-000000000001")
USER_B = UUID("00000000-0000-0000-0000-000000000002")
EX_SQUAT = UUID("11111111-1111-1111-1111-111111111111")
EX_ROW = UUID("22222222-2222-2222-2222-222222222222")
EX_ALT = UUID("33333333-3333-3333-3333-333333333333")


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class FakeConversations:
    def __init__(self) -> None:
        self.created: list[Conversation] = []

    async def create(self, user_id: UUID, title: str | None, now: datetime) -> Conversation:
        conv = Conversation(
            id=uuid4(),
            title=title,
            created_at=now,
            last_message_at=now,
        )
        self.created.append(conv)
        return conv

    async def get(self, user_id: UUID, conversation_id: UUID) -> Conversation | None:
        return None

    async def list_recent(self, user_id: UUID, limit: int) -> Sequence[Conversation]:
        return ()

    async def touch(self, user_id: UUID, conversation_id: UUID, when: datetime) -> None:
        pass

    async def purge_before(self, cutoff: datetime) -> int:
        return 0


class FakeChat:
    def __init__(self) -> None:
        self.messages: list[ChatMessage] = []

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        role: ChatRole,
        text: str,
        created_at: datetime,
        *,
        sports: Sequence[str] = (),
        template_id: str | None = None,
        template_version: int | None = None,
        sources: Sequence[object] = (),
    ) -> ChatMessage:
        msg = ChatMessage(
            id=uuid4(),
            conversation_id=conversation_id,
            role=role,
            text=text,
            created_at=created_at,
            sports=tuple(sports),
            template_id=template_id,
            template_version=template_version,
        )
        self.messages.append(msg)
        return msg

    async def get(self, user_id: UUID, message_id: UUID) -> ChatMessage | None:
        return None

    async def list_recent(
        self, user_id: UUID, conversation_id: UUID, limit: int
    ) -> Sequence[ChatMessage]:
        return ()

    async def list_before(
        self, user_id: UUID, before: ChatMessage, limit: int
    ) -> Sequence[ChatMessage]:
        return ()

    async def list_replies(self, user_id: UUID, to: ChatMessage) -> Sequence[ChatMessage]:
        return ()

    async def replace_part(
        self,
        user_id: UUID,
        message_id: UUID,
        *,
        expected_template_id: str,
        text: str,
        template_id: str,
        template_version: int,
    ) -> ChatMessage | None:
        return None


class FakeDrafts:
    def __init__(self) -> None:
        self.added: list[StoredDraft] = []

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        sport_id: str,
        draft: SessionDraft,
        *,
        payload_version: int,
        created_at: datetime,
        extends_session_id: UUID | None = None,
        athlete_venue_id: UUID | None = None,
        asks: object | None = None,
        template_id: str | None = None,
        template_version: int | None = None,
        plan_session_id: UUID | None = None,
    ) -> StoredDraft:
        stored = StoredDraft(
            id=uuid4(),
            conversation_id=conversation_id,
            message_id=message_id,
            sport_id=sport_id,
            draft=draft,
            payload_version=payload_version,
            status="pending",
            template_id=template_id,
            template_version=template_version,
            athlete_venue_id=athlete_venue_id,
            plan_session_id=plan_session_id,
            created_at=created_at,
        )
        self.added.append(stored)
        return stored


class FakePlanLoggingRepo:
    def __init__(
        self,
        *,
        details: dict[tuple[UUID, UUID], PlanSessionDetail] | None = None,
        logged_sessions: dict[UUID, list[tuple[LinkableSession, UUID | None]]] | None = None,
    ) -> None:
        self.details: dict[tuple[UUID, UUID], PlanSessionDetail] = dict(details or {})
        # user_id -> list of (LinkableSession, linked_plan_session_id)
        self.logged_sessions: dict[UUID, list[tuple[LinkableSession, UUID | None]]] = dict(
            logged_sessions or {}
        )

    async def get_session_detail(self, user_id: UUID, plan_session_id: UUID) -> PlanSessionDetail:
        detail = self.details.get((user_id, plan_session_id))
        if detail is None:
            raise PlanSessionNotFoundError(plan_session_id)
        return detail

    async def set_difficulty_feedback(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        difficulty: DifficultyFeedback | None,
    ) -> PlanSession:
        detail = self.details.get((user_id, plan_session_id))
        if detail is None:
            raise PlanSessionNotFoundError(plan_session_id)
        updated_session = detail.session.model_copy(update={"difficulty_feedback": difficulty})
        self.details[(user_id, plan_session_id)] = detail.model_copy(
            update={"session": updated_session}
        )
        return updated_session

    async def list_linkable_sessions(
        self,
        user_id: UUID,
        *,
        sport_id: str,
        since: date,
        limit: int = 10,
    ) -> Sequence[LinkableSession]:
        matches = [
            sess
            for sess, linked_plan_id in self.logged_sessions.get(user_id, [])
            if sess.sport_id == sport_id and linked_plan_id is None and sess.occurred_on >= since
        ]
        matches.sort(key=lambda s: s.occurred_on, reverse=True)
        return matches[:limit]

    async def link_session(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        training_session_id: UUID,
    ) -> PlanSessionDetail:
        detail = self.details.get((user_id, plan_session_id))
        if detail is None:
            raise PlanSessionNotFoundError(plan_session_id)
        user_rows = self.logged_sessions.get(user_id, [])
        for idx, (sess, _linked) in enumerate(user_rows):
            if sess.id == training_session_id and sess.sport_id == detail.session.sport_id:
                user_rows[idx] = (sess, plan_session_id)
                updated_session = detail.session.model_copy(update={"status": "completed"})
                updated_detail = detail.model_copy(
                    update={"session": updated_session, "linked_session": sess}
                )
                self.details[(user_id, plan_session_id)] = updated_detail
                return updated_detail
        raise SessionNotFoundError(training_session_id)


class FakeCardMediaPort:
    def __init__(self, assets: Mapping[UUID, MediaAsset]) -> None:
        self._assets = dict(assets)

    async def first_approved_pictures(
        self, exercise_ids: Collection[UUID]
    ) -> Mapping[UUID, MediaAsset]:
        return {ex_id: self._assets[ex_id] for ex_id in exercise_ids if ex_id in self._assets}


class FakeSimpleTextsPort:
    def __init__(self, rows: Mapping[UUID, CardHowtoSource]) -> None:
        self._rows = dict(rows)

    async def card_rows(
        self, exercise_ids: Collection[UUID], *, lang: str
    ) -> Mapping[UUID, CardHowtoSource]:
        return {ex_id: self._rows[ex_id] for ex_id in exercise_ids if ex_id in self._rows}


class FakeExerciseLookupPort:
    def __init__(self, details: Mapping[UUID, ExerciseDetail]) -> None:
        self._details = dict(details)

    async def describe(
        self, user_id: UUID, exercise_ids: Sequence[UUID], *, lang: str
    ) -> Sequence[ExerciseDetail]:
        return [self._details[ex_id] for ex_id in exercise_ids if ex_id in self._details]


def _gym_workout_json() -> dict[str, JsonValue]:
    return {
        "heavy": ["legs", "back"],
        "steps": [
            {
                "kind": "warm_up",
                "what_to_do": "5 min brisk walk and hip circles",
                "amount": "5 min",
                "exercise": None,
                "difficulty_guidance": "",
                "effort_feel": "Easy",
                "rest": "",
                "stop_cue": "",
                "alternatives": [],
            },
            {
                "kind": "main",
                "what_to_do": "Goblet Squat",
                "amount": "3 x 10",
                "exercise": {"exercise_id": str(EX_SQUAT), "name": "Goblet Squat"},
                "difficulty_guidance": "Pick a dumbbell that feels challenging on rep 8.",
                "effort_feel": "Moderate",
                "rest": "90 s",
                "stop_cue": "Stop if lower back rounds.",
                "alternatives": [{"exercise_id": str(EX_ALT), "name": "Leg Press"}],
            },
            {
                "kind": "main",
                "what_to_do": "Seated Cable Row",
                "amount": "3 x 12",
                "exercise": {"exercise_id": str(EX_ROW), "name": "Seated Cable Row"},
                "difficulty_guidance": "Control the return.",
                "effort_feel": "Moderate",
                "rest": "60 s",
                "stop_cue": "",
                "alternatives": [],
            },
        ],
        "what": "Full-body beginner strength session.",
        "why": "Builds foundational squat and pulling patterns.",
        "personal_tailoring": "Scheduled around your Tuesday availability.",
        "science": {
            "evidence": "supported",
            "claims": ["2-3 sets of 8-12 reps build beginner strength."],
            "uncertainty_or_conflict": "",
        },
    }


def _make_detail(
    *,
    sport_id: str = "gym",
    workout: dict[str, JsonValue] | None = None,
    difficulty: DifficultyFeedback | None = None,
) -> PlanSessionDetail:
    session = PlanSession(
        id=uuid4(),
        phase_id=uuid4(),
        sport_id=sport_id,
        week_number=1,
        scheduled_date=date(2027, 4, 15),
        title="Full Body A",
        duration_min=45,
        effort_label="Moderate",
        why_line="Foundational strength",
        workout=workout if workout is not None else _gym_workout_json(),
        citations=(),
        status="planned",
        difficulty_feedback=difficulty,
    )
    return PlanSessionDetail(
        plan_id=uuid4(),
        plan_title="8-week beginner gym",
        weeks_count=8,
        plan_why_summary="Progressive full-body strength.",
        plan_evidence_notes="",
        session=session,
        linked_session=None,
    )


def _make_service(
    repo: FakePlanLoggingRepo,
    *,
    drafts: FakeDrafts | None = None,
    conversations: FakeConversations | None = None,
    chat: FakeChat | None = None,
    card_media: ExerciseCardMedia | None = None,
    simple_texts: FakeSimpleTextsPort | None = None,
    exercises: FakeExerciseLookupPort | None = None,
    sports: SportRegistry | None = None,
) -> PlanLoggingService:
    return PlanLoggingService(
        plan_logging=repo,
        drafts=drafts or FakeDrafts(),  # type: ignore[arg-type]
        conversations=conversations or FakeConversations(),
        chat=chat or FakeChat(),
        clock=FakeClock(),
        sports=sports or default_sport_registry(),
        card_media=card_media,
        simple_texts=simple_texts,  # type: ignore[arg-type]
        exercises=exercises,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_open_prefilled_draft_prefills_without_overwriting_planned_session() -> None:
    detail = _make_detail()
    repo = FakePlanLoggingRepo(details={(USER_A, detail.session.id): detail})
    drafts = FakeDrafts()
    conversations = FakeConversations()
    chat = FakeChat()
    service = _make_service(repo, drafts=drafts, conversations=conversations, chat=chat)

    stored = await service.open_prefilled_draft(USER_A, detail.session.id, timezone="Europe/Warsaw")

    assert stored.status == "pending"
    assert stored.sport_id == "gym"
    assert stored.plan_session_id == detail.session.id
    assert stored.template_id == PLAN_LOGGED_TEMPLATE_ID
    assert stored.draft.occurred_on == date(2027, 4, 15)
    assert stored.draft.duration_min == 45
    assert stored.draft.timezone == "Europe/Warsaw"
    payload = GymPayload.model_validate(stored.draft.payload)
    assert [ex.name_as_typed for ex in payload.activities] == ["Goblet Squat", "Seated Cable Row"]
    assert payload.activities[0].exercise_id == EX_SQUAT
    assert len(payload.activities[0].sets) == 3
    assert payload.activities[0].sets[0].reps == 10
    assert len(conversations.created) == 1
    assert len(chat.messages) == 1
    assert chat.messages[0].role == ChatRole.USER
    # Planned session remains untouched (still 'planned', same workout, no linked session).
    after = await repo.get_session_detail(USER_A, detail.session.id)
    assert after.session == detail.session
    assert after.linked_session is None


async def test_a_planned_ride_opens_a_prefilled_draft() -> None:
    detail = _make_detail(sport_id="cycling", workout={"steps": []})
    service = _make_service(FakePlanLoggingRepo(details={(USER_A, detail.session.id): detail}))

    stored = await service.open_prefilled_draft(USER_A, detail.session.id, timezone="UTC")

    assert (stored.sport_id, stored.status) == ("cycling", "pending")
    assert stored.draft.duration_min == detail.session.duration_min


@pytest.mark.asyncio
async def test_difficulty_feedback_saves_and_can_be_skipped_or_cleared() -> None:
    detail = _make_detail()
    repo = FakePlanLoggingRepo(details={(USER_A, detail.session.id): detail})
    service = _make_service(repo)

    # Skipping feedback leaves it None and still allows opening a draft.
    draft = await service.open_prefilled_draft(USER_A, detail.session.id, timezone="UTC")
    assert draft.plan_session_id == detail.session.id
    loaded = await repo.get_session_detail(USER_A, detail.session.id)
    assert loaded.session.difficulty_feedback is None

    # Saving feedback updates only difficulty_feedback.
    saved = await service.set_difficulty_feedback(USER_A, detail.session.id, "too_hard")
    assert saved.difficulty_feedback == "too_hard"
    assert saved.status == "planned"
    assert saved.title == detail.session.title

    # Clearing feedback resets it to None cleanly.
    cleared = await service.set_difficulty_feedback(USER_A, detail.session.id, None)
    assert cleared.difficulty_feedback is None


@pytest.mark.asyncio
async def test_manual_link_lists_only_recent_unlinked_same_sport_sessions_and_completes_plan_session() -> None:  # noqa: E501  # fmt: skip
    detail = _make_detail(sport_id="gym")
    recent_gym = LinkableSession(
        id=uuid4(), sport_id="gym", occurred_on=date(2027, 4, 14), duration_min=40
    )
    old_gym = LinkableSession(
        id=uuid4(), sport_id="gym", occurred_on=date(2027, 3, 20), duration_min=50
    )
    already_linked_gym = LinkableSession(
        id=uuid4(), sport_id="gym", occurred_on=date(2027, 4, 13), duration_min=45
    )
    recent_climbing = LinkableSession(
        id=uuid4(), sport_id="climbing", occurred_on=date(2027, 4, 14), duration_min=60
    )
    other_user_gym = LinkableSession(
        id=uuid4(), sport_id="gym", occurred_on=date(2027, 4, 14), duration_min=45
    )
    repo = FakePlanLoggingRepo(
        details={(USER_A, detail.session.id): detail},
        logged_sessions={
            USER_A: [
                (recent_gym, None),
                (old_gym, None),
                (already_linked_gym, uuid4()),
                (recent_climbing, None),
            ],
            USER_B: [(other_user_gym, None)],
        },
    )
    service = _make_service(repo)

    linkable = await service.list_linkable_sessions(USER_A, detail.session.id, timezone="UTC")
    assert [s.id for s in linkable] == [recent_gym.id]

    linked = await service.link_logged_session(USER_A, detail.session.id, recent_gym.id)
    assert linked.session.status == "completed"
    assert linked.linked_session == recent_gym

    # Once linked, it no longer appears in linkable sessions.
    assert list(await service.list_linkable_sessions(USER_A, detail.session.id)) == []


@pytest.mark.asyncio
async def test_get_detail_loads_exercise_media_and_howto_without_llm() -> None:
    detail = _make_detail()
    repo = FakePlanLoggingRepo(details={(USER_A, detail.session.id): detail})
    asset = MediaAsset(
        kind=MediaKind.IMAGE,
        rights=MediaRights.LICENSED,
        delivery=MediaDelivery.STORED,
        storage_key="exercises/squat.png",
        source="wger",
        source_ref="123",
        license="CC-BY-SA-4.0",
        attribution="wger",
        sha256="a" * 64,
    )
    card_media = ExerciseCardMedia(
        media=FakeCardMediaPort({EX_SQUAT: asset}),
        public_base_url="https://media.example.com",
    )
    raw_instructions = "Hold dumbbell at chest and squat down with a straight back."
    simple_texts = FakeSimpleTextsPort(
        {
            EX_SQUAT: CardHowtoSource(
                instructions=raw_instructions,
                stored=StoredSimpleText(
                    source_sha256=source_sha256(raw_instructions),
                    status=SimpleTextStatus.SHOWN,
                    edited_at=None,
                    has_text=True,
                    check_failures=0,
                ),
                text="Hold weight at chest, squat to parallel, stand back up.",
            ),
            EX_ROW: CardHowtoSource(
                instructions="Pull handle to torso while keeping chest tall.",
                stored=None,
                text=None,
            ),
        }
    )
    exercises = FakeExerciseLookupPort(
        {
            EX_ALT: ExerciseDetail(
                id=EX_ALT,
                name="Leg Press",
                description="Push sled away with feet hip-width apart.",
            )
        }
    )
    service = _make_service(
        repo, card_media=card_media, simple_texts=simple_texts, exercises=exercises
    )

    loaded = await service.get_detail(USER_A, detail.session.id)

    assert loaded.detail == detail
    squat_guidance = loaded.exercise_guidance[EX_SQUAT]
    assert squat_guidance.picture is not None
    assert squat_guidance.picture.public_url == "https://media.example.com/exercises/squat.png"
    assert squat_guidance.howto_text == "Hold weight at chest, squat to parallel, stand back up."
    assert squat_guidance.is_ai_howto is True
    # EX_ROW falls back to raw instructions (no LLM call made).
    row_guidance = loaded.exercise_guidance[EX_ROW]
    assert row_guidance.howto_text == "Pull handle to torso while keeping chest tall."
    assert row_guidance.is_ai_howto is False
    # EX_ALT (alternative exercise) falls back to ExerciseLookupPort.describe.
    alt_guidance = loaded.exercise_guidance[EX_ALT]
    assert alt_guidance.howto_text == "Push sled away with feet hip-width apart."
    assert alt_guidance.is_ai_howto is False


@pytest.mark.asyncio
async def test_cross_user_and_wrong_sport_requests_raise_not_found() -> None:
    detail = _make_detail(sport_id="gym")
    climbing_session = LinkableSession(
        id=uuid4(), sport_id="climbing", occurred_on=date(2027, 4, 14)
    )
    repo = FakePlanLoggingRepo(
        details={(USER_A, detail.session.id): detail},
        logged_sessions={USER_A: [(climbing_session, None)]},
    )
    service = _make_service(repo)

    with pytest.raises(PlanSessionNotFoundError):
        await service.get_detail(USER_B, detail.session.id)
    with pytest.raises(PlanSessionNotFoundError):
        await service.set_difficulty_feedback(USER_B, detail.session.id, "just_right")
    with pytest.raises(PlanSessionNotFoundError):
        await service.open_prefilled_draft(USER_B, detail.session.id, timezone="UTC")
    with pytest.raises(SessionNotFoundError):
        await service.link_logged_session(USER_A, detail.session.id, climbing_session.id)


def test_gym_prefill_draft_payload_handles_planned_workout_and_simple_steps() -> None:
    gym_plan = default_sport_registry().get("gym").plan
    assert gym_plan is not None
    assert gym_plan.prefill_draft_payload is not None

    # Full PlannedWorkout JSON with reps and time steps.
    workout: dict[str, JsonValue] = {
        "steps": [
            {
                "kind": "main",
                "what_to_do": "Plank",
                "amount": "3 x 45 s",
                "exercise": None,
            },
            {
                "kind": "main",
                "what_to_do": "Back Squat",
                "amount": "4 x 8",
                "exercise": {"exercise_id": str(EX_SQUAT), "name": "Back Squat"},
            },
        ]
    }
    payload = GymPayload.model_validate(gym_plan.prefill_draft_payload(workout))
    assert payload.activities[0].name_as_typed == "Plank"
    assert payload.activities[0].measure == "time"
    assert len(payload.activities[0].sets) == 3
    assert payload.activities[0].sets[0].duration_s == 45
    assert payload.activities[1].exercise_id == EX_SQUAT
    assert len(payload.activities[1].sets) == 4
    assert payload.activities[1].sets[0].reps == 8

    # Simple string steps fallback and empty steps fallback.
    simple = GymPayload.model_validate(
        gym_plan.prefill_draft_payload({"steps": ["Push-ups 3 x 12"]})
    )
    assert simple.activities[0].name_as_typed == "Push-ups 3 x 12"
    empty = GymPayload.model_validate(gym_plan.prefill_draft_payload({"steps": []}))
    assert len(empty.activities) == 1


def test_climbing_prefill_draft_payload_handles_climbs_and_drills() -> None:
    climbing_plan = default_sport_registry().get("climbing").plan
    assert climbing_plan is not None
    assert climbing_plan.prefill_draft_payload is not None

    workout: dict[str, JsonValue] = {
        "steps": [
            {
                "kind": "main",
                "what_to_do": "Easy bouldering volume",
                "amount": "6 problems",
            },
            {
                "kind": "main",
                "what_to_do": "Hangboard repeaters",
                "amount": "4 x 6",
            },
        ]
    }
    payload = ClimbingPayload.model_validate(climbing_plan.prefill_draft_payload(workout))
    assert len(payload.activities) == 2
    assert payload.activities[0].type == "climb"
    assert payload.activities[0].kind == "boulder"
    assert payload.activities[0].count == 6
    assert payload.activities[1].type == "drill"
    assert payload.activities[1].name == "Hangboard repeaters"
    assert payload.activities[1].sets == 4
    assert payload.activities[1].reps == 6

    # Empty steps fallback produces a valid ClimbingPayload.
    empty = ClimbingPayload.model_validate(climbing_plan.prefill_draft_payload({"steps": []}))
    assert len(empty.activities) == 1


@pytest.mark.asyncio
async def test_plan_logging_edge_cases_cover_empty_steps_invalid_tz_and_unsupported_sport() -> None:
    # Workout with non-list steps, non-mapping steps, invalid UUIDs, and unknown timezone.
    weird_detail = _make_detail(workout={"steps": "not-a-list"})
    bad_ids_detail = _make_detail(
        workout={
            "steps": [
                "plain string step",
                {"kind": "main", "what_to_do": "Bench", "exercise": {"exercise_id": 123}},
                {"kind": "main", "what_to_do": "Row", "exercise": {"exercise_id": "not-a-uuid"}},
            ]
        }
    )
    cycling_detail = _make_detail(sport_id="cycling", workout={"steps": []})
    repo = FakePlanLoggingRepo(
        details={
            (USER_A, weird_detail.session.id): weird_detail,
            (USER_A, bad_ids_detail.session.id): bad_ids_detail,
            (USER_A, cycling_detail.session.id): cycling_detail,
        }
    )
    service = _make_service(repo)

    loaded_weird = await service.get_detail(USER_A, weird_detail.session.id)
    assert loaded_weird.exercise_guidance == {}
    loaded_bad = await service.get_detail(USER_A, bad_ids_detail.session.id)
    assert loaded_bad.exercise_guidance == {}

    # Unknown timezone falls back cleanly to UTC.
    assert (
        list(
            await service.list_linkable_sessions(
                USER_A, weird_detail.session.id, timezone="Mars/Olympus"
            )
        )
        == []
    )

    # Sport without plan prefill raises ValueError.
    unplanned = default_sport_registry().get("cycling").model_copy(update={"plan": None})
    service = _make_service(repo, sports=SportRegistry([unplanned]))
    with pytest.raises(ValueError, match="does not support plan prefill"):
        await service.open_prefilled_draft(USER_A, cycling_detail.session.id, timezone="UTC")


def test_gym_and_climbing_prefill_cover_amount_and_kind_variants() -> None:
    gym_prefill = default_sport_registry().get("gym").plan
    climbing_prefill = default_sport_registry().get("climbing").plan
    assert gym_prefill is not None
    assert gym_prefill.prefill_draft_payload is not None
    assert climbing_prefill is not None
    assert climbing_prefill.prefill_draft_payload is not None

    gym_payload = GymPayload.model_validate(
        gym_prefill.prefill_draft_payload(
            {
                "steps": [
                    "   ",
                    42,
                    {"what_to_do": "   "},
                    {"what_to_do": "Rowing machine", "amount": "10 min"},
                    {
                        "what_to_do": "Deadlift",
                        "amount": "3 sets",
                        "exercise": {"exercise_id": "bad-uuid", "name": "Deadlift"},
                    },
                    {
                        "what_to_do": "Stretching",
                        "amount": "easy",
                        "exercise": {"exercise_id": 999, "name": "Stretching"},
                    },
                ]
            }
        )
    )
    assert [a.name_as_typed for a in gym_payload.activities] == [
        "Rowing machine",
        "Deadlift",
        "Stretching",
    ]
    assert gym_payload.activities[0].measure == "time"
    assert gym_payload.activities[0].sets[0].duration_s == 600
    assert len(gym_payload.activities[1].sets) == 3
    assert len(gym_payload.activities[2].sets) == 1

    climbing_payload = ClimbingPayload.model_validate(
        climbing_prefill.prefill_draft_payload(
            {
                "steps": [
                    "Easy top-rope 4 routes",
                    42,
                    {"what_to_do": "   "},
                    {"what_to_do": "Lead endurance", "amount": "3 routes"},
                ]
            }
        )
    )
    assert len(climbing_payload.activities) == 2
    assert climbing_payload.activities[0].type == "climb"
    assert climbing_payload.activities[0].kind == "top_rope"
    assert climbing_payload.activities[0].count == 4
    assert climbing_payload.activities[1].type == "climb"
    assert climbing_payload.activities[1].kind == "lead"
    assert climbing_payload.activities[1].count == 3
