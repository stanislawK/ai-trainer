"""What an answer template knows of the athlete beyond the message (PRD 0013 B46, ADR-0028, ticket
#629): their goals in the answered sport or no sport, with each goal's kind, and their limits.
Nothing identifying: no ID, no target date, no name."""

import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.answer import AnswerDeps, AnswerGoal, build_answer_deps
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.router import ChatTurn

_PROMPTS_ROOT = Path(__file__).parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_NOW = datetime(2026, 11, 24, 17, 0, tzinfo=UTC)


def _deps(goals: list[Goal], limits: str | None, sport_id: str = "gym") -> AnswerDeps:
    return build_answer_deps(
        message="What should I focus on?",
        history=[],
        now=_NOW,
        timezone="Europe/Warsaw",
        history_turns=10,
        goals=goals,
        limits=limits,
        sport_id=sport_id,
    )


def _shared_prefix(first: str, second: str) -> str:
    size = next(
        (index for index, (a, b) in enumerate(zip(first, second, strict=False)) if a != b),
        min(len(first), len(second)),
    )
    return first[:size]


def _render(deps: AnswerDeps) -> str:
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    return registry.render_instructions("gym.answer", 6, deps)


def test_answer_deps_carry_the_sports_goals_with_kind() -> None:
    goals = [
        Goal(text="Climb 7a", sport_id="climbing", kind=GoalKind.STRENGTH),
        Goal(
            text="Touch my toes",
            target_date=date(2027, 3, 1),
            sport_id="gym",
            kind=GoalKind.MOBILITY,
        ),
        Goal(text="Feel fitter", kind=None),
    ]

    deps = _deps(goals, "sore left shoulder")

    assert deps.goals == [
        AnswerGoal(text="Touch my toes", kind=GoalKind.MOBILITY),
        AnswerGoal(text="Feel fitter", kind=None),
    ]
    assert deps.limits == "sore left shoulder"
    assert "target_date" not in AnswerGoal.model_fields
    assert "sport_id" not in AnswerGoal.model_fields


def test_gym_answer_v4_renders_goals_and_limits() -> None:
    deps = _deps(
        [
            Goal(text="Touch my toes", sport_id="gym", kind=GoalKind.MOBILITY),
            Goal(text="Feel fitter"),
        ],
        "sore left shoulder",
    )

    instructions = _render(deps)

    assert "## About the athlete" in instructions
    assert "Touch my toes (mobility)" in instructions
    assert "Feel fitter" in instructions
    assert "Feel fitter (" not in instructions
    assert "sore left shoulder" in instructions
    assert "find_exercise" in instructions
    assert "doctor or physiotherapist" in instructions


def test_no_goals_and_no_profile_render_no_athlete_block() -> None:
    deps = _deps([Goal(text="Climb 7a", sport_id="climbing")], None)

    instructions = _render(deps)

    assert deps.goals == []
    assert "About the athlete" not in instructions
    assert "Goals:" not in instructions
    assert "Limits:" not in instructions
    assert "Climb 7a" not in instructions
    assert "today is 2026-11-24" in instructions


def test_gym_answer_v4_renders_limits_alone() -> None:
    instructions = _render(_deps([], "bad knee"))

    assert "## About the athlete" in instructions
    assert "Limits: bad knee" in instructions
    assert "Goals:" not in instructions


def test_gym_answer_v4_renders_share_the_static_prefix_up_to_the_first_athlete_value() -> None:
    """ADR-0026 step 6 (#663): the task and every rule come before the turn's context, so two
    athletes on different days share every character up to the first athlete value."""
    first = build_answer_deps(
        message="How is my bench going?",
        history=[ChatTurn(role="user", text="hi")],
        now=_NOW,
        timezone="Europe/Warsaw",
        history_turns=10,
        goals=[Goal(text="Touch my toes", sport_id="gym", kind=GoalKind.MOBILITY)],
        limits="sore left shoulder",
        sport_id="gym",
    )
    second = build_answer_deps(
        message="How often should I squat?",
        history=[ChatTurn(role="assistant", text="noted")],
        now=datetime(2027, 2, 3, 6, 15, tzinfo=UTC),
        timezone="America/New_York",
        history_turns=10,
        goals=[Goal(text="Run 5 km", kind=GoalKind.ENDURANCE)],
        limits="bad knee",
        sport_id="gym",
    )

    prefix = _shared_prefix(_render(first), _render(second))

    assert prefix.endswith("## About the athlete\nGoals: ")
    assert "## Rules" in prefix
    assert "\n11. " in prefix


def test_gym_answer_v4_leaves_the_latest_message_out_of_the_instructions() -> None:
    message = "Zebra-crossing deadlift question 4711"
    deps = build_answer_deps(
        message=message,
        history=[],
        now=_NOW,
        timezone="Europe/Warsaw",
        history_turns=10,
        goals=[],
        limits=None,
        sport_id="gym",
    )

    instructions = _render(deps)

    assert message not in instructions
    assert "## Latest message" not in instructions


@pytest.mark.parametrize("template", ["gym.answer/v6", "cycling.answer/v2"])
def test_an_answer_template_keeps_to_eleven_rules(template: str) -> None:
    """#707: no prompt rule is added to gym.answer; cycling.answer holds no more (#944, #1009)."""
    body = (_PROMPTS_ROOT / f"{template}.en.md").read_text()
    rules_section = body.split("## Rules\n", maxsplit=1)[1].split("{{#if goals}}", maxsplit=1)[0]
    numbers = re.findall(r"^(\d+)\.\s", rules_section, re.MULTILINE)
    assert numbers == [str(number) for number in range(1, 12)]


def test_gym_answer_v4_with_no_goals_or_limits_renders_no_athlete_heading() -> None:
    instructions = _render(_deps([], None))

    assert "About the athlete" not in instructions
    assert "Goals:" not in instructions
    assert "Limits:" not in instructions
    assert "today is 2026-11-24" in instructions


@pytest.mark.parametrize(
    ("now", "this_week", "last_week"),
    [
        # 22:30 UTC on Sunday 20 Dec is 23:30 in Warsaw, still Sunday.
        (datetime(2026, 12, 20, 22, 30, tzinfo=UTC), date(2026, 12, 14), date(2026, 12, 7)),
        # 23:00 UTC is Monday's midnight there, so the week has turned.
        (datetime(2026, 12, 20, 23, 0, tzinfo=UTC), date(2026, 12, 21), date(2026, 12, 14)),
        (datetime(2026, 12, 21, 12, 0, tzinfo=UTC), date(2026, 12, 21), date(2026, 12, 14)),
        # The clocks go back on Sunday 25 Oct: midnight is 23:00 UTC, not 22:00.
        (datetime(2026, 10, 25, 22, 30, tzinfo=UTC), date(2026, 10, 19), date(2026, 10, 12)),
    ],
    ids=["sunday", "monday-midnight", "monday", "dst-sunday"],
)
def test_answer_deps_give_the_monday_of_this_and_last_week(
    now: datetime, this_week: date, last_week: date
) -> None:
    """#944: "last week" is worked out in code, Monday to Sunday, on the athlete's local day."""
    deps = build_answer_deps(
        message="How far did I ride last week?",
        history=[],
        now=now,
        timezone="Europe/Warsaw",
        history_turns=10,
        sport_id="cycling",
    )

    assert (deps.this_week_start, deps.last_week_start) == (this_week, last_week)
    assert (deps.this_week_start - deps.last_week_end).days == 1
    instructions = build_prompt_registry(
        _PROMPTS_ROOT, default_sport_registry()
    ).render_instructions("cycling.answer", 2, deps)
    assert f"Last week: `since` {last_week}, `until` {deps.last_week_end}." in instructions
    assert f"This week: `since` {this_week}, `until` {deps.today}." in instructions
