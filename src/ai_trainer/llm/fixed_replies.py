"""The replies sent as written, with no model call (ADR-0008): their files' IDs and the version of
each the app sends."""

from collections.abc import Mapping

from ai_trainer.application.ports.conversation import FixedReply, TemplateRef
from ai_trainer.domain.clarification import (
    COPY_SESSION_GYM_ONLY_TEMPLATE_ID,
    COPY_SESSION_NOT_FOUND_TEMPLATE_ID,
    COPY_SESSION_QUESTION_TEMPLATE_ID,
    DRAFT_FILTERED_TEMPLATE_ID,
    MACHINE_QUESTION_TEMPLATE_ID,
    NOT_A_MACHINE_QUESTION_TEMPLATE_ID,
    OPEN_CARD_CLARIFY_TEMPLATE_ID,
    PLAN_QUESTION_TEMPLATE_IDS,
    READING_QUESTION_TEMPLATE_ID,
    SPORT_QUESTION_TEMPLATE_ID,
    VENUE_PROPOSAL_TEMPLATE_ID,
    VENUE_QUESTION_TEMPLATE_ID,
)
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID
from ai_trainer.llm.prompts.registry import PromptRegistry

NOT_YET_REPLY_ID = "not_yet"
# The line above a draft card, sent as written (ADR-0008 fixed replies).
DRAFT_READY_REPLY_ID = "draft_ready"
# The line in place of a draft whose extraction failed, beside Retry (ticket #161).
DRAFT_FAILED_REPLY_ID = DRAFT_FAILED_TEMPLATE_ID
# The question above the choice card that asks which sport a log was, sent as written (ADR-0015).
SPORT_QUESTION_REPLY_ID = SPORT_QUESTION_TEMPLATE_ID
# The question on a draft's card that asks whether it is the same session as an earlier one that
# day, sent as written (B16, ticket #166).
SAME_SESSION_QUESTION_REPLY_ID = "same_session_question"
# The question on a draft's card that asks which exercise a typed name is, sent as written (B37,
# ticket #397).
EXERCISE_QUESTION_REPLY_ID = "exercise_question"
# The question on a climbing draft's card that asks which gym it was at, sent as written (B29,
# ticket #981).
VENUE_QUESTION_REPLY_ID = VENUE_QUESTION_TEMPLATE_ID
# The question above the choice card that asks how to read a log, sent as written (ticket #164).
READING_QUESTION_REPLY_ID = READING_QUESTION_TEMPLATE_ID
# The question above the choice card that asks which machine a photo shows (B48, ticket #681).
MACHINE_QUESTION_REPLY_ID = MACHINE_QUESTION_TEMPLATE_ID
# The question above the choice card when a photo shows no gym machine (B48, ticket #681).
NOT_A_MACHINE_QUESTION_REPLY_ID = NOT_A_MACHINE_QUESTION_TEMPLATE_ID
# Fixed replies for copying a past session by date (ADR-0015, ticket #953).
COPY_SESSION_QUESTION_REPLY_ID = COPY_SESSION_QUESTION_TEMPLATE_ID
COPY_SESSION_NOT_FOUND_REPLY_ID = COPY_SESSION_NOT_FOUND_TEMPLATE_ID
COPY_SESSION_GYM_ONLY_REPLY_ID = COPY_SESSION_GYM_ONLY_TEMPLATE_ID
# Fixed replies for resolving open cards and filtering pending drafts from typed chat (#956).
OPEN_CARD_CLARIFY_REPLY_ID = OPEN_CARD_CLARIFY_TEMPLATE_ID
DRAFT_FILTERED_REPLY_ID = DRAFT_FILTERED_TEMPLATE_ID
# The question that asks whether to use the gym an arrival message names, sent as written (#1026).
VENUE_PROPOSAL_REPLY_ID = VENUE_PROPOSAL_TEMPLATE_ID

_VERSIONS: Mapping[str, int] = {
    NOT_YET_REPLY_ID: 3,
    DRAFT_READY_REPLY_ID: 1,
    DRAFT_FAILED_REPLY_ID: 1,
    SPORT_QUESTION_REPLY_ID: 1,
    SAME_SESSION_QUESTION_REPLY_ID: 1,
    EXERCISE_QUESTION_REPLY_ID: 1,
    VENUE_QUESTION_REPLY_ID: 1,
    READING_QUESTION_REPLY_ID: 1,
    MACHINE_QUESTION_REPLY_ID: 1,
    NOT_A_MACHINE_QUESTION_REPLY_ID: 1,
    COPY_SESSION_QUESTION_REPLY_ID: 1,
    COPY_SESSION_NOT_FOUND_REPLY_ID: 1,
    COPY_SESSION_GYM_ONLY_REPLY_ID: 1,
    OPEN_CARD_CLARIFY_REPLY_ID: 1,
    DRAFT_FILTERED_REPLY_ID: 1,
    VENUE_PROPOSAL_REPLY_ID: 1,
    # What a new plan still needs, asked one card at a time (B57, #1081).
    **dict.fromkeys(PLAN_QUESTION_TEMPLATE_IDS.values(), 1),
}


def fixed_reply(registry: PromptRegistry, reply_id: str) -> FixedReply:
    version = _VERSIONS[reply_id]
    return FixedReply(
        text=registry.load_fixed_reply(reply_id, version),
        template=TemplateRef(id=reply_id, version=version),
    )
