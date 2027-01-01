"""Checking what the model wrote for a plan, and laying it over the scheduler's slots as a
`PlanProposal` (ADR-0043 *Decision* 2, PRD 0019 B10, B58, #1079). Code owns every date, week number,
exercise name and citation."""

import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from itertools import groupby

from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.plan_intervals import interval_problems
from ai_trainer.domain.plan_scheduler import Slot
from ai_trainer.domain.plan_workouts import (
    ClaimDraft,
    EvidenceLevel,
    ExerciseLink,
    PhaseSpan,
    PlanBrief,
    PlanCitation,
    PlanContent,
    PlannedScience,
    PlannedStep,
    PlannedWorkout,
    PlanProblem,
    ProblemCode,
    StepDraft,
    WorkoutDraft,
)
from ai_trainer.domain.plans import PlanPhase, PlanProposal, ProposedSession

# A shorter plan has room for two stages; from here on there are three.
_THREE_PHASES_FROM = 7
_MAX_TEXT_CHARS = 400
# A shorter quote could be found in almost any passage.
_MIN_QUOTE_WORDS = 4
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
# Science named in a text that has no citation. "You study" is about the athlete.
_SCIENCE = re.compile(
    r"\b(?:research\w*|(?<!you )stud(?:y|ies)|scien(?:ce|tific\w*|tists?)|proven|evidence)\b",
    re.IGNORECASE,
)
# In an explanation, a figure only a source could give. A step may say "10% lighter".
_PERCENTAGE = re.compile(r"\d\s*(?:%|per\s?cent\b)", re.IGNORECASE)
# "Supersets" and "deloading" are the same hard words.
_INFLECTED = r"(?:s|ed|ing|ally)?"
# Between the parts of a term. Never a line break, which ends a text.
_GAP = r"[ \u00a0\u2011-]?"
# Two real words, so "RPE (7-8)" and "RPE (7 out of 10)" explain nothing.
_EXPLANATION = r"\([^()]*?[^\W\d_]{3,}[^()]*?[\s-][^()]*?[^\W\d_]{3,}"
# Problems the plan can still be shown with: `expand` drops the claim or the alternative, and a hard
# word or a long text is a worse explanation, not a wrong one.
_TOLERATED: frozenset[ProblemCode] = frozenset(
    {"unsupported_claim", "own_alternative", "jargon", "too_long"}
)


def phase_spans(weeks_count: int) -> tuple[PhaseSpan, ...]:
    """The plan's stages, as even as whole weeks allow, the longer ones last."""
    count = 3 if weeks_count >= _THREE_PHASES_FROM else 2
    length, extra = divmod(weeks_count, count)
    spans: list[PhaseSpan] = []
    start = 1
    for number in range(count):
        end = start + length - 1 + (number >= count - extra)
        spans.append(PhaseSpan(start_week=start, end_week=end))
        start = end + 1
    return tuple(spans)


def blocks_plan(problem: PlanProblem) -> bool:
    """Whether a plan with this problem can't be offered at all."""
    return problem.code not in _TOLERATED


def find_problems(content: PlanContent, brief: PlanBrief) -> tuple[PlanProblem, ...]:
    """Everything wrong with the content, in reading order."""
    return tuple(_problems(content, brief))


def _problems(content: PlanContent, brief: PlanBrief) -> Iterator[PlanProblem]:
    plan_texts = {"title": content.title, "why_summary": content.why_summary}
    for number, phase in enumerate(content.phases, start=1):
        plan_texts[f"phase {number} name"] = phase.name
        plan_texts[f"phase {number} focus_summary"] = phase.focus_summary
    yield from _text_problems("plan", plan_texts)
    yield from _science_problems("plan", [*plan_texts.values(), *content.assumptions])
    yield from _percentage_problems("plan", [content.why_summary])
    yield from _jargon_problems("plan", [*plan_texts.values(), *content.assumptions], brief)
    yield from _count_problem("phases", len(content.phases), len(brief.phases))
    yield from _count_problem("workouts", len(content.workouts), brief.sessions_per_week)
    for number, workout in enumerate(content.workouts, start=1):
        yield from _workout_problems(f"workout {number}", workout, brief)


def _workout_problems(where: str, workout: WorkoutDraft, brief: PlanBrief) -> Iterator[PlanProblem]:
    texts = {
        "title": workout.title,
        "what": workout.what,
        "why": workout.why,
        "personal_tailoring": workout.personal_tailoring,
        "uncertainty_or_conflict": workout.uncertainty_or_conflict,
    }
    yield from _text_problems(where, texts)
    explained = [workout.what, workout.why, workout.personal_tailoring]
    yield from _science_problems(where, [workout.title, *explained])
    yield from _percentage_problems(where, explained)
    kinds = [step.kind for step in workout.steps]
    if "main" not in kinds:
        yield PlanProblem(code="no_main_step", where=where, detail="steps")
    if kinds[:1] != ["warm_up"]:
        yield PlanProblem(code="warm_up_not_first", where=where, detail="steps")
    for number, step in enumerate(workout.steps, start=1):
        yield from _step_problems(f"{where} step {number}", step, brief)
    if brief.timed_steps:
        yield from interval_problems(where, workout, brief)
    for claim in workout.scientific_basis:
        if _supporting_source(claim, brief) is None:
            yield PlanProblem(code="unsupported_claim", where=where, detail=claim.claim)
    spoken = [*texts.values(), *(claim.claim for claim in workout.scientific_basis)]
    for step in workout.steps:
        spoken += [step.what_to_do, *step.amounts, step.difficulty_guidance]
        spoken += [step.effort_feel, step.rest, step.stop_cue]
    yield from _jargon_problems(where, spoken, brief)


def _step_problems(where: str, step: StepDraft, brief: PlanBrief) -> Iterator[PlanProblem]:
    texts = {
        "what_to_do": step.what_to_do,
        "difficulty_guidance": step.difficulty_guidance,
        "effort_feel": step.effort_feel,
        "rest": step.rest,
        "stop_cue": step.stop_cue,
    }
    needed = {"what_to_do", *(brief.required_fields if step.kind == "main" else ())}
    yield from _text_problems(where, {k: v for k, v in texts.items() if v.strip() or k in needed})
    yield from _science_problems(where, [*texts.values(), *step.amounts])
    if "exercise_key" in needed and not step.exercise_key:
        yield PlanProblem(code="missing", where=where, detail="exercise_key")
    if "alternative_keys" in needed and not step.alternative_keys:
        yield PlanProblem(code="missing", where=where, detail="alternative_keys")
    if step.exercise_key and step.exercise_key in step.alternative_keys:
        yield PlanProblem(code="own_alternative", where=where, detail=step.exercise_key)
    known = {exercise.key for exercise in brief.exercises}
    for key in (step.exercise_key, *step.alternative_keys):
        if key and key not in known:
            yield PlanProblem(code="unknown_exercise", where=where, detail=key)
    yield from _count_problem("amounts", len(step.amounts), len(brief.phases), where=where)
    for amount in step.amounts:
        if not _NUMBER.search(amount):
            yield PlanProblem(code="no_digit", where=where, detail=amount)


def _alternatives(step: StepDraft) -> tuple[str, ...]:
    """The step's other exercises, each once and never the step's own."""
    return tuple(key for key in dict.fromkeys(step.alternative_keys) if key != step.exercise_key)


def _text_problems(where: str, texts: Mapping[str, str]) -> Iterator[PlanProblem]:
    """Each text is there and short enough."""
    for name, text in texts.items():
        if not text.strip():
            yield PlanProblem(code="missing", where=where, detail=name)
        if len(text) > _MAX_TEXT_CHARS:
            yield PlanProblem(code="too_long", where=where, detail=name)


def _science_problems(where: str, texts: Sequence[str]) -> Iterator[PlanProblem]:
    """Only the claims and the uncertainty note may speak of research (B58)."""
    for text in texts:
        if _SCIENCE.search(text):
            yield PlanProblem(code="uncited_science", where=where, detail=text)


def _percentage_problems(where: str, texts: Sequence[str]) -> Iterator[PlanProblem]:
    for text in texts:
        if _PERCENTAGE.search(text):
            yield PlanProblem(code="uncited_science", where=where, detail=text)


def _count_problem(
    name: str, given: int, needed: int, *, where: str = "plan"
) -> Iterator[PlanProblem]:
    if given != needed:
        yield PlanProblem(code="wrong_count", where=where, detail=f"{name}: {given}/{needed}")


def _jargon_problems(where: str, texts: Sequence[str], brief: PlanBrief) -> Iterator[PlanProblem]:
    """A term is explained once per workout, beside brackets on either side: "RPE (how hard it
    feels)" or "how hard it feels (RPE)". "Sweetspot" and "sweet-spot" are "sweet spot"."""
    said = "\n".join(texts).replace("₂", "2")
    for term in brief.jargon:
        spelled = _GAP.join(re.escape(part) for part in re.split(r"[ -]", term))
        word = rf"(?<!\w){spelled}{_INFLECTED}(?!\w)"
        # An acronym counts only in capitals: an "arc" isn't ARC.
        flags = re.NOFLAG if term.isupper() else re.IGNORECASE
        if re.search(word, said, flags) and not re.search(
            rf"{word}\s*{_EXPLANATION}|\(\s*{word}\s*\)", said, flags
        ):
            yield PlanProblem(code="jargon", where=where, detail=term)


def _plain(text: str) -> str:
    """Case, spacing and the typographic quotes and dashes a model rewrites set aside."""
    swapped = text.translate(str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014", "''\"\"--"))
    return " ".join(swapped.casefold().split())


def _numbers(text: str) -> set[str]:
    return {number.replace(",", ".") for number in _NUMBER.findall(text)}


def _supporting_source(claim: ClaimDraft, brief: PlanBrief) -> CitedSource | None:
    """The source of the passage that says what the claim quotes, when the quote holds every
    number the claim gives (B58)."""
    quote = _plain(claim.quote)
    if len(quote.split()) < _MIN_QUOTE_WORDS or not _numbers(claim.claim) <= _numbers(quote):
        return None
    return next(
        (
            passage.source
            for passage in brief.passages
            if passage.key == claim.passage_key and quote in _plain(passage.text)
        ),
        None,
    )


def expand(
    content: PlanContent, brief: PlanBrief, *, start_date: date, slots: Sequence[Slot]
) -> PlanProposal:
    """The plan, with each workout in its slot of every week at that phase's amounts. `content`
    has no problem that blocks it, and `slots` come in date order."""
    phases = tuple(
        PlanPhase(name=phase.name, focus_summary=phase.focus_summary, **span.model_dump())
        for phase, span in zip(content.phases, brief.phases, strict=True)
    )
    citations = [_citations(workout, brief) for workout in content.workouts]
    sessions: list[ProposedSession] = []
    for week, in_week in groupby(slots, key=lambda slot: slot.week_number):
        phase = next(i for i, span in enumerate(brief.phases) if week <= span.end_week)
        for slot, workout, cited in zip(in_week, content.workouts, citations, strict=True):
            planned = _planned(workout, cited, phase, brief)
            sessions.append(
                ProposedSession(
                    **slot.model_dump(),
                    title=workout.title,
                    effort_label=workout.effort_label,
                    why_line=workout.why,
                    workout=planned.model_dump(mode="json"),
                    citations=tuple(citation.model_dump(mode="json") for citation in cited),
                )
            )
    return PlanProposal(
        title=content.title,
        goal_text=brief.goal_text,
        goal_target_date=brief.goal_target_date,
        weeks_count=brief.weeks_count,
        start_date=start_date,
        assumptions=content.assumptions,
        why_summary=content.why_summary,
        evidence_notes=" ".join(
            dict.fromkeys(workout.uncertainty_or_conflict for workout in content.workouts)
        ),
        phases=phases,
        sessions=tuple(sessions),
    )


def _citations(workout: WorkoutDraft, brief: PlanBrief) -> tuple[PlanCitation, ...]:
    return tuple(
        PlanCitation(claim=claim.claim, source=source)
        for claim in workout.scientific_basis
        if (source := _supporting_source(claim, brief)) is not None
    )


def _planned(
    workout: WorkoutDraft, cited: Sequence[PlanCitation], phase: int, brief: PlanBrief
) -> PlannedWorkout:
    links = {e.key: ExerciseLink(exercise_id=e.id, name=e.name) for e in brief.exercises}
    evidence: EvidenceLevel = "conflicting" if workout.sources_conflict else "supported"
    return PlannedWorkout(
        heavy=workout.heavy,
        steps=tuple(
            PlannedStep(
                kind=step.kind,
                what_to_do=step.what_to_do,
                amount=step.amounts[phase],
                exercise=links[step.exercise_key] if step.exercise_key else None,
                difficulty_guidance=step.difficulty_guidance,
                effort_feel=step.effort_feel,
                rest=step.rest,
                stop_cue=step.stop_cue,
                alternatives=tuple(links[key] for key in _alternatives(step) if key),
                intervals=step.intervals[phase] if brief.timed_steps else None,
            )
            for step in workout.steps
        ),
        what=workout.what,
        why=workout.why,
        personal_tailoring=workout.personal_tailoring,
        science=PlannedScience(
            evidence=evidence if cited else "insufficient",
            claims=tuple(citation.claim for citation in cited),
            uncertainty_or_conflict=workout.uncertainty_or_conflict,
        ),
    )
