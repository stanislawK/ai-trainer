"""Which gyms a typed name may mean (ADR-0027, #1028): the athlete's own first, then the local
directory's. Names are compared as whole words, never by likeness, and no position is read."""

import re
import unicodedata
from collections.abc import Iterable, Sequence

from ai_trainer.domain.venue_directory import DirectoryVenue
from ai_trainer.domain.venues import MAX_NAME_LENGTH, Venue

# Letters whose stroke is no combining mark, so decomposing leaves them whole.
_STROKES = str.maketrans({"ł": "l", "ø": "o", "đ": "d"})
_NOT_A_WORD = re.compile(r"[\W_]+")
_ARTICLE = re.compile(r"^(?:the|an?) (?=.)")


def fold_name(name: str) -> str:
    """The name's words in lower case, with no diacritics, punctuation or article before them."""
    plain = unicodedata.normalize("NFKD", name.casefold().translate(_STROKES))
    letters = "".join(char for char in plain if not unicodedata.combining(char))
    return _ARTICLE.sub("", _NOT_A_WORD.sub(" ", letters).strip())


def match_saved(
    typed: str, gyms: Sequence[Venue], directory: Sequence[DirectoryVenue]
) -> Sequence[Venue]:
    """The athlete's own gyms the typed name may mean: the one of that name, else those whose
    name holds every typed word but a city's."""
    exact = _own_gym(typed, gyms)
    if exact is not None:
        return [exact]
    name = fold_name(typed)
    if not name:
        return []
    same = [gym for gym in gyms if fold_name(gym.name) == name]
    if same:
        return same
    cities = {fold_name(row.city) for row in directory if row.city} - {""}
    typed_cities = _cities_in(name, cities)
    words = _without(name, typed_cities)
    if not words:
        return []
    return [
        gym
        for gym in gyms
        if words <= set(fold_name(gym.name).split())
        and not _elsewhere(gym, typed_cities, cities, directory)
    ]


def match_directory(typed: str, directory: Sequence[DirectoryVenue]) -> Sequence[DirectoryVenue]:
    """The directory's gyms the typed name may mean: those of that name, with or without their
    city, else those whose name and city hold every typed word. Two rows of one name and city are
    one gym. A name too long to save as the athlete's gym is left out."""
    name = fold_name(typed)
    words = set(name.split())
    rows = _distinct(row for row in directory if len(row.name) <= MAX_NAME_LENGTH)
    exact = [row for row in rows if name in _names(row)]
    return exact or [
        row
        for row in rows
        if words <= set(f"{fold_name(row.name)} {fold_name(row.city or '')}".split())
        and words & set(fold_name(row.name).split())
    ]


def _own_gym(typed: str, gyms: Sequence[Venue]) -> Venue | None:
    """The gym of that name in any letter case, "The" before it or not."""
    name = typed.casefold()
    exact = next((gym for gym in gyms if gym.name.casefold() == name), None)
    if exact is not None:
        return exact
    bare = name.removeprefix("the ")
    return next((gym for gym in gyms if gym.name.casefold().removeprefix("the ") == bare), None)


def _without(name: str, cities: Iterable[str]) -> set[str]:
    """The words of a folded name that are no part of a city it holds, longest city first."""
    rest = f" {name} "
    for city in sorted(cities, key=len, reverse=True):
        rest = rest.replace(f" {city} ", " ")
    return set(rest.split())


def _cities_in(name: str, cities: Iterable[str]) -> set[str]:
    return {city for city in cities if f" {city} " in f" {name} "}


def _elsewhere(
    gym: Venue, typed_cities: set[str], cities: set[str], directory: Sequence[DirectoryVenue]
) -> bool:
    """Whether the gym is in another city than one the athlete typed: its own name says so, or the
    directory knows gyms of this name but none there. One listed with no city may be there."""
    if not typed_cities:
        return False
    name = fold_name(gym.name)
    named_cities = _cities_in(name, cities)
    if named_cities:
        return not named_cities & typed_cities
    listed = [row for row in directory if name in _names(row)]
    return bool(listed) and all(
        row.city and fold_name(row.city) not in typed_cities for row in listed
    )


def _names(row: DirectoryVenue) -> set[str]:
    """What the row's gym is called: its name, alone or with its city on either side."""
    name, city = fold_name(row.name), fold_name(row.city or "")
    return {name, f"{name} {city}".strip(), f"{city} {name}".strip()} - {""}


def _distinct(rows: Iterable[DirectoryVenue]) -> list[DirectoryVenue]:
    first: dict[tuple[str, str], DirectoryVenue] = {}
    for row in rows:
        first.setdefault((fold_name(row.name), fold_name(row.city or "")), row)
    return list(first.values())
