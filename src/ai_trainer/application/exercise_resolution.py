"""`ResolveExercises` (B37, ADR-0031, tickets #397 and #399): names a gym draft's exercises in
code, on the logging hot path (G14). History comes first: the athlete's own aliases, exact or
near. A name history doesn't know goes to Jev with its shortlist, one call per name: a confident
pick fills the draft with no card. Whatever is still open gets a question on the draft's card.
An earlier entry that carries an `exercise_id` needs no lookup of its own: its alias was stored
in the transaction that linked it, so the aliases already answer for it. Nothing here writes: a
pick or a tap changes the draft, and only the confirm stores an alias
(`adapters/exercise_names.py`)."""

import asyncio
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import JsonValue

from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.ports.draft_settling import DecisionRef
from ai_trainer.application.ports.exercises import ExerciseNamesPort, ExercisePickerPort
from ai_trainer.application.ports.machines import MachineRepositoryPort
from ai_trainer.domain.clarification import KEEP_NAME_OPTION, ChoiceOption, Clarification
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.exercises import ExerciseCandidate, ExerciseLabel, ExercisePick
from ai_trainer.domain.sports.gym import names as gym_names
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineExercise,
    equipment_for_machine,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload
from ai_trainer.domain.training import SessionDraft

# Their copy is in `components/gym_copy.html`.
_CANDIDATE_COPY_KEY = "gym_exercise_candidate"
_KEEP_COPY_KEY = "gym_exercise_keep"
_WORD = re.compile(r"[^\W_]+")


@dataclass(frozen=True, slots=True)
class ResolutionLimits:
    """From `Settings`: a near match to an alias, a candidate's floor, the shortlist's size, and
    the machine trigram floor."""

    near_match: float
    candidate_floor: float
    shortlist_size: int
    machine_match_threshold: float = 0.25


@dataclass(frozen=True, slots=True)
class ExerciseMatch:
    """Result of resolving candidate exercise names for a machine photo (ADR-0037 step 1)."""

    name_as_typed: str
    exercise_id: UUID | None = None
    jev_pick: bool = False
    candidate_scores: Mapping[UUID, float] = field(default_factory=dict)
    clarification: Clarification | None = None


def as_exercise_candidate(exercise: MachineExercise) -> ExerciseCandidate:
    """Projects a machine-linked exercise onto `ExerciseCandidate` (ADR-0037 step 1)."""
    return ExerciseCandidate(
        id=exercise.id,
        name=exercise.name,
        equipment=exercise.equipment,
        target=exercise.target,
        how=exercise.how,
    )


def _candidate_option(candidate: ExerciseCandidate) -> ChoiceOption:
    return ChoiceOption(
        id=str(candidate.id),
        copy_key=_CANDIDATE_COPY_KEY,
        params={"name": candidate.name, "how": candidate.how or ""},
    )


def _by_score(
    candidates: Sequence[ExerciseCandidate], scores: Mapping[UUID, float]
) -> Sequence[ExerciseCandidate]:
    """Jev's likeliest first (#579). `sorted` is stable, so a tie keeps the shortlist's order.
    With no scores, or a shortlist holding a candidate Jev never scored (the catalogue or the
    athlete's exercises changed since), the shortlist's order stands."""
    if not scores or any(candidate.id not in scores for candidate in candidates):
        return candidates
    return sorted(candidates, key=lambda candidate: -scores[candidate.id])


def _label_of(typed: str, label: ExerciseLabel, *, answered: bool) -> ExerciseLabel:
    """ "you usually log this as …" for a near match the athlete didn't answer about; otherwise
    "you wrote: …", unless the typed name already reads as the exercise's (F23, ticket #402)."""
    if label.usual is not None and not answered:
        return label
    return label.model_copy(
        update={"usual": None, "wrote": None if gym_names.reads_as(typed, label.name) else typed}
    )


def _phrase_key(phrase: str) -> str:
    return " ".join(phrase.split()).casefold()


def _norm_words(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def _pick_machine_candidate(
    candidates: Sequence[MachineCandidate], name_as_typed: str
) -> UUID | None:
    """Resolve a typed machine phrase deterministically (ADR-0037, #684): link on a sole
    trigram match, or when normalized `candidate.kind` uniquely matches `name_as_typed`; leave
    unlinked on ambiguity or zero matches."""
    if len(candidates) == 1:
        return candidates[0].id
    if not candidates:
        return None
    typed = _norm_words(name_as_typed)
    if not typed:
        return None
    exact = [c for c in candidates if _norm_words(c.kind) == typed]
    if exact:
        return exact[0].id if len(exact) == 1 else None
    contained = [
        c for c in candidates if (kind := _norm_words(c.kind)) and f" {kind} " in f" {typed} "
    ]
    return contained[0].id if len(contained) == 1 else None


class ResolveExercises:
    """Implements `DraftSettlerPort` for the gym."""

    def __init__(
        self,
        names: ExerciseNamesPort,
        picker: ExercisePickerPort,
        *,
        question: Callable[[], FixedReply],
        limits: ResolutionLimits,
        machines: MachineRepositoryPort | None = None,
    ) -> None:
        self._names = names
        self._picker = picker
        self._question = question
        self._limits = limits
        self._machines = machines

    async def settle(
        self, user_id: UUID, draft: SessionDraft, *, pick: bool = True
    ) -> SessionDraft:
        payload = await self._resolve_machine_phrases(
            user_id, GymPayload.model_validate(draft.payload)
        )
        still_open = gym_names.unsettled(payload)
        if not still_open:
            return draft.model_copy(update={"payload": payload.model_dump(mode="json")})
        # Every spelling on the draft, since one name's entries may be typed two ways.
        spellings = gym_names.spellings_of(payload, still_open)
        matched = await self._names.match_user_aliases(
            user_id, sport_id=GYM_SPORT_ID, names=spellings, near=self._limits.near_match
        )
        payload = gym_names.with_exercises(payload, matched)
        if pick:
            payload = await self._with_picks(user_id, payload)
        return draft.model_copy(update={"payload": payload.model_dump(mode="json")})

    async def _resolve_machine_phrases(self, user_id: UUID, draft: GymPayload) -> GymPayload:
        """Match typed `machine_phrase` against `athlete_machines.match_text` in code only (never
        calling a model), then clear `machine_phrase` before the draft is stored (#684)."""
        if not any(exercise.machine_phrase is not None for exercise in draft.activities):
            return draft
        cache: dict[str, Sequence[MachineCandidate]] = {}
        updated: list[Exercise] = []
        for exercise in draft.activities:
            phrase = exercise.machine_phrase
            if phrase is None:
                updated.append(exercise)
                continue
            machine_id = exercise.machine_id
            if self._machines is not None and machine_id is None and exercise.machine_new is None:
                key = _phrase_key(phrase)
                if key not in cache:
                    # Fetch one past `shortlist_size` so a truncated page is detectable and never
                    # falsely treated as a unique match (review finding on #684).
                    cache[key] = await self._machines.shortlist(
                        user_id,
                        phrase,
                        threshold=self._limits.machine_match_threshold,
                        limit=self._limits.shortlist_size + 1,
                    )
                candidates = cache[key]
                machine_id = (
                    None
                    if len(candidates) > self._limits.shortlist_size
                    else _pick_machine_candidate(candidates, exercise.name_as_typed)
                )
            updated.append(
                exercise.model_copy(update={"machine_id": machine_id, "machine_phrase": None})
            )
        return draft.model_copy(update={"activities": updated})

    async def _with_picks(self, user_id: UUID, draft: GymPayload) -> GymPayload:
        """The draft with the exercise Jev confidently picked on every entry of each name
        history left open. The names are asked concurrently, so the draft waits for the slowest
        call, which its timeout bounds."""
        still_open = gym_names.unsettled(draft)
        picks = await asyncio.gather(*(self._pick(user_id, exercise) for exercise in still_open))
        chosen: dict[str, UUID] = {}
        scored: dict[str, Mapping[UUID, float]] = {}
        for exercise, pick in zip(still_open, picks, strict=True):
            for spelling in gym_names.spellings_of(draft, [exercise]):
                if pick.chosen is not None:
                    chosen[spelling] = pick.chosen.id
                else:
                    # Kept on the draft, so each card, a later request's too, lists Jev's
                    # likeliest candidate first with no second call (#579). A call with no
                    # scores clears an earlier call's, so the shortlist order stands.
                    scored[spelling] = pick.scores
        draft = gym_names.with_scores(draft, scored) if scored else draft
        return gym_names.with_exercises(draft, chosen, jev_pick=True) if chosen else draft

    async def _pick(self, user_id: UUID, exercise: Exercise) -> ExercisePick:
        candidates = await self._shortlist(user_id, exercise)
        if not candidates:
            return ExercisePick()  # Jev is never asked to pick from nothing.
        return await self._picker.pick(user_id, exercise.name_as_typed, candidates)

    async def _shortlist_name(
        self,
        user_id: UUID,
        name: str,
        *,
        measure: str,
        equipment: Collection[str] | None = None,
    ) -> Sequence[ExerciseCandidate]:
        return await self._names.shortlist(
            user_id,
            sport_id=GYM_SPORT_ID,
            name=name,
            measure=measure,
            floor=self._limits.candidate_floor,
            limit=self._limits.shortlist_size,
            equipment=equipment or None,
        )

    async def _shortlist(self, user_id: UUID, exercise: Exercise) -> Sequence[ExerciseCandidate]:
        equipment: Collection[str] | None = None
        if exercise.machine_id is not None and self._machines is not None:
            logged = await self._machines.exercises_on_machine(user_id, exercise.machine_id)
            if logged:
                return [as_exercise_candidate(ex) for ex in logged[: self._limits.shortlist_size]]
            machine = await self._machines.get(user_id, exercise.machine_id)
            if machine is not None:
                equipment = equipment_for_machine(machine.kind)
        elif exercise.machine_new is not None:
            equipment = equipment_for_machine(exercise.machine_new.kind)
        return await self._shortlist_name(
            user_id, exercise.name_as_typed, measure=exercise.measure, equipment=equipment
        )

    def question_for(
        self,
        name: str,
        candidates: Sequence[ExerciseCandidate],
        *,
        scores: Mapping[UUID, float] | None = None,
    ) -> Clarification:
        """Build the exercise choice card for `name` over `candidates` plus "Keep my name"."""
        ordered = _by_score(candidates, scores or {})
        return Clarification(
            question=self._question().text,
            options=(
                *(_candidate_option(candidate) for candidate in ordered),
                ChoiceOption(
                    id=KEEP_NAME_OPTION,
                    copy_key=_KEEP_COPY_KEY,
                    params={"name": name},
                ),
            ),
            pending=LOG_KIND,
            subject=name,
        )

    async def resolve_names(
        self,
        user_id: UUID,
        names: Sequence[str],
        *,
        measure: str,
        equipment: Collection[str] | None = None,
    ) -> ExerciseMatch:
        """ADR-0031 resolution across ordered candidate names (for a machine photo's likely
        exercises): user aliases first, then equipment-narrowed catalogue shortlist + Jev pick."""
        matched = await self._names.match_user_aliases(
            user_id, sport_id=GYM_SPORT_ID, names=names, near=self._limits.near_match
        )
        for name in names:
            if name in matched:
                return ExerciseMatch(name_as_typed=name, exercise_id=matched[name])
        for name in names:
            candidates = await self._shortlist_name(
                user_id, name, measure=measure, equipment=equipment
            )
            if candidates:
                pick = await self._picker.pick(user_id, name, candidates)
                if pick.chosen is not None:
                    return ExerciseMatch(
                        name_as_typed=name, exercise_id=pick.chosen.id, jev_pick=True
                    )
                return ExerciseMatch(
                    name_as_typed=name,
                    candidate_scores=pick.scores,
                    clarification=self.question_for(name, candidates, scores=pick.scores),
                )
        primary = names[0]
        return ExerciseMatch(name_as_typed=primary, clarification=self.question_for(primary, ()))

    def overridden_picks(
        self, before: Mapping[str, JsonValue], after: Mapping[str, JsonValue]
    ) -> Sequence[DecisionRef]:
        undone = gym_names.overridden_picks(
            GymPayload.model_validate(before), GymPayload.model_validate(after)
        )
        if not undone:
            return ()
        return (
            DecisionRef(self._picker.decision_id, self._picker.decision_version, ("exercise_id",)),
        )

    async def next_question(
        self, user_id: UUID, draft: SessionDraft, *, settled: Collection[str] = ()
    ) -> Clarification | None:
        still_open = gym_names.unsettled(GymPayload.model_validate(draft.payload), settled=settled)
        if not still_open:
            return None
        exercise = still_open[0]
        return self.question_for(
            exercise.name_as_typed,
            await self._shortlist(user_id, exercise),
            scores=exercise.candidate_scores,
        )

    def answered(self, draft: SessionDraft, subject: str, option_id: str) -> SessionDraft:
        payload = GymPayload.model_validate(draft.payload)
        updated = gym_names.answered(payload, subject, option_id).model_dump(mode="json")
        return draft.model_copy(update={"payload": updated})

    def typed(self, draft: SessionDraft, subject: str, name: str) -> SessionDraft:
        payload = GymPayload.model_validate(draft.payload)
        updated = gym_names.typed(payload, subject, name).model_dump(mode="json")
        return draft.model_copy(update={"payload": updated})

    async def labels(
        self, user_id: UUID, payload: Mapping[str, JsonValue], *, answered: Collection[str] = ()
    ) -> Mapping[str, ExerciseLabel]:
        named = gym_names.named(GymPayload.model_validate(payload))
        if not named:
            return {}
        found = await self._names.labels(user_id, named=named, near=self._limits.near_match)
        return {
            typed: _label_of(
                typed, label, answered=any(gym_names.reads_as(typed, name) for name in answered)
            )
            for typed, label in found.items()
        }

    def mentions(self, payload: Mapping[str, JsonValue], subject: str) -> bool:
        return gym_names.mentions(GymPayload.model_validate(payload), subject)

    def names(self, payload: Mapping[str, JsonValue]) -> frozenset[str]:
        return gym_names.keys_of(GymPayload.model_validate(payload))
