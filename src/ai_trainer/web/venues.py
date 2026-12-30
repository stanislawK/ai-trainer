"""My gyms in Settings (PRD 0015 B27, F18, ADR-0027, #967). Every write answers with the whole
section, its status saying how it went: 422 with the refused form open and its fields marked, 404
with a notice when the gym isn't in the athlete's list."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Self
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from pydantic_core import ErrorDetails
from starlette.datastructures import FormData
from starlette.templating import Jinja2Templates

from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.users import User
from ai_trainer.domain.venues import (
    MAX_NUMBER,
    ColoursGrading,
    Discipline,
    DuplicateVenueNameError,
    NumbersGrading,
    StepEquivalent,
    Venue,
    VenueDetails,
    VenueGrading,
    VenueNotFoundError,
    parse_step_equivalent,
)
from ai_trainer.web.chat.context import NOT_FOUND, UNPROCESSABLE, parse_id

_SECTION = "partials/settings/my_gyms.html"

type Group = Literal["boulder", "route"]
GROUPS: Mapping[Group, frozenset[Discipline]] = {
    "boulder": frozenset({Discipline.BOULDER}),
    "route": frozenset({Discipline.LEAD, Discipline.TOP_ROPE}),
}
# The standard scales each group offers beside the gym's own numbers and colours.
SCALES: Mapping[Group, tuple[str, ...]] = {
    "boulder": ("font", "v"),
    "route": ("french", "kurtyka", "uiaa", "yds"),
}


def _parse_equivalents(
    group: Group, typed: GradingForm
) -> tuple[dict[str, StepEquivalent], dict[str, str]]:
    """Validates typed equivalents for the group's current steps, ignoring dropped steps."""
    typed_cf = {step.casefold(): raw for step, raw in typed.equivalents.items()}
    valid: dict[str, StepEquivalent] = {}
    problems: dict[str, str] = {}
    for step in typed.steps:
        raw = typed_cf.get(step.casefold(), "")
        if not raw.strip():
            continue
        try:
            parsed = parse_step_equivalent(raw)
        except ValueError:
            problems[f"{group}_eq:{step}"] = "grade"
        else:
            if parsed is not None:
                valid[step] = parsed
    return valid, problems


@dataclass(frozen=True)
class GradingForm:
    """One group's grading fields as typed. An empty `type` is "not set"."""

    type: str = ""
    min: str = ""
    max: str = ""
    colours: str = ""
    equivalents: Mapping[str, str] = field(default_factory=dict)
    mapping_sent: bool = False

    @property
    def steps(self) -> tuple[str, ...]:
        """The steps implied by the currently typed range or colour list."""
        if self.type == "numbers":
            try:
                low, high = int(self.min), int(self.max)
            except ValueError:
                return ()
            if 0 <= low < high <= MAX_NUMBER:
                return tuple(str(step) for step in range(low, high + 1))
            return ()
        if self.type == "colours":
            return tuple(
                " ".join(colour.replace("\x00", "").split())
                for colour in self.colours.split(",")
                if colour.strip()
            )
        return ()

    def equivalent_text(self, step: str) -> str:
        """The typed equivalent for `step`, matching case-insensitively across re-renders."""
        folded = step.casefold()
        for key, value in self.equivalents.items():
            if key.casefold() == folded:
                return value
        return ""

    @classmethod
    def of(cls, grading: VenueGrading | None) -> Self:
        if grading is None:
            return cls()
        if isinstance(grading, NumbersGrading):
            return cls(
                "numbers",
                min=str(grading.min),
                max=str(grading.max),
                equivalents={step: eq.original for step, eq in grading.equivalents.items()},
            )
        if isinstance(grading, ColoursGrading):
            return cls(
                "colours",
                colours=", ".join(grading.colours),
                equivalents={step: eq.original for step, eq in grading.equivalents.items()},
            )
        return cls(grading.scale)

    def raw(self, group: Group) -> dict[str, object] | None:
        """What `VenueDetails` validates; a type the group doesn't offer matches no grading."""
        if not self.type:
            return None
        if self.type in SCALES[group]:
            return {"type": "standard", "scale": self.type}
        colours = [colour for colour in self.colours.split(",") if colour.strip()]
        equivalents, _ = _parse_equivalents(group, self)
        return {
            "type": self.type,
            "min": self.min,
            "max": self.max,
            "colours": colours,
            "equivalents": equivalents,
        }


@dataclass(frozen=True)
class GymForm:
    name: str = ""
    disciplines: tuple[str, ...] = ()
    boulder: GradingForm = field(default_factory=GradingForm)
    route: GradingForm = field(default_factory=GradingForm)

    @classmethod
    def of(cls, venue: Venue) -> Self:
        return cls(
            name=venue.name,
            disciplines=venue.disciplines,
            boulder=GradingForm.of(venue.boulder_grading),
            route=GradingForm.of(venue.route_grading),
        )

    @classmethod
    def posted(cls, form: FormData) -> Self:
        def text(name: str) -> str:
            value = form.get(name)
            return value if isinstance(value, str) else ""

        def grading(group: Group) -> GradingForm:
            prefix = f"{group}_eq:"
            equivalents = {
                key.removeprefix(prefix): value
                for key, value in form.items()
                if key.startswith(prefix) and isinstance(value, str)
            }
            return GradingForm(
                type=text(f"{group}_type"),
                min=text(f"{group}_min"),
                max=text(f"{group}_max"),
                colours=text(f"{group}_colours"),
                equivalents=equivalents,
                mapping_sent=text(f"{group}_mapping_sent") == "1",
            )

        return cls(
            name=text("name"),
            disciplines=tuple(d for d in form.getlist("disciplines") if isinstance(d, str)),
            boulder=grading("boulder"),
            route=grading("route"),
        )

    def mapping_problems(self) -> dict[str, str]:
        problems: dict[str, str] = {}
        pairs: tuple[tuple[Group, GradingForm], ...] = (
            ("boulder", self.boulder),
            ("route", self.route),
        )
        for group, typed in pairs:
            if GROUPS[group].intersection(self.disciplines):
                _, found = _parse_equivalents(group, typed)
                problems |= found
        return problems

    def details(self) -> VenueDetails:
        """Raises `ValidationError`. A group with none of its disciplines ticked is hidden, so
        whatever its fields hold doesn't count."""

        def raw(group: Group, typed: GradingForm) -> dict[str, object] | None:
            return typed.raw(group) if GROUPS[group].intersection(self.disciplines) else None

        return VenueDetails.model_validate(
            {
                "name": self.name,
                "disciplines": self.disciplines,
                "boulder_grading": raw("boulder", self.boulder),
                "route_grading": raw("route", self.route),
            }
        )


def form_problem(error: ErrorDetails) -> dict[str, str]:
    """The form fields an error marks, each with the key of its message in the template."""
    place, *rest = (str(part) for part in error["loc"])
    if place == "name":
        return {"name": "long" if error["type"] == "string_too_long" else "required"}
    if place == "disciplines":
        return {"disciplines": "unlisted"}
    group = place.removesuffix("_grading")
    if error["type"] == "reversed_range":
        return {f"{group}_min": "reversed", f"{group}_max": "reversed"}
    match rest:
        case ["numbers", bound]:
            return {f"{group}_{bound}": "number"}
        case ["colours", *_]:
            return {f"{group}_colours": "colours"}
        case _:
            return {f"{group}_type": "unlisted"}


@dataclass(frozen=True)
class GymCard:
    """One gym with its edit form, or the form for a new one when `venue` is None."""

    form: GymForm
    venue: Venue | None = None
    problems: Mapping[str, str] = field(default_factory=dict)
    # The gym that already has the typed name, as the athlete wrote it there.
    taken: str = ""

    @property
    def key(self) -> str:
        return str(self.venue.id) if self.venue else "new"


@dataclass(frozen=True)
class GymsSection:
    cards: Sequence[GymCard]
    new: GymCard = field(default_factory=lambda: GymCard(GymForm()))
    gone: bool = False
    scales: Mapping[Group, tuple[str, ...]] = field(default_factory=lambda: SCALES)


def gyms_section(venues: Sequence[Venue], *, gone: bool = False) -> GymsSection:
    return GymsSection([GymCard(GymForm.of(venue), venue) for venue in venues], gone=gone)


def refused_section(
    venues: Sequence[Venue], venue_id: UUID | None, form: GymForm, problems: Mapping[str, str]
) -> GymsSection:
    """The section with the refused form as typed; `gone` when its gym isn't in the list. A name
    another gym has is marked next to any other problem, which stops the save before storage."""
    typed = _clean(form.name)
    others = (venue.name for venue in venues if venue.id != venue_id)
    taken = next((name for name in others if name.lower() == typed.lower()), "")
    if taken:
        problems = {**problems, "name": "taken"}
    if venue_id is None:
        section = gyms_section(venues)
        return GymsSection(section.cards, new=GymCard(form, None, problems, taken or typed))
    cards = [
        GymCard(form, venue, problems, taken or typed)
        if venue.id == venue_id
        else GymCard(GymForm.of(venue), venue)
        for venue in venues
    ]
    return GymsSection(cards, gone=venue_id not in {venue.id for venue in venues})


async def save_gym_form(
    request: Request, gyms: MyGyms, user_id: UUID, venue_id: UUID | None
) -> tuple[GymsSection, int]:
    """Validates and saves a gym form, returning `(section, status_code)` shared by Settings
    and onboarding."""
    async with request.form(max_files=0, max_fields=300) as posted:
        form = GymForm.posted(posted)
    problems: dict[str, str] = form.mapping_problems()
    try:
        details = form.details()
        if not problems:
            if venue_id is None:
                await gyms.add(user_id, details)
            else:
                keep_eq = not (form.boulder.mapping_sent or form.route.mapping_sent)
                await gyms.edit(user_id, venue_id, details, keep_equivalents=keep_eq)
    except ValidationError as error:
        for found in error.errors():
            problems |= form_problem(found)
    except DuplicateVenueNameError:
        problems["name"] = "taken"
    except VenueNotFoundError:
        return gyms_section(await gyms.list(user_id), gone=True), NOT_FOUND
    venues = await gyms.list(user_id)
    if not problems:
        return gyms_section(venues), 200
    section = refused_section(venues, venue_id, form, problems)
    return section, NOT_FOUND if section.gone else UNPROCESSABLE


async def remove_gym(gyms: MyGyms, user_id: UUID, venue_id: UUID) -> tuple[GymsSection, int]:
    """Removes a gym, returning `(section, status_code)` shared by Settings and onboarding."""
    try:
        await gyms.remove(user_id, venue_id)
    except VenueNotFoundError:
        return gyms_section(await gyms.list(user_id), gone=True), NOT_FOUND
    return gyms_section(await gyms.list(user_id)), 200


def _clean(name: str) -> str:
    return " ".join(name.split())


class _GymRoutes:
    def __init__(self, templates: Jinja2Templates, gyms: MyGyms) -> None:
        self._templates = templates
        self._gyms = gyms

    async def add(self, request: Request) -> HTMLResponse:
        return await self._save(request, None)

    async def edit(self, request: Request, gym_id: str) -> HTMLResponse:
        return await self._save(request, parse_id(gym_id))

    async def remove(self, request: Request, gym_id: str) -> HTMLResponse:
        user: User = request.state.user
        section, status = await remove_gym(self._gyms, user.id, parse_id(gym_id))
        return self._render(request, section, status)

    async def _save(self, request: Request, venue_id: UUID | None) -> HTMLResponse:
        user: User = request.state.user
        section, status = await save_gym_form(request, self._gyms, user.id, venue_id)
        return self._render(request, section, status)

    def _render(self, request: Request, section: GymsSection, status: int = 200) -> HTMLResponse:
        return self._templates.TemplateResponse(
            request,
            _SECTION,
            {"gyms": section},
            status_code=status,
        )


def build_gyms_router(templates: Jinja2Templates, *, gyms: MyGyms) -> APIRouter:
    routes = _GymRoutes(templates, gyms)
    router = APIRouter()
    for path, endpoint, method in (
        ("/settings/gyms", routes.add, "POST"),
        ("/settings/gyms/{gym_id}", routes.edit, "POST"),
        ("/settings/gyms/{gym_id}", routes.remove, "DELETE"),
    ):
        router.add_api_route(path, endpoint, methods=[method], response_class=HTMLResponse)
    return router
