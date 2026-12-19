"""Conservative path veto for Antigravity and Claude lightweight delivery.

Run from the checkout root. Codex keeps its dedicated `scripts/codex_maintenance.py`.
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

_SHARED_PATTERN = (
    r"\.agents/skills/(?:README\.md|"
    r"(?!apply-ticket/)[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9_-]+\.md))"
    r"|\.agents/rules/[a-z0-9_-]+\.md"
    r"|\.claude/skills/(?:README\.md|"
    r"(?!apply-ticket/)[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9_-]+\.md))"
    r"|\.claude/rules/[a-z0-9_-]+\.md"
    r"|tests/ops/test_agent_harness\.py"
)

_ALLOWED: dict[str, re.Pattern[str]] = {
    "antigravity": re.compile(
        rf"(?:{_SHARED_PATTERN}"
        r"|\.agents/plugins/ai-trainer-agents/agents/design-critic\.md)"
    ),
    "claude": re.compile(rf"(?:{_SHARED_PATTERN})"),
}


def eligible(path: str, *, provider: str) -> bool:
    if provider not in _ALLOWED:
        raise ValueError(f"unsupported provider: {provider!r}")
    return _ALLOWED[provider].fullmatch(path) is not None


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


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, choices=sorted(_ALLOWED))
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--plan", nargs="+", default=[])
    options = parser.parse_args(argv)
    try:
        if git("rev-parse", "--show-prefix") != b"\n":
            raise ValueError("run from the worktree root")
        paths = set(options.plan) | changes(f"{options.base}...HEAD")
        paths |= changes("--cached") | changes()
        for raw in git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0")[:-1]:
            path = Path(os.fsdecode(raw))
            if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o111:
                raise ValueError(f"unsupported untracked file {raw!r}")
            paths.add(os.fsdecode(raw))
        denied = sorted(p for p in paths if not eligible(p, provider=options.provider))
        if not paths or denied:
            raise ValueError(f"outside allowlist: {denied!r}" if denied else "empty scope")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"FULL: {error}", file=sys.stderr)
        return 1
    print("PATHS OK:", *sorted(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
