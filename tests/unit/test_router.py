"""The `router` template: intents, deps and sport options (ADR-0008, ticket #80)."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai import ModelMessage, ModelResponse, TextPart, ToolCallPart, UnexpectedModelBehavior
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.domain.conversation import INTENT_KINDS
from ai_trainer.domain.sports.base import SportPlugin
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import PromptTemplate, PromptTemplateVariableError
from ai_trainer.llm.router import (
    ACTIVE_ROUTER_VERSION,
    ROUTER_TEMPLATE_ID,
    ChatTurn,
    RouterDeps,
    build_router_deps,
    recent_turns,
    router_output_type,
    router_template,
)

# v1 and v2 route with a union discriminated on `kind`; v3 with one flat intent (ADR-0026 step 7);
# v4 with the same flat intent whose `sport` the model must write, null but on a log (#577).
_EVERY_SHAPE = pytest.mark.parametrize("version", [2, 3, 4])
_FLAT_VERSION = 3
_REQUIRED_SPORT_VERSION = 4

_PROMPTS_ROOT = Path(__file__).parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_FIXTURES_ROOT = Path(__file__).parent.parent / "fixtures" / "prompts"


def _fourth_sport_registry() -> SportRegistry:
    return SportRegistry(
        [
            *default_sport_registry().all(),
            SportPlugin(id="running", label_key="sport.running.label", icon="footprints"),
        ]
    )


def _deps(**overrides: Any) -> RouterDeps:
    values: dict[str, Any] = {
        "message": "Did 5x5 squats at 100 kg",
        "history": [],
        "athlete_sports": ["gym"],
        "today": "2026-09-30",
        "now_local": "2026-09-30T18:00:00+02:00",
        "timezone": "Europe/Warsaw",
    }
    return RouterDeps.model_validate(values | overrides)


def test_every_adr_0008_intent_kind_is_declared() -> None:
    assert INTENT_KINDS == (
        "log_session",
        "edit_session",
        "ask_training_question",
        "request_plan",
        "adjust_plan",
        "request_report",
        "update_profile",
        "wellbeing_or_injury",
        "chitchat",
        "unclear",
    )


@_EVERY_SHAPE
def test_output_accepts_a_mixed_log_and_question(version: int) -> None:
    output_type = router_output_type(default_sport_registry(), version=version)

    output = output_type.model_validate(
        {
            "intents": [
                {"kind": "log_session", "sport": "climbing", "confidence": 0.9, "span": "did 6A"},
                {"kind": "ask_training_question", "confidence": 0.8, "span": "is that hard?"},
            ]
        }
    )

    assert [intent.kind for intent in output.intents] == ["log_session", "ask_training_question"]  # type: ignore[attr-defined]


@_EVERY_SHAPE
def test_output_rejects_an_unknown_intent_kind(version: int) -> None:
    output_type = router_output_type(default_sport_registry(), version=version)

    with pytest.raises(ValidationError):
        output_type.model_validate(
            {"intents": [{"kind": "book_a_flight", "confidence": 0.9, "span": "book me a flight"}]}
        )


@_EVERY_SHAPE
def test_output_rejects_an_empty_intent_list(version: int) -> None:
    with pytest.raises(ValidationError):
        router_output_type(default_sport_registry(), version=version).model_validate(
            {"intents": []}
        )


def test_every_v2_intent_names_its_kind_before_its_span_and_confidence() -> None:
    schema = router_output_type(default_sport_registry(), version=2).model_json_schema()

    for name, variant in schema["$defs"].items():
        fields = list(variant["properties"])
        assert fields[0] == "kind", name
        assert fields[-1] == "confidence", name
    assert list(schema["$defs"]["LogSessionIntent"]["properties"]) == [
        "kind",
        "sport",
        "span",
        "confidence",
    ]


def test_the_router_allows_two_output_retries() -> None:
    assert router_template(default_sport_registry()).output_retries == 2


async def test_the_agent_rejects_and_retries_an_unknown_intent_kind_twice() -> None:
    registry = PromptRegistry(root=_PROMPTS_ROOT)
    registry.register(router_template(default_sport_registry()))
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)
    calls = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {"intents": [{"kind": "zzz", "confidence": 0.9, "span": "x"}]},
                )
            ]
        )

    with pytest.raises(UnexpectedModelBehavior):
        await agent.run("x", deps=_deps(), model=FunctionModel(respond))

    assert calls == 3


@_EVERY_SHAPE
@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_output_rejects_a_confidence_outside_zero_to_one(version: int, confidence: float) -> None:
    output_type = router_output_type(default_sport_registry(), version=version)

    with pytest.raises(ValidationError):
        output_type.model_validate(
            {"intents": [{"kind": "chitchat", "confidence": confidence, "span": "hi"}]}
        )


@_EVERY_SHAPE
def test_output_rejects_a_log_session_without_a_sport_from_the_registry(version: int) -> None:
    output_type = router_output_type(default_sport_registry(), version=version)

    with pytest.raises(ValidationError):
        output_type.model_validate(
            {"intents": [{"kind": "log_session", "sport": "running", "confidence": 1, "span": "x"}]}
        )
    with pytest.raises(ValidationError):
        output_type.model_validate(
            {"intents": [{"kind": "log_session", "confidence": 1, "span": "x"}]}
        )


@_EVERY_SHAPE
def test_a_fourth_sport_reaches_the_router_options_without_a_template_edit(version: int) -> None:
    payload = {
        "intents": [{"kind": "log_session", "sport": "running", "confidence": 0.9, "span": "10k"}]
    }

    with pytest.raises(ValidationError):
        router_output_type(default_sport_registry(), version=version).model_validate(payload)
    output = router_output_type(_fourth_sport_registry(), version=version).model_validate(payload)

    assert output.intents[0].sport == "running"  # type: ignore[attr-defined]
    output_type = router_template(_fourth_sport_registry(), version=version).output_type
    assert not isinstance(output_type, tuple)
    schema = output_type.model_json_schema()
    assert "running" in str(schema)


async def test_the_fourth_sport_is_part_of_the_schema_the_model_is_given() -> None:
    registry = PromptRegistry(root=_PROMPTS_ROOT)
    registry.register(router_template(_fourth_sport_registry()))
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)
    seen: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(info.output_tools))
        return ModelResponse(parts=[TextPart("{}")])

    with pytest.raises(Exception):  # noqa: B017, PT011 -- the scripted reply is not valid output
        await agent.run("x", deps=_deps(), model=FunctionModel(respond))

    assert "running" in seen[0]


def test_the_router_agent_builds_from_the_real_template_file() -> None:
    registry = PromptRegistry(root=_PROMPTS_ROOT)
    registry.register(router_template(default_sport_registry()))

    agent = registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)

    assert agent is not None


def test_a_router_variable_missing_from_the_deps_model_fails_the_build() -> None:
    class _NarrowDeps(BaseModel):
        message: str

    narrowed = PromptTemplate(
        id="broken",
        version=1,
        locale="en",
        deps_type=_NarrowDeps,
        output_type=router_output_type(default_sport_registry()),
        model_settings_key="router_model",
    )
    registry = PromptRegistry(root=_FIXTURES_ROOT)
    registry.register(narrowed)

    with pytest.raises(PromptTemplateVariableError):
        registry.build_agent("broken", 1)


def test_a_typo_in_the_real_router_template_fails_the_build(tmp_path: Path) -> None:
    root = tmp_path / "prompts"
    shutil.copytree(_PROMPTS_ROOT, root)
    body = root / ROUTER_TEMPLATE_ID / f"v{ACTIVE_ROUTER_VERSION}.en.md"
    body.write_text(body.read_text().replace("{{message}}", "{{mesage}}"))
    registry = PromptRegistry(root=root)
    registry.register(router_template(default_sport_registry()))

    with pytest.raises(PromptTemplateVariableError):
        registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)


def test_the_router_template_reads_its_model_from_the_router_model_setting() -> None:
    assert router_template(default_sport_registry()).model_settings_key == "router_model"


def test_the_router_template_reads_its_upstream_from_the_router_provider_setting() -> None:
    assert (
        router_template(default_sport_registry()).provider_settings_key
        == "router_provider_preferences"
    )


def test_the_router_template_reads_its_reasoning_effort_from_settings() -> None:
    template = router_template(default_sport_registry())

    assert template.reasoning_effort_settings_key == "router_reasoning_effort"


async def test_the_rendered_instructions_carry_history_sports_and_time() -> None:
    registry = PromptRegistry(root=_PROMPTS_ROOT)
    registry.register(router_template(default_sport_registry()))
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)
    seen: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(messages[0].instructions))  # type: ignore[union-attr]
        return ModelResponse(parts=[TextPart("{}")])

    deps = _deps(
        history=[{"role": "user", "text": "Went bouldering"}],
        athlete_sports=["climbing", "gym"],
    )
    with pytest.raises(Exception):  # noqa: B017, PT011 -- the scripted reply is not valid output
        await agent.run(deps.message, deps=deps, model=FunctionModel(respond))

    rendered = seen[0]
    for expected in ("Went bouldering", "climbing", "Europe/Warsaw", "2026-09-30"):
        assert expected in rendered


def test_recent_turns_keeps_the_last_n_in_order() -> None:
    turns = [ChatTurn(role="user", text=str(index)) for index in range(15)]

    assert [turn.text for turn in recent_turns(turns, limit=10)] == [str(i) for i in range(5, 15)]
    assert recent_turns(turns[:3], limit=10) == turns[:3]


def test_build_router_deps_resolves_today_and_now_local_in_the_user_timezone() -> None:
    now = datetime(2026, 9, 30, 22, 30, tzinfo=UTC)  # already 00:30 on 1 Oct in Warsaw

    deps = build_router_deps(
        message="hi",
        history=[ChatTurn(role="user", text=str(index)) for index in range(12)],
        athlete_sports=["gym"],
        now=now,
        timezone="Europe/Warsaw",
        history_turns=10,
    )

    assert deps.today.isoformat() == "2026-10-01"
    assert deps.now_local.isoformat() == "2026-10-01T00:30:00+02:00"
    assert deps.timezone == "Europe/Warsaw"
    assert [turn.text for turn in deps.history] == [str(index) for index in range(2, 12)]
    assert deps.athlete_sports == ["gym"]


def test_the_active_router_version_is_seven() -> None:
    assert ACTIVE_ROUTER_VERSION == 7
    assert router_template(default_sport_registry()).version == ACTIVE_ROUTER_VERSION


def test_an_earlier_router_version_can_still_be_built_for_comparison() -> None:
    assert router_template(default_sport_registry(), version=1).version == 1


def test_the_prompt_registry_holds_every_router_version_with_a_body() -> None:
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())

    for version in (1, 2, 3, 4, 5, 6, 7):
        assert registry.get(ROUTER_TEMPLATE_ID, version).version == version
        assert registry.build_agent(ROUTER_TEMPLATE_ID, version) is not None


def test_the_router_samples_at_temperature_zero_so_a_message_routes_the_same_way_twice() -> None:
    assert router_template(default_sport_registry()).temperature == 0


def test_the_eval_agent_carries_the_templates_temperature() -> None:
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())

    agent = registry.build_agent(ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)

    assert isinstance(agent.model_settings, dict)
    assert agent.model_settings.get("temperature") == 0


def test_v3_offers_every_intent_kind_in_one_intent_object() -> None:
    """One object with a `kind` enum replaces the ten near-identical `$defs` (ADR-0026 step 7)."""
    schema = router_output_type(default_sport_registry(), version=_FLAT_VERSION).model_json_schema()

    assert list(schema["$defs"]) == ["Intent"]
    intent = schema["$defs"]["Intent"]
    assert list(intent["properties"]) == ["kind", "sport", "span", "confidence"]
    assert intent["properties"]["kind"]["enum"] == list(INTENT_KINDS)
    assert sorted(intent["required"]) == ["confidence", "kind", "span"]
    sport_ids = [plugin.id for plugin in default_sport_registry().all()]
    assert {"enum": sport_ids, "type": "string"} in intent["properties"]["sport"]["anyOf"]


@pytest.mark.parametrize("sport", [None, "climbing", "running"])
def test_v3_ignores_the_sport_of_any_kind_but_log_session(sport: str | None) -> None:
    output = router_output_type(default_sport_registry(), version=_FLAT_VERSION).model_validate(
        {"intents": [{"kind": "chitchat", "sport": sport, "confidence": 0.9, "span": "hi"}]}
    )

    assert output.intents[0].sport is None  # type: ignore[attr-defined]


def test_v3_rejects_a_log_session_whose_sport_is_null() -> None:
    with pytest.raises(ValidationError, match="log_session needs its sport"):
        router_output_type(default_sport_registry(), version=_FLAT_VERSION).model_validate(
            {"intents": [{"kind": "log_session", "sport": None, "confidence": 1, "span": "x"}]}
        )


def test_v3_rejects_an_intent_that_is_not_an_object() -> None:
    with pytest.raises(ValidationError):
        router_output_type(default_sport_registry(), version=_FLAT_VERSION).model_validate(
            {"intents": ["chitchat"]}
        )


async def test_v3_retries_a_log_session_without_a_sport() -> None:
    registry = PromptRegistry(root=_PROMPTS_ROOT)
    registry.register(router_template(default_sport_registry(), version=_FLAT_VERSION))
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, _FLAT_VERSION)
    replies = [
        {"kind": "log_session", "confidence": 0.9, "span": "5x5"},
        {"kind": "log_session", "sport": "gym", "confidence": 0.9, "span": "5x5"},
    ]
    calls = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        intent = replies[calls]
        calls += 1
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"intents": [intent]})])

    result = await agent.run("x", deps=_deps(), model=FunctionModel(respond))

    assert calls == 2
    assert result.output.intents[0].sport == "gym"  # type: ignore[union-attr]


async def test_v3_instructions_carry_no_persona() -> None:
    """The router never writes to the athlete, so v3 does without the persona, in the app and in
    evals alike (ADR-0026 step 6). v2 keeps it, so the comparison runs v2 as it was."""
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    persona_line = registry.load_persona().splitlines()[0]
    seen: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(messages[0].instructions))  # type: ignore[union-attr]
        return ModelResponse(parts=[TextPart("{}")])

    agent = registry.build_agent(ROUTER_TEMPLATE_ID, _FLAT_VERSION)
    with pytest.raises(UnexpectedModelBehavior):
        await agent.run("x", deps=_deps(), model=FunctionModel(respond))

    assert router_template(default_sport_registry(), version=_FLAT_VERSION).persona is False
    assert persona_line not in seen[0]
    assert persona_line not in registry.render_instructions(ROUTER_TEMPLATE_ID, 3, _deps())
    assert persona_line in registry.render_instructions(ROUTER_TEMPLATE_ID, 2, _deps())


def test_two_v3_renders_share_the_static_prefix() -> None:
    """Every rule comes before the first dynamic part, so the static prefix can be cached
    (ADR-0026 step 6); the date, sports, history and message come last."""
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    first = registry.render_instructions(
        ROUTER_TEMPLATE_ID,
        _FLAT_VERSION,
        _deps(history=[{"role": "user", "text": "Went bouldering"}], athlete_sports=["climbing"]),
    )
    second = registry.render_instructions(
        ROUTER_TEMPLATE_ID,
        _FLAT_VERSION,
        _deps(message="and 2 more", today="2026-10-01", now_local="2026-10-01T08:00:00+02:00"),
    )

    dynamic_start = first.index("Today is")
    assert second.index("Today is") == dynamic_start
    assert first[:dynamic_start] == second[:dynamic_start]
    static, dynamic = first[:dynamic_start], first[dynamic_start:]
    for heading in ("## Intents", "## Rules"):
        assert heading in static
    for value in ("Went bouldering", "climbing", "Did 5x5 squats at 100 kg", "2026-09-30"):
        assert value in dynamic


def test_v3_schema_is_unchanged() -> None:
    """v3 has a committed baseline, so its schema keeps `sport` optional (ADR-0008 invariant 2)."""
    schema = router_output_type(default_sport_registry(), version=_FLAT_VERSION).model_json_schema()

    intent = schema["$defs"]["Intent"]
    assert "sport" not in intent["required"]
    assert intent["properties"]["sport"]["default"] is None


def test_v4_schema_requires_sport_on_every_intent() -> None:
    """The model must write `sport`, null for anything but a log, so it can't leave a gym log's
    sport out (#577)."""
    schema = router_output_type(
        default_sport_registry(), version=_REQUIRED_SPORT_VERSION
    ).model_json_schema()

    intent = schema["$defs"]["Intent"]
    assert list(intent["properties"]) == ["kind", "sport", "span", "confidence"]
    assert sorted(intent["required"]) == ["confidence", "kind", "span", "sport"]
    assert "default" not in intent["properties"]["sport"]
    sport_ids = [plugin.id for plugin in default_sport_registry().all()]
    assert intent["properties"]["sport"]["anyOf"] == [
        {"enum": sport_ids, "type": "string"},
        {"type": "null"},
    ]


def test_v4_rejects_a_log_session_whose_sport_is_null() -> None:
    with pytest.raises(ValidationError, match="log_session needs its sport"):
        router_output_type(
            default_sport_registry(), version=_REQUIRED_SPORT_VERSION
        ).model_validate(
            {"intents": [{"kind": "log_session", "sport": None, "confidence": 1, "span": "x"}]}
        )


def test_v4_accepts_a_gym_log_with_its_sport_and_a_question_with_sport_null() -> None:
    output = router_output_type(
        default_sport_registry(), version=_REQUIRED_SPORT_VERSION
    ).model_validate(
        {
            "intents": [
                {"kind": "log_session", "sport": "gym", "confidence": 0.9, "span": "3x10"},
                {"kind": "ask_training_question", "sport": None, "confidence": 0.9, "span": "?"},
            ]
        }
    )

    assert [intent.sport for intent in output.intents] == ["gym", None]  # type: ignore[attr-defined]


async def test_v4_retries_a_log_session_without_a_sport() -> None:
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, _REQUIRED_SPORT_VERSION)
    replies = [
        {"kind": "log_session", "confidence": 0.9, "span": "3x10 goblet squat"},
        {"kind": "log_session", "sport": None, "confidence": 0.9, "span": "3x10 goblet squat"},
        {"kind": "log_session", "sport": "gym", "confidence": 0.9, "span": "3x10 goblet squat"},
    ]
    calls = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        intent = replies[calls]
        calls += 1
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"intents": [intent]})])

    result = await agent.run(
        "x", deps=_deps(message="3x10 goblet squat"), model=FunctionModel(respond)
    )

    assert calls == 3
    assert result.output.intents[0].sport == "gym"  # type: ignore[union-attr]


def test_v4_body_is_v3_word_for_word() -> None:
    """The fix is in the schema, not the wording (#577)."""
    router_dir = _PROMPTS_ROOT / ROUTER_TEMPLATE_ID
    v3 = (router_dir / "v3.en.md").read_text(encoding="utf-8")
    assert (router_dir / "v4.en.md").read_text(encoding="utf-8") == v3


def test_router_v5_reads_indoor_machines_as_gym() -> None:
    """Indoor machines and classes are gym even with km or watts; outdoor rides stay cycling
    (#619)."""
    body = (_PROMPTS_ROOT / ROUTER_TEMPLATE_ID / "v5.en.md").read_text(encoding="utf-8")
    v4 = (_PROMPTS_ROOT / ROUTER_TEMPLATE_ID / "v4.en.md").read_text(encoding="utf-8")
    for machine in ("rower", "ski erg", "bike erg", "treadmill", "spin"):
        assert machine in body
        assert machine not in v4
    assert "outdoor" in body

    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, 5)
    assert agent is not None
    rendered = registry.render_instructions(
        ROUTER_TEMPLATE_ID, 5, _deps(message="bike erg 20 min", athlete_sports=["gym", "cycling"])
    )
    assert "bike erg 20 min" in rendered


def test_router_v6_renders_open_clarification_guidance_only_when_true() -> None:
    """v6 adds past-session copy and open-card correction guidance while leaving v5 untouched
    (ADR-0008 invariant 2, #954)."""
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    agent = registry.build_agent(ROUTER_TEMPLATE_ID, 6)
    assert agent is not None

    without_card = registry.render_instructions(
        ROUTER_TEMPLATE_ID, 6, _deps(message="For yesterday log the same session like on 6.11")
    )
    with_card = registry.render_instructions(
        ROUTER_TEMPLATE_ID,
        6,
        _deps(
            message="Not those - upper body excercises from 6th of November!",
            has_open_clarification=True,
        ),
    )

    assert "open choice card" not in without_card.lower()
    assert "open choice card" in with_card.lower()


def test_router_v7_names_climbing_drills_as_climbing_and_leaves_v6_untouched() -> None:
    """B56 (#984): the logs Jev declines, and those sent with an open card, reach this prompt."""
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    deps = _deps(message="Hangboard 5 x 10 s on 20 mm", athlete_sports=["climbing", "gym"])

    before, after = (
        " ".join(registry.render_instructions(ROUTER_TEMPLATE_ID, version, deps).split())
        for version in (6, 7)
    )

    drills = "Hangboard, campus board and wall or board intervals such as 4x4s are climbing"
    assert drills not in before
    assert drills in after
    assert "pull-ups and weights are gym" in after
