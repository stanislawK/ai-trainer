"""The gym an arrival names is looked up among the athlete's saved gyms, then in the local
OpenStreetMap directory, before the proposal is asked, on PostgreSQL (PRD 0015 B17, B29, B32, G10,
ADR-0015, ADR-0027, #1028). The model's output is scripted."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update

from ai_trainer.adapters.orm import ClarificationOrm
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.application.reply import ClarificationAnswered, answer_clarification
from ai_trainer.domain.clarification import (
    ClarificationNotFoundError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.venue_directory import DirectoryVenueEntry
from ai_trainer.domain.venues import (
    Discipline,
    InvalidVenueNameError,
    VenueDetails,
    VenueNotFoundError,
)
from tests.integration.test_climbing_gym_grades import _START
from tests.integration.test_climbing_named_gym import _Climber
from tests.integration.test_eiger_arrival import (
    _BATCH,
    Factory,
    _arriving,
    _batch,
    _gyms,
    _open,
    _proposed,
    _stored,
    _written,
)
from tests.integration.test_eiger_correction import _mistaken

_LONG_NAME = "EIGER - Ściana wspinaczkowa"
_EIGER_ROW = ("Eiger", "Wrocław")
_MURALLS = (
    ("Murall Annopol", "Warszawa"),
    ("Murall Górczewska", None),
    ("Murall Krakowska", "Warszawa"),
)
_AT_MURALL = "I'm at Murall climbing gym for lead climbing"


def _entry(name: str, city: str | None) -> DirectoryVenueEntry:
    # An ID of its own, so tests on other workers never wait for each other's row.
    osm_id = uuid4().int % 10**15 + 1
    return DirectoryVenueEntry(
        osm_type="node",
        osm_id=osm_id,
        name=name,
        city=city,
        country="PL",
        latitude=51.1,
        longitude=17.0,
        source_url=f"https://www.openstreetmap.org/node/{osm_id}",
    )


async def _with_directory(
    factory: Factory, rows: Sequence[tuple[str, str | None]], *gyms: VenueDetails
) -> _Climber:
    ada = await _arriving(factory, f"eiger-directory-{uuid4()}", *gyms)
    directory = SqlAlchemyVenueDirectoryRepository(factory)
    await directory.upsert_many([_entry(*row) for row in rows], fetched_at=_START)
    ada.services = replace(ada.services, venue_directory=directory)
    return ada


async def _asked(ada: _Climber, text: str, *, minutes: int = 1) -> StoredClarification:
    [question] = (await _open(ada, text, minutes=minutes)).clarifications
    return question


async def _answer(
    ada: _Climber, question: StoredClarification, option: str, gym_name: str | None = None
) -> StoredClarification:
    settled = await answer_clarification(
        ada.user_id,
        question.id,
        [option],
        timezone="Europe/Warsaw",
        services=ada.services,
        gym_name=gym_name,
    )
    assert isinstance(settled, ClarificationAnswered)
    assert settled.reply.messages == []
    return settled.clarification


def _options(question: StoredClarification) -> list[str]:
    return [option.id for option in question.clarification.options]


def _shown(question: StoredClarification) -> list[dict[str, str]]:
    return [option.params for option in question.clarification.options]


# AC 1 (#1028)
async def test_eiger_directory_matches_verified_eiger_with_attribution(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW, *_MURALLS])
    assert ada.services.venue_directory is not None
    [row] = [v for v in await ada.services.venue_directory.list_all() if v.name == "Eiger"]

    question = await _proposed(ada)

    assert question.clarification.context == {
        "name": "Eiger",
        "discipline": "lead",
        "venue_id": None,
        "typed_name": "eiger Wroclaw",
        "directory": {
            "directory_venue_id": str(row.id),
            "name": "Eiger",
            "city": "Wrocław",
            "source": "openstreetmap",
            "source_url": row.source_url,
            "fetched_at": _START.isoformat().replace("+00:00", "Z"),
            "attribution": "© OpenStreetMap contributors",
            "licence_url": "https://www.openstreetmap.org/copyright",
        },
    }
    assert _options(question) == ["confirm"]
    assert await _written(ada) == (0, 0, 0)

    answered = await _answer(ada, question, "confirm")

    [gym] = await _gyms(ada)
    assert (gym.name, gym.disciplines) == ("Eiger", (Discipline.LEAD,))
    assert (gym.boulder_grading, gym.route_grading) == (None, None)
    context = answered.clarification.context
    assert context["venue_id"] == str(gym.id)
    assert context["directory"] == question.clarification.context["directory"]


# AC 1 (#1028)
@pytest.mark.parametrize(
    ("listed", "saved", "proposed"),
    [
        ([(_LONG_NAME, "Wrocław")], (), _LONG_NAME),
        ([_EIGER_ROW], (VenueDetails(name=_LONG_NAME),), _LONG_NAME),
        ([], (), "eiger Wroclaw"),
    ],
    ids=["listed", "saved", "neither"],
)
async def test_eiger_directory_uses_the_long_name_only_when_listed_or_saved(
    db_session_factory: Factory,
    listed: list[tuple[str, str | None]],
    saved: tuple[VenueDetails, ...],
    proposed: str,
) -> None:
    ada = await _with_directory(db_session_factory, listed, *saved)

    question = await _proposed(ada)

    assert question.clarification.context["name"] == proposed
    await _answer(ada, question, "confirm")
    assert [gym.name for gym in await _gyms(ada)] == [proposed]


# AC 2 (#1028)
async def test_eiger_directory_several_hits_offer_choices_and_another_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(
        db_session_factory, [_EIGER_ROW, *_MURALLS, ("Murall Zabrze", "Zabrze")]
    )

    question = await _asked(ada, _AT_MURALL)

    # Within the limit of 4, "Another gym" included.
    assert _shown(question) == [
        {"name": "Murall Annopol", "city": "Warszawa"},
        {"name": "Murall Górczewska"},
        {"name": "Murall Krakowska", "city": "Warszawa"},
        {},
    ]
    assert _options(question)[-1] == "another"
    assert question.clarification.context["name"] == "Murall"
    assert await _written(ada) == (0, 0, 0)


# AC 2 (#1028)
async def test_eiger_directory_pick_saves_only_the_picked_gym(db_session_factory: Factory) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS)
    question = await _asked(ada, _AT_MURALL)
    picked = _options(question)[2]

    answered = await _answer(ada, question, picked)

    [gym] = await _gyms(ada)
    assert (gym.name, gym.disciplines) == ("Murall Krakowska", (Discipline.LEAD,))
    assert (answered.status, answered.answer_option_ids) == ("answered", (picked,))
    context = answered.clarification.context
    assert (context["name"], context["typed_name"]) == ("Murall Krakowska", "Murall")
    assert context["venue_id"] == str(gym.id)
    assert isinstance(context["directory"], dict)
    assert context["directory"]["directory_venue_id"] == picked


# AC 2 (#1028)
async def test_eiger_directory_pick_of_a_saved_gym_reuses_it(db_session_factory: Factory) -> None:
    saved = [VenueDetails(name=name) for name, _ in _MURALLS]
    ada = await _with_directory(db_session_factory, _MURALLS, *saved)
    before = await _gyms(ada)
    question = await _asked(ada, _AT_MURALL)
    assert _options(question) == [*(str(gym.id) for gym in before), "another"]

    answered = await _answer(ada, question, str(before[1].id))

    assert answered.clarification.context["venue_id"] == str(before[1].id)
    assert answered.clarification.context["name"] == before[1].name
    assert await _gyms(ada) == before


# AC 2 (#1028)
async def test_eiger_directory_another_gym_keeps_the_typed_name_and_saves_nothing(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS)
    question = await _asked(ada, _AT_MURALL)

    kept = await _answer(ada, question, "another")

    assert kept == await _stored(ada, question)
    assert (kept.id, kept.status, _options(kept)) == (question.id, "open", ["confirm"])
    assert kept.clarification.context == {"name": "Murall", "discipline": "lead", "venue_id": None}
    assert await _written(ada) == (0, 0, 0)

    await _answer(ada, kept, "confirm")
    assert [gym.name for gym in await _gyms(ada)] == ["Murall"]


# AC 3 (#1028)
@pytest.mark.parametrize("case", ["off", "empty", "unlisted"])
async def test_eiger_directory_without_a_match_keeps_the_typed_name(
    db_session_factory: Factory, case: str
) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS if case == "unlisted" else ())
    if case == "off":
        ada.services = replace(ada.services, venue_directory=None)

    question = await _proposed(ada)

    assert question.clarification.context == {
        "name": "eiger Wroclaw",
        "discipline": "lead",
        "venue_id": None,
    }
    assert _options(question) == ["confirm"]
    assert question.clarification.allow_free_text
    assert await _written(ada) == (0, 0, 0)

    answered = await _answer(ada, question, "confirm", gym_name="Eiger Fabryczna")

    [gym] = await _gyms(ada)
    assert gym.name == "Eiger Fabryczna"
    assert answered.clarification.context == {
        "name": "Eiger Fabryczna",
        "discipline": "lead",
        "venue_id": str(gym.id),
    }


# AC 3 (#1028)
async def test_eiger_directory_edited_name_is_what_confirm_saves(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW])
    question = await _proposed(ada)

    with pytest.raises(InvalidVenueNameError):
        await _answer(ada, question, "confirm", gym_name="  ")
    assert (await _stored(ada, question)).status == "open"
    answered = await _answer(ada, question, "confirm", gym_name=" Eiger  Fabryczna ")

    [gym] = await _gyms(ada)
    assert gym.name == "Eiger Fabryczna"
    assert answered.clarification.context == {
        "name": "Eiger Fabryczna",
        "discipline": "lead",
        "venue_id": str(gym.id),
    }


async def test_eiger_directory_edited_name_drops_the_saved_match(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(
        db_session_factory, [_EIGER_ROW], VenueDetails(name="Avatar"), VenueDetails(name="Eiger")
    )
    avatar, eiger = await _gyms(ada)
    question = await _proposed(ada)
    assert question.clarification.context["venue_id"] == str(eiger.id)

    answered = await _answer(ada, question, "confirm", gym_name="avatar")

    assert answered.clarification.context["venue_id"] == str(avatar.id)
    assert await _gyms(ada) == [avatar, eiger]


async def test_eiger_directory_name_sent_back_unedited_keeps_its_source(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW])

    answered = await _answer(ada, await _proposed(ada), "confirm", gym_name="Eiger")

    assert "directory" in answered.clarification.context


async def test_eiger_directory_edited_name_comes_only_with_confirm(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS)
    question = await _asked(ada, _AT_MURALL)

    for option in _options(question):
        with pytest.raises(UnknownOptionError):
            await _answer(ada, question, option, gym_name="Murall Bielany")

    assert await _stored(ada, question) == question
    assert await _written(ada) == (0, 0, 0)


async def test_eiger_directory_edited_name_answers_no_other_question(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, f"eiger-directory-{uuid4()}")
    before = await chat.written()

    with pytest.raises(UnknownOptionError):
        await _answer(chat.ada, chat.card, str(chat.candidate), gym_name="Eiger")

    assert await chat.state() == ("pending", "open")
    assert await chat.written() == before


async def test_eiger_directory_saved_gym_wins_over_the_directory(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW], VenueDetails(name="EIGER"))
    [saved] = await _gyms(ada)

    question = await _proposed(ada)

    assert question.clarification.context == {
        "name": "EIGER",
        "discipline": "lead",
        "venue_id": str(saved.id),
        "typed_name": "eiger Wroclaw",
    }
    await _answer(ada, question, "confirm")
    assert await _gyms(ada) == [saved]


# Tenancy (ADR-0027 invariant 5)
async def test_eiger_directory_never_matches_another_athletes_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS)
    eve = await _with_directory(db_session_factory, (), VenueDetails(name="Eiger"))
    [theirs] = await _gyms(eve)

    question = await _proposed(ada)
    assert question.clarification.context["venue_id"] is None
    assert question.clarification.context["name"] == "eiger Wroclaw"

    choices = await _asked(ada, _AT_MURALL, minutes=2)
    for option in ("another", _options(choices)[0]):
        with pytest.raises(ClarificationNotFoundError):
            await _answer(eve, choices, option)
    proposals = eve.services.venue_proposals
    assert proposals is not None
    with pytest.raises(ClarificationNotFoundError):
        await proposals.keep_open(eve.user_id, choices.id, choices.clarification)

    # Even an option that names it is read as the athlete's own, and isn't.
    document = choices.clarification.model_dump(mode="json")
    document["options"][0]["id"] = str(theirs.id)
    async with db_session_factory() as session:
        await session.execute(
            update(ClarificationOrm)
            .where(ClarificationOrm.id == choices.id)
            .values(clarification=document)
        )
        await session.commit()
    with pytest.raises(VenueNotFoundError):
        await _answer(ada, choices, str(theirs.id))
    assert (await _stored(ada, choices)).status == "open"
    assert await _written(ada) == (0, 0, 0)
    assert await _gyms(eve) == [theirs]


async def test_eiger_directory_stale_option_is_refused(db_session_factory: Factory) -> None:
    ada = await _with_directory(db_session_factory, _MURALLS)
    question = await _asked(ada, _AT_MURALL)
    picked = _options(question)[0]
    await _answer(ada, question, "another")
    proposals = ada.services.venue_proposals
    assert proposals is not None

    # From a tab that still shows the choices, and past it, on the locked row itself.
    with pytest.raises(UnknownOptionError):
        await _answer(ada, question, picked)
    for option in (picked, "another"):
        with pytest.raises(UnknownOptionError):
            await proposals.confirm(ada.user_id, question.id, option_id=option, confirmed_at=_START)

    assert (await _stored(ada, question)).status == "open"
    assert await _written(ada) == (0, 0, 0)


@pytest.mark.parametrize("minutes", [5, 7], ids=["first-log", "later-log"])
async def test_eiger_directory_log_naming_the_typed_gym_uses_the_confirmed_one(
    db_session_factory: Factory, minutes: int
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW])
    await _answer(ada, await _proposed(ada), "confirm")
    [eiger] = await _gyms(ada)
    assert eiger.name == "Eiger"
    if minutes > 5:
        await ada.log(_BATCH, _batch())

    draft, _ = await ada.log(
        "At eiger Wroclaw: vi, vi+ and vi.1", _batch(gym="Eiger Wroclaw"), minutes=minutes
    )

    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (eiger.id, None)
    away, _ = await ada.log("At Makak: vi", _batch(gym="Makak"), minutes=minutes + 1)
    assert (away.athlete_venue_id, away.draft.new_gym_name) == (None, "Makak")


async def test_eiger_directory_first_log_with_accents_restored_is_at_the_confirmed_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [_EIGER_ROW])
    await _answer(ada, await _proposed(ada), "confirm")
    [eiger] = await _gyms(ada)

    draft, _ = await ada.log("At eiger Wroclaw: vi", _batch(gym="Eiger Wrocław"), minutes=5)

    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (eiger.id, None)


async def test_eiger_directory_name_is_saved_with_single_spaces(
    db_session_factory: Factory,
) -> None:
    ada = await _with_directory(db_session_factory, [("Eiger  Wall", "Wrocław")])
    question = await _proposed(ada)
    assert question.clarification.context["name"] == "Eiger Wall"

    await _answer(ada, question, "confirm")

    assert [gym.name for gym in await _gyms(ada)] == ["Eiger Wall"]


async def test_eiger_directory_lists_rows_without_a_request_to_openstreetmap(
    db_session_factory: Factory,
) -> None:
    directory = SqlAlchemyVenueDirectoryRepository(db_session_factory)
    later = _START + timedelta(days=1)
    entry = _entry("Eiger", None)
    await directory.upsert_many([entry], fetched_at=later)

    [row] = [venue for venue in await directory.list_all() if venue.osm_id == entry.osm_id]

    assert (row.name, row.city, row.fetched_at) == ("Eiger", None, later)
