# Commands

Full CLI and `Makefile` command reference for `ai-trainer`. Everyday dev/check commands are also summarized in [AGENTS.md](../AGENTS.md), [CLAUDE.md](../CLAUDE.md) and [Makefile](../Makefile).

## Dev, checks & migrations

```bash
uv sync                                      # install dependencies
uv run pytest                                # tests, in parallel (pytest-xdist -n auto); add -n 0 for serial
make test-fast                               # unit + integration, stops on first failure
make test-ops                                # ops-script tests (deploy/, scripts/, compose*.yaml, Grafana JSON)
uv run ruff check . && uv run ruff format --check .
uv run mypy                                  # strict type check
uv run lint-imports                          # layer-boundary check (ADR-0003)
make squawk                                  # squawk on SQL of migration revisions new since origin/main (ADR-0024)
uv run python scripts/generate_openapi.py    # regenerate docs/api/openapi.json (never hand-edit it)
make check                                   # everything CI runs
uv run alembic upgrade head                  # apply database migrations
docker compose up -d                         # app + postgres
make start                                   # dev loop: app + postgres with uvicorn --reload and live Tailwind CSS rebuild (foreground)
make design-studio                           # local Design Studio on :8010 (ADR-0019)
```

## Worktrees & ticket queue (ADR-0035)

```bash
make worktree issue=<n>                      # ticket <n> in ../ai-trainer-<n> on <area>/<n>-<slug> with migrated ai_trainer_wt<n>
make antigravity-worktree issue=<n>          # init an Antigravity New Worktree checkout in place: branch, .env, migrated DB, uv sync
make worktree-rm issue=<n>                   # remove ../ai-trainer-<n> and drop its DB; refuses on uncommitted changes, keeps branch
make worktree-prune                          # remove every ticket worktree whose PR is merged, with its DB and branch (#366)
make stack-owner                             # which checkout `make start` serves: none, self, or other <path> (exit 3)
make next-tickets                            # ready, parallel-safe todo tickets against in-flight work (`scripts/next_tickets.py`)
```

## E2E & evals (ADR-0009, ADR-0034)

```bash
uv run playwright install chromium           # one-time browser download for e2e
uv run pytest tests/e2e -n 0                 # e2e specs, serial (needs `docker compose up`; excluded from `uv run pytest`)
uv run ai-trainer-evals run <template-id> [--version N] [--promote]   # full eval run; only --promote writes baseline (costs money)
uv run ai-trainer-evals smoke <set-id>|--all # per-change smoke sets in evals/smoke/ (real models, costs cents)
make latency-scenario [sport=gym]            # replay latency scenario on `make start`, p50/p95 per log turn (ADR-0026; costs money)
```

## Data, catalogue & knowledge CLIs

```bash
uv run ai-trainer purge-conversations        # delete conversations past CONVERSATION_RETENTION_DAYS (ADR-0021)
uv run ai-trainer llm-debug-report [--since <ISO time>]       # summarize LLM_DEBUG_LOG lines per template (ADR-0018)
uv run ai-trainer import-exercises           # upsert exercise catalogue from pinned dataset commit; idempotent (ADR-0031)
uv run ai-trainer backfill-gym-sessions      # write pre-typed-table gym sessions into typed tables; idempotent (ADR-0032)
uv run ai-trainer feedback-report [--since <ISO time>]        # counts of content-free feedback events per kind/template/field (ADR-0034)
uv run ai-trainer storage-check              # probe private uploads bucket + presigned URL + public media probe (`make storage-check`, ADR-0033)
uv run ai-trainer ingest-worker [--once]     # ingest `uploaded` knowledge sources outside web process (`make ingest-once`, ADR-0036)
uv run ai-trainer rebuild-knowledge-index [--memory-mb N]     # REINDEX CONCURRENTLY chunks HNSW index (`make rebuild-knowledge-index`, ADR-0036)
uv run ai-trainer generate-exercise-picture "<name>" [--out <dir>] [--store] [--admin <email>]   # admin exercise picture generation; costs money (ADR-0031, #533, #535)
uv run ai-trainer import-wger-pictures [--limit N] [--admin <email>]   # import wger authored pictures (`make import-wger-pictures`, costs cents, ADR-0031)
make search-knowledge q="<question>" [sport=gym]              # call search_knowledge as seeded dev user; one embedding call (ADR-0036, #424)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py list                     # covered production knowledge sources (ADR-0036)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-pmc <manifest.json> # stage PMC papers as `proposed` (ADR-0036)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-file <template.json> <file> # stage local file via presigned PUT (ADR-0036)
```

## Ops, smoke & release (owner only for production releases — ADR-0023, ADR-0030)

```bash
make cloud-init-check                        # validate deploy/cloud-init.yaml with Debian 13's cloud-init
make alloy-check                             # alloy fmt --test + validate on deploy/alloy/config.alloy (`config=<file>` checks another)
make backup-check                            # round-trip deploy/backup.sh and restore drill against `make start` DB with throwaway age key
make smoke-setup && make smoke-up            # compose.prod.yaml locally behind Caddy with test certs; `make smoke-down` stops it
make alerts-import && make smoke-probe       # import deploy/grafana/alerts.json into local otel-lgtm + health probe; never Grafana Cloud
git tag v0.1.0 && git push origin v0.1.0     # release, owner only: starts release.yml (agents never tag)
gh run watch                                 # release, owner only: approve in Actions → Review deployments → production
gh api repos/stanislawK/ai-trainer/deployments  # release, owner only: approved deployment status
```
