"""Storing one draft on its own, and the question of a reply part saved after the drafts."""

from datetime import timedelta
from uuid import uuid4

from ai_trainer.application.chat import PHOTO_MESSAGE_LABEL
from ai_trainer.application.ports.conversation import TemplateRef
from ai_trainer.application.reply.save import save
from ai_trainer.application.reply.shared import Answer
from ai_trainer.application.reply.store_draft import store_draft
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    SAME_SESSION_NEW_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, MachineNew
from ai_trainer.domain.training import SessionDraft
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    reply_services,
)


def _gym_draft(exercise: Exercise) -> SessionDraft:
    return SessionDraft(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=GymPayload(activities=[exercise]).model_dump(mode="json"),
    )


async def test_a_follow_up_gym_log_stored_alone_fills_the_pending_photo_draft() -> None:
    chat = InMemoryChatRepository()
    drafts = InMemoryDraftRepository()
    drafts.questions = InMemoryClarificationRepository()
    user_id = uuid4()
    conversation_id = await chat.conversation_of(user_id)
    services = reply_services(chat, drafts=drafts, clarifications=drafts.questions)
    photo = await chat.add(user_id, conversation_id, ChatRole.USER, PHOTO_MESSAGE_LABEL, FROZEN_NOW)
    empty = Exercise(
        exercise_id=uuid4(),
        name_as_typed="Leg Press",
        measure="load_reps",
        sets=[GymSet()],
        machine_new=MachineNew(label="Technogym leg press", kind="leg press"),
    )
    pending = await drafts.add(
        user_id,
        conversation_id,
        photo.id,
        GYM_SPORT_ID,
        _gym_draft(empty),
        payload_version=9,
        created_at=FROZEN_NOW,
    )
    follow_up = await chat.add(
        user_id, conversation_id, ChatRole.USER, "3x10", FROZEN_NOW + timedelta(minutes=5)
    )

    stored, question = await store_draft(
        user_id,
        follow_up,
        sport_id=GYM_SPORT_ID,
        draft=_gym_draft(
            Exercise(name_as_typed="exercise", measure="load_reps", sets=[GymSet(reps=10)])
        ),
        payload_version=9,
        template=TemplateRef(id="gym.extract", version=1),
        services=services,
    )

    assert (stored.id, question) == (pending.id, None)
    assert [draft.id for draft in drafts.all_of(user_id)] == [pending.id]


async def test_a_fixed_part_with_a_question_keeps_it_in_the_reply() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    services = reply_services(chat)
    asked = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, "Hm", FROZEN_NOW
    )
    question = Clarification(
        question="Which one?",
        options=(ChoiceOption(id=NEW_SESSION_OPTION, copy_key=SAME_SESSION_NEW_COPY_KEY),),
        pending=LOG_KIND,
    )
    not_yet = Answer("Not yet", TemplateRef(id="not_yet", version=2), (), question=question)

    done = await save(user_id, asked, [not_yet], services)

    assert [stored.clarification for stored in done.clarifications] == [question]
