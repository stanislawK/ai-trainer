---
name: seed-data
description: Seed repeatable local synthetic athlete data and open a signed-in browser with `make seed` (ADR-0013).
argument-hint: "[scenario] [as=<name>] [today=YYYY-MM-DD] [open=1]"
---

# Seed data (ADR-0013)

Seed a local synthetic athlete against this checkout's database (`ai_trainer` or `ai_trainer_wt<n>`).
Run `make seed-list` to discover available scenarios, what each holds, and what combines — never list scenarios in docs.

## Common commands

```bash
make seed-list                               # discover scenarios and combinations
make seed                                    # default onboarded empty athlete
make seed s="gym"                            # add a training scenario
make seed s="gym" as=review-12               # isolated user seed-review-12@example.com
make seed s="gym" today=2026-09-15           # repeatable data anchor date (real clock for onboarded_at / expiry)
make seed s="gym" today=2026-09-15 open=1    # check running checkout, open signed-in Playwright window, wait until closed
```

## Notes

- `as=<name>` refuses reserved account names (including `admin`), and `admin` cannot be combined with `as=`.
- `today=YYYY-MM-DD` fixes scenario dates while keeping the real clock for `onboarded_at` and session expiry; a date older than `CONVERSATION_RETENTION_DAYS` prints a warning because chat conversations are hidden from chat and eligible for purge (training history stays visible).
- `open=1` is for humans: it verifies this checkout is the served stack and Playwright Chromium (`make e2e-install`) before any delete or write, never prints the cookie, and blocks until closed. Agents and E2E specs use `uv run python -m scripts.seed <scenario> --cookie <path|->` (with `--as e2e-<name>` in E2E) instead.
- `scripts/dev_session.py` stays for the default dev user.
- Full reference: [docs/COMMANDS.md](../../../docs/COMMANDS.md#seed-a-local-athlete-adr-0013).

## Known limit

Codex UI reviews sign in only as the review controller's own accounts and can't use seed users yet.
