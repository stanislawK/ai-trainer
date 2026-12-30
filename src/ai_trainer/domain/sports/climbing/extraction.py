"""What `climbing.extract` returns (ADR-0008, ADR-0014): an absolute date, how it was found,
each activity with its grade exactly as typed, the session's length and effort (B41, ticket
#964), the gym the log names (B29, #976), a climb's board and wall angle (B55, #982), and drills
beside the climbs (B56, #983).
Code, not the model, decides the scale. A log it can't read safely is a question instead: its
readings, likeliest first (B17, ticket #164)."""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Literal, Self, get_args

from pydantic import (
    BaseModel,
    Discriminator,
    Field,
    JsonValue,
    Tag,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from ai_trainer.domain.clarification import ChoiceOption
from ai_trainer.domain.sports.base import (
    DateSource,
    ExtractionQuestion,
    SessionEnvelope,
    SessionExtraction,
)
from ai_trainer.domain.sports.climbing.normalize import grade_in_scale, normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    MAX_WALL_ANGLE,
    AscentStyle,
    ClimbingActivity,
    ClimbingDrill,
    ClimbingKind,
    ClimbingPayload,
    DrillName,
    RouteRef,
    activity_type,
)
from ai_trainer.domain.sports.session_fields import (
    KG_PER_LB,
    MAX_RPE,
    Effort,
    ExtractedDuration,
    duration_of,
    read_envelope,
    to_seconds,
)
from ai_trainer.domain.venues import Discipline


class ExtractedClimb(BaseModel):
    # Optional, so v1 to v6 outputs still read (#983).
    type: Literal["climb"] = "climb"
    kind: ClimbingKind
    count: int = Field(ge=1)
    grade: str | None = None
    style: AscentStyle | None = None
    attempts: int | None = Field(default=None, ge=1)
    route: RouteRef | None = None
    # Optional, so v1 to v5 outputs still read (#982).
    board: str | None = None
    angle: int | None = Field(default=None, ge=0, le=MAX_WALL_ANGLE)

    @field_validator("angle", mode="wrap")
    @classmethod
    def _unusable_is_no_angle(
        cls, value: object, handler: ValidatorFunctionWrapHandler
    ) -> int | None:
        """One odd angle never fails the whole draft, which the athlete checks before saving."""
        try:
            angle: int | None = handler(value)
        except ValidationError:
            return None
        return angle

    @field_validator("grade")
    @classmethod
    def _blank_is_no_grade(cls, value: str | None) -> str | None:
        return value if value is None or value.strip() else None


class ExtractedLoad(BaseModel):
    value: float = Field(gt=0, allow_inf_nan=False)
    unit: Literal["kg", "lb"] = "kg"

    @field_validator("unit", mode="before")
    @classmethod
    def _kg_when_unsaid(cls, value: object) -> object:
        return "kg" if value is None else value

    def kg(self) -> float:
        return round(self.value * (KG_PER_LB if self.unit == "lb" else 1), 2)


class ExtractedDrill(BaseModel):
    type: Literal["drill"]
    name: DrillName
    sets: int | None = Field(default=None, ge=1)
    reps: int | None = Field(default=None, ge=1)
    work: ExtractedDuration | None = None
    rest: ExtractedDuration | None = None
    edge_mm: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    added_load: ExtractedLoad | None = None

    @field_validator("sets", "reps", "work", "rest", "edge_mm", "added_load", mode="wrap")
    @classmethod
    def _unusable_is_unstated(cls, value: object, handler: ValidatorFunctionWrapHandler) -> object:
        """One odd measure never fails the whole draft, as with a climb's angle."""
        try:
            return handler(value)
        except ValidationError:
            return None

    def to_drill(self) -> ClimbingDrill:
        """A measure too small to keep, such as 0.2 s, is left out."""
        return ClimbingDrill(
            type="drill",
            name=self.name,
            sets=self.sets,
            reps=self.reps,
            work_s=_seconds(self.work),
            rest_s=_seconds(self.rest),
            edge_mm=self.edge_mm,
            added_load_kg=(self.added_load.kg() or None) if self.added_load else None,
        )

    @classmethod
    def from_drill(cls, drill: ClimbingDrill) -> Self:
        return cls(
            type="drill",
            name=drill.name,
            sets=drill.sets,
            reps=drill.reps,
            work=_duration(drill.work_s),
            rest=_duration(drill.rest_s),
            edge_mm=drill.edge_mm,
            added_load=None
            if drill.added_load_kg is None
            else ExtractedLoad(value=drill.added_load_kg),
        )


def _seconds(duration: ExtractedDuration | None) -> int | None:
    return None if duration is None else to_seconds(duration.value, duration.unit) or None


def _duration(seconds: int | None) -> ExtractedDuration | None:
    return None if seconds is None else ExtractedDuration(value=seconds, unit="s")


type ExtractedActivity = Annotated[
    Annotated[ExtractedClimb, Tag("climb")] | Annotated[ExtractedDrill, Tag("drill")],
    Discriminator(activity_type),
]


class ClimbingExtraction(SessionExtraction):
    activities: list[ExtractedActivity] = Field(min_length=1)
    # The whole session's, never one climb's; optional, so v1 to v3 outputs still read.
    session_duration: ExtractedDuration | None = None
    effort: Effort | None = None
    rpe: int | None = Field(default=None, ge=1, le=MAX_RPE)
    # The gym the log names; optional, so v1 to v4 outputs still read (#976).
    gym: str | None = None

    def envelope(self) -> SessionEnvelope:
        return read_envelope(self.session_duration, self.effort, self.rpe)

    def gym_name(self) -> str | None:
        return self.gym

    def answered(self, answer: ChoiceOption) -> Self:
        """The climbs the reading question was about, those at the grade its option shows,
        take the picked kind; every other climb stays as the message said, and one on a
        training board is always a boulder (#982). A drill has no kind. The option shows the
        grade in its kind's scale, so letter case is not compared. An option that is no
        reading changes nothing."""
        grade = answer.params.get("grade")
        if answer.id not in get_args(ClimbingKind.__value__) or grade is None:
            return self
        return self.model_copy(
            update={
                "activities": [
                    climb.model_copy(update={"kind": answer.id})
                    if isinstance(climb, ExtractedClimb)
                    and climb.board is None
                    and climb.grade is not None
                    and climb.grade.strip().lower() == grade.lower()
                    else climb
                    for climb in self.activities
                ]
            }
        )

    def at_discipline(self, discipline: Discipline) -> Self:
        """Every climb in the confirmed discipline, but one on a training board, which is always a
        boulder (#982)."""
        return self.model_copy(
            update={
                "activities": [
                    climb.model_copy(update={"kind": discipline.value})
                    if isinstance(climb, ExtractedClimb) and climb.board is None
                    else climb
                    for climb in self.activities
                ]
            }
        )

    def to_payload(self) -> ClimbingPayload:
        return ClimbingPayload(
            activities=[
                climb.to_drill()
                if isinstance(climb, ExtractedDrill)
                else ClimbingActivity(
                    kind=climb.kind,
                    count=climb.count,
                    grade=normalize_grade(climb.grade, climb.kind)
                    if climb.grade is not None
                    else None,
                    style=climb.style,
                    attempts=climb.attempts,
                    route=climb.route,
                    board=climb.board,
                    angle=climb.angle,
                )
                for climb in self.activities
            ]
        )

    @classmethod
    def from_draft(
        cls,
        payload: Mapping[str, JsonValue],
        *,
        occurred_on: date,
        date_source: DateSource,
        envelope: SessionEnvelope,
    ) -> Self:
        return cls(
            occurred_on=occurred_on,
            date_source=date_source,
            activities=[
                ExtractedDrill.from_drill(climb)
                if isinstance(climb, ClimbingDrill)
                else ExtractedClimb(
                    kind=climb.kind,
                    count=climb.count,
                    grade=climb.grade.original if climb.grade is not None else None,
                    style=climb.style,
                    attempts=climb.attempts,
                    route=climb.route,
                    board=climb.board,
                    angle=climb.angle,
                )
                for climb in ClimbingPayload.model_validate(payload).activities
            ],
            session_duration=duration_of(envelope),
            rpe=envelope.rpe,
        )


class ClimbingReading(BaseModel):
    """One way to read the log: what kind of climbing it was, and the grade that reading turns
    on, exactly as typed."""

    kind: ClimbingKind
    grade: str = Field(min_length=1)


# A reading's option copy, in `components/climbing_copy.html`, is this plus its kind.
_READING_COPY_KEY = "climbing_reading_"


class ClimbingQuestion(ExtractionQuestion):
    readings: list[ClimbingReading] = Field(min_length=2)

    @field_validator("readings")
    @classmethod
    def _one_reading_per_kind(cls, readings: list[ClimbingReading]) -> list[ClimbingReading]:
        # The kind is the option's ID, which the athlete's tap sends back (ADR-0015 invariant 4).
        if len({reading.kind for reading in readings}) != len(readings):
            raise ValueError("each reading needs a kind of its own")
        return readings

    def options(self) -> tuple[ChoiceOption, ...]:
        return tuple(
            ChoiceOption(
                id=reading.kind,
                copy_key=f"{_READING_COPY_KEY}{reading.kind}",
                params={"grade": grade_in_scale(reading.grade, reading.kind)},
            )
            for reading in self.readings
        )


def recent_kinds(payloads: Sequence[Mapping[str, JsonValue]]) -> tuple[str, ...]:
    """The climbing kinds of the athlete's recent sessions, each once, from the most recent
    session first (ticket #164). A drill has none, so a drill-only session adds none."""
    kinds: dict[str, None] = {}
    for payload in payloads:
        for activity in ClimbingPayload.model_validate(payload).climbs:
            kinds.setdefault(activity.kind)
    return tuple(kinds)
