"""Climbing payload v3 (ADR-0006, ADR-0022, ADR-0027). Only this model reads or writes a
climbing session's `payload`; a change bumps `CLIMBING_PAYLOAD_VERSION` and older versions stay
readable on read (ADR-0022 invariant 4): v1 and v2 have no board or angle, so both read empty."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

CLIMBING_SPORT_ID = "climbing"
CLIMBING_PAYLOAD_VERSION = 3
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


class ClimbingPayload(BaseModel):
    sport: Literal["climbing"] = "climbing"
    activities: list[ClimbingActivity] = Field(min_length=1)
