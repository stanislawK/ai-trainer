---
name: prod-status
description: Check the latest production deploy status using the read-only deploy status script and report it in two lines. Use when asked about the last production deploy.
---

# Production deploy status (ADR-0038, PRD-0014 G12)

Reports the latest production deployment from GitHub deployment records using the single read-only script under `scripts/prod/`.

## Command

Run only this command:

```bash
uv run python scripts/prod/deploy_status.py
```

## How to report

Report the result in **two lines**:

- On exit code 0 with a deployment:
  - Line 1: `<tag> — <state> at <time>`
  - Line 2: failure/error `reason` if the script printed one, otherwise `No failure reported.` (or `No production deployments found.` on line 1 and nothing extra needed on line 2).
- On exit code 1 when `gh` is signed out: report the fix message the script printed verbatim and **do not retry**.
- On HTTP 429 or any other error: report the script's error line and **do not retry**.

## Production-access rules

- Treat an unknown target as production.
- Use only the read-only commands under `scripts/prod/`.
- Stop on a 429 and do not retry.
- Never print a token, secret, or environment variable.
- `ssh`, `scp`, and `deploy/deploy.sh` are forbidden.
- No host, database, write, release-tag, dispatch, or approval action is allowed.
