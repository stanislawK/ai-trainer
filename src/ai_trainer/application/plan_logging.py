"""Workout detail, difficulty feedback, prefilled draft logging, and manual linking (ADR-0043)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import JsonValue

from ai_trainer.application.exercise_card_media import CardPicture, ExerciseCardMedia
from ai_trainer.application.ports.chat import ChatRepositoryPort, ConversationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.drafts import SessionDraftRepositoryPort
from ai_trainer.application.ports.exercise_simple_texts import ExerciseSimpleTextsPort
from ai_trainer.application.ports.exercises import ExerciseLookupPort
from ai_trainer.application.ports.plan_logging import PlanLoggingRepositoryPort
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.exercise_simple_texts import (
    SIMPLE_TEXT_LANG,
    ShortHowto,
    card_howto,
    source_sha256,
)
from ai_trainer.domain.plans import (
    DifficultyFeedback,
    LinkableSession,
    PlanSession,
    PlanSessionDetail,
)
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import PLAN_LOGGED_TEMPLATE_ID, SessionDraft, StoredDraft


@dataclass(frozen=True, slots=True)
class ExerciseGuidance:
    """ADR-0031 exercise picture and how-to text for a planned workout step."""

    picture: CardPicture | None = None
    howto_text: str | None = None
    is_ai_howto: bool = False


@dataclass(frozen=True, slots=True)
class LoadedPlanSessionDetail:
    """A planned session detail paired with batch-loaded ADR-0031 exercise guidance."""

    detail: PlanSessionDetail
    exercise_guidance: Mapping[UUID, ExerciseGuidance]


def _parse_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _collect_exercise_ids(workout: Mapping[str, JsonValue]) -> tuple[UUID, ...]:
    """Collects unique catalogue exercise IDs referenced in a workout's steps and alternatives."""
    raw_steps = workout.get("steps")
    if not isinstance(raw_steps, list):
        return ()
    seen: list[UUID] = []
    for step in raw_steps:
        if not isinstance(step, Mapping):
            continue
        refs: list[object] = [step.get("exercise")]
        raw_alts = step.get("alternatives")
        if isinstance(raw_alts, list):
            refs.extend(raw_alts)
        for ref in refs:
            if isinstance(ref, Mapping):
                ex_id = _parse_uuid(ref.get("exercise_id"))
                if ex_id is not None and ex_id not in seen:
                    seen.append(ex_id)
    return tuple(seen)


def _zone(timezone: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


class PlanLoggingService:
    """Orchestrates workout detail reads, optional difficulty feedback, prefilled draft logging,
    and manual linking of recent same-sport sessions (ADR-0043; zero LLM calls)."""

    def __init__(
        self,
        *,
        plan_logging: PlanLoggingRepositoryPort,
        drafts: SessionDraftRepositoryPort,
        conversations: ConversationRepositoryPort,
        chat: ChatRepositoryPort,
        clock: ClockPort,
        sports: SportRegistry,
        card_media: ExerciseCardMedia | None = None,
        simple_texts: ExerciseSimpleTextsPort | None = None,
        exercises: ExerciseLookupPort | None = None,
    ) -> None:
        self._plan_logging = plan_logging
        self._drafts = drafts
        self._conversations = conversations
        self._chat = chat
        self._clock = clock
        self._sports = sports
        self._card_media = card_media
        self._simple_texts = simple_texts
        self._exercises = exercises

    async def _load_exercise_guidance(
        self, user_id: UUID, exercise_ids: Sequence[UUID]
    ) -> dict[UUID, ExerciseGuidance]:
        if not exercise_ids:
            return {}
        pictures: Mapping[UUID, CardPicture] = (
            await self._card_media.pictures(exercise_ids) if self._card_media is not None else {}
        )
        howtos: dict[UUID, tuple[str, bool]] = {}
        if self._simple_texts is not None:
            rows = await self._simple_texts.card_rows(exercise_ids, lang=SIMPLE_TEXT_LANG)
            for ex_id, src in rows.items():
                choice = card_howto(src.stored, source_sha256(src.instructions), src.text)
                if isinstance(choice, ShortHowto):
                    is_ai = src.stored is not None and src.stored.edited_at is None
                    howtos[ex_id] = (choice.text, is_ai)
                elif src.instructions.strip():
                    howtos[ex_id] = (src.instructions, False)
        missing = [ex_id for ex_id in exercise_ids if ex_id not in howtos]
        if missing and self._exercises is not None:
            for item in await self._exercises.describe(user_id, missing, lang=SIMPLE_TEXT_LANG):
                if item.description:
                    howtos[item.id] = (item.description, False)
        return {
            ex_id: ExerciseGuidance(
                picture=pictures.get(ex_id),
                howto_text=howtos[ex_id][0] if ex_id in howtos else None,
                is_ai_howto=howtos[ex_id][1] if ex_id in howtos else False,
            )
            for ex_id in exercise_ids
            if ex_id in pictures or ex_id in howtos
        }

    async def get_detail(self, user_id: UUID, plan_session_id: UUID) -> LoadedPlanSessionDetail:
        detail = await self._plan_logging.get_session_detail(user_id, plan_session_id)
        exercise_ids = _collect_exercise_ids(detail.session.workout)
        guidance = await self._load_exercise_guidance(user_id, exercise_ids)
        return LoadedPlanSessionDetail(detail=detail, exercise_guidance=guidance)

    async def set_difficulty_feedback(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        difficulty: DifficultyFeedback | None,
    ) -> PlanSession:
        return await self._plan_logging.set_difficulty_feedback(
            user_id, plan_session_id, difficulty
        )

    async def list_linkable_sessions(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        *,
        timezone: str = "UTC",
        window_days: int = 14,
        limit: int = 10,
    ) -> Sequence[LinkableSession]:
        detail = await self._plan_logging.get_session_detail(user_id, plan_session_id)
        today = self._clock.now().astimezone(_zone(timezone)).date()
        since = today - timedelta(days=window_days)
        return await self._plan_logging.list_linkable_sessions(
            user_id, sport_id=detail.session.sport_id, since=since, limit=limit
        )

    async def link_logged_session(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        training_session_id: UUID,
    ) -> PlanSessionDetail:
        return await self._plan_logging.link_session(user_id, plan_session_id, training_session_id)

    async def open_prefilled_draft(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        *,
        timezone: str,
    ) -> StoredDraft:
        detail = await self._plan_logging.get_session_detail(user_id, plan_session_id)
        plugin = self._sports.get(detail.session.sport_id)
        if (
            plugin.extraction is None
            or plugin.plan is None
            or plugin.plan.prefill_draft_payload is None
        ):
            raise ValueError(f"sport {detail.session.sport_id!r} does not support plan prefill")
        now = self._clock.now()
        zone = _zone(timezone)
        payload = plugin.plan.prefill_draft_payload(detail.session.workout)
        draft = SessionDraft(
            occurred_on=now.astimezone(zone).date(),
            date_source="assumed_today",
            timezone=zone.key,
            duration_min=detail.session.duration_min,
            payload=payload,
        )
        conversation = await self._conversations.create(user_id, detail.session.title, now)
        message = await self._chat.add(
            user_id,
            conversation.id,
            ChatRole.USER,
            detail.session.title,
            now,
            sports=(detail.session.sport_id,),
        )
        return await self._drafts.add(
            user_id,
            conversation.id,
            message.id,
            detail.session.sport_id,
            draft,
            payload_version=plugin.extraction.payload_version,
            created_at=now,
            template_id=PLAN_LOGGED_TEMPLATE_ID,
            plan_session_id=detail.session.id,
        )
