"""Logs and conversations at a time of the athlete's local day, for scenarios (ADR-0013,
#883)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ai_trainer.domain.training import SessionDraft
from scripts.seed.scenario import SeedChat, SeedSession, SeedTurn

ZONE = ZoneInfo("Europe/Warsaw")
_LOGGED_BEFORE = timedelta(minutes=30)


def local_day(anchor: datetime, days_ago: int) -> date:
    return anchor.astimezone(ZONE).date() - timedelta(days=days_ago)


def at(anchor: datetime, days_ago: int, moment: time) -> datetime:
    """`moment` on the athlete's clock `days_ago` before the run, in the anchor's timezone."""
    local = datetime.combine(local_day(anchor, days_ago), moment, ZONE)
    return local.astimezone(anchor.tzinfo)


def just_now(anchor: datetime) -> datetime:
    """Half an hour before the run and never on the day before, so `/` opens its conversation."""
    return max(anchor - _LOGGED_BEFORE, at(anchor, 0, time()))


def earlier_today(anchor: datetime) -> datetime:
    """An hour before the run and never on the day before: a confirmed session's time, so a draft
    of the same run stays the conversation `/` opens."""
    return max(anchor - 2 * _LOGGED_BEFORE, at(anchor, 0, time()))


def session(
    sport_id: str,
    text: str,
    logged_at: datetime,
    draft: SessionDraft,
    *,
    gym: str | None = None,
) -> SeedSession:
    return SeedSession(sport_id=sport_id, text=text, logged_at=logged_at, draft=draft, gym=gym)


def chat(started: datetime, *turns: tuple[str, str]) -> SeedChat:
    """A conversation of `(question, answer)` turns, two minutes apart."""
    return SeedChat(
        tuple(
            SeedTurn(asked_at=started + timedelta(minutes=2 * index), question=q, answer=a)
            for index, (q, a) in enumerate(turns)
        )
    )
