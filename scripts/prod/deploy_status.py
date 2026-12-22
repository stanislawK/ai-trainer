"""Report the latest production deploy status via read-only `gh api` GET calls (ADR-0038).

Run with:
    uv run python scripts/prod/deploy_status.py
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

DEFAULT_REPO = "stanislawK/ai-trainer"
PRODUCTION_ENV = "production"

_FAILURE_STATES = frozenset({"failure", "error"})
_AUTH_ERROR_MARKERS = (
    "not logged into",
    "gh auth login",
    "http 401",
    "authentication",
    "bad credentials",
)
_AUTH_FIX_MESSAGE = "GitHub CLI is not signed in. Run `gh auth login` and try again."
_REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _validate_repo(repo: str) -> str:
    if not _REPO_PATTERN.fullmatch(repo):
        raise DeployStatusError(f"Invalid repository {repo!r}; expected owner/name format.")
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise DeployStatusError(f"Invalid repository {repo!r}; expected owner/name format.")
    return repo


def _validate_deployment_id(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise DeployStatusError("GitHub deployments API returned an invalid deployment ID.")
    return value


class DeployStatusError(Exception):
    """Raised when deployment status cannot be fetched or parsed."""


class GhAuthError(DeployStatusError):
    """Raised when GitHub CLI is missing or not authenticated."""


class GhRunner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        capture_output: bool = True,
        text: bool = True,
        check: bool = False,
        timeout: int = 30,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]: ...


@dataclass(frozen=True)
class DeployStatus:
    tag: str
    state: str
    time: str
    reason: str | None = None


def _is_auth_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(marker in lowered for marker in _AUTH_ERROR_MARKERS)


def _run_gh_get(path: str, *, runner: GhRunner) -> list[dict[str, object]]:
    env = dict(os.environ)
    env["GH_DEBUG"] = ""
    try:
        result = runner(
            ["gh", "api", "--method", "GET", path],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            env=env,
        )
    except FileNotFoundError as exc:
        raise GhAuthError(_AUTH_FIX_MESSAGE) from exc
    except subprocess.TimeoutExpired as exc:
        raise DeployStatusError("Timed out querying GitHub deployments API.") from exc

    if result.returncode != 0:
        stderr = result.stderr.strip()
        if _is_auth_error(stderr):
            raise GhAuthError(_AUTH_FIX_MESSAGE)
        detail = stderr or f"exit code {result.returncode}"
        raise DeployStatusError(f"Failed to query GitHub deployments API: {detail}")

    try:
        data: object = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise DeployStatusError("GitHub deployments API returned invalid JSON.") from exc

    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise DeployStatusError(
            "GitHub deployments API returned an unexpected payload (expected a list)."
        )

    return data


def _as_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _build_status(
    deployment: dict[str, object],
    statuses: list[dict[str, object]],
) -> DeployStatus:
    tag = _as_str(deployment.get("ref")) or "-"
    deployment_time = _as_str(deployment.get("created_at")) or "-"
    if not statuses:
        return DeployStatus(tag=tag, state="pending", time=deployment_time, reason=None)

    latest = statuses[0]
    state = _as_str(latest.get("state")) or "unknown"
    timestamp = (
        _as_str(latest.get("updated_at")) or _as_str(latest.get("created_at")) or deployment_time
    )
    description = _as_str(latest.get("description"))
    reason = description if state in _FAILURE_STATES and description else None
    return DeployStatus(tag=tag, state=state, time=timestamp, reason=reason)


def fetch_latest_production_deploy(
    repo: str = DEFAULT_REPO,
    *,
    runner: GhRunner | None = None,
) -> DeployStatus | None:
    active_runner = subprocess.run if runner is None else runner
    safe_repo = _validate_repo(repo)
    deployments = _run_gh_get(
        f"repos/{safe_repo}/deployments?environment={PRODUCTION_ENV}&per_page=100",
        runner=active_runner,
    )
    # ADR-0038 channel 1: verify environment in code before requesting statuses.
    prod_deployments = [d for d in deployments if d.get("environment") == PRODUCTION_ENV]
    if not prod_deployments:
        return None

    deployment = prod_deployments[0]
    deployment_id = _validate_deployment_id(deployment.get("id"))
    statuses = _run_gh_get(
        f"repos/{safe_repo}/deployments/{deployment_id}/statuses?per_page=1",
        runner=active_runner,
    )
    return _build_status(deployment, statuses)


def format_status(status: DeployStatus | None) -> str:
    if status is None:
        return "No production deployments found."
    lines = [
        f"tag: {status.tag}",
        f"state: {status.state}",
        f"time: {status.time}",
    ]
    if status.reason is not None:
        lines.append(f"reason: {status.reason}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report the latest production deploy status (read-only GET via gh)."
    )
    parser.add_argument(
        "--repo",
        default=DEFAULT_REPO,
        help="GitHub repository in owner/name format.",
    )
    args = parser.parse_args(argv)
    try:
        status = fetch_latest_production_deploy(repo=args.repo)
    except DeployStatusError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(format_status(status))
    return 0


if __name__ == "__main__":  # pragma: no cover -- CLI entry point, not imported
    raise SystemExit(main())
