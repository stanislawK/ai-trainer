"""Seed scenarios and the gym builders (ADR-0013, #881), without a database."""

from datetime import UTC, date, datetime, timedelta

import pytest

from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.users import UserStatus
from scripts.seed import __main__ as cli
from scripts.seed.builders.gym import gym_session, lift
from scripts.seed.guard import SeedError
from scripts.seed.scenario import Scenario, SeedData, by_name, combine, discover, select

# 00:30 in Warsaw, the day after the clocks went back: still the day before in UTC.
_ANCHOR = datetime(2026, 10, 25, 23, 30, tzinfo=UTC)


def test_lift_holds_its_sets_and_keeps_its_own_name() -> None:
    squat = lift("Back squat", sets=3, reps=5, kg=82.5)
    assert (squat.name_as_typed, squat.keep_name, squat.measure) == (
        "Back squat",
        True,
        "load_reps",
    )
    assert [(s.reps, s.load.kg, s.load.original) for s in squat.sets if s.load] == [
        (5, 82.5, "82.5 kg")
    ] * 3
    pull_up = lift("Pull-up", sets=2, reps=8)
    assert pull_up.measure == "reps"
    assert [(s.reps, s.load) for s in pull_up.sets] == [(8, None)] * 2


def test_gym_session_is_a_draft_the_gym_reads() -> None:
    squat = lift("Back squat", sets=3, reps=5, kg=80)
    draft = gym_session(date(2026, 10, 1), squat)
    assert (draft.occurred_on, draft.timezone) == (date(2026, 10, 1), "Europe/Warsaw")
    assert GymPayload.model_validate(draft.payload).activities == [squat]


def test_gym_scenario_covers_four_weeks_of_rising_loads_and_no_future() -> None:
    data = discover()["gym"].build(_ANCHOR)
    assert len(data.sessions) == 8
    loads: dict[str, list[float]] = {}
    for session in data.sessions:
        assert session.logged_at < _ANCHOR - timedelta(hours=1)
        assert session.draft.occurred_on < date(2026, 10, 26)
        assert _ANCHOR - session.logged_at < timedelta(days=28)
        for exercise in GymPayload.model_validate(session.draft.payload).activities:
            assert exercise.name_as_typed in session.text
            if (load := exercise.sets[0].load) is not None:
                loads.setdefault(exercise.name_as_typed, []).append(load.kg)
    assert loads
    for kilos in loads.values():
        assert len(kilos) > 1
        assert kilos == sorted(set(kilos))
    assert list(data.sport_profiles) == ["gym"]
    assert len(data.goals) == 1
    assert data.profile is not None


def test_every_scenario_builds_the_same_data_twice_and_every_account_is_synthetic() -> None:
    for scenario in discover().values():
        data = scenario.build(_ANCHOR)
        assert data == scenario.build(_ANCHOR)
        assert (data.account is not None) == (scenario.kind == "account")
        if data.account is not None:
            assert data.account.sub.startswith("seed-")
            assert data.account.email.endswith("@example.com")


async def test_list_shows_each_scenario_and_what_it_combines_with(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["--list"]) == 0
    blocks = dict(block.split("\n", 1) for block in capsys.readouterr().out.strip().split("\n\n"))
    assert list(blocks) == [
        "admin (account)",
        "athlete (account, default)",
        "catalogue (shared)",
        "chats (training)",
        "circuit-draft (training)",
        "climbing (training)",
        "climbing-arrival (training)",
        "climbing-arrival-directory (training)",
        "climbing-correction (training)",
        "climbing-gym-question (training)",
        "copied-session-draft (training)",
        "cycling (training)",
        "draft (training)",
        "draft-question (training)",
        "fitness (training)",
        "fitness-draft (training)",
        "fresh (account)",
        "gym (training)",
        "knowledge (shared)",
        "pending (account)",
        "plans_beginner (training)",
        "plans_cycling (training)",
        "stats (training)",
        "two-names (training)",
    ]
    assert "no training" in blocks["athlete (account, default)"]
    assert "8 gym sessions" in blocks["gym (training)"]
    assert (
        "Combines with: catalogue, chats, circuit-draft, climbing, climbing-arrival, "
        "climbing-arrival-directory, climbing-correction, climbing-gym-question, "
        "copied-session-draft, cycling, draft, draft-question, fitness, "
        "fitness-draft, gym, knowledge, plans_beginner, plans_cycling, stats, "
        "two-names" in blocks["admin (account)"]
    )
    assert (
        "Combines with: admin, athlete, catalogue, chats, circuit-draft, climbing, "
        "climbing-arrival, climbing-arrival-directory, climbing-correction, climbing-gym-question, "
        "copied-session-draft, cycling, draft, draft-question, fitness, "
        "fitness-draft, knowledge, plans_beginner, plans_cycling, stats, "
        "two-names" in blocks["gym (training)"]
    )
    assert "Combines with: catalogue, knowledge" in blocks["fresh (account)"]
    assert "Combines with: catalogue, knowledge" in blocks["pending (account)"]


def _scenario(name: str) -> Scenario:
    return Scenario(name, "", "training", lambda _: SeedData())


def test_selection_takes_one_account_and_defaults_to_the_athlete() -> None:
    known = discover()
    assert [s.name for s in select([], known)] == ["athlete"]
    assert [s.name for s in select(["gym", "gym"], known)] == ["athlete", "gym"]
    assert [s.name for s in select(["gym", "admin"], known)] == ["gym", "admin"]
    with pytest.raises(SeedError, match=r"Unknown scenario: nope, x\. Run `make seed-list`"):
        select(["nope", "gym", "x"], known)
    with pytest.raises(SeedError, match="one account, not athlete, admin"):
        select(["athlete", "admin"], known)


def test_a_duplicate_name_is_an_error() -> None:
    with pytest.raises(SeedError, match="Two scenarios are named x"):
        by_name([_scenario("x"), _scenario("x")])


def test_combine_collects_every_scenario_for_the_one_account() -> None:
    known = discover()
    gym = known["gym"].build(_ANCHOR)
    account, data = combine([known["gym"], known["admin"], _scenario("empty")], _ANCHOR)
    assert (account.sub, account.status) == ("seed-admin", UserStatus.ACTIVE)
    assert (data.sessions, data.goals, data.profile) == (gym.sessions, gym.goals, gym.profile)
    assert data.sport_profiles == gym.sport_profiles
