"""`MachinePickerPort` on Jev (B48, ADR-0037 step 0, ADR-0020, ticket #679): the `machine_pick`
set asks which of the athlete's similar machines a reading is, or "new". The candidates are the
options, named `machine_1 … machine_n` and mapped back in code, so no database ID leaves the app;
each is described by its label, kind, brand and model. A pick is confident only at or above the
threshold and only for a reading with a printed brand or model (invariant 5); anything else asks
with the choice card, and the athlete still confirms the draft."""

import logging
from collections.abc import Mapping, Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.ports.decision_gateway import DecisionGatewayPort
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachinePick,
    MachinePickOutcome,
)
from ai_trainer.llm.decisions.loader import DecisionSet, DecisionSetLoader

logger = logging.getLogger(__name__)

MACHINE_PICK_ID = "machine_pick"
MACHINE_PICK_VERSION = 1
NEW_MACHINE = "new"
_QUESTION = "machine"
_ASK = MachinePick(outcome=MachinePickOutcome.ASK)


class MachinePickState(BaseModel):
    """What Jev reads: the reading's text only. Extra fields are refused, so no user,
    conversation or machine ID can ride along (ADR-0020 invariant 9)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    brand: str | None
    model: str | None
    description: str | None

    @classmethod
    def of(cls, reading: MachineDescription) -> MachinePickState:
        return cls.model_validate(reading.model_dump())


def option_key(index: int) -> str:
    """The option for the candidate at `index` (from 0): `machine_1` for the first."""
    return f"machine_{index + 1}"


def _description(candidate: MachineCandidate) -> str:
    detail = ", ".join(part for part in (candidate.kind, candidate.brand, candidate.model) if part)
    return f"{candidate.label} ({detail})"


def machine_pick_set(
    candidates: Sequence[MachineCandidate], *, loader: DecisionSetLoader | None = None
) -> DecisionSet:
    """The question over these candidates, each an option named by its place in the list."""
    return (loader or DecisionSetLoader()).load(
        MACHINE_PICK_ID,
        MACHINE_PICK_VERSION,
        added_options={
            _QUESTION: {
                option_key(index): _description(candidate)
                for index, candidate in enumerate(candidates)
            }
        },
    )


def confident_pick(
    output: BaseModel,
    probabilities: Mapping[str, Mapping[str, float]],
    *,
    threshold: float,
    reading: MachineDescription,
) -> str | None:
    """The option Jev picked, a candidate's key or "new", when its own probability, read from
    the distribution by name, is at or above `threshold` and the reading has a printed brand or
    model. `None` asks: a kind-only reading can't tell a new machine from a saved one either."""
    option: str = getattr(output, _QUESTION)
    if not reading.has_printed_identity:
        return None
    if probabilities.get(_QUESTION, {}).get(option, 0.0) < threshold:
        return None
    return option


class JevMachinePicker:
    """Implements `MachinePickerPort`."""

    decision_id = MACHINE_PICK_ID
    decision_version = MACHINE_PICK_VERSION

    def __init__(
        self,
        decisions: DecisionGatewayPort,
        *,
        threshold: float,
        loader: DecisionSetLoader | None = None,
    ) -> None:
        self._decisions = decisions
        self._threshold = threshold
        self._loader = loader or DecisionSetLoader()

    async def pick(
        self, user_id: UUID, reading: MachineDescription, candidates: Sequence[MachineCandidate]
    ) -> MachinePick:
        if not candidates:
            return _ASK
        try:
            decision_set = machine_pick_set(candidates, loader=self._loader)
            # A kind-only reading is still asked, so its score shows in the row and in the smoke
            # set; `confident_pick` turns its answer into "ask" (owner, #679).
            result = await self._decisions.decide(
                user_id=user_id,
                decision_id=decision_set.id,
                decision_version=decision_set.version,
                output_type=decision_set.output_type,
                state=MachinePickState.of(reading).model_dump_json(),
            )
        except Exception as error:
            # A failure the gateway did not map to an outcome (its row write, say): the card asks.
            # Logged by type only, so a dead pick shows without a reading or a message (ADR-0030).
            logger.warning("machine pick failed: %s", type(error).__name__)
            return _ASK
        if result.outcome is not LlmCallOutcome.SUCCESS or result.output is None:
            return _ASK
        option = confident_pick(
            result.output, result.probabilities, threshold=self._threshold, reading=reading
        )
        if option == NEW_MACHINE:
            return MachinePick(outcome=MachinePickOutcome.NEW)
        # The output type offers only these keys and "new"; an option outside them still asks,
        # so `pick` never raises.
        by_key = {option_key(index): c for index, c in enumerate(candidates)}
        machine = by_key.get(option) if option is not None else None
        if machine is None:
            return _ASK
        return MachinePick(outcome=MachinePickOutcome.MACHINE, machine=machine)
