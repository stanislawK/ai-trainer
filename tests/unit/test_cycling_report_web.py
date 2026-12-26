"""Web tests for the weekly cycling report on `GET /stats?tab=report` (PRD-0015 B6, F5, #945)."""

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.domain.cycling_report import CyclingSchedule
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.history import StoredGymSession, StoredRideSession
from ai_trainer.domain.report import GymSchedule
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.training import SessionSpan
from ai_trainer.domain.users import User, UserStatus
from ai_trainer.web.stats import build_stats_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as

_HTMX = {"HX-Request": "true"}
_CYCLING = "/stats?tab=report&sport=cycling"


class _Clock:
    def now(self) -> datetime:
        return datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


class _GymSessions:
    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        return ()


class _Rides:
    def __init__(self, sessions: Sequence[StoredRideSession]) -> None:
        self._sessions = sessions

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredRideSession]:
        return [s for s in self._sessions if start_date <= s.span.occurred_on <= end_date]


class _Reports:
    """Implements both report reader ports."""

    def __init__(self, schedule: CyclingSchedule | None, goals: Sequence[Goal]) -> None:
        self._schedule = schedule
        self._goals = goals

    async def get_cycling_schedule(self, user_id: UUID) -> CyclingSchedule | None:
        return self._schedule

    async def list_cycling_goals(self, user_id: UUID) -> Sequence[Goal]:
        return [goal for goal in self._goals if goal.sport_id == "cycling"]

    async def get_gym_schedule(self, user_id: UUID) -> GymSchedule | None:
        return GymSchedule(sessions_per_week=3, session_minutes=60)

    async def list_gym_and_general_goals(self, user_id: UUID) -> Sequence[Goal]:
        return [goal for goal in self._goals if goal.sport_id in ("gym", None)]


def _client(
    *rides: StoredRideSession,
    schedule: CyclingSchedule | None = None,
    goals: Sequence[Goal] = (),
) -> TestClient:
    app = FastAPI()
    clock = _Clock()
    reports = _Reports(schedule, goals)
    app.include_router(
        build_stats_router(
            build_templates(),
            stats=GymStatsService(_GymSessions(), clock),
            cycling_stats=CyclingStatsService(_Rides(rides), clock),
            report=GymReportService(_GymSessions(), reports, clock),
            cycling_report=CyclingReportService(_Rides(rides), reports, clock),
            clock=clock,
        )
    )
    sign_in_as(
        app,
        User(
            id=uuid4(),
            sub="cyclist-sub",
            email="cyclist@example.com",
            name="Cyclist",
            status=UserStatus.ACTIVE,
            locale="en",
            timezone="Europe/Warsaw",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    )
    return TestClient(app)


def _session(day: date, *rides: Ride, duration_min: int | None = None) -> StoredRideSession:
    logged_at = datetime(day.year, day.month, day.day, 18, 0, tzinfo=UTC)
    return StoredRideSession(
        span=SessionSpan(
            id=uuid4(), occurred_on=day, first_logged_at=logged_at, last_logged_at=logged_at
        ),
        updated_at=logged_at,
        rides=rides,
        duration_min=duration_min,
    )


def _ride(km: float | None = None, minutes: int | None = None, climb: int | None = None) -> Ride:
    return Ride(
        distance=normalize_distance(f"{km} km", km, "km") if km is not None else None,
        moving_time_min=minutes,
        elevation=normalize_elevation(f"{climb} m", climb, "m") if climb is not None else None,
    )


def _text(html: str) -> str:
    """The visible text of the swapped content, with whitespace collapsed."""
    content = html.split('id="stats-content"', 1)[1]
    return " ".join(re.sub(r"<[^>]+>", " ", content).split())


def _link(html: str, label: str) -> str:
    """The `href` of the link whose text or `aria-label` is `label`; `hx-get` must match it."""
    for attrs, body in re.findall(r"<a\s([^>]*)>(.*?)</a>", html, flags=re.DOTALL):
        name = " ".join(re.sub(r"<[^>]+>", " ", body).split())
        if name == label or f'aria-label="{label}"' in attrs:
            href = re.search(r'(?<!\S)href="([^"]*)"', attrs)
            assert href is not None
            assert f'hx-get="{href[1]}"' in attrs
            return href[1].replace("&amp;", "&")
    raise AssertionError(f"no link named {label!r}")


def test_switching_sport_keeps_week_and_changing_week_keeps_sport() -> None:
    client = _client()

    gym = client.get("/stats?tab=report&week=2026-12-07", headers=_HTMX).text
    assert _link(gym, "Cycling") == f"{_CYCLING}&week=2026-12-07"

    cycling = client.get(f"{_CYCLING}&week=2026-12-07", headers=_HTMX).text
    assert "No active cycling goals" in cycling
    assert _link(cycling, "Gym") == "/stats?tab=report&week=2026-12-07"
    assert _link(cycling, "Previous week") == f"{_CYCLING}&week=2026-11-30"
    assert _link(cycling, "Next week") == f"{_CYCLING}&week=2026-12-14"

    # The Statistics and Report tabs keep the sport too.
    assert _link(cycling, "Statistics") == "/stats?sport=cycling"
    assert _link(cycling, "Report") == _CYCLING
    statistics = client.get("/stats?sport=cycling", headers=_HTMX).text
    assert _link(statistics, "Report") == _CYCLING

    current = client.get(_CYCLING, headers=_HTMX).text
    assert 'aria-disabled="true"' in current
    with pytest.raises(AssertionError, match="Next week"):
        _link(current, "Next week")

    full_page = client.get(_CYCLING)
    assert "<html" in full_page.text
    assert "No active cycling goals" in full_page.text


@pytest.mark.parametrize(
    ("week", "message"),
    [
        ("2026-12-21", "Future weeks aren't available yet"),
        ("not-a-date", "Enter a valid week date"),
        ("0001-01-01", "Enter a valid week date"),
    ],
    ids=["future", "malformed", "no-earlier-week"],
)
def test_cycling_report_rejects_future_and_malformed_weeks(week: str, message: str) -> None:
    response = _client(_session(date(2026, 12, 15), _ride(50))).get(
        f"{_CYCLING}&week={week}", headers=_HTMX
    )

    assert response.status_code == 422
    assert response.headers["HX-Push-Url"] == "false"
    assert message in response.text
    assert "50 km" not in response.text
    assert _link(response.text, "Current week") == _CYCLING


def test_populated_cycling_week_shows_schedule_change_longest_ride_and_goals() -> None:
    client = _client(
        _session(date(2026, 12, 8), _ride(76.4, 186, 710)),
        _session(date(2026, 12, 14), _ride(42.2, 94, 310)),
        _session(
            date(2026, 12, 16),
            Ride(
                distance=normalize_distance("52.4 km", 52.4, "km"),
                moving_time_min=128,
                elevation=normalize_elevation("610 m", 610, "m"),
                avg_watts=198,
                avg_hr=152,
                training_load=142,
            ),
        ),
        schedule=CyclingSchedule(sessions_per_week=2, session_minutes=105),
        goals=[
            Goal(
                text="Ride 100 km in one day",
                sport_id="cycling",
                kind=GoalKind.ENDURANCE,
                target_date=date(2027, 6, 15),
            ),
            Goal(text="Squat 120 kg", sport_id="gym"),
        ],
    )

    html = client.get(_CYCLING, headers=_HTMX).text
    text = _text(html)

    assert "Rides vs schedule On track Sessions completed 2 / 2 planned" in text
    assert "Moving time 3h 42m / 3h 30m" in text
    assert "Distance 94.6 km +18.2 km vs last week" in text
    assert "Climbing 920 m +210 m vs last week" in text
    assert "Moving time 3h 42m +36 min vs last week" in text
    assert "Rides 2 +1 vs last week" in text
    # The mock's phone frame leaves the words out of every tile but Rides.
    assert html.count('<span class="hidden lg:inline">vs last week</span>') == 3
    assert (
        "Longest ride 52.4 km 16 Dec · 2h 8m · 610 m climbing · 198 W avg · 152 bpm · Load 142"
    ) in text
    assert (
        "Cycling goals Ride 100 km in one day Endurance "
        "Cycling · Target 15 Jun 2027 · 180 days left"
    ) in text
    assert "Squat 120 kg" not in text


def test_empty_cycling_week_without_schedule_or_goals_shows_designed_state() -> None:
    client = _client(_session(date(2026, 12, 1), _ride(30, 60)))

    html = client.get(_CYCLING, headers=_HTMX).text
    text = _text(html)

    assert "This week No rides logged this week yet. No weekly cycling schedule set." in text
    assert "No active cycling goals" in text
    assert "Set a cycling goal in Chat to track weekly progress here." in text
    assert "<progress" not in html
    for absent in ("Change from last week", "Longest ride", "planned", " km", "0 min", "%"):
        assert absent not in text

    past = _text(client.get(f"{_CYCLING}&week=2026-12-07", headers=_HTMX).text)
    assert "Week summary No rides logged this week. No weekly" in past

    scheduled = _client(schedule=CyclingSchedule(sessions_per_week=1, session_minutes=90))
    text = _text(scheduled.get(_CYCLING, headers=_HTMX).text)
    assert "No rides logged this week yet. Planned schedule: 1 session · 1h 30m" in text
    assert "No weekly cycling schedule set." not in text


def test_ride_week_without_schedule_or_prior_week_has_no_bar_and_no_delta() -> None:
    client = _client(_session(date(2026, 12, 15), _ride(30, 45, 120)))

    html = client.get(_CYCLING, headers=_HTMX).text
    text = _text(html)

    assert "Sessions completed 1 (1 day)" in text
    assert "Moving time 45 min No weekly cycling schedule set." in text
    assert "Change from last week No rides last week Distance 30 km Climbing 120 m" in text
    assert "vs last week" not in text
    assert "<progress" not in html
    assert "planned" not in text


def test_measures_missing_in_either_week_show_no_delta() -> None:
    client = _client(
        _session(date(2026, 12, 9), _ride(None, 50, 100)),
        _session(date(2026, 12, 15), _ride(30, 40)),
        schedule=CyclingSchedule(sessions_per_week=3),
    )

    text = _text(client.get(_CYCLING, headers=_HTMX).text)

    assert "In progress" in text
    assert "Distance 30 km Not logged last week" in text
    assert "Climbing — Not logged Moving time 40 min -10 min vs last week" in text
    assert "Rides 1 0 vs last week" in text

    # A week of rides with no measure at all has no longest ride, only what was logged.
    bare = _text(
        _client(_session(date(2026, 12, 8), _ride()), schedule=CyclingSchedule(sessions_per_week=3))
        .get(f"{_CYCLING}&week=2026-12-07", headers=_HTMX)
        .text
    )
    assert "Below plan Sessions completed 1 / 3 planned Moving time —" in bare
    assert "Longest ride" not in bare

    timed = _text(
        _client(_session(date(2026, 12, 15), _ride(None, 75))).get(_CYCLING, headers=_HTMX).text
    )
    assert "Longest ride 1h 15m 15 Dec" in timed


def test_distance_change_that_rounds_to_zero_is_not_shown_as_a_gain() -> None:
    def html(km: float) -> str:
        client = _client(
            _session(date(2026, 12, 9), _ride(50, 100)),
            _session(date(2026, 12, 15), _ride(km, 100)),
        )
        page: str = client.get(_CYCLING, headers=_HTMX).text
        return page.split("Change from last week", 1)[1].split("Climbing", 1)[0]

    gain, unchanged = html(51), html(50.04)

    assert "+1 km" in gain
    assert "text-primary" in gain
    assert "0 km" in unchanged
    assert "text-primary" not in unchanged


def test_gym_report_keeps_its_urls_and_cards() -> None:
    client = _client(
        _session(date(2026, 12, 15), _ride(50, 100)),
        goals=[
            Goal(text="Squat 120 kg", sport_id="gym", kind=GoalKind.STRENGTH),
            Goal(text="Ride 100 km", sport_id="cycling"),
        ],
    )

    for url in ("/stats?tab=report", "/stats?tab=report&sport=climbing"):
        html = client.get(url, headers=_HTMX).text
        text = _text(html)
        assert _link(html, "Previous week") == "/stats?tab=report&week=2026-12-07"
        assert _link(html, "Report") == "/stats?tab=report"
        assert _link(html, "Cycling") == f"{_CYCLING}&week=2026-12-14"
        assert "No sessions logged this week yet. Planned schedule: 3 sessions · 3h 0m" in text
        assert "Goal progress Squat 120 kg Strength Gym" in text
        assert "Ride 100 km" not in text
        # The phone keeps the week and its badge beside the switch, as before #945.
        assert '<span class="lbl-2 text-sm font-medium tabular-nums">' in html
        assert '<span class="badge badge-soft badge-sm">This week</span>' in html
