# ai-trainer

An AI training companion for amateur athletes (climbing, gym, cycling). Document-driven, AI-first, TDD.

## Status

Production is live. See [CLAUDE.md](CLAUDE.md#status) for the current status, run `make next-tickets` for the live queue, and see [docs/prd/README.md](docs/prd/README.md) and [docs/adr/README.md](docs/adr/README.md) for the product requirements and the architecture decisions that govern the stack.

## Continuous integration

Every pull request and every push to `main` runs four jobs side by side (see [`.github/workflows/ci.yml`](.github/workflows/ci.yml), ADR-0013). `static` runs `ruff check`, `ruff format --check`, `mypy --strict`, the import-boundary check (`import-linter`, ADR-0003), the OpenAPI snapshot drift check, squawk on the SQL of the branch's new migration revisions (ADR-0024) and the uv pins check. `test` runs `pytest` on `tests/unit`, `tests/integration` and `tests/migrations` against a real PostgreSQL/pgvector service container. `ops` runs the cloud-init and Alloy checks and `pytest tests/ops`. `e2e` builds and starts the full `docker compose` stack and runs the pytest-playwright specs in `tests/e2e/`. A pull request runs only the jobs its changed paths need: a first job, `changes`, maps them with [`scripts/ci_changes.py`](scripts/ci_changes.py), so a docs-only pull request skips all four (unless it touches `docs/COMMANDS.md`, `docs/api/openapi.json`, ADR-0013 or a file in `docs/prd/`, which tests or checks read) and a `src/`-only one skips `ops` (unless it touches a `src/` file the `ops` tests read), while a path no rule names runs everything and a push to `main` always runs every job (ADR-0013, #357). A last job, `ci`, fails when any of them failed or was cancelled, and passes when one was skipped; it is the one check a merge into `main` waits for. Pushes to other branches run nothing, since their pull request runs CI. Prompt evals never run here — they cost money and are triggered on demand, manually, through the separate `workflow_dispatch`-only [`.github/workflows/evals.yml`](.github/workflows/evals.yml) (ADR-0009).

This project is document-driven: PRDs and ADRs are the source of truth, not this file. If something here ever looks out of date, trust the docs and open a doc fix — see [docs/README.md](docs/README.md).

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) + Docker Compose v2
- [uv](https://docs.astral.sh/uv/) (for running the app or its tests outside a container)
- Python 3.14 (uv will install/manage this for you)

## Quick start

```bash
cp .env.example .env      # local-only defaults; never commit .env
```

Fill in `OPENROUTER_API_KEY` in `.env` — get one at [openrouter.ai/keys](https://openrouter.ai/keys); `Settings` requires it to start even before any LLM feature ships (ADR-0007).

Then set up Google sign-in (next section) — `Settings` refuses to start while any of its four keys is blank.

## Sign in with Google

The app signs in with Google only (ADR-0005). Every key below is required: `make start`, the test suite and every other command that builds `Settings` stop with an error naming the blank one (for example `GOOGLE_CLIENT_ID must not be blank`).

1. In [Google Cloud Console](https://console.cloud.google.com/), open **APIs & Services → OAuth consent screen**, and configure it: user type **External**, an app name and your email. While the app is in **Testing**, only the accounts listed under **Test users** can sign in — add every Google account you will use, admin and second account alike.
2. Open **APIs & Services → Credentials → Create credentials → OAuth client ID**, type **Web application**, with the authorized redirect URI `http://localhost:8000/auth/callback`.
3. Fill `.env`:
   - `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` from the client you just created;
   - `SESSION_SECRET_KEY` and `CSRF_SECRET_KEY` — two different values, each from `openssl rand -hex 32`;
   - `ADMIN_EMAILS` — your own Google email (comma-separated for more than one). A verified email in this list is `active` and an admin;
   - `PUBLIC_BASE_URL` — `http://localhost:8000` (already in `.env.example`; an origin with no path). A `.env` copied before #216 lacks it, and the app refuses to start naming the key.
4. Start the stack with `make start`, or restart it if it is already running: **`.env` is read only at startup**, so an edit does nothing until you restart.
5. Open **`http://localhost:8000`** — `localhost`, not `127.0.0.1`. Google matches the redirect URI exactly and the session cookie belongs to one host, so `127.0.0.1` fails with `redirect_uri_mismatch` or a state error — and the app answers any Host other than `PUBLIC_BASE_URL`'s with `400`. Click *Continue with Google*.

**Behind a proxy (ADR-0023).** The redirect URI sent to Google is always `PUBLIC_BASE_URL` plus `/auth/callback`, never built from the request, and only `PUBLIC_BASE_URL`'s host is accepted in the `Host` header. In production set it to `https://<your domain>` and register that `/auth/callback` on its own Google OAuth client. The image runs Uvicorn with `--proxy-headers`, which trusts `X-Forwarded-*` only from the addresses in the `FORWARDED_ALLOW_IPS` environment variable (default `127.0.0.1`): set it to the proxy's address or network, never `*`. The container health check (`scripts/healthcheck.py`) sends the `PUBLIC_BASE_URL` host itself, so it keeps passing.

Every sign-in re-checks `ADMIN_EMAILS` (ADR-0005): a listed, verified email always ends `active`, even if the account was `pending` or `disabled`. A second Google account (not listed) lands `pending`; an admin activates it at `http://localhost:8000/admin`. To lock an admin out for good, remove their email from `ADMIN_EMAILS` and restart — disabling a listed admin lasts only until their next sign-in.

If sign-in bounces back to the sign-in page with an error, `make logs` shows why (`google sign-in failed: …`); the log never contains tokens or claims. Safari and the `Secure` session cookie: see ADR-0005's Consequences.

### Connect Intervals.icu

Optional (ADR-0040). While any of the three keys is blank, connecting is unavailable and the rest of the app works.

1. Apply for an OAuth app at [intervals.icu/oauth/apply](https://intervals.icu/oauth/apply). Nothing connects until Intervals.icu approves it. The redirect URI is `PUBLIC_BASE_URL` plus `/integrations/intervals/callback`; localhost needs no registration, production does.
2. Fill `.env`:
   - `INTERVALS_CLIENT_ID` and `INTERVALS_CLIENT_SECRET` from that app;
   - `EXTERNAL_TOKEN_ENCRYPTION_KEY` from `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. It encrypts the athletes' tokens in the database. Losing or changing it means every athlete reconnects.
3. Restart, sign in, and open `http://localhost:8000/integrations/intervals/connect`. You land back on Settings with `?intervals=connected`, `denied`, `failed` or `unavailable`. After `failed`, `make logs` shows why (`intervals.icu connection failed: …`), never with a token.

`POST /integrations/intervals/sync` imports the last 14 days of rides as drafts, in a new conversation, and answers `{"imported", "already_imported", "skipped"}`. A 409 means connect or reconnect, a 503 try again later. `POST /integrations/intervals/disconnect` also revokes the app's access at Intervals.icu; if that call fails, `make logs` shows `intervals_icu revoke failed: …` and the stored connection is deleted anyway.

### Knowledge API (admin tokens)

The staging routes under `/api/admin/knowledge/` take an admin token and no session or CSRF token (ADR-0036).
- **Create one** under Admin → Tokens (`/admin/tokens`) while signed in with an email in `ADMIN_EMAILS`. The token is shown once.
- **Send it** only as a header. A token anywhere in the query string is refused with 400:

```bash
curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/admin/knowledge/sources?limit=200"
```

**What comes back:** sources by `id` with their status, identifiers, licence and content hash. Pass the response's `next` back as `after=` for the following page; `limit` runs from 1 to 500.

**Errors:**
- **401:** the token is unknown, expired or revoked.
- **403:** the token's user is no longer `active` or no longer in `ADMIN_EMAILS`.
- **429:** more than `TOKEN_REQUESTS_PER_MINUTE` (default 120) requests from one token in a rolling minute, or an address that has had `TOKEN_FAILURES_PER_ADDRESS_PER_MINUTE` (default 10) requests answered 401 in the last minute. While an address is full, every request it sends to these routes gets 429 with `Retry-After`, even with a valid token, until the window frees.

**Staging a file (#460).** A book, PDF or transcript goes straight to the `uploads` bucket by presigned PUT, never through the app. It takes three steps:
1. **Stage:** send the file name and its source template (CSL-JSON keys plus tier, type, sports, topics and licence).
2. **PUT:** upload the bytes to the returned link within the hour.
3. **Register:** the source becomes `proposed`, and `/admin/knowledge` lists it for an admin to approve.

Staging again issues a new link.

```bash
STAGED=$(curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://localhost:8000/api/admin/knowledge/stage/file -d '{"file_name": "book.pdf", "source": {
    "type": "book", "title": "Science and Practice of Strength Training", "language": "en",
    "evidence_tier": "coaching_book", "source_type": "book", "sports": ["gym"], "licence": null}}')
PUT_URL=$(jq -r .put_url <<<"$STAGED")
# Under `make start` the link names `storage:7070`, the storage container's name, which this
# machine reaches on 127.0.0.1:7070. In production the link names R2 and needs no --connect-to.
curl --connect-to storage:7070:127.0.0.1:7070 -T book.pdf "$PUT_URL"
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://localhost:8000/api/admin/knowledge/register -d "{\"upload_id\": \"$(jq -r .upload_id <<<"$STAGED")\"}"
```

- **Stage answers:** `ready` with the link, or `covered` when a source has the same PMC ID, DOI, PMID or ISBN, with no link.
- **Register answers:** each of these is a 200.
  - `registered`;
  - `covered`, the same file or identifiers already stored: the new object is deleted;
  - `refused`, an empty, oversized (`KNOWLEDGE_MAX_UPLOAD_MB`) or wrong-type file: the object is deleted;
  - `missing`, nothing was PUT yet: PUT, then register again;
  - `expired`, the link expired with nothing PUT: stage again.
- **Errors:** 422 for an invalid template, 404 for an upload no stage stands for (stage again), 503 when storage isn't set up or fails.
- **After register,** another PUT through the same link never changes the source: register keeps its own copy of the bytes it checked.
- **The link is a secret:** it carries the key ID and a signature, so don't paste it anywhere.

```bash
make start                # builds, migrates the schema to head, and starts app + postgres (foreground)
```

In a second terminal: `make health` → `{"database":"ok"}`. Running the app needs only Docker and `.env` — `make start`'s one-shot `migrate` step (#64) brings the schema to head before `app` starts, so there's no separate `make migrate`/local `uv` step for a fresh clone. See "Dev loop" below for what else `make start` does, and `make up` in the table below for a plain background start without live reload (still needs `make migrate` once to have a schema).

The app is then at `http://localhost:8000`, Postgres at `localhost:5432` (credentials in `.env.example`).

### Chat export (`field:read` tokens)

`GET /api/admin/field/chats` returns the token owner's own recent conversations, never anyone else's (ADR-0038 has the contract).
1. **Allow yourself:** put your `users.id` in `FIELD_EXPORT_USER_IDS` in `.env` (comma-separated for more than one) and restart. An owner who isn't listed gets an empty list. Locally, `docker compose exec db psql -U ai_trainer -d <your database> -c 'SELECT id, email FROM users'` prints the IDs.
2. **Create a token** with the `field:read` scope under Admin → Tokens. Errors and limits are the knowledge API's.
3. **Ask** for everything active since a date:

```bash
curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/admin/field/chats?since=2026-12-01"
```

`truncated` is true when a cap left something out. Emails, phone numbers and your name come back as `[email]`, `[phone]` and `[name]`, best effort: an inflected name stays, and a set list such as "100 100 100" is taken for a phone number. Read an export before you keep or share it.

Each reply also has `intents`, `safety_result` and `tool_names`: what the app decided for the message it answers, when that is stored (see [Routing decisions](#routing-decisions)). They are `null` when it isn't, or when you aren't in `ROUTING_DECISION_USER_IDS` too.

**As transcripts:** `uv run python scripts/prod/field_export.py --since 7d --url http://localhost:8000` writes one Markdown file per chat to the git-ignored `evals/field/inbox/`. For an app on `localhost`, set `FIELD_API_TOKEN` in your shell. For any other host (`--url` or `OPS_API_URL`, https only), the token is read from the macOS Keychain (service `ai-trainer-field-read`, account `field`). A second run rewrites only the chats that have grown, and every run deletes inbox transcripts whose last message is over 14 days old. It also writes a candidate eval case per confirmed draft to `evals/field/inbox/candidates/`, under the same 14-day limit. The review steps are in [evals/field/README.md](evals/field/README.md#the-review-inbox).

**Every week from production (owner only):** the setup is in [section 17 of the runbook](deploy/RUNBOOK.md#17-weekly-chat-export-laptop).

### Routing decisions

For the accounts in `ROUTING_DECISION_USER_IDS` (`users.id` values in `.env`, comma-separated; empty by default), the app stores what it decided for each message: the router's intents and sports, the safety screen's result, and which tools ran and whether they succeeded. It never stores text, tool arguments or tool results (ADR-0039). Being in `FIELD_EXPORT_USER_IDS` doesn't turn this on. The rows go with their conversation after 14 days, with the account, or on the next start after you remove the ID. No page shows them; the [chat export](#chat-export-fieldread-tokens) returns the intents, sports, safety result and tool names of the last attempt at each message, if you are in both lists. For production, see [section 18 of the runbook](deploy/RUNBOOK.md#18-routing-decisions).

## Common commands

Run `make` targets from the repo root; see the [Makefile](Makefile) for the complete, current list (`grep -E '^[a-zA-Z_-]+:' Makefile`). The ones you'll use most:

| Command | What it does |
|---|---|
| `make up` | Start app + postgres (background) |
| `make up-build` | Rebuild images, then start |
| `make start` | Dev loop: app + postgres with live reload (foreground) — see "Dev loop" below |
| `make stop` | Stop the `make start` stack (keeps the postgres volume) |
| `make down` | Stop the stack (keeps the postgres volume) |
| `make logs` | Follow container logs |
| `make ps` | Show container + healthcheck status |
| `make health` | Curl the running app's `/health` |
| `make smoke-setup` / `make smoke-up` / `make smoke-down` | Run the production stack (`compose.prod.yaml`) locally behind Caddy — see [Production smoke run](#production-smoke-run) |
| `make cloud-init-check` | Validate the production host's `deploy/cloud-init.yaml` with Debian 13's cloud-init, in a container — see [deploy/RUNBOOK.md](deploy/RUNBOOK.md) |
| `make alloy-check` | Format-check and validate `deploy/alloy/config.alloy` with the Alloy image `compose.prod.yaml` pins, in a container; `config=<file>` checks another file — see [Production smoke run](#production-smoke-run) |
| `make backup-check` | Round-trip `deploy/backup.sh` and `deploy/restore-drill.sh` against the `make start` database: a throwaway age key, a local directory as the bucket, then a restore into a throwaway Postgres with every table's row count compared, in Debian 13 with the host's age and rclone — see [Production host](#production-host) |
| `make install` | `uv sync` — install dependencies locally |
| `make css` | Compile the Tailwind CSS v4 + daisyUI 5 stylesheet (no Node) |
| `make design-studio` / `make design-studio-css` | Serve the local Design Studio on `http://127.0.0.1:8010` (mocks under `docs/design/mocks/`, archived Claude Design files under `.designs/claude-archive/`, and side-by-side parity reviews) or rebuild `.designs/_build/studio.css` (ADR-0019) |
| `make test` | Run the full test suite |
| `make test-fast` | Fast inner loop: `tests/unit` + `tests/integration`, parallel, failed-first, stops at the first failure (about 20 s; needs `make up`) |
| `make test-ops` | Ops-script tests in `tests/ops/` (`deploy/`, `scripts/`, `compose*.yaml`, Grafana JSON); run it when those changed. `make test` and CI run them too |
| `make test-unit` / `make test-integration` | Run one test tier (integration needs `make up` first) |
| `make e2e-install` | One-time Playwright Chromium browser download |
| `make e2e` | Run the pytest-playwright specs in `tests/e2e/` (needs `make up` first) |
| `make test-db-reset` | Rebuild the test suite's own `<db>_test` from `migrations/`; the app's database is untouched |
| `make coverage` | Line coverage on `src/ai_trainer` and `scripts` |
| `make migrate` | Apply database migrations (Alembic) |
| `make seed s="<names>"` / `make seed-list` | Rebuild one synthetic local user from named scenarios (`make seed s="gym"`), or list them. It writes only to this checkout's own local database — see [Seed a local athlete](docs/COMMANDS.md#seed-a-local-athlete-adr-0013) |
| `make worktree issue=<n>` / `make antigravity-worktree issue=<n>` / `make worktree-rm issue=<n>` / `make worktree-prune` / `make stack-owner` / `make next-tickets` | Start a ticket in its own checkout and database, initialize an Antigravity worktree in place, remove them, remove every merged one, see which checkout `make start` serves, or list ready parallel-safe tickets — see [One ticket per worktree](#one-ticket-per-worktree) |
| `make lint` / `make format` / `make typecheck` | ruff / ruff format / mypy --strict |
| `make import-lint` | Check layer boundaries (import-linter, ADR-0003) |
| `make squawk` | Lint the SQL of migration revisions new since `origin/main` with squawk (ADR-0024); `base=<ref>` overrides the base |
| `make uv-pins-check` | Fail when the uv pins (`Dockerfile`, `ci.yml`, `evals.yml`) and the `uv_build` range in `pyproject.toml` differ (ADR-0002, #310); CI runs it too |
| `make suppressions-check` | Fail on a `type: ignore`, `noqa` or `pragma: no cover` in `src/` or `scripts/` without a code and a reason (ADR-0002, #440); CI runs it too |
| `make openapi` | Regenerate the OpenAPI snapshot (`docs/api/openapi.json`) |
| `make openapi-check` | Regenerate, then fail if the committed snapshot drifted (what CI runs) |
| `make check-quick` | Cheap checks after a fix: lint, format, types, import boundaries, suppressions, module size, plus `make test-ops` when `scripts/ci_changes.py` says the diff (uncommitted and untracked files included) needs it |
| `make module-size-check` | Fail on a module under `src/` over 400 lines without an exemption (ADR-0003) |
| `make check` | Everything CI runs: lint, format check, typecheck, import-lint, squawk, uv-pins-check, suppressions-check, openapi-check, cloud-init-check, alloy-check, tests |
| `make purge-conversations` | Hard-delete conversations (and their messages) last active more than `CONVERSATION_RETENTION_DAYS` ago and print how many (ADR-0021); safe to repeat |
| `make storage-check` | Prove the local buckets work: put, read back and delete a probe object in `uploads`, check an anonymous read of it is refused, try a short presigned link, then read a media probe anonymously from `MEDIA_PUBLIC_BASE_URL`. Needs `make start`, no R2 account (ADR-0033, #553) |
| `make import-wger-pictures [limit=N] [admin=<email>]` | Import wger's authored pictures into the media bucket as `suggested` links on the catalogue exercise Jev picks; a second run stores nothing. Real Jev calls (costs cents). Needs `make start`, the imported catalogue and an active admin (ADR-0031, #552, #555) |
| `make ingest-once` | Drain the knowledge sources waiting as `uploaded` by hand, then exit. `make start`'s `ingest` container already does this on its own (#462); each embedding batch is a real OpenRouter call (ADR-0036) |
| `make rebuild-knowledge-index [mb=256]` | Rebuild the chunks' HNSW index online after a bulk load at a raised `maintenance_work_mem` (64 to 256 MB), then reset it. Needs `make start` (ADR-0036, #462) |
| `make search-knowledge q="<question>" [sport=gym] [limit=5]` | Call the `search_knowledge` MCP tool as the seeded dev user and print its result as JSON; one real embedding call (ADR-0036) |
| `make llm-report [since=<ISO time>]` | Summarize the LLM debug log per template and model — see [Debugging LLM calls](#debugging-llm-calls) |
| `make latency-scenario [url=<base URL>] [sport=gym]` | Replay the latency scenario on the running app and print p50/p95 per log turn — calls real models, costs money; see [Debugging LLM calls](#debugging-llm-calls) |
| `make evals template=<id> max_usd=<USD>` | Run a prompt template's or a Jev decision set's eval dataset (ADR-0009, ADR-0020) — costs money, no default CI job runs it |
| `uv run ai-trainer-evals smoke <id> --max-usd <USD>` / `smoke --all --max-usd <USD>` | Run one smoke set from `evals/smoke/<id>.yaml`, or every set, once per case (ADR-0034) — real models, costs cents, no default CI job runs it |

`make e2e` runs `make migrate` first, because its specs use the app's database. The other test targets never touch it: they run on `<db>_test`, which the suite builds itself (see [Running locally without Docker](#running-locally-without-docker)). `make evals` takes an optional `version=` and `model=` to override the template version or the model under test, and `repeat=N` to run every case N times (the baseline averages over all runs, so one noisy reply doesn't decide it); it needs `EVAL_JUDGE_MODEL` set in `.env` (ADR-0009) and a dataset at `evals/datasets/<id>.yaml`. The router's model comes from the required `ROUTER_MODEL` and the `chitchat` specialist's from the required `CHITCHAT_MODEL`, and every sport's extraction template's (`climbing.extract`, …) from the required `EXTRACT_MODEL`; each must differ from `EVAL_JUDGE_MODEL`. `ROUTER_PROVIDER_PREFERENCES` is a JSON object telling OpenRouter how to pick the router's upstream (`sort`, `preferred_max_latency`, `quantizations`, `only`; fallbacks stay on and `order` is refused), in the app and in `make evals` alike, and `EXTRACT_PROVIDER_PREFERENCES` does the same for the extraction templates; a `model=` override runs without them. `ROUTER_CALL_TIMEOUT_SECONDS` and `EXTRACT_CALL_TIMEOUT_SECONDS` bound each template's call, falling back to `LLM_CALL_TIMEOUT_SECONDS` (ADR-0026). The old single-slug `ROUTER_PROVIDER` and `EXTRACT_PROVIDER` are gone: a `.env` that still sets one fails at startup, so rename it. `CHAT_HISTORY_TURNS` sets how many recent messages both see. The onboarding read templates (`onboarding.about_you`, …; ADR-0028) share one `ONBOARDING_*` group whose model, routing and effort default in `Settings` to what their eval baseline was picked on, so `make evals template=onboarding.about_you` needs no extra key. An `<id>` with a folder under `src/ai_trainer/llm/decisions/` (e.g. `make evals template=safety_screen repeat=3`) is a decision set: it runs on `DECISION_MODEL` with no judge, grades labels at their thresholds from `.env` (`SAFETY_SCREEN_PAIN_THRESHOLD`), and prints each case's probability spread over the repeats.

**Smoke sets** (ADR-0034). `evals/smoke/<id>.yaml` is a Pydantic Evals dataset of about 5–10 cases, mostly cut from `evals/field/` transcripts (each case's `metadata.field` names its transcript). `uv run ai-trainer-evals smoke <id> --max-usd <USD>` runs one set and `smoke --all --max-usd <USD>` every set, once per case, graded in code, with no repeats and no baseline; `--model` overrides the model under test. Two optional top-level keys: `template` (the prompt template to run, default the set's ID) and `known_gaps` (`case name: "#<ticket>"`; a listed case that fails doesn't fail the run, and one that now passes prints `FIXED?` so the entry can go). It prints `PASS`, `FAIL`, `KNOWN GAP` or `FIXED?` per case and exits 1 when a case fails outside `known_gaps`. Only the `safety` set holds an `LLMJudge` and always runs with it (`EVAL_JUDGE_MODEL`, which must differ from the model under test, checked before the first model call); any other set that names a judge is refused, and the safety set takes no `known_gaps`: it must pass. An unknown ID or a malformed set is reported before the API key is read or any model is called. It needs `OPENROUTER_API_KEY` and costs cents; no CI job runs it. Each set it runs writes its cases, calls and cost to the gitignored `evals/reports/smoke/<id>.json`.

**Spend limit** (ADR-0034, #986). `run` and `smoke` require `--max-usd <USD>` (`max_usd=` for `make evals`). Before the first model call they print the planned number of calls, judge and Jev checks included (output retries can add more), and the last cost recorded in this checkout, or `unknown`. Every model call, the judge's and Jev's too, counts towards the limit at the cost the provider reports; a call with no reported cost is shown as unpriced, never as $0, and does not move the limit. Once the cost reaches the limit, or at the first 402, no new call starts: calls in flight finish (at most 4 cases run at once), the run prints what finished, writes its report, writes no baseline and exits 1. The embedding calls of `exercise_shortlist`'s live cases count too, and a live case cut off by the stop shows as `NOT RUN`.

`CONVERSATION_RETENTION_DAYS` (default 14, at least 1) is how long a conversation lives after its last message (PRD-0004 B26). Past that it is hidden at once — not listed, not openable (404) — and `make purge-conversations` (`uv run ai-trainer purge-conversations`) deletes it for good, messages included, printing only one outcome line, `purge: result=ok deleted=<count>`. It also deletes the routing decisions of accounts no longer in `ROUTING_DECISION_USER_IDS`. It never touches goals, profile rows or saved training sessions. Production runs it daily from the host scheduler (ADR-0023).

`make import-exercises` (`uv run ai-trainer import-exercises`) loads the gym exercise catalogue, which name resolution reads, into the checkout's database (ADR-0031). It downloads one JSON file from the dataset commit in `EXERCISE_DATASET_COMMIT`, never its images or GIFs, applies `data/catalogue/overrides.yaml` and adds `data/catalogue/extra.yaml`. It prints `import-exercises: result=ok exercises=<n> inserted=<n> updated=<n> unchanged=<n> texts_written=<n> skipped=<n> catalogue_queued=<n>`. Running it again writes nothing and it never touches an athlete's custom exercises or aliases. It then queues each of the catalogue's two knowledge sources (English and Polish) that is missing, failed or has a changed text for `ingest-worker`, run as the oldest active user in `ADMIN_EMAILS`, which embeds only the texts that changed: about $0.004 for the whole catalogue, nothing when nothing changed (ADR-0036's #427 amendment). Run `make ingest-once` after it to make the texts searchable through `search_knowledge`. A failed download or an invalid file prints `import-exercises: result=failed reason=<download|catalogue> detail=<why>`, exits 1 and changes no row. A pin bump changes the defaults of `EXERCISE_DATASET_COMMIT` and `EXERCISE_DATASET_FETCHED_ON` in `settings.py` together, and a value left in your `.env` outranks them. A catalogue row is never deleted, even when a later pin drops it or an override skips it, because logged entries may point at it.

`EXERCISE_SEARCH_ENABLED` (default `true` since #508) adds the catalogue's search by meaning to the exercise shortlist for a name the athlete's history doesn't know, in a log and in `find_exercise` (ADR-0031's #429 and #508 amendments). When no catalogue name matches the typed name above `EXERCISE_NAME_MATCH_FLOOR` (default 0.5), the search's order leads. It needs the catalogue imported and ingested (`make import-exercises`, then `make ingest-once` or the `ingest` container); with no chunks it finds nothing and the trigram shortlist stands. It costs one embedding call per new name, charged to the athlete's model-call budget on a log (ADR-0029) and cut off after `EXERCISE_SEARCH_TIMEOUT_SECONDS` (default 2.5). Change it in `.env` and restart `make start`; a reload doesn't re-read `.env`. The `exercise_shortlist` smoke set's `live` cases read the shortlist from the database `DATABASE_URL` names, charged to the oldest active user in `ADMIN_EMAILS`, so import the catalogue first; run the set with the setting off and on to compare.

`make backfill-gym-sessions` (`uv run ai-trainer backfill-gym-sessions`) writes gym sessions logged before the typed tables into `gym_exercise_entries` and `gym_sets`, so they show in history and name matching (ADR-0032). It reads each v1 payload through the gym payload model and inserts rows with `exercise_id` and `source_id` NULL; it never writes `training_sessions`, so every payload stays as stored, and running it again writes nothing. It prints `backfill-gym-sessions: result=ok sessions=<n> entries=<n> sets=<n> skipped=<n>`. A session whose payload won't read, or whose rows fail to write, is skipped with a `backfill-gym-sessions: skipped session=<id> reason=<payload_invalid|payload_version_unsupported|write_failed>` line (no content), the others still run, and the final line is `result=skipped` with exit code 1. To check it, run `select name_as_typed, measure from gym_exercise_entries` in `psql`. Undoing a log added before the backfill removes its entries by name, latest first.

`uv run ai-trainer feedback-report` counts the content-free feedback events (ADR-0034): one `feedback_events` row for each draft edit, discard, undo, choice-card answer and beginner how-to flagged "Looks wrong" (`howto_flagged`, #593). A row holds the kind, the template and its version, and the field names (`reps`, `rpe`), never a message or a value. The report prints one line per kind, template version and field, `<kind> <template|-> <field|-> <count>`, largest first, with the template as `<id>@v<N>` when the row has a version. `--since <ISO time>` (UTC when it has no timezone) leaves out older events. With no events it prints `no feedback events` and exits 0. It reads every user's rows without who made them, and the rows go with the account.

`make storage-check` proves the `uploads` bucket works (ADR-0033). It runs `ai-trainer storage-check` in the app container, which `compose.dev.yaml` points at a local S3-compatible service (versitygw on `127.0.0.1:7070`), so it needs `make start` and no R2 account. It puts a probe object under `storage-check/`, checks that a plain request for it with no credentials is refused (`private`), reads it back, opens a two-second presigned link until it expires and deletes the object, in about five seconds. Then, while `MEDIA_PUBLIC_BASE_URL` is set (a base URL plus a stored picture's key is its public URL, #553), it puts a probe in the media bucket, fetches it from that URL with no credentials and deletes it, printing `storage-check: media=ok bucket=<name> steps=media_put,media_public,media_delete`; with it unset it prints `storage-check: media=skipped reason=no_public_url`. It prints `storage-check: result=ok bucket=<name> steps=put,private,read,link,expiry,delete` last, or `storage-check: result=failed step=<step> reason=<reason> probe_left=<true|false>` with exit code 1. To run `uv run ai-trainer storage-check` from your own shell, copy the `OBJECT_STORAGE_*` lines from `.env.example` into `.env`; without them it prints `storage-check: result=failed reason=not_configured`. Set all of the endpoint, both keys and the bucket, or none: the app refuses to start on a partial set. In production they point at R2 ([deploy/RUNBOOK.md](deploy/RUNBOOK.md) section 14). `CLOUDFLARE_ZONE_ID` and `CLOUDFLARE_PURGE_TOKEN` (both or neither, blank under `make start`) let Remove on `/admin/exercises` purge the picture from Cloudflare's cache; unset, the purge is skipped and logged (RUNBOOK 14.4, #557).

`make ingest-once` ingests knowledge sources (ADR-0036, #423). It runs `ai-trainer ingest-worker --once` in the `ingest` container, never in `app` (#462), against the same local bucket the upload page writes to. For each `uploaded` source it reads the file, chunks it, embeds the chunks through OpenRouter (`EMBEDDING_MODEL`, in batches of `KNOWLEDGE_EMBEDDING_BATCH_SIZE`, each a real call with its own `llm_calls` row) and stores them, then exits. It prints one line per source, `ingest-worker: source=<id> result=ingested chunks=<n>`, `result=failed reason=<reason>` or `result=gone` (deleted while it was read), and a last `ingest-worker: result=ok sources=<n>`. Only Markdown and plain text have readers so far, so another file type fails with `reason=no_reader` and can be re-ingested once its reader lands. `proposed`, `detecting` and `rejected` sources are never read. Without `--once`, `uv run ai-trainer ingest-worker` keeps polling every `KNOWLEDGE_INGEST_POLL_SECONDS` until stopped. A worker stopped on purpose (SIGTERM or SIGINT: `docker stop`, a deploy, a synced change) hands the source it was reading back as `uploaded` and prints `ingest-worker: result=stopped`. One that dies without a word (SIGKILL, an OOM kill) leaves it `ingesting` until its lease (`KNOWLEDGE_INGEST_LEASE_SECONDS`) lapses, and the next run then finishes it. A database error while polling is logged and polling goes on. Run from your own shell, it needs the `OBJECT_STORAGE_*` lines too, or it prints `ingest-worker: result=failed reason=not_configured`.

The `ingest` container (#462) runs the same worker without `--once`, so nothing needs typing under `make start`. A source whose worker stopped mid-read, such as one OOM-killed past the container's memory limit, is taken over once its lease lapses. One taken over more than `KNOWLEDGE_INGEST_MAX_TAKEOVERS` (2) times fails as `worker_crashed` without being read again, so a file too large to ingest can't hold the queue; Re-ingest starts its count again. Under `make up` and in CI there's no bucket, so it prints `ingest-worker: result=idle reason=not_configured` and waits.

`make rebuild-knowledge-index` runs `ai-trainer rebuild-knowledge-index` in that container after a bulk load. pgvector builds the HNSW index much faster when its graph fits in `maintenance_work_mem` (64 MB by default), so the command raises it to `KNOWLEDGE_INDEX_BUILD_MEMORY_MB` (256; `mb=` overrides it, 64 to 256, the db container's `shm_size`) for its one connection, runs `REINDEX INDEX CONCURRENTLY ix_knowledge_chunks_embedding` while search keeps answering, and resets the setting, even on failure. It prints `rebuild-knowledge-index: result=ok index=ix_knowledge_chunks_embedding maintenance_work_mem=256MB`, or `result=failed reason=<error class>` with exit code 1.

`uv run ai-trainer generate-exercise-picture "Pull-Up" [--out <dir>] [--store] [--admin <email>]` generates one picture of one catalogue exercise for an admin to look at (ADR-0031 *Picture generation*, #533). It costs money (about 0.034 USD a picture), so run it on purpose; no test runs it. A text model writes a brief from the exercise's `exercise_texts` and its `search_knowledge` passages (`media.picture_brief`, `PICTURE_BRIEF_MODEL`), and `IMAGE_GENERATION_MODEL` draws it through OpenRouter's `/api/v1/images`. With `--out` it writes `<dir>/<slug>.brief.json` and `<dir>/<slug>.jpg` (or `.png`, `.webp`), both or neither. With `--store` (#535) it also uploads the picture to the media bucket (`OBJECT_STORAGE_MEDIA_BUCKET`) under `exercises/<exercise id>/<sha256>.<ext>` and writes, in one transaction, a `licensed`, `stored`, `image` asset (attribution `AI generated with Gemini 3.1 Flash Lite Image (Google) via OpenRouter · <date>`, the model in `source_ref`) and its link as `suggested`: it shows on the exercise card only after an admin approves it, a second run adds another `suggested` link, and a storage or database failure leaves no row (`reason=storage_error|database_error`; the same bytes already catalogued is `reason=already_stored`). Without `--store` it writes nothing to the media tables. Neither flag is refused (`reason=no_destination`), and `--store` without the media bucket is refused (`reason=storage_not_configured`), both before any call. With `--store` the success line is `result=stored asset=<id> exercise=<id> link=suggested spent_usd=<x>`. A name matching catalogue exercises in more than one sport is refused (`reason=ambiguous_name`) before any call, and a failed write prints `result=failed reason=write_error`. `--admin` defaults to the one `ADMIN_EMAILS` entry, and must be listed there and be an active account; every call is an `llm_calls` row under that admin, outside the per-user budget. The run stops before a call that would pass `IMAGE_GENERATION_SPEND_CAP_USD` (0.25 by default, checked with `IMAGE_GENERATION_PRICE_USD`; a cap below that price is refused at startup) or after a call whose cost is unknown. It prints one line, `generate-exercise-picture: result=written brief=<path> picture=<path> spent_usd=<x>` with exit code 0, or `result=skipped|refused|cap_reached|failed reason=<...> spent_usd=<x|unknown>` with exit code 1 and no file written. A failed image call says why (#543): `result=failed step=image reason=error cause=<http_status|transport|malformed_body|empty_data|bad_base64|unsupported_type|unexpected>`, then `status=<n>`, `error=<provider code>` and `message="<provider message>"` when the provider gave them (neither holds the prompt or the key; a message that echoes part of the prompt is printed as `[redacted]`, and it is cut at 200 characters; for `transport` the error is the exception class), and a `cost_unknown` stop names the call that had no cost: `result=cap_reached reason=cost_unknown template=<template id> ...`. An exercise with no description is skipped, never drawn from its name alone.

The chat's exercise card also draws a missing picture by itself (ADR-0031 *Picture on the card*, #643): a catalogue candidate with English text and no picture shows a loading slot, and the picture it draws is stored `approved` for every athlete. Its brief, check and image are real OpenRouter calls under the athlete whose card asked, counted in that athlete's model-call budget, and all athletes together stop at `IMAGE_GENERATION_DAILY_CAP_USD` (1.00 by default, per UTC day, admin runs included). It needs the media bucket and `MEDIA_PUBLIC_BASE_URL`; `EXERCISE_CARD_PICTURES_ENABLED=false` turns it off.

`uv run ai-trainer import-wger-pictures [--limit N] [--admin <email>]` (or `make import-wger-pictures [limit=N] [admin=<email>]` in the app container) imports wger's pictures as the first media source (ADR-0031 *First media source*, #552, #555). It reads wger's licences, English exercise names and images (`WGER_BASE_URL`, `WGER_TIMEOUT_SECONDS`), shortlists each image's English name against the shared gym catalogue only by trigram similarity (`EXERCISE_CANDIDATE_FLOOR`, at most `EXERCISE_SHORTLIST_SIZE`), and asks Jev (`exercise_shortlist`) to pick from that shortlist, once per name per run. These are real Jev calls (costs cents), each an `llm_calls` row under the admin, outside the per-user budget and bounded by `--limit`. `--admin` defaults to the one `ADMIN_EMAILS` entry and must be listed there with an active account; otherwise it prints `result=refused reason=admin_required` or `reason=not_admin` before any request. Only a pick at `EXERCISE_PICK_THRESHOLD` is a match: "none", a lower pick, a timeout or an error leaves the image `unmatched`, with nothing downloaded. It stores a matched image byte for byte in the media bucket under `exercises/<exercise id>/<sha256>.<ext>` as a `licensed`, `stored` asset (`license` = the licence's short name, attribution `<author> · <licence> (<licence URL>) — via wger.de`) with a `suggested` link the admin reviews. An image with no author or an unknown licence is skipped, and so is one whose `sha256` is already catalogued (a removed one too), so a second run stores nothing. It prints `import-wger-pictures: stored image=<id> exercise=<id> asset=<id>`, `skipped reason=no_author|unknown_licence|known_sha256 image=<id>` or `unmatched image=<id>` per image, then `result=done stored=<n> skipped=<n> unmatched=<n>` with exit code 0, or `result=failed reason=wger_error|wger_timeout|storage_error|database_error stored=<n> skipped=<n> unmatched=<n>` with exit code 1, leaving no object without its row. Without `OBJECT_STORAGE_MEDIA_BUCKET` it prints `result=refused reason=storage_not_configured` before any request.

Exercise media in production, from the media bucket and its custom domain to importing, approving, removing and undoing a picture, is one walkthrough: [`deploy/RUNBOOK.md` section 16](deploy/RUNBOOK.md#16-exercise-media-in-production).

`make search-knowledge q="how often should I deload?"` searches what was ingested (ADR-0036, #424). It runs `uv run python -m scripts.search_knowledge` on your machine against the database in `.env`, so it reaches `make start`'s chunks. It calls the `search_knowledge` MCP tool in process as the seeded dev user (`dev-session@example.com`, created if missing), with one real embedding call (`KNOWLEDGE_QUERY_TIMEOUT_SECONDS`, its own `llm_calls` row), and prints the tool's `ToolResult` as JSON: passages best first, each with its source's title, author, evidence tier and locator. `sport=` and `limit=` (1–10) narrow it. It exits 1 when the result is `success: false`, with the `recovery_hint`: nothing matched, or the embedding call failed. The MCP Inspector can't stand in, since the server has no stdio or HTTP entry and the Inspector sends no user. Specialists don't see the tool until #428.

`SESSION_MERGE_WINDOW_MIN` (default 30, at least 1) is how close after the latest log of a saved session a new log in the same sport must come to be offered as an addition to it, "Add to the session at HH:MM" on its draft card (PRD-0004 B16, ADR-0014).

`LLM_DEBUG_LOG=true` (default off) logs every model request to `.llm-debug/` — see [Debugging LLM calls](#debugging-llm-calls).

`LOG_FORMAT` (`text` by default, `json` in `compose.prod.yaml`) and `LOG_LEVEL` (default `INFO`) set the app's and Uvicorn's logs on stdout (ADR-0030). A JSON line carries `timestamp` (UTC), `level`, `logger`, `message`, and, where they exist, `trace_id` and `span_id`, the request's `request_id` and the signed-in athlete's opaque `user_id`. Every response returns its `request_id` as `X-Request-ID`. An incoming `X-Request-ID` of up to 64 letters, digits, `.`, `_` or `-` is kept; any other is replaced. The app writes one access line per request with method, route template, status and `duration_ms`, never the raw path, the query or the client address, and none for `/health`. Uvicorn's own access line is off in both formats.

## Dev loop

`make start` runs `docker compose watch` (`compose.yaml` plus the dev-only `compose.dev.yaml`) instead of `make up`'s plain `docker compose up -d --build`: same app + Postgres, but the app container runs `uvicorn --reload` and Compose Watch syncs edited files under `src/` straight into the running container — no image rebuild, no manual restart.

```bash
make start   # foreground: builds, starts, then streams logs + sync/rebuild events
```

It's foreground on purpose (`docker compose watch` can't run detached), so use a second terminal for `make health`, `make logs` or `make ps` while it's running. `make stop` stops it (keeps the Postgres volume, same as `make down`).

- A route's edited Python response and a fixed syntax error both show up within a few seconds — Compose Watch syncs the file, then Uvicorn's own `--reload` notices the change and restarts just the app process (not the container). A syntax error shows as a traceback in the logs; the app keeps retrying and recovers as soon as the file is valid again, no `make stop`/`make start` needed.
- An edited Jinja template shows on the very next request, no restart at all: Jinja's environment reloads a changed template per-request on its own once the file is synced.
- A dependency added with `uv add` needs a fresh image (Compose Watch rebuilds automatically if `uv.lock`/`pyproject.toml` change while `make start` is running, or rebuilds on the next `make start` either way).
- An edited daisyUI class or a `theme.css`/`glass.css` token shows on the next page load too: alongside `uvicorn --reload`, the app container runs a Tailwind `--watch` process that recompiles `app.css` on every synced change — no `make css`, no rebuild (#63). A CSS syntax error shows in `make logs` and the last good `app.css` keeps serving until the file is fixed.
- `make start` first runs `migrate` once in the foreground, so its output — including a blank or missing `Settings` key such as `GOOGLE_CLIENT_ID must not be blank` — shows in your terminal and a failure stops `make start` before anything else starts (`docker compose watch` streams only `app`).
- A one-shot `migrate` service (#64) runs `alembic upgrade head` against Postgres before `app` starts, on every `make start` — a fresh, empty volume reaches head, and a migration pulled since your last `make start` is applied on the next one; an up-to-date schema makes it a fast no-op. A failing migration keeps `app` from starting at all; its traceback shows in `make logs`.
- A local S3-compatible service, `storage` (versitygw), starts with the app and stands in for R2, with its buckets in the `storage_data` volume. A one-shot `storage-init` (the AWS CLI) sets the media bucket's `public-read` ACL so pictures load without credentials at `http://localhost:7070/ai-trainer-media/<key>`, while `uploads` stays private (#553). `make storage-check` proves both; inside the app container it reads the media probe from `http://storage:7070/ai-trainer-media` (the browser-facing `localhost` URL would be the container itself).
- The knowledge worker runs in its own container, `ingest` (ADR-0036, #462), against that bucket. An upload at `/admin/knowledge` reaches `ingested` with no command typed; follow it with `docker compose -f compose.yaml -f compose.dev.yaml logs -f ingest`. A synced change under `src/` restarts it, since the worker has no reload. Killing it (`docker compose -f compose.yaml -f compose.dev.yaml kill ingest`) leaves the app serving. Docker counts an explicit kill as a manual stop, so the restart policy leaves it down: `docker compose -f compose.yaml -f compose.dev.yaml start ingest` brings it back. A crash or an OOM kill restarts it on its own. Either way, once that source's lease lapses (`KNOWLEDGE_INGEST_LEASE_SECONDS`, 60), it takes over the source it was reading. Its limits are 768 MiB and one CPU; `INGEST_MEMORY_LIMIT=64m make start` lowers the memory one to watch an OOM kill restart only `ingest`.
- `make up`, the production image and CI's e2e job never use `--reload`, the CSS watcher, the migrate service, the local storage service or `compose.dev.yaml` — this is purely a local dev loop.

### One ticket per worktree

Codex runs `make codex-worktree issue=<n>` automatically before planning. Setup and verification automatically share the workspace-local uv cache in `.acceptance/uv-cache`. New checkouts live under `.worktrees/ai-trainer-<n>` in the main workspace. Existing siblings resume in place. Git metadata and protected paths can still require approval.

Tickets run in parallel, each in its own checkout and database, and each from its own Claude tab in the main VS Code window (ADR-0035, #366). Open a tab, pick the model from the ticket's `model:` label, and run `/apply-ticket <n>`. The agent creates the worktree and works inside it. Once the PR is merged, reply "merged" and it cleans up. The commands it runs, from either checkout, with Postgres up (`make start`, `make up` or `docker compose up -d db`):

```bash
make worktree issue=351              # ../ai-trainer-351 on infra/351-<slug>, database ai_trainer_wt351 at head; prints the path
make antigravity-worktree issue=351  # inside an Antigravity New Worktree checkout: switch onto infra/351-<slug>, write .env, migrate ai_trainer_wt351
make worktree-rm issue=351           # removes ticket 351's worktree and drops ai_trainer_wt351 and ai_trainer_wt351_test; the branch stays
make worktree-prune                  # removes every ticket worktree whose PR is merged, with its databases and branch
make stack-owner                     # which checkout `make start` serves: none, self, or other <path> (exit 3)
make next-tickets                    # ready, parallel-safe todo tickets against in-flight work (`scripts/next_tickets.py`)
```

- `make worktree` branches from `origin/main` as `<area>/<n>-<slug>` (the issue's `area:` label; the title without its prefix and without a, an, the, at most five words, so `sign-in` stays one word), copies `.env` with only `DATABASE_URL`'s database changed, creates and migrates `ai_trainer_wt<n>`, runs `uv sync`, and prints the path. The tab then moves into it with `EnterWorktree`; no new VS Code window opens. It reads the issue with `gh`, so `gh` needs access to the repo (prefix `GH_TOKEN=…` if your active account has none).
- `make antigravity-worktree` is the Antigravity helper for conversations started in Antigravity's **New Worktree** mode: run inside that already-created linked worktree (it refuses in the main checkout or with uncommitted changes), it fetches `origin/main`, switches onto `<area>/<n>-<slug>`, writes `.env`, creates and migrates `ai_trainer_wt<n>`, and runs `uv sync`.
- It checks everything first: a missing `.env`, an existing folder (or one git still lists as a worktree), branch (local or on origin) or database, an unreachable Postgres or an issue without an `area:` label exits 1 with the reason and creates nothing. A step that fails later undoes the earlier ones.
- `make worktree-rm` and `make worktree-prune` find a ticket's worktree wherever `git worktree list` shows it: an `ai-trainer-<n>` folder beside the repo or in `.worktrees/`, or any other folder (Antigravity's) on an `<area>/<n>-<slug>` branch. Neither takes the main checkout, and prune never touches a branch without a ticket number. While another worktree of the same ticket remains, prune keeps its databases, and `worktree-rm` refuses.
- `make worktree-rm` refuses while the worktree has uncommitted changes, and then keeps the databases too. It drops `ai_trainer_wt<n>_test` only on a loopback host.
- `make worktree-prune` lists the PRs with one `gh` call. It removes a ticket worktree, its databases and its branch only when all of these hold:
  - its PR is merged;
  - the branch tip is still the merged head;
  - nothing is uncommitted (the `.designs` link that setup made doesn't count);
  - `make start` isn't serving it;
  - its folder is still there.

  Otherwise it prints why the worktree was kept. It exits 1 only on an error: `gh` or Postgres unreachable, which it checks before touching git. `/apply-ticket` runs it before starting a ticket and after you reply "merged".
- Tests run on `<db>_test` beside the database in the checkout's `.env`, so `uv run pytest` runs in a worktree and the main checkout at the same time without sharing a database, and never touches what `make start` serves.
- One `make start` serves one checkout at a time on :8000: `compose.yaml` pins the project name to `ai-trainer`, and the Makefile exports `APP_DB_NAME` (the database in the checkout's `.env`) for the `app` and `migrate` services. For a UI ticket's acceptance gate the agent starts it in the background from the ticket's worktree. It asks first when `make stack-owner` says another checkout's stack is up, and stops it after the gate. Google sign-in accepts only `http://localhost:8000/auth/callback`, so there is no second port.

**Metrics and traces on `make start`.** Start a local [`grafana/otel-lgtm`](https://github.com/grafana/docker-otel-lgtm) (the `docker run` line under [Production smoke run](#production-smoke-run)), then set `OTEL_ENABLED=true` and `OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:4318` in `.env` and restart `make start`. The app exports its metrics once a minute (ADR-0030). At http://localhost:3000 → Explore → **Prometheus**:
- `sum by (template_id) (ai_trainer_llm_call_duration_seconds_count)` counts model calls by template.
- `ai_trainer_log_turn_duration_seconds_bucket` gives the log turn's send-to-card time (G14).
- `http_server_request_duration_seconds_count` and `ai_trainer_rate_limit_refusals_total` count requests and refusals.

The `ingest` container reads the same `.env`, so it sends one trace per knowledge source too: **Tempo**, `{name="ingest.source"}` (#826).

## Debugging LLM calls

Two records exist for every model call, and they answer different questions:

- **`llm_calls`** (Postgres, always on): one row per gateway call — template, version, model, total tokens, cost, latency and outcome (`success`, `timeout`, `error`, `cancelled`). It's the accounting record (ADR-0018): what a call cost and how it ended.
- **`.llm-debug/<UTC date>.jsonl`** (only with `LLM_DEBUG_LOG=true`): one JSON line per *HTTP request* inside a call — what was sent (`instructions`, `messages`, `output_schema`), what came back (`reply`), that request's own tokens, `cost` and `latency_ms`, and for streams `ttft_ms` (time to first text) and, if the stream was cut off, `partial_reply`. Lines of one call share a `call` id and number their `attempt`s; `error` names the exception when a request failed (`CancelledError` for a timeout or a closed stream).

Reach for them when a reply is slow or times out, when a template costs more than expected, when an extraction comes back wrong (to see exactly what the model was given), or when a call retried. The debug log holds athletes' words, so it stays on your machine and out of traces.

**Turn it on.** Set `LLM_DEBUG_LOG=true` in `.env` and restart `make start` (settings are read only at start). `make start` bind-mounts the container's `/app/.llm-debug` to `.llm-debug/` in the repo, git- and docker-ignored. Set it back to `false` when you're done; `rm .llm-debug/*.jsonl` clears old lines.

**Per-template report** — `make llm-report` (`uv run ai-trainer llm-debug-report`), optionally `since=2026-10-18T20:00Z` (`--since`; a time without a timezone is UTC, and a call counts when its first request is at or after it). It needs no database and runs on the host against `.llm-debug/`. The first table has one row per template version and model: calls, HTTP requests per call (above 1.00 means validation retries), p50/p95 call latency, p50 time to first text for streams, mean and max input and output tokens per call, total cost (`—` when the provider reports none, as for decision sets), and calls that ended in a timeout or an error. A call is its lines summed, as for its `llm_calls` row. `timeouts` counts calls whose last request logged `CancelledError`, so it also counts a closed stream, because the log can't tell the two apart. The second table gives the mean characters per request of each prompt part: `instructions`, `history` (the template's `## Recent messages` section plus earlier messages and retry prompts), `message` (the `## Latest message` section plus the athlete's user prompt, so a message sent in both places counts twice) and `output schema`. These are characters, not tokens (ADR-0018 invariant 6), and they show which part to shrink. Lines that aren't valid are skipped and counted in the footer, across the whole folder, `since` or not. With no log at all it prints `no debug log at <dir>` and exits 1.

**Latency scenario** — `make latency-scenario` (`uv run python -m scripts.latency_scenario`, optionally `url=` / `--url`, default `http://localhost:8000`) is the yardstick for log response time (PRD-0005 G14, ADR-0026). It **calls real models and costs money**. With `make start` running, it signs in as its own seeded climbing-only athlete (`dev-latency-scenario@example.com`), then sends ADR-0025's five messages and eight follow-up logs in one fresh conversation over HTTP, confirming each draft card except the 7a one. `sport=gym` (`--sport gym`) replays ten gym logs instead, the path that names exercises (ADR-0031), which a climbing log never reaches: it taps the first option of each question on a card, outside the turn's time, and confirms. Only a first run meets new names, because the athlete's aliases stay in the database. Per turn it prints the send-to-card time, outcome, USD (the sum of the turn's `llm_calls` rows; Jev rows carry no cost) and each call's template, latency and tokens. The last line gives p50 and p95 over log turns (nearest rank, failed turns included), timeouts and failures, and every turn that timed out or failed is named. The same summary goes to `.llm-debug/latency-scenario-<UTC time>.json`. With the stack down it exits 1 before seeding or sending anything. It needs no `LLM_DEBUG_LOG`; turn that on as well to follow a run up with `make llm-report since=…`.

**Per-call summary** — one object per gateway call, oldest first, with its requests summed:

```bash
jq -s 'group_by(.call) | sort_by(.[0].at) | map({template: .[0].template_id, v: .[0].template_version, attempts: length, input: (map(.input_tokens)|add), output: (map(.output_tokens)|add), cost: (map(.cost // 0)|add), latency_ms: (map(.latency_ms)|add), errors: (map(.error)|unique)})' .llm-debug/*.jsonl
```

`attempts` above 1 means an output-validation retry (each one is a billed request); `errors` lists what failed, `[null]` when nothing did. Use it to spot which step of a message was slow or expensive.

**The matching `llm_calls` rows** — the last hour, oldest first, so they line up with the summary above:

```bash
docker compose exec -T db psql -U ai_trainer -d ai_trainer -c "select template_id, template_version, input_tokens, output_tokens, cost, latency_ms, outcome from llm_calls where created_at > now() - interval '1 hour' order by created_at;"
```

For a `success` row, the summary's tokens and cost equal the row's, and its `latency_ms` is at most the row's (the row also times setup and validation). Decision sets (`safety_screen`, `router_fast`) show `cost: 0` in the summary and `NULL` in the row: their provider reports no cost. A `timeout` or `error` row records 0 tokens and no cost, while the summary still shows what its completed requests billed — that difference is spend the row doesn't count.

**Everything about one call** — after picking a `call` id from the raw lines (`jq '{call, template_id, attempt, error}' .llm-debug/*.jsonl`):

```bash
jq 'select(.call == "<call id>")' .llm-debug/*.jsonl
```

Shows the full instructions, messages, output schema and reply of each attempt — the place to read why an extraction came back wrong, or what the retry prompt told the model.

**Only the failures, retries or slow streams:**

```bash
jq 'select(.error != null) | {at, template_id, attempt, error, latency_ms, partial_reply}' .llm-debug/*.jsonl
jq 'select(.attempt > 1) | {at, template_id, call, attempt, error}' .llm-debug/*.jsonl
jq 'select(.streaming) | {at, template_id, ttft_ms, latency_ms}' .llm-debug/*.jsonl
```

The first finds requests that failed or were cut off by the timeout; the second, validation retries; the third, how long each streamed reply took to show its first text against its whole length.

## End-to-end tests

`tests/e2e/` (pytest-playwright, ADR-0013) runs against the full running app, not a test client, so it needs `make up` (or `make up-build`) first, and `make e2e-install` once to download the Chromium browser. Signed-in pages are reached through `scripts/dev_session.py`, a dev-only script that seeds an active user and a session directly in the database and prints the cookie — never a real Google sign-in, and never a route. It seeds an onboarded user; `uv run python scripts/dev_session.py --not-onboarded` seeds a separate fresh user (reset on every run, onboarding answers included) who lands on the onboarding sport card. Specs are excluded from a bare `uv run pytest` / `make test`; run them explicitly with `make e2e`.

## Production smoke run

`compose.prod.yaml` is the production stack (ADR-0023): Postgres, a one-shot `migrate`, the app, the knowledge worker `ingest` (ADR-0036, #462), Caddy and Grafana Alloy, which relays telemetry (ADR-0030). Only Caddy publishes a port, 443, and it accepts only clients that present a certificate from the Authenticated Origin Pulls CA — in production, Cloudflare. To try it on your machine with test certificates:

```bash
make smoke-setup   # writes .smoke/: test CAs and certificates, a random DB password, an app .env from yours
make smoke-up      # builds ai-trainer:smoke, then starts the stack and waits until it's healthy
cd .smoke
curl -i --cacert origin-ca.pem --cert client.pem --key client-key.pem https://localhost/health
#   HTTP/2 200, strict-transport-security: max-age=31536000, {"database":"ok"}
curl --cacert origin-ca.pem https://localhost/health
#   fails the TLS handshake: curl exits 56 ("certificate required") on TLS 1.3, 35 on TLS 1.2
curl --cacert origin-ca.pem --cert rogue-client.pem --key rogue-client-key.pem https://localhost/health
#   fails too ("unknown ca"): only the AOP CA's certificates count
curl -s -D - -o /dev/null --cacert origin-ca.pem --cert client.pem --key client-key.pem https://localhost/auth/login
#   302 to Google with redirect_uri=https%3A%2F%2Flocalhost%2Fauth%2Fcallback
cd .. && make smoke-down
```

- It needs port 443 free and a filled-in `.env` (the Google keys may be dummies; only the sign-in redirect is checked). `make start` can keep running alongside: the smoke stack is its own Compose project, `ai-trainer-prod`, and publishes nothing else.
- In production `APP_IMAGE` is `ghcr.io/stanislawk/ai-trainer@sha256:<digest>`, `SITE_HOST` the host of `PUBLIC_BASE_URL`, and the config directory (`.env`, `db.env`, `certs/`) is `/opt/ai-trainer`. The smoke run uses a local tag instead, because a local build has no registry digest.
- `ingest` comes up with its own limits, 768 MiB and one CPU: `docker inspect ai-trainer-prod-ingest-1 --format '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}}'` prints `805306368 1000000000`. `make smoke-setup` derives its `.env` from yours, which usually has no `OBJECT_STORAGE_*` keys, since `compose.dev.yaml` supplies them under `make start`. Without them the worker prints `ingest-worker: result=idle reason=not_configured` and waits.
- `make smoke-down` keeps the smoke stack's volumes; `docker compose -p ai-trainer-prod down -v` drops them. Drop them before re-running `make smoke-setup`: it writes a new database password, which an existing volume refuses (`migrate` fails with `password authentication failed`).

**Graceful shutdown smoke.** From the checkout root, run `SHUTDOWN_SMOKE=1 uv run pytest tests/ops/test_graceful_shutdown.py -n 0 -q -rP`. It builds the production image, runs its Uvicorn command and shutdown limits in a disposable local Compose project with a migrated database, and uses scripted model ports. One probe stops the app during a log and checks the draft after restart. The other waits for Uvicorn to cancel an unending reply and checks the container exit. Allow a few minutes. The probes use synthetic settings and a random loopback port, so they can run alongside `make start`, whose dev overlay runs Uvicorn with `--reload`.

**Telemetry in the smoke run.** `make smoke-setup` also writes `.smoke/alloy.env`, which points Alloy at a local [`grafana/otel-lgtm`](https://github.com/grafana/docker-otel-lgtm) on the host instead of Grafana Cloud. Start it before `make smoke-up`:

```bash
docker run --rm -d --name lgtm -p 3000:3000 -p 3100:3100 -p 4317:4317 -p 4318:4318 -p 9090:9090 grafana/otel-lgtm:0.36.0
```

Then open http://localhost:3000 → Explore:
- **Loki** with `{service="app"}` (or `caddy`, `db`, `alloy`) shows that container's lines.
- **Tempo** with a `trace_id` from an app line shows that request's trace. Its resource carries `deployment.environment=production` and `service.version`: `unknown`, or the tag you pass as `RELEASE_TAG=v0.0.0-smoke make smoke-up`, as `deploy.sh` passes the release tag in production (#293).
- **Tempo** with `{resource.service.name="ai-trainer-ingest"}` shows the knowledge worker's traces, one per source (#826). The smoke stack has no bucket, so its worker idles and sends none.
- **Prometheus** shows the host's, Caddy's and Postgres' metrics, about a minute after `make smoke-up`. Alloy remote-writes them to port 9090:
  - `node_filesystem_avail_bytes{mountpoint="/"}`: free space on the Docker VM's root filesystem.
  - `caddy_http_requests_total`: requests per Caddy server.
  - `pg_stat_database_numbackends{datname="ai_trainer"}`: open connections.

`make smoke-up` also sets the password of the database role the Postgres exporter connects as, `ai_trainer_monitor`, from `.smoke/alloy.env` (`deploy/monitor-password.sh`). The role reads statistics and no app table. Caddy serves its metrics only on the internal `metrics` network that it shares with Alloy alone, so `https://localhost/metrics` reaches the app and returns no metrics.

Alloy reads only this Compose project's containers, labels them by `service` alone, and masks email-shaped values. A container that lives only a few seconds, like `migrate`, can exit before Alloy tails it; in production its output reaches the deploy unit's journal (ADR-0030). Without otel-lgtm the stack runs just the same, and Alloy retries in the background.

**Alerts in the smoke run.** [`deploy/grafana/alerts.json`](deploy/grafana/alerts.json) holds the owner's alert rules (ADR-0030, RUNBOOK section 11.7). To try them against the smoke stack and otel-lgtm:

```bash
make alerts-import   # the rules, into http://localhost:3000 with otel-lgtm's own datasources
make smoke-probe     # a stand-in for the Synthetic Monitoring check: probes https://localhost/health every minute
```

- The rules are at http://localhost:3000/alerting/list, in the `ai-trainer` folder.
- "No backup in 26 h" fires straight away, because the smoke run never backs up.
- `docker stop ai-trainer-prod-db-1` fires "Site down" within about 4 minutes.
- `docker stop ai-trainer-prod-alloy-1` fires "No telemetry in 15 min" after about 16 minutes.
- A failed backup is one line pushed to Loki the way Alloy ships it:

```bash
curl -sS -H 'Content-Type: application/json' localhost:3100/loki/api/v1/push --data \
  "{\"streams\":[{\"stream\":{\"job\":\"backup\"},\"values\":[[\"$(date +%s)000000000\",\"backup: result=failed kind=nightly reason=dump exit=1\"]]}]}"
```

That fires "Scheduled job failed" within about a minute. `docker rm -f smoke-probe` stops the probe.

**The dashboard in the smoke run.** [`deploy/grafana/dashboards/overview.json`](deploy/grafana/dashboards/overview.json) is the owner's overview page (ADR-0030, RUNBOOK section 11.9).
- **Import it:** at http://localhost:3000 → *Dashboards → New → Import*, upload the file, choose the `ai-trainer` folder, and *Import*, or *Import (Overwrite)* after a change. It picks otel-lgtm's `Prometheus`, `Loki` and `Tempo` by name, as it picks Grafana Cloud's `grafanacloud-…` ones.
- **Model-call panels:** a log shows there about a minute after it's sent, once the app has exported its metrics.
- **Backup row:** the smoke run never backs up. Push the outcome line of `make backup-check` the way Alloy ships it, with the `curl` above, using `backup: result=ok kind=nightly` as the line.

## Production host

The owner provisions the Hetzner host by following [deploy/RUNBOOK.md](deploy/RUNBOOK.md): stock and price check, Cloud Firewall, the server from [deploy/cloud-init.yaml](deploy/cloud-init.yaml), Cloudflare (Full strict, Origin CA, zone-level AOP) and the server's env files (ADR-0023). Agents never reach the host. `make cloud-init-check` validates the user data before it's used.

The host backs up the database every night: [deploy/backup.sh](deploy/backup.sh) streams `pg_dump` through age, encrypted to the owner's offline key, into a Cloudflare R2 bucket whose lock keeps each copy for its retention window (RUNBOOK section 8). At go-live and then monthly, the owner runs the restore drill, [deploy/restore-drill.sh](deploy/restore-drill.sh), on their laptop: it restores the latest backup into a throwaway Postgres and compares every table's row count with the counts taken at backup time (RUNBOOK section 8.6). `make backup-check` runs both scripts against your local database.

Every day at 02:00 UTC, before the backup, a systemd timer runs `ai-trainer purge-conversations` in the app container. It deletes conversations past `CONVERSATION_RETENTION_DAYS` and logs only `purge: result=ok deleted=<count>`, or `purge: result=failed` when the run fails (ADR-0021, ADR-0030, RUNBOOK section 9).

On the host, Compose commands such as reading logs go through [deploy/compose.sh](deploy/compose.sh), installed as `/opt/ai-trainer/compose.sh`: it supplies the deployed `APP_IMAGE`, which `compose.prod.yaml` requires for every command (RUNBOOK section 12).

## Releasing

Only the owner releases (ADR-0023). Agents cannot tag: `.claude/hooks/guard_release.py` blocks it. A `v*` tag runs [`.github/workflows/release.yml`](.github/workflows/release.yml). Its `build` job pushes `ghcr.io/stanislawk/ai-trainer:<tag>`, fails the run if the image holds an env file or a private key, then attests the image's provenance. The image digest is the job's `digest` output and appears in the run log.

The `release` job then waits for the owner's approval of the `production` environment (Actions → the run → **Review deployments** → `production` → **Approve and deploy**). Once approved, it creates a GitHub Deployment for `production` whose payload is `{"digest": "sha256:…"}`, with status `queued`, which the server's deploy poller picks up. A rejected approval creates no deployment.

Within two minutes, the poller ([deploy/deploy.sh](deploy/deploy.sh), RUNBOOK section 10) does the following:

1. Verifies the image's provenance; an image that fails is never pulled.
2. Pulls the image by digest.
3. Backs up the database.
4. Runs `migrate`, then starts the new app.
5. Checks `https://<domain>/health`.

The deployment's status then reads `success`. Or it reads `failure` with the reason, and the previous app image serves again; the database is never rolled back. The poller acts only on the newest deployment that the `release` job created from a `v*` tag.

```bash
git tag v0.1.0 && git push origin v0.1.0      # owner only; any other tag runs nothing
gh run watch                                  # pick the "Release" run; approve when it waits at `release`
gh api repos/stanislawK/ai-trainer/deployments --jq '.[0] | {id, ref, environment, payload}'   # owner only
gh api repos/stanislawK/ai-trainer/deployments/<id>/statuses --jq '.[0].state'                 # queued, then in_progress, then success
gh attestation verify oci://ghcr.io/stanislawk/ai-trainer@sha256:<digest> -R stanislawK/ai-trainer \
  --signer-workflow stanislawK/ai-trainer/.github/workflows/release.yml
docker logout ghcr.io; docker pull --platform linux/amd64 ghcr.io/stanislawk/ai-trainer@sha256:<digest>   # public: no login; amd64 only
```

The first release creates the GHCR package as private, so its visibility is set to public once by hand ([deploy/github-hardening.md](deploy/github-hardening.md), section 4).

## Running locally without Docker

```bash
make install
cp .env.example .env      # then point DATABASE_URL at a Postgres you have running
make css                  # compiles static/css/app.css — Docker does this at image build time; a local run needs it too
uv run uvicorn ai_trainer.main:app_factory --factory --reload
```

Integration tests need a real PostgreSQL with pgvector reachable at `DATABASE_URL` — the simplest way is `make up` (or just `docker compose up -d db`) and let the app connect to `localhost:5432`. Nothing else to prepare: integration and migration tests run on their own `<db>_test` on that server, which the suite creates when it is missing and rebuilds when `migrations/` changed. The app's database keeps its rows and schema. `make test-db-reset` rebuilds `<db>_test` by hand; that and any rebuild end another test run in the same checkout. Only a loopback host is accepted, and `PGHOSTADDR` and `PGSERVICE` must be unset (ADR-0013). The suite runs in parallel, one pytest-xdist worker per core (`-n auto` in `pyproject.toml`); add `-n 0` for a serial run, e.g. to debug with `pdb`. Tests that share state run on one worker: read ADR-0013's #328 note before adding one that creates tables, commits real rows or writes into `src/`.

## Project structure

```
.
├── CLAUDE.md               # agent instructions: workflow, stack, non-negotiables
├── Dockerfile, compose.yaml, Makefile
├── docs/
│   ├── prd/                # product requirements (what & why) — one Approved at a time
│   ├── adr/                # architecture decisions (how) — stack, testing, workflow
│   └── templates/          # templates for adding a PRD/ADR/ticket
├── src/ai_trainer/         # hexagonal architecture (ADR-0003):
│   ├── domain/              #   entities, value objects, sport plugins — stdlib + Pydantic only
│   ├── application/         #   use cases; ports as typing.Protocol in application/ports/
│   ├── adapters/            #   concrete implementations of ports (DB, external services, …)
│   ├── llm/                 #   router, specialists, prompt templates (ADR-0007/0008)
│   ├── mcp/                 #   FastMCP server and tools (ADR-0010)
│   ├── knowledge/           #   retrieval and ingestion (ADR-0011)
│   ├── web/                 #   FastAPI routes, templates, static files (ADR-0012)
│   └── main.py               #   composition root — the only place concrete classes are wired
├── tests/
│   ├── unit/                # domain + application, with fakes
│   ├── integration/         # real PostgreSQL, adapters, routes, MCP
│   ├── ops/                 # deploy/, scripts/, compose, Grafana JSON (not src/)
│   └── e2e/                 # pytest-playwright against the running stack
└── .claude/                 # agent rules and skills that automate the workflow above
```

`src/ai_trainer/` is the authoritative layout in [ADR-0003](docs/adr/0003-application-architecture.md); this tree is a convenience snapshot and may lag it slightly.

## How work happens

Tickets are GitHub Issues, implemented in parallel, one worktree each, through a checked plan, a hands-on acceptance gate on the `make start` stack for UI changes, and a draft PR that a human reviews and merges into `main` (ADR-0035). See [CLAUDE.md](CLAUDE.md) for the full loop.
