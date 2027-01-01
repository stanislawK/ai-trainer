"""Checking a timed sport's steps (PRD 0019 B10, #1080): the words the athlete follows and the
numbers a device would get must be one ride, and it must fit the session."""

import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from ai_trainer.domain.plan_workouts import (
    PlanBrief,
    PlanProblem,
    StepDraft,
    StepInterval,
    WorkoutDraft,
)

_UNITS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_WORDS = (
    {word: number for number, word in enumerate(_UNITS, start=1)}
    | _TENS
    | {f"{ten}-{one}": _TENS[ten] + n for ten in _TENS for n, one in enumerate(_UNITS[:9], start=1)}
)
# The longest first, so "twenty-five" isn't read as "twenty".
_WORD = re.compile(rf"\b(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))})\b")
_SIGNS = str.maketrans("\u00d7\u2010\u2011\u2013\u2014", "x----")
# Each way to write a time, in order, as digits before a unit.
_SPELLINGS = (
    (re.compile(r"\btwice\b"), "2 times"),
    (re.compile(r"(\d)\s?½"), r"\1.5"),
    (re.compile(r"½"), "0.5"),
    (re.compile(r"\b3[ -]quarters of an(?= hour)"), "0.75"),
    (re.compile(r"\b(?:an? )?quarter of an(?= hour)"), "0.25"),
    (re.compile(r"(?<!and a )\bhalf(?: an?)?[ -](?=hour|minute)"), "0.5 "),
    (re.compile(r"\ban? (?=(?:hour|minute)\b)"), "1 "),
    (re.compile(r"\b(\d+) (hour|minute)s? and a half\b"), r"\1.5 \2"),
    (re.compile(r"\b(\d+) and a half\b"), r"\1.5"),
    (re.compile(r"\bbetween (\d+) and (?=\d)"), r"\1-"),
    (re.compile(r"\b(\d+):(\d\d)(?= ?h)"), r"\1 hour \2 minute "),
    (re.compile(r"\b(\d+):(\d\d)\b(?: ?min(?:ute)?s?\b)?"), r"\1 minute \2 second"),
    (re.compile(r"(\d) ?h(?:(\d\d)| ?(\d+) ?m)\b"), r"\1 hour \2\3 minute"),
    (re.compile(r"(\d ?h(?:ou)?rs?),"), r"\1"),
)
_NUMBER = r"\d+(?:[.,]\d+)?"
# What may stand between a number and its unit: "2 very easy minutes".
_MANNER = (
    r"(?:(?:very|more|full|extra|easy|gentle|light|relaxed|slow|steady|even|moderate|hard|strong"
    r"|fast|brisk)[\s-]+)*"
)
_TIME = re.compile(
    rf"(?:({_NUMBER})\s*(?:-|to\b|or\b)\s*)?({_NUMBER})[\s-]*{_MANNER}"
    r"(hours?|hrs?|h|minutes?|mins?|seconds?|secs?|s)(?![a-z])"
)
_COUNT = re.compile(r"(\d+)(?:\s*(?:-|to|or)\s*(\d+))?")
# "4 times", "4 x" or "4 rounds of", right before a time.
_COUNTED = re.compile(r"(\d+)\s*(?:x|times|[a-z]+ of)\s*(?:for\s+)?\(?\s*$")
# "then ride easy for", "followed by another 2 times", before a time: one more part of the ride.
_NEXT = re.compile(
    r"\b(?:then|followed by|plus|and)\s+(?:[a-z]+\s+){0,4}(?:\d+\s*(?:x|times)\s*)?$"
)
_SECONDS = {"h": 3600, "m": 60, "s": 1}
_AND = re.compile(r"\s*(?:and\s+)?")
_TO = re.compile(r"\s*(?:-|to|or)\s*")


@dataclass(frozen=True, slots=True)
class _Time:
    """A time or a range of it that a text gives, in seconds, and where."""

    low: float
    high: float
    unit: int
    start: int
    end: int

    def covers(self, seconds: int) -> bool:
        return self.low - 1 < seconds < self.high + 1


def _spelled_out(text: str) -> str:
    said = _WORD.sub(lambda word: str(_WORDS[word[0]]), text.lower().translate(_SIGNS))
    for spelling, digits in _SPELLINGS:
        said = spelling.sub(digits, said)
    return said


def _times(said: str) -> list[_Time]:
    """Every time in a spelled-out text; "1 minute 30 seconds" and "25 to 30 minutes" are one."""
    found: list[_Time] = []
    for match in _TIME.finditer(said):
        unit = _SECONDS[match[3][0]]
        high = float(match[2].replace(",", ".")) * unit
        low = float(match[1].replace(",", ".")) * unit if match[1] else high
        time = _Time(low, high, unit, *match.span())
        if found and unit < found[-1].unit and _AND.fullmatch(said[found[-1].end : time.start]):
            whole = found.pop()
            time = _Time(whole.low + low, whole.high + high, unit, whole.start, time.end)
        found.append(time)
    ranges: list[_Time] = []
    for time in found:
        if ranges and _TO.fullmatch(said[ranges[-1].end : time.start]):
            least = ranges.pop()
            time = _Time(least.low, time.high, time.unit, least.start, time.end)
        ranges.append(time)
    return ranges


def _says_count(said: str, times: Sequence[_Time], count: int) -> bool:
    for time in reversed(times):
        said = f"{said[: time.start]} | {said[time.end :]}"
    return any(int(low) <= count <= int(high or low) for low, high in _COUNT.findall(said))


def _leaves_out(interval: StepInterval, said: str, times: Sequence[_Time]) -> bool:
    """Whether the text adds a part the interval lacks: "4 times 30 seconds, then 20 minutes".
    "20 minutes: 5 minutes easy, then 15 minutes steady" adds none, as its parts make the whole."""
    parts = (interval.work_seconds, interval.recovery_seconds)
    whole = interval.repeats * sum(parts)
    if any(time.low > whole + 1 for time in times):
        return True
    total = next((time for time in times if time.covers(whole)), None)
    pieces = [time for time in times if time is not total]
    if total and len(pieces) > 1 and abs(sum(time.high for time in pieces) - whole) <= 1:
        return False
    added = [time for time in times if _NEXT.search(said[: time.start])]
    if interval.repeats == 1 and not interval.recovery_seconds:
        # One continuous ride has one part, so a second one as long as it is more riding too.
        return any(time is not total for time in added)
    return any(not any(time.covers(part) for part in parts) for time in added)


def states_interval(interval: StepInterval, amount: str, rest: str) -> bool:
    """Whether the amount gives the interval's repeats and work time, and the amount or the rest its
    recovery. A time right after "4 times" is the work, so a swapped recovery isn't taken for it.
    Repeats with no recovery are also one ride as long as all of them."""
    said = _spelled_out(amount)
    times = _times(said)
    counted = [
        time
        for time in times
        if (count := _COUNTED.search(said[: time.start])) and int(count[1]) != 1
    ]
    single = [time for time in times if time not in counted]
    whole = interval.repeats * interval.work_seconds
    if not interval.recovery_seconds and any(time.covers(whole) for time in single):
        interval = interval.model_copy(update={"repeats": 1, "work_seconds": whole})
    if _leaves_out(interval, said, times):
        return False
    candidates = single if interval.repeats == 1 else counted or times
    work = next((time for time in candidates if time.covers(interval.work_seconds)), None)
    if work is None:
        return False
    if interval.repeats > 1 and not _says_count(said, times, interval.repeats):
        return False
    rests = _times(_spelled_out(rest))
    if interval.recovery_seconds:
        others = [time for time in times if time is not work] + rests
        return any(time.covers(interval.recovery_seconds) for time in others)
    return interval.repeats == 1 or not any(time.high for time in rests)


def interval_problems(where: str, workout: WorkoutDraft, brief: PlanBrief) -> Iterator[PlanProblem]:
    """What is wrong with a timed workout: its cool-down, and the intervals of each phase."""
    if workout.steps and workout.steps[-1].kind != "cool_down":
        yield PlanProblem(code="missing", where=where, detail="cool_down as the last step")
    phases = len(brief.phases)
    totals = [0] * phases
    for number, step in enumerate(workout.steps, start=1):
        at = f"{where} step {number}"
        if len(step.intervals) != phases:
            detail = f"intervals: {len(step.intervals)}/{phases}"
            yield PlanProblem(code="wrong_count", where=at, detail=detail)
            continue
        yield from _mismatches(at, step)
        for phase, ride in enumerate(step.intervals):
            totals[phase] += ride.repeats * (ride.work_seconds + ride.recovery_seconds)
    for number, total in enumerate(totals, start=1):
        if total > brief.session_minutes * 60:
            minutes = f"{math.ceil(total / 60)} of {brief.session_minutes} minutes"
            yield PlanProblem(code="over_time", where=where, detail=f"phase {number}: {minutes}")


def _mismatches(where: str, step: StepDraft) -> Iterator[PlanProblem]:
    # A wrong number of amounts is a problem of its own.
    for number, (ride, amount) in enumerate(zip(step.intervals, step.amounts, strict=False), 1):
        if not states_interval(ride, amount, step.rest):
            detail = (
                f'phase {number}: "{amount}" with rest "{step.rest}" is not '
                f"{ride.repeats} x {ride.work_seconds} s, "
                f"{ride.recovery_seconds} s recovery"
            )
            yield PlanProblem(code="interval_mismatch", where=where, detail=detail)
