"""Training-session drafts (PRD-0004 B1, F2, ADR-0022): what an extraction made of a log, held
until the athlete confirms it. Nothing here is a saved session (ADR-0022 invariant 3)."""

from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.venues import MAX_NAME_LENGTH

type DraftStatus = Literal["pending", "confirmed", "discarded"]

# The fixed reply saved in place of a sport's draft when its extraction failed but the rest of
# the reply came through (ticket #161): the chat finds the part to retry by it, and a retry
# that comes through rewrites the part with its extraction template.
DRAFT_FAILED_TEMPLATE_ID = "draft_failed"

# The fixed reply above the cards of an import from a connected platform (ADR-0040, #855), and
# the template its drafts name: they come from no log, so there is no text to extract again.
RIDES_IMPORTED_TEMPLATE_ID = "rides_imported"
# The template ID stored on a draft copied from a past session (#953), so draft cards attach
# under its reply while keeping extraction feedback and sport-switching separate.
SESSION_COPIED_TEMPLATE_ID = "session_copied"
# The template ID stored on a draft prefilled from a planned workout (#1083, ADR-0043).
PLAN_LOGGED_TEMPLATE_ID = "plan_logged"
# The athlete's side of an import in the chat. A saved import keeps it as its source text, which
# is how it is told from a typed log once the draft is purged.
RIDES_IMPORTED_LOG = "Import rides from Intervals.icu"


class SessionDraft(BaseModel):
    """The `session_drafts.draft` document: the envelope fields, how the date was found
    (ADR-0014) and the sport payload as JSON. Only the sport's plugin model reads the payload
    (ADR-0022), so it stays a plain object here."""

    model_config = ConfigDict(frozen=True)

    occurred_on: date
    date_source: DateSource
    # The IANA zone `occurred_on` was resolved in (ADR-0022).
    timezone: str
    started_at: datetime | None = None
    duration_min: int | None = Field(default=None, ge=1, le=1440)
    rpe: int | None = Field(default=None, ge=1, le=10)
    feeling: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    # The source session's local date when this draft was copied from a past session (#953).
    copied_from: date | None = None
    # The athlete picked "Outdoors" on the card, which a missing gym alone can't say (#970). The
    # saved session keeps only that it has no gym (ADR-0027).
    outdoors: bool = False
    # A new gym name typed on the draft card, waiting until confirm creates or reuses the
    # `athlete_venues` row in the same transaction (#975, ADR-0022, ADR-0027).
    new_gym_name: str | None = Field(default=None, max_length=MAX_NAME_LENGTH)
    payload: dict[str, JsonValue]


class SessionSpan(BaseModel):
    """A saved session as continuity sees it (B16, ADR-0014): its day and when its first and
    latest logs were sent. The merge window runs from `last_logged_at` (ADR-0022)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    occurred_on: date
    first_logged_at: datetime
    last_logged_at: datetime
    # Where it was, when known (ADR-0027). A session not yet given one, or outdoors, has none.
    athlete_venue_id: UUID | None = None


class SessionSummary(BaseModel):
    """A saved session as a history read returns it (ADR-0010, ticket #378): its envelope
    fields, without the sport payload, which only the sport's plugin reads (ADR-0022)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    sport_id: str
    occurred_on: date
    duration_min: int | None = None
    rpe: int | None = None
    feeling: str | None = None
    notes: str | None = None


def joins_day(draft: SessionDraft, occurred_on: date) -> bool:
    """Whether the draft can belong to a session on `occurred_on`: a log that names another
    day never does, while one assumed to be today does, so a session running past midnight
    stays one (ADR-0014 Consequences, ticket #165)."""
    return draft.date_source == "assumed_today" or draft.occurred_on == occurred_on


def gym_fits(venue_id: UUID | None, outdoors: bool, session_venue_id: UUID | None) -> bool:
    """Whether a draft at `venue_id`, or outdoors, can be part of a session at
    `session_venue_id` (ADR-0014's 2026-12-26 table): not when both name a gym and they differ,
    nor an outdoor log in a gym session. A gym either side doesn't name is no obstacle."""
    if session_venue_id is None:
        return True
    return not outdoors and venue_id in (None, session_venue_id)


def _gym_allows(draft: SessionDraft, venue_id: UUID | None, session: SessionSpan) -> bool:
    """`gym_fits` for a draft, whose new gym's name matched none of the athlete's, so it is no
    session's gym (#976)."""
    if draft.new_gym_name is not None and session.athlete_venue_id is not None:
        return False
    return gym_fits(venue_id, draft.outdoors, session.athlete_venue_id)


def joins_session(
    draft: SessionDraft,
    logged_at: datetime,
    session: SessionSpan,
    window: timedelta,
    *,
    venue_id: UUID | None = None,
) -> bool:
    """Whether a log sent at `logged_at` is offered as an addition to `session` (B16,
    ADR-0014): sent within `window` of the session's latest log, the boundary included, and on
    a day and at a gym it can belong to."""
    return (
        abs(logged_at - session.last_logged_at) <= window
        and joins_day(draft, session.occurred_on)
        and _gym_allows(draft, venue_id, session)
    )


# What a new log is to the athlete's latest session in its sport (ADR-0014): offered as an
# addition to it, a question whether it is the same session, or a session of its own.
type Continuity = Literal["join", "ask", "new"]


def continuity(
    draft: SessionDraft,
    logged_at: datetime,
    session: SessionSpan,
    window: timedelta,
    *,
    venue_id: UUID | None = None,
) -> Continuity:
    """Within the window a log joins (B16); beyond it, a log of the session's own day is asked
    about (ticket #166). A log at another gym or outdoors against a gym session is always a
    new session (ADR-0014, #973). Beyond the window the day is the draft's resolved
    `occurred_on`, with no allowance for an assumed date, so a log sent at 00:10 about the
    evening before counts as that evening's day, and an unstated one as the new day."""
    if not _gym_allows(draft, venue_id, session):
        return "new"
    if joins_session(draft, logged_at, session, window, venue_id=venue_id):
        return "join"
    if (
        abs(logged_at - session.last_logged_at) > window
        and draft.occurred_on == session.occurred_on
    ):
        return "ask"
    return "new"


class StoredDraft(BaseModel):
    """A `session_drafts` row. `message_id` is the athlete's log it came from."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    conversation_id: UUID
    message_id: UUID
    sport_id: str
    draft: SessionDraft
    payload_version: int
    status: DraftStatus
    # The session a confirm produced or added to; `None` until then, and again after an undo.
    session_id: UUID | None = None
    # The session B16 offers to add this draft to, while it still exists (ticket #165).
    extends: SessionSpan | None = None
    # The extraction template the draft came from; `None` for one made before drafts kept it
    # (ADR-0034 feedback events).
    template_id: str | None = None
    template_version: int | None = None
    # The gym picked on its card (ADR-0027, #970).
    athlete_venue_id: UUID | None = None
    # The planned session this draft was opened from (ADR-0043, #1083).
    plan_session_id: UUID | None = None
    created_at: datetime


class DraftNotFoundError(Exception):
    """No draft of this user has the ID: another user's draft is as unknown as a missing one."""


class DraftDiscardedError(Exception):
    """The draft was discarded, so it can't be confirmed (ADR-0022)."""


class SessionNotFoundError(Exception):
    """No saved session of this user has the ID: another user's session is as unknown as a
    removed one."""


class DraftAwaitingAnswerError(Exception):
    """The draft's card still asks whether it is the same session as an earlier one, so it
    can't be confirmed until the athlete picks (ADR-0014 invariant 5, ticket #166)."""


class DraftConfirmedError(Exception):
    """The draft was confirmed and its session saved, so it can't be discarded (ADR-0022)."""


class DraftSportNotOfferedError(Exception):
    """The athlete asked to move a draft to a sport its card never offered: not one of theirs,
    one with no extraction, or the draft's own (B23, ticket #163). An ID is trusted, never
    guessed (ADR-0015 invariant 4)."""


class DraftEditError(Exception):
    """The athlete's edit of a draft has values its models reject (F2, ticket #158). `fields`
    names each one as the edit form does, e.g. `rpe` or `activities.0.count`; the draft is left
    as it was."""

    def __init__(self, fields: frozenset[str]) -> None:
        super().__init__(f"invalid fields: {sorted(fields)}")
        self.fields = fields
