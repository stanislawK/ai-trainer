"""The deterministic plan scheduler (ADR-0043 *Decision* 2, PRD 0019 B10, B12, #1078)."""

from datetime import date, timedelta
from uuid import uuid4

import pytest

from ai_trainer.domain.plan_scheduler import (
    MissingAvailabilityError,
    PlanSessionNotFoundError,
    ScheduleDateError,
    ScheduleError,
    SessionNotPlannedError,
    Slot,
    WeekOutOfRangeError,
    find_conflicts,
    move_day,
    place_sessions,
    skip_session,
    week_number_on,
    week_window,
)
from ai_trainer.domain.plans import PlanSessionStatus, PlanStatus
from ai_trainer.domain.report import SportSchedule
from tests.plan_support import START, session, training_plan


def _day(offset: int) -> date:
    return START + timedelta(days=offset)


def test_heavy_pulling_on_adjacent_days_suggests_a_free_day() -> None:
    pull = session(_day(0), sport_id="gym", heavy=["pulling"])
    climb = session(_day(1), sport_id="climbing", heavy=["pulling"])
    plans = [training_plan("gym", pull), training_plan("climbing", climb)]

    (conflict,) = find_conflicts(plans, today=START)

    assert conflict.sessions == (pull, climb)
    assert conflict.loads == ("pulling",)
    first = conflict.options[0]
    assert (first.plan_id, first.session_id, first.new_date) == (plans[1].id, climb.id, _day(2))


def test_a_skipped_session_leaves_its_day_free() -> None:
    pull = session(_day(0), sport_id="gym", heavy=["pulling"])
    climb = session(_day(1), sport_id="climbing", heavy=["pulling"])
    skipped = session(_day(2), sport_id="climbing", status="skipped")
    plans = [training_plan("gym", pull), training_plan("climbing", climb, skipped)]

    (conflict,) = find_conflicts(plans, today=START)

    assert conflict.options[0].new_date == _day(2)


def test_move_and_skip_change_only_the_target() -> None:
    target, other = session(_day(0)), session(_day(3))
    later = session(_day(7), week_number=2)
    plan = training_plan("gym", target, other, later)

    moved = move_day(plan, target.id, _day(15), today=START)

    assert moved.before == target
    assert moved.after == target.model_copy(
        update={
            "scheduled_date": _day(15),
            "week_number": 3,
            "phase_id": plan.phases[1].id,
        }
    )
    assert moved.plan == plan.model_copy(update={"sessions": (moved.after, other, later)})

    skipped = skip_session(plan, other.id)

    assert skipped.after == other.model_copy(update={"status": "skipped"})
    assert skipped.plan == plan.model_copy(update={"sessions": (target, skipped.after, later)})


def test_invalid_dates_and_weeks_raise_typed_errors() -> None:
    plan = training_plan("gym", target := session(_day(0)))

    assert week_window(START, 4, 4) == (_day(21), _day(27))
    for week in (0, 5):
        with pytest.raises(WeekOutOfRangeError):
            week_window(START, week, 4)
    for day in (_day(-1), _day(28)):
        with pytest.raises(ScheduleDateError):
            week_number_on(START, day, 4)
        with pytest.raises(ScheduleDateError):
            move_day(plan, target.id, day, today=_day(-5))
    with pytest.raises(ScheduleDateError):
        move_day(plan, target.id, _day(1), today=_day(2))
    with pytest.raises(PlanSessionNotFoundError):
        skip_session(plan, uuid4())
    assert issubclass(WeekOutOfRangeError, ScheduleError)


def _weekdays(slots: tuple[Slot, ...], week: int) -> list[int]:
    return [slot.scheduled_date.weekday() for slot in slots if slot.week_number == week]


@pytest.mark.parametrize("weeks", [4, 12])
def test_placement_uses_the_preferred_days_in_every_week(weeks: int) -> None:
    schedule = SportSchedule(session_minutes=45, preferred_days=(3, 0))

    slots = place_sessions(START, weeks, schedule, today=START)

    assert len(slots) == 2 * weeks
    assert all(_weekdays(slots, week) == [0, 3] for week in range(1, weeks + 1))
    assert slots[-1] == Slot(week_number=weeks, scheduled_date=_day(7 * weeks - 4), duration_min=45)


@pytest.mark.parametrize(
    ("count", "preferred", "weekdays"),
    [
        (3, (0,), [0, 2, 4]),
        (2, (0, 1, 4), [0, 4]),
        (2, (), [0, 3]),
        (14, (), [0, 1, 2, 3, 4, 5, 6]),
    ],
    ids=["filled", "thinned", "no-preference", "at-most-daily"],
)
def test_placement_fills_or_thins_to_the_session_count(
    count: int, preferred: tuple[int, ...], weekdays: list[int]
) -> None:
    schedule = SportSchedule(sessions_per_week=count, session_minutes=60, preferred_days=preferred)

    assert _weekdays(place_sessions(START, 4, schedule, today=START), 1) == weekdays


def test_a_week_runs_seven_days_from_a_midweek_start() -> None:
    wednesday = _day(2)
    schedule = SportSchedule(session_minutes=45, preferred_days=(0,))

    slots = place_sessions(wednesday, 4, schedule, today=wednesday)

    assert (slots[0].week_number, slots[0].scheduled_date) == (1, _day(7))


@pytest.mark.parametrize(
    ("schedule", "missing"),
    [
        (SportSchedule(), ("sessions_per_week", "session_minutes")),
        (SportSchedule(session_minutes=45), ("sessions_per_week",)),
        (SportSchedule(preferred_days=(1,)), ("session_minutes",)),
    ],
)
def test_availability_is_never_invented(schedule: SportSchedule, missing: tuple[str, ...]) -> None:
    with pytest.raises(MissingAvailabilityError) as raised:
        place_sessions(START, 4, schedule, today=START)

    assert raised.value.missing == missing


@pytest.mark.parametrize(("weeks", "today"), [(3, 0), (13, 0), (4, 1)])
def test_a_plan_cannot_start_in_the_past_or_run_too_short_or_long(weeks: int, today: int) -> None:
    schedule = SportSchedule(session_minutes=45, preferred_days=(0,))

    with pytest.raises(ScheduleDateError):
        place_sessions(START, weeks, schedule, today=_day(today))


@pytest.mark.parametrize(
    ("gym_day", "gym_status", "gym_heavy", "other_sport", "today", "status"),
    [
        (0, "skipped", ["pulling"], "climbing", 0, "active"),
        (0, "planned", ["pulling"], "climbing", 2, "active"),
        (0, "planned", ["pulling"], "gym", 0, "active"),
        (0, "planned", None, "climbing", 0, "active"),
        (0, "planned", ["grip"], "climbing", 0, "active"),
        (0, "planned", ["legs"], "climbing", 0, "active"),
        (3, "planned", ["pulling"], "climbing", 0, "active"),
        (0, "planned", ["pulling"], "climbing", 0, "paused"),
    ],
    ids=["skipped", "past", "same-sport", "untagged", "unknown", "other-load", "apart", "paused"],
)
def test_no_conflict(
    gym_day: int,
    gym_status: PlanSessionStatus,
    gym_heavy: list[str] | None,
    other_sport: str,
    today: int,
    status: PlanStatus,
) -> None:
    pull = session(_day(gym_day), status=gym_status, heavy=gym_heavy)
    other = session(_day(1), sport_id=other_sport, heavy=["pulling"])
    plans = [training_plan("gym", pull, status=status), training_plan(other_sport, other)]

    assert find_conflicts(plans, today=_day(today)) == ()


def test_a_heavy_marker_that_is_not_a_list_is_ignored() -> None:
    pull = session(_day(0)).model_copy(update={"workout": {"heavy": "pulling"}})
    climb = session(_day(0), sport_id="climbing", heavy=["pulling"])
    plans = [training_plan("gym", pull), training_plan("climbing", climb)]

    assert find_conflicts(plans, today=START) == ()


def test_move_options_prefer_the_athletes_days_and_stop_at_three() -> None:
    done = session(_day(2), status="completed", heavy=["legs", "pulling"])
    climb = session(_day(2), sport_id="climbing", heavy=["pulling", "legs"])
    taken = session(_day(4), sport_id="climbing")
    plans = [training_plan("gym", done), training_plan("climbing", climb, taken)]

    (conflict,) = find_conflicts(plans, today=START, preferred_days={"climbing": (6,)})

    assert conflict.loads == ("legs", "pulling")
    assert [option.new_date for option in conflict.options] == [_day(6), _day(0), _day(5)]
    assert {option.session_id for option in conflict.options} == {climb.id}


def test_only_a_planned_session_is_moved_or_skipped() -> None:
    plan = training_plan("gym", done := session(_day(0), status="completed"))

    with pytest.raises(SessionNotPlannedError):
        move_day(plan, done.id, _day(1), today=START)
    with pytest.raises(SessionNotPlannedError):
        skip_session(plan, done.id)


def test_a_missed_session_moves_alone() -> None:
    missed, upcoming = session(_day(0)), session(_day(3))
    plan = training_plan("gym", missed, upcoming)

    moved = move_day(plan, missed.id, _day(3), today=_day(2))

    assert moved.plan.sessions == (moved.after, upcoming)
