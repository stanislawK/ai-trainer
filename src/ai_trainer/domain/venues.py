"""The athlete's own climbing gyms and how each grades (ADR-0027, B27). A gym's grading is its
own scale: nothing here reads a gym's "6" as a Font or French grade."""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic_core import PydanticCustomError

from ai_trainer.domain.venue_directory import DirectoryMatch

MAX_NAME_LENGTH = 80
MAX_NUMBER = 100
MIN_COLOURS, MAX_COLOURS = 2, 30

type StandardScale = Literal["french", "font", "kurtyka", "uiaa", "v", "yds"]

# Mirrors `domain/sports/climbing/normalize.py` without importing it (avoids circular import).
_FONT_GRADE = re.compile(r"[3-9][ABC]\+?")
_FRENCH_GRADE = re.compile(r"[3-9][abc]\+?")


class DuplicateVenueNameError(Exception):
    """The athlete already has a gym of that name, in any case."""


class InvalidVenueNameError(Exception):
    """A gym name that is empty or longer than `MAX_NAME_LENGTH` after tidying."""


class VenueNotFoundError(Exception):
    """No gym with that ID, or not the athlete's own."""


class Discipline(StrEnum):
    BOULDER = "boulder"
    LEAD = "lead"
    TOP_ROPE = "top_rope"


def _one_line(value: object) -> object:
    """Single spaces, and no NUL, which PostgreSQL can't store."""
    return " ".join(value.replace("\x00", "").split()) if isinstance(value, str) else value


def _in_order(disciplines: tuple[Discipline, ...]) -> tuple[Discipline, ...]:
    return tuple(d for d in Discipline if d in disciplines)


def _distinct(colours: tuple[str, ...]) -> tuple[str, ...]:
    if len({colour.casefold() for colour in colours}) < len(colours):
        raise PydanticCustomError("repeated_colour", "Each colour is listed once.")
    return colours


type _Colour = Annotated[
    str, StringConstraints(min_length=1, max_length=30), BeforeValidator(_one_line)
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class StepEquivalent(_Frozen):
    """What the athlete says one step of the gym's scale equals."""

    original: str
    scale: Literal["font", "french"]


class _StepGrading(_Frozen, ABC):
    # From a step to its equivalent; #979 lets the athlete enter them.
    equivalents: Mapping[str, StepEquivalent] = Field(default_factory=dict)

    @property
    @abstractmethod
    def steps(self) -> tuple[str, ...]: ...

    @model_validator(mode="after")
    def _maps_only_its_steps(self) -> Self:
        if not self.equivalents.keys() <= set(self.steps):
            raise PydanticCustomError("unknown_step", "Only a step of the scale has an equivalent.")
        return self


class NumbersGrading(_StepGrading):
    type: Literal["numbers"] = "numbers"
    min: int = Field(ge=0, le=MAX_NUMBER)
    max: int = Field(ge=0, le=MAX_NUMBER)

    @property
    def steps(self) -> tuple[str, ...]:
        return tuple(str(step) for step in range(self.min, self.max + 1))

    @model_validator(mode="after")
    def _runs_upwards(self) -> Self:
        if self.min >= self.max:
            raise PydanticCustomError("reversed_range", "The range starts below its end.")
        return self


class ColoursGrading(_StepGrading):
    """Colours from the easiest to the hardest."""

    type: Literal["colours"] = "colours"
    colours: Annotated[
        tuple[_Colour, ...],
        Field(min_length=MIN_COLOURS, max_length=MAX_COLOURS),
        AfterValidator(_distinct),
    ]

    @property
    def steps(self) -> tuple[str, ...]:
        return self.colours


class StandardGrading(_Frozen):
    type: Literal["standard"] = "standard"
    scale: StandardScale


type VenueGrading = Annotated[
    NumbersGrading | ColoursGrading | StandardGrading, Field(discriminator="type")
]


class VenueDetails(_Frozen):
    """What the athlete enters about a gym. A null grading is one they haven't told us."""

    name: Annotated[
        str,
        StringConstraints(min_length=1, max_length=MAX_NAME_LENGTH),
        BeforeValidator(_one_line),
    ]
    disciplines: Annotated[tuple[Discipline, ...], AfterValidator(_in_order)] = ()
    boulder_grading: VenueGrading | None = None
    route_grading: VenueGrading | None = None


class Venue(VenueDetails):
    id: UUID

    @property
    def has_mapping(self) -> bool:
        return any(
            isinstance(grading, _StepGrading) and bool(grading.equivalents)
            for grading in (self.boulder_grading, self.route_grading)
        )

    def equivalent_for(self, kind: str | None, original: str) -> StepEquivalent | None:
        if kind == "boulder":
            grading = self.boulder_grading
        elif kind in {"lead", "top_rope"}:
            grading = self.route_grading
        else:
            return None
        if not isinstance(grading, _StepGrading) or not grading.equivalents:
            return None
        target = original.casefold()
        for step, equivalent in grading.equivalents.items():
            if step.casefold() == target:
                return equivalent
        return None


def _unset(value: object) -> bool:
    return not value


class VenueArrival(_Frozen):
    """What a message that only says where the athlete is tells (#1026): the gym as typed and
    what they climb there."""

    name: str
    discipline: Discipline


class VenueProposal(VenueArrival):
    """The arrival a `venue_proposal` question asks about, as its context stores it: `venue_id`
    is the athlete's own gym of that name, and once confirmed the gym the confirm used. A gym found
    under another name than the typed one keeps that as `typed_name`, and one from the directory
    its source as `directory`; `candidates` are the directory's gyms a question of several offers,
    by option ID (#1028). Each is stored only when set."""

    venue_id: UUID | None = None
    typed_name: str | None = Field(default=None, exclude_if=_unset)
    directory: DirectoryMatch | None = Field(default=None, exclude_if=_unset)
    candidates: tuple[DirectoryMatch, ...] = Field(default=(), exclude_if=_unset)

    def edited(self, name: str) -> Self:
        """The proposal under the name the athlete gave it instead. Neither the match nor the
        typed name says anything about that gym."""
        return type(self)(name=name, discipline=self.discipline)

    def picked(self, option_id: str) -> Self:
        """The proposal of the one gym tapped among several: a directory candidate, else a gym
        of the athlete's own, whose name its row says."""
        typed = self.typed_name or self.name
        found = next((c for c in self.candidates if str(c.directory_venue_id) == option_id), None)
        if found is None:
            return type(self)(
                name=self.name,
                discipline=self.discipline,
                venue_id=UUID(option_id),
                typed_name=typed,
            )
        return type(self)(
            name=found.name, discipline=self.discipline, typed_name=typed, directory=found
        )


def parse_step_equivalent(raw: str) -> StepEquivalent | None:
    """Parses a Font or French equivalent grade; blank returns None, else raises ValueError."""
    cleaned = raw.replace("\x00", "").strip()
    if not cleaned:
        return None
    if _FONT_GRADE.fullmatch(cleaned):
        return StepEquivalent(original=cleaned, scale="font")
    if _FRENCH_GRADE.fullmatch(cleaned):
        return StepEquivalent(original=cleaned, scale="french")
    raise ValueError("Use a Font or French grade (e.g. 6B or 6b).")


def validate_venue_name(raw: str) -> str:
    """Tidies and validates a gym name using `VenueDetails`'s rule (1..80 chars, single spaces,
    no NUL)."""
    try:
        return VenueDetails(name=raw).name
    except ValidationError:
        raise InvalidVenueNameError from None


def match_gym(name: str | None, gyms: Sequence[Venue], message: str) -> Venue | str | None:
    """The gym a log names (B29, #976): the athlete's own gym of that name, in any letter case,
    else the name of a new one when the message holds it, so a model never invents a gym. A saved
    gym isn't checked against the message, since the athlete may inflect it ("na Murallu"); that
    the latest message names it rests on the prompt. `None` when there is no name, or not one a
    gym could have."""
    try:
        named = validate_venue_name(name or "")
    except InvalidVenueNameError:
        return None
    saved = next((gym for gym in gyms if gym.name.casefold() == named.casefold()), None)
    if saved is not None:
        return saved
    typed = " ".join(message.split()).casefold()
    return named if named.casefold() in typed else None


def carry_equivalents(old: VenueGrading | None, new: VenueGrading | None) -> VenueGrading | None:
    """`new` with the equivalents of `old` for every step they share, so saving a form that
    doesn't show the mapping never wipes it. One that `new` gives itself wins."""
    if not isinstance(old, _StepGrading) or not isinstance(new, _StepGrading):
        return new
    if old.type != new.type:
        return new
    known = {step.casefold(): equivalent for step, equivalent in old.equivalents.items()}
    kept = {step: known[step.casefold()] for step in new.steps if step.casefold() in known}
    return new.model_copy(update={"equivalents": {**kept, **new.equivalents}})
