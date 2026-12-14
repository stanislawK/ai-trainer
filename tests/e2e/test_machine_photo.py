"""Machine photo browser behavior (PRD 0014 B47, F25, ADR-0037, #687): camera input attributes,
client-side canvas resize under `machine_photo_max_bytes` (<= 1024 px, EXIF stripped), CSRF
header on multipart POST, and seamless htmx 4 SSE draft streaming."""

import io
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from playwright.sync_api import Page, Request, Route, expect

from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.machine_photos import (
    MachinePhotoDailyLimit,
    MachinePhotos,
    PendingPhotoStore,
)
from ai_trainer.application.machine_resolution import MachineDrafted, MachineResolution
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, MachineNew
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FixedClock,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)
from tests.e2e.conftest import BASE_URL

_STATIC = Path(__file__).resolve().parents[2] / "src" / "ai_trainer" / "web" / "static"
_ORIGIN = "http://photo.test"
_SECRET = b"e2e-photo-secret"
_TYPES = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}


class _StubMachineReader:
    async def read(self, *, user_id: Any, image: Any) -> MachineReading:
        return MachineReading(
            is_machine=True,
            kind="cable tower",
            brand="Fitness Park",
            likely_exercises=["Lat Pulldown"],
        )


class _StubMachineResolver:
    async def resolve(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        timezone: str,
        sets: Any = None,
    ) -> MachineResolution:
        return MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        name_as_typed="Lat Pulldown",
                        measure="load_reps",
                        sets=[GymSet()],
                        machine_new=MachineNew(
                            label="Fitness Park cable tower",
                            kind="cable tower",
                            brand="Fitness Park",
                        ),
                    )
                ]
            )
        )

    async def resolve_with_machine(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        machine_id: Any,
        sets: Any = None,
    ) -> MachineDrafted:
        raise NotImplementedError

    async def resolve_as_new(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        sets: Any = None,
    ) -> MachineDrafted:
        raise NotImplementedError


@dataclass
class _CapturedUpload:
    body: bytes
    headers: dict[str, str]


@dataclass
class _PhotoBrowserApp:
    page: Page
    uploads: list[_CapturedUpload] = field(default_factory=list)


def _make_app() -> TestClient:
    app = FastAPI()
    user = sign_in_as(app)
    chat = InMemoryChatRepository()
    profile = InMemoryProfile(sports={user.id: [GYM_SPORT_ID]})
    photos = MachinePhotos(
        conversations=chat.conversations,
        profile=profile,
        limit=MachinePhotoDailyLimit(limit=30, clock=FixedClock()),
        reencoder=PillowPhotoReencoder(),
        max_bytes=1_500_000,
    )
    templates = build_templates()
    include_chat(
        app,
        templates,
        chat,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]]
        ),
        profile=profile,
        machine_photos=photos,
        pending_photos=PendingPhotoStore(clock=FixedClock()),
        machine_reader=_StubMachineReader(),
        machine_resolver=_StubMachineResolver(),
    )
    session_id = uuid4()
    csrf = generate_csrf_token(session_id, _SECRET)
    app.add_middleware(CsrfMiddleware, secret_key=_SECRET, templates=templates)

    @app.middleware("http")
    async def _inject_csrf(request: Any, call_next: Any) -> Any:
        request.state.csrf_token = csrf
        return await call_next(request)

    client = TestClient(app)
    client.cookies.set("session_id", str(session_id))
    return client


def _extract_photo_part(content_type: str, body: bytes) -> bytes:
    boundary = content_type.split("boundary=")[1].split(";")[0].strip().strip('"').encode()
    for part in body.split(b"--" + boundary):
        if b'name="photo"' in part and b"\r\n\r\n" in part:
            payload = part.split(b"\r\n\r\n", 1)[1]
            return payload.removesuffix(b"\r\n")
    raise AssertionError("photo part missing from multipart body")


@pytest.fixture
def photo_app(page: Page) -> _PhotoBrowserApp:
    client = _make_app()
    harness = _PhotoBrowserApp(page=page)

    def serve(route: Route, request: Request) -> None:
        url_path = request.url.removeprefix(_ORIGIN)
        if url_path.startswith("/static/"):
            file = _STATIC / url_path.removeprefix("/static/")
            if file.is_file():
                route.fulfill(path=file, content_type=_TYPES.get(file.suffix, "text/plain"))
                return
            try:
                route.fulfill(response=route.fetch(url=f"{BASE_URL}{url_path}"))
            except Exception:
                route.fulfill(
                    status=200, body="", content_type=_TYPES.get(file.suffix, "text/plain")
                )
            return
        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        body = request.post_data_buffer or b""
        if request.method == "POST" and url_path.endswith("/photos"):
            harness.uploads.append(_CapturedUpload(body=body, headers=dict(request.headers)))
        resp = client.request(request.method, url_path, headers=headers, content=body or None)
        route.fulfill(
            status=resp.status_code,
            body=resp.content,
            headers={k: v for k, v in resp.headers.items() if k.lower() != "content-length"},
        )

    page.route(f"{_ORIGIN}/**", serve)
    page.goto(f"{_ORIGIN}/c/new")
    return harness


def test_machine_photo_upload_resizes_and_streams_draft(photo_app: _PhotoBrowserApp) -> None:
    page = photo_app.page
    file_input = page.locator("[data-photo-input]")
    expect(file_input).to_have_attribute("accept", "image/*")
    expect(file_input).to_have_attribute("capture", "environment")

    buf = io.BytesIO()
    Image.new("RGB", (640, 480), color=(40, 120, 200)).save(buf, format="PNG")
    file_input.set_input_files(
        {"name": "machine.png", "mimeType": "image/png", "buffer": buf.getvalue()}
    )

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    expect(page.locator("[data-machine-label]")).to_have_value("Fitness Park cable tower")


def test_large_image_resized_under_limit_before_upload(photo_app: _PhotoBrowserApp) -> None:
    page = photo_app.page
    buf = io.BytesIO()
    Image.frombytes("RGB", (1400, 1200), os.urandom(1400 * 1200 * 3)).save(buf, format="PNG")
    raw = buf.getvalue()
    assert len(raw) > 2_500_000

    page.locator("[data-photo-input]").set_input_files(
        {"name": "huge.png", "mimeType": "image/png", "buffer": raw}
    )

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    assert len(photo_app.uploads) == 1
    captured = photo_app.uploads[0]
    assert captured.headers.get(CSRF_HEADER_NAME.lower())
    uploaded = _extract_photo_part(captured.headers["content-type"], captured.body)
    assert len(uploaded) < 1_500_000
    with Image.open(io.BytesIO(uploaded)) as img:
        assert max(img.size) <= 1024
