---
trigger: glob
globs: "**/tests/**/*.py"
---

# Test rules (ADR-0013)

- Test first: red → green → refactor. Each ticket AC maps to at least one named test.
- `tests/unit/` for domain and application with fakes; `tests/integration/` for real PostgreSQL, adapters, routes and MCP; `tests/e2e/` for pytest-playwright.
- `tests/ops/` holds tests of what lives outside `src/`: `deploy/`, `scripts/`, `compose*.yaml`, the Grafana JSON, and the agent instructions (`CLAUDE.md`, `AGENTS.md`, `.claude/`, `.agents/`; `tests/ops/test_agent_harness.py`) (they are slow: 130 s serial). `make test-fast` skips them; run `make test-ops` when `scripts/ci_changes.py` says the diff needs it; `make check-quick` does that, uncommitted files included. A bare `uv run pytest` runs them, and CI runs them in its own `ops` job when the pull request's paths need it (ADR-0013, #329, #356, #357).
- No network. `models.ALLOW_MODEL_REQUESTS = False` is set in `conftest.py`; agents run with `TestModel` or `FunctionModel` via `agent.override`. External route, crag and geo sources are faked through their ports; parsing is tested against recorded fixtures (ADR-0016, ADR-0017).
- Time is frozen through the fake `Clock`; no test reads the wall clock. Cover midnight and DST boundaries, and a message sent at 01:00 about "yesterday evening" (ADR-0014).
- Prefer fakes that implement ports over `mock.patch`.
- Every repository and every user-facing route has a tenancy test: user A cannot read or change user B's data.
- Test MCP tools through FastMCP's in-memory `Client(server)`; [mcp.md](mcp.md) lists the required cases.
- pytest-asyncio runs in `auto` mode, so async tests need no marker.
- E2E specs assert behavior (theme persistence, navigation, no overflow at 390 px, served assets), never committed pixel snapshots. Reach signed-in pages through `uv run python -m scripts.seed <scenario> --cookie -` (with `--as e2e-<name>` so default `seed-*` accounts stay untouched; `make seed ... open=1` is for humans, and `scripts/dev_session.py` stays for the default dev user) (ADR-0013, ADR-0019).
- `tests/e2e/` is expensive (a real browser, the full compose stack) and reserved for critical, must-not-regress flows — not a default for every web ticket. For one-off verification (does this render, is this element present), use Antigravity's built-in `browser` subagent (or Playwright MCP for `/implement-design` visual parity) against the running app instead of adding a spec; only add one when the flow is worth guarding forever (ADR-0013).
- The suite runs in parallel (pytest-xdist, `-n auto --dist loadgroup`; `-n 0` for serial). A test that touches state outside its own transaction (creates tables or databases, commits real rows, writes into `src/`) joins an `xdist_group` in `tests/conftest.py`; a test on the shared database never assumes global row counts; parametrize values made at collection get fixed `ids=` (ADR-0013, #328).
- Integration and migration tests run on `<db>_test`, which `tests/database.py` builds and rebuilds when `migrations/` changes; e2e specs use the app's database (ADR-0013, #878).
- Never weaken a test to make it pass. Evals (`evals/`, ADR-0009) are not tests.
