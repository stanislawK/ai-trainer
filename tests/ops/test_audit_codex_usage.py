"""Synthetic Codex telemetry for ticket attribution and approval accounting."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.audit_codex_usage import audit, report_tickets

START = datetime(2026, 12, 19, 12, tzinfo=UTC)


def write_session(
    path: Path,
    identifier: str,
    cwd: Path,
    events: list[tuple[int, str, dict[str, Any]]],
    *,
    parent: str | None = None,
    provider: str = "openai",
) -> None:
    records = [
        (
            0,
            "session_meta",
            {
                "id": identifier,
                "cwd": str(cwd),
                "model_provider": provider,
                "parent_thread_id": parent,
            },
        ),
        *events,
    ]
    path.write_text(
        "".join(
            json.dumps(
                {
                    "timestamp": (START + timedelta(seconds=seconds)).isoformat(),
                    "type": kind,
                    "payload": payload,
                }
            )
            + "\n"
            for seconds, kind, payload in records
        )
    )


def usage(
    seconds: int, total: tuple[int, int, int], last: tuple[int, int, int]
) -> tuple[int, str, dict[str, Any]]:
    fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    return (
        seconds,
        "event_msg",
        {
            "type": "token_count",
            "info": {
                "total_token_usage": dict(zip(fields, total, strict=True)),
                "last_token_usage": dict(zip(fields, last, strict=True)),
            },
        },
    )


def context(seconds: int, model: str) -> tuple[int, str, dict[str, Any]]:
    return seconds, "turn_context", {"model": model, "effort": "low"}


def call(seconds: int, identifier: str, command: str) -> tuple[int, str, dict[str, Any]]:
    if not command.startswith("tools.write_stdin"):
        command = "text(await tools.exec_command({cmd:" + json.dumps(command) + "}))"
    return (
        seconds,
        "response_item",
        {"type": "custom_tool_call", "call_id": identifier, "name": "exec", "input": command},
    )


def result(seconds: int, identifier: str, output: str) -> tuple[int, str, dict[str, Any]]:
    return (
        seconds,
        "response_item",
        {
            "type": "custom_tool_call_output",
            "call_id": identifier,
            "output": [{"type": "input_text", "text": output}],
        },
    )


def test_ticket_report_parent_tree_draft_boundary_and_approval_share(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    records = tmp_path / "sessions"
    records.mkdir()
    draft = 'gh pr create --draft --title "Fix (#763)"'
    write_session(
        records / "main.jsonl",
        "main",
        root,
        [
            context(0, "gpt-test"),
            usage(1, (100, 20, 10), (100, 20, 10)),
            usage(2, (100, 20, 10), (100, 20, 10)),  # duplicate update
            call(3, "create", "\n" + draft),
            result(4, "create", '{"session_id": 4321}'),
            call(5, "poll", "tools.write_stdin({session_id:4321})"),
            result(
                6,
                "poll",
                '{"exit_code":0,"output":"https://github.com/stanislawK/ai-trainer/pull/784"}',
            ),
            usage(7, (200, 30, 20), (100, 10, 10)),
        ],
    )
    # Child cwd differs, but the explicit parent chain is in scope.
    write_session(
        records / "child.jsonl",
        "child",
        tmp_path,
        [context(0, "gpt-test"), usage(2, (60, 10, 5), (60, 10, 5))],
        parent="main",
    )
    write_session(
        records / "review.jsonl",
        "review",
        tmp_path,
        [
            context(0, "codex-auto-review"),
            usage(2, (50, 20, 3), (50, 20, 3)),
            usage(7, (100, 40, 6), (50, 20, 3)),
        ],
        parent="child",
    )
    write_session(
        records / "other.jsonl",
        "other",
        root,
        [context(0, "gpt-test"), usage(2, (999, 0, 0), (999, 0, 0))],
        parent="main",
        provider="other",
    )
    sessions, gaps = audit(records.iterdir(), [root], START)
    report_tickets(sessions, START, None)
    output = capsys.readouterr().out
    assert "| #763 | #784 | 1 | 3 | 210 | 50 | 160 | 18 | 1 | 30 | 18.8% | observed |" in output
    assert "gpt-test / effort low" in output
    assert "codex-auto-review / effort low" in output
    assert "999" not in output
    assert gaps["excluded other or unknown provider files"] == 1


def test_ticket_report_rejects_failed_ambiguous_and_unmatched_drafts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    records = tmp_path / "sessions"
    records.mkdir()
    draft = 'gh pr create --draft --title "Fix (#763)"'
    ok = '{"exit_code":0,"output":"https://github.com/stanislawK/ai-trainer/pull/784"}'
    base = [context(0, "gpt-test"), usage(1, (100, 0, 1), (100, 0, 1))]
    write_session(
        records / "failed.jsonl",
        "failed",
        root,
        [
            *base,
            call(2, "draft", draft),
            result(3, "draft", '{"exit_code":1}'),
            result(4, "unmatched", ok),
        ],
    )
    write_session(
        records / "ambiguous.jsonl",
        "ambiguous",
        root,
        [
            *base,
            call(2, "draft", draft),
            result(3, "draft", ok),
            call(4, "other", draft.replace("763", "764")),
            result(5, "other", ok.replace("784", "785")),
        ],
    )
    write_session(
        records / "partial.jsonl",
        "partial",
        root,
        [
            *base,
            call(2, "draft", draft),
            result(3, "draft", '{"session_id": 42}'),
            call(4, "poll", "tools.write_stdin({session_id:43})"),
            result(5, "poll", ok),
        ],
    )
    sessions, _ = audit(records.iterdir(), [root], START)
    report_tickets(sessions, START, None)
    output = capsys.readouterr().out
    assert "No attributable completed tickets" in output
    assert "3 root sessions" in output


def test_scope_and_counter_gaps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.audit_codex_usage import report_window

    root = tmp_path / "repo"
    root.mkdir()
    records = tmp_path / "sessions"
    records.mkdir()
    main = records / "main.jsonl"
    write_session(
        main,
        "main",
        root,
        [
            (0, "turn_context", {"model": "private/path", "effort": "invalid"}),
            (1, "event_msg", {"type": "token_count"}),
            usage(2, (50, 0, 3), (30, 0, 2)),
            usage(3, (60, 20, 4), (10, 20, 1)),  # impossible cache count
            usage(4, (70, 20, 5), (10, 0, 1)),
            call(5, "draft", 'gh pr create --draft --title "Fix (#763)"'),
            result(
                6,
                "draft",
                '{"exit_code":0,"output":"https://github.com/stanislawK/ai-trainer/pull/784"}',
            ),
        ],
    )
    (records / "duplicate.jsonl").write_text(main.read_text())
    (records / "link.jsonl").symlink_to(main)
    (records / "broken.jsonl").write_text("not-json")
    (records / "missing-meta.jsonl").write_text(json.dumps({"type": "turn_context"}))
    (records / "naive-time.jsonl").write_text(
        json.dumps(
            {
                "type": "session_meta",
                "timestamp": "2026-12-19T12:00:00",
                "payload": {"id": "naive", "cwd": str(root), "model_provider": "openai"},
            }
        )
    )
    write_session(records / "orphan.jsonl", "orphan", root, [], parent="missing")
    write_session(
        records / "outside.jsonl",
        "outside",
        tmp_path,
        [
            usage(1, (999, 0, 1), (999, 0, 1)),
        ],
    )
    write_session(records / "unlinked.jsonl", "unlinked", root, [])
    path = records / "unlinked.jsonl"
    metadata = json.loads(path.read_text())
    metadata["payload"]["source"] = {"subagent": {"other": "unknown"}}
    path.write_text(json.dumps(metadata) + "\n")
    write_session(
        records / "child.jsonl",
        "child",
        root,
        [context(0, "gpt-child"), usage(1, (7, 0, 1), (7, 0, 1))],
    )
    path = records / "child.jsonl"
    lines = path.read_text().splitlines()
    metadata = json.loads(lines[0])
    metadata["payload"]["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": "main"}}}
    path.write_text("\n".join([json.dumps(metadata), *lines[1:]]) + "\n")
    sessions, gaps = audit(sorted(records.iterdir()), [root], START)
    assert set(sessions) == {"main", "child"}
    assert gaps["duplicate files"] == 1
    assert gaps["invalid records"] == 1
    assert gaps["counter gaps/resets (last only)"] == 1
    assert gaps["unreadable or invalid session files"] == 3
    assert gaps["unlinked child sessions (excluded)"] == 2
    report_window(sessions)
    report_tickets(sessions, START, 763)
    output = capsys.readouterr().out
    assert "| #763 | #784 | 1 | 3 | 47 | 0 | 47 | 4 | 1 | 0 | 0.0% | partial |" in output
    assert "private/path" not in output
    assert "unknown / effort unknown" in output
    assert "999" not in output
    report_tickets(sessions, START, 764)
    assert "No attributable completed tickets" in capsys.readouterr().out


def test_missing_event_file_and_out_of_window_draft(tmp_path: Path) -> None:
    from collections import Counter

    from scripts.audit_codex_usage import Draft, Session, read_scoped_events, ticket_runs

    session = Session("main", None, tmp_path, START, drafts=[Draft(763, 784, START)])
    gaps: Counter[str] = Counter()
    sessions = read_scoped_events(
        {"main": session}, {"main": tmp_path / "missing"}, [tmp_path], START, gaps
    )
    assert gaps["unreadable or invalid session files"] == 1
    assert ticket_runs(sessions, START) == ([], 1)
    assert ticket_runs(sessions, START + timedelta(seconds=1)) == ([], 1)


def test_cli_project_scope_and_invalid_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import runpy
    import sys

    from scripts.audit_codex_usage import main

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "broken.jsonl").write_text("invalid")
    monkeypatch.setattr(sys, "argv", ["audit_codex_usage.py", "--days", "3650", "--ticket", "763"])
    main()
    output = capsys.readouterr().out
    assert "0 sessions with usage" in output
    assert "Scan caveats" in output
    assert str(tmp_path) not in output
    monkeypatch.setattr(sys, "argv", ["audit_codex_usage.py", "--days", "0"])
    with pytest.raises(SystemExit) as invalid:
        runpy.run_path(
            str(Path(__file__).resolve().parents[2] / "scripts/audit_codex_usage.py"),
            run_name="__main__",
        )
    assert invalid.value.code == 2
    monkeypatch.setattr(sys, "argv", ["audit_codex_usage.py"])
    with monkeypatch.context() as nested:
        nested.setattr("scripts.audit_codex_usage.workspace_roots", lambda: [])
        with pytest.raises(SystemExit) as missing:
            main()
        assert missing.value.code == 2
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as outside:
        main()
    assert outside.value.code == 2


@pytest.mark.parametrize(
    "command",
    [
        "echo 'gh pr create --draft --title \"Fix (#763)\"'",
        'gh pr create --title "Fix (#763)" --body "mentions --draft"',
        'gh pr create --title "Fix" --body "(#763) --draft"',
        'gh pr create --draft --title "Fix (#763)"; gh pr view',
        'gh pr create --draft --title "Fix (#763)" --title "Other (#764)"',
        "gh pr create --draft --title",
        "gh pr create --draft --title --bad",
        'gh pr create --draft --title "Fix (#763)" --unknown',
        "cat > file <<'EOF'\ngh pr create --draft --title \"Fix (#763)\"",
        'echo "fake"\ngh pr create --draft --title "Fix (#763)"',
    ],
)
def test_ambiguous_or_non_draft_command_is_rejected(command: str) -> None:
    from scripts.audit_codex_usage import shell_draft_ticket

    assert shell_draft_ticket(command) is None


def test_supported_draft_commands_and_results() -> None:
    from scripts.audit_codex_usage import DraftTracker, command_result, shell_draft_ticket

    command = 'gh pr create --draft --base main --title "Fix (#763)" --body-file /tmp/body'
    assert shell_draft_ticket("git status") is None
    assert shell_draft_ticket(command) == 763
    assert (
        shell_draft_ticket(
            "cat > /tmp/body <<'EOF'\nText\nEOF\ngit push -u origin branch && " + command
        )
        == 763
    )
    tracker = DraftTracker()
    tracker.call({"name": "unrelated", "call_id": "irrelevant", "input": "read-only"})
    tracker.call(
        {"name": "exec_command", "call_id": "native", "arguments": json.dumps({"cmd": command})}
    )
    assert (
        tracker.result(
            {
                "call_id": "native",
                "output": '{"exit_code":0,"output":"https://github.com/stanislawK/ai-trainer/pull/784"}',
            },
            START,
        )
        is not None
    )
    tracker.call(
        {"name": "exec", "call_id": "multiple", "input": call(0, "multiple", command)[2]["input"]}
    )
    assert (
        tracker.result(
            {
                "call_id": "multiple",
                "output": [{"text": '{"exit_code":0}'}, {"text": '{"exit_code":0}'}],
            },
            START,
        )
        is None
    )
    assert command_result([None, {}, {"text": "not json"}]) is None


def test_diagnostics(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    large = (40000, 0, 5)
    for i in range(2):
        write_session(
            tmp_path / f"main{i}",
            f"private{i}",
            tmp_path,
            [
                context(0, "codex-auto-review"),
                usage(0, large, large),
                usage(1, large, large),
                usage(900, (80000, 0, 10), large),
                usage(18000, large, large),
                call(18001, "draft", 'gh pr create --draft --title "Fix (#42)"'),
                result(
                    18002,
                    "draft",
                    '{"exit_code":0,"output":"https://github.com/stanislawK/ai-trainer/pull/55"}',
                ),
                usage(18003, (80000, 0, 10), large),
            ],
        )
        for j in range(2):
            write_session(
                tmp_path / f"child{i}{j}",
                f"sensitive{i}{j}",
                tmp_path,
                [
                    result(-1, "old", "secret" * 2000),
                    usage(-60, large, large),
                    usage(0, (80000, 0, 10), large),
                    result(2, "live", "secret" * 2000),
                    result(20000, "late", "secret" * 2000),
                ],
                parent=f"private{i}",
            )
    sessions, _ = audit(tmp_path.iterdir(), [tmp_path], START)
    report_tickets(sessions, START, 42, diagnostics=True)
    output = capsys.readouterr().out
    for expected in (
        "first=2/80,000",
        "first=1/40,000",
        "15-60m=1/40,000",
        "unknown=1/40,000",
        "fresh=160,000 output=20 updates=4",
        "unknown results=2 chars=24,000 large=2/24,000",
        "automatic reviews updates=3 fresh=120,000 share=60.0%",
    ):
        assert output.count(expected) == 2
    assert all(value not in output for value in ("secret", "sensitive", "private", str(tmp_path)))


def test_gap_edges_and_text_sizes() -> None:
    from scripts.audit_codex_usage import CounterReader, result_size

    reader = CounterReader()
    assert reader.bucket(START, False) == "first"
    assert reader.bucket(START - timedelta(seconds=1), False) == "unknown"
    assert reader.bucket(START, False) == "<15m"
    assert reader.bucket(START + timedelta(hours=1), False) == "15-60m"
    assert reader.bucket(START + timedelta(hours=3), False) == ">60m"
    assert result_size("abc") == 3
    assert result_size(None) == 0


def test_compound_draft() -> None:
    from scripts.audit_codex_usage import shell_draft_ticket

    command = (
        "git push -u origin docs/42-fix && "
        "git rev-parse HEAD >> .acceptance/42/state.md && "
        'gh pr create --draft --title "Fix (#42)"'
    )
    assert shell_draft_ticket(command) == 42
    for invalid in [
        command.replace("/42/", "/43/"),
        command.replace(" && ", " || "),
        command + " && echo done",
    ]:
        assert shell_draft_ticket(invalid) is None


def test_usage_warnings(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.audit_codex_usage import Draft, TicketRun, Usage, report_diagnostics

    rows = [
        Usage(START, "main", "model", 40000, 0, 2, ">60m"),
        Usage(START, "auto-review", "model", 20000, 0, 2),
    ]
    report_diagnostics(TicketRun(Draft(1, 2, START), 0, rows, 0, False, []), 1)
    output = capsys.readouterr().out
    assert "Long pause" in output
    assert "40,000" in output
    assert "Approval overhead" in output
    assert "33.3%" in output


@pytest.mark.parametrize("case", ["status", "registered", "approval", "null"])
def test_guard_usage(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from scripts import audit_codex_usage as mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    roots = [tmp_path / "repo"]
    if case == "registered":
        roots.append(tmp_path / "clean")
    monkeypatch.setattr(mod, "workspace_roots", lambda: roots)
    files = tmp_path / "sessions"
    files.mkdir()
    ticket = tmp_path / ".acceptance/42"
    ticket.mkdir(parents=True)
    revision = "a" * 40
    url = "https://github.com/stanislawK/ai-trainer/pull/55"
    cmd = (
        "git push origin docs/42-fix && "
        "git rev-parse HEAD >> .acceptance/42/state.md && "
        'gh pr create --draft --title "Fix (#42)"'
    )
    wrapped = call(3, "create", cmd)
    wrapped[2]["input"] = f"""await eval(load('x'))(`{cmd}`,'Publish?')"""
    reply = result(4, "create", url)
    reply[2]["output"].insert(
        0, {"type": "input_text", "text": "Script completed\nWall time 0.1 seconds\nOutput:\n"}
    )
    main_file = files / "main.jsonl"

    def publish() -> None:
        write_session(
            main_file, "root", tmp_path / "repo", [usage(1, (10, 0, 1), (10, 0, 1)), wrapped, reply]
        )

    publish()
    events = [
        call(1, "ok", "git status --short --branch"),
        result(1, "ok", "status"),
        call(2, "deny", "touch canary && git tag --list"),
        result(2, "deny", "blocked"),
    ]
    guard = files / "guard.jsonl"
    if case == "approval":
        events.append(context(2, "codex-auto-review"))
    write_session(guard, "guard", tmp_path / "clean", [*events, usage(3, (20, 0, 1), (20, 0, 1))])
    records = [json.loads(line) for line in guard.read_text().splitlines()]
    records[0]["payload"]["git"] = {"commit_hash": revision}
    guard.write_text("".join(json.dumps(r) + "\n" for r in records))
    evidence = {
        "trusted": True,
        "checkout": str(tmp_path / "clean"),
        "revision": revision,
        "tool_events": records[1:5],
    }
    for name in ("clean", "linked"):
        (ticket / f"{name}.json").write_text(json.dumps(evidence))
    args = [
        "audit",
        "--days",
        "3650",
        "--ticket",
        "42",
        "--verified-pr",
        "55",
        "--guard-revision",
        revision,
    ]
    monkeypatch.setattr(sys, "argv", args)
    if case == "null":
        with guard.open("a") as stream:
            stream.write(json.dumps({"type": "response_item", "payload": None}) + "\n")
        mod.main()
        assert "| #42 | #55 | 1 | 1 | 10 |" in capsys.readouterr().out
        return
    args.insert(1, "--diagnostics")
    mod.main()
    output = capsys.readouterr().out
    if case == "approval":
        assert "Approval overhead" in output
        assert "share=66.7%" in output
        return
    if case == "registered":
        assert "| #42 | #55 | 1 | 2 | 30 |" in output
        return
    assert "| #42 | #55 | 1 | 2 | 30 |" in output
    assert str(tmp_path) not in output
    for mutation in ("wrong-event", "wrong-provider", "corrupt"):
        if mutation == "wrong-event":
            records[1]["payload"]["call_id"] = "changed"
        elif mutation == "wrong-provider":
            records[1]["payload"]["call_id"] = "ok"
            records[0]["payload"]["model_provider"] = "other"
        else:
            records.append(None)
        guard.write_text("".join(json.dumps(r) + "\n" for r in records))
        mod.main()
        assert "| #42 | #55 | 1 | 1 | 10 |" in capsys.readouterr().out
    args[-1] = "b" * 40
    mod.main()
    assert "| #42 | #55 | 1 | 1 | 10 |" in capsys.readouterr().out
    args.pop()
    args.pop()
    for body in [
        "Process exited with code 1\n" + url,
        "fatal: failed\n" + url,
        url + "\n" + url,
        '{"exit_code":1,"output":"' + url + '"}',
        url + "0",
    ]:
        reply[2]["output"][-1]["text"] = body
        publish()
        mod.main()
        assert "No attributable" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["audit", "--verified-pr", "55"])
    with pytest.raises(SystemExit):
        mod.main()


def test_structured_wrapper() -> None:
    from scripts.audit_codex_usage import Draft, DraftTracker

    tracker = DraftTracker()
    for code in (0, 1):
        command = """await eval(load('x'))(`gh pr create --draft --title "Fix (#42)"`,'Publish?')"""
        tracker.call({"call_id": "publish", "input": command, "name": "exec"})
        outcome = json.dumps(
            {"exit_code": code, "output": "https://github.com/stanislawK/ai-trainer/pull/55"}
        )
        response = result(4, "publish", outcome)[2]
        assert tracker.result(response, START) == (Draft(42, 55, START) if code == 0 else None)
        assert tracker.candidate(response, START) is None


def test_bad_revision(tmp_path: Path) -> None:
    from scripts.audit_codex_usage import GuardIndex

    session = tmp_path / "other.jsonl"
    write_session(session, "other", tmp_path, [])
    record = json.loads(session.read_text())
    record["payload"]["git"] = {"commit_hash": ["invalid"]}
    session.write_text(json.dumps(record))
    index: GuardIndex = {}
    _, gaps = audit([session], [tmp_path], START, guard_index=index)
    assert not index
    assert gaps.total() == 1
