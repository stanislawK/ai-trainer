"""`POST /c/{conversation_id}/photos` (ADR-0037 *Photo route*, #678, #686): a gym athlete's photo
is read from the body in memory, re-encoded, stashed in memory for the SSE reply turn, and a
text-only user message (`Photo of a machine`) is saved while returning `200 HTMLResponse`
(`partials/chat/sent.html`). HEIC or text is a 415, a file over `machine_photo_max_bytes` or a
pixel bomb a 413, a non-gym athlete a 403, another athlete's conversation a 404, and the photo
after `machine_photo_daily_limit` in one local day a 429 before the body is read or any model
runs. No photo bytes are written to disk or to the database."""

import builtins
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import formparsers
from starlette.types import Message

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.chat import MAX_MESSAGE_LENGTH
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.machine_photos import (
    MachinePhotoDailyLimit,
    MachinePhotos,
    PendingPhotoStore,
)
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.application.reply import ReplyServices
from ai_trainer.domain.chat import Conversation
from ai_trainer.domain.machine_photos import UnsupportedPhotoError
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.main import build_activity_stores
from ai_trainer.settings import Settings
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.chat import build_chat_router
from ai_trainer.web.chat.photo_upload import FORM_OVERHEAD_BYTES
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedSafetyScreen,
    include_chat,
    sign_in_as,
    sports_with_rowing,
)

PHOTOS = Path(__file__).resolve().parents[1] / "fixtures" / "photos"
SECRET = b"photo-test-secret"
MAX_BYTES = 1_500_000


def _photo(name: str, content_type: str = "image/jpeg") -> dict[str, tuple[str, bytes, str]]:
    return {"photo": (name, (PHOTOS / name).read_bytes(), content_type)}


@dataclass
class SpyReencoder:
    """The real Pillow re-encode, counting its calls; `refuse_with` raises that error instead."""

    calls: list[int] = field(default_factory=list)
    refuse_with: type[Exception] | None = None

    async def reencode(self, data: bytes) -> ImageInput:
        self.calls.append(len(data))
        if self.refuse_with is not None:
            raise self.refuse_with
        return await PillowPhotoReencoder().reencode(data)


@dataclass
class _App:
    client: TestClient
    conversation_id: UUID
    reencoder: SpyReencoder
    conversation: ScriptedConversation


def _app(*, sports: list[str], daily_limit: int = 30) -> _App:
    app = FastAPI()
    user = sign_in_as(app)
    chat = InMemoryChatRepository()
    conversation = ScriptedConversation()
    reencoder = SpyReencoder()
    profile = InMemoryProfile(sports={user.id: sports})
    photos = MachinePhotos(
        conversations=chat.conversations,
        profile=profile,
        limit=MachinePhotoDailyLimit(limit=daily_limit, clock=FixedClock()),
        reencoder=reencoder,
        max_bytes=MAX_BYTES,
    )
    include_chat(
        app,
        build_templates(),
        chat,
        conversation=conversation,
        profile=profile,
        machine_photos=photos,
    )
    conversation_row = _conversation()
    chat.conversations.rows.append((user.id, conversation_row))
    return _App(
        client=TestClient(app),
        conversation_id=conversation_row.id,
        reencoder=reencoder,
        conversation=conversation,
    )


def _conversation() -> Conversation:
    return Conversation(
        id=uuid4(), title="Leg day", created_at=FROZEN_NOW, last_message_at=FROZEN_NOW
    )


def test_png_and_webp_are_accepted_with_200() -> None:
    app = _app(sports=["gym"])
    url = f"/c/{app.conversation_id}/photos"

    png = app.client.post(url, files=_photo("photo.png", "image/png"))
    webp = app.client.post(
        url, files=_photo("photo.webp", "image/webp"), data={"message": "3x10 at 40"}
    )

    assert png.status_code == 200
    assert "Photo of a machine" in png.text
    assert "hx-sse:connect=" in png.text
    assert webp.status_code == 200
    assert "3x10 at 40" in webp.text
    assert "Photo of a machine" in webp.text
    assert len(app.reencoder.calls) == 2


def test_a_jpeg_with_gps_exif_is_accepted() -> None:
    app = _app(sports=["climbing", "gym"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo("gps_rotated.jpg"))

    assert response.status_code == 200
    assert "Photo of a machine" in response.text


@pytest.mark.parametrize(
    ("name", "claimed"),
    [("heic_header.heic", "image/heic"), ("not_an_image.txt", "image/jpeg")],
    ids=["heic", "text-claiming-jpeg"],
)
def test_heic_and_text_get_415(name: str, claimed: str) -> None:
    app = _app(sports=["gym"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo(name, claimed))

    assert response.status_code == 415


def test_photo_over_the_cap_gets_413() -> None:
    app = _app(sports=["gym"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo("big_1_6mb.jpg"))

    assert response.status_code == 413
    assert app.reencoder.calls == []


def test_a_photo_part_over_the_cap_inside_the_form_allowance_gets_413() -> None:
    app = _app(sports=["gym"])
    photo = (PHOTOS / "photo.png").read_bytes() + bytes(MAX_BYTES)

    response = app.client.post(
        f"/c/{app.conversation_id}/photos", files={"photo": ("p.png", photo, "image/png")}
    )

    assert response.status_code == 413
    assert app.reencoder.calls == []


def test_a_declared_length_over_the_cap_is_refused_before_reading() -> None:
    app = _app(sports=["gym"])

    response = app.client.post(
        f"/c/{app.conversation_id}/photos",
        content=b"--x--\r\n",
        headers={
            "Content-Type": "multipart/form-data; boundary=x",
            "Content-Length": str(MAX_BYTES * 2),
        },
    )

    assert response.status_code == 413


def test_a_streamed_body_with_no_length_is_cut_off_at_the_cap() -> None:
    app = _app(sports=["gym"])
    photo = (PHOTOS / "photo.png").read_bytes()
    # A small photo, but a text field that carries the body past the photo cap plus the form's
    # allowance, sent in chunks with no Content-Length.
    head = (
        b'--x\r\nContent-Disposition: form-data; name="photo"; filename="p.png"\r\n'
        b"Content-Type: image/png\r\n\r\n" + photo + b"\r\n"
        b'--x\r\nContent-Disposition: form-data; name="message"\r\n\r\n'
    )

    def body() -> Iterator[bytes]:
        yield head
        for _ in range((MAX_BYTES + FORM_OVERHEAD_BYTES) // 65536 + 2):
            yield b"a" * 65536
        yield b"\r\n--x--\r\n"

    response = app.client.post(
        f"/c/{app.conversation_id}/photos",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=x"},
    )

    assert response.status_code == 413
    assert app.reencoder.calls == []


@pytest.mark.parametrize("name", ["pixel_bomb.png", "too_many_pixels.png"])
def test_pixel_bomb_is_refused(name: str) -> None:
    app = _app(sports=["gym"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo(name, "image/png"))

    assert response.status_code == 413


def test_non_gym_athlete_gets_403() -> None:
    app = _app(sports=["climbing", "cycling"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo("photo.png"))

    assert response.status_code == 403
    assert app.reencoder.calls == []


def test_other_users_conversation_is_404() -> None:
    app = _app(sports=["gym"])

    unknown = app.client.post(f"/c/{uuid4()}/photos", files=_photo("photo.png"))
    malformed = app.client.post("/c/not-an-id/photos", files=_photo("photo.png"))

    assert unknown.status_code == 404
    assert malformed.status_code == 404


def test_thirty_first_photo_gets_429_before_any_model_call() -> None:
    app = _app(sports=["gym"], daily_limit=30)
    url = f"/c/{app.conversation_id}/photos"
    for _ in range(30):
        assert app.client.post(url, files=_photo("photo.webp")).status_code == 200

    # Refused before the body is read: even a body that would be malformed gets the 429.
    response = app.client.post(url, content=b"not multipart at all")

    assert response.status_code == 429
    assert len(app.reencoder.calls) == 30
    # No model runs on this route (the reply runs on SSE).
    assert app.conversation.routed == []


def test_a_refused_photo_does_not_count_toward_the_limit() -> None:
    app = _app(sports=["gym"], daily_limit=1)
    url = f"/c/{app.conversation_id}/photos"

    assert app.client.post(url, files=_photo("not_an_image.txt")).status_code == 415
    assert app.client.post(url, files=_photo("photo.png")).status_code == 200
    assert app.client.post(url, files=_photo("photo.png")).status_code == 429


@pytest.mark.parametrize(
    "send",
    [
        {"data": {"message": "no photo"}},
        {"files": {"picture": ("p.png", b"x", "image/png")}},
        {"files": {"photo": ("p.png", b"x", "image/png")}, "data": {"extra": "field"}},
        {"content": b"plain", "headers": {"Content-Type": "text/plain"}},
        {
            "content": b"--x\r\nContent-Disposition: form-data; name=photo\r\n\r\nabc",
            "headers": {"Content-Type": "multipart/form-data; boundary=x"},
        },
        {
            "content": b"garbage without a boundary",
            "headers": {"Content-Type": "multipart/form-data; boundary=x"},
        },
        {
            "content": (
                b"--x\r\nContent-Disposition: form-data; name=photo\r\n\r\nabc\r\n"
                b"--x\r\nContent-Disposition: form-data; name=photo\r\n\r\ndef\r\n--x--\r\n"
            ),
            "headers": {"Content-Type": "multipart/form-data; boundary=x"},
        },
        {
            "content": (
                b"--x\r\nContent-Disposition: form-data; name=photo\r\n\r\nabc\r\n"
                b"--x\r\nContent-Disposition: form-data; name=message\r\n\r\n\xff\xfe\r\n--x--\r\n"
            ),
            "headers": {"Content-Type": "multipart/form-data; boundary=x"},
        },
        {
            "content": (b"--x\r\nContent-Type: image/png\r\n\r\nabc\r\n--x--\r\n"),
            "headers": {"Content-Type": "multipart/form-data; boundary=x"},
        },
    ],
    ids=[
        "no-photo",
        "wrong-part-name",
        "extra-field",
        "not-multipart",
        "unterminated",
        "no-boundary-line",
        "two-photos",
        "message-not-utf8",
        "no-disposition",
    ],
)
def test_missing_photo_part_is_422(send: dict[str, Any]) -> None:
    app = _app(sports=["gym"])

    response = app.client.post(f"/c/{app.conversation_id}/photos", **send)

    assert response.status_code == 422
    assert app.reencoder.calls == []


def test_a_refusal_subclass_gets_its_parents_status() -> None:
    class HeifPhotoError(UnsupportedPhotoError):
        pass

    app = _app(sports=["gym"])
    app.reencoder.refuse_with = HeifPhotoError

    response = app.client.post(f"/c/{app.conversation_id}/photos", files=_photo("photo.png"))

    assert response.status_code == 415


def test_a_message_over_the_chat_limit_is_422() -> None:
    app = _app(sports=["gym"])
    url = f"/c/{app.conversation_id}/photos"

    # The limit counts characters, as a chat message does: 4000 two-byte letters fit.
    at_limit = app.client.post(
        url, files=_photo("photo.png"), data={"message": "ż" * MAX_MESSAGE_LENGTH}
    )
    over = app.client.post(
        url, files=_photo("photo.png"), data={"message": "a" * (MAX_MESSAGE_LENGTH + 1)}
    )
    # Past four bytes a character it can't fit, and is refused before it is all read.
    far_over = app.client.post(
        url, files=_photo("photo.png"), data={"message": "a" * (4 * MAX_MESSAGE_LENGTH + 1)}
    )

    assert at_limit.status_code == 200
    assert over.status_code == 422
    assert far_over.status_code == 422
    assert len(app.reencoder.calls) == 1


async def test_a_client_that_disconnects_mid_upload_ends_quietly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app(sports=["gym"])
    path = f"/c/{app.conversation_id}/photos"
    first = {
        "type": "http.request",
        "body": b'--x\r\nContent-Disposition: form-data; name="photo"\r\n\r\nabc',
        "more_body": True,
    }
    received: list[Message] = []

    async def receive() -> Message:
        message = first if not received else {"type": "http.disconnect"}
        received.append(message)
        return message

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"multipart/form-data; boundary=x"),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }

    with caplog.at_level(logging.WARNING):
        await app.client.app(scope, receive, send)

    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 400
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert app.reencoder.calls == []


def test_without_the_service_the_route_is_not_found() -> None:
    app = FastAPI()
    sign_in_as(app)
    include_chat(app, build_templates())

    response = TestClient(app).post(f"/c/{uuid4()}/photos", files=_photo("photo.png"))

    assert response.status_code == 404


# The real middleware stack and database: sign-in gate, CSRF, and nothing written.


@dataclass
class _Db:
    factory: Callable[[], AsyncSession]
    writes: list[tuple[str, object]]


@pytest.fixture
async def recorded_db() -> AsyncIterator[_Db]:
    """`db_session_factory`'s rolled-back transaction, recording every statement that writes."""
    engine = build_engine(str(Settings().database_url))
    writes: list[tuple[str, object]] = []

    def record(
        conn: object, cursor: object, statement: str, parameters: object, *args: object
    ) -> None:
        if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            writes.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()

            def _factory() -> AsyncSession:
                return AsyncSession(bind=connection, join_transaction_mode="create_savepoint")

            try:
                yield _Db(factory=_factory, writes=writes)
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@dataclass
class _Signed:
    client: TestClient
    conversation_id: UUID
    csrf: str


async def _signed_in(db: _Db, *, sub: str) -> _Signed:
    users = SqlAlchemyUsersRepository(db.factory)
    sessions = SqlAlchemySessionsRepository(db.factory)
    onboarding = SqlAlchemyOnboardingRepository(db.factory)
    clock = FixedClock()
    conversations = SqlAlchemyConversationRepository(db.factory, clock=clock, retention_days=14)
    chat = SqlAlchemyChatRepository(db.factory)
    user: User = await users.create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=sub, locale="en", status=UserStatus.ACTIVE
        )
    )
    await onboarding.set_onboarded_at(user.id, datetime(2026, 9, 29, tzinfo=UTC))
    await onboarding.replace_sports(user.id, ["gym"])
    session = await sessions.create(
        NewSession(user_id=user.id, expires_at=FROZEN_NOW + timedelta(days=1))
    )
    conversation = await conversations.create(user.id, "Leg day", FROZEN_NOW)

    sports = sports_with_rowing()
    stores = build_activity_stores(sports)
    replies = ReplyServices(
        chat=chat,
        conversations=conversations,
        drafts=SqlAlchemySessionDraftRepository(db.factory, sports, stores=stores),
        clarifications=SqlAlchemyClarificationRepository(db.factory),
        sessions=SqlAlchemyTrainingSessionRepository(db.factory, stores=stores),
        sports=sports,
        profile=onboarding,
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        clock=clock,
        history_turns=10,
        merge_window=timedelta(minutes=30),
        max_clarification_options=5,
        recent_sessions=10,
        pending_photos=PendingPhotoStore(clock=clock),
    )

    app = FastAPI()
    templates = build_templates()
    app.include_router(
        build_chat_router(
            templates,
            chat=chat,
            replies=replies,
            sports=sports,
            retention_days=14,
            machine_photos=MachinePhotos(
                conversations=conversations,
                profile=onboarding,
                limit=MachinePhotoDailyLimit(limit=30, clock=clock),
                reencoder=PillowPhotoReencoder(),
                max_bytes=MAX_BYTES,
            ),
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=clock,
        templates=templates,
        admin_emails=[],
    )
    app.add_middleware(CsrfMiddleware, secret_key=SECRET, templates=templates)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))
    return _Signed(
        client=client,
        conversation_id=conversation.id,
        csrf=generate_csrf_token(session.id, SECRET),
    )


async def test_unauthenticated_is_refused(recorded_db: _Db) -> None:
    signed = await _signed_in(recorded_db, sub="photo-unauth")
    url = f"/c/{signed.conversation_id}/photos"
    unknown_session = uuid4()
    stranger = TestClient(signed.client.app)
    stranger.cookies.set(SESSION_COOKIE_NAME, str(unknown_session))

    # A cookie whose session doesn't exist, carrying its own valid CSRF token: the gate refuses.
    response = stranger.post(
        url,
        files=_photo("photo.png"),
        headers={CSRF_HEADER_NAME: generate_csrf_token(unknown_session, SECRET)},
    )
    # No cookie at all: no CSRF token either, so it never gets past the CSRF check.
    anonymous = TestClient(signed.client.app).post(url, files=_photo("photo.png"))

    assert response.status_code == 401
    assert anonymous.status_code == 403


async def test_missing_csrf_is_403(recorded_db: _Db) -> None:
    signed = await _signed_in(recorded_db, sub="photo-csrf")

    response = signed.client.post(f"/c/{signed.conversation_id}/photos", files=_photo("photo.png"))

    assert response.status_code == 403


@dataclass
class DiskSpy:
    """Records every way a request could put the photo on disk, once `armed`."""

    armed: bool = False
    touched: list[str] = field(default_factory=list)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> DiskSpy:
    spy = DiskSpy()

    def guard(name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        def recording(*args: Any, **kwargs: Any) -> Any:
            if spy.armed:
                spy.touched.append(name)
            return original(*args, **kwargs)

        return recording

    for module, name in [
        # Starlette's form parser holds its own reference (`from tempfile import ...`).
        (formparsers, "SpooledTemporaryFile"),
        (tempfile, "SpooledTemporaryFile"),
        (tempfile, "TemporaryFile"),
        (tempfile, "NamedTemporaryFile"),
        (tempfile, "mkstemp"),
        (builtins, "open"),
        (os, "open"),
    ]:
        monkeypatch.setattr(module, name, guard(name, getattr(module, name)))
    return spy


async def test_accepted_photo_writes_nothing_to_disk_and_only_text_message_to_database(
    recorded_db: _Db, disk: DiskSpy
) -> None:
    signed = await _signed_in(recorded_db, sub="photo-nothing-kept")
    url = f"/c/{signed.conversation_id}/photos"
    headers = {CSRF_HEADER_NAME: signed.csrf}
    # A first photo warms every lazy load (time zones, codecs) the next ones must not repeat.
    first = signed.client.post(url, files=_photo("gps_rotated.jpg"), headers=headers)
    assert first.status_code == 200
    # The listener works: setting up the athlete wrote rows.
    assert any(stmt.lstrip().upper().startswith("INSERT") for stmt, _ in recorded_db.writes)
    recorded_db.writes.clear()
    disk.armed = True

    # Over Starlette's 1 MB spool threshold, so `request.form()` would have put it on disk.
    big = (PHOTOS / "photo.png").read_bytes() + bytes(1_200_000)
    accepted = signed.client.post(
        url,
        files={"photo": ("big.png", big, "image/png")},
        data={"message": "3x10 at 40"},
        headers=headers,
    )
    plain = signed.client.post(url, files=_photo("gps_rotated.jpg"), headers=headers)

    disk.armed = False
    assert accepted.status_code == 200
    assert plain.status_code == 200
    assert disk.touched == []
    # Only text-only chat_messages INSERT and conversations UPDATE ran; zero photo bytes stored.
    tables = [stmt.lstrip().split()[2] for stmt, _ in recorded_db.writes]
    assert all(
        stmt.lstrip().upper().startswith(("INSERT INTO CHAT_MESSAGES", "UPDATE CONVERSATIONS"))
        for stmt, _ in recorded_db.writes
    ), tables
    for _, params in recorded_db.writes:
        assert not isinstance(params, bytes)
        assert b"\xff\xd8" not in repr(params).encode()
        assert "PNG" not in repr(params)
