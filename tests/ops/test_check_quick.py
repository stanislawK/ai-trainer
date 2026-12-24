"""`make check-quick`, the cheap checks to run after a review fix (ticket #922)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import ai_trainer

ROOT = Path(__file__).resolve().parent.parent.parent

CHEAP_CHECKS = [
    "run ruff check .",
    "run ruff format --check .",
    "run mypy",
    "run lint-imports",
    "run python scripts/check_suppressions.py",
    "run pytest tests/unit/test_module_size.py -q",
]
CLASSIFIER = "run python scripts/ci_changes.py --base origin/main --worktree"
OPS_TESTS = "run pytest tests/ops -n auto"

# Records each call, answers the classifier with $STUB_OPS and fails the call named by $STUB_FAIL.
_STUB_UV = """#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$*" in
  *ci_changes.py*) echo "ops=$STUB_OPS" ;;
esac
[ "$*" != "$STUB_FAIL" ]
"""


def _make(target: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The real Makefile, without the flags of a `make` this test may itself run under."""
    inherited = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MAKELEVEL")}
    return subprocess.run(
        ["make", target], cwd=ROOT, env=inherited | env, capture_output=True, text=True, check=False
    )


def _check_quick(
    tmp_path: Path, *, ops: str = "false", fail: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    stub = tmp_path / "uv"
    stub.write_text(_STUB_UV)
    stub.chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "STUB_OPS": ops,
        "STUB_FAIL": fail,
    }
    result = _make("check-quick", env)
    return result, log.read_text().splitlines() if log.exists() else []


def test_an_uncommitted_401_line_module_fails_the_module_size_check(tmp_path: Path) -> None:
    package = Path(ai_trainer.__file__).resolve().parent
    shutil.copytree(package, tmp_path / package.name, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / package.name / "too_big.py").write_text("x = 1\n" * 401)

    result = _make("module-size-check", {"PYTHONPATH": str(tmp_path)})

    assert result.returncode != 0
    assert "ai_trainer/too_big.py has 401 lines" in result.stdout


def test_check_quick_runs_every_cheap_check_and_fails_with_it(tmp_path: Path) -> None:
    result, calls = _check_quick(tmp_path, fail=CHEAP_CHECKS[-1])

    assert calls == CHEAP_CHECKS
    assert result.returncode != 0


@pytest.mark.parametrize(("ops", "expected"), [("true", [OPS_TESTS]), ("false", [])])
def test_check_quick_runs_the_ops_tests_only_when_the_diff_needs_them(
    tmp_path: Path, ops: str, expected: list[str]
) -> None:
    result, calls = _check_quick(tmp_path, ops=ops)

    assert result.returncode == 0, result.stderr
    assert calls == [*CHEAP_CHECKS, CLASSIFIER, *expected]


def test_check_quick_fails_when_the_classifier_fails(tmp_path: Path) -> None:
    result, calls = _check_quick(tmp_path, ops="true", fail=CLASSIFIER)

    assert result.returncode != 0
    assert OPS_TESTS not in calls
