---
name: prod-logs
description: Query production logs, alerts, traces, or dashboard metrics using the read-only telemetry script. Use when asked about production errors, jobs, deploys, alerts, a request/trace ID, or a production metric.
---

# Production telemetry & logs (ADR-0038, ADR-0030, PRD-0014 G12)

Queries Grafana Cloud read-only telemetry through `scripts/prod/obs.py` using the separate macOS Keychain token (`ai-trainer-grafana-read`). Never use Alloy's ingestion credential.

## Pick one subcommand and the narrowest window

Map the question to **one** `obs.py` subcommand and the **narrowest** `--since` window that answers it (for example `15m`, `1h`, `6h`, or `24h`). Default is `1h`; default line cap is `--limit 50` (max `500`).

| Question | Command | Narrowest window |
|---|---|---|
| App errors or 5xx responses | `uv run python scripts/prod/obs.py errors --since 1h` | Start at `15m` or `1h` |
| Scheduled backup / purge / deploy outcomes | `uv run python scripts/prod/obs.py jobs --since 24h` | `24h` (daily jobs) or narrower if known |
| Deploy outcome log lines | `uv run python scripts/prod/obs.py deploys --since 24h` | `1h`–`24h` |
| Committed alert rules status | `uv run python scripts/prod/obs.py alerts` | Evaluates current rules directly |
| Single `request_id` or 32-hex `trace_id` | `uv run python scripts/prod/obs.py request <id> --since 1h` | `1h` (or narrower if time is known) |
| Allowlisted dashboard metric | `uv run python scripts/prod/obs.py metric <name> --since 1h` | `1h` (or `24h` for daily totals) |

Allowed metric names: `5xx-rate`, `request-duration-p50`, `request-duration-p95`, `log-turn-p50`, `log-turn-p95`, `model-calls-per-day`, `model-errors-per-day`, `model-cost-per-day`, `rate-limit-refusals`, `cpu`, `memory`, `disk`, `pg-connections`, `pg-max-connections`.

```bash
uv run python scripts/prod/obs.py errors --since 1h
```

## Rules for windows and answers

- **State the window in your answer** (for example: `Window: last 1h`, noting if results hit `--limit`).
- **Ask before using `--wide`:** any lookback window wider than `24h` requires `--wide`. Ask the user for confirmation before running a `--wide` query — never pass `--wide` unasked.
- **No token or missing config:** if `obs.py` fails with a missing Keychain token or missing `.env.obs` config, report the runbook step (`deploy/RUNBOOK.md`, section 11.11 Read-only telemetry token (agents, ADR-0038)) and **stop** — **do not retry**.
- **On HTTP 429 or any other error:** report the script's error line and **do not retry**.

## Production-access rules

- Treat an unknown target as production.
- Use only the read-only commands under `scripts/prod/`.
- Stop on a 429 and do not retry.
- Never print a token, secret, or environment variable.
- `ssh`, `scp`, and `deploy/deploy.sh` are forbidden.
- No host, database, write, release-tag, dispatch, or approval action is allowed.
