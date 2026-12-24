"""The gym seed scenarios that replaced the hand-written seeders, without a database, and how a
spec reports a failed seed command (ADR-0013, #884)."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload
from scripts.seed.builders.chat import ZONE
from scripts.seed.scenario import SeedData, SeedSession, combine, discover
from tests.e2e import conftest as e2e

_ROOT = Path(__file__).resolve().parents[2]
_ANCHOR = datetime(2026, 9, 15, 12, tzinfo=UTC)
_SCENARIOS = ("circuit-draft", "fitness", "fitness-draft", "stats", "two-names")
# In two halves, so this file doesn't name what it looks for.
_REPLACED = tuple(
    f"{name}_{suffix}"
    for name, suffix in (
        ("gym_history", "seed"),
        ("fitness_session", "seed"),
        ("stats", "seed"),
        ("seed_circuit", "draft"),
        ("test_seed_circuit", "draft_script"),
    )
)


def _logs(data: SeedData) -> list[SeedSession]:
    return [*data.sessions, *(draft.session for draft in data.drafts)]


def _said(exercise: Exercise) -> list[str]:
    """What a message must say for the exercise it became."""
    said = [exercise.name_as_typed]
    if exercise.rounds is not None:
        said.append(f"{exercise.rounds} rounds")
    for one in exercise.sets:
        if one.load is not None:
            said.append(one.load.original)
        if one.reps is not None:
            said.append(str(one.reps))
        if one.distance_m is not None:
            said.append(f"{one.distance_m:g} m")
        if one.duration_s is not None:
            minutes, seconds = divmod(one.duration_s, 60)
            said.append(f"{minutes}:{seconds:02}" if minutes else f"{seconds} s")
    return said


@pytest.mark.parametrize("name", _SCENARIOS)
def test_a_log_holds_nothing_its_message_did_not_say(name: str) -> None:
    logs = _logs(discover()[name].build(_ANCHOR))
    assert logs
    for log in logs:
        said = [
            part
            for exercise in GymPayload.model_validate(log.draft.payload).activities
            for part in _said(exercise)
        ]
        if log.draft.duration_min is not None:
            said.append(f"{log.draft.duration_min} min")
        if log.draft.rpe is not None:
            said.append(f"RPE {log.draft.rpe}")
        for part in said:
            assert part in log.text


@pytest.mark.parametrize("name", _SCENARIOS)
@pytest.mark.parametrize(
    "anchor",
    [
        _ANCHOR,
        # 00:10 in Warsaw: half an hour earlier was still the day before.
        datetime(2026, 9, 14, 22, 10, tzinfo=UTC),
        # 00:10 in Warsaw on the day the clocks go back.
        datetime(2026, 10, 24, 22, 10, tzinfo=UTC),
    ],
    ids=["noon", "after-midnight", "clock-change"],
)
def test_nothing_is_dated_after_the_run_or_on_another_day_than_its_log(
    name: str, anchor: datetime
) -> None:
    for log in _logs(discover()[name].build(anchor)):
        assert log.logged_at <= anchor
        assert log.logged_at.astimezone(ZONE).date() == log.draft.occurred_on


@pytest.mark.parametrize("name", ["circuit-draft", "fitness-draft"])
def test_a_pending_circuit_is_logged_today_so_chat_opens_it(name: str) -> None:
    anchor = datetime(2026, 9, 14, 22, 10, tzinfo=UTC)
    (pending,) = discover()[name].build(anchor).drafts
    assert pending.session.draft.occurred_on == anchor.astimezone(ZONE).date()


@pytest.mark.parametrize("name", ["circuit-draft", "draft", "fitness-draft"])
def test_a_pending_draft_is_newer_than_todays_confirmed_session(name: str) -> None:
    # `/` opens the latest conversation, so a run with both opens the draft.
    known = discover()
    (pending,) = known[name].build(_ANCHOR).drafts
    assert max(log.logged_at for log in known["stats"].build(_ANCHOR).sessions) < (
        pending.session.logged_at
    )


def test_a_circuit_whose_message_names_no_day_is_assumed_today() -> None:
    (pending,) = discover()["circuit-draft"].build(_ANCHOR).drafts
    assert pending.session.draft.date_source == "assumed_today"


def test_combine_keeps_every_other_name_of_an_exercise() -> None:
    known = discover()
    _, data = combine([known["athlete"], known["two-names"], known["gym"]], _ANCHOR)
    assert {typed: exercise.name for typed, exercise in data.aliases.items()} == {
        "rising straight arms": "Dumbbell lateral raise",
        "rising arms to sides": "Dumbbell lateral raise",
    }


def test_no_tracked_file_names_a_replaced_seeder() -> None:
    patterns = [part for name in _REPLACED for part in ("-e", name)]
    found = subprocess.run(
        ["git", "grep", "--word-regexp", "--fixed-strings", "-n", *patterns],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 1 is git's "no match"; anything else is a match or a failed search.
    assert (found.returncode, found.stdout) == (1, "")
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=_ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert not [
        path for path in tracked if Path(path).stem in _REPLACED and (_ROOT / path).exists()
    ]


def test_a_failed_seed_command_shows_its_error_and_never_the_cookie() -> None:
    with pytest.raises(pytest.fail.Exception, match="Unknown scenario: nope"):
        e2e._run_seeder("-m", "scripts.seed", "nope", "--as", "e2e-nope", "--cookie", "-")

    signed_in_then_failed = (
        "import sys; print('secret-cookie'); print('the database is gone', file=sys.stderr);"
        " sys.exit(3)"
    )
    with pytest.raises(pytest.fail.Exception) as failure:
        e2e._run_seeder("-c", signed_in_then_failed)
    assert "the database is gone" in str(failure.value)
    assert "secret-cookie" not in str(failure.value)
