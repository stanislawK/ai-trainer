"""Structured clarification (PRD-0004 B17, B23, F9, ADR-0015, ADR-0022): a question the athlete
answers by tapping one of a few concrete options. Asking writes nothing but the question itself
(ADR-0015 invariant 3), and the answer is option IDs, never text (invariant 4)."""

from collections.abc import Mapping
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

# What is being asked, as stored in `clarifications.purpose` (ADR-0022): text, not an enum.
SPORT_PURPOSE = "sport"
# The fixed reply whose line sits above a sport question's choice card (ADR-0008): the chat
# finds the card's message by it, as it finds a draft's by its extraction template.
SPORT_QUESTION_TEMPLATE_ID = "sport_question"
# Whether a log beyond the merge window, on its session's own day, is the same session (B16,
# ADR-0014, ticket #166). It blocks a stored draft and is asked on the draft's own card.
SAME_SESSION_PURPOSE = "same_session"
# How to read a log its extraction couldn't read safely (ticket #164): asked by the sport's
# extraction template, whose sport the question's document names.
READING_PURPOSE = "reading"
# The fixed reply above a reading question's choice card, as `SPORT_QUESTION_TEMPLATE_ID` is.
READING_QUESTION_TEMPLATE_ID = "reading_question"
# The same-session question's "New session" option; its other option's ID is the session's.
NEW_SESSION_OPTION = "new"
# The copy keys of its two options, in `components/session_copy.html`.
SAME_SESSION_ADD_COPY_KEY = "same_session_add"
SAME_SESSION_NEW_COPY_KEY = "same_session_new"
# Which exercise a typed name is (B37, ADR-0031, ticket #397). Like the same-session question it
# blocks a stored draft and is asked on the draft's own card, one name at a time.
EXERCISE_PURPOSE = "exercise"
# The exercise question's "Keep my name" option; its others' IDs are the candidate exercises'.
KEEP_NAME_OPTION = "keep"
# Which of the athlete's gyms a climbing draft was at (B29, ADR-0015, ticket #981). It blocks a
# stored draft and is asked on the draft's own card; a gym's option ID is the gym's.
VENUE_PURPOSE = "venue"
VENUE_QUESTION_TEMPLATE_ID = "venue_question"
OUTDOORS_OPTION = "outdoors"
ANOTHER_GYM_OPTION = "another"
VENUE_GYM_COPY_KEY = "venue_gym"
VENUE_OUTDOORS_COPY_KEY = "venue_outdoors"
VENUE_ANOTHER_GYM_COPY_KEY = "venue_another_gym"
# Whether to use the gym an arrival message names, before any climb is logged (ADR-0015, #1026).
# It blocks no draft; its context is a `VenueProposal`, and typing instead cancels it.
VENUE_PROPOSAL_PURPOSE = "venue_proposal"
VENUE_PROPOSAL_TEMPLATE_ID = "venue_proposal"
CONFIRM_OPTION = "confirm"
VENUE_PROPOSAL_CONFIRM_COPY_KEY = "venue_proposal_confirm"
# Where a new resistance band colour ranks among the athlete's bands (B39, ADR-0032, ticket
# #431). It blocks nothing: the log is saved, and the band shows by its label until it is placed.
BAND_PURPOSE = "band"
# Which of the athlete's saved machines a photo shows, or a new one (B48, ADR-0037, ticket #681).
MACHINE_PURPOSE: Literal["machine"] = "machine"
MACHINE_QUESTION_TEMPLATE_ID = "machine_question"
# A photo that shows no gym machine or no likely exercise (B48, ADR-0037, ticket #681).
NOT_A_MACHINE_PURPOSE: Literal["not_a_machine"] = "not_a_machine"
NOT_A_MACHINE_QUESTION_TEMPLATE_ID = "not_a_machine_question"
# Machine choice-card option IDs and copy keys (ADR-0015, ADR-0037).
NEW_MACHINE_OPTION = "new"
TYPE_EXERCISE_OPTION = "type_exercise"
TRY_ANOTHER_PHOTO_OPTION = "try_another_photo"
MACHINE_CANDIDATE_COPY_KEY = "gym_machine_candidate"
MACHINE_NEW_COPY_KEY = "gym_machine_new"
TYPE_EXERCISE_COPY_KEY = "gym_photo_type_exercise"
TRY_ANOTHER_PHOTO_COPY_KEY = "gym_photo_try_another"
# Which saved session on a past date to copy into a new draft (ADR-0015, ticket #953).
COPY_SESSION_PURPOSE: Literal["copy_session"] = "copy_session"
COPY_SESSION_QUESTION_TEMPLATE_ID = "copy_session_question"
COPY_SESSION_OPTION_COPY_KEY = "copy_session_option"
COPY_SESSION_NOT_FOUND_TEMPLATE_ID = "copy_session_not_found"
COPY_SESSION_GYM_ONLY_TEMPLATE_ID = "copy_session_gym_only"
# Fixed replies for resolving open cards and filtering pending drafts from typed chat (#956).
OPEN_CARD_CLARIFY_TEMPLATE_ID = "open_card_clarify"
DRAFT_FILTERED_TEMPLATE_ID = "draft_filtered"
# What a new plan still needs (B57, ADR-0043, #1081), asked one card at a time. Each purpose is also
# its options' copy key, whose `value` param is the answer; the card's `context` is a `PlanInputs`.
type PlanPurpose = Literal["plan_goal", "plan_level", "plan_sessions", "plan_minutes"]
PLAN_QUESTION_TEMPLATE_IDS: Mapping[PlanPurpose, str] = {
    "plan_goal": "plan_goal_question",
    "plan_level": "plan_level_question",
    "plan_sessions": "plan_sessions_question",
    "plan_minutes": "plan_minutes_question",
}
# What those questions block: no draft exists yet.
PLAN_PENDING = "create_plan"

type ClarificationMode = Literal["single", "multi"]
type ClarificationStatus = Literal["open", "answered", "abandoned"]


class ChoiceOption(BaseModel):
    """One tappable answer. `id` is what the athlete's tap sends back; `copy_key` names the
    label and detail a template shows, as a sport's `label_key` does (G5: no user-facing text
    in Python)."""

    model_config = ConfigDict(frozen=True)

    id: str
    copy_key: str
    # Values, not copy, that the option's copy shows, e.g. a session's start time `time`.
    params: dict[str, str] = Field(default_factory=dict)


class Clarification(BaseModel):
    """The `clarifications.clarification` document: the question as written in the persona's
    voice, its options, and the intent it blocks (`pending`). One option is enough only beside
    the free-text escape, which is then the second route (ADR-0015 invariant 2, ticket #397).
    `sport` is the sport whose extraction asked, for a question its tap resumes in that sport
    (ticket #164). `subject` is the name as typed that an exercise question asks about, and
    `typed_name` the name the athlete gave it in the card's name field (ticket #402): text the
    answered row shows, never read by a model. The answer is still the `keep` option's ID.
    `on_card` is the purpose of a question on a draft's card that says it itself, as the gym's
    does (ticket #981)."""

    model_config = ConfigDict(frozen=True)

    question: str
    options: tuple[ChoiceOption, ...] = Field(min_length=1)
    mode: ClarificationMode = "single"
    allow_free_text: bool = True
    # Whether the card offers "Skip for now" though it has no free text (ticket #431).
    skippable: bool = False
    pending: str
    sport: str | None = None
    subject: str | None = None
    typed_name: str | None = None
    on_card: str | None = None
    # Structured context kept across a choice card reload (e.g. a machine reading, ADR-0037).
    context: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _has_a_second_route(self) -> Self:
        if len(self.options) < 2 and not self.allow_free_text:
            raise ValueError("a question with one option needs the free-text escape")
        return self

    @property
    def card_purpose(self) -> str:
        """What this question is, when it is asked on a draft's card: what it says it is, else
        one about a typed name is an exercise question, any other the same-session one."""
        if self.on_card is not None:
            return self.on_card
        return SAME_SESSION_PURPOSE if self.subject is None else EXERCISE_PURPOSE


class StoredClarification(BaseModel):
    """A `clarifications` row. `message_id` is the athlete's message the question blocks, and
    `draft_id` its draft when one is stored."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    conversation_id: UUID
    message_id: UUID
    purpose: str
    clarification: Clarification
    status: ClarificationStatus
    # The stored draft the question blocks, when it blocks one (ADR-0022).
    draft_id: UUID | None = None
    answer_option_ids: tuple[str, ...] | None = None
    created_at: datetime
    # When it was answered or abandoned; `None` while it is open.
    answered_at: datetime | None = None


class ClarificationNotFoundError(Exception):
    """Raised for a clarification that doesn't exist or isn't the user's."""


class ClarificationResolvedError(Exception):
    """Raised for an answer to a clarification that is no longer open."""


class UnknownOptionError(Exception):
    """Raised when an answer names an option ID the question never offered, or the wrong
    number of them for its mode (ADR-0015 invariant 4)."""
