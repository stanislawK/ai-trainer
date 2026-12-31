# ai-trainer

An AI training companion for amateur athletes (climbing, gym, cycling). Document-driven, AI-first, TDD.

## Before any work

1. Read `docs/prd/README.md` and the current PRD it links.
2. Read `docs/adr/README.md` and every ADR relevant to the task.
3. Follow the matching `.claude/rules/` (they load automatically for matching paths) and skills (see guides below).

Docs outrank chat. If a request contradicts an Accepted ADR or the Approved PRD, or needs a decision no doc records, stop and propose a doc change with `/update-docs`. Never leave a product or stack decision only in chat.

## Guides & configuration

- [**.claude/RULES.md**](.claude/RULES.md) — Rules by topic; loaded automatically when editing files in their scope (Python, tests, web, LLM, migrations, etc.)
- [**.claude/skills/README.md**](.claude/skills/README.md) — Structured workflows for docs, tickets, evals, routes, tools, sports and design (invoke with `/skill-name`)
- [**docs/adr/README.md**](docs/adr/README.md) · [**docs/prd/README.md**](docs/prd/README.md) · [**docs/COMMANDS.md**](docs/COMMANDS.md) — every ADR and PRD with its status, and the full command catalog
- [**docs/research/README.md**](docs/research/README.md) — Cited findings from trusted sources; read the document a ticket references (MCP, knowledge base, hybrid search) before implementing it
- [**docs/design/README.md**](docs/design/README.md) — Claude Design projects, the screen → template → ticket map, and the design brief

## How work happens

- Tickets are GitHub Issues in `stanislawK/ai-trainer`. Create them with `/create-tickets <scope>`; implement one with `/apply-ticket <issue#>`.
- **Lightweight harness maintenance:** Before standard planning or resume, automatically select `.claude/skills/apply-ticket/references/harness-maintenance.md` for eligible low-risk maintenance gated by `scripts/harness_maintenance.py` (ADR-0035). Its explicit exceptions override the default gates below.
- One ticket per worktree, one Claude tab per ticket, all in the main VS Code window (ADR-0035, #366). Open a tab (new tabs start on Sonnet; `/model opus` for a `model:opus` ticket), run `/apply-ticket <n>`. It runs in three phases: plan in the tab, build in one subagent on the ticket's model, verify and PR back in the tab. `.acceptance/<n>/state.md` lets `/clear` happen at any point, and `/apply-ticket <n>` resumes. The agent enters the ticket's worktree (`EnterWorktree`) wherever `git worktree list` shows it, or creates `../ai-trainer-<n>` with its own database (`make worktree`). After the owner replies "merged" it leaves and runs `make worktree-prune`. Tickets run in parallel, one tab each; one ticket is never split across concurrent agents.
- Gates (ADR-0001 as amended by ADR-0035):
  - **Plan.** The plan is posted on the issue and checked by the `plan-critic` agent. A human plan gate is added for `risk:high`, a doc conflict, a migration contract step, a plan over its cost budget, or a second failed check. No product code before it passes.
  - **Automated review.** The plan's real run when it names one (over 2 minutes: a smoke run now, the full run after the rebase), then the `ac-skeptic` agent and a local `/code-review medium`.
  - **Acceptance.** UI tickets only: a human tries the change on `make start` served from the ticket's worktree, following the agent's step-by-step script and opening any screenshots under `.acceptance/<issue#>/`, before the PR opens. Code changed at the gate is reviewed once more. Other tickets list their commands and output in the PR.
  - **Review.** A **draft** PR. The owner reviews, marks it ready and merges. `/apply-ticket <n> --review` answers review comments. After the first push the branch is updated by merge, never rebase or force push.
- Every change goes on its own branch and reaches `main` only through a PR a human merges. Ticket branches are `<area>/<issue#>-<slug>`; doc-only work without an issue uses `docs/<slug>`. Never commit to, push to or merge into `main` (ADR-0001).
- After opening a PR, the agent suggests every ready ticket that can run in parallel with the work in flight, with its model, without being asked; it never starts one.
- Prompt, model, router or threshold changes go through `/tune-prompt <template-id>`: update the smoke set, pass it, show the run in the draft PR (ADR-0034).
- Only a human sets a PRD to Approved or an ADR to Accepted.

## Stack (summary — full index in `docs/adr/README.md`)

Locked by the ADRs cited below; `docs/adr/README.md` carries each ADR's current status. Changing any of it means changing its ADR through `/update-docs` — never a decision in chat. This is a summary: read the cited ADR's Decision and Consequences before working in its area.

- **Backend & data:** Python 3.14, uv, ruff, mypy `--strict`, pydantic-settings (ADR-0002); hexagonal layout in `src/ai_trainer/` (ADR-0003); PostgreSQL 18 + pgvector, SQLAlchemy 2 async, psycopg 3, expand/contract forward-only Alembic migrations gated by squawk (ADR-0004, ADR-0024); Google OAuth (Authlib) with server-side sessions and `ADMIN_EMAILS` admin rights (ADR-0005); `Clock` port (ADR-0014); in-process rate/model budgets, no Redis (ADR-0029).
- **Web & design:** FastAPI + Jinja2 + htmx 4 + daisyUI 5 (ADR-0012); Liquid Glass v4 themes (`trainer-dark` default, `mat-content`, `lg-*`, no glass on glass), Claude Design handoff and Playwright parity (ADR-0019); structured choice cards for ambiguity (ADR-0015).
- **AI, MCP & knowledge:** OpenRouter via Pydantic AI v2 (ADR-0007); Router → specialists, prompt templates as `TemplateStr` files (ADR-0008, ADR-0026); Jev (`typesafe/jev-1.13`) behind `DecisionGatewayPort` for closed-set picks (ADR-0020); FastMCP 4 in-process tools (ADR-0010); Pydantic Evals + per-change smoke sets (ADR-0009, ADR-0034); private R2 (`obstore`) + `qwen/qwen3-embedding-8b` `vector(1024)` hybrid RRF knowledge base, staging tokens, separate `ingest` worker (ADR-0011, ADR-0033, ADR-0036).
- **Domain:** Sport plugins + `SportRegistry` owning per-sport activity tables (ADR-0006, ADR-0022, ADR-0032); conversations with 14-day retention (ADR-0021); venues & opt-in location matching (ADR-0027); AI onboarding & athlete profile (ADR-0028); exercise catalogue, media links & beginner how-tos (ADR-0031); one-shot machine photos & athlete machines (ADR-0037); training plans with versioned drafts and a daily spend cap (ADR-0043); crags/grades (ADR-0016); geo lookup Proposed (ADR-0017).
- **Quality & ops:** pytest TDD with 100% line coverage on touched `src/` and `scripts/` modules (ADR-0013); `llm_calls` accounting + OTel/Grafana Alloy/Grafana Cloud (ADR-0018, ADR-0030); Hetzner + Caddy + Cloudflare, owner-triggered `v*` tag releases, age backups to R2 (ADR-0023); parallel agent delivery (ADR-0035).

## Core commands (full catalog in `docs/COMMANDS.md`)

```bash
uv sync && make check                         # install; run full CI check locally
make test-fast                                # inner TDD loop (unit + integration, -x)
make test-ops                                 # ops/scripts tests (no DB needed)
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports
make squawk                                   # lint new migration SQL (ADR-0024)
uv run python scripts/generate_openapi.py     # regenerate docs/api/openapi.json (never hand-edit it)
make start                                    # dev stack + live CSS reload on :8000
make worktree issue=<n>                       # ticket <n> in ../ai-trainer-<n> with its own database
make worktree-prune                           # prune merged ticket worktrees + DBs
make next-tickets                             # list ready, parallel-safe tickets (ADR-0035)
uv run ai-trainer-evals smoke <set-id>|--all --max-usd <USD>  # per-change LLM smoke sets (real models, costs cents)
```

Release commands (`git tag`, the `production` approval, deployment APIs) are the owner's alone; agents never run them (ADR-0023).

## Non-negotiables

- `user_id` comes only from the authenticated session; every query is user-scoped. The exceptions are the knowledge staging routes (ADR-0036) and scoped read-only bearer tokens for diagnostics and self-chat export (ADR-0038), where it comes from a distinct admin token re-checked for `active` and `ADMIN_EMAILS` on every request (no user identifiers in ops responses, owner-only for chat export).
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
- Look up library APIs with context7 (`.claude/rules/context7.md`) before using them. Several libraries here are newer than most training data: htmx 4, Pydantic AI v2, FastMCP.
- Facts about OpenRouter models, upstreams, prices and live latency come from the OpenRouter MCP server (`.claude/rules/openrouter-mcp.md`), never from memory. Its paid tools run only when the owner asks, and never with athlete data.
- Only stable/GA OpenRouter model IDs are used outside `/tune-prompt` experiments — no preview or beta models in default `Settings`.
- Jev only picks, wherever that helps: it classifies, routes, gates, scores or fills a closed-set draft field the athlete confirms. It never writes text, open values or arithmetic. It runs through the decision gateway with a pinned version, question sets as files, thresholds from evals and feedback (ADR-0034), and a fallback. Its state never carries user identity.
- UI is built from its Claude Design mock with `/implement-design`; custom CSS lives only in the daisyUI theme and the glass utilities (ADR-0019).
- Production data is never deleted by a change: migrations are expand/contract and forward-only, and a contract step is its own owner-approved ticket (ADR-0024).
- A machine photo is read once and never stored, logged or traced, and its metadata is stripped first (ADR-0037).
- Only the owner releases: agents never create or push tags, approve a deployment, call deployment APIs, or connect to the production host (ADR-0023). ADR-0038 scopes agent production reads to three `GET`-only channels with no host, database, or write credential.

## Status

Production is live, so production data is never deleted (ADR-0024). Current Approved PRD: **PRD 0019 (v1.11)** — full history in `docs/prd/README.md`. Accepted ADRs: `0001–0016`, `0018–0040`, `0042`, `0043` (`0017` stays Proposed; `0041` superseded by `0042`). Run `make next-tickets` for the live queue; real chats live in `evals/field/`.
