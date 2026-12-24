"""Decide which CI jobs a pull request needs from its changed paths (ADR-0013, #357).

Run by the `changes` job in `ci.yml` as
`uv run --no-project python scripts/ci_changes.py --base origin/<base>` on a pull request, and with
`--all` on a push to `main`. It prints `static=`, `test=`, `ops=` and `e2e=` lines for
`$GITHUB_OUTPUT`, and each job skips itself through a job-level `if:` on them.

The rules name what is safe to skip, not what triggers a run, so a path no rule names runs every
job. An empty diff runs every job too.

`make check-quick` passes `--worktree` with `--base origin/main` (#922), so uncommitted and
untracked files count. With it, a base that can't be resolved runs every job and says why.
"""

import argparse
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath

_REPO_ROOT = Path(__file__).resolve().parent.parent

JOBS = ("static", "test", "ops", "e2e")

# A pull request touching only these skips every job but the `ci` gate.
_SKIPPABLE = ("docs/**", "README.md")
# Docs that tests or checks read; the guards in tests/ops/test_ci_changes.py and
# tests/unit/test_ci_changes_guards.py keep this current.
_NOT_SKIPPABLE = (
    "docs/api/openapi.json",
    "docs/COMMANDS.md",
    "docs/field-export.plist.example",
    "docs/adr/0013-testing-and-quality.md",
    "docs/adr/0035-parallel-agent-delivery.md",
    "docs/prd/**",
)

_OPS = (
    "deploy/**",
    "scripts/**",
    "compose*.yaml",
    "Dockerfile",
    "Makefile",
    "tests/ops/**",
    "tests/conftest.py",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/**",
    # The agent instructions, read by tests/ops/test_agent_harness.py.
    "CLAUDE.md",
    "AGENTS.md",
    ".claude/RULES.md",
    ".claude/rules/**",
    ".claude/skills/**",
    ".claude/agents/**",
    ".agents/**",
    # Codex invokes the shared policy and harness tests check .codex/skills.
    ".codex/**",
    ".claude/hooks/guard_release.py",
    ".claude/settings.json",
    # Read or imported by tests in tests/ops; the guard in test_ci_changes.py keeps this current.
    ".env.example",
    "docs/COMMANDS.md",
    "docs/field-export.plist.example",
    "docs/adr/0035-parallel-agent-delivery.md",
    "evals/field/gym/2026-10-28-first-gym-session.md",
    "src/ai_trainer/cli.py",
    "src/ai_trainer/settings.py",
    "src/ai_trainer/adapters/log_records.py",
    "src/ai_trainer/adapters/metrics.py",
    "src/ai_trainer/domain/llm_calls.py",
    "src/ai_trainer/application/csrf.py",
    "src/ai_trainer/application/ports/conversation.py",
    "src/ai_trainer/domain/conversation.py",
    "src/ai_trainer/web/chat/photo_upload.py",
    # The candidate eval cases of the field export are built from these (#808).
    "src/ai_trainer/application/chat.py",
    "src/ai_trainer/domain/sports/**",
    "src/ai_trainer/domain/training.py",
    "src/ai_trainer/llm/extract.py",
    "src/ai_trainer/llm/router.py",
    "src/ai_trainer/llm/evals/**",
)
# Local seed data, which no test in tests/ops reaches, except the guard the review controller
# shares (#881).
_NOT_OPS = ("scripts/seed/**",)
_OPS_ANYWAY = ("scripts/seed/guard.py",)
_E2E = (
    "src/**",
    "migrations/**",
    "tests/e2e/**",
    "tests/conftest.py",
    # Keeps the app's URL the specs restore (#878).
    "tests/database.py",
    "Dockerfile",
    "compose.yaml",
    ".env.example",
    "Makefile",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/**",
    # The image's CSS stage copies and runs these; the guard in test_ci_changes.py keeps the
    # Dockerfile's COPY sources covered.
    "scripts/build_css.sh",
    "scripts/css_versions.sh",
    "scripts/css_tools.sh",
    # The specs import or run these; test_ci_changes_guards.py keeps them covered.
    "scripts/codex_review_browser.py",
    "scripts/design_studio.py",
    "scripts/dev_session.py",
    "scripts/seed/**",
    "scripts/seed_acceptance_history.py",
    "scripts/worktree.py",
)
# Known to need only `static` and `test`. A path the `ops` or `e2e` list names is known too.
_STATIC_TEST_ONLY = (
    "tests/**",
    "evals/**",
    ".claude/hooks/**",
    "docs/api/openapi.json",
    # Read by tests/unit/test_ci_workflow.py and tests/unit/test_eval_smoke.py.
    "docs/adr/0013-testing-and-quality.md",
    "docs/prd/**",
)


def _matches(path: str, patterns: Iterable[str]) -> bool:
    pure = PurePosixPath(path)
    return any(pure.full_match(pattern) for pattern in patterns)


def flags(paths: Sequence[str]) -> dict[str, bool]:
    """Which jobs the changed `paths` need; every job when a path is unknown or none changed."""
    if not paths:
        return dict.fromkeys(JOBS, True)
    needed = dict.fromkeys(JOBS, False)
    for path in paths:
        if _matches(path, _SKIPPABLE) and not _matches(path, _NOT_SKIPPABLE):
            continue
        exempt = _matches(path, _NOT_OPS) and not _matches(path, _OPS_ANYWAY)
        ops, e2e = _matches(path, _OPS) and not exempt, _matches(path, _E2E)
        if not (ops or e2e or _matches(path, _STATIC_TEST_ONLY)):
            return dict.fromkeys(JOBS, True)
        needed["static"] = needed["test"] = True
        needed["ops"] |= ops
        needed["e2e"] |= e2e
    return needed


def _git_lines(repo_root: Path, *args: str) -> list[str]:
    out = subprocess.run(
        ["git", *args], cwd=repo_root, check=True, capture_output=True, text=True
    ).stdout
    return [line for line in out.splitlines() if line]


def changed_paths(base: str, repo_root: Path = _REPO_ROOT) -> list[str]:
    """Paths changed on this branch since it left `base`, both sides of a rename included."""
    return _git_lines(repo_root, "diff", "--name-only", "--no-renames", f"{base}...HEAD")


def worktree_paths(base: str, repo_root: Path = _REPO_ROOT) -> list[str]:
    """What `changed_paths` lists, plus what is staged, unstaged or untracked in the checkout."""
    [merge_base] = _git_lines(repo_root, "merge-base", base, "HEAD")
    tracked = _git_lines(repo_root, "diff", "--name-only", "--no-renames", merge_base)
    return tracked + _git_lines(repo_root, "ls-files", "--others", "--exclude-standard")


def _worktree_flags(base: str, repo_root: Path) -> dict[str, bool]:
    try:
        paths = worktree_paths(base, repo_root)
    except subprocess.CalledProcessError as error:
        reason = error.stderr.strip() or f"git exited {error.returncode}"
        print(f"can't compare with {base}, so every job is needed: {reason}", file=sys.stderr)
        return dict.fromkeys(JOBS, True)
    return flags(paths)


def output_lines(needed: dict[str, bool]) -> list[str]:
    return [f"{job}={str(needed[job]).lower()}" for job in JOBS]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--base", help="the pull request's base ref, e.g. origin/main")
    which.add_argument("--all", action="store_true", help="run every job (a push to main)")
    parser.add_argument(
        "--worktree", action="store_true", help="with --base, count uncommitted and untracked files"
    )
    parser.add_argument("--root", type=Path, default=_REPO_ROOT)
    args = parser.parse_args(argv)
    if args.all:
        needed = dict.fromkeys(JOBS, True)
    elif args.worktree:
        needed = _worktree_flags(args.base, args.root)
    else:
        needed = flags(changed_paths(args.base, args.root))
    print("\n".join(output_lines(needed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via direct script execution, not import
