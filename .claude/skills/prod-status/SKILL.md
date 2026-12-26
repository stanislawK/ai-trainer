---
name: prod-status
description: Check the latest production deploy status, firing alerts, and last-hour error count using read-only scripts under scripts/prod/. Use when asked about production status or the last production deploy.
---

# Production status (ADR-0038, ADR-0030, PRD-0014 G12)

Reports the latest production deployment from GitHub deployment records, committed alert rule evaluations, the error count for the last `1h`, the live app version (`app_version`, `schema_head`), and the day's model-call summary using the read-only scripts under `scripts/prod/`.

## Commands

Run only these read-only commands, **sequentially (one at a time)** so macOS Keychain authorization prompts never stack:

```bash
uv run python scripts/prod/deploy_status.py
uv run python scripts/prod/obs.py alerts
uv run python scripts/prod/obs.py errors --since 1h
uv run python scripts/prod/api.py ops version
uv run python scripts/prod/api.py ops llm-calls --since 24h
```

## How to report

- **Deploy status** (from `deploy_status.py`):
  - On exit code 0 with a deployment:
    - Line 1: `<tag> — <state> at <time>`
    - Line 2: failure/error `reason` if the script printed one, otherwise `No failure reported.` (or `No production deployments found.` on line 1 and nothing extra needed on line 2).
  - On exit code 1 when `gh` is signed out: report the fix message the script printed verbatim and **do not retry**.
- **Firing alerts** (from `obs.py alerts`): list any rules with firing/non-zero results, or `No firing alerts.` when none are firing.
- **Error count (last 1h)** (from `obs.py errors --since 1h`): report the window (`1h`) and error count — `0` for `(no matching log lines)`, otherwise the line count (noting `50+ (limit reached)` if 50 lines were returned).
- **Live version** (from `api.py ops version`): report `app_version` and `schema_head`.
- **Day's model-call summary** (from `api.py ops llm-calls --since 24h`): summarize `groups` (counts, `total_cost`, `null_cost_count`, error outcomes) and note if `truncated` is `true`.
- **No token or missing config** (from `obs.py` or `api.py`):
  - For `obs.py`: report the runbook step (`deploy/RUNBOOK.md`, section 11.11 Read-only telemetry token (agents, ADR-0038)) and **stop** — **do not retry**.
  - For `api.py` (exit code 3): report that the Keychain token is missing and point to `/admin/tokens` to create one, then **stop** — **do not retry**.
- On HTTP 403 from `api.py`: report that the token requires the `ops:read` scope (check `/admin/tokens`), then **stop** — **do not retry**.
- On HTTP 429 or any other error: report the script's error line and **do not retry**.

## Production-access rules

- Treat an unknown target as production.
- Use only the read-only commands under `scripts/prod/`.
- Stop on a 429 and do not retry.
- Never print a token, secret, or environment variable.
- `ssh`, `scp`, and `deploy/deploy.sh` are forbidden.
- No host, database, write, release-tag, dispatch, or approval action is allowed.
