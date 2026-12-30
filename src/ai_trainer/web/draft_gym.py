"""The gym on a draft's card and on its logged row (PRD 0015 B29, F2, ADR-0027, #970)."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.registry import SportRegistry, UnknownSportError
from ai_trainer.domain.training import StoredDraft
from ai_trainer.domain.venues import Venue


@dataclass(frozen=True, slots=True)
class DraftGymView:
    # The athlete's saved gyms, which the picker offers with Outdoors.
    gyms: Sequence[Venue]
    current: Venue | None
    outdoors: bool
    new_gym_name: str | None = None

    @property
    def new_gym_id(self) -> UUID | None:
        """The saved gym that has taken the new gym's name since, which a confirm uses (#976)."""
        name = (self.new_gym_name or "").casefold()
        return next((gym.id for gym in self.gyms if gym.name.casefold() == name), None)


async def draft_gyms(
    user_id: UUID,
    drafts: Iterable[StoredDraft],
    *,
    sports: SportRegistry,
    gyms: MyGyms | None,
) -> Mapping[UUID, DraftGymView]:
    """The view of each draft that shows a gym, by the draft's ID: one of a sport with a venue,
    pending or saved. The list is read once, and not at all when none does."""
    shown = [draft for draft in drafts if _shows_gym(draft, sports)]
    if gyms is None or not shown:
        return {}
    saved = await gyms.list(user_id)
    by_id = {venue.id: venue for venue in saved}
    return {
        draft.id: DraftGymView(
            gyms=saved,
            current=None if draft.athlete_venue_id is None else by_id.get(draft.athlete_venue_id),
            outdoors=draft.draft.outdoors,
            new_gym_name=draft.draft.new_gym_name,
        )
        for draft in shown
    }


def _shows_gym(draft: StoredDraft, sports: SportRegistry) -> bool:
    if draft.status != "pending" and draft.session_id is None:
        return False
    try:
        return sports.get(draft.sport_id).has_venue
    except UnknownSportError:
        return False
