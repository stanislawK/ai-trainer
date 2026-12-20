# ai-trainer

An AI training companion for amateur athletes (climbing, gym, cycling). Document-driven, AI-first, TDD.

## Before any work

1. Read `docs/prd/README.md` (current PRD) and `docs/adr/README.md` (relevant ADRs) — read only the sections cited by the task, not whole files.
2. Read the [skill index](.agents/skills/README.md) for rule selection by path and topic, worktree delivery and the current provider’s conditional references. Repeat rule selection as new paths or topics emerge. Antigravity retains its automatic triggers. `CLAUDE.md` and `.claude/` stay intact for Claude Code.
3. Docs outrank chat. If a request contradicts an Accepted ADR or Approved PRD, or needs an undocumented decision, propose a doc change with `/update-docs`. Never leave a product or stack decision only in chat.

## Guides

- [**.agents/rules/README.md**](.agents/rules/README.md) — Rules by topic (Python, tests, web, LLM, migrations, MCP, operability)
- [**.agents/skills/README.md**](.agents/skills/README.md) — Workflows (`/apply-ticket`, `/create-tickets`, `/update-docs`, `/tune-prompt`, `/design-screen`, `/implement-design`, etc.)
- [**docs/adr/README.md**](docs/adr/README.md) · [**docs/prd/README.md**](docs/prd/README.md) · [**docs/research/README.md**](docs/research/README.md) · [**docs/design/README.md**](docs/design/README.md) · [**docs/COMMANDS.md**](docs/COMMANDS.md)

## How work happens

- Deliver GitHub issues in `stanislawK/ai-trainer` with `/apply-ticket <issue#>` and create them with `/create-tickets <scope>`. One ticket per worktree and session, one builder at a time (ADR-0035). Resume from `.acceptance/<n>/state.md`.
- Follow the [shared delivery gates and provider routing](.agents/skills/README.md) for planning, maintenance classification, building, review and acceptance. Open a draft PR for the owner and list the ready parallel-safe tickets. Never start the next ticket automatically.
- Branches are `<area>/<issue#>-<slug>` or `docs/<slug>` for doc-only work. Never commit to, push to, or merge into `main`. After first push update by merge only (ADR-0001).
- Prompt, model, router and threshold changes use `/tune-prompt <template-id>` (ADR-0034). Only a human sets a PRD to Approved or an ADR to Accepted.
- Stack and design decisions live in the [ADR index](docs/adr/README.md). Read the relevant entries and scoped rules before changes.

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
# Worktree setup: use the current provider in the skill index.
make worktree-prune                           # prune merged ticket worktrees + DBs
make next-tickets                             # list ready, parallel-safe tickets (ADR-0035)
uv run ai-trainer-evals smoke <set-id>|--all  # per-change LLM smoke sets (real models, costs cents)
```

## Non-negotiables

- `user_id` comes only from the authenticated session; every query is user-scoped. The one exception is the knowledge staging routes, where it comes from an admin token re-checked against `ADMIN_EMAILS` on every request (ADR-0036). Scoped read-only bearer tokens for diagnostics and self-chat export are proposed in ADR-0038 (distinct from staging tokens, `active` and `ADMIN_EMAILS` re-checked per request; no user identifiers in ops responses, owner-only for chat export).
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
- Only the owner releases: agents never create or push tags, approve a deployment, call deployment APIs, or connect to the production host (ADR-0023). ADR-0038 (Proposed) scopes agent production reads to three `GET`-only channels with no host, database, or write credential.

## Status

Production is live, so production data is never deleted (ADR-0024). Current Approved PRDs: **PRD 0014 (v1.5)** and **PRD 0013 (v1.4)** — full history in `docs/prd/README.md`. Accepted ADRs: `0001–0016`, `0018–0037` (`0017` and `0038` stay Proposed). Run `make next-tickets` for the live queue; real chats live in `evals/field/`.
