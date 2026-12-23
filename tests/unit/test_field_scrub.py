"""The export's scrub of emails, phone numbers and the owner's name (ADR-0038, #805). Every name,
address and number here is invented."""

import unicodedata

import pytest

from ai_trainer.domain.field_export import scrub_personal_data

NAME = "Żaneta Łątkowska"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("write to ada.test+gym@example.com please", "write to [email] please"),
        ("Mail: ADA_TEST@Mail.Example.CO.UK.", "Mail: [email]."),
        ("<ada@example.com>, (bob@example.org)", "<[email]>, ([email])"),
        ("mailto:żaneta@przykład.pl", "mailto:[email]"),
        ("żaneta.łątkowska@example.com", "[email]"),
    ],
    ids=["plus", "upper", "brackets", "unicode", "holds-the-name"],
)
def test_scrub_replaces_email(text: str, expected: str) -> None:
    assert scrub_personal_data(text, name=NAME) == expected


def test_scrub_replaces_an_email_typed_with_decomposed_letters() -> None:
    text = unicodedata.normalize("NFD", "pisz: józef@example.com")

    assert scrub_personal_data(text, name=None) == "pisz: [email]"


@pytest.mark.parametrize(
    "number",
    [
        "+48 600 000 123",
        "+48600000123",
        "(+48) 600-000-123",
        "0048 600 000 123",
        "+44 (0)20 7946 0958",
        "+33 6 12 34 56 78",
        "+49 171/1234567",
        "600000123",
        "48600000123",
        "600 000 123",
        "600-000-123",
        "600.000.123",
        "600\u00a0000\u00a0123",
        "22 123 45 67",
        "06 12 34 56 78",
        "06.12.34.56.78",
        "0171 1234567",
        "020 7946 0958",
        "600\u2013000\u2013123",
        "600\u2011000\u2011123",
        "+48 600\u2212000\u2212123",
        "600/000/123",
        "600 00 01 23",
        "100 100 100",
    ],
)
def test_scrub_replaces_phone_number(number: str) -> None:
    scrubbed = scrub_personal_data(f"call {number}, thanks", name=NAME)

    assert "[phone]" in scrubbed
    assert not any(char.isdigit() for char in scrubbed), scrubbed


@pytest.mark.parametrize(
    "text",
    [
        "12 12 10 10 8",
        "bench 5x5 @ 82.5 kg, then 3 x 10 60kg",
        "5x5@80kg, 5x5@82.5kg",
        "100, 100, 100",
        "100 kg 8 8 8 6",
        "bench 100 12 10 10",
        "01\u201312\u20132026 18 10 10",
        "2026-12-01",
        "2026-12-01 18:30",
        "on 01.12.2026 18.30 and 10.01.2026 18.30 100 kg",
        "01/12/2026 and 01-12-26",
        "01.12.26 100 kg",
        "06:30, 45:00 min, 1:05:20",
        "42 195 m, 1 000 000 kg",
        "6a+ 6b 7a, V4",
    ],
)
def test_scrub_keeps_sets_loads_and_dates(text: str) -> None:
    assert scrub_personal_data(text, name=NAME) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hi Żaneta Łątkowska!", "Hi [name]!"),
        ("hi żANETA, ready?", "hi [name], ready?"),
        ("Zaneta did 5x5", "[name] did 5x5"),
        ("LATKOWSKA and łątkowska", "[name] and [name]"),
        ("Łątkowska, Żaneta", "[name], [name]"),
        ("**Żaneta**, _zaneta_", "**[name]**, _[name]_"),
        ("żaneta\n latkowska: 80 kg", "[name]: 80 kg"),
        (unicodedata.normalize("NFD", "Cześć Żaneta!"), "Cześć [name]!"),
    ],
    ids=["whole", "mixed-case", "no-marks", "last", "reversed", "markdown", "newline", "nfd"],
)
def test_scrub_replaces_name_in_mixed_case_and_with_diacritics(text: str, expected: str) -> None:
    assert scrub_personal_data(text, name=NAME) == expected


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("Søren Groß", "soren and GROSS and groß", "[name] and [name] and [name]"),
        ("Zoe O'Testy", "zoë o\u2019testy", "[name]"),
        ("Zaneta", "żaneta squats", "[name] squats"),
        ("Anna-Maria Test", "maria, anna", "[name], [name]"),
        ("A. Testowy", "a set with A. Testowy", "a set with [name]"),
    ],
    ids=["nordic-german", "apostrophe", "text-has-marks", "hyphen", "initial"],
)
def test_scrub_reads_other_european_names(name: str, text: str, expected: str) -> None:
    assert scrub_personal_data(text, name=name) == expected


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("Maria do Teste", "what do I do, Teste?", "what do I do, [name]?"),
        ("Maria do Teste", "maria DO teste", "[name]"),
        ("Al Testowy", "al, ready?", "[name], ready?"),
    ],
    ids=["particle-alone", "particle-in-the-name", "first-name"],
)
def test_scrub_keeps_a_name_particle_that_stands_alone(
    name: str, text: str, expected: str
) -> None:
    assert scrub_personal_data(text, name=name) == expected


def test_scrub_leaves_a_word_that_only_contains_the_name() -> None:
    assert scrub_personal_data("Banana and Annapurna", name="Anna") == "Banana and Annapurna"


@pytest.mark.parametrize("name", [None, "", "  ", "J", "42", "."])
def test_scrub_without_a_usable_name_still_replaces_the_rest(name: str | None) -> None:
    text = "J did 42 kg. Mail ada@example.com or 600 000 123"

    assert scrub_personal_data(text, name=name) == "J did 42 kg. Mail [email] or [phone]"
