"""`ConversationModelPort` on the prompt registry and the gateway: the router, the chitchat
specialist, each sport's extraction and answer templates, and the fixed replies (ADR-0008)."""

import hashlib
from collections.abc import AsyncGenerator, Sequence
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from ai_trainer.application.ports.conversation import (
    Extraction,
    FixedReply,
    ReplyContext,
    Routing,
    TemplateRef,
)
from ai_trainer.application.ports.llm_gateway import LlmGatewayPort, LlmStreamEvent, ToolLoop
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    COPY_SESSION_GYM_ONLY_TEMPLATE_ID,
    COPY_SESSION_NOT_FOUND_TEMPLATE_ID,
    COPY_SESSION_QUESTION_TEMPLATE_ID,
    DRAFT_FILTERED_TEMPLATE_ID,
    MACHINE_QUESTION_TEMPLATE_ID,
    NOT_A_MACHINE_QUESTION_TEMPLATE_ID,
    OPEN_CARD_CLARIFY_TEMPLATE_ID,
    READING_QUESTION_TEMPLATE_ID,
    SPORT_QUESTION_TEMPLATE_ID,
    VENUE_QUESTION_TEMPLATE_ID,
)
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort
from ai_trainer.domain.sports.base import AnswerSpec
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID
from ai_trainer.domain.venues import Venue
from ai_trainer.llm.answer import answer_template as build_answer_template
from ai_trainer.llm.answer import answer_templates, build_answer_deps
from ai_trainer.llm.chitchat import build_chitchat_deps, chitchat_template
from ai_trainer.llm.extract import build_extract_deps, extract_template, extract_templates
from ai_trainer.llm.machine_read import machine_read_template
from ai_trainer.llm.onboarding import onboarding_templates
from ai_trainer.llm.picture_brief import picture_brief_template
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.router import ROUTER_VERSIONS, ChatTurn, build_router_deps, router_template
from ai_trainer.llm.simple_howto import simple_howto_template

NOT_YET_REPLY_ID = "not_yet"
_NOT_YET_VERSION = 3
# The line above a draft card, sent as written (ADR-0008 fixed replies).
DRAFT_READY_REPLY_ID = "draft_ready"
_DRAFT_READY_VERSION = 1
# The line in place of a draft whose extraction failed, beside Retry (ticket #161).
DRAFT_FAILED_REPLY_ID = DRAFT_FAILED_TEMPLATE_ID
_DRAFT_FAILED_VERSION = 1
# The question above the choice card that asks which sport a log was, sent as written (ADR-0015).
SPORT_QUESTION_REPLY_ID = SPORT_QUESTION_TEMPLATE_ID
_SPORT_QUESTION_VERSION = 1
# The question on a draft's card that asks whether it is the same session as an earlier one that
# day, sent as written (B16, ticket #166).
SAME_SESSION_QUESTION_REPLY_ID = "same_session_question"
_SAME_SESSION_QUESTION_VERSION = 1
# The question on a draft's card that asks which exercise a typed name is, sent as written (B37,
# ticket #397).
EXERCISE_QUESTION_REPLY_ID = "exercise_question"
_EXERCISE_QUESTION_VERSION = 1
# The question on a climbing draft's card that asks which gym it was at, sent as written (B29,
# ticket #981).
VENUE_QUESTION_REPLY_ID = VENUE_QUESTION_TEMPLATE_ID
_VENUE_QUESTION_VERSION = 1
# The question above the choice card that asks how to read a log, sent as written (ticket #164).
READING_QUESTION_REPLY_ID = READING_QUESTION_TEMPLATE_ID
_READING_QUESTION_VERSION = 1
# The question above the choice card that asks which machine a photo shows (B48, ticket #681).
MACHINE_QUESTION_REPLY_ID = MACHINE_QUESTION_TEMPLATE_ID
_MACHINE_QUESTION_VERSION = 1
# The question above the choice card when a photo shows no gym machine (B48, ticket #681).
NOT_A_MACHINE_QUESTION_REPLY_ID = NOT_A_MACHINE_QUESTION_TEMPLATE_ID
_NOT_A_MACHINE_QUESTION_VERSION = 1
# Fixed replies for copying a past session by date (ADR-0015, ticket #953).
COPY_SESSION_QUESTION_REPLY_ID = COPY_SESSION_QUESTION_TEMPLATE_ID
_COPY_SESSION_QUESTION_VERSION = 1
COPY_SESSION_NOT_FOUND_REPLY_ID = COPY_SESSION_NOT_FOUND_TEMPLATE_ID
_COPY_SESSION_NOT_FOUND_VERSION = 1
COPY_SESSION_GYM_ONLY_REPLY_ID = COPY_SESSION_GYM_ONLY_TEMPLATE_ID
_COPY_SESSION_GYM_ONLY_VERSION = 1
# Fixed replies for resolving open cards and filtering pending drafts from typed chat (#956).
OPEN_CARD_CLARIFY_REPLY_ID = OPEN_CARD_CLARIFY_TEMPLATE_ID
_OPEN_CARD_CLARIFY_VERSION = 1
DRAFT_FILTERED_REPLY_ID = DRAFT_FILTERED_TEMPLATE_ID
_DRAFT_FILTERED_VERSION = 1


def build_prompt_registry(root: Path, sports: SportRegistry) -> PromptRegistry:
    """Every template the app runs, each at its active version (ADR-0008 invariant 2)."""
    registry = PromptRegistry(root=root)
    for version in ROUTER_VERSIONS:
        registry.register(router_template(sports, version=version))
    registry.register(chitchat_template())
    for template in extract_templates(sports):
        registry.register(template)
    for onboarding in onboarding_templates():
        registry.register(onboarding)
    for answer in answer_templates(sports):
        registry.register(answer)
    registry.register(picture_brief_template())
    registry.register(simple_howto_template())
    registry.register(machine_read_template())
    return registry


def session_id(conversation_id: UUID) -> str:
    """OpenRouter's sticky-routing key for one conversation (ADR-0026 step 4): a hash of the
    conversation's random ID, so it is stable across the conversation's calls, names no user,
    and links back to a conversation only for someone holding our database (invariant 4)."""
    return hashlib.sha256(f"ai-trainer-session:{conversation_id}".encode()).hexdigest()


def _turns(history: Sequence[ChatMessage]) -> list[ChatTurn]:
    return [
        ChatTurn.model_validate({"role": message.role.value, "text": message.text})
        for message in history
    ]


def _fixed_reply(registry: PromptRegistry, reply_id: str, version: int) -> FixedReply:
    return FixedReply(
        text=registry.load_fixed_reply(reply_id, version),
        template=TemplateRef(id=reply_id, version=version),
    )


class LlmConversation:
    """Implements `ConversationModelPort`. Instructions are rendered exactly as the templates'
    eval runs rendered them (`PromptRegistry.render_instructions`), and every model call goes
    through the gateway, which writes its `llm_calls` row (ADR-0018)."""

    def __init__(
        self,
        *,
        registry: PromptRegistry,
        gateway: LlmGatewayPort,
        sports: SportRegistry,
        router_model: str,
        chitchat_model: str,
        extract_model: str,
        answer_model: str,
        history_turns: int,
        answer_max_requests: int = 6,
        answer_provider: ProviderPreferences | None = None,
        answer_reasoning_effort: ReasoningEffort | None = None,
        answer_timeout_seconds: float | None = None,
        router_provider: ProviderPreferences | None = None,
        extract_provider: ProviderPreferences | None = None,
        router_timeout_seconds: float | None = None,
        extract_timeout_seconds: float | None = None,
        router_reasoning_effort: ReasoningEffort | None = None,
        extract_reasoning_effort: ReasoningEffort | None = None,
    ) -> None:
        self._registry = registry
        self._gateway = gateway
        self._sports = sports
        self._extract_model = extract_model
        self._extract_provider = extract_provider
        self._extract_reasoning_effort = extract_reasoning_effort
        self._extract_timeout_seconds = extract_timeout_seconds
        self._router = router_template(sports)
        self._chitchat = chitchat_template()
        self._router_model = router_model
        self._router_provider = router_provider
        self._router_reasoning_effort = router_reasoning_effort
        self._router_timeout_seconds = router_timeout_seconds
        self._chitchat_model = chitchat_model
        self._answer_model = answer_model
        self._answer_loop = ToolLoop(max_requests=answer_max_requests)
        self._answer_provider = answer_provider
        self._answer_reasoning_effort = answer_reasoning_effort
        self._answer_timeout_seconds = answer_timeout_seconds
        self._history_turns = history_turns

    @property
    def chitchat_template(self) -> TemplateRef:
        return TemplateRef(id=self._chitchat.id, version=self._chitchat.version)

    async def route(self, context: ReplyContext) -> Routing:
        deps = build_router_deps(
            message=context.message,
            history=_turns(context.history),
            athlete_sports=list(context.athlete_sports),
            now=context.now,
            timezone=context.timezone,
            history_turns=self._history_turns,
            has_open_clarification=context.has_open_clarification,
        )
        result = await self._gateway.run(
            user_id=context.user_id,
            template_id=self._router.id,
            template_version=self._router.version,
            model_id=self._router_model,
            output_type=self._router.output_type,
            instructions=self._registry.render_instructions(
                self._router.id, self._router.version, deps
            ),
            prompt=context.message,
            temperature=self._router.temperature,
            output_retries=self._router.output_retries,
            provider=self._router_provider,
            reasoning_effort=self._router_reasoning_effort,
            session_id=session_id(context.conversation_id),
            timeout_seconds=self._router_timeout_seconds,
        )
        if result.output is None:
            return Routing(intents=(), outcome=result.outcome)
        intents = [
            Intent(kind=intent.kind, sport=getattr(intent, "sport", None))
            for intent in getattr(result.output, "intents")  # noqa: B009 -- built at runtime
        ]
        return Routing(intents=intents, outcome=result.outcome)

    def stream_chitchat(
        self, context: ReplyContext, *, answer_follows: bool = False
    ) -> AsyncGenerator[LlmStreamEvent]:
        deps = build_chitchat_deps(
            message=context.message,
            history=_turns(context.history),
            athlete_sports=list(context.athlete_sports),
            goals=list(context.goals),
            now=context.now,
            timezone=context.timezone,
            history_turns=self._history_turns,
            answer_follows=answer_follows,
        )
        return self._gateway.stream(
            user_id=context.user_id,
            template_id=self._chitchat.id,
            template_version=self._chitchat.version,
            model_id=self._chitchat_model,
            instructions=self._registry.render_instructions(
                self._chitchat.id, self._chitchat.version, deps
            ),
            prompt=context.message,
        )

    def _answer_spec(self, sport_id: str) -> AnswerSpec:
        spec = self._sports.get(sport_id).answers
        if spec is None:
            raise ValueError(f"sport {sport_id!r} names no answer template")
        return spec

    def answer_template(self, sport_id: str) -> TemplateRef:
        spec = self._answer_spec(sport_id)
        return TemplateRef(id=spec.template_id, version=spec.version)

    def stream_answer(self, context: ReplyContext, sport_id: str) -> AsyncGenerator[LlmStreamEvent]:
        template = build_answer_template(self._answer_spec(sport_id))
        deps = build_answer_deps(
            message=context.message,
            history=_turns(context.history),
            now=context.now,
            timezone=context.timezone,
            history_turns=self._history_turns,
            goals=context.goals,
            limits=context.limits,
            sport_id=sport_id,
        )
        return self._gateway.stream(
            user_id=context.user_id,
            template_id=template.id,
            template_version=template.version,
            model_id=self._answer_model,
            instructions=self._registry.render_instructions(template.id, template.version, deps),
            prompt=context.message,
            tool_loop=replace(self._answer_loop, observer=context.tool_calls),
            provider=self._answer_provider,
            reasoning_effort=self._answer_reasoning_effort,
            session_id=session_id(context.conversation_id),
            timeout_seconds=self._answer_timeout_seconds,
        )

    async def extract(
        self,
        context: ReplyContext,
        sport_id: str,
        *,
        recent: Sequence[str] = (),
        answers: Sequence[str] = (),
        may_ask: bool = True,
        gyms: Sequence[Venue] = (),
    ) -> Extraction:
        spec = self._sports.get(sport_id).extraction
        if spec is None:
            raise ValueError(f"sport {sport_id!r} names no extraction template")
        template = extract_template(spec, may_ask=may_ask and not answers)
        deps = build_extract_deps(
            message=context.message,
            history=_turns(context.history),
            now=context.now,
            timezone=context.timezone,
            history_turns=self._history_turns,
            recent=recent,
            answers=answers,
            gyms=gyms,
        )
        result = await self._gateway.run(
            user_id=context.user_id,
            template_id=template.id,
            template_version=template.version,
            model_id=self._extract_model,
            output_type=template.output_type,
            instructions=self._registry.render_instructions(template.id, template.version, deps),
            prompt=context.message,
            temperature=template.temperature,
            output_retries=template.output_retries,
            provider=self._extract_provider,
            reasoning_effort=self._extract_reasoning_effort,
            session_id=session_id(context.conversation_id),
            timeout_seconds=self._extract_timeout_seconds,
        )
        return Extraction(
            output=result.output,
            outcome=result.outcome,
            template=TemplateRef(id=template.id, version=template.version),
        )

    def draft_ready(self) -> FixedReply:
        return _fixed_reply(self._registry, DRAFT_READY_REPLY_ID, _DRAFT_READY_VERSION)

    def draft_failed(self) -> FixedReply:
        return _fixed_reply(self._registry, DRAFT_FAILED_REPLY_ID, _DRAFT_FAILED_VERSION)

    def not_yet(self) -> FixedReply:
        return _fixed_reply(self._registry, NOT_YET_REPLY_ID, _NOT_YET_VERSION)

    def sport_question(self) -> FixedReply:
        return _fixed_reply(self._registry, SPORT_QUESTION_REPLY_ID, _SPORT_QUESTION_VERSION)

    def reading_question(self) -> FixedReply:
        return _fixed_reply(self._registry, READING_QUESTION_REPLY_ID, _READING_QUESTION_VERSION)

    def same_session_question(self) -> FixedReply:
        return _fixed_reply(
            self._registry, SAME_SESSION_QUESTION_REPLY_ID, _SAME_SESSION_QUESTION_VERSION
        )

    def exercise_question(self) -> FixedReply:
        return _fixed_reply(self._registry, EXERCISE_QUESTION_REPLY_ID, _EXERCISE_QUESTION_VERSION)

    def venue_question(self) -> FixedReply:
        return _fixed_reply(self._registry, VENUE_QUESTION_REPLY_ID, _VENUE_QUESTION_VERSION)

    def machine_question(self) -> FixedReply:
        return _fixed_reply(self._registry, MACHINE_QUESTION_REPLY_ID, _MACHINE_QUESTION_VERSION)

    def not_a_machine_question(self) -> FixedReply:
        return _fixed_reply(
            self._registry, NOT_A_MACHINE_QUESTION_REPLY_ID, _NOT_A_MACHINE_QUESTION_VERSION
        )

    def copy_session_question(self) -> FixedReply:
        return _fixed_reply(
            self._registry, COPY_SESSION_QUESTION_REPLY_ID, _COPY_SESSION_QUESTION_VERSION
        )

    def copy_session_not_found(self) -> FixedReply:
        return _fixed_reply(
            self._registry, COPY_SESSION_NOT_FOUND_REPLY_ID, _COPY_SESSION_NOT_FOUND_VERSION
        )

    def copy_session_gym_only(self) -> FixedReply:
        return _fixed_reply(
            self._registry, COPY_SESSION_GYM_ONLY_REPLY_ID, _COPY_SESSION_GYM_ONLY_VERSION
        )

    def open_card_clarify(self) -> FixedReply:
        return _fixed_reply(self._registry, OPEN_CARD_CLARIFY_REPLY_ID, _OPEN_CARD_CLARIFY_VERSION)

    def draft_filtered(self) -> FixedReply:
        return _fixed_reply(self._registry, DRAFT_FILTERED_REPLY_ID, _DRAFT_FILTERED_VERSION)
