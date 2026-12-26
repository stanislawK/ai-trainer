"""Tests for scripts/prod/field_export.py (ADR-0038, #807). Every chat here is made up."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from scripts.prod import api, field_export

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
LOCAL_URL = "http://localhost:8000"
LOCAL_TOKEN = "field_local_test_token_123456"
KEYCHAIN_TOKEN = "field_keychain_test_token_654321"
CHAT_ID = "0193f1a2-0000-7000-8000-00000000abcd"
OTHER_ID = "0193f1a2-0000-7000-8000-00000000beef"
GYM_FILE = "gym/2026-12-20-00000000abcd.md"
CHAT_TEXT = "zzsentinel"


def _turn(role: str, text: str, *sports: str) -> dict[str, Any]:
    return {
        "role": role,
        "text": text,
        "sports": list(sports),
        "template_id": None,
        "template_version": None,
        "created_at": "2026-12-20T18:00:00Z",
    }


def _chat(
    *turns: dict[str, Any],
    chat_id: str = CHAT_ID,
    started_at: str = "2026-12-20T18:00:00Z",
    last_message_at: str = "2026-12-20T18:05:00Z",
) -> dict[str, Any]:
    default = (
        _turn("user", f"Bench press 3x8 at 60 kg {CHAT_TEXT}", "gym"),
        _turn("assistant", f"Here's the session. {CHAT_TEXT}", "gym"),
    )
    return {
        "id": chat_id,
        "started_at": started_at,
        "last_message_at": last_message_at,
        "turns": list(turns or default),
    }


@dataclass
class _FakeApp:
    """Stands in for the app behind `api.urlopen`."""

    conversations: list[Any] = field(default_factory=lambda: [_chat()])
    truncated: Any = False
    raw: bytes | None = None
    status: int = 200
    requests: list[Request] = field(default_factory=list)
    timeouts: list[float] = field(default_factory=list)

    def urlopen(self, request: Request, timeout: float) -> io.BytesIO:
        self.requests.append(request)
        self.timeouts.append(timeout)
        body = {"conversations": self.conversations, "truncated": self.truncated}
        raw = self.raw if self.raw is not None else json.dumps(body).encode()
        if self.status != 200:
            raise HTTPError(request.full_url, self.status, CHAT_TEXT, Message(), io.BytesIO(raw))
        return io.BytesIO(raw)


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> _FakeApp:
    fake = _FakeApp()
    monkeypatch.setattr(api, "urlopen", fake.urlopen)
    monkeypatch.setenv("FIELD_API_TOKEN", LOCAL_TOKEN)
    monkeypatch.delenv("OPS_API_URL", raising=False)

    def _no_keychain(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("a local run must not read the Keychain")

    monkeypatch.setattr(api, "read_keychain_token", _no_keychain)
    return fake


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    return tmp_path / "field/inbox"


def _run(inbox: Path, *extra: str, url: str = LOCAL_URL) -> int:
    return field_export.main(["--since", "7d", "--url", url, *extra], inbox=inbox, now=NOW)


def _files(inbox: Path) -> list[str]:
    return sorted(p.relative_to(inbox).as_posix() for p in inbox.rglob("*") if p.is_file())


def _skeleton(transcript: str) -> list[str]:
    """The title, separators, speaker labels and headings, in order."""
    return re.findall(r"^(?:# Chat transcript — |---$|\*\*\w+:\*\* |## .*$)", transcript, re.M)


def test_a_conversation_becomes_a_transcript_like_the_gym_example(
    app: _FakeApp, inbox: Path
) -> None:
    # Seven messages with the last one unanswered, like the committed example.
    turns = []
    for number in range(1, 8):
        turns.append(_turn("user", f"Back squat 3x{number} at 80 kg", "gym"))
        turns.append(_turn("assistant", "Here's the session.\nCheck it.", "gym"))
    app.conversations = [_chat(*turns[:-1])]

    assert _run(inbox) == 0

    assert _files(inbox) == [GYM_FILE]
    text = (inbox / GYM_FILE).read_text()
    marker, title, *_ = text.splitlines()
    assert marker == "<!-- field-export last_message_at=2026-12-20T18:05:00+00:00 -->"
    assert title == "# Chat transcript — gym, 20 Dec 2026"
    assert "cards aren't included" in text
    assert (
        "---\n\n**You:** Back squat 3x1 at 80 kg\n\n"
        "**App:** Here's the session.\nCheck it.\n\n"
        "---\n\n**You:** Back squat 3x2 at 80 kg\n\n"
    ) in text
    assert text.endswith("**You:** Back squat 3x7 at 80 kg\n\n---\n\n## Notes\n")
    example = (ROOT / "evals/field/gym/2026-10-28-first-gym-session.md").read_text()
    assert _skeleton(text) == _skeleton(example)


def test_a_turn_without_text_or_a_message_before_it_still_reads(app: _FakeApp, inbox: Path) -> None:
    """A capped export can start in the middle of a chat."""
    app.conversations = [_chat(_turn("assistant", " ", "gym"))]

    assert _run(inbox) == 0

    assert "---\n\n**App:** *(no text)*\n\n---\n\n## Notes\n" in (inbox / GYM_FILE).read_text()


@pytest.mark.parametrize(
    ("sports", "folder"),
    [((), "general"), (("gym",), "gym"), (("gym", "climbing"), "mixed")],
    ids=["none", "one", "several"],
)
def test_the_folder_is_the_sport_the_turns_name(
    app: _FakeApp, inbox: Path, sports: tuple[str, ...], folder: str
) -> None:
    app.conversations = [_chat(_turn("user", "hello"), _turn("assistant", "hi", *sports))]

    assert _run(inbox) == 0

    assert _files(inbox) == [f"{folder}/2026-12-20-00000000abcd.md"]


def test_exported_files_are_ignored_by_git(app: _FakeApp, inbox: Path) -> None:
    app.conversations = [_chat(), _chat(_turn("user", "hello"), chat_id=OTHER_ID)]
    assert _run(inbox) == 0
    default = field_export.INBOX.relative_to(ROOT).as_posix()
    assert default == "evals/field/inbox"
    written = [f"{default}/{name}" for name in _files(inbox)]
    assert len(written) == 2

    result = subprocess.run(
        ["git", "check-ignore", "--no-index", *written],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.stdout.splitlines() == written


def test_a_second_run_writes_nothing(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(inbox) == 0
    assert "new: 1, rewritten: 0, unchanged: 0" in capsys.readouterr().out
    path = inbox / GYM_FILE
    path.write_text(path.read_text() + "\n- The owner's own note.\n")
    before = path.read_bytes(), path.stat().st_mtime_ns

    assert _run(inbox) == 0

    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert _files(inbox) == [GYM_FILE]
    out = capsys.readouterr().out
    assert "new: 0, rewritten: 0, unchanged: 1" in out
    assert GYM_FILE not in out


@pytest.mark.parametrize(
    ("sport", "expected"),
    [("gym", GYM_FILE), ("climbing", "mixed/2026-12-20-00000000abcd.md")],
    ids=["same sport", "changed sport"],
)
def test_a_grown_conversation_is_rewritten_not_duplicated(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str], sport: str, expected: str
) -> None:
    assert _run(inbox) == 0
    capsys.readouterr()
    grown = _chat(last_message_at="2026-12-21T09:00:00Z")
    grown["turns"].append(_turn("user", "One more set", sport))
    app.conversations = [grown]

    assert _run(inbox) == 0

    assert _files(inbox) == [expected]
    assert "**You:** One more set" in (inbox / expected).read_text()
    out = capsys.readouterr().out
    assert f"rewritten {expected}" in out
    assert "new: 0, rewritten: 1, unchanged: 0" in out


def test_a_file_without_the_marker_is_named_and_never_overwritten(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = inbox / GYM_FILE
    path.parent.mkdir(parents=True)
    path.write_text("mine\n")

    assert _run(inbox) == 0

    assert path.read_text() == "mine\n"
    out = capsys.readouterr().out
    assert f"skipped {GYM_FILE}: it has no field-export comment" in out
    assert "new: 0, rewritten: 0, unchanged: 0, skipped: 1" in out


def test_a_marker_after_a_byte_order_mark_still_counts(app: _FakeApp, inbox: Path) -> None:
    app.conversations = []
    path = _marked(inbox / "gym/2026-12-01-aaaaaaaaaaaa.md", "2026-12-01T12:00:00+00:00")
    path.write_text(path.read_text(), encoding="utf-8-sig")

    assert _run(inbox) == 0

    assert not path.exists()


def test_a_failed_write_leaves_no_partial_transcript(
    app: _FakeApp,
    inbox: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _full_disk(self: Path, target: Path) -> Path:
        raise OSError(f"disk full {CHAT_TEXT}")

    monkeypatch.setattr(Path, "replace", _full_disk)

    assert _run(inbox) == api.EXIT_FAILED

    assert _files(inbox) == []
    err = capsys.readouterr().err
    assert "OSError" in err
    assert CHAT_TEXT not in err


def test_output_has_no_chat_text(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(inbox) == 0
    success = capsys.readouterr()
    assert success.out.splitlines() == [
        "expired: 0",
        f"new {GYM_FILE}",
        "new: 1, rewritten: 0, unchanged: 0, skipped: 0",
    ]
    assert success.err == ""

    app.truncated = True
    assert _run(inbox) == 0
    truncated = capsys.readouterr()
    assert "truncated" in truncated.err

    app.raw = f'{{"conversations": "{CHAT_TEXT}'.encode()
    assert _run(inbox) == api.EXIT_FAILED
    malformed = capsys.readouterr()
    assert "field API did not answer with JSON" in malformed.err

    for captured in (success, truncated, malformed):
        assert CHAT_TEXT not in captured.out + captured.err


def _without(key: str) -> dict[str, Any]:
    chat = _chat()
    del chat[key]
    return chat


@pytest.mark.parametrize(
    "conversations",
    [
        [_chat(_turn("user", CHAT_TEXT, "../../escape"))],
        [_chat(_turn("user", CHAT_TEXT, "gym\n"))],
        [_chat(chat_id=f"../../{CHAT_TEXT}")],
        [_chat(started_at="2026-12-20T18:00:00")],
        [_chat(last_message_at=CHAT_TEXT)],
        [_chat(_turn(CHAT_TEXT, "hi"))],
        [_chat({**_turn("user", ""), "text": 5})],
        [{**_chat(), "turns": CHAT_TEXT}],
        [_without("turns")],
        [CHAT_TEXT],
        [_chat(chat_id=OTHER_ID), _chat(_turn("user", CHAT_TEXT, "/etc"))],
    ],
    ids=[
        "sport path",
        "sport newline",
        "id path",
        "naive time",
        "bad time",
        "bad role",
        "bad text",
        "turns not a list",
        "missing key",
        "not an object",
        "a good one before a bad one",
    ],
)
def test_an_unexpected_response_writes_nothing_and_is_not_quoted(
    app: _FakeApp,
    inbox: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    conversations: list[Any],
) -> None:
    app.conversations = conversations

    assert _run(inbox) == api.EXIT_FAILED

    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []
    captured = capsys.readouterr()
    assert "field API answered with an unexpected shape" in captured.err
    assert CHAT_TEXT not in captured.out + captured.err


def _marked(path: Path, last_message_at: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<!-- field-export last_message_at={last_message_at} -->\n# Chat\n")
    return path


def test_expired_transcripts_are_removed_and_others_kept(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app.conversations = []
    past, edge = "2026-12-10T11:59:59+00:00", "2026-12-10T12:00:00+00:00"
    expired = _marked(inbox / "gym/2026-12-10-aaaaaaaaaaaa.md", past)
    renamed = _marked(inbox / "gym/renamed-by-the-owner.md", past)
    kept = [
        _marked(inbox / "gym/2026-12-10-bbbbbbbbbbbb.md", edge),
        _marked(inbox / "gym/2026-12-10-cccccccccccc.md", "not-a-time"),
        _marked(inbox / "gym/2026-12-10-dddddddddddd.md", "2026-12-10T11:59:59"),
        _marked(inbox.parent / "gym/2026-12-10-reviewed.md", past),
        _marked(inbox / "candidates/gym.extract.yaml", past),
    ]
    unmarked = inbox / "gym/notes.md"
    unmarked.write_bytes(b"\xff mine\n")

    assert _run(inbox) == 0

    assert not expired.exists()
    assert not renamed.exists()
    assert all(path.exists() for path in [*kept, unmarked])
    assert "expired: 2" in capsys.readouterr().out


def test_expired_transcripts_go_even_when_the_export_fails(
    app: _FakeApp, inbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expired = _marked(inbox / "gym/2026-12-01-aaaaaaaaaaaa.md", "2026-12-01T12:00:00+00:00")
    monkeypatch.delenv("FIELD_API_TOKEN")

    assert _run(inbox) == api.EXIT_NO_TOKEN

    assert not expired.exists()


def test_a_partial_transcript_of_a_killed_run_is_removed(app: _FakeApp, inbox: Path) -> None:
    app.conversations = []
    left = inbox / "gym/2026-12-23-aaaaaaaaaaaa.partial"
    left.parent.mkdir(parents=True)
    left.write_text(CHAT_TEXT)
    other = inbox / "gym/mine.partial"
    other.write_text("mine")

    assert _run(inbox) == 0

    assert not left.exists()
    assert other.exists()


def test_a_chat_past_the_retention_is_not_written(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The app may keep chats longer than the inbox does."""
    app.conversations = [_chat(last_message_at="2026-12-09T12:00:00Z")]

    assert _run(inbox) == 0

    assert _files(inbox) == []
    assert "left out 1 older than 14 days" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("since", "sent"), [("7d", "2026-12-17"), ("2026-12-01", "2026-12-01")], ids=["days", "date"]
)
def test_since_is_sent_as_a_date(app: _FakeApp, inbox: Path, since: str, sent: str) -> None:
    code = field_export.main(["--since", since, "--url", f"{LOCAL_URL}/"], inbox=inbox, now=NOW)

    assert code == 0
    [request] = app.requests
    assert request.full_url == f"{LOCAL_URL}/api/admin/field/chats?since={sent}"
    assert request.get_method() == "GET"
    # The app scrubs up to 1,000 turns before it answers.
    assert app.timeouts == [60]
    assert request.get_header("Authorization") == f"Bearer {LOCAL_TOKEN}"


@pytest.mark.parametrize("since", ["7", "0d", "24h", "20261201", "2026-13-01", "9999999999d"])
def test_a_bad_since_is_a_usage_error(app: _FakeApp, inbox: Path, since: str) -> None:
    with pytest.raises(SystemExit) as raised:
        field_export.main(["--since", since, "--url", LOCAL_URL], inbox=inbox, now=NOW)

    assert raised.value.code == 2
    assert app.requests == []


def test_an_https_host_uses_the_keychain_token(
    app: _FakeApp, inbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str, str]] = []

    def _keychain(service: str, account: str, *, scope: str) -> str:
        asked.append((service, account, scope))
        return f"{KEYCHAIN_TOKEN}\n"

    monkeypatch.setattr(api, "read_keychain_token", _keychain)
    monkeypatch.setenv("OPS_API_URL", "https://example.com")

    assert field_export.main(["--since", "7d"], inbox=inbox, now=NOW) == 0

    assert asked == [("ai-trainer-field-read", "field", "field:read")]
    [request] = app.requests
    assert request.full_url.startswith("https://example.com/api/admin/field/chats?")
    assert request.get_header("Authorization") == f"Bearer {KEYCHAIN_TOKEN}"


def test_a_missing_keychain_token_names_the_field_scope(
    monkeypatch: pytest.MonkeyPatch, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(api, "_current_platform", lambda: "linux")

    assert _run(inbox, url="https://example.com") == api.EXIT_NO_TOKEN

    err = capsys.readouterr().err
    assert "field:read" in err
    assert "ops:read" not in err
    assert "/admin/tokens" in err


def test_a_missing_local_token_stops_before_a_request(
    app: _FakeApp,
    inbox: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FIELD_API_TOKEN", " ")

    assert _run(inbox) == api.EXIT_NO_TOKEN

    assert app.requests == []
    assert "FIELD_API_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_an_http_error_is_reported_once_without_the_body_or_token(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    app.status = status
    app.raw = f"{CHAT_TEXT} {LOCAL_TOKEN}".encode()

    assert _run(inbox) == api.EXIT_FAILED

    assert len(app.requests) == 1
    captured = capsys.readouterr()
    assert f"field API answered HTTP {status}" in captured.err
    assert ("field:read" in captured.err) == (status == 403)
    assert CHAT_TEXT not in captured.out + captured.err
    assert LOCAL_TOKEN not in captured.out + captured.err


def test_the_url_must_be_set_and_https_or_local(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert field_export.main(["--since", "7d"], inbox=inbox, now=NOW) == api.EXIT_FAILED
    assert "OPS_API_URL" in capsys.readouterr().err
    assert _run(inbox, url="http://example.com") == api.EXIT_FAILED
    assert "https" in capsys.readouterr().err
    assert app.requests == []


def test_the_script_runs_by_path() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/prod/field_export.py", "--help"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "--since" in result.stdout


@pytest.mark.parametrize(
    ("raw_intents", "expected"),
    [
        (None, None),
        ([], ()),
        (
            [{"kind": "log_session", "sport": "gym"}, {"kind": "ask_question", "sport": None}],
            (("log_session", "gym"), ("ask_question", None)),
        ),
    ],
    ids=["null", "empty", "valid"],
)
def test_parse_turn_reads_routing_decision_intents(
    raw_intents: list[dict[str, Any]] | None,
    expected: tuple[tuple[str, str | None], ...] | None,
) -> None:
    raw = {**_turn("assistant", "Logged."), "intents": raw_intents}
    turn = field_export._parse_turn(raw)
    if expected is None:
        assert turn.intents is None
    else:
        assert turn.intents is not None
        assert [(i.kind, i.sport) for i in turn.intents] == list(expected)


def test_parse_turn_defaults_missing_intents_to_none() -> None:
    turn = field_export._parse_turn(_turn("assistant", "Logged."))
    assert turn.intents is None


@pytest.mark.parametrize(
    "bad_intents",
    [
        CHAT_TEXT,
        [CHAT_TEXT],
        [{"kind": 123, "sport": None}],
        [{"kind": "log_session", "sport": 123}],
        [{"sport": "gym"}],
    ],
    ids=["not a list", "item not mapping", "bad kind", "bad sport", "missing kind"],
)
def test_parse_turn_rejects_malformed_intents_without_quoting(
    app: _FakeApp,
    inbox: Path,
    capsys: pytest.CaptureFixture[str],
    bad_intents: Any,
) -> None:
    app.conversations = [_chat({**_turn("assistant", CHAT_TEXT), "intents": bad_intents})]

    assert _run(inbox) == api.EXIT_FAILED

    captured = capsys.readouterr()
    assert "field API answered with an unexpected shape" in captured.err
    assert CHAT_TEXT not in captured.out + captured.err
