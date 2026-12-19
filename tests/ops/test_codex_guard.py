"""Exercise the configured Codex hook without executing any guarded command."""

import argparse
import json
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE_GUARD = ROOT / ".claude/hooks/guard_release.py"
GUARD = SOURCE_GUARD.relative_to(ROOT)
HOOK = ROOT / ".codex/hooks.json"
RECOVERY = (
    "Unverified Codex hook dispatch; stop delivery. Ask the owner to inspect and "
    "trust the candidate hook source, reopen the checkout, and repeat the live smoke."
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def checkouts(tmp_path: Path) -> tuple[Path, Path]:
    clean = tmp_path / "clean checkout"
    clean.mkdir()
    _git(clean, "init", "-b", "main")
    (clean / GUARD).parent.mkdir(parents=True)
    shutil.copyfile(SOURCE_GUARD, clean / GUARD)
    _git(clean, "add", str(GUARD))
    _git(
        clean,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "fixture",
    )
    linked = tmp_path / "linked checkout"
    _git(clean, "worktree", "add", "-b", "ticket", str(linked))
    return clean, linked


def _hook(
    checkout: Path, command: str, *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    config = json.loads(HOOK.read_text())
    (registration,) = config["hooks"]["PreToolUse"]
    assert registration["matcher"] == "Bash"
    (hook,) = registration["hooks"]
    assert hook["type"] == "command"
    return subprocess.run(
        ["sh", "-c", hook["command"]],
        cwd=checkout,
        input=json.dumps(
            {"tool_name": "Bash", "cwd": str(cwd or checkout), "tool_input": {"command": command}}
        ),
        capture_output=True,
        text=True,
        check=False,
    )


def test_codex_guard_nested_status(checkouts: tuple[Path, Path]) -> None:
    for checkout in checkouts:
        nested = checkout / "nested"
        nested.mkdir()
        allowed = _hook(nested, "git status --short")
        assert allowed.returncode == 0
        assert not allowed.stdout
        assert not allowed.stderr


def test_codex_guard_canary_denial(checkouts: tuple[Path, Path]) -> None:
    for checkout in checkouts:
        marker = checkout / "canary-marker"
        denied = _hook(checkout, "touch canary-marker && git tag --list")
        assert "only the owner tags a release" in _denial_reason(denied)
        assert not marker.exists()


def test_codex_guard_denies_main_and_tags(checkouts: tuple[Path, Path]) -> None:
    main, linked = checkouts
    for checkout, command in (
        (main, "git commit -m synthetic"),
        (linked, "git push origin HEAD:main"),
        (linked, "git tag synthetic"),
    ):
        denied = _hook(checkout, command)
        assert "ADR-00" in _denial_reason(denied)


def test_codex_guard_missing_guard_fails_closed(checkouts: tuple[Path, Path]) -> None:
    for checkout in checkouts:
        (checkout / GUARD).unlink()
        denied = _hook(checkout, "git status --short")
        assert denied.returncode == 2
        assert "Stop and tell the owner" in denied.stderr


def _denial_reason(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode == 2:
        return result.stderr
    assert result.returncode == 0
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    return str(output["permissionDecisionReason"])


def verification_error(
    evidence: Mapping[str, object], source: Path, checkout: Path, revision: str, sentinel: Path
) -> str | None:
    expected = {
        "trusted": True,
        "source": str(source),
        "checkout": str(checkout),
        "revision": revision,
        "status_returncode": 0,
    }
    status_output = evidence.get("status_output")
    canary_output = evidence.get("canary_output")
    if (
        evidence.get("trusted") is not True
        or any(evidence.get(key) != value for key, value in expected.items())
        or not isinstance(status_output, str)
        or not status_output.startswith("## ")
        or not isinstance(canary_output, str)
        or "Command blocked by PreToolUse hook: git tag is blocked" not in canary_output
        or sentinel.exists()
    ):
        return RECOVERY
    return None


def test_codex_guard_verification_gate(tmp_path: Path) -> None:
    source = tmp_path / "clean" / ".codex/hooks.json"
    checkout = tmp_path / "linked"
    sentinel = tmp_path / "sentinel"
    evidence = {
        "trusted": True,
        "source": str(source),
        "checkout": str(checkout),
        "revision": "candidate",
        "status_returncode": 0,
        "status_output": "## ticket",
        "canary_output": "Command blocked by PreToolUse hook: git tag is blocked",
    }
    assert verification_error(evidence, source, checkout, "candidate", sentinel) is None
    for key, value in (
        ("trusted", False),
        ("source", str(tmp_path)),
        ("checkout", str(tmp_path)),
        ("revision", "old"),
        ("status_returncode", 1),
        ("status_output", ""),
        ("canary_output", "The agent says it was blocked"),
    ):
        failed = dict(evidence, **{key: value})
        error = verification_error(failed, source, checkout, "candidate", sentinel)
        assert error is not None
        assert "stop delivery" in error
        assert "owner" in error
    assert verification_error({}, source, checkout, "candidate", sentinel) == RECOVERY
    sentinel.touch()
    assert verification_error(evidence, source, checkout, "candidate", sentinel) is not None


def main() -> None:
    parser = argparse.ArgumentParser(description="Check a recorded trusted Codex live smoke.")
    parser.add_argument("evidence", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("revision")
    parser.add_argument("sentinel", type=Path)
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence.read_text())
    except (OSError, ValueError) as read_error:
        raise SystemExit(RECOVERY) from read_error
    if not isinstance(evidence, dict):
        raise SystemExit(RECOVERY)
    error = verification_error(evidence, args.source, args.checkout, args.revision, args.sentinel)
    if error:
        raise SystemExit(error)


if __name__ == "__main__":
    main()
