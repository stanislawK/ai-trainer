"""Read-only OpenAI Codex usage through successful draft creation for repository tickets."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")
TITLE = re.compile(r"\(#([1-9]\d*)\)$")
PR = re.compile(r"https://github\.com/stanislawK/ai-trainer/pull/([1-9]\d*)")
EXEC = re.compile(r'\btools\.exec_command\(\s*\{\s*cmd\s*:\s*(?=")')
POLL = re.compile(r"\btools\.write_stdin\(\s*\{\s*session_id\s*:\s*(\d+)")
HEREDOC = re.compile(r"cat\s+>\s*[^\s]+\s+<<'([A-Za-z_][A-Za-z_0-9]*)'")
PUSH = re.compile(r"git push(?: [A-Za-z0-9._/-]+)* && ")
CHECKPOINT = re.compile(r"git rev-parse HEAD >> \.acceptance/([1-9]\d*)/state\.md && ")
WRAPPED = re.compile(r"""await eval\(load\(['"]\w+['"]\)\)\(`([^`]+)`,\s*'[^'\n]*'\)\s*;?\s*""")
VALUE_FLAGS = frozenset({"--base", "--head", "--title", "--body", "--body-file", "--repo"})


def shell_draft_ticket(command: str) -> int | None:
    """Recognize the delivery workflow's direct/final gh command, not text in a PR body."""
    if "gh pr create" not in command:
        return None
    lines = command.replace("\\\n", " ").strip().splitlines()
    if len(lines) > 1:
        heredoc = HEREDOC.fullmatch(lines[0].strip())
        if not heredoc or lines[-2] != heredoc[1] or heredoc[1] in lines[1:-2]:
            return None
    command = PUSH.sub("", lines[-1].strip(), count=1)
    checkpoint = CHECKPOINT.match(command) if PUSH.match(lines[-1].strip()) else None
    if checkpoint:
        command = command[checkpoint.end() :]
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    tokens = list(lexer)
    if tokens[:3] != ["gh", "pr", "create"]:
        return None
    ticket = draft_flags(tokens[3:])
    return None if checkpoint and int(checkpoint[1]) != ticket else ticket


def draft_flags(tokens: list[str]) -> int | None:
    flags: dict[str, str] = {}
    values = iter(tokens)
    for flag in values:
        if flag in flags:
            return None
        if flag == "--draft":
            flags[flag] = "true"
        elif flag in VALUE_FLAGS:
            value = next(values, None)
            if value is None or value.startswith("--") or value in {";", "&&", "|", "||"}:
                return None
            flags[flag] = value
        else:
            return None
    if "--draft" in flags and (match := TITLE.search(flags.get("--title", ""))):
        return int(match[1])
    return None


def shell_command(data: dict[str, Any]) -> str | None:
    if data.get("name") == "exec_command":
        arguments = json.loads(data["arguments"])
        return str(arguments["cmd"])
    text = data.get("input", "")
    matches = list(EXEC.finditer(text))
    if len(matches) == 1:
        command, _ = json.JSONDecoder().raw_decode(text[matches[0].end() :])
        if isinstance(command, str):
            return command
    return None


def command_result(output: object) -> dict[str, Any] | None:
    """Accept a single structured exec_command result from the correlated tool output."""
    blocks = output if isinstance(output, list) else [{"text": output}]
    results = []
    for block in blocks:
        try:
            result = json.loads(str(block["text"]))
        except KeyError, TypeError, ValueError:
            continue
        if isinstance(result, dict) and ("exit_code" in result or "session_id" in result):
            results.append(result)
    return results[0] if len(results) == 1 else None


@dataclass(frozen=True)
class Usage:
    stamp: datetime
    role: str
    model: str
    input: int
    cached: int
    output: int
    gap: str = "first"

    @property
    def fresh(self) -> int:
        return self.input - self.cached


@dataclass(frozen=True)
class Draft:
    ticket: int
    pr: int
    stamp: datetime


@dataclass
class Session:
    identifier: str
    parent: str | None
    cwd: Path
    start: datetime
    unknown_parent: bool = False
    incomplete: bool = False
    rows: list[Usage] = field(default_factory=list)
    tool_role: str = "unknown"
    tools: list[tuple[datetime, str, int]] = field(default_factory=list)
    drafts: list[Draft] = field(default_factory=list)
    unverified: list[Draft] = field(default_factory=list)
    revision: str | None = None


@dataclass
class DraftTracker:
    calls: dict[str, int] = field(default_factory=dict)
    processes: dict[str, int] = field(default_factory=dict)
    wrapped: dict[str, int] = field(default_factory=dict)

    def call(self, data: dict[str, Any]) -> None:
        if match := WRAPPED.fullmatch(data.get("input", "")):
            if issue := shell_draft_ticket(match[1]):
                self.calls[data["call_id"]] = issue
                self.wrapped[data["call_id"]] = issue
            return
        command = shell_command(data)
        if command is not None:
            ticket = shell_draft_ticket(command)
        elif process := POLL.search(data.get("input", "")):
            ticket = self.processes.pop(process[1], None)
        else:
            ticket = None
        if ticket is not None:
            self.calls[data["call_id"]] = ticket

    def candidate(self, data: dict[str, Any], stamp: datetime) -> Draft | None:
        """A missing exit status needs independent PR confirmation before attribution."""
        ticket = self.wrapped.pop(data["call_id"], None)
        blocks = data.get("output")
        if ticket and isinstance(blocks, list) and len(blocks) == 2:
            header, body = (block["text"] for block in blocks)
            if re.fullmatch(r"Script completed\nWall time [0-9.]+ seconds\nOutput:\n", header):
                prefix = body.strip().splitlines()[:-1]
                if not all(
                    line.startswith(("remote:", "To ", " * [new branch]", "branch "))
                    for line in prefix
                ):
                    return None
                urls = PR.findall(body)
                if len(urls) == 1 and PR.fullmatch(body.strip().splitlines()[-1]):
                    return Draft(ticket, int(urls[0]), stamp)
        return None

    def result(self, data: dict[str, Any], stamp: datetime) -> Draft | None:
        ticket = self.calls.pop(data["call_id"], None)
        if ticket is None or (result := command_result(data.get("output"))) is None:
            return None
        self.wrapped.pop(data["call_id"], None)
        output = str(result.get("output", ""))
        pr = PR.fullmatch(output.strip().splitlines()[-1]) if output.strip() else None
        if result.get("exit_code") == 0 and pr and len(PR.findall(output)) == 1:
            return Draft(ticket, int(pr[1]), stamp)
        if "exit_code" not in result and isinstance(process := result.get("session_id"), int):
            self.processes[str(process)] = ticket
        return None


@dataclass
class CounterReader:
    previous: tuple[int, ...] = (0, 0, 0)
    model: str = "unknown"
    effort: str = "unknown"

    prior: datetime | None = None
    interrupted: bool = False

    def bucket(self, stamp: datetime, reset: bool) -> str:
        prior, self.prior = self.prior, stamp
        interrupted, self.interrupted = self.interrupted, False
        if interrupted or reset:
            return "unknown"
        if prior is None:
            return "first"
        seconds = (stamp - prior).total_seconds()
        if seconds < 0:
            return "unknown"
        if seconds < 900:
            return "<15m"
        return "15-60m" if seconds <= 3600 else ">60m"

    def context(self, data: dict[str, Any]) -> None:
        name = data.get("model", "")
        self.model = name if re.fullmatch(r"[a-zA-Z0-9._-]{1,60}", name) else "unknown"
        effort = data.get("effort")
        self.effort = (
            effort if effort in ("none", "minimal", "low", "medium", "high", "xhigh") else "unknown"
        )

    def usage(
        self,
        data: dict[str, Any],
        stamp: datetime,
        role: str,
        gaps: Counter[str],
        *,
        inherited: bool = False,
    ) -> Usage | None:
        info = data.get("info")
        if not info:
            return None
        total = tuple(int(info["total_token_usage"][k]) for k in FIELDS)
        if total == self.previous:
            return None
        delta = tuple(n - old for n, old in zip(total, self.previous, strict=True))
        self.previous = total
        last = tuple(int(info["last_token_usage"][k]) for k in FIELDS)
        if delta != last:
            gaps["counter gaps/resets (last only)"] += 1
        if min(last) < 0 or last[1] > last[0]:
            raise ValueError("invalid token count")
        return Usage(
            stamp,
            "auto-review" if self.model == "codex-auto-review" else role,
            f"{self.model} / effort {self.effort}",
            last[0],
            last[1],
            last[2],
            gap="unknown" if inherited else self.bucket(stamp, delta != last),
        )


def timestamp(row: dict[str, Any]) -> datetime:
    stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("missing timestamp timezone")
    return stamp


def parent_id(data: dict[str, Any]) -> str | None:
    parent = data.get("parent_thread_id")
    if (
        not parent
        and isinstance(source := data.get("source"), dict)
        and isinstance(subagent := source.get("subagent"), dict)
        and isinstance(spawn := subagent.get("thread_spawn"), dict)
    ):
        parent = spawn.get("parent_thread_id")
    return str(parent) if parent else None


def result_size(output: object) -> int:
    if isinstance(output, str):
        return len(output)
    if not isinstance(output, list):
        return 0
    return sum(
        len(part["text"])
        for part in output
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    )


def observe_response(
    *,
    data: dict[str, Any],
    stamp: datetime,
    cutoff: datetime,
    session: Session,
    reader: CounterReader,
    tracker: DraftTracker,
) -> None:
    if stamp >= max(cutoff, session.start) and data.get("type") in (
        "function_call_output",
        "custom_tool_call_output",
    ):
        size = result_size(data.get("output"))
        category = (
            "auto-review"
            if reader.model == "codex-auto-review"
            else session.tool_role
            if session.parent
            else "main"
        )
        session.tools.append((stamp, category, size))
    if session.parent:
        return
    response_kind = data.get("type")
    if response_kind in ("function_call", "custom_tool_call"):
        tracker.call(data)
    elif response_kind in ("function_call_output", "custom_tool_call_output"):
        if draft := tracker.result(data, stamp):
            session.drafts.append(draft)
        elif candidate := tracker.candidate(data, stamp):
            session.unverified.append(candidate)


def read_events(
    stream: Iterable[str], session: Session, cutoff: datetime, gaps: Counter[str]
) -> None:
    tracker = DraftTracker()
    reader = CounterReader()
    previous_gaps = gaps.total()
    role = "child" if session.parent else "main"
    for line in stream:
        try:
            row = json.loads(line)
            data = row["payload"]
            stamp = timestamp(row)
            kind = row["type"]
            if kind == "turn_context":
                reader.context(data)
            elif kind == "event_msg" and data.get("type") == "token_count":
                usage = reader.usage(data, stamp, role, gaps, inherited=stamp < session.start)
                if usage and stamp >= max(cutoff, session.start):
                    session.rows.append(usage)
            elif kind == "response_item":
                observe_response(
                    data=data,
                    stamp=stamp,
                    cutoff=cutoff,
                    session=session,
                    reader=reader,
                    tracker=tracker,
                )
        except KeyError, TypeError, ValueError, AttributeError, OverflowError:
            reader.interrupted = True
            gaps["invalid records"] += 1
    session.incomplete = gaps.total() != previous_gaps


def read_metadata(path: Path, gaps: Counter[str]) -> Session | None:
    with path.open(encoding="utf-8", errors="replace") as stream:
        first = json.loads(next(stream))
    if first["type"] != "session_meta":
        raise ValueError("missing session metadata")
    meta = first["payload"]
    if meta.get("model_provider") != "openai":
        gaps["excluded other or unknown provider files"] += 1
        return None
    parent = parent_id(meta)
    source = meta.get("source")
    role = meta.get("agent_role")
    revision = (meta.get("git") or {}).get("commit_hash")
    if revision is not None and not isinstance(revision, str):
        gaps["invalid commit metadata"] += 1
        revision = None
    return Session(
        meta["id"],
        parent,
        Path(meta["cwd"]).resolve(),
        timestamp(first),
        revision=revision,
        tool_role=role
        if role in ("worker", "builder", "code-reviewer", "ac-skeptic", "plan-critic")
        else "unknown",
        unknown_parent=parent is None and isinstance(source, dict) and "subagent" in source,
    )


def root_of(session: Session, sessions: dict[str, Session]) -> Session | None:
    seen = {session.identifier}
    while session.parent:
        parent = sessions.get(session.parent)
        if parent is None or parent.identifier in seen:
            return None
        seen.add(parent.identifier)
        session = parent
    return None if session.unknown_parent else session


def in_workspace(path: Path, roots: list[Path]) -> bool:
    return not roots or any(path == root or root in path.parents for root in roots)


GuardIndex = dict[tuple[str, str], list[tuple[Path, Session]]]


def audit(
    paths: Iterable[Path],
    roots: list[Path],
    cutoff: datetime,
    *,
    guard_index: GuardIndex | None = None,
) -> tuple[dict[str, Session], Counter[str]]:
    gaps: Counter[str] = Counter()
    sessions: dict[str, Session] = {}
    files: dict[str, Path] = {}
    for path in paths:
        try:
            if path.is_symlink() or path.stat().st_mtime < cutoff.timestamp():
                continue
            session = read_metadata(path, gaps)
            if session is None:
                continue
            if session.identifier in sessions:
                gaps["duplicate files"] += 1
                continue
            sessions[session.identifier] = session
            files[session.identifier] = path
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            StopIteration,
            OverflowError,
        ):
            gaps["unreadable or invalid session files"] += 1
    scoped = read_scoped_events(sessions, files, roots, cutoff, gaps)
    if guard_index is not None:
        for key, candidate in sessions.items():
            if candidate.revision and root_of(candidate, sessions) is candidate:
                guard_index.setdefault((str(candidate.cwd), candidate.revision), []).append(
                    (files[key], candidate)
                )
    return scoped, gaps


def read_scoped_events(
    sessions: dict[str, Session],
    files: dict[str, Path],
    roots: list[Path],
    cutoff: datetime,
    gaps: Counter[str],
) -> dict[str, Session]:
    scoped = {}
    for identifier, session in sessions.items():
        root = root_of(session, sessions)
        if root is None:
            if in_workspace(session.cwd, roots):
                gaps["unlinked child sessions (excluded)"] += 1
            continue
        if not in_workspace(root.cwd, roots):
            continue
        try:
            with files[identifier].open(encoding="utf-8", errors="replace") as stream:
                next(stream)
                read_events(stream, session, cutoff, gaps)
        except OSError, StopIteration:
            gaps["unreadable or invalid session files"] += 1
            session.incomplete = True
        scoped[identifier] = session
    return scoped


@dataclass(frozen=True)
class Totals:
    requests: int
    input: int
    cached: int
    fresh: int
    output: int
    approval_fresh: int

    @classmethod
    def from_rows(cls, rows: list[Usage]) -> Totals:
        return cls(
            len(rows),
            sum(row.input for row in rows),
            sum(row.cached for row in rows),
            sum(row.fresh for row in rows),
            sum(row.output for row in rows),
            sum(row.fresh for row in rows if row.role == "auto-review"),
        )

    @property
    def approval_share(self) -> float:
        return self.approval_fresh / max(self.fresh, 1)


def report_groups(rows: list[Usage]) -> None:
    groups: dict[str, list[Usage]] = defaultdict(list)
    for row in rows:
        groups[f"{row.role} / {row.model}"].append(row)
    print("| Role / model / effort | Requests* | Input | Cached | Fresh | Output |")
    print("|---|---:|---:|---:|---:|---:|")
    for label, values in sorted(groups.items()):
        totals = Totals.from_rows(values)
        print(
            f"| {label} | {totals.requests:,} | {totals.input:,} | {totals.cached:,} | "
            f"{totals.fresh:,} | {totals.output:,} |"
        )


def report_window(sessions: dict[str, Session]) -> None:
    rows = [row for session in sessions.values() for row in session.rows]
    totals = Totals.from_rows(rows)
    approvals = [row for row in rows if row.role == "auto-review"]
    print(f"## OpenAI Codex · {sum(bool(s.rows) for s in sessions.values())} sessions with usage")
    print(
        f"- {totals.requests:,} requests* · {totals.input:,} input · {totals.cached:,} cached · "
        f"{totals.fresh:,} fresh · {totals.output:,} output"
    )
    print(
        f"- Automatic approvals · {len(approvals):,} requests* · {totals.approval_fresh:,} fresh "
        f"({totals.approval_share:.1%} of fresh input) · "
        f"{sum(row.output for row in approvals):,} output"
    )
    report_groups(rows)


@dataclass
class TicketRun:
    draft: Draft
    elapsed: int
    rows: list[Usage]
    delegated: int
    incomplete: bool
    tools: list[tuple[str, int]]


def ticket_runs(sessions: dict[str, Session], cutoff: datetime) -> tuple[list[TicketRun], int]:
    trees: dict[str, list[Session]] = defaultdict(list)
    for session in sessions.values():
        root = root_of(session, sessions)
        if root:
            trees[root.identifier].append(session)
    runs = []
    unmatched = 0
    for identifier, tree in trees.items():
        root = sessions[identifier]
        if len({(draft.ticket, draft.pr) for draft in root.drafts}) != 1 or root.start < cutoff:
            unmatched += 1
            continue
        draft = min(root.drafts, key=lambda item: item.stamp)
        rows = [row for s in tree for row in s.rows if root.start <= row.stamp <= draft.stamp]
        if not rows:
            unmatched += 1
            continue
        delegated = sum(
            any(row.role == "child" and root.start <= row.stamp <= draft.stamp for row in s.rows)
            for s in tree
        )
        runs.append(
            TicketRun(
                draft,
                int((draft.stamp - root.start).total_seconds()),
                rows,
                delegated,
                any(s.incomplete for s in tree),
                [
                    (role, size)
                    for s in tree
                    for stamp, role, size in s.tools
                    if root.start <= stamp <= draft.stamp
                ],
            )
        )
    return runs, unmatched


def peaks(rows: list[Usage]) -> tuple[int, int, int]:
    """Independent maxima over (end - 5h, end]."""
    ordered = sorted(rows, key=lambda row: row.stamp)
    left = fresh = output = peak_input = peak_output = updates = 0
    for right, row in enumerate(ordered):
        fresh += row.fresh
        output += row.output
        while row.stamp - ordered[left].stamp >= timedelta(hours=5):
            fresh -= ordered[left].fresh
            output -= ordered[left].output
            left += 1
        peak_input = max(peak_input, fresh)
        peak_output = max(peak_output, output)
        updates = max(updates, right - left + 1)
    return peak_input, peak_output, updates


def report_diagnostics(run: TicketRun, index: int) -> None:
    fresh, output, updates = peaks(run.rows)
    print(
        f"Run {index} · rolling five-hour measurement window maxima: "
        f"fresh={fresh:,} output={output:,} updates={updates:,}"
    )
    reviews = Totals.from_rows([row for row in run.rows if row.role == "auto-review"])
    print(
        f"- automatic reviews updates={reviews.requests:,} fresh={reviews.fresh:,} "
        f"share={Totals.from_rows(run.rows).approval_share:.1%} "
        f"reuse={reviews.cached / max(1, reviews.input):.1%} "
        f"fresh/update={reviews.fresh / max(1, reviews.requests):,.1f}"
    )
    reloads = [row for row in run.rows if row.gap == ">60m" and row.fresh > 30000]
    if reloads:
        print(
            f"- Long pause · {len(reloads)} large reloads, {sum(r.fresh for r in reloads):,} fresh"
        )
    if Totals.from_rows(run.rows).approval_share >= 0.25:
        print("- Approval overhead · check repeated reads and sandbox retries")
    groups: dict[str, list[Usage]] = defaultdict(list)
    for row in run.rows:
        if row.cached == 0 and row.input > 30000:
            groups[f"{row.role} / {row.model}"].append(row)
    large = [row for values in groups.values() for row in values]
    print(f"- zero-cache >30k updates/fresh={len(large)}/{sum(row.fresh for row in large):,}")
    for label, values in sorted(groups.items()):
        buckets: dict[str, list[int]] = defaultdict(list)
        for row in values:
            buckets[row.gap].append(row.fresh)
        print(
            f"  - {label} "
            + " ".join(
                f"{key}={len(items)}/{sum(items):,}" for key, items in sorted(buckets.items())
            )
        )
    tools: dict[str, list[int]] = defaultdict(list)
    for role, size in run.tools:
        tools[role].append(size)
    for role, sizes in sorted(tools.items()):
        big = [size for size in sizes if size > 10000]
        print(f"- {role} results={len(sizes)} chars={sum(sizes):,} large={len(big)}/{sum(big):,}")


def report_tickets(
    sessions: dict[str, Session], cutoff: datetime, ticket: int | None, *, diagnostics: bool = False
) -> None:
    runs, unmatched = ticket_runs(sessions, cutoff)
    groups: dict[tuple[int, int], list[TicketRun]] = defaultdict(list)
    for run in runs:
        if ticket is None or run.draft.ticket == ticket:
            groups[(run.draft.ticket, run.draft.pr)].append(run)
    print("\n## Ticket delivery · session start through first successful draft creation")
    print(f"- {unmatched} root sessions without unambiguous in-window draft evidence or usage.")
    print(
        "- Observed records only. Scan caveats may affect any ticket; "
        "known linked gaps are marked partial."
    )
    if not groups:
        print("No attributable completed tickets.")
        return
    print(
        "| Ticket | PR | Runs | Requests* | Input | Cached | Fresh | Output | "
        "Delegated† | Approval fresh | Approval share | Coverage |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for (number, pr), deliveries in sorted(groups.items()):
        rows = [row for run in deliveries for row in run.rows]
        totals = Totals.from_rows(rows)
        delegated = sum(run.delegated for run in deliveries)
        coverage = "partial" if any(run.incomplete for run in deliveries) else "observed"
        print(
            f"| #{number} | #{pr} | {len(deliveries)} | {totals.requests:,} | {totals.input:,} | "
            f"{totals.cached:,} | {totals.fresh:,} | {totals.output:,} | {delegated} | "
            f"{totals.approval_fresh:,} | {totals.approval_share:.1%} | {coverage} |"
        )
    for (number, pr), deliveries in sorted(groups.items()):
        elapsed = ", ".join(f"{run.elapsed // 60}m {run.elapsed % 60}s" for run in deliveries)
        print(f"\n### #{number} / PR #{pr} · elapsed {elapsed}")
        report_groups([row for run in deliveries for row in run.rows])
        if diagnostics:
            for index, run in enumerate(deliveries, 1):
                report_diagnostics(run, index)


def matches_guard(path: Path, evidence: dict[str, Any]) -> bool:
    """Only join standalone runs whose recorded tool events match the private evidence."""
    with path.open(encoding="utf-8") as stream:
        events = [
            r
            for line in stream
            if (r := json.loads(line))["type"] == "response_item"
            and r["payload"]["type"]
            in (
                "custom_tool_call",
                "custom_tool_call_output",
                "function_call",
                "function_call_output",
            )
        ]
    return len(events) == 4 and events == evidence["tool_events"]


def link_guards(root: Session, index: GuardIndex, revision: str, ticket: int) -> None:
    seen = {root.identifier}
    for name in ("clean", "linked"):
        try:
            proof = json.loads((Path(".acceptance") / str(ticket) / f"{name}.json").read_text())
            if proof["trusted"] is not True or proof["revision"] != revision:
                raise ValueError
            candidates = index.get((proof["checkout"], revision), [])
            (pair,) = [
                (path, session) for path, session in candidates if matches_guard(path, proof)
            ]
            path, guard = pair
            if guard.identifier in seen:
                raise ValueError
            seen.add(guard.identifier)
            if not guard.rows:
                with path.open(encoding="utf-8") as stream:
                    read_events(stream, guard, guard.start, Counter())
            root.rows.extend(
                row if row.role == "auto-review" else replace(row, role="guard")
                for row in guard.rows
            )
            root.incomplete |= guard.incomplete
        except OSError, ValueError, TypeError, KeyError:
            root.incomplete = True
            print(f"- {name} guard evidence missing or ambiguous (excluded)")


def verified_delivery(
    sessions: dict[str, Session], index: GuardIndex, args: argparse.Namespace
) -> None:
    matches = [
        (s, d)
        for s in sessions.values()
        for d in s.drafts + s.unverified
        if (d.ticket, d.pr) == (args.ticket, args.verified_pr)
    ]
    if len(matches) != 1:
        print("- Verified draft missing or ambiguous (no extra attribution)")
        return
    root, draft = matches[0]
    if draft in root.unverified:
        root.drafts.append(draft)
        root.incomplete = True
        print("- Externally confirmed draft · wrapper exit status unavailable")
    if args.guard_revision:
        link_guards(root, index, args.guard_revision, args.ticket)


def workspace_roots() -> list[Path]:
    output = subprocess.check_output(
        ["git", "worktree", "list", "--porcelain", "-z"], stderr=subprocess.DEVNULL
    )
    return [
        Path(os.fsdecode(value[9:])).resolve()
        for value in output.split(b"\0")
        if value.startswith(b"worktree ")
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--ticket", type=int, help="Show delivery details for one issue")
    parser.add_argument(
        "--diagnostics", action="store_true", help="Include aggregate ticket diagnostics"
    )
    parser.add_argument(
        "--verified-pr",
        type=int,
        help="Independently confirmed successful draft number for --ticket",
    )
    parser.add_argument(
        "--guard-revision", help="Full candidate commit for local clean and linked evidence"
    )
    args = parser.parse_args()
    if (args.verified_pr is not None and (not args.ticket or args.verified_pr < 1)) or (
        args.guard_revision is not None
        and (not args.verified_pr or not re.fullmatch("[0-9a-f]{40}", args.guard_revision))
    ):
        parser.error("use --ticket and --verified-pr with an optional full --guard-revision")
    if not 1 <= args.days <= 3650 or (args.ticket is not None and args.ticket < 1):
        parser.error("choose 1-3650 days and a positive ticket number")
    try:
        roots = workspace_roots()
        if not roots:
            raise ValueError("no Git worktrees")
    except OSError, ValueError, subprocess.CalledProcessError:
        parser.error("run from the target Git checkout")
    codex_root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    cutoff = datetime.now(UTC) - timedelta(days=args.days)
    files = (
        path
        for folder in ("sessions", "archived_sessions")
        for path in (codex_root / folder).rglob("*.jsonl")
    )
    index: GuardIndex = {}
    sessions, gaps = audit(files, roots, cutoff, guard_index=index if args.guard_revision else None)
    report_window(sessions)
    if args.verified_pr:
        verified_delivery(sessions, index, args)
    report_tickets(sessions, cutoff, args.ticket, diagnostics=args.diagnostics)
    if gaps:
        print(
            "\nScan caveats · " + ", ".join(f"{key} {value}" for key, value in sorted(gaps.items()))
        )
    print(
        "\n*Distinct usage updates as a request proxy. Cached is part of input; "
        "reasoning is included in output."
    )
    print(
        "†Delegated sessions with observed non-approval usage. "
        "Automatic approvals are reported separately."
    )
    print(
        "Local records only; missing history, unknown parent links, "
        "or removed worktrees can reduce coverage."
    )


if __name__ == "__main__":
    main()
