"""The owner's weekly chat export: the launchd example and its runbook section (ADR-0038, #809)."""

from __future__ import annotations

import plistlib
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.prod import api

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs/field-export.plist.example"
RUNBOOK = ROOT / "deploy/RUNBOOK.md"
SECTION = "## 17. Weekly chat export (laptop)"
INBOX = "evals/field/inbox"


def _example_text() -> str:
    assert EXAMPLE.is_file(), "the launchd example doesn't exist"
    return EXAMPLE.read_text(encoding="utf-8")


def _job() -> dict[str, Any]:
    job: dict[str, Any] = plistlib.loads(_example_text().encode())
    return job


def _log_path() -> str:
    (path,) = set(re.findall(r"[\w./-]+\.log\b", " ".join(_job()["ProgramArguments"])))
    return str(path)


def _section() -> str:
    runbook = RUNBOOK.read_text(encoding="utf-8")
    assert SECTION in runbook, "the runbook has no section on the weekly export"
    start = runbook.index(SECTION)
    return runbook[start : runbook.index("\n## ", start)]


def test_the_example_runs_only_the_export_weekly_and_never_git() -> None:
    job = _job()
    command = " ".join(job["ProgramArguments"])

    assert not re.search(r"\b(git|gh)\b", command)
    assert re.findall(r"[\w./-]+\.py\b", command) == ["scripts/prod/field_export.py"]
    assert "--since 14d" in command
    assert isinstance(job["StartCalendarInterval"], dict)
    assert set(job["StartCalendarInterval"]) == {"Weekday", "Hour", "Minute"}
    # Only the owner's schedule starts it, not a login or a crash.
    assert not {"RunAtLoad", "KeepAlive", "StartInterval"} & job.keys()


def test_the_example_holds_no_token_home_path_or_user_name() -> None:
    text = _example_text()
    job = _job()

    # The raw text, so a comment is checked too.
    for private in ("/Users/", "/home/", "~", "$HOME", "@", "atk_", "Bearer", "FIELD_API_TOKEN"):
        assert private not in text, private
    assert "UserName" not in job
    assert job["WorkingDirectory"] == "__REPO__"
    assert job["EnvironmentVariables"] == {"OPS_API_URL": "__APP_URL__"}


def _run_with_stub(checkout: Path, stub: str) -> subprocess.CompletedProcess[str]:
    python = checkout / ".venv/bin/python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text(f"#!/bin/sh\n{stub}\n", encoding="utf-8")
    python.chmod(0o755)
    return subprocess.run(
        _job()["ProgramArguments"], cwd=checkout, capture_output=True, text=True, check=False
    )


def test_a_run_records_its_time_output_and_exit_code(tmp_path: Path) -> None:
    failed = _run_with_stub(tmp_path, 'echo "ran $*"\necho "went wrong" >&2\nexit 1')

    log = tmp_path / _log_path()
    time, *lines = log.read_text(encoding="utf-8").splitlines()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", time)
    assert lines == [
        "ran -B -u scripts/prod/field_export.py --since 14d",
        "went wrong",
        "exit=1",
    ]
    assert failed.returncode == 1
    # All of it is in the log, inside the git-ignored inbox, and nothing is written elsewhere.
    assert failed.stdout + failed.stderr == ""
    assert log.parent == tmp_path / INBOX
    files = {path for path in tmp_path.rglob("*") if path.is_file()}
    assert files == {log, tmp_path / ".venv/bin/python"}

    passed = _run_with_stub(tmp_path, "echo fine")

    assert passed.returncode == 0
    assert log.read_text(encoding="utf-8").splitlines()[1:] == ["fine", "exit=0"]


def test_the_runbook_names_the_command_that_shows_the_last_run() -> None:
    assert f"\ncat {_log_path()}\n" in _section()


def test_the_runbook_shows_an_expired_token_as_the_script_prints_it() -> None:
    line = f"field_export: field API answered HTTP 401{api.HTTP_HINTS[401]}"

    assert f"\n{line}\nexit={api.EXIT_FAILED}\n" in _section()


@pytest.mark.parametrize(
    "statement",
    [
        "An agent never installs, loads or starts this job",
        "FIELD_EXPORT_USER_IDS=",
        "security add-generic-password -U -s ai-trainer-field-read -a field -w",
        "docs/field-export.plist.example",
        "off for more than 14 days",
        "gone from production",
    ],
)
def test_the_runbook_says_what_agents_never_do_and_what_is_lost(statement: str) -> None:
    assert statement in _section()
