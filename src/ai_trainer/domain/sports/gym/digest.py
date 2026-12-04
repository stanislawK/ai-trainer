"""A gym entry's line in a session's digest (ticket #665): its name as typed and its last set,
labelled in the line ("Bench press: last set 80 kg x 5", with a multiplication sign for the x),
built in code from what the set holds.
A value the set doesn't hold stays out, never estimated (ADR-0032 invariant 4)."""

import re

from ai_trainer.domain.exercises import LoggedSet
from ai_trainer.domain.sports.gym.pace import clock_text

# The most lines one session's digest lists; a session with more says it was cut.
MAX_DIGEST_LINES = 8

# Between a load and its reps, and an implement count and its load, as the logged card writes
# them (`components/gym_copy.html`).
TIMES = " \N{MULTIPLICATION SIGN} "

_KG_TEXT = re.compile(r"\s*(\d+(?:[.,]\d+)?)\s*(?:kg|kgs)?\s*", re.IGNORECASE)


def restates_kg(load_original: str | None, load_kg: float | None) -> bool:
    """True when the load as typed is only the kilograms in `load_kg` ("45kg", "62,5 kg")."""
    if load_original is None or load_kg is None:
        return False
    matched = _KG_TEXT.fullmatch(load_original)
    return matched is not None and float(matched[1].replace(",", ".")) == load_kg


def _number(value: float) -> str:
    return f"{round(value, 2):g}"


def _load(last: LoggedSet, implements: int | None) -> str | None:
    if last.band_label is not None:
        return f"{last.band_label} band"
    if last.load_kg is None:
        return None
    load = (
        last.load_original
        if last.load_original is not None and not restates_kg(last.load_original, last.load_kg)
        else f"{_number(last.load_kg)} kg"
    )
    return f"{implements}{TIMES}{load}" if implements is not None and implements > 1 else load


def _distance(metres: float) -> str:
    return f"{_number(metres / 1000)} km" if metres >= 1000 else f"{_number(metres)} m"


def _settings(last: LoggedSet) -> list[str]:
    """The machine settings the athlete stated, as stated (ADR-0032 invariant 6)."""
    settings: list[str] = []
    if last.incline_pct is not None:
        settings.append(f"incline {_number(last.incline_pct)}%")
    if last.machine_level is not None:
        settings.append(f"level {last.machine_level}")
    if last.watts is not None:
        settings.append(f"{last.watts} W")
    return settings


def _values(last: LoggedSet, implements: int | None) -> str:
    load = _load(last, implements)
    reps = None if last.reps is None else f"{last.reps} {'rep' if last.reps == 1 else 'reps'}"
    parts = [f"{load}{TIMES}{last.reps}" if load and last.reps is not None else load or reps]
    if last.distance_m is not None:
        parts.append(_distance(last.distance_m))
    if last.duration_s is not None:
        time = clock_text(last.duration_s)
        parts.append(f"in {time}" if any(parts) else time)
    measured = " ".join(part for part in parts if part)
    return ", ".join(text for text in (measured, *_settings(last)) if text)


def last_set_line(
    name_as_typed: str, *, per_side: bool, implements: int | None, last: LoggedSet | None
) -> str:
    """The entry's line: its last set's load or band, reps, distance, time and machine settings
    as it holds them, "each side" when the entry is per side, and "no numbers logged" when the
    set holds none."""
    values = "" if last is None else _values(last, implements)
    if not values:
        return f"{name_as_typed}: last set: no numbers logged"
    return f"{name_as_typed}: last set {values}{' each side' if per_side else ''}"
