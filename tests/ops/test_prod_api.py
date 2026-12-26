"""Tests for scripts/prod/api.py (ADR-0038, #804)."""

from __future__ import annotations

import ctypes
import http.server
import json
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest

from scripts.prod import api

_FAKE_TOKEN = "ops_super_secret_test_token_987654"


@dataclass
class _RecordedRequest:
    method: str
    path: str
    query: dict[str, list[str]]
    authorization: str | None


@dataclass
class _FakeServerState:
    requests: list[_RecordedRequest] = field(default_factory=list)
    status_code: int = 200
    redirect_location: str | None = None
    body: dict[str, Any] | list[Any] = field(
        default_factory=lambda: {"app_version": "1.2.3", "schema_head": "0042_ops"}
    )
    raw_override: bytes | None = None


@pytest.fixture
def fake_server() -> Generator[tuple[str, _FakeServerState]]:
    state = _FakeServerState()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            state.requests.append(
                _RecordedRequest(
                    method="GET",
                    path=parsed.path,
                    query=parse_qs(parsed.query),
                    authorization=self.headers.get("Authorization"),
                )
            )
            if state.redirect_location is not None:
                self.send_response(302)
                self.send_header("Location", state.redirect_location)
                self.end_headers()
                return
            payload = (
                state.raw_override
                if state.raw_override is not None
                else json.dumps(state.body).encode("utf-8")
            )
            self.send_response(state.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class _FakeSecurityLib:
    def __init__(
        self,
        *,
        status: int = 0,
        secret: bytes = _FAKE_TOKEN.encode("utf-8"),
        null_ptr: bool = False,
    ) -> None:
        self.status = status
        self.secret = secret
        self.null_ptr = null_ptr
        self.buf = ctypes.create_string_buffer(secret) if secret else None
        self.freed = False
        self.seen_service: bytes | None = None
        self.seen_account: bytes | None = None

    def SecKeychainFindGenericPassword(  # noqa: N802
        self,
        keychain_or_array: Any,
        service_len: ctypes.c_uint32,
        service_name: bytes,
        account_len: ctypes.c_uint32,
        account_name: bytes,
        pw_len: Any,
        pw_data: Any,
        item_ref: Any,
    ) -> int:
        self.seen_service = service_name[: service_len.value]
        self.seen_account = account_name[: account_len.value]
        if self.status != 0:
            return self.status
        if self.null_ptr or self.buf is None:
            pw_len._obj.value = 0
            pw_data._obj.value = None
            return 0
        pw_len._obj.value = len(self.secret)
        pw_data._obj.value = ctypes.addressof(self.buf)
        return 0

    def SecKeychainItemFreeContent(self, attr_list: Any, data: Any) -> int:  # noqa: N802
        self.freed = True
        return 0


def _install_fake_keychain(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: int = 0,
    secret: bytes = _FAKE_TOKEN.encode("utf-8"),
    null_ptr: bool = False,
    platform: str = "darwin",
) -> _FakeSecurityLib:
    lib = _FakeSecurityLib(status=status, secret=secret, null_ptr=null_ptr)
    monkeypatch.setattr(api, "_current_platform", lambda: platform)
    monkeypatch.setattr(ctypes, "CDLL", lambda _path: lib)
    return lib


def test_ops_version_calls_version_route(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    _install_fake_keychain(monkeypatch)
    code = api.main(["--url", base_url, "ops", "version"])
    out = capsys.readouterr()

    assert code == 0
    assert json.loads(out.out) == {"app_version": "1.2.3", "schema_head": "0042_ops"}
    assert out.err == ""
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.method == "GET"
    assert req.path == "/api/admin/ops/version"
    assert req.query == {}
    assert req.authorization == f"Bearer {_FAKE_TOKEN}"


def test_ops_llm_calls_passes_window_params(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.body = {
        "window_start": "2026-12-22T10:00:00Z",
        "window_end": "2026-12-23T10:00:00Z",
        "groups": [],
        "truncated": False,
    }
    _install_fake_keychain(monkeypatch)
    monkeypatch.setenv("OPS_API_URL", base_url)
    code = api.main(
        [
            "ops",
            "llm-calls",
            "--since",
            "2026-12-22T10:00:00+00:00",
            "--until",
            "2026-12-23T10:00:00+00:00",
        ]
    )
    out = capsys.readouterr()

    assert code == 0
    assert json.loads(out.out)["groups"] == []
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.path == "/api/admin/ops/llm-calls"
    assert req.query == {
        "since": ["2026-12-22T10:00:00+00:00"],
        "until": ["2026-12-23T10:00:00+00:00"],
    }


def test_ops_feedback_passes_window_params(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.body = {
        "window_start": "2026-12-22T10:00:00Z",
        "window_end": "2026-12-23T10:00:00Z",
        "counts": [{"kind": "thumbs_up", "count": 2}],
        "truncated": False,
    }
    _install_fake_keychain(monkeypatch)
    code = api.main(
        [
            "--url",
            base_url,
            "ops",
            "feedback",
            "--since",
            "2026-12-22T10:00:00Z",
            "--until",
            "2026-12-23T10:00:00+02:00",
        ]
    )
    out = capsys.readouterr()

    assert code == 0
    assert json.loads(out.out)["counts"] == [{"kind": "thumbs_up", "count": 2}]
    req = state.requests[0]
    assert req.path == "/api/admin/ops/feedback"
    assert req.query == {
        "since": ["2026-12-22T10:00:00+00:00"],
        "until": ["2026-12-23T08:00:00+00:00"],
    }


def test_ops_duration_window_converts_to_utc_iso(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.body = {
        "window_start": "2026-12-22T12:00:00Z",
        "window_end": "2026-12-23T12:00:00Z",
        "groups": [],
        "truncated": False,
    }
    fixed_now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(api, "_utc_now", lambda: fixed_now)
    _install_fake_keychain(monkeypatch)

    code = api.main(["--url", base_url, "ops", "llm-calls", "--since", "24h"])
    out = capsys.readouterr()

    assert code == 0
    assert out.err == ""
    req = state.requests[0]
    assert req.path == "/api/admin/ops/llm-calls"
    assert req.query == {"since": ["2026-12-22T12:00:00+00:00"]}


def test_ops_default_window_omits_query_params(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.body = {"window_start": "", "window_end": "", "counts": [], "truncated": False}
    _install_fake_keychain(monkeypatch)

    code = api.main(["--url", base_url, "ops", "feedback"])
    out = capsys.readouterr()

    assert code == 0
    assert out.err == ""
    assert state.requests[0].path == "/api/admin/ops/feedback"
    assert state.requests[0].query == {}


def test_token_never_leaks_in_output_or_errors(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    _install_fake_keychain(monkeypatch)

    for status in (401, 403, 500):
        state.raw_override = f'{{"detail": "bad {_FAKE_TOKEN}"}}'.encode()
        state.status_code = status
        state.redirect_location = None
        code = api.main(["--url", base_url, "ops", "version"])
        captured = capsys.readouterr()
        assert code == api.EXIT_FAILED
        assert _FAKE_TOKEN not in captured.out
        assert _FAKE_TOKEN not in captured.err

    state.status_code = 200
    state.raw_override = f"not-json {_FAKE_TOKEN}".encode()
    code = api.main(["--url", base_url, "ops", "version"])
    captured = capsys.readouterr()
    assert code == api.EXIT_FAILED
    assert _FAKE_TOKEN not in captured.out
    assert _FAKE_TOKEN not in captured.err

    def _boom_urlopen(request: Request, timeout: float) -> Any:
        raise URLError(f"boom {_FAKE_TOKEN}")

    monkeypatch.setattr(api, "urlopen", _boom_urlopen)
    code = api.main(["--url", base_url, "ops", "version"])
    captured = capsys.readouterr()
    assert code == api.EXIT_FAILED
    assert _FAKE_TOKEN not in captured.out
    assert _FAKE_TOKEN not in captured.err
    assert "URLError" in captured.err


def test_redirect_does_not_follow_with_auth_header(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.redirect_location = f"{base_url}/other?leak={_FAKE_TOKEN}"
    _install_fake_keychain(monkeypatch)

    code = api.main(["--url", base_url, "ops", "version"])
    captured = capsys.readouterr()

    assert code == api.EXIT_FAILED
    assert len(state.requests) == 1
    assert state.requests[0].path == "/api/admin/ops/version"
    assert "HTTP 302" in captured.err
    assert _FAKE_TOKEN not in captured.out
    assert _FAKE_TOKEN not in captured.err


def test_http_403_names_ops_read_scope(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.status_code = 403
    state.body = {"detail": "Insufficient token scope"}
    _install_fake_keychain(monkeypatch)

    code = api.main(["--url", base_url, "ops", "version"])
    captured = capsys.readouterr()

    assert code == api.EXIT_FAILED
    assert "403" in captured.err
    assert "ops:read" in captured.err
    assert "/admin/tokens" in captured.err


def test_4xx_is_not_retried(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    _install_fake_keychain(monkeypatch)
    for status in (401, 403, 429):
        state.requests.clear()
        state.status_code = status
        code = api.main(["--url", base_url, "ops", "version"])
        captured = capsys.readouterr()
        assert code == api.EXIT_FAILED
        assert len(state.requests) == 1
        assert str(status) in captured.err
        if status == 401:
            assert "/admin/tokens" in captured.err
        if status == 429:
            assert "rate limit" in captured.err.lower()


def test_missing_keychain_token_names_admin_tokens_page(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lib = _install_fake_keychain(monkeypatch, status=-25300)

    code = api.main(["--url", "https://example.com", "ops", "version"])
    captured = capsys.readouterr()

    assert code == api.EXIT_NO_TOKEN
    assert "/admin/tokens" in captured.err
    assert lib.seen_service == b"ai-trainer-ops-read"
    assert lib.seen_account == b"ops"


def test_non_macos_or_empty_keychain_names_admin_tokens_page(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_fake_keychain(monkeypatch, platform="linux")
    code = api.main(["--url", "https://example.com", "ops", "version"])
    captured = capsys.readouterr()
    assert code == api.EXIT_NO_TOKEN
    assert "/admin/tokens" in captured.err

    lib = _install_fake_keychain(monkeypatch, secret=b"", null_ptr=True)
    code = api.main(["--url", "https://example.com", "ops", "version"])
    captured = capsys.readouterr()
    assert code == api.EXIT_NO_TOKEN
    assert "/admin/tokens" in captured.err
    assert not lib.freed


def test_keychain_load_failure_and_invalid_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(api, "_current_platform", lambda: "darwin")

    def _raise_oserror(_path: str) -> Any:
        raise OSError("missing framework")

    monkeypatch.setattr(ctypes, "CDLL", _raise_oserror)
    with pytest.raises(api.MissingTokenError, match="/admin/tokens"):
        api.read_keychain_token()

    lib = _install_fake_keychain(monkeypatch, secret=b"\xff\xfe")
    with pytest.raises(api.MissingTokenError, match="/admin/tokens"):
        api.read_keychain_token()
    assert lib.freed

    lib = _install_fake_keychain(monkeypatch, secret=b"  tok-123 \n")
    assert api.read_keychain_token() == "tok-123"
    assert lib.freed

    lib = _install_fake_keychain(monkeypatch, secret=b"   \n\t ")
    with pytest.raises(api.MissingTokenError, match="/admin/tokens"):
        api.read_keychain_token()
    assert lib.freed


def test_url_and_window_validation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPS_API_URL", raising=False)
    code = api.main(["ops", "version"])
    assert code == api.EXIT_FAILED
    assert "OPS_API_URL" in capsys.readouterr().err

    _install_fake_keychain(monkeypatch)
    code = api.main(["--url", "http://example.com", "ops", "version"])
    assert code == api.EXIT_FAILED
    assert "https" in capsys.readouterr().err

    code = api.main(["--url", "https://example.com", "ops", "llm-calls", "--since", "bad"])
    assert code == api.EXIT_FAILED
    assert "since" in capsys.readouterr().err

    code = api.main(
        ["--url", "https://example.com", "ops", "llm-calls", "--since", "2026-12-22T10:00:00"]
    )
    assert code == api.EXIT_FAILED
    assert "timezone" in capsys.readouterr().err

    code = api.main(
        [
            "--url",
            "https://example.com",
            "ops",
            "feedback",
            "--until",
            "2026-12-23T10:00:00",
        ]
    )
    assert code == api.EXIT_FAILED
    assert "timezone" in capsys.readouterr().err


def test_unexpected_json_shape_and_timeout(
    fake_server: tuple[str, _FakeServerState],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.body = ["not", "an", "object"]
    _install_fake_keychain(monkeypatch)

    code = api.main(["--url", base_url, "ops", "version"])
    captured = capsys.readouterr()
    assert code == api.EXIT_FAILED
    assert "unexpected shape" in captured.err

    seen_timeouts: list[float] = []

    def _capture_urlopen(request: Request, timeout: float) -> Any:
        seen_timeouts.append(timeout)
        raise URLError("offline")

    monkeypatch.setattr(api, "urlopen", _capture_urlopen)
    code = api.main(["--url", "https://example.com", "ops", "version"])
    assert code == api.EXIT_FAILED
    assert seen_timeouts == [api.TIMEOUT_SECONDS]


def test_scrub_token_in_error_message() -> None:
    assert api._scrub_token(f"err {_FAKE_TOKEN}", _FAKE_TOKEN) == "err [REDACTED]"
    assert api._scrub_token("err", "") == "err"


def test_default_platform_and_clock_helpers() -> None:
    assert isinstance(api._current_platform(), str)
    assert api._utc_now().tzinfo is UTC
