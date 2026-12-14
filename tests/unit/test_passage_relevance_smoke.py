"""The `passage_relevance` smoke set and smoke runner (ADR-0020 invariant 6, ADR-0034, #716)."""

import json
from pathlib import Path

import pytest
import yaml
from pydantic_ai import models
from pydantic_ai.models.decision import (
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
)
from pydantic_ai.usage import RequestUsage

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.passage_relevance_smoke import _read, run_passage_relevance_smoke
from ai_trainer.llm.evals.smoke import SmokeError, read_smoke_set
from ai_trainer.llm.passage_relevance import (
    PASSAGE_RELEVANCE_ID,
    PASSAGE_RELEVANCE_QUESTION,
    PASSAGE_RELEVANCE_VERSION,
)
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.settings import Settings

_REPO = Path(__file__).parents[2]
_SMOKE = _REPO / "evals" / "smoke"
_THRESHOLD = 0.6


class _Jev(DecisionModel[None]):
    max_choice_options = 255
    max_score_levels = 10

    def __init__(self, score: float, *, fail: bool = False) -> None:
        super().__init__()
        self._score = score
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
        answers: dict[str, DecisionAnswer] = {
            PASSAGE_RELEVANCE_QUESTION: NoulAnswer(noul=self._score)
        }
        return DecisionResponse(
            answers=answers, model_name=self.model_name, usage=RequestUsage(input_tokens=120)
        )


@pytest.fixture
def _allow_fake_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def _smoke_file(tmp_path: Path, *, relevant: bool) -> Path:
    (tmp_path / f"{PASSAGE_RELEVANCE_ID}.yaml").write_text(
        yaml.safe_dump(
            {
                "name": PASSAGE_RELEVANCE_ID,
                "cases": [
                    {
                        "name": "mobility",
                        "inputs": {
                            "prompt": "How to improve hip mobility?",
                            "deps": {
                                "query": "How to improve hip mobility?",
                                "title": "Flexibility Training",
                                "heading_path": [],
                                "text": "Stretch hip flexors two to three days a week.",
                            },
                        },
                        "expected_output": {"relevant": relevant},
                    }
                ],
            }
        )
    )
    return tmp_path


@pytest.mark.usefixtures("_allow_fake_decisions")
@pytest.mark.parametrize(
    ("score", "relevant", "graded_pass"),
    [
        (_THRESHOLD, True, True),
        (_THRESHOLD - 0.01, True, False),
        (_THRESHOLD - 0.01, False, True),
        (_THRESHOLD, False, False),
    ],
    ids=["match_at_threshold", "match_dropped", "unrelated_dropped", "unrelated_leaked"],
)
async def test_passage_relevance_smoke_runner_grades_cases(
    tmp_path: Path, score: float, relevant: bool, graded_pass: bool
) -> None:
    smoke_set = read_smoke_set(
        PASSAGE_RELEVANCE_ID, smoke_root=_smoke_file(tmp_path, relevant=relevant)
    )
    jev = _Jev(score)

    (result,) = await run_passage_relevance_smoke(smoke_set, jev, threshold=_THRESHOLD)

    assert result.passed is graded_pass
    assert json.loads(str(jev.states[0])) == {
        "query": "How to improve hip mobility?",
        "title": "Flexibility Training",
        "heading_path": [],
        "text": "Stretch hip flexors two to three days a week.",
    }


def test_committed_smoke_set_has_six_labelled_cases_without_a_judge() -> None:
    smoke_set = read_smoke_set(PASSAGE_RELEVANCE_ID, smoke_root=_SMOKE)
    cases = _read(smoke_set)

    assert not smoke_set.has_judge
    assert len(cases) >= 6
    assert {case.expected_output.relevant for case in cases} == {True, False}
    for case in cases:
        assert case.inputs.prompt == case.inputs.deps.query, case.name


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_cli_smoke_runner_reads_settings_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setenv("PASSAGE_RELEVANCE_THRESHOLD", "0.75")
    decision_runners, _ = cli_module._own_runners(
        Settings(_env_file=None), PromptRegistry(root=_REPO), {PASSAGE_RELEVANCE_ID: 1}, None
    )
    smoke_set = read_smoke_set(
        PASSAGE_RELEVANCE_ID, smoke_root=_smoke_file(tmp_path, relevant=True)
    )

    (below,) = await decision_runners[PASSAGE_RELEVANCE_ID](smoke_set, _Jev(0.74))
    (at,) = await decision_runners[PASSAGE_RELEVANCE_ID](smoke_set, _Jev(0.75))

    assert not below.passed
    assert at.passed


def test_cli_registers_version_and_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setenv("PASSAGE_RELEVANCE_THRESHOLD", "0.65")
    versions = cli_module._active_versions(default_sport_registry())

    assert versions[PASSAGE_RELEVANCE_ID] == PASSAGE_RELEVANCE_VERSION
    assert cli_module._decision_thresholds(PASSAGE_RELEVANCE_ID, Settings(_env_file=None)) == {
        PASSAGE_RELEVANCE_QUESTION: 0.65
    }


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_failed_call_fails_its_case_alone(tmp_path: Path) -> None:
    smoke_set = read_smoke_set(
        PASSAGE_RELEVANCE_ID, smoke_root=_smoke_file(tmp_path, relevant=True)
    )

    (result,) = await run_passage_relevance_smoke(
        smoke_set, _Jev(0.9, fail=True), threshold=_THRESHOLD
    )

    assert not result.passed
    assert "the call failed" in result.detail


def test_case_with_no_label_is_refused_before_any_call(tmp_path: Path) -> None:
    (tmp_path / f"{PASSAGE_RELEVANCE_ID}.yaml").write_text(
        yaml.safe_dump(
            {
                "name": PASSAGE_RELEVANCE_ID,
                "cases": [
                    {
                        "name": "missing_label",
                        "inputs": {
                            "prompt": "q",
                            "deps": {
                                "query": "q",
                                "title": "t",
                                "heading_path": [],
                                "text": "x",
                            },
                        },
                    }
                ],
            }
        )
    )
    smoke_set = read_smoke_set(PASSAGE_RELEVANCE_ID, smoke_root=tmp_path)

    with pytest.raises(SmokeError):
        _read(smoke_set)
