"""Integration tests for `GET /stats` against PostgreSQL and `ActiveUserGateMiddleware`
(F12, #744)."""

import json
import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import unescape
from typing import TypedDict
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.gym_report_reader import (
    SqlAlchemyCyclingReportReader,
    SqlAlchemyGymReportReader,
)
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import (
    GoalOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    SportProfileOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.stats import build_stats_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as

FROZEN_NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


class _FixedClock:
    def now(self) -> datetime:
        return FROZEN_NOW


class _SetValues(TypedDict, total=False):
    reps: int | None
    load_kg: Decimal | None
    load_original: str | None
    duration_s: int | None
    distance_m: Decimal | None


async def _create_user(
    factory: Callable[[], AsyncSession],
    tag: str,
    *,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    sub = f"web-stats-{tag}-{uuid4()}"
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name="Athlete",
            locale="en",
            status=status,
        )
    )
    if status is UserStatus.ACTIVE:
        await SqlAlchemyOnboardingRepository(factory).set_onboarded_at(user.id, FROZEN_NOW)
    return user


async def _add_session(
    factory: Callable[[], AsyncSession],
    user: User,
    *,
    sport_id: str,
    occurred_on: date,
    duration_min: int | None = None,
    entries: Sequence[tuple[str, str, int | None, Sequence[_SetValues]]] = (),
) -> UUID:
    session_id, source_id = uuid4(), uuid4()
    logged_at = datetime(occurred_on.year, occurred_on.month, occurred_on.day, 18, 0, tzinfo=UTC)
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user.id,
                sport_id=sport_id,
                occurred_on=occurred_on,
                timezone="Europe/Warsaw",
                payload={},
                payload_version=10,
                duration_min=duration_min,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=source_id,
                user_id=user.id,
                session_id=session_id,
                raw_text="log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.flush()
        for position, (name, measure, implements, sets) in enumerate(entries, start=1):
            entry_id = uuid4()
            db.add(
                GymExerciseEntryOrm(
                    id=entry_id,
                    user_id=user.id,
                    session_id=session_id,
                    source_id=source_id,
                    position=position,
                    name_as_typed=name,
                    measure=measure,
                    implements=implements,
                )
            )
            await db.flush()
            for set_no, values in enumerate(sets, start=1):
                db.add(
                    GymSetOrm(
                        user_id=user.id,
                        entry_id=entry_id,
                        set_no=set_no,
                        reps=values.get("reps"),
                        load_kg=values.get("load_kg"),
                        load_original=values.get("load_original"),
                        duration_s=values.get("duration_s"),
                        distance_m=values.get("distance_m"),
                    )
                )
        await db.commit()
    return session_id


async def _client_for(
    factory: Callable[[], AsyncSession],
    user: User | None,
) -> TestClient:
    app = FastAPI()
    templates = build_templates()
    clock = _FixedClock()
    users = SqlAlchemyUsersRepository(factory)
    sessions = SqlAlchemySessionsRepository(factory)
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=clock,
        templates=templates,
        admin_emails=[],
    )
    app.include_router(
        build_stats_router(
            templates,
            stats=GymStatsService(SqlAlchemyGymSessionReader(factory), clock),
            cycling_stats=CyclingStatsService(SqlAlchemyRideSessionReader(factory), clock),
            report=GymReportService(
                SqlAlchemyGymSessionReader(factory),
                SqlAlchemyGymReportReader(factory),
                clock,
            ),
            cycling_report=CyclingReportService(
                SqlAlchemyRideSessionReader(factory),
                SqlAlchemyCyclingReportReader(factory),
                clock,
            ),
            clock=clock,
        )
    )
    client = TestClient(app)
    if user is not None:
        session = await sessions.create(
            NewSession(user_id=user.id, expires_at=FROZEN_NOW + timedelta(days=1))
        )
        client.cookies.set(SESSION_COOKIE_NAME, str(session.id))
    return client


def _charts_by_id(html: str) -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    for match in re.finditer(r'<canvas[^>]*id="([^"]+)"[^>]*data-chart="([^"]+)"', html):
        found[match.group(1)] = json.loads(unescape(match.group(2)))
    return found


# --- AC1: Stats nav + default 30d gym statistics + active-user gate + tenancy ----------------


async def test_stats_page_renders_default_30d_gym_stats_and_charts(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "default-30d")
    # Outside 30d window (2026-11-18..2026-12-17)
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 11, 10),
        duration_min=45,
        entries=[
            (
                "deadlift",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("150"), "load_original": "150 kg"}],
            )
        ],
    )
    # Inside 30d window: 10*60*2 = 1200 kg + 2500 m cardio / 600 s
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 1),
        duration_min=50,
        entries=[
            (
                "db press",
                "load_reps",
                2,
                [{"reps": 10, "load_kg": Decimal("60"), "load_original": "60 kg"}],
            )
        ],
    )
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 12),
        duration_min=40,
        entries=[
            (
                "rower",
                "distance_time",
                None,
                [{"distance_m": Decimal("2500"), "duration_s": 600}],
            )
        ],
    )

    client = await _client_for(db_session_factory, user)
    response = client.get("/stats")

    assert response.status_code == 200
    html = response.text
    assert "<html" in html
    assert 'id="stats-content"' in html
    assert 'href="/stats"' in html
    assert 'aria-current="page"' in html
    assert "/static/vendor/chart-4.5.1.umd.min.js" in html
    assert "/static/js/charts.js" in html
    assert "1 200 kg" in html
    assert "150" not in html
    assert "1h 30m" in html
    assert "2.5 km" in html
    charts = _charts_by_id(html)
    assert charts["stats-volume-chart"]["type"] == "bar"
    assert charts["stats-volume-chart"]["unit"] == "kg"
    assert charts["stats-sessions-chart"]["type"] == "line"
    assert charts["stats-cardio-chart"]["type"] == "bar"
    assert charts["stats-cardio-chart"]["unit"] == "km"


async def test_stats_requires_signed_in_active_user(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    anon_client = await _client_for(db_session_factory, None)
    anon_resp = anon_client.get("/stats", follow_redirects=False)
    assert anon_resp.status_code == 401

    pending = await _create_user(db_session_factory, "pending", status=UserStatus.PENDING)
    pending_resp = (await _client_for(db_session_factory, pending)).get("/stats")
    assert pending_resp.status_code == 200
    assert "on the list" in pending_resp.text
    assert 'id="stats-content"' not in pending_resp.text

    disabled = await _create_user(db_session_factory, "disabled", status=UserStatus.DISABLED)
    disabled_resp = (await _client_for(db_session_factory, disabled)).get("/stats")
    assert disabled_resp.status_code == 200
    assert "This account is paused" in disabled_resp.text
    assert 'id="stats-content"' not in disabled_resp.text

    active = await _create_user(db_session_factory, "active", status=UserStatus.ACTIVE)
    active_resp = (await _client_for(db_session_factory, active)).get("/stats")
    assert active_resp.status_code == 200
    assert 'id="stats-content"' in active_resp.text


async def test_stats_only_includes_current_users_sessions(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice = await _create_user(db_session_factory, "alice")
    bob = await _create_user(db_session_factory, "bob")

    await _add_session(
        db_session_factory,
        alice,
        sport_id="gym",
        occurred_on=date(2026, 12, 10),
        duration_min=35,
        entries=[
            (
                "bench",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("50"), "load_original": "50 kg"}],
            )
        ],
    )
    await _add_session(
        db_session_factory,
        alice,
        sport_id="climbing",
        occurred_on=date(2026, 12, 11),
        duration_min=120,
    )
    await _add_session(
        db_session_factory,
        bob,
        sport_id="gym",
        occurred_on=date(2026, 12, 10),
        duration_min=90,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("999"), "load_original": "999 kg"}],
            )
        ],
    )

    html = (await _client_for(db_session_factory, alice)).get("/stats").text
    stats_body = html.split('id="stats-content"', 1)[1]

    assert "500 kg" in stats_body
    assert "35 min" in stats_body
    assert "9 990" not in stats_body
    assert "120" not in stats_body


# --- AC2: Range chips & valid custom range via htmx ------------------------------------------


async def test_stats_htmx_range_chip_returns_partial_and_pushes_url(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "range-chips")
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 11, 20),
        duration_min=45,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("100"), "load_original": "100 kg"}] * 5,
            )
        ],
    )
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 14),
        duration_min=30,
        entries=[
            (
                "press",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("40"), "load_original": "40 kg"}],
            )
        ],
    )
    client = await _client_for(db_session_factory, user)

    resp_7d = client.get("/stats?range=7d", headers={"HX-Request": "true"})
    assert resp_7d.status_code == 200
    assert "<html" not in resp_7d.text
    assert 'id="stats-content"' in resp_7d.text
    assert "200 kg" in resp_7d.text
    assert "700 kg" not in resp_7d.text
    assert len(_charts_by_id(resp_7d.text)["stats-volume-chart"]["labels"]) == 7  # type: ignore[arg-type]
    assert 'hx-push-url="true"' in resp_7d.text

    resp_90d = client.get("/stats?range=90d", headers={"HX-Request": "true"})
    assert resp_90d.status_code == 200
    assert "<html" not in resp_90d.text
    assert "700 kg" in resp_90d.text


async def test_stats_htmx_valid_custom_range_updates_content(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "custom-valid")
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 11, 5),
        duration_min=40,
        entries=[
            (
                "row",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("60"), "load_original": "60 kg"}],
            )
        ],
    )
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 10),
        duration_min=30,
        entries=[
            (
                "curl",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("20"), "load_original": "20 kg"}],
            )
        ],
    )
    client = await _client_for(db_session_factory, user)

    open_custom = client.get("/stats?range=custom", headers={"HX-Request": "true"})
    assert open_custom.status_code == 200
    assert "<html" not in open_custom.text
    assert 'name="from"' in open_custom.text
    assert 'value="2026-11-18"' in open_custom.text
    assert 'value="2026-12-17"' in open_custom.text

    applied = client.get(
        "/stats?range=custom&from=2026-11-01&to=2026-11-10",
        headers={"HX-Request": "true"},
    )
    assert applied.status_code == 200
    assert "<html" not in applied.text
    assert applied.headers.get("hx-push-url") != "false"
    assert "600 kg" in applied.text
    assert "200 kg" not in applied.text
    assert 'value="2026-11-01"' in applied.text
    assert 'value="2026-11-10"' in applied.text


# --- AC3: Empty state (no invented numbers) & invalid range (422) ---------------------------


async def test_stats_empty_history_renders_empty_state_without_invented_numbers(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    empty_user = await _create_user(db_session_factory, "empty")
    climbing_only = await _create_user(db_session_factory, "climbing-only")
    await _add_session(
        db_session_factory,
        climbing_only,
        sport_id="climbing",
        occurred_on=date(2026, 12, 10),
        duration_min=90,
    )

    for user in (empty_user, climbing_only):
        html = (await _client_for(db_session_factory, user)).get("/stats").text
        assert "No sessions in this range" in html
        assert 'href="/"' in html
        assert "<canvas" not in html
        assert "Total volume" not in html
        assert "0 kg" not in html


async def test_stats_invalid_custom_range_returns_422_with_inline_error(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "invalid-range")
    client = await _client_for(db_session_factory, user)

    inverted = client.get(
        "/stats?range=custom&from=2026-12-20&to=2026-12-01",
        headers={"HX-Request": "true"},
    )
    assert inverted.status_code == 422
    assert inverted.headers.get("hx-push-url") == "false"
    assert 'aria-invalid="true"' in inverted.text
    assert 'aria-describedby="custom-range-error"' in inverted.text
    assert 'id="custom-range-error"' in inverted.text
    assert "End date must be on or after start date." in inverted.text
    assert "<canvas" not in inverted.text
    assert "No sessions in this range" not in inverted.text

    malformed = client.get(
        "/stats?range=custom&from=not-a-date&to=2026-12-01",
        headers={"HX-Request": "true"},
    )
    assert malformed.status_code == 422
    assert malformed.headers.get("hx-push-url") == "false"
    assert 'id="custom-range-error"' in malformed.text


async def test_stats_unknown_timezone_falls_back_to_utc(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "bad-tz")
    app = FastAPI()
    clock = _FixedClock()
    app.include_router(
        build_stats_router(
            build_templates(),
            stats=GymStatsService(SqlAlchemyGymSessionReader(db_session_factory), clock),
            cycling_stats=CyclingStatsService(
                SqlAlchemyRideSessionReader(db_session_factory), clock
            ),
            report=GymReportService(
                SqlAlchemyGymSessionReader(db_session_factory),
                SqlAlchemyGymReportReader(db_session_factory),
                clock,
            ),
            cycling_report=CyclingReportService(
                SqlAlchemyRideSessionReader(db_session_factory),
                SqlAlchemyCyclingReportReader(db_session_factory),
                clock,
            ),
            clock=clock,
        )
    )
    sign_in_as(app, user.model_copy(update={"timezone": "Not/AZone"}))

    response = TestClient(app).get("/stats")

    assert response.status_code == 200
    assert "17 Dec" in response.text


# --- #745: Weekly gym report tab (B6, F5) -------------------------------------------------


async def test_stats_report_tab_htmx_and_full_page(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "report-tab")
    async with db_session_factory() as db:
        db.add_all(
            [
                SportProfileOrm(
                    user_id=user.id,
                    sport_id="gym",
                    sessions_per_week=3,
                    session_minutes=60,
                    preferred_days=[0, 2, 4],
                ),
                GoalOrm(
                    user_id=user.id,
                    position=0,
                    text="Bench 100 kg",
                    sport_id="gym",
                    kind="strength",
                    target_date=date(2026, 12, 31),
                ),
            ]
        )
        await db.commit()
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 15),
        duration_min=45,
        entries=[
            (
                "bench",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("60"), "load_original": "60 kg"}] * 3,
            )
        ],
    )
    client = await _client_for(db_session_factory, user)

    stats_page = client.get("/stats")
    assert stats_page.status_code == 200
    assert 'hx-get="/stats?tab=report"' in stats_page.text
    assert 'hx-push-url="true"' in stats_page.text

    report_partial = client.get("/stats?tab=report", headers={"HX-Request": "true"})
    assert report_partial.status_code == 200
    assert "<html" not in report_partial.text
    assert 'id="stats-content"' in report_partial.text
    assert 'hx-get="/stats"' in report_partial.text
    assert "1 / 3 planned" in report_partial.text
    assert "1 800 kg" in report_partial.text
    assert "Bench 100 kg" in report_partial.text
    assert "Strength" in report_partial.text
    assert "14 days left" in report_partial.text

    report_full = client.get("/stats?tab=report")
    assert report_full.status_code == 200
    assert "<html" in report_full.text
    assert 'id="stats-content"' in report_full.text
    assert 'aria-current="page"' in report_full.text
    assert "1 / 3 planned" in report_full.text
    assert "Bench 100 kg" in report_full.text


async def test_stats_report_prior_week_updates_and_future_week_returns_422(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "report-weeks")
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 8),
        duration_min=50,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("100"), "load_original": "100 kg"}] * 5,
            )
        ],
    )
    await _add_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 15),
        duration_min=30,
        entries=[
            (
                "bench",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("45"), "load_original": "45 kg"}],
            )
        ],
    )
    client = await _client_for(db_session_factory, user)

    current = client.get("/stats?tab=report", headers={"HX-Request": "true"})
    assert current.status_code == 200
    assert 'hx-get="/stats?tab=report&amp;week=2026-12-07"' in current.text
    assert 'aria-disabled="true"' in current.text
    assert "450 kg" in current.text
    assert "-2 050 kg" in current.text

    prior = client.get("/stats?tab=report&week=2026-12-07", headers={"HX-Request": "true"})
    assert prior.status_code == 200
    assert "<html" not in prior.text
    assert "7 Dec \u2013 13 Dec" in prior.text
    assert "2 500 kg" not in current.text
    assert "2 500 kg" in prior.text
    assert "450 kg" not in prior.text
    assert 'hx-get="/stats?tab=report&amp;week=2026-12-14"' in prior.text

    future = client.get("/stats?tab=report&week=2026-12-21", headers={"HX-Request": "true"})
    assert future.status_code == 422
    assert future.headers.get("hx-push-url") == "false"
    assert 'role="alert"' in future.text
    assert "450 kg" not in future.text
    assert "2 500 kg" not in future.text

    malformed = client.get("/stats?tab=report&week=not-a-date", headers={"HX-Request": "true"})
    assert malformed.status_code == 422
    assert malformed.headers.get("hx-push-url") == "false"
    assert 'role="alert"' in malformed.text


async def test_stats_report_empty_week_and_no_goals_renders_empty_states(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _create_user(db_session_factory, "report-empty")
    async with db_session_factory() as db:
        db.add(
            GoalOrm(
                user_id=user.id,
                position=0,
                text="Climb 7a",
                sport_id="climbing",
                kind="strength",
            )
        )
        await db.commit()
    await _add_session(
        db_session_factory,
        user,
        sport_id="climbing",
        occurred_on=date(2026, 12, 15),
        duration_min=90,
    )

    client = await _client_for(db_session_factory, user)
    resp = client.get("/stats?tab=report")
    assert resp.status_code == 200
    html = resp.text.split('id="stats-content"', 1)[1]
    assert "No sessions logged this week yet." in html
    assert "No active goals yet" in html
    assert "Climb 7a" not in html
    assert "<progress" not in html
    assert "0 kg" not in html
    assert "0%" not in html


async def test_stats_report_requires_active_user(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    anon_client = await _client_for(db_session_factory, None)
    assert anon_client.get("/stats?tab=report", follow_redirects=False).status_code == 401

    pending = await _create_user(db_session_factory, "report-pending", status=UserStatus.PENDING)
    pending_resp = (await _client_for(db_session_factory, pending)).get("/stats?tab=report")
    assert pending_resp.status_code == 200
    assert "on the list" in pending_resp.text
    assert 'id="stats-content"' not in pending_resp.text

    disabled = await _create_user(db_session_factory, "report-disabled", status=UserStatus.DISABLED)
    disabled_resp = (await _client_for(db_session_factory, disabled)).get("/stats?tab=report")
    assert disabled_resp.status_code == 200
    assert "This account is paused" in disabled_resp.text
    assert 'id="stats-content"' not in disabled_resp.text

    active = await _create_user(db_session_factory, "report-active", status=UserStatus.ACTIVE)
    active_resp = (await _client_for(db_session_factory, active)).get("/stats?tab=report")
    assert active_resp.status_code == 200
    assert 'id="stats-content"' in active_resp.text
    assert "No active goals yet" in active_resp.text


async def test_stats_report_isolates_users_sessions_schedule_and_goals(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice = await _create_user(db_session_factory, "report-alice")
    bob = await _create_user(db_session_factory, "report-bob")
    async with db_session_factory() as db:
        db.add_all(
            [
                SportProfileOrm(
                    user_id=alice.id,
                    sport_id="gym",
                    sessions_per_week=2,
                    session_minutes=45,
                ),
                SportProfileOrm(
                    user_id=bob.id,
                    sport_id="gym",
                    sessions_per_week=6,
                    session_minutes=90,
                ),
                GoalOrm(
                    user_id=alice.id,
                    position=0,
                    text="Alice pullup goal",
                    sport_id="gym",
                    kind="strength",
                ),
                GoalOrm(
                    user_id=bob.id,
                    position=0,
                    text="Bob secret deadlift goal",
                    sport_id="gym",
                    kind="strength",
                ),
            ]
        )
        await db.commit()
    await _add_session(
        db_session_factory,
        alice,
        sport_id="gym",
        occurred_on=date(2026, 12, 15),
        duration_min=45,
        entries=[
            (
                "row",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("60"), "load_original": "60 kg"}],
            )
        ],
    )
    await _add_session(
        db_session_factory,
        bob,
        sport_id="gym",
        occurred_on=date(2026, 12, 15),
        duration_min=90,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 10, "load_kg": Decimal("999"), "load_original": "999 kg"}],
            )
        ],
    )

    body = (
        (await _client_for(db_session_factory, alice))
        .get("/stats?tab=report")
        .text.split('id="stats-content"', 1)[1]
    )
    assert "600 kg" in body
    assert "1 / 2 planned" in body
    assert "Alice pullup goal" in body
    assert "9 990" not in body
    assert "1 / 6 planned" not in body
    assert "Bob secret deadlift goal" not in body
