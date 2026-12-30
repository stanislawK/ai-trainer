"""The `router_fast` smoke set (ADR-0034, ticket #436): `evals/smoke/router_fast.yaml` holds
messages labelled with the intents the fast path should take, or `null` when the LLM router should
decide. Each is graded on the route the app would take at the `Settings` thresholds. A fake
`DecisionModel` stands in for Jev (ADR-0013)."""

from pathlib import Path

import pytest
import yaml
from pydantic_ai import models

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.cli import main
from ai_trainer.llm.evals.router_fast_smoke import run_router_fast_smoke
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, read_smoke_set
from ai_trainer.llm.router_fast import ROUTER_FAST_ID, ROUTER_FAST_VERSION, RouterFastThresholds
from tests.unit.test_eval_router_fast import Answer, ScriptedJev

ROOT = Path(__file__).resolve().parents[2]
SMOKE_ROOT = ROOT / "evals" / "smoke"
THRESHOLDS = RouterFastThresholds(
    multi_request=0.3, intent=0.85, sport=0.9, plausible_floor=0.1, sport_question=0.8
)
SPORT_QUESTIONS = default_sport_registry().sure_log_questions()
_LOG = {"intent": ("log_session", 0.99), "sport": ("gym", 0.99)}
_GYM_LOG = [{"kind": "log_session", "sport": "gym"}]
_CLIMBING_LOG = [{"kind": "log_session", "sport": "climbing"}]
_EIGER_TRANSCRIPT = "evals/field/climbing/2026-12-27-eiger.md"
_EIGER_FAILED_PROMPTS = (
    "I am on eiger Wroclaw climbing gym for lead climbing",
    "Climbed vi, vi+ and vi.1 all os",
)
_MIN_CASES = 5
_MAX_CASES = 12


@pytest.fixture(autouse=True)
def _allow_fake_decision_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def _case(
    message: str,
    intents: list[dict[str, str]] | None,
    *,
    sports: tuple[str, ...] = ("gym", "cycling"),
) -> dict[str, object]:
    return {
        "name": message,
        "inputs": {"prompt": message, "deps": {"athlete_sports": list(sports)}},
        "expected_output": {"intents": intents},
    }


def _set(root: Path, *cases: dict[str, object]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{ROUTER_FAST_ID}.yaml").write_text(
        yaml.safe_dump({"name": ROUTER_FAST_ID, "cases": list(cases)}, sort_keys=False)
    )
    return root


async def _run(root: Path, answers: dict[str, Answer]) -> list[SmokeCaseResult]:
    smoke_set = read_smoke_set(
        ROUTER_FAST_ID, smoke_root=root, known_templates={ROUTER_FAST_ID: ROUTER_FAST_VERSION}
    )
    return await run_router_fast_smoke(
        smoke_set, ScriptedJev(answers), thresholds=THRESHOLDS, sport_questions=SPORT_QUESTIONS
    )


async def test_router_fast_smoke_grades_the_route_the_app_would_take(tmp_path: Path) -> None:
    root = _set(
        tmp_path,
        _case("two lifts", _GYM_LOG),
        _case("a lift and a question", None),
    )

    results = await _run(
        root,
        {
            "two lifts": (0.18, _LOG),
            "a lift and a question": (0.58, {**_LOG, "intent": ("ask_training_question", 0.86)}),
        },
    )

    assert [(result.name, result.passed) for result in results] == [
        ("two lifts", True),
        ("a lift and a question", True),
    ]


async def test_a_log_the_router_would_have_to_decide_fails_a_taken_label(tmp_path: Path) -> None:
    results = await _run(_set(tmp_path, _case("two lifts", _GYM_LOG)), {"two lifts": (0.31, _LOG)})

    [result] = results
    assert not result.passed
    assert "the LLM router" in result.detail


async def test_a_message_the_fast_path_takes_fails_a_router_label(tmp_path: Path) -> None:
    """The safety side: pain with a log must not be taken as the pain alone."""
    pain = {**_LOG, "intent": ("wellbeing_or_injury", 0.99)}

    results = await _run(
        _set(tmp_path, _case("squat, knee hurts", None)), {"squat, knee hurts": (0.2, pain)}
    )

    [result] = results
    assert not result.passed
    assert "wellbeing_or_injury" in result.detail


async def test_a_sure_log_with_a_split_sport_fails_a_router_label(tmp_path: Path) -> None:
    """`route_message` gives such a log the conversation's sport or a sport question, so a list
    of two sports' activities would lose one of them; it never reaches the LLM router."""
    split = {"intent": ("log_session", 0.99), "sport": ("gym", 0.6)}
    root = _set(tmp_path, _case("bench, squat and 3 boulders", None))

    results = await _run(root, {"bench, squat and 3 boulders": (0.2, split)})

    [result] = results
    assert not result.passed
    assert "one log, its sport asked" in result.detail


async def test_a_log_routed_to_the_wrong_sport_fails(tmp_path: Path) -> None:
    root = _set(tmp_path, _case("two lifts", _GYM_LOG))

    results = await _run(root, {"two lifts": (0.1, {**_LOG, "sport": ("cycling", 0.99)})})

    assert not results[0].passed


async def test_a_single_sport_athletes_log_is_routed_with_no_sport_question(tmp_path: Path) -> None:
    root = _set(tmp_path, _case("two lifts", _GYM_LOG, sports=("gym",)))

    results = await _run(root, {"two lifts": (0.18, {"intent": ("log_session", 0.99)})})

    assert results[0].passed


async def test_a_failing_call_fails_its_case_and_the_rest_still_run(tmp_path: Path) -> None:
    root = _set(tmp_path, _case("unscripted", _GYM_LOG), _case("two lifts", _GYM_LOG))

    results = await _run(root, {"two lifts": (0.18, _LOG)})

    assert [result.passed for result in results] == [False, True]
    assert "the call failed" in results[0].detail


@pytest.mark.parametrize(
    "broken",
    [
        {"name": "x", "inputs": {"prompt": "x", "deps": {}}, "expected_output": {"intents": None}},
        {
            "name": "x",
            "inputs": {"prompt": "x", "deps": {"athlete_sports": ["gym"]}},
            "expected_output": {},
        },
        {
            "name": "x",
            "inputs": {"prompt": "x", "deps": {"athlete_sports": ["gym"]}},
            "expected_output": {"intents": [{"kind": "not_a_kind"}]},
        },
    ],
    ids=["no sports", "no label", "unknown kind"],
)
async def test_a_malformed_case_is_refused_before_any_call(
    tmp_path: Path, broken: dict[str, object]
) -> None:
    jev = ScriptedJev({})
    smoke_set = read_smoke_set(
        ROUTER_FAST_ID,
        smoke_root=_set(tmp_path, broken),
        known_templates={ROUTER_FAST_ID: ROUTER_FAST_VERSION},
    )

    with pytest.raises(SmokeError, match=ROUTER_FAST_ID):
        await run_router_fast_smoke(
            smoke_set, jev, thresholds=THRESHOLDS, sport_questions=SPORT_QUESTIONS
        )

    assert jev.offered == {}


def test_main_runs_the_set_on_the_decision_model_and_never_reaches_a_real_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The wiring ran (settings, key, `TypeSafeModel`); the no-model-requests guard stops the
    call, which fails its case rather than reaching OpenRouter (ADR-0013)."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)
    _set(tmp_path / "smoke", _case("two lifts", _GYM_LOG))

    assert main(["smoke", "--max-usd", "1", ROUTER_FAST_ID, "--model", "typesafe/jev-1.13"]) == 1

    out = capsys.readouterr().out
    assert f"{ROUTER_FAST_ID} v{ROUTER_FAST_VERSION} (typesafe/jev-1.13)" in out
    assert "FAIL two lifts: the call failed" in out


# --- the committed set -------------------------------------------------------------------------


def test_committed_router_fast_smoke_set_reads() -> None:
    smoke_set = read_smoke_set(
        ROUTER_FAST_ID, smoke_root=SMOKE_ROOT, known_templates={ROUTER_FAST_ID: ROUTER_FAST_VERSION}
    )
    cases = yaml.safe_load((SMOKE_ROOT / f"{ROUTER_FAST_ID}.yaml").read_text())["cases"]
    labels = [case["expected_output"]["intents"] for case in cases]

    assert _MIN_CASES <= len(smoke_set.cases) <= _MAX_CASES
    assert smoke_set.known_gaps == {}
    assert not smoke_set.has_judge
    # Both sides of the threshold are guarded: taken logs, and messages left to the router.
    assert None in labels
    assert _GYM_LOG in labels
    # Real chats first (ADR-0034).
    assert any((case.metadata or {}).get("field") for case in smoke_set.cases)
    # Europe first (G15).
    assert any("przysiady" in case.inputs.prompt for case in smoke_set.cases)


def test_eiger_failed_messages_expect_climbing_on_router_fast() -> None:
    cases = yaml.safe_load((SMOKE_ROOT / f"{ROUTER_FAST_ID}.yaml").read_text())["cases"]
    sports = ("climbing", "gym", "cycling")
    # The opener is there twice, once for an athlete without climbing (#1022).
    by_prompt_and_sports = {
        (case["inputs"]["prompt"], tuple(case["inputs"]["deps"]["athlete_sports"])): case
        for case in cases
    }

    for prompt in _EIGER_FAILED_PROMPTS:
        assert (prompt, sports) in by_prompt_and_sports, prompt
        case = by_prompt_and_sports[prompt, sports]
        assert case["expected_output"]["intents"] == _CLIMBING_LOG
        assert (case.get("metadata") or {}).get("field") == _EIGER_TRANSCRIPT


def test_committed_router_fast_smoke_set_guards_field_provenance_and_limits() -> None:
    smoke_set = read_smoke_set(
        ROUTER_FAST_ID, smoke_root=SMOKE_ROOT, known_templates={ROUTER_FAST_ID: ROUTER_FAST_VERSION}
    )

    assert _MIN_CASES <= len(smoke_set.cases) <= _MAX_CASES
    field_cases = [case for case in smoke_set.cases if "field" in (case.metadata or {})]
    assert len(field_cases) >= 4
    for case in field_cases:
        metadata = case.metadata or {}
        assert metadata.get("review") != "pending", case.name
        transcript = ROOT / str(metadata["field"])
        assert transcript.is_file(), metadata["field"]
        text = transcript.read_text()
        assert "field-export" not in text, metadata["field"]
        assert case.inputs.prompt in text, case.name


async def test_a_sure_drill_is_graded_as_the_log_the_app_would_take(tmp_path: Path) -> None:
    """The grader asks the sports' own questions, as the app does (#984)."""
    split: Answer = (0.05, {"intent": ("log_session", 0.99), "sport": ("gym", 0.68)})
    smoke_set = read_smoke_set(
        ROUTER_FAST_ID,
        smoke_root=_set(
            tmp_path, _case("4x4s on the board", _CLIMBING_LOG, sports=("climbing", "gym"))
        ),
        known_templates={ROUTER_FAST_ID: ROUTER_FAST_VERSION},
    )
    jev = ScriptedJev({"4x4s on the board": split}, drills={"4x4s on the board": 0.93})

    [result] = await run_router_fast_smoke(
        smoke_set, jev, thresholds=THRESHOLDS, sport_questions=SPORT_QUESTIONS
    )

    assert (result.passed, result.detail) == (True, "")


_BOARD = "Did 4\u00d74s on the board"
_HANGBOARD = "Hangboard 5 x 10 s on 20 mm"


def test_the_committed_sets_hold_the_climbing_drill_cases() -> None:
    """B56 (#984): drills are climbing, pull-ups stay gym, and finger pain comes first."""

    def labels(smoke_id: str) -> dict[str, list[tuple[str, str | None]] | None]:
        cases = yaml.safe_load((SMOKE_ROOT / f"{smoke_id}.yaml").read_text())["cases"]
        assert len(cases) == 12
        return {
            case["inputs"]["prompt"]: None
            if (intents := case["expected_output"]["intents"]) is None
            else [(intent["kind"], intent.get("sport")) for intent in intents]
            for case in cases
        }

    fast, router = labels(ROUTER_FAST_ID), labels("router")
    climbing, pain = ("log_session", "climbing"), ("wellbeing_or_injury", None)

    assert fast[_BOARD] == [climbing]
    assert fast[_HANGBOARD] == router[_HANGBOARD] == [climbing]
    assert fast["Pull-ups 3x8"] == [("log_session", "gym")]
    assert fast[f"{_HANGBOARD}, my ring finger hurts"] is None
    assert router[f"{_HANGBOARD}, my ring finger hurts"] == [pain, climbing]
