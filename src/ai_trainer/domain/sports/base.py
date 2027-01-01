from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ai_trainer.domain.clarification import ChoiceOption
from ai_trainer.domain.venues import Discipline, Venue, VenueArrival

# How an extraction found `occurred_on` (ADR-0014): typed as a date, resolved from a relative
# expression, or today because the message gave none.
type DateSource = Literal["stated", "relative", "assumed_today"]


class SessionEnvelope(BaseModel):
    """The session's own length and effort as the log gave them (ADR-0022), which the draft
    carries as `duration_min` and `rpe`; empty where the log gave none (ticket #622)."""

    model_config = ConfigDict(frozen=True)

    duration_min: int | None = Field(default=None, ge=1, le=1440)
    rpe: int | None = Field(default=None, ge=1, le=10)


class SessionExtraction(BaseModel):
    """What every `<sport>.extract` template returns (ADR-0006, ADR-0014): an absolute date and
    how it was found, plus the sport's own fields, which only its plugin turns into a payload."""

    occurred_on: date
    date_source: DateSource

    def to_payload(self) -> BaseModel:
        """The sport payload this extraction describes, at the plugin's current version."""
        raise NotImplementedError

    @classmethod
    def from_draft(
        cls,
        payload: Mapping[str, JsonValue],
        *,
        occurred_on: date,
        date_source: DateSource,
        envelope: SessionEnvelope,
    ) -> Self:
        """The extraction a stored draft reads as, the inverse of `to_payload` (ticket #808), so a
        confirmed draft can be an eval case's expected output. A length or RPE the template never
        reports is left out. Raises `ValueError` for a payload this shape can't hold; nothing is
        guessed."""
        raise NotImplementedError

    def envelope(self) -> SessionEnvelope:
        """The session's length and effort this extraction reports, read in code by its plugin
        (ticket #622); empty for a sport whose template reports neither."""
        return SessionEnvelope()

    def gym_name(self) -> str | None:
        """The gym the log names (ADR-0027, #976), which code matches to the athlete's own;
        `None` for a sport whose template reads none."""
        return None

    def answered(self, answer: ChoiceOption) -> Self:
        """This extraction as the option the athlete picked on its sport's question reads it
        (ticket #164), enforced in code rather than trusted to the model; unchanged for a sport
        that never asks."""
        return self

    def at_discipline(self, discipline: Discipline) -> Self:
        """This extraction with every activity the athlete's confirmed arrival covers in that
        `discipline` (#1026), enforced in code as `answered` is; unchanged for a sport that has
        none."""
        return self


class ExtractionQuestion(BaseModel):
    """What a `<sport>.extract` template returns in place of a draft when it can't read the log
    safely (B17, ADR-0015, ticket #164): the readings it weighs, likeliest first, which only its
    plugin turns into options."""

    def options(self) -> tuple[ChoiceOption, ...]:
        """One option per reading, likeliest first, each with a copy key and the values that
        tell the options apart."""
        raise NotImplementedError


class QuestionSpec(BaseModel):
    """The question a plugin's extraction may return instead of a draft, and the first
    template version that knows how to ask it (earlier ones stay registered for evals)."""

    model_config = ConfigDict(frozen=True)

    type: type[ExtractionQuestion]
    since_version: int


# The sport's own context from the athlete's recent sessions, most recent first, read from
# their stored payloads for the extraction's deps (ticket #164): what climbing kinds they do.
type RecentContext = Callable[[Sequence[Mapping[str, JsonValue]]], tuple[str, ...]]


# The athlete's edit of a draft's payload (F2): the stored payload and the edit form's sport
# fields in, the payload at the plugin's current version out. Raises `ValidationError` located
# at the payload's own fields.
type PayloadEdit = Callable[[Mapping[str, JsonValue], Mapping[str, JsonValue]], BaseModel]


class CopiedDraftEditError(Exception):
    """Inline edits on a copied session draft failed validation or excluded every exercise
    (ticket #955). Nothing is written to the database."""

    def __init__(self, errors: dict[str, str], *, all_excluded: bool = False) -> None:
        super().__init__(f"invalid copied draft edit: {sorted(errors)}")
        self.errors = errors
        self.all_excluded = all_excluded


# Inline edits and exclusions on a copied session draft (ticket #955): stored payload, raw
# `copied.<i>.<field>` strings, and excluded exercise indices in; updated payload out.
type CopiedPayloadEdit = Callable[
    [Mapping[str, JsonValue], Mapping[str, str], frozenset[int]], BaseModel
]

# Candidate display names per activity in a stored payload (ADR-0022, ticket #956), so core
# draft filtering never reads raw payload keys.
type ActivityNames = Callable[[Mapping[str, JsonValue]], tuple[tuple[str, ...], ...]]

# Recompute venue-dependent fields (e.g. climbing grade scales) for a stored payload (ADR-0027,
# ticket #974).
type VenueReread = Callable[[Mapping[str, JsonValue], Venue | None], BaseModel]


class ExtractionSpec(BaseModel):
    """The extraction template a plugin names (ADR-0006): its ID and version under
    `llm/prompts/`, the model its output is validated against, the payload version that
    output's `to_payload` writes (ADR-0022 invariant 4), and how the athlete's edit of a draft
    applies to that payload. A plugin may also name the question its template can return
    instead of a draft, and the context it reads from the athlete's recent sessions (ticket
    #164)."""

    model_config = ConfigDict(frozen=True)

    template_id: str
    version: int
    output_type: type[SessionExtraction]
    payload_type: type[BaseModel]
    payload_version: int
    apply_edit: PayloadEdit
    apply_copied_edit: CopiedPayloadEdit | None = None
    activity_names: ActivityNames | None = None
    reread_for_venue: VenueReread | None = None
    question: QuestionSpec | None = None
    recent: RecentContext | None = None


class AnswerSpec(BaseModel):
    """The template that answers questions about a sport (B40, ADR-0008): its ID and version
    under `llm/prompts/`. A sport without one keeps the "not yet" reply."""

    model_config = ConfigDict(frozen=True)

    template_id: str
    version: int


class ArrivalSpec(BaseModel):
    """How a sport done at a gym reads a message that only says the athlete is at one
    (ADR-0015, #1026), whether a later log's message leaves the gym and the discipline they
    confirmed open, and whether a message says an arrival read as an exercise was this sport
    (#1027)."""

    model_config = ConfigDict(frozen=True)

    read: Callable[[str], VenueArrival | None]
    inherits_gym: Callable[[str], bool]
    inherits_discipline: Callable[[str], bool]
    claims_correction: Callable[[str], bool]


# What a plan's main step can carry beyond what to do and how much (PRD 0019 B10).
type StepField = Literal[
    "exercise_key",
    "alternative_keys",
    "difficulty_guidance",
    "effort_feel",
    "rest",
    "stop_cue",
]

# Words a plan explains in brackets wherever it uses them; a sport adds its own.
TRAINING_JARGON = (
    "RPE",
    "DOMS",
    "VO2max",
    "anaerobic",
    "deload",
    "hypertrophy",
    "macrocycle",
    "mesocycle",
    "microcycle",
    "periodization",
    "periodisation",
    "progressive overload",
    "supercompensation",
)


class GoalChoice(BaseModel):
    """A goal offered to an athlete who has none. `text` becomes the plan's goal."""

    model_config = ConfigDict(frozen=True)

    id: str
    text: str


# For a sport that offers none of its own.
GENERAL_GOALS = (
    GoalChoice(id="get_fitter", text="Get fitter"),
    GoalChoice(id="train_regularly", text="Train regularly"),
    GoalChoice(id="stay_healthy", text="Stay healthy"),
)


class PlanSpec(BaseModel):
    """What generating a plan in a sport needs (ADR-0043, #1079): the movements its catalogue is
    searched for (none when it has no catalogue), the knowledge searches, the fields every main
    step must carry, its jargon, the goals offered to an athlete with none, likeliest first (#1081),
    how a planned workout prefills a session draft (#1083), and whether each step also keeps its
    times as numbers (#1080)."""

    model_config = ConfigDict(frozen=True)

    movements: tuple[str, ...] = ()
    knowledge_queries: tuple[str, ...]
    required_fields: tuple[StepField, ...]
    jargon: tuple[str, ...]
    goal_choices: tuple[GoalChoice, ...] = Field(default=GENERAL_GOALS, min_length=1)
    prefill_draft_payload: Callable[[Mapping[str, JsonValue]], dict[str, JsonValue]] | None = None
    timed_steps: bool = False


class SportPlugin(BaseModel):
    """What the app knows about a sport (ADR-0006): an ID, the key its label is looked up by
    in templates (G5), its Lucide icon and, once the sport can be logged, its extraction
    template, and once it can be asked about, its answer template. Load calculators join this
    as they land."""

    model_config = ConfigDict(frozen=True)

    id: str
    label_key: str
    icon: str
    extraction: ExtractionSpec | None = None
    answers: AnswerSpec | None = None
    # Whether a session of it happens at one of the athlete's gyms or outdoors (ADR-0027), so
    # its draft card asks where.
    has_venue: bool = False
    # Whether a message that only says where the athlete is asks to use that gym (#1026).
    arrival: ArrivalSpec | None = None
    # The `router_fast` yes/no question whose sure answer makes a log this sport's (B23, #984),
    # for wording its sport question leaves split.
    sure_log_question: str | None = None
    # What a training plan in it needs; a sport without one has no plans yet (#1079).
    plan: PlanSpec | None = None


# Every sport payload carries its activities under this key (ADR-0006, ADR-0022).
_ACTIVITIES = "activities"


def extend_payload(
    payload_type: type[BaseModel],
    session: Mapping[str, JsonValue],
    addition: Mapping[str, JsonValue],
) -> BaseModel:
    """The session's payload with the addition's activities after its own (B16, ticket #165),
    read and validated by the sport's payload model. Raises `ValidationError` when either
    payload, or the result, doesn't read."""
    own = payload_type.model_validate(session).model_dump(mode="json")
    added = payload_type.model_validate(addition).model_dump(mode="json")
    return payload_type.model_validate(
        {**own, _ACTIVITIES: [*own[_ACTIVITIES], *added[_ACTIVITIES]]}
    )


def withdraw_payload(
    payload_type: type[BaseModel],
    session: Mapping[str, JsonValue],
    addition: Mapping[str, JsonValue],
) -> BaseModel:
    """The session's payload without the addition's activities, each removed once, the latest
    match first (B4 for a log added to a session, ticket #165). An activity the session no
    longer has is skipped. Raises `ValidationError` when the result doesn't read, e.g. when
    nothing is left."""
    own = payload_type.model_validate(session).model_dump(mode="json")
    added = payload_type.model_validate(addition).model_dump(mode="json")
    kept = list(own[_ACTIVITIES])
    for activity in added[_ACTIVITIES]:
        for index in range(len(kept) - 1, -1, -1):
            if kept[index] == activity:
                del kept[index]
                break
    return payload_type.model_validate({**own, _ACTIVITIES: kept})
