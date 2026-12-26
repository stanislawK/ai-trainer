"""Unit tests for gym statistics range parsing and Chart.js spec building (F12, #744)."""

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.domain.goals import GoalKind
from ai_trainer.domain.history import StoredGymSession, StoredRideSession
from ai_trainer.domain.report import (
    AvailabilityComparison,
    ExerciseHighlight,
    GymWeekDelta,
    ReportGoal,
    WeeklyGymReport,
)
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.stats import (
    CyclingStats,
    CyclingStatsBucket,
    CyclingTotals,
    GymStats,
    GymStatsBucket,
    GymVolumeTotals,
)
from ai_trainer.domain.training import SessionSpan
from ai_trainer.domain.users import User, UserStatus
from ai_trainer.web.stats import (
    build_chart_specs,
    build_cycling_stats_view,
    build_report_view,
    build_stats_router,
    build_stats_view,
    parse_range_query,
    parse_sport_query,
    parse_week_query,
)
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as

_TODAY = date(2026, 12, 17)


def test_parse_range_query_defaults_to_30d() -> None:
    parsed = parse_range_query(today=_TODAY)

    assert parsed.active_range == "30d"
    assert parsed.show_custom is False
    assert parsed.start_date == date(2026, 11, 18)
    assert parsed.end_date == _TODAY
    assert parsed.error is None


def test_parse_range_query_presets_and_custom() -> None:
    seven = parse_range_query(range_raw="7d", today=_TODAY)
    assert seven.active_range == "7d"
    assert seven.show_custom is False
    assert seven.start_date == date(2026, 12, 11)
    assert seven.end_date == _TODAY

    ninety = parse_range_query(range_raw="90d", today=_TODAY)
    assert ninety.active_range == "90d"
    assert ninety.show_custom is False
    assert ninety.start_date == date(2026, 9, 19)
    assert ninety.end_date == _TODAY

    custom_open = parse_range_query(range_raw="custom", today=_TODAY)
    assert custom_open.active_range == "custom"
    assert custom_open.show_custom is True
    assert custom_open.start_date == date(2026, 11, 18)
    assert custom_open.end_date == _TODAY
    assert custom_open.from_value == "2026-11-18"
    assert custom_open.to_value == "2026-12-17"
    assert custom_open.error is None

    custom_dates = parse_range_query(
        range_raw="custom",
        from_raw="2026-11-01",
        to_raw="2026-12-10",
        today=_TODAY,
    )
    assert custom_dates.active_range == "custom"
    assert custom_dates.show_custom is True
    assert custom_dates.start_date == date(2026, 11, 1)
    assert custom_dates.end_date == date(2026, 12, 10)
    assert custom_dates.error is None


def test_parse_range_query_rejects_inverted_or_malformed_dates() -> None:
    inverted = parse_range_query(
        range_raw="custom",
        from_raw="2026-12-20",
        to_raw="2026-12-01",
        today=_TODAY,
    )
    assert inverted.error == "inverted"
    assert inverted.show_custom is True
    assert inverted.from_value == "2026-12-20"
    assert inverted.to_value == "2026-12-01"

    malformed = parse_range_query(
        range_raw="custom",
        from_raw="12345",
        to_raw="2026-12-01",
        today=_TODAY,
    )
    assert malformed.error == "malformed"
    assert malformed.show_custom is True

    incomplete = parse_range_query(
        range_raw="custom",
        from_raw="2026-12-01",
        to_raw="",
        today=_TODAY,
    )
    assert incomplete.error == "incomplete"
    assert incomplete.show_custom is True

    unknown = parse_range_query(range_raw="14d", today=_TODAY)
    assert unknown.error == "unknown_range"
    assert unknown.show_custom is True


def test_build_chart_specs_uses_daily_for_short_and_weekly_for_long_ranges() -> None:
    short_stats = GymStats(
        start_date=date(2026, 12, 11),
        end_date=date(2026, 12, 17),
        totals=GymVolumeTotals(
            sessions=2,
            duration_min=90,
            sets=6,
            reps=60,
            tonnage_kg=3000.0,
            cardio_distance_m=2000.0,
            cardio_duration_s=480,
        ),
        daily=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 12),
                totals=GymVolumeTotals(sessions=1, sets=4, reps=40, tonnage_kg=2000.0),
            ),
            GymStatsBucket(
                bucket_start=date(2026, 12, 15),
                totals=GymVolumeTotals(
                    sessions=1,
                    sets=2,
                    reps=20,
                    tonnage_kg=1000.0,
                    cardio_distance_m=2000.0,
                    cardio_duration_s=480,
                ),
            ),
        ),
        weekly=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 7),
                totals=GymVolumeTotals(sessions=1, sets=4, reps=40, tonnage_kg=2000.0),
            ),
            GymStatsBucket(
                bucket_start=date(2026, 12, 14),
                totals=GymVolumeTotals(
                    sessions=1,
                    sets=2,
                    reps=20,
                    tonnage_kg=1000.0,
                    cardio_distance_m=2000.0,
                    cardio_duration_s=480,
                ),
            ),
        ),
    )

    short_charts = build_chart_specs(short_stats)
    assert short_charts.granularity == "daily"
    assert short_charts.volume is not None
    assert short_charts.volume.type == "bar"
    assert short_charts.volume.unit == "kg"
    assert len(short_charts.volume.labels) == 7
    assert short_charts.volume.labels[1] == "12 Dec"
    assert short_charts.volume.values == [0.0, 2000.0, 0.0, 0.0, 1000.0, 0.0, 0.0]
    assert short_charts.sessions_sets is not None
    assert short_charts.sessions_sets.type == "line"
    assert short_charts.sessions_sets.datasets is not None
    assert [d.key for d in short_charts.sessions_sets.datasets] == ["sets", "sessions"]
    assert short_charts.cardio is not None
    assert short_charts.cardio.type == "bar"
    assert short_charts.cardio.unit == "km"
    assert short_charts.cardio.values == [0.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0]

    long_stats = short_stats.model_copy(
        update={"start_date": date(2026, 11, 18), "end_date": date(2026, 12, 17)}
    )
    long_charts = build_chart_specs(long_stats)
    assert long_charts.granularity == "weekly"
    assert long_charts.volume is not None
    # Mondays from 2026-11-16 through 2026-12-14 -> 5 weeks
    assert long_charts.volume.labels == ["16 Nov", "23 Nov", "30 Nov", "7 Dec", "14 Dec"]
    assert long_charts.volume.values == [0.0, 0.0, 0.0, 2000.0, 1000.0]


def test_build_chart_specs_omits_cardio_when_no_cardio_logged() -> None:
    lifting_only = GymStats(
        start_date=date(2026, 11, 18),
        end_date=date(2026, 12, 17),
        totals=GymVolumeTotals(sessions=1, duration_min=50, sets=3, reps=30, tonnage_kg=1800.0),
        daily=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 10),
                totals=GymVolumeTotals(
                    sessions=1, duration_min=50, sets=3, reps=30, tonnage_kg=1800.0
                ),
            ),
        ),
        weekly=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 7),
                totals=GymVolumeTotals(
                    sessions=1, duration_min=50, sets=3, reps=30, tonnage_kg=1800.0
                ),
            ),
        ),
    )

    charts = build_chart_specs(lifting_only)
    assert charts.volume is not None
    assert charts.sessions_sets is not None
    assert charts.cardio is None


def test_build_chart_specs_handles_empty_time_only_cardio_and_multiyear_span() -> None:
    empty = GymStats(
        start_date=date(2026, 11, 18),
        end_date=date(2026, 12, 17),
        totals=GymVolumeTotals(),
        daily=(),
        weekly=(),
    )
    empty_charts = build_chart_specs(empty)
    assert empty_charts.volume is None
    assert empty_charts.sessions_sets is None
    assert empty_charts.cardio is None

    time_only = GymStats(
        start_date=date(2023, 1, 1),
        end_date=date(2026, 12, 17),
        totals=GymVolumeTotals(
            sessions=1,
            duration_min=0,
            sets=2,
            reps=0,
            tonnage_kg=0.0,
            cardio_distance_m=0.0,
            cardio_duration_s=900,
        ),
        daily=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 10),
                totals=GymVolumeTotals(sessions=1, sets=2, cardio_duration_s=900),
            ),
        ),
        weekly=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 7),
                totals=GymVolumeTotals(sessions=1, sets=2, cardio_duration_s=900),
            ),
        ),
    )
    multiyear = build_chart_specs(time_only)
    assert multiyear.granularity == "weekly"
    assert multiyear.volume is None
    assert multiyear.cardio is not None
    assert multiyear.cardio.unit == "min"
    assert multiyear.cardio.labels == ["7 Dec 2026"]
    assert multiyear.cardio.values == [15.0]


def test_build_stats_view_formats_sub_km_cardio_fractional_kg_and_short_range() -> None:
    parsed = parse_range_query(
        range_raw="custom",
        from_raw="2026-12-15",
        to_raw="2026-12-17",
        today=_TODAY,
    )
    stats = GymStats(
        start_date=date(2026, 12, 15),
        end_date=date(2026, 12, 17),
        totals=GymVolumeTotals(
            sessions=1,
            duration_min=45,
            sets=3,
            reps=15,
            tonnage_kg=450.5,
            cardio_distance_m=800.0,
            cardio_duration_s=180,
        ),
        daily=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 16),
                totals=GymVolumeTotals(
                    sessions=1,
                    duration_min=45,
                    sets=3,
                    reps=15,
                    tonnage_kg=450.5,
                    cardio_distance_m=800.0,
                    cardio_duration_s=180,
                ),
            ),
        ),
        weekly=(
            GymStatsBucket(
                bucket_start=date(2026, 12, 14),
                totals=GymVolumeTotals(
                    sessions=1,
                    duration_min=45,
                    sets=3,
                    reps=15,
                    tonnage_kg=450.5,
                    cardio_distance_m=800.0,
                    cardio_duration_s=180,
                ),
            ),
        ),
    )

    view = build_stats_view(parsed, stats)
    assert view.range_days == 3
    assert view.sessions_per_week is None
    assert view.tonnage_display == "450.5"
    assert view.duration_hours == 0
    assert view.duration_minutes == 45
    assert view.cardio_distance_display == "800"
    assert view.cardio_distance_unit == "m"
    assert view.cardio_duration_minutes == 3


def test_parse_week_query_rejects_future_week_and_invalid_format() -> None:
    default = parse_week_query(None, today=_TODAY)
    assert default.week_start == date(2026, 12, 14)
    assert default.week_end == date(2026, 12, 20)
    assert default.is_current_week is True
    assert default.prev_week == "2026-12-07"
    assert default.next_week is None
    assert default.error is None

    mid_current = parse_week_query("2026-12-19", today=_TODAY)
    assert mid_current.week_start == date(2026, 12, 14)
    assert mid_current.is_current_week is True
    assert mid_current.next_week is None
    assert mid_current.error is None

    prior = parse_week_query("2026-12-09", today=_TODAY)
    assert prior.week_start == date(2026, 12, 7)
    assert prior.week_end == date(2026, 12, 13)
    assert prior.is_current_week is False
    assert prior.prev_week == "2026-11-30"
    assert prior.next_week == "2026-12-14"
    assert prior.error is None

    future = parse_week_query("2026-12-21", today=_TODAY)
    assert future.error == "future"
    assert future.next_week is None

    malformed = parse_week_query("12-14-2026", today=_TODAY)
    assert malformed.error == "malformed"

    nonexistent = parse_week_query("2026-02-30", today=_TODAY)
    assert nonexistent.error == "malformed"

    empty = parse_week_query("   ", today=_TODAY)
    assert empty.error == "malformed"


def test_build_report_view_populated_formats_availability_deltas_highlights_and_goals() -> None:
    parsed = parse_week_query("2026-12-07", today=_TODAY)
    report = WeeklyGymReport(
        week_start=date(2026, 12, 7),
        week_end=date(2026, 12, 13),
        totals=GymVolumeTotals(
            sessions=2,
            duration_min=90,
            sets=6,
            reps=50,
            tonnage_kg=2400.0,
            cardio_distance_m=2500.0,
            cardio_duration_s=600,
        ),
        availability=AvailabilityComparison(
            planned_sessions=3,
            planned_minutes=180,
            completed_sessions=2,
            completed_days=2,
            completed_duration_min=90,
            sessions_delta=-1,
            minutes_delta=-90,
        ),
        prior_week_delta=GymWeekDelta(
            sessions=1,
            duration_min=45,
            sets=2,
            reps=10,
            tonnage_kg=400.0,
            cardio_distance_m=500.0,
            cardio_duration_s=120,
        ),
        top_exercises=(
            ExerciseHighlight(
                name="Back Squat",
                exercise_id=uuid4(),
                sessions=2,
                sets=4,
                reps=30,
                tonnage_kg=2000.0,
                cardio_distance_m=0.0,
                cardio_duration_s=0,
                best_load_kg=100.0,
            ),
            ExerciseHighlight(
                name="Rower",
                exercise_id=None,
                sessions=1,
                sets=2,
                reps=0,
                tonnage_kg=0.0,
                cardio_distance_m=2500.0,
                cardio_duration_s=600,
                best_load_kg=None,
            ),
        ),
        goals=(
            ReportGoal(
                text="Squat 120 kg",
                sport_id="gym",
                kind=GoalKind.STRENGTH,
                target_date=date(2026, 12, 31),
                days_remaining=14,
            ),
            ReportGoal(
                text="Morning mobility",
                sport_id=None,
                kind=GoalKind.MOBILITY,
                target_date=date(2026, 12, 17),
                days_remaining=0,
            ),
            ReportGoal(
                text="Build endurance",
                sport_id="gym",
                kind=GoalKind.ENDURANCE,
                target_date=date(2026, 12, 10),
                days_remaining=-7,
            ),
            ReportGoal(
                text="Unclassified goal",
                sport_id=None,
                kind=None,
                target_date=None,
                days_remaining=None,
            ),
        ),
    )

    vm = build_report_view(parsed, report, today=_TODAY)
    assert vm.start_label == "7 Dec"
    assert vm.end_label == "13 Dec"
    assert vm.has_sessions is True
    assert vm.availability is not None
    assert vm.availability.progress_pct == 67
    assert vm.availability.status_key == "under"
    assert vm.availability.completed_duration_hours == 1
    assert vm.availability.completed_duration_minutes == 30
    assert vm.availability.planned_duration_hours == 3
    assert vm.availability.planned_duration_minutes == 0
    assert vm.totals is not None
    assert vm.totals.tonnage_display == "2 400"
    assert vm.totals.cardio_distance_display == "2.5"
    assert vm.totals.cardio_distance_unit == "km"
    assert vm.prior_week_delta is not None
    assert vm.prior_week_delta.sessions_display == "+1"
    assert vm.prior_week_delta.tonnage_display == "+400"
    assert vm.prior_week_delta.duration_display == "+45 min"
    assert vm.prior_week_delta.cardio_distance_display == "+500"
    assert vm.prior_week_delta.cardio_distance_unit == "m"
    assert vm.top_exercises[0].tonnage_display == "2 000"
    assert vm.top_exercises[0].best_load_display == "100"
    assert vm.top_exercises[1].cardio_distance_display == "2.5"
    assert vm.top_exercises[1].cardio_distance_unit == "km"
    assert vm.goals[0].kind is GoalKind.STRENGTH
    assert vm.goals[0].kind_tone == "primary"
    assert vm.goals[0].days_remaining == 14
    assert vm.goals[1].kind_tone == "neutral"
    assert vm.goals[1].days_remaining == 0
    assert vm.goals[2].kind_tone == "info"
    assert vm.goals[2].days_remaining == -7
    assert vm.goals[2].days_remaining_abs == 7
    assert vm.goals[3].kind is None
    assert vm.goals[3].kind_tone is None
    assert vm.goals[3].target_date_label is None


def test_build_report_view_empty_week_and_no_goals_has_no_invented_numbers() -> None:
    parsed = parse_week_query(None, today=_TODAY)
    empty_report = WeeklyGymReport(
        week_start=date(2026, 12, 14),
        week_end=date(2026, 12, 20),
        totals=GymVolumeTotals(),
        availability=AvailabilityComparison(
            planned_sessions=None,
            planned_minutes=None,
            completed_sessions=0,
            completed_days=0,
            completed_duration_min=0,
            sessions_delta=None,
            minutes_delta=None,
        ),
        prior_week_delta=None,
        top_exercises=(),
        goals=(),
    )

    vm = build_report_view(parsed, empty_report, today=_TODAY)
    assert vm.has_sessions is False
    assert vm.availability is not None
    assert vm.availability.planned_sessions is None
    assert vm.availability.progress_pct is None
    assert vm.availability.status_key == "unscheduled"
    assert vm.totals is not None
    assert vm.totals.tonnage_display is None
    assert vm.totals.duration_hours is None
    assert vm.totals.cardio_distance_display is None
    assert vm.prior_week_delta is None
    assert vm.top_exercises == ()
    assert vm.goals == ()

    errored = build_report_view(parse_week_query("2026-12-21", today=_TODAY), None, today=_TODAY)
    assert errored.has_sessions is False
    assert errored.totals is None
    assert errored.availability is None


def test_build_report_view_formats_met_target_and_delta_variants() -> None:
    parsed = parse_week_query(None, today=_TODAY)
    base_totals = GymVolumeTotals(
        sessions=3,
        duration_min=180,
        sets=9,
        reps=45,
        tonnage_kg=3000.0,
        cardio_distance_m=5000.0,
        cardio_duration_s=3720,
    )
    base_availability = AvailabilityComparison(
        planned_sessions=3,
        planned_minutes=180,
        completed_sessions=3,
        completed_days=3,
        completed_duration_min=180,
        sessions_delta=0,
        minutes_delta=0,
    )

    zero_delta_report = WeeklyGymReport(
        week_start=date(2026, 12, 14),
        week_end=date(2026, 12, 20),
        totals=base_totals,
        availability=base_availability,
        prior_week_delta=GymWeekDelta(
            sessions=0,
            duration_min=0,
            sets=0,
            reps=0,
            tonnage_kg=0.0,
            cardio_distance_m=0.0,
            cardio_duration_s=0,
        ),
        top_exercises=(),
        goals=(),
    )
    vm_zero = build_report_view(parsed, zero_delta_report, today=_TODAY)
    assert vm_zero.availability is not None
    assert vm_zero.availability.status_key == "met"
    assert vm_zero.availability.progress_pct == 100
    assert vm_zero.prior_week_delta is not None
    assert vm_zero.prior_week_delta.sessions_display == "0"
    assert vm_zero.prior_week_delta.tonnage_display == "0"
    assert vm_zero.prior_week_delta.duration_display == "0 min"
    assert vm_zero.prior_week_delta.cardio_distance_display == "0"
    assert vm_zero.prior_week_delta.cardio_distance_unit == "m"
    assert vm_zero.prior_week_delta.cardio_duration_display == "0 s"

    hour_delta_report = zero_delta_report.model_copy(
        update={
            "prior_week_delta": GymWeekDelta(
                sessions=1,
                duration_min=90,
                sets=2,
                reps=10,
                tonnage_kg=250.0,
                cardio_distance_m=1000.0,
                cardio_duration_s=3720,
            )
        }
    )
    vm_hour = build_report_view(parsed, hour_delta_report, today=_TODAY)
    assert vm_hour.prior_week_delta is not None
    assert vm_hour.prior_week_delta.duration_display == "+1h 30m"
    assert vm_hour.prior_week_delta.cardio_duration_display == "+1h 2m"

    neg_delta_report = zero_delta_report.model_copy(
        update={
            "prior_week_delta": GymWeekDelta(
                sessions=-1,
                duration_min=-120,
                sets=-2,
                reps=-10,
                tonnage_kg=-500.0,
                cardio_distance_m=-1500.0,
                cardio_duration_s=-45,
            )
        }
    )
    vm_neg = build_report_view(parsed, neg_delta_report, today=_TODAY)
    assert vm_neg.prior_week_delta is not None
    assert vm_neg.prior_week_delta.duration_display == "-2h"
    assert vm_neg.prior_week_delta.cardio_duration_display == "-45 s"
    assert vm_neg.prior_week_delta.cardio_distance_display == "-1.5"
    assert vm_neg.prior_week_delta.cardio_distance_unit == "km"


class _StubClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


class _StubGymReader:
    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> tuple[StoredGymSession, ...]:
        return ()


class _StubReportReader:
    async def get_weekly_report_context(
        self, user_id: UUID, *, week_start: date, week_end: date
    ) -> None:
        return None


class _StubRideReader:
    def __init__(self, sessions: tuple[StoredRideSession, ...] = ()) -> None:
        self._sessions = sessions

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> tuple[StoredRideSession, ...]:
        return tuple(s for s in self._sessions if start_date <= s.span.occurred_on <= end_date)


def _stats_client(rides: tuple[StoredRideSession, ...] = ()) -> TestClient:
    app = FastAPI()
    clock = _StubClock()
    app.include_router(
        build_stats_router(
            build_templates(),
            stats=GymStatsService(_StubGymReader(), clock),
            cycling_stats=CyclingStatsService(_StubRideReader(rides), clock),
            report=GymReportService(
                _StubGymReader(),
                _StubReportReader(),  # type: ignore[arg-type]
                clock,
            ),
            cycling_report=CyclingReportService(
                _StubRideReader(rides),
                _StubReportReader(),  # type: ignore[arg-type]
                clock,
            ),
            clock=clock,
        )
    )
    user = User(
        id=uuid4(),
        sub="cyclist-sub",
        email="cyclist@example.com",
        name="Cyclist",
        status=UserStatus.ACTIVE,
        locale="en",
        timezone="Europe/Warsaw",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    sign_in_as(app, user)
    return TestClient(app)


def test_switching_sport_keeps_range_and_changing_range_keeps_sport() -> None:
    """AC 1: Switching to Cycling keeps the range, and changing the range keeps the sport."""
    client = _stats_client()

    # Gym 7d -> Cycling chip preserves 7d
    gym_7d = client.get("/stats?range=7d", headers={"HX-Request": "true"})
    assert gym_7d.status_code == 200
    assert 'href="/stats?sport=cycling&amp;range=7d"' in gym_7d.text

    # Gym 90d -> Cycling chip preserves 90d
    gym_90d = client.get("/stats?range=90d", headers={"HX-Request": "true"})
    assert gym_90d.status_code == 200
    assert 'href="/stats?sport=cycling&amp;range=90d"' in gym_90d.text

    # Gym custom -> Cycling chip preserves custom from/to
    gym_custom = client.get(
        "/stats?range=custom&from=2026-11-01&to=2026-11-10",
        headers={"HX-Request": "true"},
    )
    assert gym_custom.status_code == 200
    assert (
        'href="/stats?sport=cycling&amp;range=custom&amp;from=2026-11-01&amp;to=2026-11-10"'
        in gym_custom.text
    )

    # Cycling 7d -> range chips keep sport=cycling and Gym chip keeps range=7d
    cyc_7d = client.get("/stats?sport=cycling&range=7d", headers={"HX-Request": "true"})
    assert cyc_7d.status_code == 200
    assert 'href="/stats?range=7d"' in cyc_7d.text
    assert 'href="/stats?sport=cycling&amp;range=30d"' in cyc_7d.text
    assert 'href="/stats?sport=cycling&amp;range=90d"' in cyc_7d.text
    assert 'href="/stats?sport=cycling&amp;range=custom"' in cyc_7d.text

    # Cycling custom -> Gym chip preserves custom from/to and form has hidden sport=cycling
    cyc_custom = client.get(
        "/stats?sport=cycling&range=custom&from=2026-11-01&to=2026-11-10",
        headers={"HX-Request": "true"},
    )
    assert cyc_custom.status_code == 200
    assert 'href="/stats?range=custom&amp;from=2026-11-01&amp;to=2026-11-10"' in cyc_custom.text
    assert '<input type="hidden" name="sport" value="cycling">' in cyc_custom.text


def test_cycling_empty_range_shows_empty_state_with_no_invented_zeros() -> None:
    """AC 4: A range with no rides shows the empty state with no invented zeros."""
    client = _stats_client()

    response = client.get("/stats?sport=cycling&range=7d")
    assert response.status_code == 200
    html = response.text
    assert "No rides in this range" in html
    assert "Log a ride in Chat" in html
    assert "Total distance" not in html
    assert "stats-cycling-chart" not in html
    assert "/static/js/stats_cycling.js" in html


def test_unknown_sport_falls_back_to_gym() -> None:
    """AC 4: An unknown sport query param falls back to gym."""
    assert parse_sport_query(None) == "gym"
    assert parse_sport_query("gym") == "gym"
    assert parse_sport_query("cycling") == "cycling"
    assert parse_sport_query("climbing") == "gym"
    assert parse_sport_query("unknown") == "gym"

    client = _stats_client()
    response = client.get("/stats?sport=swimming&range=7d", headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "No sessions in this range" in response.text
    assert "No rides in this range" not in response.text


def test_cycling_populated_and_partial_measures_render_without_invented_zeros() -> None:
    """Populated cycling stats show hero, chart JSON, optional measures, and '—' when unlogged."""
    rides = (
        StoredRideSession(
            span=SessionSpan(
                id=uuid4(),
                occurred_on=date(2026, 12, 15),
                first_logged_at=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
                last_logged_at=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
            ),
            updated_at=datetime(2026, 12, 15, 18, 0, tzinfo=UTC),
            rides=(
                Ride(
                    distance=normalize_distance("62 km", 62.0, "km"),
                    moving_time_min=140,
                    elevation=normalize_elevation("540 m", 540.0, "m"),
                ),
            ),
        ),
        StoredRideSession(
            span=SessionSpan(
                id=uuid4(),
                occurred_on=date(2026, 12, 10),
                first_logged_at=datetime(2026, 12, 10, 18, 0, tzinfo=UTC),
                last_logged_at=datetime(2026, 12, 10, 18, 0, tzinfo=UTC),
            ),
            updated_at=datetime(2026, 12, 10, 18, 0, tzinfo=UTC),
            rides=(
                Ride(
                    distance=normalize_distance("48.3 km", 48.3, "km"),
                    moving_time_min=105,
                    avg_watts=196,
                    avg_hr=148,
                    training_load=84.5,
                ),
            ),
        ),
    )
    client = _stats_client(rides)

    # 30d includes both rides (1 with power/HR/load, 1 without)
    resp_30d = client.get("/stats?sport=cycling&range=30d", headers={"HX-Request": "true"})
    assert resp_30d.status_code == 200
    html_30d = resp_30d.text
    assert "110.3 km" in html_30d
    assert "2 rides" in html_30d
    assert "4h 5m" in html_30d
    assert "540 m" in html_30d
    assert "196 W" in html_30d
    assert "148 bpm" in html_30d
    assert "84.5" in html_30d
    assert "1/2 rides" in html_30d
    assert 'id="stats-cycling-chart"' in html_30d

    # 7d includes only the Dec 15 ride (no power, HR, or load -> "—" / "Not logged")
    resp_7d = client.get("/stats?sport=cycling&range=7d", headers={"HX-Request": "true"})
    assert resp_7d.status_code == 200
    html_7d = resp_7d.text
    assert "62 km" in html_7d
    assert "1 ride" in html_7d
    assert "Not logged" in html_7d
    assert "196 W" not in html_7d

    # Custom range validation 422 preserves sport=cycling
    bad_custom = client.get(
        "/stats?sport=cycling&range=custom&from=2026-12-20&to=2026-12-01",
        headers={"HX-Request": "true"},
    )
    assert bad_custom.status_code == 422
    assert bad_custom.headers.get("hx-push-url") == "false"
    assert 'id="custom-range-error"' in bad_custom.text
    assert '<input type="hidden" name="sport" value="cycling">' in bad_custom.text


def test_build_cycling_stats_view_omits_unlogged_metrics_and_skips_bucket_gaps() -> None:
    parsed = parse_range_query(range_raw="7d", today=_TODAY)
    stats = CyclingStats(
        start_date=date(2026, 12, 11),
        end_date=date(2026, 12, 17),
        totals=CyclingTotals(
            sessions=1,
            rides=1,
            distance_km=50.0,
            distance_rides=1,
            moving_time_min=95,
            moving_time_rides=1,
        ),
        daily=(
            CyclingStatsBucket(
                bucket_start=date(2026, 12, 14),
                totals=CyclingTotals(
                    sessions=1,
                    rides=1,
                    distance_km=50.0,
                    distance_rides=1,
                    moving_time_min=95,
                    moving_time_rides=1,
                ),
            ),
        ),
        weekly=(
            CyclingStatsBucket(
                bucket_start=date(2026, 12, 14),
                totals=CyclingTotals(
                    sessions=1,
                    rides=1,
                    distance_km=50.0,
                    distance_rides=1,
                    moving_time_min=95,
                    moving_time_rides=1,
                ),
            ),
        ),
    )

    vm = build_cycling_stats_view(parsed, stats)
    assert vm.has_rides is True
    assert vm.granularity == "daily"
    assert vm.distance_display == "50"
    assert vm.elevation_display is None
    assert vm.avg_power_display is None
    assert vm.avg_hr_display is None
    assert vm.training_load_display is None
    by_key = {m.key: m for m in vm.metrics}
    assert by_key["dist"].has_data is True
    assert by_key["dist"].chart_json is not None
    assert by_key["dist"].chart_json["values"] == [None, None, None, 50.0, None, None, None]
    assert by_key["climb"].has_data is False
    assert by_key["climb"].chart_json is None
    assert by_key["power"].has_data is False
    assert by_key["power"].chart_json is None

    errored = build_cycling_stats_view(parse_range_query(range_raw="14d", today=_TODAY), None)
    assert errored.has_rides is False
    assert errored.metrics == ()

    # Multi-year span (> 104 weeks) uses sparse weekly buckets with year in labels
    long_parsed = parse_range_query(
        range_raw="custom", from_raw="2023-01-01", to_raw="2026-12-17", today=_TODAY
    )
    long_stats = stats.model_copy(
        update={"start_date": date(2023, 1, 1), "end_date": date(2026, 12, 17)}
    )
    long_vm = build_cycling_stats_view(long_parsed, long_stats)
    assert long_vm.granularity == "weekly"
    long_dist = next(m for m in long_vm.metrics if m.key == "dist")
    assert long_dist.chart_json is not None
    assert long_dist.chart_json["labels"] == ["14 Dec 2026"]
