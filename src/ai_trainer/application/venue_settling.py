"""Sport-scoped lookup of the athlete's only gym that fits a draft (ADR-0027, PRD 0015 B29,
#980). Core reply code stays free of sport-name branches by calling `VenueSettlerPort` keyed by
`sport_id` (ADR-0006, ADR-0032)."""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.climbing.normalize import (
    detect_scale,
    normalize_grade,
    venue_grading_for,
)
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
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


def _fits_indoor_grading(venue: Venue, payload: ClimbingPayload) -> bool:
    for activity in payload.activities:
        if activity.grade is None or detect_scale(activity.grade.original) is not None:
            continue
        grading = venue_grading_for(venue, activity.kind)
        if not isinstance(grading, (NumbersGrading, ColoursGrading)):
            return False
        if normalize_grade(activity.grade.original, activity.kind, venue=venue).scale != "gym":
            return False
    return True


class ClimbingVenueSettler:
    """Fills a climbing draft's venue when the log has a bare number or colour grade and the
    athlete has exactly one saved gym offering every discipline in the draft, whose grading reads
    every such grade as a gym grade (ADR-0027)."""

    def __init__(self, gyms: MyGyms) -> None:
        self._gyms = gyms

    def pick_only_gym(self, draft: SessionDraft, venues: Sequence[Venue]) -> Venue | None:
        if draft.outdoors or draft.new_gym_name is not None:
            return None
        payload = ClimbingPayload.model_validate(draft.payload)
        if not any(
            activity.grade is not None and detect_scale(activity.grade.original) is None
            for activity in payload.activities
        ):
            return None
        required = {Discipline(activity.kind) for activity in payload.activities}
        discipline_matches = [gym for gym in venues if required <= set(gym.disciplines)]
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
