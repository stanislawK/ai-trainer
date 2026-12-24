"""The `fitness`, `fitness-draft`, `stats`, `circuit-draft` and `two-names` seed scenarios on
PostgreSQL (ADR-0013, #884): seeded through `make seed`'s own `main`, then used through the real
app's routes. In the `seed_users` group, as every test creates the same seed users."""

import html
import json
import re
from pathlib import Path
from typing import Any

import pytest

from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import GymExerciseEntryOrm, SessionDraftOrm, TrainingSessionOrm
from tests.integration.test_seed_sports import App, Factory, command, rows_of, seeded

__all__ = ["command"]


def _text(page: str) -> str:
    """What the page's body says, without its markup."""
    body = page[page.index("<body") :]
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _chart(page: str, canvas: str) -> dict[str, Any]:
    found = re.search(rf'id="{canvas}".*?data-chart="([^"]*)"', page, re.DOTALL)
    assert found is not None
    spec: dict[str, Any] = json.loads(html.unescape(found[1]))
    return spec


async def test_fitness_shows_a_rower_a_stretch_and_a_circuit_in_history(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "fitness")

    page = app.page("/history")
    listed = _text(page)
    assert "Hamstring stretch · 45 s" in listed
    assert "Rowing machine" in listed
    assert "2:05 /500 m" in listed
    assert page.count("data-circuit") == 1
    assert "3 rounds of 1 Kettlebell swing" in listed

    earlier, latest = await rows_of(
        db_session_factory, TrainingSessionOrm, user.id, TrainingSessionOrm.occurred_on
    )
    opened = app.page(f"/history/{latest.id}")
    assert "data-session-meta" in opened
    assert "50 min" in opened
    assert "RPE 7" in opened
    # The rower is one exercise across both sessions, and the later one is faster.
    progress = _chart(app.page(f"/history/{latest.id}/exercises/1"), "progress-chart")
    assert progress["unit"] == "km/h"
    slower, faster = progress["values"]
    assert slower < faster
    assert earlier.occurred_on < latest.occurred_on
    assert not [
        draft
        for draft in await rows_of(db_session_factory, SessionDraftOrm, user.id)
        if draft.status == "pending"
    ]


async def test_fitness_draft_opens_in_chat_and_its_circuit_goes_with_the_session(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "fitness-draft")
    (draft,) = [
        d
        for d in await rows_of(db_session_factory, SessionDraftOrm, user.id)
        if d.status == "pending"
    ]
    assert f'data-draft-id="{draft.id}"' in app.page()
    before = app.page("/history")
    assert "data-circuit" not in before
    assert "Kettlebell swing" not in before

    confirmed = app.post(f"/drafts/{draft.id}/confirm")

    assert "data-confirmed-draft" in confirmed
    assert "50 min" in confirmed
    assert "RPE 7" in confirmed
    assert "3 rounds of 1 Kettlebell swing" in _text(app.page("/history"))


async def test_stats_fills_the_statistics_page_and_the_report(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    _, app = await seeded(db_session_factory, tmp_path, "stats")

    page = app.page("/stats")
    shown = _text(page)
    assert "4 400 kg" in shown
    assert "8 sets · 80 reps" in shown
    for canvas in ("stats-volume-chart", "stats-sessions-chart"):
        assert _chart(page, canvas)["labels"]
    week = _text(app.page("/stats?range=7d"))
    assert "2 400 kg" in week
    assert "4 sets · 40 reps" in week
    assert "Squat 120 kg" in _text(app.page("/stats?tab=report"))


async def test_a_plain_athlete_has_empty_statistics(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    _, app = await seeded(db_session_factory, tmp_path, "athlete")

    page = app.page("/stats")
    assert "No sessions in this range" in page
    assert "data-chart=" not in page
    report = app.page("/stats?tab=report")
    assert "No sessions logged this week yet." in report
    assert "No active goals yet" in report


async def _pending_circuit(factory: Factory, tmp_path: Path) -> tuple[App, SessionDraftOrm]:
    """A fresh `circuit-draft` run: its app and its one draft."""
    user, app = await seeded(factory, tmp_path, "circuit-draft")
    (draft,) = await rows_of(factory, SessionDraftOrm, user.id)
    return app, draft


async def _circuits(
    factory: Factory, draft: SessionDraftOrm
) -> list[tuple[str, int | None, int | None]]:
    entries = await rows_of(
        factory, GymExerciseEntryOrm, draft.user_id, GymExerciseEntryOrm.position
    )
    return [(entry.name_as_typed, entry.circuit, entry.rounds) for entry in entries]


async def test_circuit_draft_confirms_edits_and_discards(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    app, draft = await _pending_circuit(db_session_factory, tmp_path)
    assert draft.status == "pending"
    page = app.page()
    assert f'data-draft-id="{draft.id}"' in page
    assert "data-circuit" in page
    assert not await _circuits(db_session_factory, draft)

    assert "data-confirmed-draft" in app.post(f"/drafts/{draft.id}/confirm")
    assert await _circuits(db_session_factory, draft) == [
        ("burpees", 1, 3),
        ("squats", 1, 3),
        ("plank", None, None),
    ]
    assert "3 rounds" in app.page("/history")

    app, draft = await _pending_circuit(db_session_factory, tmp_path)
    app.post(f"/drafts/{draft.id}/edit", {"activities.0.rounds": "4"})
    app.post(f"/drafts/{draft.id}/confirm")
    assert await _circuits(db_session_factory, draft) == [
        ("burpees", 1, 4),
        ("squats", 1, 4),
        ("plank", None, None),
    ]

    app, draft = await _pending_circuit(db_session_factory, tmp_path)
    assert "Draft discarded" in app.post(f"/drafts/{draft.id}/discard")
    assert not await _circuits(db_session_factory, draft)


@pytest.mark.parametrize(
    "names", [("gym", "stats"), ("stats", "gym")], ids=["gym-first", "stats-first"]
)
async def test_gym_with_stats_keeps_every_goal_and_sport(
    db_session_factory: Factory, tmp_path: Path, names: tuple[str, str]
) -> None:
    onboarding = SqlAlchemyOnboardingRepository(db_session_factory)
    alone, _ = await seeded(db_session_factory, tmp_path, "gym")
    gym_goals = list(await onboarding.list_goals(alone.id))
    gym_sports = await onboarding.list_sport_profiles(alone.id)
    gym_profile = await onboarding.get_profile(alone.id)
    alone, _ = await seeded(db_session_factory, tmp_path, "stats")
    stats_goals = list(await onboarding.list_goals(alone.id))
    assert gym_goals
    assert stats_goals
    assert gym_profile is not None

    user, _ = await seeded(db_session_factory, tmp_path, *names)

    goals = list(await onboarding.list_goals(user.id))
    assert sorted(goals, key=repr) == sorted([*gym_goals, *stats_goals], key=repr)
    assert list(await onboarding.list_sports(user.id)) == ["gym"]
    assert await onboarding.list_sport_profiles(user.id) == gym_sports
    assert await onboarding.get_profile(user.id) == gym_profile
    assert len(await rows_of(db_session_factory, TrainingSessionOrm, user.id)) == 10


async def test_two_names_are_one_exercise(db_session_factory: Factory, tmp_path: Path) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "two-names")

    entries = await rows_of(db_session_factory, GymExerciseEntryOrm, user.id)
    assert {entry.name_as_typed for entry in entries} == {
        "rising straight arms",
        "rising arms to sides",
    }
    assert len({entry.exercise_id for entry in entries}) == 1
    assert _text(app.page("/history")).count("Dumbbell lateral raise") == 2
    _, latest = await rows_of(
        db_session_factory, TrainingSessionOrm, user.id, TrainingSessionOrm.occurred_on
    )
    progress = app.page(f"/history/{latest.id}/exercises/0")
    assert _chart(progress, "progress-chart")["values"] == [6, 7]
