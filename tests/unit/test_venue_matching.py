"""Which saved or listed gyms a typed name may mean (ADR-0027, #1028)."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ai_trainer.domain.venue_directory import DirectoryVenue
from ai_trainer.domain.venue_matching import fold_name, match_directory, match_saved
from ai_trainer.domain.venues import Venue


def _row(name: str, city: str | None = None) -> DirectoryVenue:
    return DirectoryVenue(
        id=uuid4(),
        osm_type="node",
        osm_id=1,
        name=name,
        city=city,
        country="PL",
        latitude=50,
        longitude=20,
        source_url="https://www.openstreetmap.org/node/1",
        fetched_at=datetime(2026, 12, 30, tzinfo=UTC),
    )


_DIRECTORY = [
    _row("Eiger", "Wrocław"),
    _row("Murall Annopol", "Warszawa"),
    _row("Murall Górczewska"),
    _row("Triblok", "Gdynia"),
    _row("TRIBLOK", "Gdynia"),
    _row("Big Wall", "Bielsko-Biała"),
    _row("Forteca", "Kraków"),
    _row("Forteca", "Gdynia"),
]


@pytest.mark.parametrize(
    ("name", "folded"),
    [
        ("EIGER - Ściana  wspinaczkowa", "eiger sciana wspinaczkowa"),
        ("Łódź_Wall", "lodz wall"),
        ("The Arch", "arch"),
        ("The", "the"),
        ("Thearch", "thearch"),
        ("Straße Ørsted", "strasse orsted"),
        ("--", ""),
    ],
)
def test_fold_name(name: str, folded: str) -> None:
    assert fold_name(name) == folded


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("eiger", ["Eiger"]),
        ("eiger Wroclaw", ["Eiger"]),
        ("Wrocław Eiger", ["Eiger"]),
        ("eiger Krakow", []),
        ("eig", []),
        ("Wroclaw", []),
        ("murall", ["Murall Annopol", "Murall Górczewska"]),
        ("murall warszawa", ["Murall Annopol"]),
        ("gorczewska murall", ["Murall Górczewska"]),
        ("triblok", ["Triblok"]),
        ("big wall bielsko biala", ["Big Wall"]),
        ("forteca", ["Forteca", "Forteca"]),
        ("forteca gdynia", ["Forteca"]),
        ("--", []),
    ],
)
def test_match_directory(typed: str, found: list[str]) -> None:
    assert [row.name for row in match_directory(typed, _DIRECTORY)] == found


def test_match_directory_leaves_out_a_name_too_long_to_save() -> None:
    assert match_directory("eiger", [_row(f"Eiger {'x' * 80}")]) == []


@pytest.mark.parametrize(
    ("typed", "saved", "found"),
    [
        ("ściana", ["Sciana"], ["Sciana"]),
        ("boulder hub", ["Boulder-Hub", "Boulder_Hub"], ["Boulder-Hub", "Boulder_Hub"]),
        ("eiger Wroclaw", ["Eiger", "Avatar"], ["Eiger"]),
        ("murall", ["Murall Annopol", "Murall Bemowo"], ["Murall Annopol", "Murall Bemowo"]),
        ("moja bielsko-biala", ["Moja"], ["Moja"]),
        ("Wroclaw", ["Eiger Wroclaw"], []),
        ("eiger Krakow", ["Eiger"], []),
        ("eiger Krakow", ["Eiger Wroclaw"], []),
        ("forteca krakow", ["Forteca"], ["Forteca"]),
        ("murall gorczewska krakow", ["Murall Górczewska"], ["Murall Górczewska"]),
        ("eiger lublin", ["Eiger"], []),
        ("--", ["Eiger"], []),
        ("murall warszawa", ["Murall Kraków"], []),
        ("murall warszawa", ["Murall Kraków", "Murall Warszawa Wola"], ["Murall Warszawa Wola"]),
        ("murall", ["Murall Kraków"], ["Murall Kraków"]),
    ],
    ids=[
        "accents",
        "same-when-folded",
        "city-ignored",
        "several",
        "city-of-two-words",
        "city-alone",
        "listed-elsewhere",
        "listed-elsewhere-with-its-city",
        "listed-in-both",
        "listed-with-no-city",
        "unknown-city",
        "no-word",
        "named-for-another-city",
        "named-for-the-typed-city",
        "city-only-in-the-saved-name",
    ],
)
def test_match_saved(typed: str, saved: list[str], found: list[str]) -> None:
    gyms = [Venue(id=uuid4(), name=name) for name in saved]

    assert [gym.name for gym in match_saved(typed, gyms, _DIRECTORY)] == found
