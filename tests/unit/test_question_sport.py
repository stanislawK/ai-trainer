"""`JevQuestionSport` (ADR-0008 amendment at #421's plan gate): it reads Jev's distribution at the
threshold from `Settings`, and every other outcome is no sport, so the question gets "not yet"."""

from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import BaseModel
from pydantic_ai import models
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
)
from pydantic_ai.usage import RequestUsage

from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.application.ports.question_sport import NO_QUESTION_SPORT, QuestionRead
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.cli import main
from ai_trainer.llm.evals.question_sport_smoke import _read, run_question_sport_smoke
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, SmokeSet, read_smoke_set
from ai_trainer.llm.question_sport import (
    NO_SPORT,
    QUESTION_SPORT_ID,
    QUESTION_SPORT_VERSION,
    JevQuestionSport,
    question_sport_set,
)

_USER = uuid4()
_THRESHOLD = 0.7
_PLAN_THRESHOLD = 0.6
_PLAN_FLOOR = 0.3
_REPO_SMOKE = Path(__file__).parents[2] / "evals" / "smoke"


class _Decisions:
    def __init__(
        self,
        picked: str | None = "gym",
        probability: float = 0.9,
        outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS,
        raises: bool = False,
        about_plan: float = 0.0,
    ) -> None:
        self._about_plan = about_plan
        self._picked = picked
        self._probability = probability
        self._outcome = outcome
        self._raises = raises
        self.calls: list[dict[str, object]] = []

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        self.calls.append(
            {
                "user_id": user_id,
                "decision_id": decision_id,
                "decision_version": decision_version,
                "state": state,
            }
        )
        if self._raises:
            raise RuntimeError("the row write failed")
        if self._outcome is not LlmCallOutcome.SUCCESS or self._picked is None:
            return DecisionResult(output=None, outcome=self._outcome)
        return DecisionResult(
            output=output_type.model_validate(
                {"sport": self._picked, "about_plan": self._about_plan}
            ),
            outcome=self._outcome,
            probabilities={"sport": {self._picked: self._probability}},
        )


def _screen(decisions: _Decisions) -> JevQuestionSport:
    return JevQuestionSport(
        decisions, threshold=_THRESHOLD, plan_threshold=_PLAN_THRESHOLD, plan_floor=_PLAN_FLOOR
    )


async def test_a_confident_sport_is_read_from_the_bare_message() -> None:
    decisions = _Decisions()

    assert (await _screen(decisions).read(_USER, "How is my bench going?")).sport == "gym"
    assert decisions.calls == [
        {
            "user_id": _USER,
            "decision_id": QUESTION_SPORT_ID,
            "decision_version": QUESTION_SPORT_VERSION,
            "state": "How is my bench going?",
        }
    ]


async def test_a_pick_at_the_threshold_counts() -> None:
    decisions = _Decisions(probability=_THRESHOLD)

    assert (await _screen(decisions).read(_USER, "bench?")).sport == "gym"


async def test_a_pick_below_the_threshold_is_no_sport() -> None:
    decisions = _Decisions(probability=_THRESHOLD - 0.01)

    assert (await _screen(decisions).read(_USER, "bench?")).sport is None


async def test_no_sport_is_no_sport_however_sure_jev_is() -> None:
    decisions = _Decisions(picked=NO_SPORT, probability=0.99)

    assert (await _screen(decisions).read(_USER, "How was my week?")).sport is None


@pytest.mark.parametrize(
    "outcome", [LlmCallOutcome.TIMEOUT, LlmCallOutcome.ERROR, LlmCallOutcome.RATE_LIMITED]
)
async def test_a_failed_call_is_no_sport(outcome: LlmCallOutcome) -> None:
    assert (await _screen(_Decisions(outcome=outcome)).read(_USER, "bench?")).sport is None


async def test_a_raising_gateway_is_no_sport() -> None:
    assert (await _screen(_Decisions(raises=True)).read(_USER, "bench?")).sport is None


@pytest.mark.parametrize(("plan", "about"), [(_PLAN_THRESHOLD, True), (0.59, False)])
async def test_a_question_is_about_the_plan_from_its_own_threshold(
    plan: float, about: bool
) -> None:
    read = await _screen(_Decisions(probability=0.1, about_plan=plan)).read(_USER, "Why rest?")

    assert read == QuestionRead(sport=None, about_plan=about)


@pytest.mark.parametrize(("plan", "leaves"), [(0.29, True), (_PLAN_FLOOR, False)])
async def test_a_question_leaves_the_plan_only_below_the_floor(plan: float, leaves: bool) -> None:
    read = await _screen(_Decisions(picked=NO_SPORT, about_plan=plan)).read(_USER, "My week?")

    assert read == QuestionRead(leaves_plan=leaves)


@pytest.mark.parametrize(
    "decisions",
    [_Decisions(about_plan=1.0, outcome=LlmCallOutcome.ERROR), _Decisions(raises=True)],
    ids=["failed", "raised"],
)
async def test_a_failed_call_is_not_about_the_plan_and_does_not_leave_it(
    decisions: _Decisions,
) -> None:
    assert await _screen(decisions).read(_USER, "Why rest?") == QuestionRead()


def test_the_set_offers_every_registered_sport_and_no_sport() -> None:
    schema = question_sport_set().output_type.model_json_schema()

    text = str(schema)
    for plugin in default_sport_registry().all():
        assert plugin.id in text
    assert NO_SPORT in text


# --- the smoke runner ----------------------------------------------------------------------


class _Jev(DecisionModel[None]):
    """Picks `sport` at `probability` for every case, or fails."""

    max_choice_options = 255
    max_score_levels = 10

    def __init__(
        self, sport: str, probability: float, *, plan: float = 0.0, fail: bool = False
    ) -> None:
        super().__init__()
        self._sport = sport
        self._probability = probability
        self._fail = fail
        self._plan = plan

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
        answers: dict[str, DecisionAnswer] = {
            "sport": ChoiceAnswer(
                choice=self._sport,
                confidence=self._probability,
                probabilities={self._sport: self._probability},
            ),
            "about_plan": NoulAnswer(noul=self._plan),
        }
        return DecisionResponse(
            answers=answers, model_name=self.model_name, usage=RequestUsage(input_tokens=200)
        )


@pytest.fixture
def _allow_fake_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


async def _graded(smoke_set: SmokeSet, jev: _Jev) -> list[SmokeCaseResult]:
    return await run_question_sport_smoke(
        smoke_set,
        jev,
        threshold=_THRESHOLD,
        plan_threshold=_PLAN_THRESHOLD,
        plan_floor=_PLAN_FLOOR,
    )


def _smoke_file(tmp_path: Path, wanted: str = "gym", **labels: bool) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "question_sport.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "question_sport",
                "cases": [
                    {
                        "name": "bench",
                        "inputs": {"prompt": "How is my bench going?", "deps": {}},
                        "expected_output": {"sport": wanted} | labels,
                    }
                ],
            }
        )
    )
    return tmp_path


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_the_smoke_set_passes_on_what_the_app_would_read(tmp_path: Path) -> None:
    root = _smoke_file(tmp_path)
    smoke_set = read_smoke_set("question_sport", smoke_root=root)

    (result,) = await _graded(smoke_set, _Jev("gym", 0.9))

    assert result.passed


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_the_smoke_set_fails_a_pick_the_app_would_not_trust(tmp_path: Path) -> None:
    root = _smoke_file(tmp_path)
    smoke_set = read_smoke_set("question_sport", smoke_root=root)

    (result,) = await _graded(smoke_set, _Jev("gym", 0.5))

    assert not result.passed
    assert "'none'" in result.detail


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_the_smoke_set_fails_a_plan_question_the_label_denies(tmp_path: Path) -> None:
    smoke_set = read_smoke_set("question_sport", smoke_root=_smoke_file(tmp_path))

    (result,) = await _graded(smoke_set, _Jev("gym", 0.9, plan=0.9))

    assert not result.passed
    assert "about_plan=True" in result.detail


@pytest.mark.usefixtures("_allow_fake_decisions")
@pytest.mark.parametrize(("plan", "passed"), [(0.1, True), (0.4, False)])
async def test_a_case_grades_leaving_the_plan_only_when_labelled(
    tmp_path: Path, plan: float, passed: bool
) -> None:
    root = _smoke_file(tmp_path, leaves_plan=True)
    smoke_set = read_smoke_set("question_sport", smoke_root=root)

    (result,) = await _graded(smoke_set, _Jev("gym", 0.9, plan=plan))

    assert result.passed is passed, result.detail


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_a_failed_call_fails_its_case_alone(tmp_path: Path) -> None:
    root = _smoke_file(tmp_path)
    smoke_set = read_smoke_set("question_sport", smoke_root=root)

    (result,) = await _graded(smoke_set, _Jev("gym", 0.9, fail=True))

    assert not result.passed
    assert "the call failed" in result.detail


def test_a_case_with_no_label_is_refused_before_any_call(tmp_path: Path) -> None:
    (tmp_path / "question_sport.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "question_sport",
                "cases": [{"name": "bench", "inputs": {"prompt": "bench?", "deps": {}}}],
            }
        )
    )
    smoke_set = read_smoke_set("question_sport", smoke_root=tmp_path)

    with pytest.raises(SmokeError):
        _read(smoke_set)


async def test_a_reply_service_built_without_a_reader_reads_no_sport() -> None:
    assert (await NO_QUESTION_SPORT.read(_USER, "How is my bench going?")).sport is None


def test_main_runs_the_set_on_the_decision_model_and_never_reaches_a_real_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)
    _smoke_file(tmp_path / "smoke")

    assert main(["smoke", "--max-usd", "1", "question_sport"]) == 1

    out = capsys.readouterr().out
    assert "question_sport v2 (typesafe/jev-1.13)" in out
    assert "FAIL bench: the call failed" in out


def test_the_committed_smoke_set_has_five_labelled_cases_and_the_abstain_case() -> None:
    smoke_set = read_smoke_set(QUESTION_SPORT_ID, smoke_root=_REPO_SMOKE)
    raw = yaml.safe_load((_REPO_SMOKE / "question_sport.yaml").read_text())

    assert len(smoke_set.cases) >= 5
    labels = {case["expected_output"]["sport"] for case in raw["cases"]}
    assert labels >= {"gym", "climbing", "cycling", NO_SPORT}
    plan_labels = [case["expected_output"].get("about_plan", False) for case in raw["cases"]]
    assert plan_labels.count(True) >= 3
    assert False in plan_labels
    leaves = [case["expected_output"].get("leaves_plan") for case in raw["cases"]]
    assert (leaves.count(True), leaves.count(False)) >= (2, 2)
