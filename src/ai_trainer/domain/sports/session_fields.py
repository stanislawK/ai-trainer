"""A session's length and effort as an `<sport>.extract` template returns them (PRD 0015 B41,
ADR-0022, tickets #622 and #964), shared by the sports that read them. The model copies the
number and picks the unit or the word; code reads them as minutes and an RPE. Each sport declares
the fields itself, since a shared base class would put them ahead of its own in the output
schema the model sees."""

import math
from collections.abc import Mapping
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from ai_trainer.domain.sports.base import SessionEnvelope

SECONDS_PER_MINUTE = 60
SECONDS_PER_HOUR = 3600
# A set or a session past a day is a typo.
MAX_DURATION_S = 86_400
MAX_RPE = 10
KG_PER_LB = 0.45359237

type DurationUnit = Literal["s", "min", "h"]

# How hard the athlete said the session was, as a closed word the model picks ("hard",
# "ciężko"); code reads it as an RPE through `RPE_OF_EFFORT` (owner's table, ticket #622).
type Effort = Literal["very_easy", "easy", "moderate", "hard", "very_hard", "max"]

RPE_OF_EFFORT: Mapping[Effort, int] = {
    "very_easy": 2,
    "easy": 3,
    "moderate": 5,
    "hard": 7,
    "very_hard": 9,
    "max": 10,
}


def to_seconds(value: float, unit: DurationUnit) -> int:
    match unit:
        case "s":
            return round(value)
        case "min":
            return round(value * SECONDS_PER_MINUTE)
        case "h":
            return round(value * SECONDS_PER_HOUR)


class ExtractedDuration(BaseModel):
    value: float = Field(gt=0)
    unit: DurationUnit

    # Checked here, on the model's own output, so a wild value is sent back to it: the athlete
    # has no field to correct one until #398.
    @model_validator(mode="after")
    def _fits_a_day(self) -> Self:
        if to_seconds(self.value, self.unit) > MAX_DURATION_S:
            raise ValueError("a time is at most a day")
        return self


def read_envelope(
    duration: ExtractedDuration | None, effort: Effort | None, rpe: int | None
) -> SessionEnvelope:
    """The length in whole minutes, a part minute counted as one; a stated RPE over the effort
    word's."""
    return SessionEnvelope(
        duration_min=None
        if duration is None
        else max(1, math.ceil(to_seconds(duration.value, duration.unit) / SECONDS_PER_MINUTE)),
        rpe=rpe if rpe is not None else (None if effort is None else RPE_OF_EFFORT[effort]),
    )


def duration_of(envelope: SessionEnvelope) -> ExtractedDuration | None:
    """The length a stored draft holds, in the shape a template returns it."""
    length = envelope.duration_min
    return None if length is None else ExtractedDuration(value=length, unit="min")
