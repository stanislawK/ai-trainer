"""Three-tier path classifier and PR-body declaration checker for harness maintenance.

Run from the checkout root (or pipe from `git show "$BASE:scripts/harness_maintenance.py"`).
Returns `lightweight`, `hybrid`, or `full` — highest applicable tier wins. Unknown paths,
symlinks (except the generated worktree design archive link), executable bits, mode
changes, and empty scope always escalate to `full`.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

TIERS = ("lightweight", "hybrid", "full")
TIER_RANK = {name: index for index, name in enumerate(TIERS)}
PROVIDERS = ("codex", "antigravity", "claude")

_SHARED_LIGHTWEIGHT = (
    r"\.agents/skills/(?:README\.md|"
    r"(?!apply-ticket/)[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9_-]+\.md)|"
    r"apply-ticket/references/area-branches\.md)"
    r"|\.agents/rules/(?:README\.md|[a-z0-9_-]+\.md)"
    r"|tests/ops/test_agent_harness\.py"
)

_PAIRED_CLAUDE_LIGHTWEIGHT = (
    r"\.claude/skills/(?:README\.md|"
    r"(?!apply-ticket/)[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9_-]+\.md)|"
    r"apply-ticket/references/area-branches\.md)"
    r"|\.claude/rules/(?:README\.md|[a-z0-9_-]+\.md)"
)

_SKILL_OR_RULE_RE = re.compile(
    r"(?:\.(?:agents|claude)/skills/(?:README\.md|"
    r"(?!apply-ticket/)[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9_-]+\.md))"
    r"|\.(?:agents|claude)/rules/(?:README\.md|[a-z0-9_-]+\.md))"
)

_PAIRED_DOCS = frozenset({"docs/COMMANDS.md", "docs/design/README.md"})

_LIGHTWEIGHT: dict[str, re.Pattern[str]] = {
    "codex": re.compile(rf"(?:{_SHARED_LIGHTWEIGHT}|\.codex/agents/design-critic\.toml)"),
    "antigravity": re.compile(
        rf"(?:{_SHARED_LIGHTWEIGHT}|{_PAIRED_CLAUDE_LIGHTWEIGHT}"
        r"|\.agents/plugins/ai-trainer-agents/agents/design-critic\.md)"
    ),
    "claude": re.compile(rf"(?:{_SHARED_LIGHTWEIGHT}|{_PAIRED_CLAUDE_LIGHTWEIGHT})"),
}

_HYBRID_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:AGENTS\.md|CLAUDE\.md|\.claude/RULES\.md)"),
        "Root instruction file requires independent review.",
    ),
    (
        re.compile(
            r"(?:\.agents/skills/apply-ticket/(?:SKILL\.md|references/(?:codex|harness)-maintenance\.md)"
            r"|\.claude/skills/apply-ticket/(?:SKILL\.md|references/harness-maintenance\.md))"
        ),
        "Delivery dispatcher or maintenance procedure requires independent review.",
    ),
    (
        re.compile(r"docs/adr/README\.md"),
        "ADR index requires independent review.",
    ),
    (
        re.compile(
            r"(?:scripts/(?:codex|harness)_maintenance\.py"
            r"|tests/ops/test_(?:codex|harness)_maintenance\.py)"
        ),
        "Harness maintenance checker or its test requires independent review.",
    ),
)

_FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
_HEADER_RE = re.compile(r"^(Harness-Provider|Harness-Delivery):\s*(\S+)\s*$")
_ANY_HEADER_RE = re.compile(r"^(Harness-Provider|Harness-Delivery):")


def classify_path(
    path: str, *, provider: str, paired_with_skill_or_rule: bool = False
) -> tuple[str, str]:
    """Return (tier, reason) for a single repository-relative path."""
    if provider not in _LIGHTWEIGHT:
        raise ValueError(f"unsupported provider: {provider!r}")
    if _LIGHTWEIGHT[provider].fullmatch(path) is not None:
        return "lightweight", "Low-risk harness skill, rule, lookup doc, or harness test."
    if path in _PAIRED_DOCS:
        if paired_with_skill_or_rule:
            return "lightweight", "Reference doc paired with a skill or rule update."
        return "hybrid", "Standalone reference doc requires independent review."
    for pattern, reason in _HYBRID_RULES:
        if pattern.fullmatch(path) is not None:
            return "hybrid", reason
    return "full", f"Path outside lightweight/hybrid allowlists requires full delivery: {path}"


def classify_paths(paths: set[str], *, provider: str) -> tuple[str, list[tuple[str, str]], str]:
    """Classify a set of paths and return (highest_tier, [(tier, path), ...], reason)."""
    if not paths:
        raise ValueError("empty scope")
    has_skill_or_rule = any(
        _SKILL_OR_RULE_RE.fullmatch(path) is not None
        and _LIGHTWEIGHT[provider].fullmatch(path) is not None
        for path in paths
    )
    entries: list[tuple[str, str]] = []
    highest = "lightweight"
    reason = "All paths qualify for lightweight delivery."
    for path in sorted(paths):
        tier, path_reason = classify_path(
            path, provider=provider, paired_with_skill_or_rule=has_skill_or_rule
        )
        entries.append((tier, path))
        if TIER_RANK[tier] > TIER_RANK[highest]:
            highest = tier
            reason = path_reason
    return highest, entries, reason


def _lines_outside_fences(body: str) -> list[str]:
    fence: str | None = None
    lines: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.rstrip("\r")
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = marker[0]
            elif line.lstrip().startswith(fence * 3):
                fence = None
            continue
        if fence is None:
            lines.append(line)
    return lines


def parse_declaration(body: str) -> tuple[str, str] | None:
    """Parse exact top-level `Harness-Provider:` and `Harness-Delivery:` lines.

    Ignores lines inside fenced code blocks and markers embedded in ordinary prose.
    Raises ValueError on duplicate, conflicting, partial, or invalid declarations.
    """
    found: dict[str, str] = {}
    for line in _lines_outside_fences(body):
        if not _ANY_HEADER_RE.match(line):
            continue
        match = _HEADER_RE.fullmatch(line)
        if match is None:
            raise ValueError(f"malformed declaration line: {line!r}")
        key, value = match.group(1), match.group(2)
        if key in found:
            raise ValueError(f"duplicate declaration for {key}")
        found[key] = value
    if not found:
        return None
    if set(found) != {"Harness-Provider", "Harness-Delivery"}:
        raise ValueError("both Harness-Provider and Harness-Delivery lines are required")
    provider, delivery = found["Harness-Provider"], found["Harness-Delivery"]
    if provider not in PROVIDERS:
        raise ValueError(f"unsupported Harness-Provider: {provider!r}")
    if delivery not in ("lightweight", "hybrid"):
        raise ValueError(f"unsupported Harness-Delivery: {delivery!r}")
    return provider, delivery


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def changes(*args: str) -> set[str]:
    fields = git("diff", "--raw", "--no-renames", "-z", *args, "--").split(b"\0")
    paths = set()
    for index in range(0, len(fields) - 1, 2):
        meta, name = fields[index : index + 2]
        old, new, _, _, status = meta.split()
        if status not in (b"A", b"D", b"M") or {old[1:], new} - {b"100644", b"000000"}:
            raise ValueError(f"unsupported mode or status for {name!r}")
        paths.add(os.fsdecode(name))
    return paths


def _is_worktree_design_archive(path: Path) -> bool:
    if path != Path(".designs") or not path.is_symlink():
        return False
    common = Path(
        os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip(b"\n"))
    )
    expected = common.parent / ".designs"
    return path.readlink() == expected and expected.is_dir()


def collect_paths(base: str, plan: list[str]) -> set[str]:
    if git("rev-parse", "--show-prefix") != b"\n":
        raise ValueError("run from the worktree root")
    paths = set(plan) | changes(f"{base}...HEAD")
    paths |= changes("--cached") | changes()
    for raw in git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0")[:-1]:
        path = Path(os.fsdecode(raw))
        if _is_worktree_design_archive(path):
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o111:
            raise ValueError(f"unsupported untracked file {raw!r}")
        paths.add(os.fsdecode(raw))
    return paths


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--plan", nargs="+", default=[])
    parser.add_argument("--classify", action="store_true")
    parser.add_argument("--max-tier", choices=("lightweight", "hybrid"))
    parser.add_argument("--check-pr-body", action="store_true")
    options = parser.parse_args(argv)
    try:
        provider = options.provider
        required_max = options.max_tier
        if options.check_pr_body:
            declaration = parse_declaration(os.environ.get("PR_BODY", ""))
            if declaration is None:
                print("No Harness-Delivery declaration; skipping.")
                return 0
            provider, required_max = declaration
        if provider is None:
            raise ValueError("--provider is required")
        paths = collect_paths(options.base, options.plan)
        tier, entries, reason = classify_paths(paths, provider=provider)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"FULL: {error}", file=sys.stderr)
        return 1

    print(f"Recommended tier: {tier}")
    for entry_tier, path in entries:
        print(f"{entry_tier} {path}")
    print(f"Reason: {reason}")

    if options.classify:
        if options.max_tier is not None and TIER_RANK[tier] > TIER_RANK[options.max_tier]:
            print(f"FULL: tier {tier} exceeds allowed {options.max_tier}", file=sys.stderr)
            return 1
        return 0
    cap = required_max or "lightweight"
    if TIER_RANK[tier] > TIER_RANK[cap]:
        print(f"FULL: tier {tier} exceeds allowed {cap}", file=sys.stderr)
        return 1
    print(f"PATHS OK ({cap}):", *sorted(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
