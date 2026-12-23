---
name: prod-status
description: Check the latest production deploy status, firing alerts, and last-hour error count using read-only scripts under scripts/prod/. Use when asked about production status or the last production deploy.
---

# Production status (ADR-0038, ADR-0030, PRD-0014 G12)

Reports the latest production deployment from GitHub deployment records, committed alert rule evaluations, and the error count for the last `1h` using the read-only scripts under `scripts/prod/`.

## Commands

Run only these read-only commands:

```bash
uv run python scripts/prod/deploy_status.py
uv run python scripts/prod/obs.py alerts
uv run python scripts/prod/obs.py errors --since 1h
```

## How to report

- **Deploy status** (from `deploy_status.py`):
  - On exit code 0 with a deployment:
    - Line 1: `<tag> — <state> at <time>`
    - Line 2: failure/error `reason` if the script printed one, otherwise `No failure reported.` (or `No production deployments found.` on line 1 and nothing extra needed on line 2).
  - On exit code 1 when `gh` is signed out: report the fix message the script printed verbatim and **do not retry**.
- **Firing alerts** (from `obs.py alerts`): list any rules with firing/non-zero results, or `No firing alerts.` when none are firing.
- **Error count (last 1h)** (from `obs.py errors --since 1h`): report the window (`1h`) and error count — `0` for `(no matching log lines)`, otherwise the line count (noting `50+ (limit reached)` if 50 lines were returned).
- **No token or missing config** (from `obs.py`): report the runbook step (`deploy/RUNBOOK.md`, section 11.11 Read-only telemetry token (agents, ADR-0038)) and **stop** — **do not retry**.
- On HTTP 429 or any other error: report the script's error line and **do not retry**.

## Production-access rules

- Treat an unknown target as production.
- Use only the read-only commands under `scripts/prod/`.
- Stop on a 429 and do not retry.
- Never print a token, secret, or environment variable.
- `ssh`, `scp`, and `deploy/deploy.sh` are forbidden.
- No host, database, write, release-tag, dispatch, or approval action is allowed.
