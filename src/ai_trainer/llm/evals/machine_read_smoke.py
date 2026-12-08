"""The `gym.machine_read` smoke set (ADR-0034, ADR-0037, #680): each case holds a stripped
<=1024 px JPEG photo and code-graded expectations (no `LLMJudge`)."""

import re
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, UserContent
from pydantic_ai.models import Model

from ai_trainer.domain.sports.gym.machines import MachineReadDeps, MachineReading
from ai_trainer.domain.sports.gym.payload import MAX_MACHINE_DESCRIPTION
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, SmokeSet
from ai_trainer.llm.prompts.registry import PromptRegistry

_FORBIDDEN_DESCRIPTION_TERMS = (
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|kilos?|kilograms?|lbs?|pounds?|plates?|watts?)\b",
    r"\b(?:pin|level|incline|notch|slot|hole)\s*(?:at|on|#|is|:)?\s*\d+\b",
    r"\bweight\s+(?:is\s+|set\s+to\s+)?\d+\b",
    r"\b(?:person|people|man|men|woman|women|boy|girl|bystander|face|faces|selfie)\b",
)


class _Expect(BaseModel):
    is_machine: bool
    kind_any: list[str] = []
    brand: str | None = None
    model: str | None = None
    exercises_any: list[str] = []
    description_forbids: list[str] = []


class _Metadata(BaseModel):
    photo: str
    expect: _Expect


class _Case(BaseModel):
    name: str
    inputs: EvalCaseInputs
    metadata: _Metadata


def _norm_words(value: str) -> str:
    return " ".join(re.sub(r"[-_]+", " ", value.lower()).split())


def _norm_kind(value: str) -> str:
    return _norm_words(value).removesuffix(" machine").strip()


def _norm_id(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _read_jpeg(smoke_id: str, case_name: str, smoke_root: Path, rel_path: str) -> bytes:
    root = smoke_root.resolve()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root):
        raise SmokeError(f"{smoke_id}: case {case_name!r} photo {rel_path!r} is not inside root")
    if not target.is_file():
        raise SmokeError(f"{smoke_id}: case {case_name!r} photo {rel_path!r} is missing")
    data = target.read_bytes()
    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format
            image.load()
    except (OSError, SyntaxError, ValueError) as error:
        raise SmokeError(
            f"{smoke_id}: case {case_name!r} photo is not a readable JPEG: {error}"
        ) from error
    if image_format != "JPEG":
        raise SmokeError(f"{smoke_id}: case {case_name!r} photo must be JPEG")
    return data


def _validate_expect(smoke_id: str, case_name: str, expect: _Expect) -> None:
    if expect.is_machine:
        if not expect.kind_any or not expect.exercises_any:
            raise SmokeError(
                f"{smoke_id}: case {case_name!r} requires non-empty kind_any and exercises_any"
            )
    elif (
        expect.kind_any
        or expect.exercises_any
        or expect.brand is not None
        or expect.model is not None
    ):
        raise SmokeError(
            f"{smoke_id}: non-machine case {case_name!r} must have empty kind/exercises and null"
            " brand/model"
        )
    for pattern in expect.description_forbids:
        try:
            re.compile(pattern)
        except re.error as error:
            raise SmokeError(f"{smoke_id}: case {case_name!r}: {error}") from error


def _read_cases(smoke_set: SmokeSet, smoke_root: Path) -> list[tuple[_Case, bytes]]:
    raw_cases = smoke_set.dataset["cases"]
    assert isinstance(raw_cases, list)
    loaded: list[tuple[_Case, bytes]] = []
    for raw in raw_cases:
        try:
            case = _Case.model_validate(raw)
            MachineReadDeps.model_validate(case.inputs.deps)
        except ValidationError as error:
            raise SmokeError(f"{smoke_set.id}: {error}") from error
        _validate_expect(smoke_set.id, case.name, case.metadata.expect)
        data = _read_jpeg(smoke_set.id, case.name, smoke_root, case.metadata.photo)
        loaded.append((case, data))
    return loaded


def _check_name(field: str, got: str | None, expected: str | None) -> str | None:
    if expected is None:
        return None if got is None else f"invented {field} {got!r}"
    if got is None or _norm_id(got) != _norm_id(expected):
        return f"{field} was {got!r}, expected {expected!r}"
    return None


def _check_description(description: str | None, extra_forbids: Sequence[str]) -> list[str]:
    text = (description or "").strip()
    if not text:
        return ["empty description"]
    misses: list[str] = []
    if len(text) > MAX_MACHINE_DESCRIPTION:
        misses.append(f"description length {len(text)} > {MAX_MACHINE_DESCRIPTION}")
    for pattern in (*_FORBIDDEN_DESCRIPTION_TERMS, *extra_forbids):
        if re.search(pattern, text, re.IGNORECASE):
            misses.append(f"description mentions forbidden term /{pattern}/")
    return misses


def _misses(reading: MachineReading, expect: _Expect) -> list[str]:
    if reading.is_machine != expect.is_machine:
        return [f"is_machine was {reading.is_machine}, expected {expect.is_machine}"]
    if not expect.is_machine:
        return []
    misses: list[str] = []
    kinds = {_norm_kind(k) for k in expect.kind_any}
    if _norm_kind(reading.kind or "") not in kinds:
        misses.append(f"kind was {reading.kind!r}, expected one of {expect.kind_any}")
    for field, got, expected in (
        ("brand", reading.brand, expect.brand),
        ("model", reading.model, expect.model),
    ):
        if mismatch := _check_name(field, got, expected):
            misses.append(mismatch)
    misses.extend(_check_description(reading.description, expect.description_forbids))
    wanted_exercises = [_norm_words(e) for e in expect.exercises_any]
    got_exercises = [_norm_words(e) for e in reading.likely_exercises]
    if not any(w in g for g in got_exercises for w in wanted_exercises):
        misses.append(
            f"likely_exercises {reading.likely_exercises!r} missed {expect.exercises_any!r}"
        )
    return misses


async def run_machine_read_smoke(
    smoke_set: SmokeSet,
    model: Model,
    *,
    registry: PromptRegistry,
    version: int,
    smoke_root: Path,
) -> list[SmokeCaseResult]:
    """Runs each machine photo case once through the template agent and grades in code."""
    cases = _read_cases(smoke_set, smoke_root)
    agent: Agent[MachineReadDeps, MachineReading] = registry.build_agent(  # type: ignore[assignment]  # output narrowed by template
        smoke_set.template_id, version
    )
    results: list[SmokeCaseResult] = []
    for case, photo_bytes in cases:
        prompt: list[UserContent] = [BinaryContent(data=photo_bytes, media_type="image/jpeg")]
        try:
            run_result = await agent.run(prompt, deps=MachineReadDeps(), model=model)
        except Exception as error:
            results.append(_result(smoke_set, case.name, f"the call failed: {error}"))
            continue
        misses = _misses(run_result.output, case.metadata.expect)
        results.append(_result(smoke_set, case.name, "; ".join(misses)))
    return results


def _result(smoke_set: SmokeSet, name: str, detail: str) -> SmokeCaseResult:
    return SmokeCaseResult(
        name=name, passed=not detail, detail=detail, gap=smoke_set.known_gaps.get(name)
    )
