"""Seed scenarios without a database, and the `add-sport` skill, which asks for one with each
new sport in both harnesses (ADR-0013, #883)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_trainer.domain.sports.cycling.payload import CyclingPayload
from scripts.seed.scenario import discover

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("harness", [".claude", ".agents"])
def test_both_add_sport_skills_ask_for_a_seed_scenario(harness: str) -> None:
    skill = (_ROOT / harness / "skills" / "add-sport" / "SKILL.md").read_text()

    assert "scripts/seed/builders/<sport>.py" in skill
    assert "scripts/seed/scenarios/<sport>.py" in skill


@pytest.mark.parametrize("name", ["draft", "draft-question"])
def test_a_pending_ride_shows_nothing_its_message_did_not_say(name: str) -> None:
    (pending,) = discover()[name].build(datetime(2026, 9, 15, 12, tzinfo=UTC)).drafts
    for log in filter(None, (pending.asks_about, pending.session)):
        (ride,) = CyclingPayload.model_validate(log.draft.payload).activities
        said = [f"Z{zone.zone} {zone.minutes} min" for zone in ride.zones]
        if ride.weighted_watts is not None:
            said.append(f"{ride.weighted_watts} W weighted")
        if ride.training_load is not None:
            said.append(f"load {ride.training_load:g}")
        assert said
        for part in said:
            assert part in log.text
