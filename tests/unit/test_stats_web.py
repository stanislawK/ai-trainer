"""Unit tests for gym statistics range parsing and Chart.js spec building (F12, #744)."""

from datetime import date

from ai_trainer.domain.stats import GymStats, GymStatsBucket, GymVolumeTotals
from ai_trainer.web.stats import (
    build_chart_specs,
    build_stats_view,
    parse_range_query,
)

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
