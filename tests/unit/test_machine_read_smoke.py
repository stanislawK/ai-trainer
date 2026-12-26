"""`gym.machine_read` smoke runner and committed smoke set (ADR-0034, ADR-0037, #680)."""

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import yaml
from PIL import Image
from pydantic_ai import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, models
from pydantic_ai.messages import BinaryContent, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.machine_read_smoke import run_machine_read_smoke
from ai_trainer.llm.evals.smoke import SmokeError, read_smoke_set
from ai_trainer.llm.machine_read import MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.settings import Settings

_REPO = Path(__file__).parents[2]
_PROMPTS = _REPO / "src" / "ai_trainer" / "llm" / "prompts"
_SMOKE = _REPO / "evals" / "smoke"


def _registry() -> PromptRegistry:
    return build_prompt_registry(_PROMPTS, default_sport_registry())


def _jpeg_bytes(color: tuple[int, int, int] = (40, 80, 120)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "JPEG")
    return buf.getvalue()


def _write_case(
    smoke_root: Path,
    cases: list[dict[str, Any]],
    *,
    create_photos: bool = True,
) -> None:
    photo_dir = smoke_root / MACHINE_READ_TEMPLATE_ID
    photo_dir.mkdir(parents=True, exist_ok=True)
    if create_photos:
        for case in cases:
            photo = case.get("metadata", {}).get("photo")
            if isinstance(photo, str) and not photo.startswith(".."):
                target = smoke_root / photo
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(_jpeg_bytes())
    (smoke_root / f"{MACHINE_READ_TEMPLATE_ID}.yaml").write_text(
        yaml.safe_dump({"name": MACHINE_READ_TEMPLATE_ID, "cases": cases}, sort_keys=False)
    )


def _scripted(
    responses: dict[int, dict[str, Any]],
    *,
    fail_on: set[int] | None = None,
) -> tuple[FunctionModel, list[list[Any]]]:
    seen: list[list[Any]] = []
    call_idx = 0

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_idx
        idx = call_idx
        call_idx += 1
        request = messages[0]
        assert isinstance(request, ModelRequest)
        seen.append([part.content for part in request.parts if isinstance(part, UserPromptPart)])
        if fail_on and idx in fail_on:
            raise RuntimeError("upstream error")
        [tool] = [t.name for t in info.output_tools]
        return ModelResponse(parts=[ToolCallPart(tool, responses[idx])])

    return FunctionModel(reply), seen


def _precor_case(photo: str = "gym.machine_read/precor.jpg") -> dict[str, Any]:
    return {
        "name": "precor fts glide placard",
        "inputs": {"prompt": "", "deps": {}},
        "metadata": {
            "photo": photo,
            "expect": {
                "is_machine": True,
                "kind_any": ["functional trainer", "cable crossover"],
                "brand": "Precor",
                "model": "FTS Glide",
                "exercises_any": ["chest press", "cable row"],
            },
        },
    }


def _leg_press_case() -> dict[str, Any]:
    return {
        "name": "unbranded plate-less leg press",
        "inputs": {"prompt": "", "deps": {}},
        "metadata": {
            "photo": "gym.machine_read/leg-press.jpg",
            "expect": {
                "is_machine": True,
                "kind_any": ["leg press"],
                "brand": None,
                "model": None,
                "exercises_any": ["leg press"],
            },
        },
    }


def _bench_case() -> dict[str, Any]:
    return {
        "name": "plain weight bench",
        "inputs": {"prompt": "", "deps": {}},
        "metadata": {
            "photo": "gym.machine_read/bench.jpg",
            "expect": {
                "is_machine": False,
                "kind_any": [],
                "brand": None,
                "model": None,
                "exercises_any": [],
            },
        },
    }


@pytest.fixture
def _allow_fake_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


@pytest.mark.usefixtures("_allow_fake_models")
async def test_machine_read_smoke_passes_valid_readings_and_fails_mismatches(
    tmp_path: Path,
) -> None:
    """AC 1: valid readings pass (case/hyphen/suffix-normalized), mismatches and failures fail."""
    cases = [
        _precor_case(),
        {
            **_precor_case("gym.machine_read/precor-wrong-kind.jpg"),
            "name": "wrong kind hedge",
        },
        {
            **_precor_case("gym.machine_read/precor-wrong-brand-model.jpg"),
            "name": "wrong brand and model",
        },
        {
            **_precor_case("gym.machine_read/precor-bad-desc.jpg"),
            "name": "forbidden load in description",
        },
        {
            **_precor_case("gym.machine_read/precor-empty-desc.jpg"),
            "name": "empty description",
        },
        {
            **_precor_case("gym.machine_read/precor-wrong-ex.jpg"),
            "name": "wrong likely exercise",
        },
        {
            **_precor_case("gym.machine_read/precor-call-fail.jpg"),
            "name": "call fails",
        },
    ]
    _write_case(tmp_path, cases)
    smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
    valid = {
        "is_machine": True,
        "kind": "Functional-Trainer Machine",
        "brand": "PRECOR",
        "model": "FTS-Glide",
        "description": "Dual-pulley functional trainer with shroud placard.",
        "likely_exercises": ["Standing Chest Press", "Biceps Curl"],
    }
    model, seen = _scripted(
        {
            0: valid,
            1: {**valid, "kind": "functional trainer or squat rack"},
            2: {**valid, "brand": "Matrix", "model": None},
            3: {**valid, "description": "Functional trainer with 50 kg loaded and pin at 4."},
            4: {**valid, "description": "   "},
            5: {**valid, "likely_exercises": ["Treadmill Run"]},
        },
        fail_on={6},
    )

    results = await run_machine_read_smoke(
        smoke_set,
        model,
        registry=_registry(),
        version=MACHINE_READ_VERSION,
        smoke_root=tmp_path,
    )

    assert [r.name for r in results] == [c["name"] for c in cases]
    assert results[0].passed is True
    assert all(not r.passed for r in results[1:])
    assert "kind" in results[1].detail
    assert "brand" in results[2].detail
    assert "model" in results[2].detail
    assert "forbidden" in results[3].detail
    assert "empty description" in results[4].detail
    assert "likely_exercises" in results[5].detail
    assert "the call failed" in results[6].detail
    assert isinstance(seen[0][0][0], BinaryContent)
    assert seen[0][0][0].media_type == "image/jpeg"


@pytest.mark.usefixtures("_allow_fake_models")
async def test_smoke_grader_rejects_invented_brand_or_model_on_unbranded_leg_press(
    tmp_path: Path,
) -> None:
    """AC 2: unbranded/plate-less leg press passes with null brand/model and fails if invented."""
    _write_case(
        tmp_path,
        [
            _leg_press_case(),
            {**_leg_press_case(), "name": "invented brand"},
            {**_leg_press_case(), "name": "invented placard model"},
            {**_leg_press_case(), "name": "wrong is_machine false"},
        ],
    )
    smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
    model, _ = _scripted(
        {
            0: {
                "is_machine": True,
                "kind": "leg press",
                "brand": None,
                "model": None,
                "description": "White 45-degree leg press with angled footplate.",
                "likely_exercises": ["45-Degree Leg Press"],
            },
            1: {
                "is_machine": True,
                "kind": "leg press",
                "brand": "Technogym",
                "model": None,
                "description": "White leg press.",
                "likely_exercises": ["Leg Press"],
            },
            2: {
                "is_machine": True,
                "kind": "leg press",
                "brand": None,
                "model": "Plate Loaded Leg Press",
                "description": "White leg press.",
                "likely_exercises": ["Leg Press"],
            },
            3: {"is_machine": False},
        }
    )

    results = await run_machine_read_smoke(
        smoke_set,
        model,
        registry=_registry(),
        version=MACHINE_READ_VERSION,
        smoke_root=tmp_path,
    )

    assert results[0].passed is True
    assert results[1].passed is False
    assert "invented brand" in results[1].detail
    assert results[2].passed is False
    assert "invented model" in results[2].detail
    assert results[3].passed is False
    assert "is_machine" in results[3].detail


@pytest.mark.usefixtures("_allow_fake_models")
async def test_smoke_grader_verifies_non_machine_bench_returns_is_machine_false(
    tmp_path: Path,
) -> None:
    """AC 3: bench without machine passes when is_machine=false and fails when true."""
    _write_case(
        tmp_path,
        [
            _bench_case(),
            {**_bench_case(), "name": "false positive machine"},
        ],
    )
    smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
    model, _ = _scripted(
        {
            0: {
                "is_machine": False,
                "kind": "weight bench",
                "brand": "Matrix",
                "model": None,
                "description": "Plain bench.",
                "likely_exercises": ["Bench Press"],
            },
            1: {
                "is_machine": True,
                "kind": "weight bench",
                "brand": "Matrix",
                "model": None,
                "description": "Adjustable bench.",
                "likely_exercises": ["Bench Press"],
            },
        }
    )

    results = await run_machine_read_smoke(
        smoke_set,
        model,
        registry=_registry(),
        version=MACHINE_READ_VERSION,
        smoke_root=tmp_path,
    )

    assert results[0].passed is True
    assert results[1].passed is False
    assert "is_machine" in results[1].detail


@pytest.mark.parametrize(
    ("bad_case", "create_photos", "match"),
    [
        (_precor_case("../outside.jpg"), False, "inside"),
        (_precor_case("gym.machine_read/missing.jpg"), False, "missing"),
        ({"name": "bad", "inputs": {"prompt": "", "deps": {}}, "metadata": {}}, False, "photo"),
        (
            {
                "name": "bad expect",
                "inputs": {"prompt": "", "deps": {}},
                "metadata": {
                    "photo": "gym.machine_read/p.jpg",
                    "expect": {"is_machine": True, "kind_any": [], "exercises_any": ["squat"]},
                },
            },
            True,
            "kind_any",
        ),
        (
            {
                "name": "bad non machine expect",
                "inputs": {"prompt": "", "deps": {}},
                "metadata": {
                    "photo": "gym.machine_read/p.jpg",
                    "expect": {"is_machine": False, "brand": "Matrix"},
                },
            },
            True,
            "non-machine",
        ),
        (
            {
                "name": "bad regex",
                "inputs": {"prompt": "", "deps": {}},
                "metadata": {
                    "photo": "gym.machine_read/p.jpg",
                    "expect": {
                        "is_machine": True,
                        "kind_any": ["leg press"],
                        "exercises_any": ["leg press"],
                        "description_forbids": ["[unclosed"],
                    },
                },
            },
            True,
            "unterminated",
        ),
    ],
    ids=["traversal", "missing-file", "malformed", "empty-kind", "non-machine-brand", "bad-regex"],
)
async def test_bad_smoke_cases_fail_before_calling_model(
    tmp_path: Path,
    bad_case: dict[str, Any],
    create_photos: bool,
    match: str,
) -> None:
    _write_case(tmp_path, [bad_case], create_photos=create_photos)
    smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
    model, seen = _scripted({})

    with pytest.raises(SmokeError, match=match):
        await run_machine_read_smoke(
            smoke_set,
            model,
            registry=_registry(),
            version=MACHINE_READ_VERSION,
            smoke_root=tmp_path,
        )

    assert seen == []


async def test_non_jpeg_smoke_photo_is_refused_before_model_call(tmp_path: Path) -> None:
    png_buf = BytesIO()
    Image.new("RGB", (16, 16), (0, 0, 0)).save(png_buf, "PNG")
    for raw in (b"not a jpeg", png_buf.getvalue()):
        _write_case(tmp_path, [_precor_case()], create_photos=False)
        photo = tmp_path / "gym.machine_read" / "precor.jpg"
        photo.write_bytes(raw)
        smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
        model, seen = _scripted({})

        with pytest.raises(SmokeError, match="JPEG"):
            await run_machine_read_smoke(
                smoke_set,
                model,
                registry=_registry(),
                version=MACHINE_READ_VERSION,
                smoke_root=tmp_path,
            )

        assert seen == []


def test_committed_machine_read_smoke_set_valid_and_photos_stripped() -> None:
    """AC 1 & ADR-0037 invariant 1: committed smoke YAML has 8 stripped <=1024px JPEGs."""
    versions = cli_module._active_versions(default_sport_registry())
    smoke_set = read_smoke_set(
        MACHINE_READ_TEMPLATE_ID, smoke_root=_SMOKE, known_templates=versions
    )
    assert smoke_set.has_judge is False
    assert len(smoke_set.cases) == 7

    photo_paths: list[str] = []
    expects: list[dict[str, Any]] = []
    for case in smoke_set.cases:
        assert case.metadata is not None
        photo_rel = str(case.metadata["photo"])
        photo_paths.append(photo_rel)
        photo_file = (_SMOKE / photo_rel).resolve()
        assert photo_file.is_relative_to((_SMOKE / MACHINE_READ_TEMPLATE_ID).resolve())
        assert photo_file.is_file()
        with Image.open(photo_file) as img:
            assert img.format == "JPEG", photo_rel
            assert max(img.size) <= 1024, photo_rel
            assert not img.getexif(), photo_rel
            assert "exif" not in img.info, photo_rel
            assert "icc_profile" not in img.info, photo_rel
        expect = case.metadata["expect"]
        assert isinstance(expect, dict)
        expects.append(expect)

    assert len(set(photo_paths)) == 7
    # AC 2: plate-less / unbranded leg press case
    assert any(
        e["is_machine"] is True
        and "leg press" in e["kind_any"]
        and e.get("brand") is None
        and e.get("model") is None
        for e in expects
    )
    # AC 3: bench without machine case
    assert any(e["is_machine"] is False for e in expects)


def test_cli_runs_machine_read_smoke_with_settings_model_and_preferences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 1: CLI resolves Settings model/preferences/effort and routes smoke to template runner."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    for key in (
        "MACHINE_READ_MODEL",
        "MACHINE_READ_PROVIDER_PREFERENCES",
        "MACHINE_READ_REASONING_EFFORT",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)
    registry = _registry()
    versions = cli_module._active_versions(default_sport_registry())
    assert versions[MACHINE_READ_TEMPLATE_ID] == MACHINE_READ_VERSION

    decision_runners, template_runners = cli_module._own_runners(settings, registry, versions, None)
    assert MACHINE_READ_TEMPLATE_ID not in decision_runners
    assert MACHINE_READ_TEMPLATE_ID in template_runners

    template = registry.get(MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION)
    model = cli_module._model_under_test(
        template,
        settings,
        model_override=None,
        provider=OpenRouterProvider(api_key="test-key"),
    )
    assert isinstance(model, OpenRouterModel)
    assert model.model_name == "z-ai/glm-5.3-flash"
    assert (model.settings or {}).get("openrouter_reasoning") == {"effort": "low"}
    assert (model.settings or {}).get("openrouter_provider") == {
        "only": ["wafer/us", "parasail/fp8"],
        "sort": "latency",
        "allow_fallbacks": True,
    }

    override = cli_module._model_under_test(
        template,
        settings,
        model_override="google/gemini-3.1-flash-lite-image",
        provider=OpenRouterProvider(api_key="test-key"),
    )
    assert override.model_name == "google/gemini-3.1-flash-lite-image"
    assert "openrouter_provider" not in (override.settings or {})
    assert (override.settings or {}).get("openrouter_reasoning") == {"effort": "low"}

    # Verify CLI smoke entrypoint invokes run_machine_read_smoke end-to-end with scripted model.
    _write_case(tmp_path / "smoke", [_bench_case()])
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    scripted, _ = _scripted({0: {"is_machine": False}})
    captured_models: list[str] = []

    def fake_model_under_test(
        tmpl: Any, st: Settings, *, model_override: str | None, provider: OpenRouterProvider
    ) -> Any:
        captured_models.append(tmpl.id)
        return scripted

    monkeypatch.setattr(cli_module, "_model_under_test", fake_model_under_test)
    exit_code = cli_module.main(["smoke", "--max-usd", "1", MACHINE_READ_TEMPLATE_ID])

    assert exit_code == 0
    assert captured_models == [MACHINE_READ_TEMPLATE_ID]


@pytest.mark.usefixtures("_allow_fake_models")
async def test_machine_read_smoke_timeout_fails_hung_case_and_continues(tmp_path: Path) -> None:
    import asyncio

    _write_case(
        tmp_path,
        [
            {**_bench_case(), "name": "hung"},
            {**_bench_case(), "name": "fast"},
        ],
    )
    smoke_set = read_smoke_set(MACHINE_READ_TEMPLATE_ID, smoke_root=tmp_path)
    calls = 0

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(5.0)
        return ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={"is_machine": False})]
        )

    results = await run_machine_read_smoke(
        smoke_set,
        FunctionModel(respond),
        registry=_registry(),
        version=MACHINE_READ_VERSION,
        smoke_root=tmp_path,
        timeout_seconds=0.3,
    )

    assert [r.name for r in results] == ["hung", "fast"]
    assert not results[0].passed
    assert "timed out after 0.3s" in results[0].detail
    assert results[1].passed, results[1].detail
