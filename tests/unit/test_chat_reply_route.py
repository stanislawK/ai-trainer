"""The streamed reply (PRD-0003 F1, ADR-0008, ADR-0012, ticket #82): `POST /messages` appends a
placeholder that connects to `GET /messages/{id}/reply`, which streams the reply as htmx
partials and ends by swapping in the saved reply, or a retryable error row."""

import re
from html.parser import HTMLParser
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.chat import PHOTO_MESSAGE_LABEL
from ai_trainer.application.machine_photos import PendingPhotoStore
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.parts import AskedAbout
from ai_trainer.application.reply.route import asked_about
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    NOT_YET_TEXT,
    UNLOGGABLE_SPORT,
    FixedClock,
    InMemoryChatRepository,
    ScriptedConversation,
    ScriptedQuestionSport,
    include_chat,
    reply_services,
    sign_in_as,
)

_HTMX = {"HX-Request": "true"}


def _client(
    conversation: ScriptedConversation | None = None,
    chat: InMemoryChatRepository | None = None,
) -> tuple[TestClient, UUID, InMemoryChatRepository]:
    app = FastAPI()
    repository = include_chat(app, build_templates(), chat, conversation=conversation)
    user = sign_in_as(app)
    return TestClient(app), user.id, repository


def _sse_data(body: str) -> list[str]:
    """Each event's data, its `data:` lines joined back with newlines as a browser does."""
    events = [block for block in body.replace("\r\n", "\n").split("\n\n") if block.strip()]
    return [
        "\n".join(
            line.removeprefix("data: ") for line in event.split("\n") if line.startswith("data:")
        )
        for event in events
    ]


async def _asked(chat: InMemoryChatRepository, user_id: UUID, text: str = "hi!") -> ChatMessage:
    return await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, text, FROZEN_NOW
    )


def test_a_sent_message_is_followed_by_a_reply_placeholder_that_connects_once() -> None:
    client, _, chat = _client()

    response = client.post("/messages", data={"message": "hi!"}, headers=_HTMX)

    [(_, asked)] = chat.rows
    assert f'id="reply-{asked.id}"' in response.text
    assert f'hx-sse:connect="/messages/{asked.id}/reply"' in response.text
    assert 'hx-config="sse.reconnect:false sse.pauseOnBackground:false"' in response.text


async def test_hi_streams_chunks_then_swaps_in_the_saved_reply() -> None:
    client, user_id, chat = _client(ScriptedConversation(intents=[[Intent(kind="chitchat")]]))
    asked = await _asked(chat, user_id)

    response = client.get(f"/messages/{asked.id}/reply")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    _routing, _replying, *chunks, final = _sse_data(response.text)
    for chunk, text in zip(chunks, ["Hey! ", "Good to hear from you."], strict=True):
        assert f'hx-target="#reply-{asked.id}-text"' in chunk
        assert 'hx-swap="beforeend"' in chunk
        assert text in chunk
    assert f'hx-target="#reply-{asked.id}"' in final
    assert 'hx-swap="innerHTML"' in final
    assert "Hey! Good to hear from you." in final
    assert "hx-sse:connect" not in final


async def test_a_streamed_reply_survives_a_reload() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    client.get(f"/messages/{asked.id}/reply")
    page = client.get("/")

    assert "Hey! Good to hear from you." in page.text
    assert "hx-sse:connect" not in page.text


async def test_a_reload_before_the_reply_came_through_reconnects_for_it() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    page = client.get("/")

    assert f'hx-sse:connect="/messages/{asked.id}/reply"' in page.text


async def test_a_log_for_a_sport_without_an_extraction_streams_the_not_yet_reply() -> None:
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport=UNLOGGABLE_SPORT)]]
    )
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id, "log my row")

    response = client.get(f"/messages/{asked.id}/reply")

    assert NOT_YET_TEXT.replace("'", "&#39;") in _sse_data(response.text)[-1]
    assert conversation.chitchatted == []


async def test_streamed_text_is_escaped() -> None:
    conversation = ScriptedConversation(chunks=["<b>bold</b>"])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    response = client.get(f"/messages/{asked.id}/reply")

    assert "<b>bold</b>" not in response.text
    assert "&lt;b&gt;bold&lt;/b&gt;" in response.text


async def test_a_timeout_ends_the_stream_with_a_retryable_error_row() -> None:
    conversation = ScriptedConversation(chitchat_outcomes=[LlmCallOutcome.TIMEOUT])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    response = client.get(f"/messages/{asked.id}/reply")

    final = _sse_data(response.text)[-1]
    assert f'hx-target="#reply-{asked.id}"' in final
    assert 'hx-swap="innerHTML"' in final
    assert "took too long" in final
    assert f'hx-get="/messages/{asked.id}/retry"' in final
    assert [message for _, message in chat.rows] == [asked]


async def test_an_error_ends_the_stream_with_a_retryable_error_row() -> None:
    conversation = ScriptedConversation(route_outcomes=[LlmCallOutcome.ERROR])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert "didn't come through" in final
    assert f'hx-get="/messages/{asked.id}/retry"' in final


async def test_a_failed_gym_answer_shows_the_retry_row() -> None:
    conversation = ScriptedConversation(
        intents=[[Intent(kind="ask_training_question")]],
        answer_outcomes=[LlmCallOutcome.ERROR, LlmCallOutcome.SUCCESS],
    )
    app = FastAPI()
    chat = include_chat(
        app,
        build_templates(),
        conversation=conversation,
        question_sport=ScriptedQuestionSport(sport="gym"),
    )
    user = sign_in_as(app)
    client = TestClient(app)
    asked = await _asked(chat, user.id, "How is my bench going?")

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert len(conversation.answered) == 1
    assert "didn't come through" in final
    assert f'hx-get="/messages/{asked.id}/retry"' in final
    # Nothing was saved, so the retry streams a fresh answer.
    retried = client.get(f"/messages/{asked.id}/reply").text
    assert len(conversation.answered) == 2
    assert "is 45 kg." in retried


async def test_retry_swaps_the_error_row_for_a_fresh_placeholder_and_the_stream_replies() -> None:
    conversation = ScriptedConversation(
        chitchat_outcomes=[LlmCallOutcome.TIMEOUT, LlmCallOutcome.SUCCESS]
    )
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)
    client.get(f"/messages/{asked.id}/reply")

    placeholder = client.get(f"/messages/{asked.id}/retry", headers=_HTMX)
    streamed = client.get(f"/messages/{asked.id}/reply")

    assert placeholder.status_code == 200
    assert f'hx-sse:connect="/messages/{asked.id}/reply"' in placeholder.text
    assert "Hey! Good to hear from you." in _sse_data(streamed.text)[-1]
    assert len(conversation.chitchatted) == 2


async def test_another_users_message_gets_404_for_its_reply_and_its_retry() -> None:
    chat = InMemoryChatRepository()
    theirs = await _asked(chat, uuid4())
    conversation = ScriptedConversation()
    client, _, _ = _client(conversation, chat)

    assert client.get(f"/messages/{theirs.id}/reply").status_code == 404
    assert client.get(f"/messages/{theirs.id}/retry", headers=_HTMX).status_code == 404
    assert conversation.routed == []


def test_an_unknown_message_gets_404() -> None:
    client, _, _ = _client()

    assert client.get(f"/messages/{uuid4()}/reply").status_code == 404


def test_a_malformed_message_id_is_refused() -> None:
    client, _, _ = _client()

    assert client.get("/messages/not-a-uuid/reply").status_code == 422


async def test_history_shows_a_reply_as_the_assistants_text_without_a_bubble() -> None:
    client, user_id, chat = _client()
    await _asked(chat, user_id)
    await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.ASSISTANT, "Hey there.", FROZEN_NOW
    )

    page = client.get("/").text

    reply = re.search(r'<div class="chat-message flex gap-2\.5"[^>]*>.*?</div>', page, re.S)
    assert reply is not None
    assert "Hey there." in reply.group(0)
    assert "bg-primary/20" not in reply.group(0)


def test_a_sent_message_shows_the_thinking_indicator_until_its_first_token() -> None:
    client, _, chat = _client()

    response = client.post("/messages", data={"message": "hi!"}, headers=_HTMX)

    [(_, asked)] = chat.rows
    indicator = re.search(r"<div[^>]*data-thinking[^>]*>.*?Thinking…", response.text, re.DOTALL)
    assert indicator is not None
    assert f'id="reply-{asked.id}-phase"' in response.text
    # The streaming text row stays hidden until the first chunk lands in its text span.
    assert f'id="reply-{asked.id}-text" data-reply-text aria-hidden="true"></span>' in response.text
    # A static selector: Tailwind can only generate classes it can read from the source.
    assert "group-has-[[data-reply-text]:not(:empty)]/reply:hidden" in response.text
    assert "group-has-[[data-reply-text]:not(:empty)]/reply:flex" in response.text


def test_the_thinking_indicator_stays_still_under_reduced_motion() -> None:
    client, _, _ = _client()

    html = client.post("/messages", data={"message": "hi!"}, headers=_HTMX).text

    # The glass ball's motion lives in glass.css's ld-ball-ox/oy, which stop under reduced
    # motion (#266); every animated class in the markup stops too.
    assert 'class="ld-ball-ox"' in html
    assert 'class="ld-ball-oy"' in html
    animated = re.findall(r'class="[^"]*(?:animate-|\bskeleton\b)[^"]*"', html)
    assert animated
    assert all("motion-reduce:animate-none" in element for element in animated)


def test_the_thinking_indicator_carries_a_hidden_elapsed_hint() -> None:
    client, _, _ = _client()

    html = client.post("/messages", data={"message": "hi!"}, headers=_HTMX).text

    assert re.search(r"<span[^>]*data-thinking-hint[^>]* hidden[^>]*>", html)
    assert "data-thinking-elapsed" in html


def test_the_chat_page_loads_the_thinking_script() -> None:
    client, _, _ = _client()

    assert "/static/js/thinking.js" in client.get("/").text


async def test_a_phase_event_switches_the_indicators_label() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    routing, replying, *_ = _sse_data(client.get(f"/messages/{asked.id}/reply").text)

    for event, label in ((routing, "Reading your message…"), (replying, "Writing your reply…")):
        assert f'hx-target="#reply-{asked.id}-phase"' in event
        assert 'hx-swap="innerHTML"' in event
        assert label in event


async def test_an_error_before_any_token_replaces_the_indicator_with_the_error_row() -> None:
    conversation = ScriptedConversation(route_outcomes=[LlmCallOutcome.ERROR])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    routing, final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)

    assert "Reading your message…" in routing
    assert f'hx-target="#reply-{asked.id}"' in final
    assert "data-thinking" not in final


_LIVE = re.compile(r'aria-live="(?!off)|role="(?:status|alert|log)"')


class _LiveNesting(HTMLParser):
    """Collects the live regions in a fragment and notes any that sits inside another."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, bool]] = []
        self.regions = 0
        self.nested = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "img", "input", "hr", "meta", "link"}:
            return
        rendered = " ".join(f'{name}="{value}"' for name, value in attrs)
        live = bool(_LIVE.search(rendered))
        if live:
            self.regions += 1
            self.nested += any(ancestor for _, ancestor in self.stack)
        self.stack.append((tag, live))

    def handle_endtag(self, tag: str) -> None:
        while self.stack:
            if self.stack.pop()[0] == tag:
                break


def _live_regions(html: str) -> _LiveNesting:
    parser = _LiveNesting()
    parser.feed(html)
    return parser


def test_the_reply_path_has_one_live_region_and_none_nested() -> None:
    client, _, chat = _client()

    sent = client.post("/messages", data={"message": "hi!"}, headers=_HTMX).text

    [(_, asked)] = chat.rows
    assert _live_regions(sent).nested == 0
    wrapper = re.search(rf'<div id="reply-{asked.id}"[^>]*>', sent)
    assert wrapper is not None
    assert 'aria-live="polite"' in wrapper.group(0)
    assert _live_regions(sent).regions == 1


async def test_streamed_text_and_the_elapsed_hint_are_silent_to_screen_readers() -> None:
    client, _, _ = _client()

    html = client.post("/messages", data={"message": "hi!"}, headers=_HTMX).text

    assert re.search(r"<span[^>]*data-reply-text[^>]*aria-hidden=\"true\"", html)
    assert re.search(r"<span[^>]*data-thinking-hint[^>]*aria-hidden=\"true\"", html)


async def test_the_error_row_is_announced_by_the_reply_region_alone() -> None:
    conversation = ScriptedConversation(chitchat_outcomes=[LlmCallOutcome.TIMEOUT])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert "took too long" in final
    assert _live_regions(final).regions == 0


async def test_the_saved_reply_swapped_in_is_not_a_live_region_itself() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert _live_regions(final).regions == 0


async def test_loading_a_chat_with_history_announces_nothing_on_its_own() -> None:
    client, user_id, chat = _client()
    await _asked(chat, user_id)
    await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.ASSISTANT, "Hey there.", FROZEN_NOW
    )

    page = client.get("/").text

    assert 'id="chat-history"' in page
    assert _live_regions(page).regions == 0


async def test_a_page_with_a_pending_reply_has_one_live_region_and_none_nested() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    page = client.get("/").text

    regions = _live_regions(page)
    assert regions.regions == 1
    assert regions.nested == 0
    assert re.search(rf'<div id="reply-{asked.id}"[^>]*aria-live="polite"', page)


def _action(html: str) -> str:
    """The composer's action slot: the one control that is Send or Stop (ticket #116)."""
    match = re.search(r'<span id="chat-action"[^>]*>.*?</span>', html, re.DOTALL)
    assert match is not None
    return match.group(0)


def test_an_idle_composer_offers_send_and_no_stop() -> None:
    client, _, _ = _client()

    action = _action(client.get("/").text)

    assert 'aria-label="Send"' in action
    assert "Stop generating" not in action


def test_a_sent_message_swaps_stop_in_for_send_until_the_reply_ends() -> None:
    client, _, chat = _client()

    response = client.post("/messages", data={"message": "tell me a long story"}, headers=_HTMX)

    [(_, asked)] = chat.rows
    action = _action(response.text)
    assert 'aria-label="Stop generating"' in action
    assert 'aria-label="Send"' not in action
    assert f'hx-get="/messages/{asked.id}/stop"' in action
    assert f'hx-target="#reply-{asked.id}"' in action
    assert 'hx-swap="outerHTML"' in action
    assert 'type="button"' in action


async def test_a_reload_with_a_pending_reply_shows_stop() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    action = _action(client.get("/").text)

    assert f'hx-get="/messages/{asked.id}/stop"' in action
    assert 'aria-label="Send"' not in action


async def test_a_reload_after_the_reply_shows_send() -> None:
    client, user_id, chat = _client()
    await _asked(chat, user_id)
    await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.ASSISTANT, "Hey there.", FROZEN_NOW
    )

    action = _action(client.get("/").text)

    assert 'aria-label="Send"' in action


async def test_the_finished_reply_swaps_send_back_in() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert 'hx-target="#chat-action"' in final
    assert 'aria-label="Send"' in final
    assert "Stop generating" not in final


async def test_a_failed_reply_swaps_send_back_in() -> None:
    conversation = ScriptedConversation(chitchat_outcomes=[LlmCallOutcome.TIMEOUT])
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert 'hx-target="#chat-action"' in final
    assert 'aria-label="Send"' in final


async def test_stop_swaps_the_streaming_row_for_stopped_with_retry_and_brings_send_back() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)

    response = client.get(f"/messages/{asked.id}/stop", headers=_HTMX)

    assert response.status_code == 200
    assert f'id="reply-{asked.id}"' in response.text
    assert "hx-sse:connect" not in response.text
    assert "Stopped" in response.text
    assert f'hx-get="/messages/{asked.id}/retry"' in response.text
    assert f'hx-target="#reply-{asked.id}"' in response.text
    assert 'hx-target="#chat-action"' in response.text
    assert 'aria-label="Send"' in response.text


async def test_stopping_runs_no_model_call_and_saves_no_reply() -> None:
    conversation = ScriptedConversation()
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id)

    client.get(f"/messages/{asked.id}/stop", headers=_HTMX)

    assert conversation.routed == []
    assert [message for _, message in chat.rows] == [asked]


async def test_stopping_a_reply_that_was_already_saved_shows_it_rather_than_stopped() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)
    await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.ASSISTANT, "Hey there.", FROZEN_NOW
    )

    response = client.get(f"/messages/{asked.id}/stop", headers=_HTMX)

    assert "Hey there." in response.text
    assert "Stopped" not in response.text
    assert 'aria-label="Send"' in response.text


async def test_retry_after_stop_streams_a_fresh_reply_and_brings_stop_back() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id)
    client.get(f"/messages/{asked.id}/stop", headers=_HTMX)

    placeholder = client.get(f"/messages/{asked.id}/retry", headers=_HTMX)
    streamed = client.get(f"/messages/{asked.id}/reply")

    assert f'hx-sse:connect="/messages/{asked.id}/reply"' in placeholder.text
    assert 'hx-target="#chat-action"' in placeholder.text
    assert 'aria-label="Stop generating"' in placeholder.text
    assert "Hey! Good to hear from you." in _sse_data(streamed.text)[-1]


async def test_another_users_message_gets_404_for_its_stop() -> None:
    chat = InMemoryChatRepository()
    theirs = await _asked(chat, uuid4())
    client, _, _ = _client(chat=chat)

    assert client.get(f"/messages/{theirs.id}/stop", headers=_HTMX).status_code == 404


def test_the_stop_icon_is_vendored() -> None:
    from ai_trainer.web.icons import vendored_icon_names

    assert "square" in vendored_icon_names()


def _turn(
    role: ChatRole, template_id: str | None = None, sports: tuple[str, ...] = ()
) -> ChatMessage:
    return ChatMessage(
        id=uuid4(),
        conversation_id=_THREAD_ID,
        role=role,
        text="turn",
        created_at=FROZEN_NOW,
        sports=sports,
        template_id=template_id,
        template_version=1 if template_id else None,
    )


_THREAD_ID = uuid4()
_USER = ChatRole.USER
_BOT = ChatRole.ASSISTANT


def _gym_answer() -> ChatMessage:
    return _turn(_BOT, "gym.answer", ("gym",))


async def _question_sport(
    history: list[ChatMessage],
    athlete_sports: tuple[str, ...] = ("climbing", "gym"),
    jev: str | None = None,
) -> str | None:
    asked = await _asked_about(history, athlete_sports, jev)
    assert not asked.plan
    return asked.sport


async def _asked_about(
    history: list[ChatMessage],
    athlete_sports: tuple[str, ...] = ("climbing", "gym"),
    jev: str | None = None,
    *,
    about_plan: bool = False,
    leaves_plan: bool = False,
) -> AskedAbout:
    context = ReplyContext(
        user_id=uuid4(),
        conversation_id=_THREAD_ID,
        message="And how was last week?",
        history=history,
        athlete_sports=athlete_sports,
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )
    services = reply_services(
        InMemoryChatRepository(),
        question_sport=ScriptedQuestionSport(
            sport=jev, about_plan=about_plan, leaves_plan=leaves_plan
        ),
    )
    return await asked_about(context, [Intent(kind="ask_training_question")], services)


async def test_a_follow_up_question_goes_to_the_latest_answers_sport() -> None:
    assert await _question_sport([_turn(_USER), _gym_answer()]) == "gym"


async def test_a_confident_sport_wins_over_the_latest_answers() -> None:
    assert await _question_sport([_turn(_USER), _gym_answer()], jev="climbing") == "climbing"


async def test_a_latest_reply_that_is_a_draft_not_an_answer_gives_the_old_order() -> None:
    history = [_turn(_USER), _turn(_BOT, "climbing.extract", ("climbing",))]
    assert await _question_sport(history) is None
    assert await _question_sport(history, athlete_sports=("climbing",)) == "climbing"


async def test_an_answer_in_an_older_reply_gives_no_sport() -> None:
    history = [_turn(_USER), _gym_answer(), _turn(_USER), _turn(_BOT, "chitchat"), _turn(_USER)]
    assert await _question_sport(history) is None


async def test_a_jev_failure_after_a_gym_answer_still_goes_to_gym() -> None:
    assert await _question_sport([_turn(_USER), _gym_answer()], jev=None) == "gym"


async def test_an_answer_sport_the_athlete_no_longer_does_falls_back() -> None:
    history = [_turn(_USER), _gym_answer()]
    assert await _question_sport(history, athlete_sports=("climbing", "cycling")) is None
    assert await _question_sport(history, athlete_sports=("cycling",)) == "cycling"


async def test_two_answer_sports_in_the_latest_reply_give_no_sport() -> None:
    history = [_turn(_USER), _gym_answer(), _turn(_BOT, "climbing.answer", ("climbing",))]
    assert await _question_sport(history) is None


async def test_an_answer_row_with_no_sports_counts_as_its_templates_sport() -> None:
    assert await _question_sport([_turn(_USER), _turn(_BOT, "gym.answer")]) == "gym"


async def test_a_history_with_no_athlete_turn_gives_no_sport() -> None:
    assert await _question_sport([_gym_answer()]) is None


def _plan_answer(*sports: str) -> ChatMessage:
    return _turn(_BOT, "plan.answer", sports)


@pytest.mark.parametrize("jev", ["gym", "cycling", None])
async def test_a_question_about_the_plan_keeps_only_the_sport_jev_is_sure_of(
    jev: str | None,
) -> None:
    history = [_turn(_USER), _gym_answer()]
    asked = await _asked_about(history, ("gym",), jev, about_plan=True)
    assert asked == AskedAbout(sport=jev, plan=True)


async def test_a_follow_up_to_a_plan_answer_stays_about_the_plan() -> None:
    assert await _asked_about([_turn(_USER), _plan_answer("gym")]) == AskedAbout("gym", plan=True)


async def test_a_follow_up_to_an_answer_about_every_plan_names_no_sport() -> None:
    assert await _asked_about([_turn(_USER), _plan_answer()]) == AskedAbout(plan=True)


@pytest.mark.parametrize(
    ("planned", "athlete_sports", "sport"),
    [
        (("gym",), ("climbing", "gym"), "gym"),
        ((), ("climbing", "gym"), None),
        ((), ("gym",), "gym"),
    ],
    ids=["the-plans-sport", "every-plan", "every-plan-only-sport"],
)
async def test_a_question_clearly_not_about_the_plan_leaves_it(
    planned: tuple[str, ...], athlete_sports: tuple[str, ...], sport: str | None
) -> None:
    """ "How was my week?" after a plan answer needs the history `plan.answer` can't read."""
    history = [_turn(_USER), _plan_answer(*planned)]
    asked = await _asked_about(history, athlete_sports, leaves_plan=True)
    assert asked == AskedAbout(sport=sport)


async def test_a_plan_follow_up_drops_a_sport_the_athlete_no_longer_does() -> None:
    history = [_turn(_USER), _plan_answer("gym")]
    assert await _asked_about(history, ("climbing",)) == AskedAbout(plan=True)


async def test_a_confident_sport_leaves_the_plan_for_that_sports_answer() -> None:
    assert await _question_sport([_turn(_USER), _plan_answer("gym")], jev="gym") == "gym"


async def test_a_message_with_no_question_asks_jev_nothing() -> None:
    reader = ScriptedQuestionSport(sport="gym", about_plan=True)
    context = ReplyContext(
        user_id=uuid4(),
        conversation_id=_THREAD_ID,
        message="Hi",
        history=(),
        athlete_sports=("gym",),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )
    services = reply_services(InMemoryChatRepository(), question_sport=reader)
    assert await asked_about(context, [Intent(kind="chitchat")], services) == AskedAbout()
    assert reader.asked == []


async def test_photo_lost_shows_resend_text_and_no_retry_button() -> None:
    conversation = ScriptedConversation()
    client, user_id, chat = _client(conversation)
    asked = await _asked(chat, user_id, PHOTO_MESSAGE_LABEL)

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert "The photo was lost. Please send it again." in final
    assert f'hx-get="/messages/{asked.id}/retry"' not in final
    assert "Retry" not in final
    assert conversation.routed == []


async def test_photo_routing_failure_with_cached_reading_keeps_retry() -> None:
    pending_photos = PendingPhotoStore(clock=FixedClock())
    conversation = ScriptedConversation(route_outcomes=[LlmCallOutcome.ERROR])
    app = FastAPI()
    chat = include_chat(
        app,
        build_templates(),
        conversation=conversation,
        pending_photos=pending_photos,
    )
    user = sign_in_as(app)
    client = TestClient(app)
    asked = await _asked(chat, user.id, PHOTO_MESSAGE_LABEL)
    pending_photos.put_reading(
        user.id,
        asked.id,
        MachineReading(is_machine=True, kind="leg press", likely_exercises=["leg press"]),
        user_text=None,
    )

    final = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert "didn&#39;t come through" in final or "didn't come through" in final
    assert "The photo was lost" not in final
    assert f'hx-get="/messages/{asked.id}/retry"' in final


async def test_timeout_and_rate_limit_lines_unchanged() -> None:
    timeout_client, timeout_user, timeout_chat = _client(
        ScriptedConversation(chitchat_outcomes=[LlmCallOutcome.TIMEOUT])
    )
    timeout_asked = await _asked(timeout_chat, timeout_user)
    timeout_final = _sse_data(timeout_client.get(f"/messages/{timeout_asked.id}/reply").text)[-1]
    assert "The reply took too long." in timeout_final
    assert "The photo was lost" not in timeout_final
    assert f'hx-get="/messages/{timeout_asked.id}/retry"' in timeout_final

    limit_client, limit_user, limit_chat = _client(
        ScriptedConversation(chitchat_outcomes=[LlmCallOutcome.RATE_LIMITED])
    )
    limit_asked = await _asked(limit_chat, limit_user)
    limit_final = _sse_data(limit_client.get(f"/messages/{limit_asked.id}/reply").text)[-1]
    assert "Give it a little while, then try again." in limit_final
    assert "The photo was lost" not in limit_final
    assert f'hx-get="/messages/{limit_asked.id}/retry"' in limit_final


async def test_photo_lost_reload_reconnects_to_same_resend_line() -> None:
    client, user_id, chat = _client()
    asked = await _asked(chat, user_id, PHOTO_MESSAGE_LABEL)

    first = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]
    page = client.get("/")
    reloaded = _sse_data(client.get(f"/messages/{asked.id}/reply").text)[-1]

    assert "The photo was lost. Please send it again." in first
    assert f'hx-sse:connect="/messages/{asked.id}/reply"' in page.text
    assert "The photo was lost. Please send it again." in reloaded
    assert f'hx-get="/messages/{asked.id}/retry"' not in reloaded
