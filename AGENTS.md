# ai-trainer

An AI training companion for amateur athletes (climbing, gym, cycling). Document-driven, AI-first, TDD.

## Before any work

1. Read `docs/prd/README.md` (current PRD) and `docs/adr/README.md` (relevant ADRs) — read only the sections cited by the task, not whole files.
2. Follow `.agents/rules/` (auto-loaded by scope) and `.agents/skills/`. `CLAUDE.md` and `.claude/` stay intact for Claude Code.
3. Docs outrank chat. If a request contradicts an Accepted ADR or Approved PRD, or needs an undocumented decision, propose a doc change with `/update-docs`. Never leave a product or stack decision only in chat.

### Codex MCP availability

For Codex, check the live tool inventory in the current worktree before using a required MCP server. The prompt `Check Codex MCP availability without paid calls` runs the following discovery for all three servers. Repeat it in a fresh Codex session in each checkout being verified, including a sibling ticket worktree.

- Report Context7, Playwright and OpenRouter individually as available or unavailable, based on the live tool catalog in that session. Configuration in `.codex/config.toml` alone cannot establish availability. Use read-only tool discovery, without invoking paid tools or passing athlete data.
- If a required server is absent or its discovery fails, block only the dependent operation and continue unrelated work. For Context7, restore the Context7 integration and restart Codex before library/API work. For Playwright, restore the Playwright MCP registration and runtime in Codex before browser or parity work. For OpenRouter, restore the project MCP registration if missing, have the owner authorize the registered server in Codex if needed (`codex mcp login openrouter`), and restart the session before retrying required model or provider lookups. Follow the existing topic rules for documented fallbacks.
- Report only the server name, availability and applicable recovery steps. Never include raw connection errors, credentials, private configuration, environment variables or athlete data in the report. Do not sign in or change global configuration as part of the check.

## Guides

- [**.agents/rules/README.md**](.agents/rules/README.md) — Rules by topic (Python, tests, web, LLM, migrations, MCP, operability)
- [**.agents/skills/README.md**](.agents/skills/README.md) — Workflows (`/apply-ticket`, `/create-tickets`, `/update-docs`, `/tune-prompt`, `/design-screen`, `/implement-design`, etc.)
- [**docs/adr/README.md**](docs/adr/README.md) · [**docs/prd/README.md**](docs/prd/README.md) · [**docs/research/README.md**](docs/research/README.md) · [**docs/design/README.md**](docs/design/README.md) · [**docs/COMMANDS.md**](docs/COMMANDS.md)

## How work happens

- Tickets are GitHub Issues in `stanislawK/ai-trainer`. Create with `/create-tickets <scope>`; implement with `/apply-ticket <issue#>`.
- **Lightweight harness maintenance:** Before standard planning or resume, Codex automatically selects [codex-maintenance.md](.agents/skills/apply-ticket/references/codex-maintenance.md) and Antigravity selects [harness-maintenance.md](.agents/skills/apply-ticket/references/harness-maintenance.md) for eligible low-risk maintenance gated by the deterministic path checker (ADR-0035). Their explicit exceptions override the default gates below.
- **One ticket per worktree, one session per ticket** (ADR-0035, #366): `/apply-ticket <n>` runs in phases — **A** Plan (main), **B** Build (one subagent, or in-session fast-track for tiny `risk:low` non-UI tickets), **C** Verify & draft PR (main) — with `.acceptance/<n>/state.md` for resume. Never split one ticket across concurrent coding agents.
- **Gates (ADR-0001, ADR-0035):**
  - **Plan:** Posted on the issue and checked by `plan-critic` (same-vendor `"flash"` subagent on `risk:low`; cross-vendor `swarm` worker on the opposite vendor's top tier for `risk:high`, with subagent fallback). Human plan gate for `risk:high`, doc conflict, migration contract step, L size, or second critic fail. No product code before PASS.
  - **Acceptance:** UI tickets only — human click-through on `make start` (plus Design Studio parity when mocks exist) before PR opens. Non-UI tickets capture command output in the PR.
  - **Review:** On `risk:low`, one combined two-pass cross-vendor `swarm` worker runs both AC-skeptic checks and `code-reviewer` against `.acceptance/<n>/diff.patch` and `acs.md` (with subagent fallback). On `risk:high`, `ac-skeptic` (same-vendor subagent) and cross-vendor `code-reviewer` (`swarm` worker) run separately in parallel. Then open a **draft** PR; the owner reviews and merges. Use `/apply-ticket <n> --review` for PR comments. After first push, update by merge only — never rebase or force-push.
- **Branches:** Ticket branches are `<area>/<issue#>-<slug>`; doc-only work uses `docs/<slug>`. Never commit to, push to, or merge into `main` (ADR-0001).
- **Next tickets:** After opening a PR, run `make next-tickets` (`scripts/next_tickets.py`) and present the ready, parallel-safe tickets; never start one.
- **LLM tuning:** Prompt, model, router, or threshold changes go through `/tune-prompt <template-id>` (ADR-0034).
- Only a human sets a PRD to Approved or an ADR to Accepted.

## Stack (summary — full index in `docs/adr/README.md`)

- **Backend & data:** Python 3.14, uv, ruff, mypy `--strict`, pydantic-settings (ADR-0002); hexagonal layout in `src/ai_trainer/` (ADR-0003); PostgreSQL 18 + pgvector, SQLAlchemy 2 async, psycopg 3, expand/contract forward-only Alembic migrations gated by squawk (ADR-0004, ADR-0024); Google OAuth (Authlib) with server-side sessions and `ADMIN_EMAILS` admin rights (ADR-0005); `Clock` port (ADR-0014); in-process rate/model budgets, no Redis (ADR-0029).
- **Web & design:** FastAPI + Jinja2 + htmx 4 + daisyUI 5 (ADR-0012); Liquid Glass v4 themes (`trainer-dark` default, `mat-content`, `lg-*`, no glass on glass), Design Studio & Playwright parity (ADR-0019); structured choice cards for ambiguity (ADR-0015).
- **AI, MCP & knowledge:** OpenRouter via Pydantic AI v2 (ADR-0007); Router → specialists, prompt templates as `TemplateStr` files (ADR-0008, ADR-0026); Jev (`typesafe/jev-1.13`) behind `DecisionGatewayPort` for closed-set picks (ADR-0020); FastMCP 4 in-process tools (ADR-0010); Pydantic Evals + per-change smoke sets (ADR-0009, ADR-0034); private R2 (`obstore`) + `qwen/qwen3-embedding-8b` `vector(1024)` hybrid RRF knowledge base, staging tokens, separate `ingest` worker (ADR-0011, ADR-0033, ADR-0036).
- **Domain:** Sport plugins + `SportRegistry` owning per-sport activity tables (ADR-0006, ADR-0022, ADR-0032); conversations with 14-day retention (ADR-0021); venues & opt-in location matching (ADR-0027); AI onboarding & athlete profile (ADR-0028); exercise catalogue, media links & beginner how-tos (ADR-0031); one-shot machine photos & athlete machines (ADR-0037); crags/grades (ADR-0016); geo lookup Proposed (ADR-0017).
- **Quality & ops:** pytest TDD with 100% line coverage on touched modules (ADR-0013); `llm_calls` accounting + OTel/Grafana Alloy/Grafana Cloud (ADR-0018, ADR-0030); Hetzner + Caddy + Cloudflare, owner-triggered `v*` tag releases, age backups to R2 (ADR-0023); parallel agent delivery (ADR-0035).

## Core commands (full catalog in `docs/COMMANDS.md`)

```bash
uv sync && make check                         # install; run full CI check locally
make test-fast                                # inner TDD loop (unit + integration, -x)
make test-ops                                 # ops/scripts tests (no DB needed)
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports
make squawk                                   # lint new migration SQL (ADR-0024)
uv run python scripts/generate_openapi.py     # regenerate docs/api/openapi.json
make start                                    # dev stack + live CSS reload on :8000
make design-studio                            # local Design Studio on :8010 (ADR-0019)
make worktree issue=<n>                       # or: make antigravity-worktree issue=<n>
make worktree-prune                           # prune merged ticket worktrees + DBs
make next-tickets                             # list ready, parallel-safe tickets (ADR-0035)
uv run ai-trainer-evals smoke <set-id>|--all  # per-change LLM smoke sets (real models, costs cents)
```

## Non-negotiables

- `user_id` comes only from the authenticated session; every query is user-scoped. The one exception is the knowledge staging routes, where it comes from an admin token re-checked against `ADMIN_EMAILS` on every request (ADR-0036).
- Access is approval-gated: new accounts are `pending` until an admin activates them, and admin rights come from `ADMIN_EMAILS` — never from the database. A sign-in with a listed, verified email always ends `active` (ADR-0005).
- No real LLM calls in pytest.
- No prompt text in Python string literals outside tests (ADR-0008). An MCP tool's description is its docstring, which isn't a prompt template (ADR-0010).
- Secrets live only in `.env`.
- AI-made data changes are drafts the user confirms. This covers the athlete's own data; shared catalogue text a model writes (ADR-0031's beginner how-to) and a picture drawn on the card are labelled and flaggable instead. Knowledge sources from an agent or a token are `proposed` until an admin approves them (ADR-0036).
- The clock is a port: no `datetime.now()` outside its adapter, and stored time is UTC (ADR-0014).
- Ambiguity is a choice card with concrete options, never a free-text question (ADR-0015).
- External lookups are cached and attributed, and carry no user data — only a route, crag or place name (ADR-0016).
- Europe first: metric units and the European grade scales (French, Font, UIAA, Polish/Kurtyka) must work. Imperial units and American grades (V, YDS) are best effort, and a gap in them never blocks a ticket, a prompt promotion or a release. Default to metric when unsure (PRD 0008 G15).
- A gym grade is never converted on its own: a bouldering gym's "6" is not 6A. A device position is read only with the athlete's consent, used for one gym match, and never stored, logged, sent to a model or sent out (ADR-0027).
- Look up library APIs with context7 (`.agents/rules/context7.md`) before using them. Several libraries here are newer than most training data: htmx 4, Pydantic AI v2, FastMCP.
- Facts about OpenRouter models, upstreams, prices and live latency come from the OpenRouter MCP server (`.agents/rules/openrouter-mcp.md`), never from memory. Its paid tools run only when the owner asks, and never with athlete data.
- Only stable/GA OpenRouter model IDs are used outside `/tune-prompt` experiments — no preview or beta models in default `Settings`.
- Jev only picks, wherever that helps: it classifies, routes, gates, scores or fills a closed-set draft field the athlete confirms. It never writes text, open values or arithmetic. It runs through the decision gateway with a pinned version, question sets as files, thresholds from evals and feedback (ADR-0034), and a fallback. Its state never carries user identity.
- UI is built from its Claude Design mock with `/implement-design`; custom CSS lives only in the daisyUI theme and the glass utilities (ADR-0019).
- Production data is never deleted by a change: migrations are expand/contract and forward-only, and a contract step is its own owner-approved ticket (ADR-0024).
- A machine photo is read once and never stored, logged or traced, and its metadata is stripped first (ADR-0037).
- Only the owner releases: agents never create or push tags, approve a deployment, call deployment APIs, or connect to the production host (ADR-0023).

## Status

Production is live, so production data is never deleted (ADR-0024). Current Approved PRDs: **PRD 0014 (v1.5)** and **PRD 0013 (v1.4)** — full history in `docs/prd/README.md`. Accepted ADRs: `0001–0016`, `0018–0037` (`0017` stays Proposed). Run `make next-tickets` for the live queue; real chats live in `evals/field/`.
