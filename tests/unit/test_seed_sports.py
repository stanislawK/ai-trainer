"""The `add-sport` skill asks for a seed scenario with each new sport, in both harnesses
(ADR-0013, #883)."""

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("harness", [".claude", ".agents"])
def test_both_add_sport_skills_ask_for_a_seed_scenario(harness: str) -> None:
    skill = (_ROOT / harness / "skills" / "add-sport" / "SKILL.md").read_text()

    assert "scripts/seed/builders/<sport>.py" in skill
    assert "scripts/seed/scenarios/<sport>.py" in skill
