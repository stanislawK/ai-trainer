"""Tests for scripts/prod/deploy_status.py (ADR-0038, #795)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts.prod import deploy_status

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "prod" / "deploy_status.py"
_CLAUDE_SETTINGS_PATH = _REPO_ROOT / ".claude" / "settings.json"
_AGENTS_HOOKS_PATH = _REPO_ROOT / ".agents" / "hooks.json"
_CODEX_HOOKS_PATH = _REPO_ROOT / ".codex" / "hooks.json"

_WRITE_FLAGS = frozenset({"-f", "-F", "--field", "--raw-field", "--input"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass
class _StubRunner:
    responses: list[subprocess.CompletedProcess[str] | Exception]
    calls: list[list[str]] = field(default_factory=list)
    envs: list[Mapping[str, str] | None] = field(default_factory=list)

    def __call__(
        self,
        args: Sequence[str],
        *,
        capture_output: bool = True,
        text: bool = True,
        check: bool = False,
        timeout: int = 30,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert capture_output is True
        assert text is True
        assert check is False
        assert timeout > 0
        self.calls.append(list(args))
        self.envs.append(env)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _ok(payload: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["gh"],
        returncode=0,
        stdout=json.dumps(payload),
        stderr="",
    )


def _err(stderr: str, returncode: int = 1) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["gh"],
        returncode=returncode,
        stdout="",
        stderr=stderr,
    )


def _deployment(
    deployment_id: int = 101,
    ref: str = "v1.2.3",
    environment: str = "production",
    created_at: str = "2026-12-22T10:00:00Z",
) -> dict[str, Any]:
    return {
        "id": deployment_id,
        "ref": ref,
        "environment": environment,
        "created_at": created_at,
        "creator": {"login": "secret-bot-user", "email": "owner@example.com"},
    }


def _status(
    state: str,
    updated_at: str = "2026-12-22T10:05:00Z",
    description: str = "",
) -> dict[str, Any]:
    return {
        "state": state,
        "updated_at": updated_at,
        "created_at": "2026-12-22T10:04:00Z",
        "description": description,
        "creator": {"login": "secret-bot-user"},
    }


def test_reports_success_deploy() -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(101, "v1.2.3")]),
            _ok([_status("success", "2026-12-22T10:05:00Z", "Deployed")]),
        ]
    )
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status == deploy_status.DeployStatus(
        tag="v1.2.3",
        state="success",
        time="2026-12-22T10:05:00Z",
        reason=None,
    )
    output = deploy_status.format_status(status)
    assert "v1.2.3" in output
    assert "success" in output
    assert "2026-12-22T10:05:00Z" in output
    assert "secret-bot-user" not in output
    assert "owner@example.com" not in output
    assert "reason:" not in output.lower()


def test_reports_failure_with_reason() -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(202, "v1.2.4")]),
            _ok([_status("failure", "2026-12-22T11:00:00Z", "Healthcheck timed out after 60s")]),
        ]
    )
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status == deploy_status.DeployStatus(
        tag="v1.2.4",
        state="failure",
        time="2026-12-22T11:00:00Z",
        reason="Healthcheck timed out after 60s",
    )
    output = deploy_status.format_status(status)
    assert "v1.2.4" in output
    assert "failure" in output
    assert "2026-12-22T11:00:00Z" in output
    assert "Healthcheck timed out after 60s" in output
    assert "secret-bot-user" not in output


def test_reports_in_progress_deploy() -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(303, "v1.2.5")]),
            _ok([_status("in_progress", "2026-12-22T12:00:00Z", "Pulling image")]),
        ]
    )
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status == deploy_status.DeployStatus(
        tag="v1.2.5",
        state="in_progress",
        time="2026-12-22T12:00:00Z",
        reason=None,
    )
    output = deploy_status.format_status(status)
    assert "v1.2.5" in output
    assert "in_progress" in output
    assert "2026-12-22T12:00:00Z" in output


def test_reports_no_deployments() -> None:
    runner = _StubRunner([_ok([])])
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status is None
    assert deploy_status.format_status(status) == "No production deployments found."
    assert len(runner.calls) == 1


def test_reports_empty_statuses_falls_back_to_deployment_timestamp() -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(404, "v1.2.6", created_at="2026-12-22T13:00:00Z")]),
            _ok([]),
        ]
    )
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status == deploy_status.DeployStatus(
        tag="v1.2.6",
        state="pending",
        time="2026-12-22T13:00:00Z",
        reason=None,
    )


def test_ignores_non_production_deployments_before_fetching_statuses() -> None:
    runner = _StubRunner(
        [
            _ok(
                [
                    _deployment(901, "v9.9.9-staging", environment="staging"),
                    _deployment(902, "v1.2.7", environment="production"),
                ]
            ),
            _ok([_status("success", "2026-12-22T14:00:00Z")]),
        ]
    )
    status = deploy_status.fetch_latest_production_deploy(runner=runner)
    assert status is not None
    assert status.tag == "v1.2.7"
    assert len(runner.calls) == 2
    assert "901" not in " ".join(runner.calls[1])
    assert "deployments/902/statuses?per_page=1" in runner.calls[1][-1]


def test_returns_none_when_only_non_production_deployments_exist() -> None:
    runner = _StubRunner([_ok([_deployment(901, "v9.9.9-staging", environment="staging")])])
    assert deploy_status.fetch_latest_production_deploy(runner=runner) is None
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            _err("To get started with GitHub CLI, please run:  gh auth login"),
            id="not-logged-in",
        ),
        pytest.param(
            _err("You are not logged into any GitHub hosts."),
            id="not-logged-into",
        ),
        pytest.param(
            _err("gh: Bad credentials (HTTP 401)"),
            id="http-401",
        ),
        pytest.param(
            FileNotFoundError("gh"),
            id="missing-binary",
        ),
    ],
)
def test_exits_nonzero_with_auth_fix_when_not_signed_in(
    failure: subprocess.CompletedProcess[str] | Exception,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _StubRunner([failure])
    monkeypatch.setattr(subprocess, "run", runner)
    exit_code = deploy_status.main([])
    captured = capsys.readouterr()
    assert exit_code != 0
    assert captured.out == ""
    assert "gh auth login" in captured.err


def test_main_prints_status_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(505, "v1.3.0")]),
            _ok([_status("success", "2026-12-22T15:00:00Z")]),
        ]
    )
    monkeypatch.setattr(subprocess, "run", runner)
    exit_code = deploy_status.main(["--repo", "stanislawK/ai-trainer"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "v1.3.0" in captured.out
    assert "success" in captured.out
    assert captured.err == ""


def test_main_handles_non_auth_gh_error_and_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        _StubRunner([_err("HTTP 500: Internal Server Error")]),
    )
    assert deploy_status.main([]) == 1
    assert "HTTP 500" in capsys.readouterr().err

    monkeypatch.setattr(
        subprocess,
        "run",
        _StubRunner(
            [
                subprocess.CompletedProcess(
                    args=["gh"],
                    returncode=0,
                    stdout="not-json",
                    stderr="",
                )
            ]
        ),
    )
    assert deploy_status.main([]) == 1
    assert "JSON" in capsys.readouterr().err

    monkeypatch.setattr(subprocess, "run", _StubRunner([_ok({"not": "a-list"})]))
    assert deploy_status.main([]) == 1
    assert "list" in capsys.readouterr().err.lower()


def test_every_gh_call_is_get_without_write_flags() -> None:
    runner = _StubRunner(
        [
            _ok([_deployment(606, "v1.4.0")]),
            _ok([_status("success", "2026-12-22T16:00:00Z")]),
        ]
    )
    deploy_status.fetch_latest_production_deploy(runner=runner)
    assert len(runner.calls) == 2
    for call, env in zip(runner.calls, runner.envs, strict=True):
        assert call[:4] == ["gh", "api", "--method", "GET"]
        assert len(call) == 5
        assert not (_WRITE_FLAGS & set(call))
        assert not (_WRITE_METHODS & set(call))
        assert env is not None
        assert env.get("GH_DEBUG") == ""


def test_source_has_no_gh_write_flags() -> None:
    tree = ast.parse(_SCRIPT_PATH.read_text(encoding="utf-8"))
    string_literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    forbidden = _WRITE_FLAGS | _WRITE_METHODS
    found = forbidden & string_literals
    assert not found, f"Forbidden gh write token(s): {found}"


def _hook_command_from(path: Path, harness: str) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    if harness == "agents":
        return str(data["guard-release"]["PreToolUse"][0]["hooks"][0]["command"])
    return str(data["hooks"]["PreToolUse"][0]["hooks"][0]["command"])


@pytest.mark.parametrize(
    "bad_repo",
    [
        pytest.param("owner/repo/deployments?environment=staging&ignored=", id="path-injection"),
        pytest.param("../other", id="dotdot-owner"),
        pytest.param("owner/..", id="dotdot-name"),
        pytest.param("onlyone", id="missing-slash"),
        pytest.param("owner/repo with space", id="whitespace"),
    ],
)
def test_rejects_invalid_repo(bad_repo: str) -> None:
    runner = _StubRunner([])
    with pytest.raises(deploy_status.DeployStatusError, match="Invalid repository"):
        deploy_status.fetch_latest_production_deploy(repo=bad_repo, runner=runner)
    assert runner.calls == []


@pytest.mark.parametrize(
    "bad_id",
    [
        pytest.param(None, id="none"),
        pytest.param(0, id="zero"),
        pytest.param(-1, id="negative"),
        pytest.param(True, id="bool"),
        pytest.param("../environments", id="traversal-string"),
    ],
)
def test_rejects_invalid_deployment_id(bad_id: object) -> None:
    runner = _StubRunner([_ok([{"id": bad_id, "environment": "production", "ref": "v0.1.0"}])])
    with pytest.raises(deploy_status.DeployStatusError, match="invalid deployment ID"):
        deploy_status.fetch_latest_production_deploy(runner=runner)
    assert len(runner.calls) == 1


def test_timeout_raises_deploy_status_error() -> None:
    def _timeout_runner(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=["gh", "api"], timeout=30)

    with pytest.raises(deploy_status.DeployStatusError, match="Timed out"):
        deploy_status.fetch_latest_production_deploy(runner=_timeout_runner)


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "gh api repos/stanislawK/ai-trainer/deployments",
            id="list-deployments",
        ),
        pytest.param(
            "gh api --method GET repos/stanislawK/ai-trainer/deployments?environment=production",
            id="get-deployments",
        ),
        pytest.param(
            "gh api repos/stanislawK/ai-trainer/deployments/123/statuses",
            id="deployment-statuses",
        ),
    ],
)
@pytest.mark.parametrize("harness", ["claude", "codex", "agents"])
def test_guard_hook_denies_direct_gh_api_deployments_in_all_harnesses(
    command: str, harness: str
) -> None:
    env = dict(os.environ)
    if harness == "claude":
        hook_cmd = _hook_command_from(_CLAUDE_SETTINGS_PATH, harness)
        cwd = _REPO_ROOT
        env["CLAUDE_PROJECT_DIR"] = str(_REPO_ROOT)
        payload = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "cwd": str(_REPO_ROOT),
            }
        )
    elif harness == "codex":
        hook_cmd = _hook_command_from(_CODEX_HOOKS_PATH, harness)
        cwd = _REPO_ROOT
        payload = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": command},
                "cwd": str(_REPO_ROOT),
            }
        )
    else:
        hook_cmd = _hook_command_from(_AGENTS_HOOKS_PATH, harness)
        cwd = _REPO_ROOT / ".agents"
        payload = json.dumps(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": command},
                },
                "cwd": str(_REPO_ROOT),
            }
        )

    proc = subprocess.run(
        ["sh", "-c", hook_cmd],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        cwd=cwd,
        env=env,
    )
    assert proc.returncode == 0, f"{harness} hook failed: {proc.stderr}"
    decision = json.loads(proc.stdout)
    if harness == "agents":
        assert decision.get("decision") == "deny", f"agents guard should deny: {command}"
    else:
        hook_out = decision.get("hookSpecificOutput", {})
        assert hook_out.get("permissionDecision") == "deny", (
            f"{harness} guard should deny: {command}"
        )
