"""Nutrition trimmed from a knowledge passage before an answer specialist reads it (ADR-0036 #701
amendment). Nutrition is a non-goal (PRD 0013, B46), and a prompt rule alone let a mixed
sentence through (#670).

A sentence ends at `.` `!` or `?` and at a line break, so a list item is its own sentence. Each
sentence is split into clauses at `,` `;` and the joining words ` and ` ` with ` ` while `, or the
Polish ` i ` ` oraz `. A sentence that names nutrition is cut at its first nutrition clause: what
follows it can carry its figures without repeating a keyword ("and aim for 300 less"). What is
left is kept only if it has at least `MIN_TRIMMED_WORDS` words and isn't a lone lead-in ("When
trying to lose fat"), which would keep a nutrition-only passage alive. A sentence that names no
nutrition is kept exactly as it was. A bare "deficit" is an exercise name (the deficit deadlift),
so only an energy deficit counts; a calorie or kcal deficit is caught by its first word. The terms
are tightened from feedback, never per failed case."""

import re

MIN_TRIMMED_WORDS = 4

_NUTRITION = re.compile(
    r"\b(?:"
    r"calori\w*|kcal|proteins?|energy\s+deficits?|surplus(?:es)?"
    r"|macros?|macronutrients?|carbs?|carbohydrates?|meals?|diet\w*"
    r"|eat|eats|eating|ate"
    r"|kalori\w*|białk\w*|deficyt\w*\s+energetyczn\w*|posił(?:ek|k\w*)"
    r")\b"
    # Grams per kilogram, also written after a digit with no space: 1.6g/kg.
    r"|(?<![^\W\d_])g(?:rams?)?\s*(?:/|per)\s*kg\b",
    re.IGNORECASE,
)
# A sentence ends at `.` `!` or `?` followed by whitespace, or at a line break; the separator is
# kept as a token.
_SENTENCES = re.compile(r"((?<=[.!?])\s+|\s*\n\s*)")
# One separator token: a comma or semicolon with an optional joining word, or a joining word
# alone. The English words and "oraz" in any case; the Polish "i" only in lower case, so the
# English "I" never splits.
_JOIN = r"(?:(?i:and|with|while|oraz)|i)"
_CLAUSES = re.compile(rf"(\s*[,;]\s*(?:{_JOIN}\s+)?|\s+{_JOIN}\s+)")
# The first words of a clause that only sets up the one after it.
_LEAD_IN = re.compile(
    r"(?:when|if|to|for|while|as|because|since|unless|once"
    r"|jeśli|jeżeli|gdy|kiedy|aby|żeby|by|dla)\b",
    re.IGNORECASE,
)


def strip_nutrition(text: str) -> str:
    """`text` without its nutrition clauses; empty when nothing else is left."""
    if not _NUTRITION.search(text):
        return text
    tokens = _SENTENCES.split(text)
    kept: list[str] = []
    for index in range(0, len(tokens), 2):
        sentence = _strip_sentence(tokens[index])
        if sentence:
            if kept:
                kept.append(tokens[index - 1])
            kept.append(sentence)
    return "".join(kept).strip()


def _strip_sentence(sentence: str) -> str:
    if not _NUTRITION.search(sentence):
        return sentence
    sentence = sentence.strip()
    body = sentence.rstrip(".!?")
    ending = sentence[len(body) :]
    parts = _CLAUSES.split(body)
    kept: list[str] = []
    for index in range(0, len(parts), 2):
        clause = parts[index]
        if _NUTRITION.search(clause):
            break
        if not clause.strip():
            continue
        if kept:
            kept.append(parts[index - 1])
        kept.append(clause)
    remaining = "".join(kept).strip()
    if len(remaining.split()) < MIN_TRIMMED_WORDS:
        return ""
    if len(kept) == 1 and _LEAD_IN.match(remaining):
        return ""
    return remaining + ending
