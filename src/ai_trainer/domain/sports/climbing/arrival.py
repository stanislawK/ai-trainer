"""A message that only says the athlete is at a gym for lead climbing (PRD 0015 B27, B29, #1026),
read by code, and what the first log after it may take from it. Anything that is more than an
arrival, such as a grade, a count or a question, is no arrival: it goes on as any message does.
Also read here: the correction of an arrival once mistaken for an exercise (#1027)."""

import re
from difflib import SequenceMatcher

from ai_trainer.domain.sports.climbing.normalize import detect_scale
from ai_trainer.domain.venues import (
    Discipline,
    InvalidVenueNameError,
    VenueArrival,
    validate_venue_name,
)

_ARRIVAL = re.compile(
    r"(?:i am|i['\u2019]?m)(?: now)? (?:on|at|in) (?P<name>.+?)(?: climbing)? gym"
    r" for (?:some )?lead(?: climbing)?[.!]?",
    re.IGNORECASE,
)
_NOT_IN_A_NAME = re.compile(r"[,;:?!\n]")
# A roman numeral reads as a UIAA grade, and a bare number as a count or a gym's own grade.
_GRADE_OR_COUNT = re.compile(r"[0-9]+x?|x[0-9]+|[ivx]+[+-]?", re.IGNORECASE)

_OUTDOORS = re.compile(
    r"\b(?:outdoors?|outside|crags?|rocks?|plener\w*|na zewn\w+|skał\w*|skal(?:e|ach|kach|ki))\b",
    re.IGNORECASE,
)
_OTHER_DISCIPLINE = re.compile(
    r"\b(?:boulder\w*|bulder\w*|problem\w*|top[- ]?rop\w*|tr|auto[- ]?belay\w*"
    r"|bald\w*|wędk\w*|wedk\w*)\b",
    re.IGNORECASE,
)
# Words that make the "name" a sentence of its own: an ascent, or a gym still looked for.
_SENTENCE = re.compile(
    r"\b(?:climbed|led|sent|did|done|finished|flash(?:ed)?|onsight(?:ed)?|os|redpoint(?:ed)?|rp"
    r"|routes?|need|search|looking|with|and|not)\b",
    re.IGNORECASE,
)
# "the Murall" is Murall; a capital, as in "The Arch", is the name's own.
_ARTICLE = re.compile(r"^(?:the|an?|my|our)\s+(?=\S)")
# A name that ends on one of these names no gym: "at the climbing gym", "in a new climbing gym".
_NAMELESS_ENDS = frozenset(
    {"a", "an", "the", "my", "our", "this", "that", "some", "any", "new", "local", "climbing"}
)

_CORRECTION = re.compile(
    r"(?:no[,.]? )?(?:(?:it|this|that)(?: is|['\u2019]?s) not|(?:it|this|that) isn['\u2019]?t)"
    r" (?:an? )?(?P<exercise>\w+)[.,;!]? (?:(?:and|but) )?"
    r"(?:i (?:want|need|wanted) to |i(?: woul|['\u2019]?)d like to )?log(?: in)?"
    r"(?: (?:some|my|a))?(?: lead)? (?P<sport>\w+)(?: session)?[.!]?",
    re.IGNORECASE,
)
# How alike a misspelt word must be: "excersise" is 0.82 like exercise and "clombing" 0.88 like
# climbing, while "clubbing" is 0.75 and "cycling" less.
_EXERCISE_LIKENESS = 0.8
_CLIMBING_LIKENESS = 0.85


def read_arrival(message: str) -> VenueArrival | None:
    """The gym as typed, without an article before it, and lead, when that is all the message
    says."""
    found = _ARRIVAL.fullmatch(message.strip())
    if found is None:
        return None
    typed = _ARTICLE.sub("", found["name"].strip())
    try:
        name = validate_venue_name(typed)
    except InvalidVenueNameError:
        return None
    if not _could_be_a_gym(typed):
        return None
    return VenueArrival(name=name, discipline=Discipline.LEAD)


def _could_be_a_gym(name: str) -> bool:
    words = name.split()
    return (
        words[-1].casefold() not in _NAMELESS_ENDS
        and not any(
            pattern.search(name)
            for pattern in (_NOT_IN_A_NAME, _SENTENCE, _OUTDOORS, _OTHER_DISCIPLINE)
        )
        and not any(_GRADE_OR_COUNT.fullmatch(word) or detect_scale(word) for word in words)
    )


def corrects_to_climbing(message: str) -> bool:
    """Whether the whole message says "this is not an exercise" and that climbing is what to log
    (#1027), even with either word misspelt."""
    found = _CORRECTION.fullmatch(" ".join(message.split()))
    return (
        found is not None
        and _likeness(found["exercise"], "exercise") >= _EXERCISE_LIKENESS
        and _likeness(found["sport"], "climbing") >= _CLIMBING_LIKENESS
    )


def _likeness(typed: str, word: str) -> float:
    return SequenceMatcher(None, typed.casefold(), word).ratio()


def inherits_gym(message: str) -> bool:
    """Whether a log may be at the confirmed gym: not one climbed outdoors."""
    return _OUTDOORS.search(message) is None


def inherits_discipline(message: str) -> bool:
    """Whether a log's climbs may take the confirmed discipline: not when it names another, has a
    V grade, which only a boulder has, or was climbed outdoors."""
    return (
        inherits_gym(message)
        and _OTHER_DISCIPLINE.search(message) is None
        and not any(detect_scale(word.strip(".,;:!?()")) == "v" for word in message.split())
    )
