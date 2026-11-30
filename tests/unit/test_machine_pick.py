"""Jev picks the athlete's machine (B48, ADR-0037 step 0 and invariant 5, ADR-0020, ticket #679):
one `choice` question over the athlete's similar machines and "new machine", asked of a reading's
text alone. A pick counts only at or above the `Settings` threshold, and only when the reading
has a printed brand or model; everything else asks with the choice card."""

from collections.abc import Mapping
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachinePick,
    MachinePickOutcome,
)
from ai_trainer.llm.decisions.loader import DECISIONS_ROOT
from ai_trainer.llm.machine_pick import (
    MACHINE_PICK_ID,
    MACHINE_PICK_VERSION,
    NEW_MACHINE,
    JevMachinePicker,
    MachinePickState,
    confident_pick,
    machine_pick_set,
)
from ai_trainer.settings import Settings

_THRESHOLD = 0.9
_LEG_PRESS = MachineCandidate(
    id=uuid4(), label="Technogym leg press", kind="leg press", brand="Technogym", model=None
)
_CHEST_PRESS = MachineCandidate(
    id=uuid4(),
    label="Life Fitness chest press",
    kind="chest press",
    brand="Life Fitness",
    model="Insignia",
)
_PULLDOWN = MachineCandidate(
    id=uuid4(), label="Lat pulldown", kind="lat pulldown", brand=None, model=None
)
_CANDIDATES = [_LEG_PRESS, _CHEST_PRESS, _PULLDOWN]
_TECHNOGYM = MachineDescription(
    kind="leg press",
    brand="Technogym",
    model=None,
    description="Seated leg press with a back rest and a foot plate.",
)
_KIND_ONLY = MachineDescription(kind="leg press", brand=None, model=None, description=None)


class FakeDecisions:
    """A `DecisionGatewayPort` that answers one option with one probability, or fails."""

    def __init__(
        self,
        option: str | None = None,
        probability: float = 0.95,
        outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS,
        error: Exception | None = None,
        distribution: Mapping[str, float] | None = None,
    ) -> None:
        self.option = option
        self.probability = probability
        self.outcome = outcome
        self.error = error
        self.distribution = distribution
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
                "options": {
                    option["const"]: option["description"]
                    for option in output_type.model_json_schema()["properties"]["machine"]["anyOf"]
                },
            }
        )
        if self.error is not None:
            raise self.error
        if self.outcome is not LlmCallOutcome.SUCCESS or self.option is None:
            return DecisionResult(output=None, outcome=self.outcome)
        return DecisionResult(
            output=output_type.model_validate({"machine": self.option}),
            outcome=LlmCallOutcome.SUCCESS,
            probabilities={"machine": dict(self.distribution or {self.option: self.probability})},
        )


def _picker(decisions: FakeDecisions) -> JevMachinePicker:
    return JevMachinePicker(decisions, threshold=_THRESHOLD)


_ASK = MachinePick(outcome=MachinePickOutcome.ASK)


async def test_picks_the_named_machine_above_threshold() -> None:
    """AC: "Technogym seated leg press" with that machine among 3 candidates picks it above the
    threshold."""
    decisions = FakeDecisions("machine_1", 0.95)

    picked = await _picker(decisions).pick(uuid4(), _TECHNOGYM, _CANDIDATES)

    assert picked == MachinePick(outcome=MachinePickOutcome.MACHINE, machine=_LEG_PRESS)
    [call] = decisions.calls
    assert (call["decision_id"], call["decision_version"]) == (
        MACHINE_PICK_ID,
        MACHINE_PICK_VERSION,
    )


async def test_a_pick_at_the_threshold_counts() -> None:
    picked = await _picker(FakeDecisions("machine_2", _THRESHOLD)).pick(
        uuid4(), _TECHNOGYM, _CANDIDATES
    )

    assert picked == MachinePick(outcome=MachinePickOutcome.MACHINE, machine=_CHEST_PRESS)


async def test_below_threshold_asks() -> None:
    picked = await _picker(FakeDecisions("machine_1", 0.89)).pick(uuid4(), _TECHNOGYM, _CANDIDATES)

    assert picked == _ASK


async def test_new_machine_above_threshold() -> None:
    picked = await _picker(FakeDecisions(NEW_MACHINE, 0.97)).pick(uuid4(), _TECHNOGYM, _CANDIDATES)

    assert picked == MachinePick(outcome=MachinePickOutcome.NEW)


async def test_new_machine_below_threshold_asks() -> None:
    picked = await _picker(FakeDecisions(NEW_MACHINE, 0.5)).pick(uuid4(), _TECHNOGYM, _CANDIDATES)

    assert picked == _ASK


@pytest.mark.parametrize("option", ["machine_1", NEW_MACHINE])
async def test_kind_only_reading_asks_whatever_the_score(option: str) -> None:
    """AC: a reading with only a kind returns "ask", whatever the score (ADR-0037 invariant 5).
    Jev is still asked, so its score on such readings shows in the row and the smoke set."""
    decisions = FakeDecisions(option, 0.99)

    picked = await _picker(decisions).pick(uuid4(), _KIND_ONLY, _CANDIDATES)

    assert picked == _ASK
    assert len(decisions.calls) == 1


async def test_a_blank_brand_and_model_count_as_none() -> None:
    reading = MachineDescription(kind="leg press", brand="  ", model="", description="A press")
    decisions = FakeDecisions("machine_1", 0.99)

    assert await _picker(decisions).pick(uuid4(), reading, _CANDIDATES) == _ASK


async def test_a_printed_model_alone_is_enough() -> None:
    reading = MachineDescription(
        kind="leg press", brand=None, model="Selection 900", description=None
    )

    picked = await _picker(FakeDecisions("machine_1", 0.95)).pick(uuid4(), reading, _CANDIDATES)

    assert picked.outcome is MachinePickOutcome.MACHINE


@pytest.mark.parametrize(
    "decisions",
    [
        FakeDecisions(outcome=LlmCallOutcome.TIMEOUT),
        FakeDecisions(outcome=LlmCallOutcome.ERROR),
        FakeDecisions(outcome=LlmCallOutcome.RATE_LIMITED),
    ],
    ids=["timeout", "error", "rate_limited"],
)
async def test_timeout_and_error_outcomes_ask(decisions: FakeDecisions) -> None:
    assert await _picker(decisions).pick(uuid4(), _TECHNOGYM, _CANDIDATES) == _ASK


async def test_exception_asks(caplog: pytest.LogCaptureFixture) -> None:
    """A failure the gateway did not map to an outcome asks, logged by type only."""
    decisions = FakeDecisions(error=RuntimeError("Technogym for 123e4567"))

    with caplog.at_level("WARNING", logger="ai_trainer.llm.machine_pick"):
        assert await _picker(decisions).pick(uuid4(), _TECHNOGYM, _CANDIDATES) == _ASK

    assert [record.getMessage() for record in caplog.records] == [
        "machine pick failed: RuntimeError"
    ]


async def test_no_candidates_asks_without_a_call() -> None:
    decisions = FakeDecisions("machine_1")

    assert await _picker(decisions).pick(uuid4(), _TECHNOGYM, []) == _ASK
    assert decisions.calls == []


async def test_options_are_opaque_keys_mapped_back() -> None:
    """No database ID leaves the app: options are `machine_1 … machine_n`, described by label,
    kind, brand and model, then "new" from the file."""
    decisions = FakeDecisions("machine_3", 0.95)

    picked = await _picker(decisions).pick(uuid4(), _TECHNOGYM, _CANDIDATES)

    assert picked.machine == _PULLDOWN
    [call] = decisions.calls
    new = yaml.safe_load(
        (DECISIONS_ROOT / MACHINE_PICK_ID / f"v{MACHINE_PICK_VERSION}.en.yaml").read_text()
    )["questions"]["machine"]["options"][NEW_MACHINE]
    assert call["options"] == {
        "machine_1": "Technogym leg press (leg press, Technogym)",
        "machine_2": "Life Fitness chest press (chest press, Life Fitness, Insignia)",
        "machine_3": "Lat pulldown (lat pulldown)",
        NEW_MACHINE: new,
    }
    for candidate in _CANDIDATES:
        assert str(candidate.id) not in str(call["options"])


async def test_state_carries_no_identity() -> None:
    """AC: the state carries no user identity (ADR-0020 invariant 9), nor a machine's ID."""
    decisions = FakeDecisions(NEW_MACHINE)
    user_id = uuid4()

    await _picker(decisions).pick(user_id, _TECHNOGYM, _CANDIDATES)

    [call] = decisions.calls
    state = str(call["state"])
    assert MachinePickState.model_validate_json(state) == MachinePickState(
        kind="leg press",
        brand="Technogym",
        model=None,
        description="Seated leg press with a back rest and a foot plate.",
    )
    assert set(yaml.safe_load(state)) == {"kind", "brand", "model", "description"}
    assert str(user_id) not in state
    for candidate in _CANDIDATES:
        assert str(candidate.id) not in state
    with pytest.raises(ValidationError):
        MachinePickState.model_validate(
            {"kind": "leg press", "brand": None, "model": None, "description": None, "user_id": "x"}
        )


def test_confident_pick_reads_the_picked_options_probability_by_name() -> None:
    output = machine_pick_set(_CANDIDATES).output_type.model_validate({"machine": "machine_1"})
    distribution = {"machine": {"machine_1": 0.91, "machine_2": 0.09}}

    assert confident_pick(output, distribution, threshold=0.9, reading=_TECHNOGYM) == "machine_1"
    assert confident_pick(output, distribution, threshold=0.92, reading=_TECHNOGYM) is None
    assert confident_pick(output, {}, threshold=0.5, reading=_TECHNOGYM) is None
    assert confident_pick(output, distribution, threshold=0.5, reading=_KIND_ONLY) is None


class _Unchecked(BaseModel):
    machine: str


class UncheckedDecisions:
    """A gateway that hands back an output the set's type never checked (code review, #679)."""

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        return DecisionResult(
            output=_Unchecked(machine="machine_9"),  # type: ignore[arg-type]  # an unchecked output
            outcome=LlmCallOutcome.SUCCESS,
            probabilities={"machine": {"machine_9": 0.99}},
        )


async def test_an_option_no_candidate_has_asks_instead_of_raising() -> None:
    picked = await JevMachinePicker(UncheckedDecisions(), threshold=_THRESHOLD).pick(
        uuid4(), _TECHNOGYM, _CANDIDATES
    )

    assert picked == _ASK


def test_an_option_past_the_list_is_no_option() -> None:
    """Only the offered keys and "new" are options, so a key past the list can't come back."""
    output_type = machine_pick_set(_CANDIDATES).output_type
    with pytest.raises(ValidationError):
        output_type.model_validate({"machine": "machine_4"})


def test_the_loaded_output_type_matches_the_file() -> None:
    raw = yaml.safe_load(
        (DECISIONS_ROOT / MACHINE_PICK_ID / f"v{MACHINE_PICK_VERSION}.en.yaml").read_text()
    )
    question = raw["questions"]["machine"]

    assert question["kind"] == "choice"
    assert question["open"] is True
    assert set(question["options"]) == {NEW_MACHINE}
    output_type = machine_pick_set([_LEG_PRESS]).output_type
    for option in ("machine_1", NEW_MACHINE):
        assert output_type.model_validate({"machine": option}).model_dump() == {"machine": option}


def test_a_machine_pick_names_its_machine_only_when_it_is_one() -> None:
    with pytest.raises(ValidationError):
        MachinePick(outcome=MachinePickOutcome.MACHINE)
    with pytest.raises(ValidationError):
        MachinePick(outcome=MachinePickOutcome.ASK, machine=_LEG_PRESS)


@pytest.mark.parametrize(
    ("brand", "model", "printed"),
    [("Technogym", None, True), (None, "Selection", True), (" ", None, False), (None, None, False)],
)
def test_has_printed_identity(brand: str | None, model: str | None, printed: bool) -> None:
    reading = MachineDescription(kind="leg press", brand=brand, model=model, description=None)

    assert reading.has_printed_identity is printed


def test_the_threshold_starts_conservative() -> None:
    """A wrong confident pick files the sets under another machine's progress; an abstain costs
    one tap on the card. So the set starts high, like `exercise_pick_threshold` (ADR-0034)."""
    assert Settings.model_fields["machine_pick_threshold"].default == _THRESHOLD
