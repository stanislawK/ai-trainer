"""List ready, parallel-safe GitHub tickets for `/apply-ticket` step 13 (ADR-0035).

Run with `uv run python -m scripts.next_tickets` (or `make next-tickets`).

Fetches all open issues in one `gh issue list` call, applies ADR-0035's readiness
and parallel-safety rules locally (blockers, Proposed ADRs, overlapping `Touches`
modules, concurrent migrations, concurrent ADR/PRD numbers), ranks unblocking
and smallest tickets first, and prints a concise Markdown summary.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_REPO_ROOT = Path(__file__).resolve().parent.parent

_BLOCKED_BY_RE = re.compile(r"^\*\*Blocked by:\*\*\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_TOUCHES_RE = re.compile(r"^\*\*Touches:\*\*\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_AGENT_RE = re.compile(r"^\*\*Agent:\*\*\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_ISSUE_REF_RE = re.compile(r"#(\d+)")
_ADR_REF_RE = re.compile(r"\bADR[- ]?(\d{4})\b", re.IGNORECASE)
_ADR_PATH_RE = re.compile(r"docs/adr/(\d{4})-[^\s`)\],]+")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_PROPOSED_ADR_ROW_RE = re.compile(r"^\|\s*(\d{4})\s*\|[^|]+\|\s*Proposed\b", re.MULTILINE)

_SIZE_ORDER = {"size:S": 0, "size:M": 1, "size:L": 2}
_IN_FLIGHT_LABELS = frozenset({"status:in-progress", "status:in-review"})
_GENERIC_DIRS = frozenset({"src", "src/ai_trainer", "tests", "docs", "scripts"})


class NextTicketsError(Exception):
    """Error raised when GitHub data cannot be loaded."""


class Run(Protocol):
    def __call__(self, args: Sequence[str], /) -> str: ...


@dataclass(frozen=True)
class Ticket:
    number: int
    title: str
    labels: frozenset[str]
    blocked_by_issues: tuple[int, ...]
    non_issue_blockers: tuple[str, ...]
    touches: frozenset[str]
    adds_migration: bool
    takes_doc_number: bool
    agent_reason: str

    @property
    def model_label(self) -> str:
        for label in sorted(self.labels):
            if label.startswith("model:"):
                return label
        return "model:unspecified"

    @property
    def risk_label(self) -> str:
        for label in sorted(self.labels):
            if label.startswith("risk:"):
                return label
        return "risk:unspecified"

    @property
    def size_label(self) -> str:
        for label in sorted(self.labels):
            if label.startswith("size:"):
                return label
        return "size:?"

    @property
    def size_rank(self) -> int:
        return _SIZE_ORDER.get(self.size_label, 9)


@dataclass(frozen=True)
class CandidateResult:
    ticket: Ticket
    unblocks: int
    blockers: tuple[str, ...]
    conflicts: tuple[str, ...]

    @property
    def is_ready(self) -> bool:
        return not self.blockers

    @property
    def is_parallel_safe(self) -> bool:
        return self.is_ready and not self.conflicts


def subprocess_run(args: Sequence[str]) -> str:
    """Run a command and return its stdout, raising NextTicketsError on failure."""
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise NextTicketsError(f"{args[0]}: command not found") from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise NextTicketsError(f"`{' '.join(args)}` failed: {detail}")
    return done.stdout


def load_proposed_adrs(repo_root: Path = _REPO_ROOT) -> frozenset[str]:
    """Return 4-digit ADR numbers marked `Proposed` in `docs/adr/README.md`."""
    index_path = repo_root / "docs" / "adr" / "README.md"
    if not index_path.is_file():
        return frozenset()
    text = index_path.read_text(encoding="utf-8")
    return frozenset(_PROPOSED_ADR_ROW_RE.findall(text))


def _extract_field(pattern: re.Pattern[str], body: str) -> str:
    match = pattern.search(body)
    return match.group(1).strip() if match else ""


def _parse_blockers(
    body: str, proposed_adrs: frozenset[str]
) -> tuple[tuple[int, ...], tuple[str, ...]]:
    raw = _extract_field(_BLOCKED_BY_RE, body)
    issue_nums = tuple(dict.fromkeys(int(num) for num in _ISSUE_REF_RE.findall(raw)))
    non_issues: list[str] = []
    if raw:
        remainder = _ISSUE_REF_RE.sub("", raw)
        cleaned = re.sub(r"[\s,;]+", " ", remainder).strip(" ,;—-")
        if cleaned and cleaned.lower() not in {"none", "n/a", "nothing"}:
            non_issues.append(cleaned)
    referenced_adrs = set(_ADR_REF_RE.findall(body)) | set(_ADR_PATH_RE.findall(body))
    for adr_num in sorted(referenced_adrs & proposed_adrs):
        marker = f"ADR-{adr_num} still Proposed"
        if not any(adr_num in item for item in non_issues):
            non_issues.append(marker)
    return issue_nums, tuple(non_issues)


def _normalize_path(raw: str) -> str:
    cleaned = raw.strip().strip("`'\"").rstrip("/")
    return cleaned.removeprefix("./")


def _parse_touches(body: str, labels: frozenset[str]) -> tuple[frozenset[str], bool, bool]:
    raw = _extract_field(_TOUCHES_RE, body)
    lower = raw.lower()
    adds_migration = "migration" in lower
    takes_doc_number = "area:docs" in labels and (
        "docs/adr" in lower or "docs/prd" in lower or "new adr" in lower or "new prd" in lower
    )
    if not raw:
        return frozenset(), adds_migration, takes_doc_number

    modules_part = re.split(r";\s*hotspots\s*:", raw, maxsplit=1, flags=re.IGNORECASE)[0]
    backticked = _BACKTICK_RE.findall(modules_part)
    tokens = backticked if backticked else [part for part in modules_part.split(",")]
    paths: set[str] = set()
    for token in tokens:
        cleaned = _normalize_path(re.sub(r"\([^)]*\)", "", token))
        if cleaned and ("/" in cleaned or "." in cleaned) and cleaned.lower() != "none":
            paths.add(cleaned)
    return frozenset(paths), adds_migration, takes_doc_number


def _parse_agent_reason(body: str) -> str:
    raw = _extract_field(_AGENT_RE, body)
    if not raw:
        return ""
    for sep in (" — ", " - ", " -- "):
        if sep in raw:
            return raw.split(sep, 1)[1].strip()
    return ""


def parse_ticket(item: Mapping[str, object], proposed_adrs: frozenset[str] = frozenset()) -> Ticket:
    """Parse one `gh issue list --json number,title,labels,body` entry."""
    number_val = item.get("number")
    number = number_val if isinstance(number_val, int) else int(str(number_val))
    title = str(item.get("title", "")).strip()
    body = str(item.get("body", "") or "")
    raw_labels = item.get("labels", [])
    label_names: set[str] = set()
    if isinstance(raw_labels, list):
        for entry in raw_labels:
            if isinstance(entry, Mapping) and "name" in entry:
                label_names.add(str(entry["name"]))
            elif isinstance(entry, str):
                label_names.add(entry)
    labels = frozenset(label_names)
    blocked_issues, non_issue_blockers = _parse_blockers(body, proposed_adrs)
    touches, adds_migration, takes_doc_number = _parse_touches(body, labels)
    return Ticket(
        number=number,
        title=title,
        labels=labels,
        blocked_by_issues=blocked_issues,
        non_issue_blockers=non_issue_blockers,
        touches=touches,
        adds_migration=adds_migration,
        takes_doc_number=takes_doc_number,
        agent_reason=_parse_agent_reason(body),
    )


def _paths_overlap(path_a: str, path_b: str) -> bool:
    if path_a == path_b:
        return True
    if path_a not in _GENERIC_DIRS and path_b.startswith(f"{path_a}/"):
        return True
    return path_b not in _GENERIC_DIRS and path_a.startswith(f"{path_b}/")


def _conflict_reasons(candidate: Ticket, in_flight: Ticket) -> list[str]:
    reasons: list[str] = []
    shared = sorted(a for a in candidate.touches for b in in_flight.touches if _paths_overlap(a, b))
    if shared:
        reasons.append(f"overlaps #{in_flight.number} ({', '.join(dict.fromkeys(shared))})")
    if candidate.adds_migration and in_flight.adds_migration:
        reasons.append(f"migration conflict with #{in_flight.number}")
    if candidate.takes_doc_number and in_flight.takes_doc_number:
        reasons.append(f"ADR/PRD numbering conflict with #{in_flight.number}")
    return reasons


def evaluate_tickets(
    tickets: Sequence[Ticket],
    *,
    extra_in_flight: frozenset[int] = frozenset(),
) -> tuple[list[Ticket], list[CandidateResult]]:
    """Classify open tickets into in-flight and ranked candidate evaluations."""
    open_numbers = {ticket.number for ticket in tickets}
    in_flight = [
        ticket
        for ticket in tickets
        if (ticket.labels & _IN_FLIGHT_LABELS) or ticket.number in extra_in_flight
    ]
    in_flight_ids = {ticket.number for ticket in in_flight}
    todos = [
        ticket
        for ticket in tickets
        if "status:todo" in ticket.labels and ticket.number not in in_flight_ids
    ]

    unblocks_map: dict[int, int] = {}
    for todo in todos:
        for blocker in todo.blocked_by_issues:
            unblocks_map[blocker] = unblocks_map.get(blocker, 0) + 1

    results: list[CandidateResult] = []
    for candidate in todos:
        open_blockers = [f"#{num}" for num in candidate.blocked_by_issues if num in open_numbers]
        blockers = tuple(open_blockers) + candidate.non_issue_blockers
        conflicts: list[str] = []
        if not blockers:
            for active in in_flight:
                conflicts.extend(_conflict_reasons(candidate, active))
        results.append(
            CandidateResult(
                ticket=candidate,
                unblocks=unblocks_map.get(candidate.number, 0),
                blockers=blockers,
                conflicts=tuple(conflicts),
            )
        )

    results.sort(key=lambda r: (-r.unblocks, r.ticket.size_rank, r.ticket.number))
    return in_flight, results


def _format_ready_line(result: CandidateResult) -> str:
    ticket = result.ticket
    parts = [f"{ticket.model_label}", f"{ticket.risk_label}", f"{ticket.size_label}"]
    if result.unblocks:
        noun = "ticket" if result.unblocks == 1 else "tickets"
        parts.append(f"unblocks {result.unblocks} {noun}")
    meta = ", ".join(parts)
    reason = f" — {ticket.agent_reason}" if ticket.agent_reason else ""
    return (
        f"- **#{ticket.number}** {ticket.title} (`{meta}`){reason} "
        f"→ `/apply-ticket {ticket.number}`"
    )


def format_report(
    in_flight: Sequence[Ticket],
    results: Sequence[CandidateResult],
) -> str:
    """Format the ready, parallel-safe tickets (or blockers when none are ready)."""
    ready = [r for r in results if r.is_parallel_safe]
    lines: list[str] = []
    if in_flight:
        active_list = ", ".join(f"#{t.number}" for t in sorted(in_flight, key=lambda t: t.number))
        lines.append(f"In flight: {active_list}")

    if ready:
        lines.append("Ready, parallel-safe tickets:")
        lines.extend(_format_ready_line(r) for r in ready)
        return "\n".join(lines)

    lines.append("No ready, parallel-safe tickets right now.")
    blocked = [r for r in results if not r.is_ready]
    conflicting = [r for r in results if r.is_ready and not r.is_parallel_safe]
    for r in conflicting:
        detail = "; ".join(r.conflicts)
        lines.append(f"- **#{r.ticket.number}** {r.ticket.title} — conflicts: {detail}")
    for r in blocked:
        detail = ", ".join(r.blockers)
        lines.append(f"- **#{r.ticket.number}** {r.ticket.title} — blocked by: {detail}")
    return "\n".join(lines)


def fetch_open_tickets(
    run: Run = subprocess_run,
    *,
    repo_root: Path = _REPO_ROOT,
) -> list[Ticket]:
    """Fetch all open issues via `gh` in one call and parse them."""
    raw = run(
        [
            "gh",
            "issue",
            "list",
            "--state",
            "open",
            "--limit",
            "500",
            "--json",
            "number,title,labels,body",
        ]
    )
    data = json.loads(raw)
    if not isinstance(data, list):
        raise NextTicketsError("Unexpected `gh issue list` output (expected JSON list)")
    proposed_adrs = load_proposed_adrs(repo_root)
    return [parse_ticket(item, proposed_adrs) for item in data if isinstance(item, Mapping)]


def main(
    argv: Sequence[str] | None = None,
    *,
    run: Run = subprocess_run,
    repo_root: Path = _REPO_ROOT,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in-flight",
        type=int,
        action="append",
        default=[],
        help="Additional issue number to treat as in flight (repeatable).",
    )
    args = parser.parse_args(argv)
    try:
        tickets = fetch_open_tickets(run=run, repo_root=repo_root)
    except NextTicketsError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    in_flight, results = evaluate_tickets(tickets, extra_in_flight=frozenset(args.in_flight))
    print(format_report(in_flight, results))
    return 0


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via direct script execution, not import
