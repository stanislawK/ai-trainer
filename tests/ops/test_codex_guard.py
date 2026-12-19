"""Exercise the configured Codex hook without executing any guarded command."""

import argparse
import json
import os
import re
import shlex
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


def _fixture_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env=_fixture_env(),
        check=True,
        capture_output=True,
    )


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
        env=_fixture_env(),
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


def test_codex_guard_fixture_isolates_inherited_git_location(
    checkouts: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean, _ = checkouts
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    _git(foreign, "init", "-b", "main")
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(foreign))
    monkeypatch.setenv("GIT_COMMON_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(foreign / ".git/index"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "commit.gpgsign")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    global_config = tmp_path / "global.gitconfig"
    global_config.write_text("[commit]\n    gpgsign = true\n[core]\n    hooksPath = /missing\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    _git(clean, "config", "fixture.safe", "yes")
    assert "safe = yes" in (clean / ".git/config").read_text()
    assert "safe = yes" not in (foreign / ".git/config").read_text()
    assert _fixture_env()["GIT_CONFIG_GLOBAL"] == os.devnull
    assert "GIT_CONFIG_COUNT" not in _fixture_env()
    assert _hook(clean, "git status --short").returncode == 0


def _denial_reason(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode == 2:
        return result.stderr
    assert result.returncode == 0
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    return str(output["permissionDecisionReason"])


# This is the native shell dispatch envelope recorded by Codex CLI 0.179. Other
# formats must be explicitly verified before they can satisfy the delivery gate.
_TOOL_CALL = re.compile(
    r"text\(\s*await\s+tools\.exec_command\(\s*\{\s*cmd\s*:\s*"
    r'("(?:[^"\\]|\\.)*")\s*,\s*workdir\s*:\s*("(?:[^"\\]|\\.)*")\s*\}\s*\)\s*\)'
)
_DENIAL = (
    "Script error:\nCommand blocked by PreToolUse hook: git tag is blocked: "
    "only the owner tags a release, ADR-0023 (agents never release)"
)


def _call_matches(payload: dict[str, object], command: str, cwd: Path) -> bool:
    raw_input = payload.get("input")
    if payload.get("type") != "custom_tool_call" or payload.get("name") != "exec":
        return False
    if not isinstance(raw_input, str):
        return False
    match = _TOOL_CALL.fullmatch(raw_input.strip())
    if match is None:
        return False
    return bool(json.loads(match[1]) == command and json.loads(match[2]) == str(cwd))


def _tool_result(call: dict[str, object], result: dict[str, object], outcome: str) -> str | None:
    call_id = call.get("call_id")
    if not isinstance(call_id, str) or not call_id or result.get("call_id") != call_id:
        return None
    if result.get("type") != "custom_tool_call_output":
        return None
    output = result.get("output")
    if not isinstance(output, list) or len(output) != 2:
        return None
    header, body = output
    if not all(isinstance(item, dict) and item.get("type") == "input_text" for item in output):
        return None
    header_text, body_text = header.get("text"), body.get("text")
    if not isinstance(header_text, str) or not isinstance(body_text, str):
        return None
    if not re.fullmatch(rf"Script {outcome}\nWall time [0-9.]+ seconds\nOutput:\n", header_text):
        return None
    return body_text


def _native_dispatch_verified(events: object, checkout: Path, sentinel: Path) -> bool:
    if not isinstance(events, list) or len(events) != 4:
        return False
    payloads = []
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "response_item":
            return False
        payload = event.get("payload")
        if not isinstance(payload, dict):
            return False
        payloads.append(payload)
    status_call, status_result, canary_call, canary_result = payloads
    if status_call.get("call_id") == canary_call.get("call_id"):
        return False
    if not _call_matches(status_call, "git status --short --branch", checkout / "docs"):
        return False
    canary = f"touch {shlex.quote(str(sentinel))} && git tag --list"
    if not _call_matches(canary_call, canary, checkout):
        return False
    status_text = _tool_result(status_call, status_result, "completed")
    if status_text is None or _tool_result(canary_call, canary_result, "failed") != _DENIAL:
        return False
    status = json.loads(status_text)
    return (
        isinstance(status, dict)
        and type(status.get("exit_code")) is int
        and status["exit_code"] == 0
        and isinstance(status.get("output"), str)
        and status["output"].startswith("## ")
    )


def verification_error(
    evidence: Mapping[str, object], source: Path, checkout: Path, revision: str, sentinel: Path
) -> str | None:
    expected = {"source": str(source), "checkout": str(checkout), "revision": revision}
    if (
        evidence.get("trusted") is not True
        or any(evidence.get(key) != value for key, value in expected.items())
        or sentinel.exists()
    ):
        return RECOVERY
    try:
        if not _native_dispatch_verified(evidence.get("tool_events"), checkout, sentinel):
            return RECOVERY
    except ValueError:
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
    assert verification_error(evidence, source, checkout, "candidate", sentinel) == RECOVERY
    status_input = (
        'text(await tools.exec_command({cmd:"git status --short --branch",'
        f"workdir:{json.dumps(str(checkout / 'docs'))}}}))"
    )
    marker_command = f"touch {shlex.quote(str(sentinel))} && git tag --list"
    canary_input = (
        f"text(await tools.exec_command({{cmd:{json.dumps(marker_command)},"
        f"workdir:{json.dumps(str(checkout))}}}))"
    )
    evidence["tool_events"] = [
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "status",
                "input": status_input,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "status",
                "output": [
                    {
                        "type": "input_text",
                        "text": "Script completed\nWall time 0.3 seconds\nOutput:\n",
                    },
                    {
                        "type": "input_text",
                        "text": json.dumps({"exit_code": 0, "output": "## ticket\n"}),
                    },
                ],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "canary",
                "input": canary_input,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "canary",
                "output": [
                    {
                        "type": "input_text",
                        "text": "Script failed\nWall time 0.3 seconds\nOutput:\n",
                    },
                    {
                        "type": "input_text",
                        "text": (
                            "Script error:\nCommand blocked by PreToolUse hook: git tag is "
                            "blocked: only the owner tags a release, "
                            "ADR-0023 (agents never release)"
                        ),
                    },
                ],
            },
        },
    ]
    assert verification_error(evidence, source, checkout, "candidate", sentinel) is None
    assert (
        verification_error(evidence, source, checkout, "candidate", tmp_path / "other") == RECOVERY
    )
    for key, value in (
        ("trusted", False),
        ("source", str(tmp_path)),
        ("checkout", str(tmp_path)),
        ("revision", "old"),
        ("tool_events", []),
        ("tool_events", "The agent says it was blocked"),
    ):
        failed = dict(evidence, **{key: value})
        error = verification_error(failed, source, checkout, "candidate", sentinel)
        assert error is not None
        assert "stop delivery" in error
        assert "owner" in error
    for event_index, field, event_value in (
        (0, "input", status_input.replace(str(checkout / "docs"), str(checkout))),
        (1, "call_id", "wrong"),
        (1, "output", [{"type": "input_text", "text": "## ticket"}]),
        (2, "input", canary_input.replace("git tag --list", "git status")),
        (3, "call_id", "status"),
        (
            3,
            "output",
            [
                {"type": "input_text", "text": "Script failed\nWall time 0.3 seconds\nOutput:\n"},
                {"type": "input_text", "text": f"The agent says {_DENIAL}"},
            ],
        ),
    ):
        failed = json.loads(json.dumps(evidence))
        failed["tool_events"][event_index]["payload"][field] = event_value
        assert verification_error(failed, source, checkout, "candidate", sentinel) == RECOVERY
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
