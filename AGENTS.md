# ai-trainer

An AI training companion for amateur athletes (climbing, gym, cycling). Document-driven, AI-first, TDD.

## Before any work

1. Read `docs/prd/README.md` and the current PRD it links.
2. Read `docs/adr/README.md` and every ADR relevant to the task.
3. Follow the matching `.agents/rules/` (they load automatically for matching paths/topics) and `.agents/skills/` (see guides below). Note: `CLAUDE.md` and `.claude/` are kept intact for Claude Code.

Docs outrank chat. If a request contradicts an Accepted ADR or the Approved PRD, or needs a decision no doc records, stop and propose a doc change with `/update-docs`. Never leave a product or stack decision only in chat.

## Guides & configuration

- [**.agents/rules/README.md**](.agents/rules/README.md) — Rules by topic; loaded automatically when editing files in their scope (Python, tests, web, LLM, migrations, etc.)
- [**.agents/skills/README.md**](.agents/skills/README.md) — Structured workflows for docs, tickets, evals, routes, tools, sports and design (invoke with `/skill-name`)
- [**docs/research/README.md**](docs/research/README.md) — Cited findings from trusted sources; read the document a ticket references (MCP, knowledge base, hybrid search) before implementing it
- [**docs/design/README.md**](docs/design/README.md) — Claude Design projects, the screen → template → ticket map, and the design brief

## How work happens

- Tickets are GitHub Issues in `stanislawK/ai-trainer`. Create them with `/create-tickets <scope>`; implement one with `/apply-ticket <issue#>`.
- One ticket per worktree, one agent session per ticket (ADR-0035, #366). Run `/apply-ticket <n>` in three phases: plan in the main session, build in one subagent, verify and PR back in the main session. `.acceptance/<n>/state.md` records phase progress so `/apply-ticket <n>` can resume cleanly. Create `../ai-trainer-<n>` with its own database (`make worktree issue=<n>`) and operate inside it. After the owner replies "merged", run `make worktree-prune` from the main checkout. Tickets run in parallel, one session each; one ticket is never split across concurrent agents.
- Gates (ADR-0001 as amended by ADR-0035):
  - **Plan.** The plan is posted on the issue and checked by `plan-critic` (same-vendor subagent for `risk:low`, cross-vendor `swarm` worker on the opposite vendor's top tier for `risk:high`, with subagent fallback). A human plan gate is added for `risk:high`, a doc conflict, a migration contract step, or a second failed check. No product code before it passes.
  - **Acceptance.** UI tickets only: a human tries the change on `make start` served from the ticket's worktree, following the agent's step-by-step script and opening any screenshots under `.acceptance/<issue#>/`, before the PR opens. Other tickets list their commands and output in the PR.
  - **Review.** The `ac-skeptic` subagent and a cross-vendor `code-reviewer` (`swarm` worker on a risk-tiered opposite-vendor model, with subagent fallback) in parallel, then a **draft** PR. The owner reviews, marks it ready and merges. `/apply-ticket <n> --review` answers review comments. After the first push the branch is updated by merge, never rebase or force push.
- Every change goes on its own branch and reaches `main` only through a PR a human merges. Ticket branches are `<area>/<issue#>-<slug>`; doc-only work without an issue uses `docs/<slug>`. Never commit to, push to or merge into `main` (ADR-0001).
- After opening a PR, the agent suggests every ready ticket that can run in parallel with the work in flight, with its model, without being asked; it never starts one.
- Prompt, model, router or threshold changes go through `/tune-prompt <template-id>`: update the smoke set, pass it, show the run in the draft PR (ADR-0034).
- Only a human sets a PRD to Approved or an ADR to Accepted.

## Stack

Locked by the ADRs cited below; `docs/adr/README.md` carries each ADR's current status. Changing any of it means changing its ADR through `/update-docs` — never a decision in chat.

- Python 3.14, uv, ruff, mypy `--strict`, pydantic-settings — ADR-0002
- Hexagonal architecture in `src/ai_trainer/` — ADR-0003
- PostgreSQL 18 + pgvector, SQLAlchemy 2 async + psycopg 3, Alembic — ADR-0004
- Google OAuth (Authlib) with server-side sessions — ADR-0005
- Sport plugins + `SportRegistry` — ADR-0006
- OpenRouter through Pydantic AI v2 — ADR-0007
- Router → specialists; prompt templates as `TemplateStr` files; a question goes to its sport's answer specialist when Jev's `question_sport`, else the conversation's latest answer (2026-11-30), else the athlete's only sport names one with a template, otherwise "not yet" — ADR-0008
- Pydantic Evals — ADR-0009
- FastMCP 4 tools, in-process first — ADR-0010
- Knowledge base on pgvector with hybrid search — ADR-0011
- FastAPI + Jinja2 + htmx 4 + daisyUI 5 — ADR-0012
- pytest TDD, 100% coverage on touched modules — ADR-0013
- `Clock` port, user timezone, session continuity — ADR-0014
- Structured clarification and the choice card — ADR-0015
- External route and crag reference data, grade conversion — ADR-0016
- Geographic lookup, provider deferred to an M5 spike — ADR-0017
- `llm_calls` accounting in Postgres; OpenTelemetry over OTLP, backend from settings — ADR-0018
- Liquid Glass daisyUI themes (`trainer-dark` default), glass utilities, Claude Design / Design Studio handoff and Playwright parity; new elements use Liquid Glass v4 (`mat-content` content, `lg-*` controls, no glass on glass) — ADR-0019
- Jev decision model (`typesafe/jev-1.13` on OpenRouter, via Pydantic AI `TypeSafeModel`) behind `DecisionGatewayPort`, the default for any step that only picks (classify, route, gate, score, a closed-set draft field) — ADR-0020
- Conversations, prompt history per conversation, 14-day retention with a purge CLI — ADR-0021
- Training-session tables: `training_sessions`, `training_session_sources`, `session_drafts`, `clarifications` — ADR-0022
- Hetzner + Caddy behind Cloudflare (Full strict, AOP); `v*` tag → attested GHCR image → owner-approved `production` environment → pull-based deploy; age-encrypted backups to R2 — ADR-0023
- Expand/contract, forward-only migrations gated by squawk and an upgrade-with-data test — ADR-0024
- LLM latency plan: model, upstream routing, reasoning effort and timeouts per template from `Settings`, picked on measured latency, cost and evals; follow-up logs routed by the conversation's sport — ADR-0026
- Per-athlete venues with their own gym grading, never converted without the athlete's mapping; opt-in device location matched against a bulk-imported OpenStreetMap gym directory — ADR-0027
- Athlete profile (`athlete_profiles`, `sport_profiles`) built by AI onboarding: one prompt template per step read in the background, durable `onboarding_answers`, a summary that catches up and is the only write; Jev picks only each goal's `kind` (`goal_kind`), confirmed on the summary (#618 amendment, built in M2f); a season named maps to its first month in code (#624) — ADR-0028
- In-process request and model-call limits: sign-in routes by `CF-Connecting-IP`, the knowledge token routes by token and their failed authentications by that same address, other requests by session cookie, text and decision calls, and the exercise card's picture calls (#640), sharing one per-user budget; no Redis — ADR-0029
- Production telemetry through one pinned Grafana Alloy container to Grafana Cloud: app OTLP, container and journal logs, host, Caddy and Postgres metrics; JSON logs with trace and request IDs; dashboards and alerts as JSON in `deploy/grafana/`, imported by the owner — ADR-0030
- Exercise catalogue (`exercises`, `exercise_texts`, `exercise_aliases`) imported from a pinned dataset commit; gym names resolved history first, then a best-effort catalogue shortlist (trigram, and behind `EXERCISE_SEARCH_ENABLED` the catalogue's search by meaning, #429) plus Jev, then the exercise card; media linked per catalogue exercise, pictures generated from a text-model brief, on purpose by an admin, or once on the card when an exercise has none, Jev-checked, shown labelled and hidden when flagged (#640); a beginner how-to written by a text model from the catalogue text the first time a card shows the exercise, checked by Jev before it is stored, stored shared in `exercise_simple_texts`, labelled, and hidden when flagged; each exercise's `category` (strength, cardio, stretching, mobility, class) set at import, never by a model (#618 amendment, built in M2f) — ADR-0031
- A sport owns its activity tables (`gym_exercise_entries`, `gym_sets`, `athlete_bands`), written on confirm through the plugin's `ActivityStore`; drafts stay JSONB; gym sets hold distance with time (pace computed in code, never stored), machine settings and circuit rounds, never estimated (#618 amendment, built in M2f); effort word → RPE in code, class time on entry and session (#622) — ADR-0032
- Knowledge uploaded by admins at `/admin/knowledge` to a private R2 bucket behind `ObjectStoragePort` (`obstore`, versitygw under `make start`); `qwen/qwen3-embedding-8b` embeddings at `vector(1024)`, pinned to one upstream; hybrid `search_knowledge` with reciprocal rank fusion — ADR-0033
- Knowledge at scale: papers by PMC ID (JATS from PMC's Cloud Service) and files staged by presigned PUT, through staging-only admin tokens on `/api/admin/knowledge/` and the `/stage-knowledge` skill; agents and tokens only *propose* sources, an admin approves them in bulk; structured licence fields with an admit list (the app is non-commercial), which a form upload may leave to a deterministic match on its front matter: the source waits as `detecting` while the `ingest` container reads it for its licence only, then as `proposed` until the admin confirms it (#454 amendment); one internal document model and chunker over lxml, pypdf and webvtt-py, no model-made enrichment; ingestion in its own `ingest` container; `gym.answer` cites through `cite_sources`, keeping only passages its run's search returned, with the sources saved on the reply in `chat_messages.sources` (#428 amendment) — ADR-0036
- Lean evals: per-change smoke sets from `evals/field/` transcripts, code-graded and run once; full runs on demand; safety and `exercise.simple_howto`'s cues always judged; content-free `feedback_events` — ADR-0034
- Parallel agent delivery: `model:`/`risk:` labels per ticket, a checklist plan critic (cross-vendor `swarm` worker on `risk:high`, human plan gate only for `risk:high`), the acceptance gate for UI tickets only, cross-vendor Phase C `code-reviewer` (`swarm` worker with subagent fallback) alongside `ac-skeptic`, draft PRs as the review gate, one worktree and database per ticket, run from its own agent session — ADR-0035
- Machine photos: `POST /c/{id}/photos` (2 MB Caddy cap), re-encoded with Pillow and read once by `gym.machine_read` on glm-5.3-flash at low effort through image inputs on `LlmGatewayPort`, then dropped; the athlete's machines in `athlete_machines` (one per athlete across gyms) linked from `gym_exercise_entries.athlete_machine_id`; resolution machine first with Jev's `machine_pick`; progress per machine; a ZDR upstream preferred, not required — ADR-0037

## Commands (available once M0 lands)

```
uv sync                          # install
uv run pytest                    # tests, in parallel (pytest-xdist -n auto); add -n 0 for a serial run
uv run ruff check . && uv run ruff format --check .
uv run mypy                      # strict type check
uv run lint-imports              # layer-boundary check (ADR-0003)
make squawk                      # squawk on the SQL of migration revisions new since origin/main (ADR-0024)
uv run python scripts/generate_openapi.py   # regenerate docs/api/openapi.json (never hand-edit it)
docker compose up -d             # app + postgres
make start                       # dev loop: app + postgres with uvicorn --reload and a live Tailwind CSS rebuild over src/ (foreground)
make design-studio               # local Design Studio on :8010 (ADR-0019)
make worktree issue=<n>          # ticket <n> in ../ai-trainer-<n> on <area>/<n>-<slug> with its own migrated database ai_trainer_wt<n> (ADR-0035)
make antigravity-worktree issue=<n>   # init an Antigravity New Worktree checkout in place: <area>/<n>-<slug>, .env, migrated ai_trainer_wt<n>, uv sync
make worktree-rm issue=<n>       # remove that worktree and drop its database; refuses on uncommitted changes, keeps the branch
make worktree-prune              # remove every ticket worktree whose PR is merged, with its database and branch (#366)
make stack-owner                 # which checkout `make start` serves: none, self, or other <path> (exit 3)
make cloud-init-check             # validate deploy/cloud-init.yaml with Debian 13's cloud-init (deploy/RUNBOOK.md provisions the host; owner only)
make alloy-check                 # alloy fmt --test + validate on deploy/alloy/config.alloy with the pinned image; config=<file> checks another (ADR-0030)
make backup-check                # round-trip deploy/backup.sh and the restore drill against the `make start` database with a throwaway age key (ADR-0023, #223, #224)
make smoke-setup && make smoke-up   # compose.prod.yaml locally behind Caddy with test certificates (README "Production smoke run"); `make smoke-down` stops it
make alerts-import && make smoke-probe   # deploy/grafana/alerts.json into the local otel-lgtm, plus the health-check stand-in (#277); never against Grafana Cloud (ADR-0030)
git tag v0.1.0 && git push origin v0.1.0   # release, owner only (ADR-0023): starts release.yml; agents never tag (README "Releasing")
gh run watch                     # release, owner only: the run waits at `release`; approve in Actions → Review deployments → production
gh api repos/stanislawK/ai-trainer/deployments   # release, owner only: the approved run's deployment, payload = digest, status queued
uv run alembic upgrade head      # migrations
uv run ai-trainer purge-conversations   # delete conversations past CONVERSATION_RETENTION_DAYS (ADR-0021)
uv run ai-trainer llm-debug-report [--since <ISO time>]   # summarize LLM_DEBUG_LOG lines per template (ADR-0018)
uv run ai-trainer import-exercises   # upsert the exercise catalogue from the dataset commit pinned in Settings; a second run changes nothing (ADR-0031)
uv run ai-trainer backfill-gym-sessions   # write gym sessions logged before the typed tables into them, payloads untouched; a second run writes nothing (ADR-0032)
uv run ai-trainer feedback-report [--since <ISO time>]   # counts of the content-free feedback events per kind, template and field; "no feedback events" when empty (ADR-0034)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py list   # production's covered knowledge sources through the admin-token route, as JSON; exit 3 with no token set; used by /research-knowledge (ADR-0036, #459)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-pmc <manifest.json>   # stage papers by PMC ID as `proposed` sources (20 per request); prints each ID's result; used by /stage-knowledge (ADR-0036, #464)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-file <template.json> <file>   # stage one file, PUT its bytes from disk to the presigned link, register it; never approves, deletes or re-ingests (ADR-0036, #464)
uv run ai-trainer storage-check   # put, read back and delete a probe object in the configured uploads bucket, check it refuses an anonymous read, and try a short presigned link; with `MEDIA_PUBLIC_BASE_URL` set it also reads a media probe without credentials; `make storage-check` runs it on `make start` with no R2 account (ADR-0033, #553)
uv run ai-trainer ingest-worker [--once]   # ingest `uploaded` knowledge sources outside the web process: read, chunk, embed (real OpenRouter calls), store; the `ingest` container runs it in both compose files, so `make start` needs no command; `make ingest-once` drains by hand (ADR-0036, #462)
uv run ai-trainer rebuild-knowledge-index [--memory-mb N]   # REINDEX CONCURRENTLY the chunks' HNSW index after a bulk load at a raised maintenance_work_mem (64 to 256), reset afterwards; `make rebuild-knowledge-index [mb=]` on `make start` (ADR-0036, #462)
uv run ai-trainer generate-exercise-picture "<name>" [--out <dir>] [--store] [--admin <email>]   # one catalogue exercise's brief and picture into <dir> for an admin, and with --store the picture uploaded to the media bucket as a stored asset with a `suggested` link (#535; needs --out or --store, and OBJECT_STORAGE_MEDIA_BUCKET for --store); real OpenRouter calls under IMAGE_GENERATION_SPEND_CAP_USD, outside the per-user budget; costs money, run on purpose (ADR-0031, #533)
uv run ai-trainer import-wger-pictures [--limit N] [--admin <email>]   # wger's authored pictures into the media bucket as `suggested` links on the catalogue exercise Jev picks from a catalogue-only trigram shortlist (at EXERCISE_PICK_THRESHOLD; otherwise unmatched); real Jev calls, costs cents, `llm_calls` rows under the admin (listed in ADMIN_EMAILS, active; default the one entry), bounded by --limit; skips no author, unknown licence and known sha256, so a second run stores nothing; `make import-wger-pictures [limit=] [admin=]` on `make start` (ADR-0031, #552, #555)
make search-knowledge q="<question>" [sport=gym]   # call search_knowledge as the seeded dev user, print its ToolResult; one real embedding call (ADR-0036, #424)
make latency-scenario [sport=gym]   # replay the latency scenario on `make start`, p50/p95 per log turn (ADR-0026; costs money); sport=gym exercises gym naming (ADR-0031)
uv run playwright install chromium   # one-time browser download for e2e
uv run pytest tests/e2e -n 0     # e2e specs, serial (needs `docker compose up`; excluded from `uv run pytest`)
uv run ai-trainer-evals run <template-id> [--version N] [--promote]   # full eval run at the app's version; only --promote writes the baseline (costs money — run on purpose)
uv run ai-trainer-evals smoke <set-id>|--all   # the cheap per-change smoke sets in evals/smoke/ (still real models, costs cents; known_gaps list a failing case with its ticket)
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

M0 is complete: #2–#17, the design foundation #36–#44 with its fixes #58–#59, and the `make start` dev loop #62–#64 are merged. PRD 0014 (v1.5: machine photos read once and never kept, the athlete's machines across gyms, progress per machine, B47–B50, F25, M2p after M2f) is Approved, together with PRD 0013 (v1.4: gym widened to stretching, mobility, classes, cardio machines and circuits, goal kinds and answers that weigh goals and limits, B41–B46, M2f after M2g), on 2026-11-30. They supersede PRD 0012 (v1.3: a non-commercial side project, G17; exercise media embedded from where it is published, F24, G16), which superseded PRD 0011 (v1.2: gym first, gym answers from the athlete's history B40, the new delivery order), which superseded PRD 0010 (v1.1: gym exercises B37–B39, F23, F24; a sport's own tables, G4; lean evals, G6; admin knowledge upload, B7), which superseded PRD 0009 (v1.0: the install card in the chat and Add to home screen in Settings, F22, M1h), which superseded PRD 0008 (v0.9: Europe first, metric units and European grades as the bar, G15), which superseded PRD 0007 (v0.8: AI onboarding and the onboarding part of the athlete profile, M1o), which superseded PRD 0006 (v0.7: gyms and the location check, never approved on its own) and PRD 0005 (v0.6: the logging response-time bound G14), which superseded PRD 0004 (v0.5: conversations, retention, a hosted POC), which superseded PRD 0003 (v0.4, sport inference and the sport glyph on replies), PRD 0002 and PRD 0001. Accepted ADRs: 0001–0016, 0018–0037. ADR 0017 stays Proposed until their milestones. The Claude Design design system and screens exist ([docs/design/README.md](docs/design/README.md)). The M1 skeleton decisions are recorded in ADR-0005, ADR-0006 and ADR-0008. M1a, M1, M1o, M1h, M1e and M1z have no open tickets, and production is live, so its data is never deleted (ADR-0024). M1g's close-out is open: #415, #431. Next, in PRD 0014's order: M2q Gym answers (#421) and M3 Know it (#420, #422–#429; its build tickets follow the blockers on each ticket, and #428 also waits for #421), with M2m's research #416 alongside. #422 (the admin upload page) is merged; ADR-0036 (ingestion at scale) is Accepted, so #423–#427 are re-read against it and its new tickets come from `/create-tickets`. Then M2g Gym history, M2f Fitness and mobility, M2p Machine photos (its spike first), M2a, M2b and the rest of M2. Real chats are kept in `evals/field/`.
