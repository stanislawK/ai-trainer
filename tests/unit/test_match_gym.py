"""Which gym a log names (PRD 0015 B29, ADR-0027, #976): code matches the name the model read to
the athlete's own gyms, and a new name counts only when the athlete typed it."""

from uuid import UUID, uuid4

import pytest

from ai_trainer.application.reply.extract import extract
from ai_trainer.application.reply.settle import reread_for_gym
from ai_trainer.application.reply.shared import reply_context
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.venues import MAX_NAME_LENGTH, Venue, VenueDetails, match_gym
from tests.chat_support import (
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryVenues,
    ScriptedConversation,
    reply_services,
)

_MURALL = Venue(id=UUID(int=1), name="Murall")
_CAMP = Venue(id=UUID(int=2), name="Camp 4")
_GYMS = (_MURALL, _CAMP)


# AC 2 (#976)
@pytest.mark.parametrize("name", [None, "", "  "], ids=["none", "empty", "blank"])
def test_no_name_matches_no_gym(name: str | None) -> None:
    assert match_gym(name, _GYMS, "Did 5 blue problems at the gym") is None


@pytest.mark.parametrize("name", ["Murall", "murall", " MURALL "])
def test_a_saved_gym_matches_in_any_letter_case(name: str) -> None:
    assert match_gym(name, _GYMS, "At murall, one 6") == _MURALL


def test_extra_spaces_do_not_make_a_new_gym() -> None:
    assert match_gym("camp  4", _GYMS, "At camp  4, one 6") == _CAMP


def test_a_saved_gym_the_message_inflects_still_matches() -> None:
    assert match_gym("Murall", _GYMS, "4 drogi 6a na Murallu") == _MURALL


def test_an_unsaved_gym_the_message_holds_is_a_new_name() -> None:
    assert match_gym("Bloc", _GYMS, "At bloc, one 6") == "Bloc"
    assert match_gym(" Big  Wall", _GYMS, "At Big   Wall, one 6") == "Big Wall"


def test_an_invented_name_is_dropped() -> None:
    assert match_gym("Bloc", _GYMS, "one 6 at the gym") is None


def test_a_name_no_gym_could_have_is_dropped() -> None:
    long = "B" * (MAX_NAME_LENGTH + 1)

    assert match_gym(long, _GYMS, f"At {long}, one 6") is None


async def test_only_a_sport_done_at_a_venue_reads_the_athletes_gyms() -> None:
    chat, venues, conversation = InMemoryChatRepository(), InMemoryVenues(), ScriptedConversation()
    user_id = uuid4()
    murall = await venues.add(user_id, VenueDetails(name="Murall"), when=FROZEN_NOW)
    await venues.add(uuid4(), VenueDetails(name="Bloc"), when=FROZEN_NOW)
    services = reply_services(chat, conversation=conversation, gyms=MyGyms(venues, FixedClock()))
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, "one 6", FROZEN_NOW
    )
    context = await reply_context(user_id, message, "Europe/Warsaw", services)

    await extract(context, "cycling", services)
    assert (conversation.extract_gyms, venues.reads) == ([()], 0)

    await extract(context, "climbing", services)
    assert (conversation.extract_gyms, venues.reads) == ([(), (murall,)], 1)


async def test_a_sport_with_no_gym_grades_keeps_its_payload_at_a_gym() -> None:
    services = reply_services(InMemoryChatRepository(), gyms=MyGyms(InMemoryVenues(), FixedClock()))
    draft = SessionDraft(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload={"sport": "cycling", "activities": []},
    )

    assert await reread_for_gym(uuid4(), "cycling", draft, uuid4(), services) is draft
