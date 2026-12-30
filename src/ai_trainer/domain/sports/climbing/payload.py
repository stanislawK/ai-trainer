"""Climbing payload v4 (ADR-0006, ADR-0022, ADR-0027). Only this model reads or writes a
climbing session's `payload`; a change bumps `CLIMBING_PAYLOAD_VERSION` and older versions stay
readable on read (ADR-0022 invariant 4): v1 and v2 have no board or angle, so both read empty,
and v1 to v3 hold only climbs, with no `type` (B56, #983)."""

from collections.abc import Iterable, Mapping
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StringConstraints,
    Tag,
    field_validator,
)

from ai_trainer.domain.sports.session_fields import MAX_DURATION_S

CLIMBING_SPORT_ID = "climbing"
CLIMBING_PAYLOAD_VERSION = 4
# The steepest wall angle a climb can carry, in degrees (PRD 0015 B55).
MAX_WALL_ANGLE = 90

type ClimbingKind = Literal["boulder", "lead", "top_rope"]
type AscentStyle = Literal["onsight", "flash", "redpoint", "repeat", "attempt"]
type GradeScale = Literal["font", "french", "gym", "kurtyka", "uiaa", "v", "yds"]


class Grade(BaseModel):
    """A grade as the athlete typed it (B20). `original` and `scale` are the truth. `french`
    and `ordinal` are derived and stay null until M5's conversion fills them on read
    (ADR-0022 Consequences, owner-directed 2026-10-12)."""

    model_config = ConfigDict(frozen=True)

    original: str
    scale: GradeScale | None
    french: str | None = None
    ordinal: int | None = None


class RouteRef(BaseModel):
    """A route the athlete named (ADR-0006 route identity). Optional, and never resolved here."""

    name: str = Field(min_length=1)
    crag: str | None = None


class ClimbingActivity(BaseModel):
    type: Literal["climb"] = "climb"
    kind: ClimbingKind
    count: int = Field(ge=1)
    grade: Grade | None = None
    style: AscentStyle | None = None
    attempts: int | None = Field(default=None, ge=1)
    route: RouteRef | None = None
    # The training board as typed ("MoonBoard") and the wall's angle, each only when stated (B55).
    board: str | None = None
    angle: int | None = Field(default=None, ge=0, le=MAX_WALL_ANGLE)

    @field_validator("board")
    @classmethod
    def _trimmed_or_none(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None


DrillName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ClimbingDrill(BaseModel):
    """Structured training beside climbs, such as a hangboard, a campus board or 4x4s (B56): the
    name as the athlete said it and each measure only when stated. It has no grade."""

    type: Literal["drill"]
    name: DrillName
    sets: int | None = Field(default=None, ge=1)
    reps: int | None = Field(default=None, ge=1)
    work_s: int | None = Field(default=None, ge=1, le=MAX_DURATION_S)
    # The rest between sets, when a log states that and a rest between reps (ADR-0032).
    rest_s: int | None = Field(default=None, ge=1, le=MAX_DURATION_S)
    edge_mm: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    added_load_kg: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def activity_type(activity: object) -> object:
    """The union tag of an activity, stored or built. One with no `type` is a climb."""
    if isinstance(activity, Mapping):
        return activity.get("type", "climb")
    return getattr(activity, "type", "climb")


type LoggedActivity = Annotated[
    Annotated[ClimbingActivity, Tag("climb")] | Annotated[ClimbingDrill, Tag("drill")],
    Discriminator(activity_type),
]


def climbs_of(activities: Iterable[LoggedActivity]) -> tuple[ClimbingActivity, ...]:
    return tuple(entry for entry in activities if isinstance(entry, ClimbingActivity))


class ClimbingPayload(BaseModel):
    sport: Literal["climbing"] = "climbing"
    activities: list[LoggedActivity] = Field(min_length=1)

    @property
    def climbs(self) -> tuple[ClimbingActivity, ...]:
        """The activities that are climbs, for what reads kinds and grades."""
        return climbs_of(self.activities)
