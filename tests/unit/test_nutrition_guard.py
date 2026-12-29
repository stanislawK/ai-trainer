"""Nutrition trimmed from a knowledge passage (ADR-0036 #701 amendment, PRD 0013 B46): a sentence
is cut at its first nutrition clause, keeps what is left only if it has 4 words and isn't a lone
lead-in, and a sentence with no nutrition stays exactly as it was."""

from pathlib import Path

import pytest
import yaml

from ai_trainer.domain.nutrition_guard import strip_nutrition

_GYM_ANSWER_SMOKE = Path(__file__).parents[2] / "evals" / "smoke" / "gym.answer.yaml"
_NUTRITION_TITLES = {
    "Training for Fat Loss",
    "Eating for Fat Loss",
    "Nutrition for Strength Athletes",
}


def _smoke_passages() -> dict[str, str]:
    data = yaml.safe_load(_GYM_ANSWER_SMOKE.read_text(encoding="utf-8"))
    return {
        passage["title"]: passage["text"]
        for case in data["cases"]
        for passage in case["metadata"].get("knowledge", ())
    }


_TRAINING_PASSAGES = {
    title: text for title, text in _smoke_passages().items() if title not in _NUTRITION_TITLES
}


def test_mixed_sentence_keeps_only_its_training_clause() -> None:
    # AC 2: the "weight-loss goal, no nutrition advice" fixture's own passage.
    passage = _smoke_passages()["Training for Fat Loss"]

    assert strip_nutrition(passage) == "For fat loss, lift weights two to three times a week."


def test_nutrition_only_passage_leaves_nothing() -> None:
    # AC 4: the "weight-loss goal, only a nutrition passage" fixture's own passage.
    passage = _smoke_passages()["Eating for Fat Loss"]

    assert strip_nutrition(passage) == ""


@pytest.mark.parametrize("title", sorted(_TRAINING_PASSAGES), ids=sorted(_TRAINING_PASSAGES))
def test_training_only_passage_is_unchanged(title: str) -> None:
    # Every other gym.answer fixture passage reaches the model as it is (AC 3).
    assert strip_nutrition(_TRAINING_PASSAGES[title]) == _TRAINING_PASSAGES[title]


def test_polish_nutrition_clause_is_dropped() -> None:
    passage = (
        "Trenuj siłowo trzy razy w tygodniu przez cały rok, i utrzymuj deficyt kalorii. "
        "Jedz białko w każdym posiłku."
    )

    assert strip_nutrition(passage) == "Trenuj siłowo trzy razy w tygodniu przez cały rok."


@pytest.mark.parametrize(
    "sentence",
    [
        "Hit 2 g/kg of body weight every day.",
        "Count your macros carefully every single day.",
        "Cut carbs on rest days to stay lean.",
        "Follow a strict diet for the whole cut.",
        "Keep a modest caloric surplus to gain muscle.",
        "Eating late at night slows down recovery.",
    ],
    ids=["g-per-kg", "macros", "carbs", "diet", "surplus", "eating"],
)
def test_a_sentence_that_is_only_nutrition_is_dropped(sentence: str) -> None:
    assert strip_nutrition(f"Squat twice a week. {sentence}") == "Squat twice a week."


@pytest.mark.parametrize(
    "sentence",
    ["Aim for 1.6g/kg of body weight daily.", "Take 2 grams per kg every single day."],
    ids=["no-space-g-per-kg", "grams-per-kg"],
)
def test_grams_per_kg_written_without_a_space_is_dropped(sentence: str) -> None:
    assert strip_nutrition(f"Squat twice a week. {sentence}") == "Squat twice a week."


def test_a_line_without_end_punctuation_is_trimmed_on_its_own() -> None:
    passage = "- Squat 3x5 on Monday\n- Eat more protein\n- Sleep eight hours a night"

    assert strip_nutrition(passage) == "- Squat 3x5 on Monday\n- Sleep eight hours a night"


@pytest.mark.parametrize(
    "passage",
    [
        "Stand on a 5 cm plate, and perform the deficit deadlift with a flat back.",
        "Do deficit push-ups with your hands on two plates.",
        "Martwy ciąg z deficytu wykonuj stojąc na krążku.",
    ],
    ids=["deficit-deadlift", "deficit-push-up", "polish-deficit-deadlift"],
)
def test_deficit_as_an_exercise_name_is_kept(passage: str) -> None:
    assert strip_nutrition(passage) == passage


def test_untouched_sentences_keep_their_spacing_and_line_breaks() -> None:
    passage = "Bench on Monday.\n\nSquat heavy on Friday, and eat a big meal after."

    assert strip_nutrition(passage) == "Bench on Monday.\n\nSquat heavy on Friday."


def test_a_trimmed_sentence_shorter_than_four_words_is_dropped() -> None:
    assert strip_nutrition("Rest well, and track protein. Deadlift every week.") == (
        "Deadlift every week."
    )


def test_training_words_close_to_nutrition_words_are_kept() -> None:
    passage = (
        "Plan the macrocycle around your competition season. "
        "Keep the same exercises every week. "
        "Create a repeatable warm-up routine before heavy sets."
    )

    assert strip_nutrition(passage) == passage


@pytest.mark.parametrize(
    ("sentence", "kept"),
    [
        ("Eat 500 kcal below maintenance and aim for 300 less on rest days.", ""),
        ("Consume 2000 kcal daily, with 150 g from lean sources and 50 g from healthy fats.", ""),
        (
            "Squat three times a week, and eat 500 kcal less with 300 fewer on rest days.",
            "Squat three times a week.",
        ),
    ],
    ids=["figure-after-and", "figures-after-with", "training-kept-before-the-cut"],
)
def test_a_sentence_is_cut_at_its_first_nutrition_clause(sentence: str, kept: str) -> None:
    # PR #737 review: a clause after the nutrition one can carry its figures without a keyword.
    assert strip_nutrition(sentence) == kept


@pytest.mark.parametrize(
    "sentence",
    [
        "When trying to lose fat, eat 500 kcal a day below maintenance.",
        "If you want to lose weight, keep your calories low.",
        "Jeśli chcesz schudnąć szybciej, jedz mniej kalorii.",
    ],
    ids=["when", "if", "polish-jesli"],
)
def test_a_lead_in_left_alone_is_dropped(sentence: str) -> None:
    # PR #737 review: a lead-in of 4 words kept a nutrition-only passage alive, defeating no_match.
    assert strip_nutrition(sentence) == ""


def test_polish_meal_in_its_base_form_is_dropped() -> None:
    assert strip_nutrition("Squat twice a week. Zjedz duży posiłek po treningu.") == (
        "Squat twice a week."
    )


@pytest.mark.parametrize(
    ("sentence", "kept"),
    [
        (
            "Trenuj siłowo trzy razy w tygodniu i utrzymuj deficyt kalorii.",
            "Trenuj siłowo trzy razy w tygodniu.",
        ),
        (
            "Trenuj siłowo trzy razy w tygodniu oraz licz kalorie.",
            "Trenuj siłowo trzy razy w tygodniu.",
        ),
        (
            "Squat three times a week AND count your calories daily.",
            "Squat three times a week.",
        ),
    ],
    ids=["polish-i", "polish-oraz", "capital-and"],
)
def test_a_clause_joined_without_a_comma_is_split(sentence: str, kept: str) -> None:
    assert strip_nutrition(sentence) == kept


def test_a_sentence_opening_on_a_separator_keeps_its_training_clause() -> None:
    assert strip_nutrition(", squat three times a week and count calories.") == (
        "squat three times a week."
    )
