"""Local chat waiting-state replay harness (#1094): boots an in-process FastAPI + uvicorn server
on `127.0.0.1` with real chat templates, `thinking.js`, `chat.js`, htmx 4 SSE consumer, and
compiled `app.css`; seeds synthetic state via `scripts/seed/builders/{gym,chat}.py`; records
viewable `.webm` videos, `.png` screenshots, and `report.json` under `.acceptance/chat-wait-replay/`
(overridable via `CHAT_WAIT_REPLAY_DIR`); and separates `BaselineDefect` observations from fixture
failures."""

import asyncio
import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from playwright._impl._api_structures import SetCookieParam, ViewportSize
from playwright.sync_api import Browser, BrowserContext, Page
from pydantic import JsonValue

from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation
from ai_trainer.domain.sports.base import SessionEnvelope
from ai_trainer.domain.sports.gym.extraction import GymExtraction
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.training import SessionDraft
from ai_trainer.web.csrf import CsrfMiddleware
from ai_trainer.web.templating import build_templates
from scripts.seed.builders.chat import chat as seed_chat
from scripts.seed.builders.chat import just_now
from scripts.seed.builders.gym import GYM_PROFILE
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "src" / "ai_trainer" / "web" / "static"
DEFAULT_REPLAY_DIR = REPO_ROOT / ".acceptance" / "chat-wait-replay"
_REPLAY_SECRET = b"chat-wait-replay-csrf-secret-key"


def require_compiled_css(static_dir: Path = STATIC_DIR) -> Path:
    """Fail fast with an actionable `make css` hint if Tailwind/daisyUI `app.css` is missing."""
    css_path = static_dir / "css" / "app.css"
    if not css_path.is_file():
        raise RuntimeError(
            f"Compiled stylesheet not found at {css_path}. "
            "Run `make css` first so the local replay browser renders real styles."
        )
    return css_path


def resolve_replay_dir() -> Path:
    """Output root for replay videos, screenshots, and `report.json`."""
    override = os.environ.get("CHAT_WAIT_REPLAY_DIR")
    return Path(override) if override else DEFAULT_REPLAY_DIR


def gym_extraction_from_draft(draft: SessionDraft) -> GymExtraction:
    """Convert a `scripts/seed/builders/gym.py` `SessionDraft` into a `GymExtraction`."""
    return GymExtraction.from_draft(
        draft.payload,
        occurred_on=draft.occurred_on,
        date_source=draft.date_source,
        envelope=SessionEnvelope(duration_min=draft.duration_min, rpe=draft.rpe),
    )


@dataclass(frozen=True)
class BaselineDefect:
    """An observed baseline UI/runtime issue recorded without failing the replay fixture."""

    id: str
    summary: str
    details: dict[str, JsonValue] = field(default_factory=dict)


@dataclass
class ReplayCaseReport:
    """Structured artifact for one local replay case, separating fixture status from defects."""

    case: str
    fixture_status: str = "passed"
    metrics: dict[str, JsonValue] = field(default_factory=dict)
    screenshots: list[str] = field(default_factory=list)
    video: str | None = None
    baseline_defects: list[BaselineDefect] = field(default_factory=list)

    def write(self, case_dir: Path) -> Path:
        case_dir.mkdir(parents=True, exist_ok=True)
        path = case_dir / "report.json"
        payload = asdict(self)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return path

    def format_summary(self) -> str:
        lines = [
            f"FIXTURE {self.fixture_status.upper()}: {self.case}",
            f"  metrics: {json.dumps(self.metrics, sort_keys=True)}",
            f"  video: {self.video or 'none'} | screenshots: {len(self.screenshots)}",
        ]
        if not self.baseline_defects:
            lines.append("  BASELINE DEFECTS (0): none")
        else:
            lines.append(f"  BASELINE DEFECTS ({len(self.baseline_defects)}):")
            for defect in self.baseline_defects:
                lines.append(f"    - [{defect.id}] {defect.summary}")
        return "\n".join(lines)


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address: tuple[str, int] = sock.getsockname()
        return address[1]


class _MonotonicReplayClock:
    """Advancing UTC clock so multi-turn in-memory messages always sort strictly after prior
    replies (which `save.py` timestamps at `message.created_at + TICK`)."""

    def __init__(self, start: datetime = FROZEN_NOW) -> None:
        self._current = start

    def now(self) -> datetime:
        self._current += timedelta(seconds=1)
        return self._current


def _seed_initial_conversation(chat_repo: InMemoryChatRepository, user_id: UUID) -> None:
    """Populate one synthetic conversation from `scripts/seed/builders/{chat,gym}.py`."""
    seeded = seed_chat(
        just_now(FROZEN_NOW),
        (
            "What exercises are in my gym plan?",
            f"Your gym profile ({GYM_PROFILE.level}) focuses on {GYM_PROFILE.exercises}.",
        ),
    )
    conversation = Conversation(
        id=uuid4(),
        title="Replay baseline",
        created_at=seeded.turns[0].asked_at,
        last_message_at=seeded.turns[-1].asked_at + timedelta(seconds=1),
    )
    chat_repo.conversations.rows.append((user_id, conversation))
    for turn in seeded.turns:
        chat_repo.rows.append(
            (
                user_id,
                ChatMessage(
                    id=uuid4(),
                    conversation_id=conversation.id,
                    role=ChatRole.USER,
                    text=turn.question,
                    created_at=turn.asked_at,
                ),
            )
        )
        chat_repo.rows.append(
            (
                user_id,
                ChatMessage(
                    id=uuid4(),
                    conversation_id=conversation.id,
                    role=ChatRole.ASSISTANT,
                    text=turn.answer,
                    created_at=turn.asked_at + timedelta(seconds=1),
                ),
            )
        )


def _build_replay_app(
    conversation: ScriptedConversation,
    *,
    static_dir: Path,
    sports: Sequence[str],
    seed_history: bool,
) -> tuple[FastAPI, InMemoryChatRepository, str]:
    app = FastAPI()
    user = sign_in_as(app)
    clock = _MonotonicReplayClock()
    chat_repo = InMemoryChatRepository()
    chat_repo.conversations.clock = clock
    if seed_history:
        _seed_initial_conversation(chat_repo, user.id)
    profile = InMemoryProfile(sports={user.id: list(sports)})
    templates = build_templates()
    include_chat(
        app,
        templates,
        chat_repo,
        conversation=conversation,
        profile=profile,
        clock=clock,
    )
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    session_id = uuid4()
    csrf_token = generate_csrf_token(session_id, _REPLAY_SECRET)
    app.add_middleware(CsrfMiddleware, secret_key=_REPLAY_SECRET, templates=templates)

    @app.middleware("http")
    async def _inject_csrf(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.csrf_token = csrf_token
        return await call_next(request)

    return app, chat_repo, str(session_id)


@dataclass
class ReplayServer:
    """Running in-process uvicorn server serving the real chat UI over `127.0.0.1`."""

    base_url: str
    session_id: str
    chat: InMemoryChatRepository
    conversation: ScriptedConversation
    _loop: asyncio.AbstractEventLoop

    @property
    def session_cookie(self) -> SetCookieParam:
        return {
            "name": "session_id",
            "value": self.session_id,
            "url": self.base_url,
        }

    def release(self, event: asyncio.Event) -> None:
        """Thread-safely set an `asyncio.Event` awaited inside the server's event loop."""
        self._loop.call_soon_threadsafe(event.set)


@contextmanager
def start_replay_server(
    conversation: ScriptedConversation,
    *,
    static_dir: Path = STATIC_DIR,
    sports: Sequence[str] = (GYM_SPORT_ID,),
    seed_history: bool = False,
) -> Iterator[ReplayServer]:
    """Start and cleanly stop an in-process uvicorn server for local replay specs."""
    require_compiled_css(static_dir)
    app, chat_repo, session_id = _build_replay_app(
        conversation, static_dir=static_dir, sports=sports, seed_history=seed_history
    )
    port = _free_local_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    loop_holder: list[asyncio.AbstractEventLoop] = []
    ready = threading.Event()

    def _run() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder.append(loop)
        ready.set()
        try:
            loop.run_until_complete(server.serve())
        finally:
            loop.close()

    thread = threading.Thread(target=_run, name="chat-wait-replay-uvicorn", daemon=True)
    thread.start()
    ready.wait(timeout=5.0)
    deadline = time.monotonic() + 10.0
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("Local replay uvicorn server failed to start.")  # pragma: no cover
        time.sleep(0.02)

    try:
        yield ReplayServer(
            base_url=f"http://127.0.0.1:{port}",
            session_id=session_id,
            chat=chat_repo,
            conversation=conversation,
            _loop=loop_holder[0],
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@dataclass
class RecordedReplay:
    """Handle yielded to a replay test for taking screenshots and inspecting the saved video."""

    page: Page
    case_dir: Path
    screenshots: list[str] = field(default_factory=list)
    video_name: str | None = None

    def capture(self, filename: str) -> Path:
        path = self.case_dir / filename
        self.page.screenshot(path=str(path))
        self.screenshots.append(filename)
        return path


@contextmanager
def open_recorded_page(
    browser: Browser,
    *,
    case_dir: Path,
    server: ReplayServer,
    viewport: ViewportSize,
    theme: str | None = None,
) -> Iterator[RecordedReplay]:
    """Open a recorded Playwright page in `case_dir` and save a deterministic `replay.webm`."""
    case_dir.mkdir(parents=True, exist_ok=True)
    raw_video_dir = case_dir / "_raw_video"
    raw_video_dir.mkdir(parents=True, exist_ok=True)
    context: BrowserContext = browser.new_context(
        viewport=viewport,
        record_video_dir=str(raw_video_dir),
        record_video_size=viewport,
    )
    context.add_cookies([server.session_cookie])
    if theme is not None:
        context.add_init_script(f"window.localStorage.setItem('theme', {json.dumps(theme)});")
    page = context.new_page()
    recorded = RecordedReplay(page=page, case_dir=case_dir)
    try:
        yield recorded
    finally:
        video = page.video
        page.close()
        context.close()
        if video is not None:
            raw_path = Path(video.path())
            target = case_dir / "replay.webm"
            shutil.move(str(raw_path), str(target))
            recorded.video_name = target.name
        shutil.rmtree(raw_video_dir, ignore_errors=True)
