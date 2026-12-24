# Area branches (`apply-ticket` reference)

Read only the entry matching the ticket's `area:*` label. If the area label doesn't match the work, flag it in the plan and ask.

- **backend** — Hexagonal layering (ADR-0003), user scoping (ADR-0004), expand/contract migrations (ADR-0024); use `/add-endpoint` for HTTP routes.
- **web** — htmx 4 + daisyUI 5 (ADR-0012, ADR-0019).
  - Design tickets run `/design-screen` (mandatory 2–3 options gate + final approval gate satisfy the human design gate before PR).
  - Implementation tickets build designed screens from their mock (`docs/design/mocks/` or `.designs/claude-archive/`) via `/implement-design`: save Playwright parity PNGs (390×844 & 1440×900, dark & light) under `.acceptance/<n>/parity/`, stitch with `scripts/design_studio.py stitch`, and present in `references/ui-acceptance.md`. Never `read_file` full-size PNGs into context — check computed-style probes first, and inspect only a downscaled pair a probe can't explain.
  - Verify ad-hoc UI behavior with Antigravity's `browser` subagent (`invoke_subagent`, `TypeName: "browser"`). Add `tests/e2e/` Playwright specs only for critical regression flows, not by default (ADR-0013).
- **llm** — Templates as `TemplateStr` files and lean evals (ADR-0008, ADR-0034); `TestModel` in pytest; smoke run is evidence.
- **knowledge** — ADR-0011; ingestion at scale follows ADR-0036.
- **e2e** — Committed specs against the running compose stack; external services mocked at the API boundary; signed-in pages via `uv run python -m scripts.seed <scenario> --cookie -` (use `--as e2e-<name>` to avoid wiping the default `seed-*` accounts, and `make seed ... open=1` only for humans; `scripts/dev_session.py` stays for the default dev user); test behavior, not pixels.
- **infra** — Compose, Dockerfile, CI; verify with `make start` / `docker compose up` and CI; Acceptance section is commands + captured output.
- **docs** — `/update-docs`; no product code.
