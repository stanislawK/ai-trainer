"""Sport-scoped lookup of the athlete's gyms that fit a draft: the only one, which is filled in
(ADR-0027, PRD 0015 B29, #980), or the several its card asks about (ADR-0015, #981). Core reply
code stays free of sport-name branches by calling `VenueSettlerPort` keyed by `sport_id`
(ADR-0006, ADR-0032)."""

from collections.abc import Collection, Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.climbing.normalize import (
    detect_scale,
    normalize_grade,
    venue_grading_for,
)
from ai_trainer.domain.sports.climbing.payload import ClimbingActivity, ClimbingPayload
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.venues import ColoursGrading, Discipline, NumbersGrading, Venue


class VenueSettlerPort(Protocol):
    def pick_only_gym(self, draft: SessionDraft, venues: Sequence[Venue]) -> Venue | None:
        """Pure check returning the only venue in `venues` that fits `draft`, or `None`."""
        ...

    async def only_gym(self, user_id: UUID, draft: SessionDraft) -> UUID | None:
        """Returns the athlete's only venue that fits `draft`, or `None` when ambiguous or
        unmatched."""
        ...

    def fitting_gyms(self, draft: SessionDraft, venues: Sequence[Venue]) -> Sequence[Venue]:
        """Pure check returning the venues in `venues` to ask about for `draft`, the likeliest
        first, or none when the draft doesn't need the question."""
        ...

    async def several_gyms(self, user_id: UUID, draft: SessionDraft) -> Sequence[Venue]:
        """Returns the athlete's venues to ask about for `draft`, as `fitting_gyms` does."""
        ...

    async def still_asks(
        self, user_id: UUID, draft: SessionDraft, offered: Collection[str]
    ) -> bool:
        """Whether a question offering the venues `offered`, by ID, still suits `draft`: several
        fit it, and so does each one offered that wasn't deleted since."""
        ...


def _gym_graded(activity: ClimbingActivity) -> str | None:
    """The activity's grade when only a gym's grading could read it: it has no scale of its own,
    and the climb wasn't on a training board, whose grades are never the gym's (B55, #982)."""
    if activity.grade is None or activity.board is not None:
        return None
    original = activity.grade.original
    return original if detect_scale(original) is None else None


def _fits_indoor_grading(venue: Venue, payload: ClimbingPayload) -> bool:
    for activity in payload.climbs:
        grade = _gym_graded(activity)
        if grade is None:
            continue
        grading = venue_grading_for(venue, activity.kind)
        if not isinstance(grading, (NumbersGrading, ColoursGrading)):
            return False
        if normalize_grade(grade, activity.kind, venue=venue).scale != "gym":
            return False
    return True


def _gyms_offering(
    payload: ClimbingPayload, draft: SessionDraft, venues: Sequence[Venue]
) -> list[Venue]:
    """The venues with every discipline in a draft whose gym is open and whose grades include one
    only a gym could read; none for any other draft, so none for one with only drills."""
    if draft.outdoors or draft.new_gym_name is not None:
        return []
    if all(_gym_graded(activity) is None for activity in payload.climbs):
        return []
    required = {Discipline(activity.kind) for activity in payload.climbs}
    return [gym for gym in venues if required <= set(gym.disciplines)]


class ClimbingVenueSettler:
    """Fills a climbing draft's venue when the log has a bare number or colour grade and the
    athlete has exactly one saved gym offering every discipline in the draft, whose grading reads
    every such grade as a gym grade (ADR-0027). With several such gyms, at least one of them
    reading the grades, it names them for the card to ask about (ADR-0015, #981)."""

    def __init__(self, gyms: MyGyms) -> None:
        self._gyms = gyms

    def pick_only_gym(self, draft: SessionDraft, venues: Sequence[Venue]) -> Venue | None:
        payload = ClimbingPayload.model_validate(draft.payload)
        discipline_matches = _gyms_offering(payload, draft, venues)
        if len(discipline_matches) != 1:
            return None
        venue = discipline_matches[0]
        if not _fits_indoor_grading(venue, payload):
            return None
        return venue

    async def only_gym(self, user_id: UUID, draft: SessionDraft) -> UUID | None:
        if draft.outdoors or draft.new_gym_name is not None:
            return None
        venue = self.pick_only_gym(draft, await self._gyms.list(user_id))
        return None if venue is None else venue.id

    def fitting_gyms(self, draft: SessionDraft, venues: Sequence[Venue]) -> Sequence[Venue]:
        payload = ClimbingPayload.model_validate(draft.payload)
        offering = _gyms_offering(payload, draft, venues)
        reading = {gym.id for gym in offering if _fits_indoor_grading(gym, payload)}
        if len(offering) < 2 or not reading:
            return ()
        return sorted(offering, key=lambda gym: (gym.id not in reading, gym.name.casefold()))

    async def several_gyms(self, user_id: UUID, draft: SessionDraft) -> Sequence[Venue]:
        if draft.outdoors or draft.new_gym_name is not None:
            return ()
        return self.fitting_gyms(draft, await self._gyms.list(user_id))

    async def still_asks(
        self, user_id: UUID, draft: SessionDraft, offered: Collection[str]
    ) -> bool:
        venues = await self._gyms.list(user_id)
        fitting = {str(gym.id) for gym in self.fitting_gyms(draft, venues)}
        left = {str(gym.id) for gym in venues} & set(offered)
        return bool(left) and left <= fitting
