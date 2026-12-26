.PHONY: install css design-studio design-studio-css test test-fast test-ops test-unit test-integration test-db-reset coverage lint format format-check \
	typecheck import-lint module-size-check check-quick squawk uv-pins-check suppressions-check openapi openapi-check check up up-build start stop down logs ps \
	health smoke-setup smoke-up smoke-down alloy-check cloud-init-check backup-check migrate purge-conversations import-exercises backfill-gym-sessions storage-check import-wger-pictures ingest-once rebuild-knowledge-index search-knowledge llm-report latency-scenario evals e2e-install e2e worktree codex-worktree antigravity-worktree worktree-rm worktree-prune stack-owner next-tickets seed seed-list

# The checkout's own database (ADR-0035): the last path segment of DATABASE_URL in its .env,
# read by compose.yaml, so `make start` in a ticket's worktree serves `ai_trainer_wt<n>`.
# Quotes are dropped and the last line wins, as Settings reads it. Empty (no .env, no
# DATABASE_URL) falls back to compose's default, `ai_trainer`.
export APP_DB_NAME := $(shell sed -n 's|^DATABASE_URL=.*/\([^/?]*\).*|\1|p' .env 2>/dev/null | tr -d "\"'" | tail -n 1)

install: ## Install dependencies (uv sync)
	uv sync

css: ## Compile the Tailwind CSS v4 + daisyUI 5 stylesheet locally (no Node, ADR-0012)
	./scripts/build_css.sh

design-studio: ## Serve the local Design Studio (mocks, archived Claude Design files, parity reviews) on http://127.0.0.1:8010 (ADR-0019). Usage: make design-studio [port=8010]
	uv run python -m scripts.design_studio serve $(if $(port),--port $(port))

design-studio-css: ## Compile .designs/_build/studio.css for local Design Studio mocks (no Node, ADR-0019)
	uv run python -m scripts.design_studio build-css

test: ## Run the full test suite
	uv run pytest

test-fast: ## Agents' inner loop: unit + integration, no ops-script tests, stops at the first failure (needs `make up`)
	uv run pytest tests/unit tests/integration -n auto --ff -x

test-ops: ## Ops-script tests (deploy/, scripts/, compose*.yaml, Grafana JSON; no services needed)
	uv run pytest tests/ops -n auto

test-unit: ## Run unit tests only (no external services needed)
	uv run pytest tests/unit

test-integration: ## Run integration tests (needs `make up` first)
	uv run pytest tests/integration

test-db-reset: ## Rebuild the test suite's own database, <db>_test, from migrations/; the app's database is untouched (ADR-0013, #878)
	uv run python -m tests.database

coverage: ## Line coverage report for src/ai_trainer and scripts
	uv run pytest --cov=ai_trainer --cov=scripts --cov-report=term-missing

lint: ## Ruff lint
	uv run ruff check .

format: ## Ruff format (writes changes)
	uv run ruff format .

format-check: ## Ruff format check (no changes)
	uv run ruff format --check .

typecheck: ## mypy --strict
	uv run mypy

import-lint: ## Check layer boundaries (import-linter, ADR-0003)
	uv run lint-imports

squawk: ## Lint the SQL of migration revisions new since origin/main with squawk (ADR-0024). Usage: make squawk [base=origin/main]
	uv run python scripts/squawk_migrations.py $(if $(base),--base $(base))

uv-pins-check: ## Fail when the uv pins (Dockerfile, ci.yml, evals.yml) and the uv_build range in pyproject.toml differ (ADR-0002, #310)
	uv run python scripts/check_uv_pins.py

suppressions-check: ## Fail on a type: ignore, noqa or pragma without a code and a reason (ADR-0002, #440)
	uv run python scripts/check_suppressions.py

module-size-check: ## Fail on a module under src/ over 400 lines without an exemption (ADR-0003)
	uv run pytest tests/unit/test_module_size.py -q

openapi: ## Regenerate the OpenAPI snapshot (docs/api/openapi.json)
	uv run python scripts/generate_openapi.py

openapi-check: openapi ## Fail if docs/api/openapi.json is out of date (CI drift check)
	git diff --exit-code -- docs/api/openapi.json

check-quick: lint format-check typecheck import-lint suppressions-check module-size-check ## Cheap checks after a review fix, plus test-ops when scripts/ci_changes.py says the diff needs it, uncommitted files included (#922); `make check` stays the full gate
	@needed="$$(uv run python scripts/ci_changes.py --base origin/main --worktree)" || exit 1; \
	case "$$needed" in *ops=true*) $(MAKE) test-ops ;; esac

check: lint format-check typecheck import-lint squawk uv-pins-check suppressions-check openapi-check cloud-init-check alloy-check test ## Everything CI runs

up: ## Start app + postgres in the background
	docker compose up -d

up-build: ## Rebuild images, then start app + postgres
	docker compose up -d --build

start: ## Dev loop: app + postgres with uvicorn --reload, a live Tailwind CSS rebuild and a one-shot migrate step (#64) over src/ (foreground; needs a 2nd terminal for make health/make logs)
	docker compose -f compose.yaml -f compose.dev.yaml build
ifdef AI_TRAINER_REVIEW_ID
	@# A new stack can appear during the build. Never adopt or recreate it.
	@.venv/bin/python -c 'from scripts.codex_review_browser import check_start; check_start("empty")'
	docker compose -f compose.yaml -f compose.dev.yaml up --no-recreate --no-build --no-start
	@.venv/bin/python -c 'from scripts.codex_review_browser import check_start; check_start("created")'
	docker compose -f compose.yaml -f compose.dev.yaml up --no-recreate --no-build --detach
	@.venv/bin/python -c 'from scripts.codex_review_browser import check_start; check_start("running")'
	docker compose -f compose.yaml -f compose.dev.yaml watch --no-up
else
	@# Foreground first: `watch` streams only `app`, so a failing `migrate` (a blank Google key, #72) would
	@# show as a bare "exit 1". Here its output reaches this terminal and a failure stops `make`.
	docker compose -f compose.yaml -f compose.dev.yaml run --rm migrate
	docker compose -f compose.yaml -f compose.dev.yaml watch
endif

stop: ## Stop the make start stack (keeps the postgres volume)
	docker compose -f compose.yaml -f compose.dev.yaml down

down: ## Stop and remove the stack (keeps the postgres volume)
	@# --remove-orphans: without the dev overlay, `make start`'s `storage` would keep running.
	docker compose down --remove-orphans

logs: ## Follow container logs (includes the one-shot migrate service from `make start`, #64)
	docker compose -f compose.yaml -f compose.dev.yaml logs -f

ps: ## Show container + healthcheck status (includes the one-shot migrate service from `make start`, #64)
	docker compose -f compose.yaml -f compose.dev.yaml ps -a

health: ## Curl the running app's health endpoint
	curl -sS http://localhost:8000/health

# The production stack run locally (#221): a locally built image instead of a registry digest,
# localhost as the site, and .smoke/ (from `make smoke-setup`) as the config directory.
# `env` makes it one command, so deploy/monitor-password.sh can take it as its arguments.
SMOKE_COMPOSE = env APP_IMAGE=ai-trainer:smoke SITE_HOST=localhost CONFIG_DIR=.smoke docker compose -f compose.prod.yaml

smoke-setup: ## Write .smoke/: test certificates, a database password and an app .env from yours (#221)
	./deploy/smoke-setup.sh

smoke-up: ## Build the image and run compose.prod.yaml locally behind Caddy on https://localhost (#221; needs `make smoke-setup`)
	docker build -t ai-trainer:smoke .
	$(SMOKE_COMPOSE) up -d --wait
	./deploy/monitor-password.sh .smoke/alloy.env $(SMOKE_COMPOSE)

smoke-down: ## Stop the smoke stack (keeps its volumes; add `-v` by hand to drop them)
	$(SMOKE_COMPOSE) down

# The Synthetic Monitoring check's stand-in (#277): its own container, outside the compose
# project, so Alloy's Docker discovery never ships its lines. `docker rm -f smoke-probe` stops it.
smoke-probe: ## Probe https://localhost/health every minute as Synthetic Monitoring would, into the local otel-lgtm (#277; needs `make smoke-up`)
	docker rm -f smoke-probe >/dev/null 2>&1 || true
	docker run -d --name smoke-probe -v "$(abspath deploy/grafana/smoke-probe.alloy):/etc/alloy/config.alloy:ro" \
		-v "$(abspath .smoke):/smoke:ro" $(ALLOY_IMAGE) run --storage.path=/tmp/alloy /etc/alloy/config.alloy

alerts-import: ## Import deploy/grafana/alerts.json into the local otel-lgtm Grafana at http://localhost:3000 (#277)
	./deploy/grafana/import-alerts.sh http://localhost:3000 prometheus loki

ALLOY_IMAGE = grafana/alloy:v1.20.1@sha256:2aa2099af76c0098d4af7a4d6e48f86cb66dc1a000222ad927a1c67c6542d13f
config ?= deploy/alloy/config.alloy

# Placeholders for the load step: no network, so nothing is ever sent.
ALLOY_CHECK_ENV = -e GRAFANA_CLOUD_OTLP_URL=http://127.0.0.1:1 -e GRAFANA_CLOUD_OTLP_USER=check \
	-e GRAFANA_CLOUD_METRICS_URL=http://127.0.0.1:1/api/v1/write -e GRAFANA_CLOUD_METRICS_USER=check \
	-e POSTGRES_MONITOR_PASSWORD=check0123456789abcdef0123 \
	-e GRAFANA_CLOUD_LOGS_URL=http://127.0.0.1:1/loki/api/v1/push -e GRAFANA_CLOUD_LOGS_USER=check \
	-e GRAFANA_CLOUD_TOKEN=check
# prometheus.exporter.unix opens the host's /proc and /sys when it is built, as compose.prod.yaml
# mounts them (#273); here they are the Docker VM's.
ALLOY_CHECK_MOUNTS = -v /proc:/host/proc:ro -v /sys:/host/sys:ro -v /:/host/root:ro

alloy-check: ## Format-check, validate and load the Alloy config with the image compose.prod.yaml runs (ADR-0030, #272); `config=<file>` checks another
	docker run --rm -v "$(abspath $(config)):/check/config.alloy:ro" $(ALLOY_IMAGE) fmt --test /check/config.alloy
	docker run --rm $(ALLOY_CHECK_MOUNTS) -v "$(abspath $(config)):/check/config.alloy:ro" $(ALLOY_IMAGE) validate /check/config.alloy
	@# `validate` skips what fails only when components are built, like a regex RE2 rejects.
	@cid=$$(docker run -d --network none $(ALLOY_CHECK_ENV) $(ALLOY_CHECK_MOUNTS) -v "$(abspath $(config)):/check/config.alloy:ro" \
		$(ALLOY_IMAGE) run --storage.path=/tmp/alloy /check/config.alloy) && sleep 6; \
	running=$$(docker inspect -f '{{.State.Running}}' $$cid); \
	[ "$$running" = true ] || docker logs $$cid 2>&1 | grep -E '^Error'; \
	docker rm -f $$cid >/dev/null; \
	[ "$$running" = true ] && echo "alloy-check: $(config) loads"

cloud-init-check: ## Validate deploy/cloud-init.yaml with Debian 13's own cloud-init (ADR-0023, #222)
	docker run --rm -e DEBIAN_FRONTEND=noninteractive -v "$(CURDIR)/deploy:/src/deploy:ro" -w /src debian:trixie sh -c \
		'apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends cloud-init >/dev/null && cloud-init schema --config-file deploy/cloud-init.yaml'

backup-check: ## Round-trip deploy/backup.sh and deploy/restore-drill.sh against the local stack with a throwaway key, in Debian 13 with the host's age and rclone (#223, #224; needs `make start`)
	docker run --rm -e DEBIAN_FRONTEND=noninteractive -v /var/run/docker.sock:/var/run/docker.sock -v "$(CURDIR)/deploy:/src/deploy:ro" -w /src debian:trixie sh -c \
		'apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends age rclone docker-cli >/dev/null && deploy/backup-check.sh'

seed: ## Rebuild one synthetic local user from named scenarios, in this checkout's own database only (ADR-0013, #881, #882; needs `make up`). Usage: make seed [s="admin gym"] [as=review-12] [today=2026-09-15] [open=1]
	uv run python -m scripts.seed $(s) $(if $(as),'--as=$(as)') $(if $(today),'--today=$(today)') $(if $(filter 1 true yes,$(open)),--open)

seed-list: ## Show the seed scenarios and what each combines with (ADR-0013, #881)
	uv run python -m scripts.seed --list

worktree: ## Start ticket <n> in ../ai-trainer-<n> on its <area>/<n>-<slug> branch with its own migrated database ai_trainer_wt<n> and print its path; /apply-ticket enters it from the same Claude tab (ADR-0035, #366). Needs Postgres up and gh access. Usage: make worktree issue=<n>
	uv run python -m scripts.worktree create '$(issue)'

codex-worktree: export UV_CACHE_DIR := $(CURDIR)/.acceptance/uv-cache
codex-worktree: ## Create or resume the Codex checkout inside the main workspace, preserving legacy siblings. Usage: make codex-worktree issue=<n>
	uv run python -m scripts.worktree codex '$(issue)'

antigravity-worktree: ## Initialize an already-created Antigravity worktree for ticket <n>: switch onto <area>/<n>-<slug> from origin/main, write .env, create and migrate ai_trainer_wt<n>, and run uv sync (ADR-0035). Run inside the worktree, never main. Usage: make antigravity-worktree issue=<n>
	uv run python -m scripts.worktree init '$(issue)'

worktree-rm: ## Remove the ticket's checkout, found by folder or branch, and drop ai_trainer_wt<n> and ai_trainer_wt<n>_test; refuses while the worktree has uncommitted changes, keeps the branch (ADR-0035). Usage: make worktree-rm issue=<n>
	uv run python -m scripts.worktree remove '$(issue)'

worktree-prune: ## Remove every ticket checkout whose PR is merged, wherever git lists it, with its databases and branch; keeps open ones, any with uncommitted changes and any branch without a ticket number (ADR-0035, #366, #880)
	uv run python -m scripts.worktree prune

stack-owner: ## Print which checkout `make start` serves: none, self, or other <path> (exit 3) (ADR-0035, #366)
	uv run python -m scripts.worktree stack-owner

next-tickets: ## List ready, parallel-safe todo tickets against in-flight work in one `gh` call (ADR-0035)
	uv run python -m scripts.next_tickets

migrate: ## Apply database migrations (Alembic)
	uv run alembic upgrade head

purge-conversations: ## Delete conversations past CONVERSATION_RETENTION_DAYS and print how many (ADR-0021); needs the stack's database up
	uv run ai-trainer purge-conversations

import-exercises: ## Upsert the exercise catalogue from the pinned dataset commit and print the outcome (ADR-0031); needs the stack's database up
	uv run ai-trainer import-exercises

backfill-gym-sessions: ## Write gym sessions logged before the typed tables into them; payloads stay as stored, a second run writes nothing (ADR-0032); needs the stack's database up
	uv run ai-trainer backfill-gym-sessions

storage-check: ## Put, read back and delete a probe object in the local uploads bucket, check it is private and try a short presigned link, then read a media probe anonymously (ADR-0033, #553); runs in the app container, needs `make start` and no R2 account
	docker compose -f compose.yaml -f compose.dev.yaml exec -T -e MEDIA_PUBLIC_BASE_URL=http://storage:7070/ai-trainer-media app ai-trainer storage-check

import-wger-pictures: ## Import wger's authored pictures into the local media bucket as `suggested` links on the catalogue exercise Jev picks; [limit=N] reads only the first N images, [admin=<email>] names the admin (default the one ADMIN_EMAILS entry) (ADR-0031, #552, #555); runs in the app container, needs `make start` and the imported catalogue; real requests to wger.de and real Jev calls (costs cents)
	docker compose -f compose.yaml -f compose.dev.yaml exec -T app ai-trainer import-wger-pictures $(if $(limit),--limit $(limit)) $(if $(admin),--admin $(admin))

ingest-once: ## Drain the knowledge sources waiting as `uploaded` by hand, then exit (ADR-0036, #423); `make start`'s `ingest` container does this on its own, and this runs in it, never in `app` (#462); each embedding batch is a real OpenRouter call (costs fractions of a cent)
	docker compose -f compose.yaml -f compose.dev.yaml exec -T ingest ai-trainer ingest-worker --once

rebuild-knowledge-index: ## Rebuild the chunks' HNSW index online after a bulk load at a raised maintenance_work_mem, then reset it (#462); needs `make start`. Usage: make rebuild-knowledge-index [mb=256]
	docker compose -f compose.yaml -f compose.dev.yaml exec -T ingest ai-trainer rebuild-knowledge-index $(if $(mb),--memory-mb $(mb))

llm-report: ## Summarize the LLM debug log per template and model (#179); fails when there is no log. Usage: make llm-report [since=2026-10-18T20:00Z]
	uv run ai-trainer llm-debug-report $(if $(since),--since $(since))

search-knowledge: ## Call search_knowledge as the seeded dev user and print its result as JSON (ADR-0036, #424); one real embedding call (about $0.00001). Needs the database `make start` uses. Usage: make search-knowledge q="how often should I deload?" [sport=gym] [limit=5]
	uv run python -m scripts.search_knowledge "$(q)" $(if $(sport),--sport $(sport)) $(if $(limit),--limit $(limit))

latency-scenario: ## Replay the latency scenario on the running app and print p50/p95 per log turn (ADR-0026, #185) — calls real models, costs money. Needs `make start`. Usage: make latency-scenario [url=http://localhost:8000] [sport=gym]
	uv run python -m scripts.latency_scenario $(if $(url),--url $(url)) $(if $(sport),--sport $(sport))

evals: ## Run prompt or decision-set evals at the app's version unless version= is given — costs money, run on purpose; promote=1 writes the baseline. Usage: make evals template=<id> max_usd=1 [version=2] [model=openai/gpt-5] [repeat=3] [promote=1]
	uv run ai-trainer-evals run $(template) $(if $(max_usd),--max-usd $(max_usd)) $(if $(version),--version $(version)) $(if $(model),--model $(model)) $(if $(repeat),--repeat $(repeat)) $(if $(promote),--promote)

e2e-install: ## One-time Playwright browser download for e2e specs (no --with-deps: needs sudo, Linux-only)
	uv run playwright install chromium

e2e: migrate ## Run pytest-playwright specs against the running compose stack (needs `make up` first)
	uv run pytest tests/e2e -n 0
