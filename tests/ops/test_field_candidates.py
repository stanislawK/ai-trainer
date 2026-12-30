"""Tests for the candidate eval cases of scripts/prod/field_export.py (ADR-0038, #808). Every chat
here is made up, and no model is real."""

from __future__ import annotations

import io
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.request import Request

import pytest
import yaml
from pydantic_ai import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli
from scripts.prod import api, field_export

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
CHAT_ID = "0193f1a2-0000-7000-8000-00000000abcd"
STEM = "2026-12-20-00000000abcd"
SENT = "2026-12-20T23:30:00Z"
CASE = f"{STEM} at 2026-12-20T23:30:00+00:00"
CHAT_TEXT = "zzsentinel"

# What each message says, in the shape its sport's template returns.
_DAY = {"occurred_on": "2026-12-21", "date_source": "assumed_today"}
LOGS: dict[str, tuple[str, dict[str, Any]]] = {
    "climbing": (
        "3 6a boulders and flashed a 7a on lead",
        {
            **_DAY,
            "activities": [
                {"kind": "boulder", "count": 3, "grade": "6a"},
                {"kind": "lead", "count": 1, "grade": "7a", "style": "flash"},
            ],
        },
    ),
    "gym": (
        "Bench 3x8 @ 60, then 5 at 72,5 kg. Took an hour, RPE 8",
        {
            **_DAY,
            "activities": [
                {
                    "name": "Bench",
                    "sets": 3,
                    "reps": 8,
                    "load": {"original": "60", "value": 60, "unit": None},
                },
                {
                    "name": "Bench",
                    "reps": 5,
                    "load": {"original": "72,5 kg", "value": 72.5, "unit": "kg"},
                },
            ],
            "session_duration": {"value": 1, "unit": "h"},
            "rpe": 8,
        },
    ),
    "cycling": (
        "Rode 60 with 800 m of climbing in 2.5 h",
        {
            **_DAY,
            "activities": [
                {
                    "distance": {"original": "60", "value": 60, "unit": None},
                    "moving_time_min": 150,
                    "elevation": {"original": "800 m", "value": 800, "unit": "m"},
                }
            ],
        },
    ),
}


def _document(sport: str, output: dict[str, Any] | None = None) -> dict[str, Any]:
    """The draft the app stores for `output`, as the export returns it."""
    spec = default_sport_registry().get(sport).extraction
    assert spec is not None
    extraction = spec.output_type.model_validate(output or LOGS[sport][1])
    return {
        "occurred_on": extraction.occurred_on.isoformat(),
        "date_source": extraction.date_source,
        "started_at": None,
        **extraction.envelope().model_dump(),
        "feeling": None,
        "notes": None,
        "payload": extraction.to_payload().model_dump(mode="json"),
    }


def _draft(confirmed: dict[str, Any] | None, **overrides: Any) -> dict[str, Any]:
    return {
        "proposed_payload": confirmed,
        "confirmed_payload": confirmed,
        "edited": False,
        "discarded": False,
    } | overrides


def _turn(text: str, *drafts: dict[str, Any], role: str = "user", at: str = SENT) -> dict[str, Any]:
    return {
        "role": role,
        "text": text,
        "sports": ["gym"],
        "template_id": None,
        "template_version": None,
        "created_at": at,
        "drafts": list(drafts),
    }


def _log(sport: str = "gym", **overrides: Any) -> dict[str, Any]:
    return _turn(LOGS[sport][0], _draft(_document(sport), **overrides))


@dataclass
class _FakeApp:
    """Stands in for the app behind `api.urlopen`: one chat with these turns."""

    turns: list[dict[str, Any]] = field(default_factory=list)
    last_message_at: str = "2026-12-20T23:40:00Z"

    def urlopen(self, request: Request, timeout: float) -> io.BytesIO:
        chat = {
            "id": CHAT_ID,
            "started_at": "2026-12-20T18:00:00Z",
            "last_message_at": self.last_message_at,
            "turns": self.turns,
        }
        return io.BytesIO(json.dumps({"conversations": [chat], "truncated": False}).encode())


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> _FakeApp:
    fake = _FakeApp()
    monkeypatch.setattr(api, "urlopen", fake.urlopen)
    monkeypatch.setenv("FIELD_API_TOKEN", "field_local_test_token_123456")
    return fake


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    return tmp_path / "field/inbox"


def _run(inbox: Path, *, now: datetime = NOW) -> int:
    return field_export.main(
        ["--since", "7d", "--url", "http://localhost:8000"], inbox=inbox, now=now
    )


def _file(inbox: Path, sport: str = "gym") -> Path:
    return inbox / f"candidates/{sport}.extract.yaml"


def _cases(inbox: Path, sport: str = "gym") -> list[dict[str, Any]]:
    path = _file(inbox, sport)
    if not path.exists():
        return []
    cases: list[dict[str, Any]] = yaml.safe_load(path.read_text())["cases"]
    return cases


def _rewrite(path: Path, body: dict[str, Any]) -> None:
    """An owner's edit: the marker line stays."""
    marker = path.read_text().splitlines()[0]
    path.write_text(f"{marker}\n{yaml.safe_dump(body)}")


# AC: a turn with a confirmed draft yields one candidate; a turn without one yields none.
def test_a_confirmed_draft_yields_one_candidate_and_a_turn_without_one_none(
    app: _FakeApp, inbox: Path
) -> None:
    app.turns = [
        _turn("What did I bench last week?", at="2026-12-20T23:10:00Z"),
        _turn("60 kg.", role="assistant", at="2026-12-20T23:10:05Z"),
        _turn("Squat 3x5", _draft(None, discarded=True), at="2026-12-20T23:20:00Z"),
        _log(),
    ]

    assert _run(inbox) == 0

    [case] = _cases(inbox)
    text = LOGS["gym"][0]
    assert case["name"] == CASE
    assert case["inputs"]["prompt"] == text
    # 23:30 UTC is the next day in Warsaw.
    assert case["inputs"]["deps"] == {
        "message": text,
        "history": [
            {"role": "user", "text": "What did I bench last week?"},
            {"role": "user", "text": "Squat 3x5"},
        ],
        "today": "2026-12-21",
        "weekday": "Monday",
        "now_local": "2026-12-21T00:30:00+01:00",
        "timezone": "Europe/Warsaw",
        "recent": [],
        "answers": [],
        "gyms": [],
    }
    assert case["metadata"] == {
        "field": f"evals/field/gym/{STEM}.md",
        "review": "pending",
        "sent_at": "2026-12-20T23:30:00+00:00",
    }
    assert case["expected_output"]["occurred_on"] == "2026-12-21"
    assert [entry["sets"] for entry in case["expected_output"]["activities"]] == [3, None]


# AC: re-running the export does not duplicate a candidate.
def test_a_second_run_adds_no_candidate(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app.turns = [_log()]
    assert _run(inbox) == 0
    assert "candidates new: 1, unchanged: 0, skipped: 0" in capsys.readouterr().out
    before = _file(inbox).read_bytes()

    assert _run(inbox) == 0

    assert len(_cases(inbox)) == 1
    assert _file(inbox).read_bytes() == before
    assert "candidates new: 0, unchanged: 1, skipped: 0" in capsys.readouterr().out


async def _smoke(sport: str, root: Path, reply: dict[str, Any]) -> int:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # The draft's own output tool; the other one asks a question.
        [tool] = [
            t for t in info.output_tools if "occurred_on" in t.parameters_json_schema["properties"]
        ]
        return ModelResponse(parts=[ToolCallPart(tool.name, reply)])

    def judge() -> tuple[Model, str]:
        raise AssertionError("an extraction set has no judge")

    return await cli.execute_smoke(
        cli._build_parser().parse_args(["smoke", "--max-usd", "1", f"{sport}.extract"]),
        smoke_root=root,
        registry=cli._default_registry(),
        versions=cli._active_versions(default_sport_registry()),
        model_for=lambda _: (FunctionModel(respond), "under-test/model"),
        judge=judge,
    )


# AC: a candidate promoted by hand runs with `ai-trainer-evals smoke <id>`.
@pytest.mark.parametrize("sport", ["climbing", "gym", "cycling"])
async def test_a_promoted_candidate_runs_as_a_smoke_case(
    app: _FakeApp, inbox: Path, tmp_path: Path, sport: str, capsys: pytest.CaptureFixture[str]
) -> None:
    app.turns = [_log(sport)]
    assert _run(inbox) == 0

    # By hand: the case moves into the committed set, without its review mark.
    [case] = _cases(inbox, sport)
    del case["metadata"]["review"]
    committed = yaml.safe_load((ROOT / f"evals/smoke/{sport}.extract.yaml").read_text())
    smoke_root = tmp_path / "smoke"
    smoke_root.mkdir()
    (smoke_root / f"{sport}.extract.yaml").write_text(
        yaml.safe_dump({**committed, "known_gaps": {}, "cases": [case]})
    )

    said = LOGS[sport][1]
    assert await _smoke(sport, smoke_root, said) == 0, capsys.readouterr().out
    assert f"PASS {CASE}" in capsys.readouterr().out
    # The case grades the reply, so a wrong one fails.
    wrong = {**said, "activities": said["activities"] * 2}
    assert await _smoke(sport, smoke_root, wrong) == 1


def test_the_confirmed_draft_is_expected_not_the_proposal(app: _FakeApp, inbox: Path) -> None:
    app.turns = [_log(proposed_payload={"payload": {"sport": "gym", "activities": CHAT_TEXT}})]

    assert _run(inbox) == 0

    [case] = _cases(inbox)
    assert case["expected_output"]["activities"][0]["reps"] == 8
    assert CHAT_TEXT not in _file(inbox).read_text()


@pytest.mark.parametrize(
    ("edited", "others", "marks"),
    [
        (True, [], ["edited"]),
        (False, [_draft(None, discarded=True)], ["discarded"]),
        (True, [_draft(None, discarded=True)], ["edited", "discarded"]),
        (False, [_draft(None)], None),
    ],
    ids=["edited", "discarded", "both", "a pending one"],
)
def test_an_edited_or_partly_discarded_log_is_worth_a_look(
    app: _FakeApp, inbox: Path, edited: bool, others: list[dict[str, Any]], marks: list[str] | None
) -> None:
    app.turns = [_turn(LOGS["gym"][0], _draft(_document("gym"), edited=edited), *others)]

    assert _run(inbox) == 0

    [case] = _cases(inbox)
    assert case["metadata"].get("worth_a_look") == marks


def test_a_message_with_two_sports_gives_a_case_in_each_file(app: _FakeApp, inbox: Path) -> None:
    app.turns = [_turn("Both", _draft(_document("gym")), _draft(_document("climbing")))]

    assert _run(inbox) == 0

    assert [case["name"] for case in _cases(inbox)] == [CASE]
    # Its place among the message's drafts, so two of one sport can't share a name.
    assert [case["name"] for case in _cases(inbox, "climbing")] == [f"{CASE} draft 2"]


def test_an_imported_ride_and_a_photo_are_no_candidates(app: _FakeApp, inbox: Path) -> None:
    app.turns = [
        _turn("Import rides from Intervals.icu", _draft(_document("cycling"))),
        _turn("Photo of a machine", _draft(_document("gym"))),
    ]

    assert _run(inbox) == 0

    assert not (inbox / "candidates").exists()


def test_a_draft_confirmed_after_the_first_run_is_added(app: _FakeApp, inbox: Path) -> None:
    app.turns = [_turn(LOGS["gym"][0], _draft(None))]
    assert _run(inbox) == 0
    assert _cases(inbox) == []

    # The chat has no new message, so its transcript is unchanged.
    app.turns = [_log()]
    assert _run(inbox) == 0

    assert len(_cases(inbox)) == 1


def test_an_edited_candidate_survives_the_next_run(app: _FakeApp, inbox: Path) -> None:
    app.turns = [_log()]
    assert _run(inbox) == 0
    body = yaml.safe_load(_file(inbox).read_text())
    body["cases"][0]["expected_output"]["rpe"] = 3
    body["cases"][0]["metadata"]["ignore_fields"] = ["name"]
    _rewrite(_file(inbox), body)
    app.turns = [_log(), {**_log(), "created_at": "2026-12-20T23:35:00Z"}]

    assert _run(inbox) == 0

    edited, added = _cases(inbox)
    assert edited["expected_output"]["rpe"] == 3
    assert edited["metadata"]["ignore_fields"] == ["name"]
    assert added["name"] == f"{STEM} at 2026-12-20T23:35:00+00:00"


def test_expired_candidates_go_even_when_the_export_fails(
    app: _FakeApp,
    inbox: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app.turns = [_log(), {**_log(), "created_at": "2026-12-22T09:00:00Z"}]
    assert _run(inbox) == 0
    body = yaml.safe_load(_file(inbox).read_text())
    renamed = _file(inbox).with_name("mine.yaml")
    renamed.write_bytes(_file(inbox).read_bytes())
    # The owner's own cases have no time to go by.
    body["cases"].append({"name": "mine", "inputs": {"prompt": "hi"}})
    body["cases"].append({"name": "undated", "metadata": {"sent_at": "last week"}})
    _rewrite(_file(inbox), body)
    monkeypatch.delenv("FIELD_API_TOKEN")
    capsys.readouterr()

    # 14 days after the first message and a second: only that one has expired.
    late = datetime(2027, 1, 3, 23, 30, 1, tzinfo=UTC)
    assert _run(inbox, now=late) == api.EXIT_NO_TOKEN

    kept = f"{STEM} at 2026-12-22T09:00:00+00:00"
    assert [case["name"] for case in _cases(inbox)] == [kept, "mine", "undated"]
    out = capsys.readouterr().out
    assert "expired candidates: 2" in out
    assert "kept 2 in candidates/gym.extract.yaml without a readable sent_at" in out

    assert _run(inbox, now=datetime(2027, 2, 1, tzinfo=UTC)) == api.EXIT_NO_TOKEN

    assert [case["name"] for case in _cases(inbox)] == ["mine", "undated"]
    assert not renamed.exists()


def test_a_message_past_the_retention_is_not_added(app: _FakeApp, inbox: Path) -> None:
    """Its chat is still recent; the next run would only delete the case again."""
    app.turns = [{**_log(), "created_at": "2026-12-10T11:59:59Z"}]

    assert _run(inbox) == 0

    assert not _file(inbox).exists()


@pytest.mark.parametrize(
    "content",
    [
        "name: gym.extract\ncases: []\n",
        "# field-export candidates\ncases: [\n",
        "# field-export candidates\ncases: 5\n",
        "# field-export candidates\ncases: [5]\n",
        "# field-export candidates\n- 5\n",
    ],
    ids=["no marker", "broken", "cases not a list", "case not a mapping", "not a mapping"],
)
def test_a_file_the_script_cannot_own_is_named_and_left_alone(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    _file(inbox).parent.mkdir(parents=True)
    _file(inbox).write_text(content)
    app.turns = [_log()]

    assert _run(inbox) == 0

    assert _file(inbox).read_text() == content
    out = capsys.readouterr().out
    assert "left candidates/gym.extract.yaml alone" in out
    assert "candidates new: 0, unchanged: 0, skipped: 1" in out


def test_a_partial_file_of_a_killed_run_is_removed(app: _FakeApp, inbox: Path) -> None:
    partial = _file(inbox).with_suffix(".partial")
    partial.parent.mkdir(parents=True)
    partial.write_text(CHAT_TEXT)

    assert _run(inbox) == 0

    assert not partial.exists()


def _bad_gym(**changes: Any) -> dict[str, Any]:
    document = _document("gym")
    return {**document, "payload": {**document["payload"], **changes}}


def _uneven_circuit() -> dict[str, Any]:
    activity = {
        "name_as_typed": CHAT_TEXT,
        "measure": "reps",
        "circuit": 1,
        "rounds": 2,
        "sets": [{"reps": 10}, {"reps": 8}],
    }
    return _bad_gym(activities=[activity])


@pytest.mark.parametrize(
    ("confirmed", "reason"),
    [
        (_bad_gym(activities=CHAT_TEXT), "the draft doesn't read"),
        (_bad_gym(sport=CHAT_TEXT), "no sport extracts it"),
        ({"payload": {}}, "the draft doesn't read"),
        (_uneven_circuit(), "a circuit's rounds differ"),
    ],
    ids=["payload", "sport", "empty", "uneven circuit"],
)
def test_a_draft_that_cannot_be_mapped_is_counted_with_its_reason(
    app: _FakeApp,
    inbox: Path,
    capsys: pytest.CaptureFixture[str],
    confirmed: dict[str, Any],
    reason: str,
) -> None:
    app.turns = [_turn("Circuit", _draft(confirmed)), _log("climbing")]

    assert _run(inbox) == 0

    captured = capsys.readouterr()
    assert f"skipped a candidate of {STEM}: {reason}" in captured.out
    assert "candidates new: 1, unchanged: 0, skipped: 1" in captured.out
    assert CHAT_TEXT not in captured.out + captured.err


def test_output_names_the_file_and_no_chat_text(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    said = LOGS["gym"][1]
    named = {**said, "activities": [{"name": CHAT_TEXT, "reps": 5}]}
    app.turns = [_turn(f"{CHAT_TEXT} 5 reps", _draft(_document("gym", named)))]

    assert _run(inbox) == 0

    captured = capsys.readouterr()
    assert captured.out.splitlines()[-2:] == [
        "added 1 to candidates/gym.extract.yaml",
        "candidates new: 1, unchanged: 0, skipped: 0",
    ]
    assert CHAT_TEXT not in captured.out + captured.err


@pytest.mark.parametrize(
    "drafts",
    [CHAT_TEXT, [CHAT_TEXT], [_draft(None, confirmed_payload=5)], [_draft(None, edited="yes")]],
    ids=["not a list", "not an object", "bad payload", "bad flag"],
)
def test_unexpected_drafts_write_nothing(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str], drafts: Any
) -> None:
    app.turns = [{**_turn("hi"), "drafts": drafts}]

    assert _run(inbox) == api.EXIT_FAILED

    assert not inbox.exists()
    captured = capsys.readouterr()
    assert "field API answered with an unexpected shape" in captured.err
    assert CHAT_TEXT not in captured.out + captured.err


def test_an_app_that_sends_no_drafts_still_exports(app: _FakeApp, inbox: Path) -> None:
    """A release from before #806."""
    turn = _turn("hello")
    del turn["drafts"]
    app.turns = [turn]

    assert _run(inbox) == 0

    assert [p.name for p in inbox.rglob("*.md")] == [f"{STEM}.md"]


@pytest.mark.parametrize(
    ("text", "name", "marks"),
    [
        ("Bench [phone]", "Bench", ["scrubbed"]),
        ("Bench 3x8", "[name] press", ["scrubbed"]),
        ("Bench 3x8", "Bench", None),
    ],
    ids=["the message", "the draft", "neither"],
)
def test_a_scrubbed_case_is_worth_a_look(
    app: _FakeApp, inbox: Path, text: str, name: str, marks: list[str] | None
) -> None:
    """The scrubber reads "100 100 100" as a phone number, and the draft keeps the loads."""
    output = {**_DAY, "activities": [{"name": name, "sets": 3, "reps": 8}]}
    app.turns = [_turn(text, _draft(_document("gym", output)))]

    assert _run(inbox) == 0

    [case] = _cases(inbox)
    assert case["metadata"].get("worth_a_look") == marks


def test_a_draft_undone_after_a_run_loses_its_candidate(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    later = {**_log(), "created_at": "2026-12-20T23:35:00Z"}
    app.turns = [_log(), later]
    assert _run(inbox) == 0
    capsys.readouterr()

    app.turns = [_turn(LOGS["gym"][0], _draft(None)), later]
    assert _run(inbox) == 0

    assert [case["name"] for case in _cases(inbox)] == [f"{STEM} at 2026-12-20T23:35:00+00:00"]
    assert "withdrawn candidates: 1" in capsys.readouterr().out

    app.turns = [_turn(LOGS["gym"][0], _draft(None))]
    app.turns.append({**app.turns[0], "created_at": later["created_at"]})
    assert _run(inbox) == 0

    assert not _file(inbox).exists()


def test_a_broken_file_goes_once_all_it_can_hold_has_expired(
    app: _FakeApp, inbox: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every message in it was sent before the file was last written."""
    broken, foreign = _file(inbox), _file(inbox, "climbing")
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"# field-export candidates\r\ncases: [ \xff")
    foreign.write_text("cases: [")
    for path, sent in ((broken, NOW - timedelta(days=14)), (foreign, NOW - timedelta(days=99))):
        os.utime(path, (sent.timestamp(), sent.timestamp()))

    assert _run(inbox) == 0
    assert broken.exists()

    assert _run(inbox, now=NOW + timedelta(seconds=1)) == 0
    assert not broken.exists()
    assert foreign.exists()
    assert "deleted candidates/gym.extract.yaml: unreadable" in capsys.readouterr().out


def test_transcripts_are_exported_and_expired_without_the_projects_packages(
    app: _FakeApp,
    inbox: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The weekly job runs in the checkout's environment, which a pull can leave out of date."""
    app.turns = [_log()]
    assert _run(inbox) == 0
    [first] = inbox.glob("gym/*.md")
    old = first.rename(first.with_name("2026-12-01-000000000001.md"))
    old.write_text(old.read_text().replace("2026-12-20T23:40", "2026-12-01T23:40"))
    _file(inbox).unlink()
    monkeypatch.setitem(sys.modules, "scripts.prod.field_candidates", None)
    # From `sys.modules`: coverage can leave a second package object behind `scripts.prod`.
    monkeypatch.delattr(sys.modules["scripts.prod"], "field_candidates", raising=False)
    capsys.readouterr()

    assert _run(inbox) == api.EXIT_FAILED

    assert not old.exists()
    assert first.exists()
    assert not _file(inbox).exists()
    captured = capsys.readouterr()
    assert "expired: 1" in captured.out
    assert "no candidates, and none expired (ModuleNotFoundError); run `uv sync`" in captured.err


def _router_file(inbox: Path) -> Path:
    return inbox / "candidates/router.yaml"


def _router_cases(inbox: Path) -> list[dict[str, Any]]:
    path = _router_file(inbox)
    if not path.exists():
        return []
    cases: list[dict[str, Any]] = yaml.safe_load(path.read_text())["cases"]
    return cases


def _assistant_turn(
    text: str = "Got it.",
    *,
    intents: list[dict[str, Any]] | None = None,
    at: str = "2026-12-20T23:30:05Z",
) -> dict[str, Any]:
    return {**_turn(text, role="assistant", at=at), "intents": intents}


# AC: A turn with a decision yields one router candidate; a turn without one yields none.
def test_router_candidate_written_only_for_turns_with_decisions(app: _FakeApp, inbox: Path) -> None:
    app.turns = [
        # Older than cutoff (2026-12-24 - 14d = 2026-12-10T12:00:00Z): skipped.
        _turn("Old message", at="2026-12-10T11:59:59Z"),
        _assistant_turn(
            intents=[{"kind": "log_session", "sport": "gym"}], at="2026-12-10T12:00:01Z"
        ),
        # Multi-part reply with decision on both parts -> yields only ONE candidate.
        _turn("Bench 3x8 at 60 kg", at="2026-12-20T23:10:00Z"),
        _assistant_turn(
            "Part 1", intents=[{"kind": "log_session", "sport": "gym"}], at="2026-12-20T23:10:02Z"
        ),
        _assistant_turn(
            "Part 2", intents=[{"kind": "log_session", "sport": "gym"}], at="2026-12-20T23:10:03Z"
        ),
        # Turn with no decision (intents: null) -> yields NONE.
        _turn("No decision here", at="2026-12-20T23:15:00Z"),
        _assistant_turn("Reply without decision", intents=None, at="2026-12-20T23:15:05Z"),
        # Turn with empty stored decision (intents: []) -> yields ONE candidate.
        _turn("Empty decision", at="2026-12-20T23:20:00Z"),
        _assistant_turn("Okay", intents=[], at="2026-12-20T23:20:05Z"),
        # Turn with multiple intents and a scrubbed next_message.
        _turn("Bench and question", at="2026-12-20T23:25:00Z"),
        _assistant_turn(
            "Both handled",
            intents=[
                {"kind": "log_session", "sport": "gym"},
                {"kind": "ask_question", "sport": None},
            ],
            at="2026-12-20T23:25:05Z",
        ),
        # Also has an unconfirmed draft: withdrawal must NOT delete its router candidate.
        _turn(
            "Actually 100 100 [phone] next",
            _draft(None, discarded=True),
            at="2026-12-20T23:30:00Z",
        ),
        _assistant_turn(
            "Updated",
            intents=[{"kind": "correction", "sport": None}],
            at="2026-12-20T23:30:05Z",
        ),
        # Final unanswered user turn -> yields NONE.
        _turn("Unanswered", at="2026-12-20T23:35:00Z"),
    ]

    assert _run(inbox) == 0

    cases = _router_cases(inbox)
    assert [c["name"] for c in cases] == [
        f"{STEM} at 2026-12-20T23:10:00+00:00",
        f"{STEM} at 2026-12-20T23:20:00+00:00",
        f"{STEM} at 2026-12-20T23:25:00+00:00",
        f"{STEM} at 2026-12-20T23:30:00+00:00",
    ]
    assert cases[0]["metadata"]["next_message"] == "No decision here"
    assert "worth_a_look" not in cases[0]["metadata"]
    assert cases[1]["expected_output"] == {"intents": []}
    assert cases[2]["metadata"]["next_message"] == "Actually 100 100 [phone] next"
    assert cases[2]["metadata"]["worth_a_look"] == ["scrubbed"]
    assert cases[3]["metadata"]["next_message"] == "Unanswered"
    assert cases[3]["metadata"]["worth_a_look"] == ["scrubbed"]

    # Re-run with the same unconfirmed draft present: router candidate survives withdrawal.
    assert _run(inbox) == 0
    assert len(_router_cases(inbox)) == 4


# AC: Every candidate carries `label_source: model`.
def test_router_candidate_carries_pending_and_model_label_source(
    app: _FakeApp, inbox: Path
) -> None:
    app.turns = [
        _turn("What did I bench?", at="2026-12-20T23:20:00Z"),
        _assistant_turn("60 kg.", intents=None, at="2026-12-20T23:20:05Z"),
        _turn("Bench 3x8 at 60 kg", at="2026-12-20T23:30:00Z"),
        _assistant_turn(
            "Logged.",
            intents=[{"kind": "log_session", "sport": "gym"}],
            at="2026-12-20T23:30:05Z",
        ),
    ]

    assert _run(inbox) == 0

    [case] = _router_cases(inbox)
    assert case["name"] == CASE
    assert case["inputs"]["prompt"] == "Bench 3x8 at 60 kg"
    assert case["inputs"]["deps"] == {
        "message": "Bench 3x8 at 60 kg",
        "history": [
            {"role": "user", "text": "What did I bench?"},
            {"role": "assistant", "text": "60 kg."},
        ],
        "athlete_sports": [],
        "today": "2026-12-21",
        "now_local": "2026-12-21T00:30:00+01:00",
        "timezone": "Europe/Warsaw",
        "has_open_clarification": False,
    }
    assert case["metadata"] == {
        "field": f"evals/field/gym/{STEM}.md",
        "review": "pending",
        "label_source": "model",
        "sent_at": "2026-12-20T23:30:00+00:00",
    }
    assert case["expected_output"] == {"intents": [{"kind": "log_session", "sport": "gym"}]}
    assert "next_message" not in case["metadata"]


# AC: The pending-review guard from #808 covers these files.
def test_router_candidate_is_caught_by_pending_review_guard(
    app: _FakeApp, inbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_eval_smoke import _pending_cases

    app.turns = [
        _turn("Bench 3x8 at 60 kg", at="2026-12-20T23:30:00Z"),
        _assistant_turn(
            "Logged.",
            intents=[{"kind": "log_session", "sport": "gym"}],
            at="2026-12-20T23:30:05Z",
        ),
    ]
    assert _run(inbox) == 0

    content = _router_file(inbox).read_text()
    for folder in ("smoke", "datasets"):
        target = tmp_path / folder / "router.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    assert _pending_cases(tmp_path) == [
        f"smoke/router.yaml: {CASE}",
        f"datasets/router.yaml: {CASE}",
    ]

    # Expired router candidates are removed by delete_expired.
    monkeypatch.delenv("FIELD_API_TOKEN")
    late = datetime(2027, 1, 3, 23, 30, 1, tzinfo=UTC)
    assert _run(inbox, now=late) == api.EXIT_NO_TOKEN
    assert not _router_file(inbox).exists()


# AC: Re-running the export does not duplicate a candidate.
def test_rerunning_export_does_not_duplicate_router_candidate(app: _FakeApp, inbox: Path) -> None:
    app.turns = [
        _turn("Bench 3x8 at 60 kg", at="2026-12-20T23:30:00Z"),
        _assistant_turn(
            "Logged.",
            intents=[{"kind": "log_session", "sport": "gym"}],
            at="2026-12-20T23:30:05Z",
        ),
    ]
    assert _run(inbox) == 0
    assert len(_router_cases(inbox)) == 1

    # Second run does not duplicate.
    assert _run(inbox) == 0
    assert len(_router_cases(inbox)) == 1

    # Owner's edit survives a subsequent re-export.
    body = yaml.safe_load(_router_file(inbox).read_text())
    body["cases"][0]["expected_output"]["intents"] = [{"kind": "ask_question", "sport": None}]
    _rewrite(_router_file(inbox), body)

    assert _run(inbox) == 0
    [case] = _router_cases(inbox)
    assert case["expected_output"]["intents"] == [{"kind": "ask_question", "sport": None}]
