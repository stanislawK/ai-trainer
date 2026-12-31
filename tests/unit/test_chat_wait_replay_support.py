"""Unit tests for the local chat wait-state replay harness and ScriptedConversation (#1094)."""

import asyncio
import json
import urllib.request
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from playwright.sync_api import Browser

from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.ports.llm_gateway import StreamEnd, TextChunk
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from scripts.seed.builders.chat import local_day
from scripts.seed.builders.gym import gym_session, lift
from tests.chat_support import FROZEN_NOW, ScriptedConversation
from tests.e2e.chat_wait_replay_support import (
    BaselineDefect,
    ReplayCaseReport,
    gym_extraction_from_draft,
    open_recorded_page,
    require_compiled_css,
    resolve_replay_dir,
    start_replay_server,
)


def _context(text: str = "hi") -> ReplyContext:
    conversation_id = uuid4()
    message = ChatMessage(
        id=uuid4(),
        conversation_id=conversation_id,
        role=ChatRole.USER,
        text=text,
        created_at=FROZEN_NOW,
    )
    return ReplyContext(
        user_id=uuid4(),
        conversation_id=conversation_id,
        message=text,
        history=(message,),
        athlete_sports=("gym",),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )


async def test_scripted_conversation_per_call_delays_chunks_and_gate() -> None:
    gate = asyncio.Event()
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        route_delays=[0.01, 0.02],
        chitchat_first_chunk_delays=[0.01, 0.0],
        chitchat_chunk_delay=0.005,
        chitchat_chunks_per_call=[["First ", "turn."], ["Second ", "turn."]],
        chitchat_after_per_call={1: gate},
    )

    routing = await conversation.route(_context("turn 1"))
    assert routing.outcome is LlmCallOutcome.SUCCESS

    first_events = [event async for event in conversation.stream_chitchat(_context("turn 1"))]
    assert [e.text for e in first_events if isinstance(e, TextChunk)] == ["First ", "turn."]
    assert isinstance(first_events[-1], StreamEnd)

    # Call 1 (second call) waits on its per-call gate until released.
    received: list[str] = []

    async def _drain_second() -> None:
        async for event in conversation.stream_chitchat(_context("turn 2")):
            if isinstance(event, TextChunk):
                received.append(event.text)

    task = asyncio.create_task(_drain_second())
    await asyncio.sleep(0.02)
    assert received == []
    gate.set()
    await task
    assert received == ["Second ", "turn."]


async def test_scripted_conversation_answer_and_extract_delays() -> None:
    conversation = ScriptedConversation(
        answer_first_chunk_delay=0.01,
        extract_delay=0.01,
    )
    t0 = asyncio.get_running_loop().time()
    events = [event async for event in conversation.stream_answer(_context("q"), "gym")]
    assert asyncio.get_running_loop().time() - t0 >= 0.008
    assert isinstance(events[-1], StreamEnd)

    t1 = asyncio.get_running_loop().time()
    extraction = await conversation.extract(_context("log"), "climbing")
    assert asyncio.get_running_loop().time() - t1 >= 0.008
    assert extraction.outcome is LlmCallOutcome.SUCCESS


def test_gym_extraction_from_seed_draft() -> None:
    draft = gym_session(
        local_day(FROZEN_NOW, 0),
        lift("Back squat", sets=3, reps=5, kg=100),
        lift("Bench press", sets=3, reps=8, kg=70),
        duration_min=55,
        rpe=8,
    )
    extraction = gym_extraction_from_draft(draft)
    assert extraction.occurred_on == local_day(FROZEN_NOW, 0)
    assert extraction.date_source == "stated"
    assert [a.name for a in extraction.activities] == ["Back squat", "Bench press"]
    assert extraction.envelope().duration_min == 55
    assert extraction.envelope().rpe == 8


def test_replay_report_separates_baseline_defects_from_fixture_status(tmp_path: Path) -> None:
    report = ReplayCaseReport(
        case="desktop_enter_guidance",
        metrics={"before_submitted": True, "during_submitted": False},
        screenshots=["before.png", "during.png"],
        video="replay.webm",
        baseline_defects=[
            BaselineDefect(
                id="desktop-enter-guidance-during-streaming",
                summary=(
                    "Composer still shows '⏎ send' hint while Stop is active and Enter is ignored."
                ),
                details={"guidance_visible": True, "submitted_during_stream": False},
            )
        ],
    )
    out_file = report.write(tmp_path)
    assert out_file == tmp_path / "report.json"
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["case"] == "desktop_enter_guidance"
    assert loaded["fixture_status"] == "passed"
    assert len(loaded["baseline_defects"]) == 1
    assert loaded["baseline_defects"][0]["id"] == "desktop-enter-guidance-during-streaming"

    summary = report.format_summary()
    assert "FIXTURE PASSED: desktop_enter_guidance" in summary
    assert "BASELINE DEFECTS (1):" in summary
    assert "desktop-enter-guidance-during-streaming" in summary

    clean = ReplayCaseReport(case="immediate_text")
    assert "BASELINE DEFECTS (0): none" in clean.format_summary()


def test_require_compiled_css_gives_make_css_hint(tmp_path: Path) -> None:
    missing_static = tmp_path / "static"
    missing_static.mkdir()
    with pytest.raises(RuntimeError, match="make css"):
        require_compiled_css(missing_static)

    css_file = missing_static / "css" / "app.css"
    css_file.parent.mkdir(parents=True)
    css_file.write_text("body {}", encoding="utf-8")
    assert require_compiled_css(missing_static) == css_file


def test_resolve_replay_dir_uses_env_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("CHAT_WAIT_REPLAY_DIR", raising=False)
    default_dir = resolve_replay_dir()
    assert default_dir.parts[-2:] == (".acceptance", "chat-wait-replay")

    custom = tmp_path / "custom-out"
    monkeypatch.setenv("CHAT_WAIT_REPLAY_DIR", str(custom))
    assert resolve_replay_dir() == custom


def test_replay_server_serves_signed_in_chat_and_stops_cleanly(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    css_file = static_dir / "css" / "app.css"
    css_file.parent.mkdir(parents=True)
    css_file.write_text("/* replay test css */", encoding="utf-8")

    with start_replay_server(
        ScriptedConversation(),
        static_dir=static_dir,
        seed_history=True,
    ) as server:
        with urllib.request.urlopen(f"{server.base_url}/c/new") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "data-chat-input" in html
        with urllib.request.urlopen(f"{server.base_url}/static/css/app.css") as css_resp:
            assert css_resp.status == 200
            assert "replay test css" in css_resp.read().decode("utf-8")
        # Thread-safe event release works cleanly while server is alive.
        gate = asyncio.Event()
        server.release(gate)
        assert server.session_cookie["name"] == "session_id"
        assert server.session_cookie["url"] == server.base_url


def test_open_recorded_page_moves_video_and_captures_screenshots(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    css_file = static_dir / "css" / "app.css"
    css_file.parent.mkdir(parents=True)
    css_file.write_text("/* css */", encoding="utf-8")

    class _FakeVideo:
        def __init__(self, path: Path) -> None:
            self._path = path

        def path(self) -> str:
            return str(self._path)

    class _FakePage:
        def __init__(self, video_file: Path) -> None:
            self.video = _FakeVideo(video_file)
            self.closed = False

        def screenshot(self, *, path: str) -> None:
            Path(path).write_bytes(b"png")

        def close(self) -> None:
            self.closed = True

    class _FakeContext:
        def __init__(self, video_dir: Path) -> None:
            self.cookies: list[object] = []
            self.scripts: list[str] = []
            self.closed = False
            self._video_dir = video_dir

        def add_cookies(self, cookies: list[object]) -> None:
            self.cookies.extend(cookies)

        def add_init_script(self, script: str) -> None:
            self.scripts.append(script)

        def new_page(self) -> _FakePage:
            raw = self._video_dir / "raw.webm"
            raw.write_bytes(b"webm")
            return _FakePage(raw)

        def close(self) -> None:
            self.closed = True

    class _FakeBrowser:
        def __init__(self) -> None:
            self.context: _FakeContext | None = None

        def new_context(
            self,
            *,
            viewport: dict[str, int],
            record_video_dir: str,
            record_video_size: dict[str, int],
        ) -> _FakeContext:
            assert viewport == record_video_size
            self.context = _FakeContext(Path(record_video_dir))
            return self.context

    case_dir = tmp_path / "case"
    fake_browser = _FakeBrowser()
    with (
        start_replay_server(ScriptedConversation(), static_dir=static_dir) as server,
        open_recorded_page(
            cast(Browser, fake_browser),
            case_dir=case_dir,
            server=server,
            viewport={"width": 320, "height": 640},
            theme="trainer-light",
        ) as rec,
    ):
        shot = rec.capture("step.png")
        assert shot == case_dir / "step.png"
        assert shot.read_bytes() == b"png"

    assert rec.video_name == "replay.webm"
    assert (case_dir / "replay.webm").read_bytes() == b"webm"
    assert fake_browser.context is not None
    assert fake_browser.context.closed is True
    assert any("trainer-light" in s for s in fake_browser.context.scripts)
