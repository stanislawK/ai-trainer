"""The `machine_pick` smoke set and runner (ADR-0034, #679): each case is graded on what the app
would do with Jev's answer at the `Settings` threshold, through its own `confident_pick`: a
saved machine, "new", or "ask". A fake `DecisionModel` stands in for Jev (ADR-0013)."""

import json
from pathlib import Path

import pytest
import yaml
from pydantic_ai import models
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
)
from pydantic_ai.usage import RequestUsage

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.machine_pick_smoke import run_machine_pick_smoke
from ai_trainer.llm.evals.smoke import SmokeError, read_smoke_set
from ai_trainer.llm.machine_pick import MACHINE_PICK_ID, MACHINE_PICK_VERSION, NEW_MACHINE
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.settings import Settings

_REPO = Path(__file__).parents[2]
_SMOKE = _REPO / "evals" / "smoke"
_THRESHOLD = 0.9
_LEG_PRESS: dict[str, object] = {
    "label": "Technogym leg press",
    "kind": "leg press",
    "brand": "Technogym",
}
_CHEST_PRESS: dict[str, object] = {
    "label": "Life Fitness chest press",
    "kind": "chest press",
    "brand": "Life Fitness",
}
_TECHNOGYM: dict[str, object] = {
    "kind": "leg press",
    "brand": "Technogym",
    "model": None,
    "description": "Seated leg press.",
}


class _Jev(DecisionModel[None]):
    """Picks the candidate whose description starts with `wanted`, or "new", at `probability`."""

    max_choice_options = 255
    max_score_levels = 10

    def __init__(self, wanted: str, probability: float, *, fail: bool = False) -> None:
        super().__init__()
        self._wanted = wanted
        self._probability = probability
        self._fail = fail
        self.states: list[object] = []

    @property
    def model_name(self) -> str:
        return "typesafe/jev-1.13"

    @property
    def system(self) -> str:
        return "fake"

    @property
    def base_url(self) -> str:
        return "https://jev.invalid"

    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        if self._fail:
            raise RuntimeError("upstream is down")
        self.states.append(request.state)
        criteria = request.questions["machine"].criteria
        assert isinstance(criteria, dict)
        picked = (
            NEW_MACHINE
            if self._wanted == NEW_MACHINE
            else next(
                key
                for key, text in criteria.items()
                if isinstance(text, str) and text.startswith(self._wanted)
            )
        )
        answers: dict[str, DecisionAnswer] = {
            "machine": ChoiceAnswer(
                choice=picked,
                confidence=self._probability,
                probabilities={picked: self._probability},
            )
        }
        return DecisionResponse(
            answers=answers, model_name=self.model_name, usage=RequestUsage(input_tokens=90)
        )


@pytest.fixture
def _allow_fake_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def _case(
    pick: str,
    *,
    reading: dict[str, object] | None = None,
    candidates: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "name": "leg press",
        "inputs": {
            "prompt": "Technogym seated leg press",
            "deps": {
                "reading": reading if reading is not None else _TECHNOGYM,
                "candidates": candidates if candidates is not None else [_LEG_PRESS, _CHEST_PRESS],
            },
        },
        "expected_output": {"pick": pick},
    }


def _smoke_file(tmp_path: Path, *cases: dict[str, object]) -> Path:
    (tmp_path / f"{MACHINE_PICK_ID}.yaml").write_text(
        yaml.safe_dump({"name": MACHINE_PICK_ID, "cases": list(cases)}, sort_keys=False)
    )
    return tmp_path


@pytest.mark.usefixtures("_allow_fake_decisions")
@pytest.mark.parametrize(
    ("wanted", "probability", "reading", "label", "graded_pass"),
    [
        ("Technogym leg press", 0.95, _TECHNOGYM, "Technogym leg press", True),
        ("Technogym leg press", 0.89, _TECHNOGYM, "Technogym leg press", False),
        ("Technogym leg press", 0.89, _TECHNOGYM, "ask", True),
        (NEW_MACHINE, 0.97, _TECHNOGYM, NEW_MACHINE, True),
        ("Life Fitness chest press", 0.97, _TECHNOGYM, "Technogym leg press", False),
        ("Technogym leg press", 0.99, {**_TECHNOGYM, "brand": None}, "ask", True),
        (NEW_MACHINE, 0.99, {**_TECHNOGYM, "brand": None}, NEW_MACHINE, False),
    ],
    ids=[
        "confident_pick",
        "pick_below_threshold",
        "ask_wanted_below_threshold",
        "new_machine",
        "wrong_machine",
        "kind_only_asks",
        "kind_only_never_new",
    ],
)
async def test_runner_grades_with_confident_pick_at_the_threshold(
    tmp_path: Path,
    wanted: str,
    probability: float,
    reading: dict[str, object],
    label: str,
    graded_pass: bool,
) -> None:
    smoke_set = read_smoke_set(
        MACHINE_PICK_ID, smoke_root=_smoke_file(tmp_path, _case(label, reading=reading))
    )
    jev = _Jev(wanted, probability)

    (result,) = await run_machine_pick_smoke(smoke_set, jev, threshold=_THRESHOLD)

    assert result.passed is graded_pass
    # The state the app sends: the reading's text only.
    assert json.loads(str(jev.states[0])) == reading


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_a_failed_call_fails_its_case_alone(tmp_path: Path) -> None:
    smoke_set = read_smoke_set(
        MACHINE_PICK_ID, smoke_root=_smoke_file(tmp_path, _case("Technogym leg press"))
    )

    (result,) = await run_machine_pick_smoke(
        smoke_set, _Jev(NEW_MACHINE, 0.9, fail=True), threshold=_THRESHOLD
    )

    assert not result.passed
    assert "the call failed" in result.detail


@pytest.mark.parametrize(
    ("case", "match"),
    [
        (_case("Matrix row"), "Matrix row"),
        (_case("ask", candidates=[]), "no candidate"),
        (_case("ask", candidates=[_LEG_PRESS, _LEG_PRESS]), "twice"),
        (_case("ask", candidates=[{**_LEG_PRESS, "label": "new"}]), "reserved"),
        ({"name": "x", "inputs": {"prompt": "x", "deps": {}}}, "machine_pick"),
    ],
    ids=["label_no_candidate", "no_candidates", "label_twice", "reserved_label", "malformed"],
)
async def test_a_bad_case_is_refused_before_any_call(
    tmp_path: Path, case: dict[str, object], match: str
) -> None:
    smoke_set = read_smoke_set(MACHINE_PICK_ID, smoke_root=_smoke_file(tmp_path, case))
    jev = _Jev(NEW_MACHINE, 0.9)

    with pytest.raises(SmokeError, match=match):
        await run_machine_pick_smoke(smoke_set, jev, threshold=_THRESHOLD)

    assert jev.states == []


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_the_cli_smoke_runner_reads_the_settings_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MACHINE_PICK_THRESHOLD", "0.5")
    decision_runners, _ = cli_module._own_runners(
        Settings(), PromptRegistry(root=_REPO), {MACHINE_PICK_ID: 1}, None
    )
    smoke_set = read_smoke_set(
        MACHINE_PICK_ID, smoke_root=_smoke_file(tmp_path, _case("Technogym leg press"))
    )

    (result,) = await decision_runners[MACHINE_PICK_ID](
        smoke_set, _Jev("Technogym leg press", 0.55)
    )

    assert result.passed


def test_the_full_run_measures_the_apps_version() -> None:
    versions = cli_module._active_versions(default_sport_registry())

    assert versions[MACHINE_PICK_ID] == MACHINE_PICK_VERSION


def test_the_committed_set_has_the_acs_a_tie_a_new_and_a_kind_only_case() -> None:
    """ADR-0034: at least five labelled cases, with the easy pick, a near tie, the "new" case
    and a kind-only reading, which always asks (ADR-0037 invariant 5)."""
    smoke_set = read_smoke_set(MACHINE_PICK_ID, smoke_root=_SMOKE)
    cases = yaml.safe_load((_SMOKE / f"{MACHINE_PICK_ID}.yaml").read_text())["cases"]
    labels = [case["expected_output"]["pick"] for case in cases]

    assert len(cases) >= 5
    assert not smoke_set.has_judge
    assert {"ask", NEW_MACHINE} <= set(labels)
    assert any(label not in {"ask", NEW_MACHINE} for label in labels)
    for case in cases:
        reading = case["inputs"]["deps"]["reading"]
        if not (reading.get("brand") or reading.get("model")):
            assert case["expected_output"]["pick"] == "ask", case["name"]
    technogym = [
        case
        for case in cases
        if case["inputs"]["deps"]["reading"].get("brand") == "Technogym"
        and len(case["inputs"]["deps"]["candidates"]) == 3
    ]
    assert any(case["expected_output"]["pick"] == "Technogym leg press" for case in technogym)


def test_the_threshold_starts_conservative() -> None:
    assert Settings.model_fields["machine_pick_threshold"].default == _THRESHOLD
