# Area branches (`apply-ticket` step 3)

Read only the entry for the ticket's `area:` label.

- **backend** — layering (ADR-0003), user scoping (ADR-0004), migrations; use `/add-endpoint` for HTTP routes.
- **web** — htmx 4 + daisyUI (ADR-0012, ADR-0019); build designed screens from their Claude Design mock with `/implement-design`, whose Playwright parity screenshots (390×844 and 1440×900, dark and light) are saved under `.acceptance/<n>/parity/` and confirmed by a human at the acceptance gate, not by the agent's own read of them. Don't `Read` those PNGs into context. Check with the computed-style probes, and look only at a downscaled pair the probes can't explain (`/implement-design` step 5). Verify other behavior ad hoc with the Playwright MCP tools against the running app, preferring `browser_snapshot` (text) to screenshots; add a pytest-playwright spec under `tests/e2e/` only for a flow critical enough to guard against regression forever, not by default (ADR-0013).
- **llm** — templates and evals (ADR-0008, ADR-0034); `TestModel` in tests; the smoke run is evidence.
- **knowledge** — ADR-0011; ingestion details wait for the M3 ADR.
- **e2e** — committed specs against the running compose stack; external services mocked at the API boundary; signed-in pages through `uv run python -m scripts.seed <scenario> --cookie -` (use `--as e2e-<name>` to avoid wiping the default `seed-*` accounts, and `make seed ... open=1` only for humans; `scripts/dev_session.py` stays for the default dev user); behavior, not pixels.
- **infra** — compose, Dockerfile, CI; verify with `make start` / `docker compose up` and a CI run; the Acceptance section is the commands and their output.
- **docs** — `/update-docs`; no code.

If the area label doesn't match the work, say so in the plan and ask.
