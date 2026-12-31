"""Real knowledge documents never enter the repository (ADR-0043 invariant 4, PRD B7, #1077)."""

import subprocess
from pathlib import Path

_ROOT = Path(__file__).parents[2]
_INBOX = "evals/knowledge/inbox/"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout


def _tracked(repo: Path) -> list[str]:
    return _git(repo, "ls-files", "--", _INBOX).splitlines()


def test_inbox_is_ignored_and_has_no_tracked_files() -> None:
    # `check-ignore` exits 1, which `_git` raises, for a path no rule ignores.
    assert _git(_ROOT, "check-ignore", "--no-index", f"{_INBOX}paper.md")
    assert _tracked(_ROOT) == []


def test_guard_reports_a_tracked_file(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(f"{_INBOX}\n")
    paper = tmp_path / _INBOX / "paper.md"
    paper.parent.mkdir(parents=True)
    paper.write_text("An excerpt.")
    _git(tmp_path, "add", ".")
    assert _tracked(tmp_path) == []

    _git(tmp_path, "add", "--force", str(paper))

    assert _tracked(tmp_path) == [f"{_INBOX}paper.md"]
