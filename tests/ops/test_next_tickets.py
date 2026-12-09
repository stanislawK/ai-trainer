"""Unit tests for scripts/next_tickets.py (ADR-0035)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.next_tickets import (
    NextTicketsError,
    Ticket,
    evaluate_tickets,
    fetch_open_tickets,
    format_report,
    load_proposed_adrs,
    main,
    parse_ticket,
    subprocess_run,
)


def _issue(
    number: int,
    title: str,
    *,
    labels: Sequence[str] = ("status:todo", "size:S", "model:sonnet", "risk:low"),
    body: str = "",
) -> dict[str, object]:
    return {
        "number": number,
        "title": title,
        "labels": [{"name": name} for name in labels],
        "body": body,
    }


def test_parse_ticket_extracts_labels_blockers_touches_and_reason() -> None:
    item = _issue(
        686,
        "backend: answer a machine photo",
        labels=("area:backend", "status:todo", "size:M", "model:opus", "risk:high"),
        body=(
            "**Touches:** `app/application/sample_chat.py`, "
            "`app/llm/sample_router.py`; "
            "hotspots: migration\n"
            "**Agent:** model:opus, risk:high — the router.\n"
            "**Blocked by:** #678, #681\n"
        ),
    )
    ticket = parse_ticket(item)
    assert ticket.number == 686
    assert ticket.model_label == "model:opus"
    assert ticket.risk_label == "risk:high"
    assert ticket.size_label == "size:M"
    assert ticket.size_rank == 1
    assert ticket.blocked_by_issues == (678, 681)
    assert ticket.non_issue_blockers == ()
    assert ticket.touches == frozenset(
        {"app/application/sample_chat.py", "app/llm/sample_router.py"}
    )
    assert ticket.adds_migration is True
    assert ticket.takes_doc_number is False
    assert ticket.agent_reason == "the router."


def test_parse_ticket_handles_missing_labels_string_labels_and_plain_touches() -> None:
    item: dict[str, object] = {
        "number": "42",
        "title": "docs: add adr",
        "labels": ["area:docs", "status:todo"],
        "body": (
            "**Touches:** docs/adr/0038-foo.md (new file), none\n"
            "**Agent:** model:sonnet - simple doc\n"
            "**Blocked by:** none\n"
        ),
    }
    ticket = parse_ticket(item)
    assert ticket.number == 42
    assert ticket.model_label == "model:unspecified"
    assert ticket.risk_label == "risk:unspecified"
    assert ticket.size_label == "size:?"
    assert ticket.size_rank == 9
    assert ticket.touches == frozenset({"docs/adr/0038-foo.md"})
    assert ticket.takes_doc_number is True
    assert ticket.agent_reason == "simple doc"
    assert ticket.non_issue_blockers == ()


def test_parse_ticket_detects_non_issue_blockers_and_proposed_adrs() -> None:
    item = _issue(
        700,
        "backend: use geo lookup",
        body=(
            "**Blocked by:** #100, owner decision on provider\n"
            "**References**\n- ADR: `docs/adr/0017-geographic-lookup.md`\n"
        ),
    )
    ticket = parse_ticket(item, proposed_adrs=frozenset({"0017"}))
    assert ticket.blocked_by_issues == (100,)
    assert ticket.non_issue_blockers == ("owner decision on provider", "ADR-0017 still Proposed")

    # Does not duplicate when the ADR number is already named on Blocked by.
    item_dup = _issue(
        701,
        "backend: geo lookup 2",
        body="**Blocked by:** ADR-0017 accepted\n",
    )
    ticket_dup = parse_ticket(item_dup, proposed_adrs=frozenset({"0017"}))
    assert ticket_dup.non_issue_blockers == ("ADR-0017 accepted",)


def test_parse_ticket_empty_body_and_non_list_labels() -> None:
    item: dict[str, object] = {"number": 5, "title": "bare", "labels": None, "body": ""}
    ticket = parse_ticket(item)
    assert ticket.touches == frozenset()
    assert ticket.agent_reason == ""
    assert ticket.blocked_by_issues == ()

    # Agent line without separator yields empty reason.
    item_no_sep = _issue(6, "no sep", body="**Agent:** model:sonnet, risk:low\n")
    assert parse_ticket(item_no_sep).agent_reason == ""


def test_load_proposed_adrs_reads_index_and_handles_missing_file(tmp_path: Path) -> None:
    assert load_proposed_adrs(tmp_path) == frozenset()

    adr_readme = tmp_path / "docs" / "adr" / "README.md"
    adr_readme.parent.mkdir(parents=True)
    adr_readme.write_text(
        "| 0016 | [Routes](0016.md) | Accepted | 2026-09-16 |\n"
        "| 0017 | [Geo](0017.md) | Proposed | 2026-09-16 |\n",
        encoding="utf-8",
    )
    assert load_proposed_adrs(tmp_path) == frozenset({"0017"})


def test_evaluate_tickets_filters_blockers_conflicts_and_ranks() -> None:
    tickets = [
        parse_ticket(
            _issue(
                10,
                "backend: active migration",
                labels=("area:backend", "status:in-progress", "size:M", "model:opus", "risk:high"),
                body=(
                    "**Touches:** `src/ai_trainer/web/sample_chat/reply.py`; hotspots: migration\n"
                ),
            )
        ),
        parse_ticket(
            _issue(
                11,
                "docs: active adr",
                labels=("area:docs", "status:in-review", "size:S", "model:sonnet", "risk:high"),
                body="**Touches:** `docs/adr/0038-foo.md`\n",
            )
        ),
        parse_ticket(
            _issue(
                20,
                "backend: ready small unblocker",
                labels=("area:backend", "status:todo", "size:M", "model:sonnet", "risk:low"),
                body=(
                    "**Touches:** `src/ai_trainer/domain/sample_gym.py`\n"
                    "**Agent:** model:sonnet, risk:low — clean domain change.\n"
                    "**Blocked by:** #1\n"
                ),
            )
        ),
        parse_ticket(
            _issue(
                21,
                "backend: blocked by #20",
                labels=("area:backend", "status:todo", "size:S", "model:sonnet", "risk:low"),
                body="**Touches:** `src/ai_trainer/domain/other.py`\n**Blocked by:** #20\n",
            )
        ),
        parse_ticket(
            _issue(
                22,
                "backend: ready smallest",
                labels=("area:backend", "status:todo", "size:S", "model:sonnet", "risk:low"),
                body=(
                    "**Touches:** `src/ai_trainer/adapters/sample_clock.py`\n**Blocked by:** none\n"
                ),
            )
        ),
        parse_ticket(
            _issue(
                23,
                "backend: overlaps chat dir and migration",
                labels=("area:backend", "status:todo", "size:S", "model:opus", "risk:high"),
                body="**Touches:** `src/ai_trainer/web/sample_chat/`; hotspots: migration\n",
            )
        ),
        parse_ticket(
            _issue(
                24,
                "web: overlaps reply exact",
                labels=("area:web", "status:todo", "size:S", "model:sonnet", "risk:low"),
                body="**Touches:** `src/ai_trainer/web/sample_chat/reply.py`\n",
            )
        ),
        parse_ticket(
            _issue(
                25,
                "docs: conflicts adr number",
                labels=("area:docs", "status:todo", "size:S", "model:sonnet", "risk:high"),
                body="**Touches:** `docs/adr/0039-bar.md`\n",
            )
        ),
        parse_ticket(
            _issue(
                26,
                "backend: child path under in-flight dir",
                labels=("area:backend", "status:todo", "size:S", "model:sonnet", "risk:low"),
                body="**Touches:** `src/ai_trainer/adapters/db/foo.py`\n",
            )
        ),
        parse_ticket(
            _issue(
                27,
                "backend: extra in-flight dir",
                labels=("area:backend", "status:todo", "size:S", "model:sonnet", "risk:low"),
                body="**Touches:** `src/ai_trainer/adapters/db/`\n",
            )
        ),
    ]

    in_flight, results = evaluate_tickets(tickets, extra_in_flight=frozenset({27}))
    assert {t.number for t in in_flight} == {10, 11, 27}

    ready = [r for r in results if r.is_parallel_safe]
    # #20 unblocks #21 so it ranks first even though it is size:M; #22 follows.
    assert [r.ticket.number for r in ready] == [20, 22]
    assert ready[0].unblocks == 1

    by_num = {r.ticket.number: r for r in results}
    assert by_num[21].blockers == ("#20",)
    assert any("overlaps #10" in c for c in by_num[23].conflicts)
    assert any("migration conflict with #10" in c for c in by_num[23].conflicts)
    assert any("overlaps #10" in c for c in by_num[24].conflicts)
    assert any("ADR/PRD numbering conflict with #11" in c for c in by_num[25].conflicts)
    assert any("overlaps #27" in c for c in by_num[26].conflicts)

    report = format_report(in_flight, results)
    assert "In flight: #10, #11, #27" in report
    assert (
        "**#20** backend: ready small unblocker "
        "(`model:sonnet, risk:low, size:M, unblocks 1 ticket`) — clean domain change. "
        "→ `/apply-ticket 20`"
    ) in report
    assert (
        "**#22** backend: ready smallest (`model:sonnet, risk:low, size:S`) → `/apply-ticket 22`"
    ) in report


def test_format_report_when_nothing_ready_and_plural_unblocks() -> None:
    # Plural unblocks wording
    t1 = parse_ticket(_issue(1, "unblocker"))
    t2 = parse_ticket(_issue(2, "child a", body="**Blocked by:** #1\n"))
    t3 = parse_ticket(_issue(3, "child b", body="**Blocked by:** #1\n"))
    _, res_plural = evaluate_tickets([t1, t2, t3])
    assert "unblocks 2 tickets" in format_report([], res_plural)

    # Nothing ready: prints conflicts and blockers
    active = parse_ticket(
        _issue(
            50,
            "active",
            labels=("status:in-progress",),
            body="**Touches:** `src/ai_trainer/web/sample_app.py`\n",
        )
    )
    conflicting = parse_ticket(
        _issue(51, "overlap", body="**Touches:** `src/ai_trainer/web/sample_app.py`\n")
    )
    blocked = parse_ticket(_issue(52, "waiting", body="**Blocked by:** #50\n"))
    in_flight, results = evaluate_tickets([active, conflicting, blocked])
    text = format_report(in_flight, results)
    assert "No ready, parallel-safe tickets right now." in text
    assert "**#51** overlap — conflicts: overlaps #50" in text
    assert "**#52** waiting — blocked by: #50" in text


def test_fetch_open_tickets_and_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = json.dumps([_issue(101, "backend: ready ticket")])

    def fake_run(args: Sequence[str]) -> str:
        assert args[:3] == ["gh", "issue", "list"]
        return payload

    tickets = fetch_open_tickets(run=fake_run, repo_root=tmp_path)
    assert len(tickets) == 1
    assert isinstance(tickets[0], Ticket)

    code = main([], run=fake_run, repo_root=tmp_path)
    assert code == 0
    assert "**#101**" in capsys.readouterr().out

    # Invalid JSON shape raises NextTicketsError and main exits 1
    def bad_run(_args: Sequence[str]) -> str:
        return json.dumps({"not": "a list"})

    assert main([], run=bad_run, repo_root=tmp_path) == 1
    assert "error:" in capsys.readouterr().err


def test_subprocess_run_success_and_errors() -> None:
    ok = subprocess.CompletedProcess(["echo", "hi"], 0, stdout="hi\n", stderr="")
    with patch("scripts.next_tickets.subprocess.run", return_value=ok):
        assert subprocess_run(["echo", "hi"]) == "hi\n"

    fail = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="not logged in\n")
    with (
        patch("scripts.next_tickets.subprocess.run", return_value=fail),
        pytest.raises(NextTicketsError, match="not logged in"),
    ):
        subprocess_run(["gh"])

    with (
        patch("scripts.next_tickets.subprocess.run", side_effect=FileNotFoundError),
        pytest.raises(NextTicketsError, match="command not found"),
    ):
        subprocess_run(["missing-bin"])
