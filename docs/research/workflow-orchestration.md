# Research — Workflow orchestration and graph libraries for M4 planning

| | |
|---|---|
| Ticket | #818 |
| Read on | 2026-12-20 |
| Feeds | M4 Plan it (PRD 0014 B9–B11, F4); future ADR for planning-flow orchestration |

## Questions

1. What are the four candidate orchestration options and what exact `uv.lock` footprint does each add to this repository?
2. For each option, what database tables are created, who runs the migrations (runtime DDL vs Alembic), and what state is persisted?
3. What re-runs after a process kill or crash, and how does human-in-the-loop pause/resume behave across restarts?
4. How does each option interact with Pydantic AI token streaming and `OpenRouterGateway.stream`'s producer-task / cancel-scope pattern?
5. How does each option fit ADR-0004 (persistence), ADR-0007 invariant 2 (LLM gateway), ADR-0021 (conversations and retention), ADR-0024 (migration safety), and ADR-0008 (routing and prompt templates)?
6. What M4 measurement slice (steps, fixtures, and eight numbered tests including process-kill and answer-after-restart) should benchmark the shortlisted option before locking an ADR?

## Findings

### 1. Candidate options and measured `uv.lock` additions

All measurements ran on 2026-12-20 with `uv 0.13.6 (329bf9448 2026-10-26 aarch64-apple-darwin)` against a temporary copy of this repo's `pyproject.toml` and `uv.lock` using `uv add --no-sync <pkg>` (repo files were never modified), and were re-verified verbatim via `tomllib` diffing in `.venv/bin/python`. The repository baseline `uv.lock` contains **141 packages**, including `pydantic-ai-slim==2.66.0`, `pydantic-graph==2.66.0`, and `pydantic-evals==2.66.0`. Baseline `uv.lock` contains `httpx2`, not `httpx`, so `httpx==0.29.0` below is a new addition rather than a bump. `python-dateutil==4.0.0` (DBOS), `python-dateutil==2.9.0.post0` (Prefect), and `meteorjson==3.13.0` (LangGraph) are verbatim `uv.lock` resolutions as of 2026-12-20.

| Option | Package / extra measured | Added packages | Bumped / changed existing | Notable transitive dependencies |
|---|---|---:|---:|---|
| 1. Plain async functions | none (stdlib + SQLAlchemy/Alembic) | 0 | 0 | none (repo `uv.lock`, 2026-12-20) |
| 2. `pydantic-graph` | already installed (`pydantic-graph==2.66.0`) | 0 | 0 | required by `pydantic-ai-slim==2.66.0` (`.venv/lib/python3.14/site-packages/pydantic_ai_slim-2.66.0.dist-info/METADATA:37`, 2026-12-20) |
| 3a. LangGraph (core) | `langgraph` (`1.3.5`) | 18 | 0 | `langchain-core==1.9.5`, `langchain-protocol==0.0.22`, `langgraph-checkpoint==4.4.1`, `langgraph-prebuilt==1.2.0`, `langgraph-sdk==0.4.17`, `langsmith==0.18.0`, `httpx==0.29.0`, `ormsgpack==1.13.1`, `xxhash==4.1.0`, `zstandard==0.26.0` (measured, 2026-12-20) |
| 3b. LangGraph + Postgres | `langgraph` + `langgraph-checkpoint-postgres` (`3.3.0`) | 20 | 0 | adds `langgraph-checkpoint-postgres==3.3.0` and `psycopg-pool==3.3.4` on top of 3a (measured, 2026-12-20) |
| 4a. Pydantic AI durable exec (DBOS) | `pydantic-ai-slim[dbos]` (`dbos==3.9.0`) | 3 | 0 | `dbos==3.9.0`, `croniter==8.0.0`, `python-dateutil==4.0.0` (measured, 2026-12-20) |
| 4b. Pydantic AI durable exec (Temporal) | `pydantic-ai-slim[temporal]` (`temporalio==1.38.0`) | 3 | 0 | `temporalio==1.38.0`, `nexus-rpc==1.6.0`, `types-protobuf==7.37.0.20261218` (measured, 2026-12-20; requires an external Temporal server) |
| 4c. Pydantic AI durable exec (Prefect) | `pydantic-ai-slim[prefect]` (`prefect==3.9.8`) | 45 | 3 | `prefect==3.9.8`, `aiosqlite==0.22.1`, `asyncpg==0.32.0`, `docker==7.2.0`, `redis==8.2.1`, `prometheus-client==0.27.0`, `apprise==2.4.0`, `amplitude-analytics==1.3.0`, `griffe==2.3.0`, `graphviz==0.21`, `httpx==0.29.0`, `typer==0.29.5`; downgrades `fastapi` (`0.166.0→0.165.2`), bumps `python-slugify` (`8.0.4→9.2.1`) and `uncalled-for` (`0.6.2→0.7.0`) (measured, 2026-12-20) |

Exact added package lists from the temporary `uv.lock` diffs (2026-12-20):

- `langgraph` (+18): `distro==1.9.0`, `httpcore==1.0.9`, `httpx==0.29.0`, `jsonpatch==1.49`, `jsonpointer==3.12`, `langchain-core==1.9.5`, `langchain-protocol==0.0.22`, `langgraph==1.3.5`, `langgraph-checkpoint==4.4.1`, `langgraph-prebuilt==1.2.0`, `langgraph-sdk==0.4.17`, `langsmith==0.18.0`, `meteorjson==3.13.0`, `ormsgpack==1.13.1`, `requests-toolbelt==1.0.0`, `uuid-utils==1.3.0`, `xxhash==4.1.0`, `zstandard==0.26.0`.
- `langgraph-checkpoint-postgres` (+2 over `langgraph`, +20 total): `langgraph-checkpoint-postgres==3.3.0`, `psycopg-pool==3.3.4`.
- `pydantic-ai-slim[dbos]` (+3): `croniter==8.0.0`, `dbos==3.9.0`, `python-dateutil==4.0.0`.
- `pydantic-ai-slim[temporal]` (+3): `nexus-rpc==1.6.0`, `temporalio==1.38.0`, `types-protobuf==7.37.0.20261218`.
- `pydantic-ai-slim[prefect]` (+45): `aiosqlite==0.22.1`, `amplitude-analytics==1.3.0`, `apprise==2.4.0`, `asgi-lifespan==2.1.0`, `asyncpg==0.32.0`, `burner-redis==0.1.7`, `cloudpickle==3.1.3`, `coolname==5.0.0`, `cronsim==2.9`, `dateparser==1.5.1`, `docker==7.2.0`, `fsspec==2026.9.0`, `graphviz==0.21`, `griffe==2.3.0`, `griffecli==2.3.0`, `h2==4.4.1`, `hpack==4.2.0`, `httpcore==1.0.9`, `httpx==0.29.0`, `humanize==4.17.0`, `hyperframe==6.1.0`, `jinja2-humanize-extension==0.4.1`, `jsonpatch==1.49`, `jsonpointer==3.12`, `markdown==3.11.4`, `oauthlib==4.0.1`, `prefect==3.9.8`, `prometheus-client==0.27.0`, `pydantic-extra-types==2.11.1`, `pydocket==0.36.2`, `python-dateutil==2.9.0.post0`, `python-json-logger==4.2.0`, `pytz==2026.6`, `readchar==4.2.2`, `redis==8.2.1`, `requests-oauthlib==2.0.0`, `rfc3339-validator==0.1.4`, `ruamel-yaml==0.19.1`, `semver==3.2.2`, `shellingham==1.5.4`, `six==1.17.0`, `toml==0.10.2`, `typer==0.29.5`, `tzlocal==5.4.5`, `whenever==0.11.1`.

### 2. Created tables, migrator, and saved state contents

- **1. Plain async functions:** Creates no library tables. Any durable planning-run state (for example a draft-plan run row, step status, or pending choice-card payload) lives in app-owned SQLAlchemy tables migrated exclusively by **Alembic**, storing only the domain fields the app chooses (`user_id`, plan draft JSONB, status, timestamps) (`docs/adr/0004-persistence.md`, read 2026-12-20).
- **2. `pydantic-graph` (`2.66.0`):** Creates no tables and has no built-in migrator or state snapshotting. `pydantic_graph.persistence` was **removed in V2** because of the complexity of consistent snapshotting with parallel execution ([Pydantic AI Graph Builder docs](https://pydantic.dev/docs/ai/graph/builder/), [Pydantic AI Migration docs](https://pydantic.dev/docs/ai/overview/migration/), read 2026-12-20). Confirmed against installed `.venv/lib/python3.14/site-packages/pydantic_graph/__init__.py` (version `2.66.0`, read 2026-12-20), which exports `GraphBuilder`, `Graph`, `GraphRun`, `Step`, `BaseNode`, `Decision`, `Fork`, and `Join`, with no persistence module. Persistence would have to be implemented by the app via SQLAlchemy + Alembic, identical to Option 1.
- **3. LangGraph (`langgraph==1.3.5`, `langgraph-checkpoint-postgres==3.3.0`) — Graph API and Functional API:** Both APIs share the same checkpointer interface and Postgres schema. `PostgresSaver.setup()` runs its own DDL at runtime (not Alembic) to create and upgrade four tables ([LangGraph persistence docs](https://docs.langchain.com/oss/python/langgraph/persistence), [LangGraph add-memory docs](https://docs.langchain.com/oss/python/langgraph/add-memory), [LangGraph checkpointers docs](https://docs.langchain.com/oss/python/langgraph/checkpointers), read 2026-12-20):
  - `checkpoint_migrations`: tracks applied checkpointer schema version (`v`).
  - `checkpoints`: keyed by `(thread_id, checkpoint_ns, checkpoint_id)`; stores `parent_checkpoint_id`, `type`, `checkpoint` (`BYTEA`), and `metadata` (`JSONB`).
  - `checkpoint_blobs`: stores large/versioned channel values (message histories, documents, binary/serialized state) offloaded from the main checkpoint row.
  - `checkpoint_writes`: stores pending/intermediate writes keyed by `(thread_id, checkpoint_ns, checkpoint_id, task_id, task_path, idx)` with `channel`, `type`, `value` (`BYTEA`).
  - Saved state contains whatever is in the graph's channels/state and task return values — typically serialized messages, tool args/results, user/context fields, and interrupt payloads. By default there is no `user_id` column or foreign key to `users` on those tables; tenancy relies on `thread_id` discipline and manual `delete_thread()` / `prune()` calls.
- **4a. Pydantic AI durable exec — `DBOSDurability` (`dbos==3.9.0`):** Uses a dedicated `dbos` schema in PostgreSQL (or SQLite for dev) containing `dbos.workflow_status` (`workflow_uuid`, `status`, `name`, `authenticated_user`, `authenticated_roles`, timestamps/lineage), `dbos.operation_outputs` (`workflow_uuid`, `function_id`, `function_name`, serialized `output`), and other internal system tables ([DBOS System Database Tables](https://docs.dbos.dev/explanations/system-tables), read 2026-12-20). By default DBOS creates and upgrades these tables automatically on startup; production can alternatively disable runtime DDL with `run_migrations=False` and run `DBOS.migrate(...)` / `dbos migrate --print-migrations all` / `dbosctl sysdb migrate` out-of-band with a privileged role ([DBOS Python Reference — `DBOS.migrate`](https://docs.dbos.dev/python/reference/dbos-class), [DBOS CLI Reference](https://docs.dbos.dev/python/reference/cli), [dbosctl Reference](https://docs.dbos.dev/conductor/reference/dbosctl), read 2026-12-20). Saved state includes serialized workflow arguments, step outputs (model responses, tool call results, MCP responses), and `authenticated_user` if set. It is not managed by the app's Alembic history and has no FK to `users`.
- **4b. Pydantic AI durable exec — `TemporalDurability` (`temporalio==1.38.0`):** Requires a separate **Temporal Server** backed by its own persistence and visibility databases (e.g. PostgreSQL 12+ with `pluginName: postgres12` and visibility table `executions_visibility`), initialized and upgraded via `temporal-sql-tool` — never the app's Alembic ([Temporal PostgreSQL Visibility](https://docs.temporal.io/self-hosted-guide/visibility/postgresql), [Temporal Upgrade Server](https://docs.temporal.io/self-hosted-guide/upgrade-server), read 2026-12-20; [Pydantic AI Temporal docs](https://pydantic.dev/docs/ai/capabilities/durable_execution/temporal/), read 2026-12-20). Event histories hold serialized workflow inputs, model request/response payloads, tool args/results, and stream metadata (via `PydanticAIPayloadConverter`, confirmed in `.venv/lib/python3.14/site-packages/pydantic_ai/durable_exec/temporal/__init__.py:78-98`, version `2.66.0`, read 2026-12-20).
- **4c. Pydantic AI durable exec — `PrefectDurability` (`prefect==3.9.8`):** Uses a self-hosted Prefect Server database (PostgreSQL 14.9+ with `pg_trgm` extension, `postgresql+asyncpg` driver) managed by **Prefect's own Alembic migrations**, run automatically on server start or manually via `prefect server database upgrade -y` with optional `PREFECT_SERVER_DATABASE_MIGRATION_TIMEOUT` ([Prefect Self-Hosted Advanced](https://www.prefect.io/docs/v3/advanced/self-hosted), [Prefect Server CLI](https://www.prefect.io/docs/v3/how-to-guides/self-hosted/server-cli), read 2026-12-20; [Pydantic AI Prefect docs](https://pydantic.dev/docs/ai/capabilities/durable_execution/prefect/), read 2026-12-20). Note the repo uses `postgresql+psycopg` (psycopg 3), whereas Prefect requires `asyncpg` and `pg_trgm` (`docs/adr/0004-persistence.md:16`, read 2026-12-20).

### 3. What re-runs after a process kill or crash

- **1. Plain async functions:** Nothing resumes automatically unless the app writes explicit step/state rows to PostgreSQL. If a planning run stores each completed step's output in an app table inside a transaction, restarting replays from the next unpersisted step; an in-flight LLM call that crashed before commit re-runs and records a new `llm_calls` row. Human-in-the-loop (choice cards, ADR-0015) naturally ends the HTTP request and resumes when the athlete posts their choice, loading state from Postgres.
- **2. `pydantic-graph` (`2.66.0`):** Because `pydantic_graph.persistence` was removed in V2, a process kill loses the entire in-memory `GraphRun` ([Pydantic AI Graph Builder docs](https://pydantic.dev/docs/ai/graph/builder/), read 2026-12-20). The app would have to checkpoint state itself outside `pydantic-graph` and restart from the saved step. Pydantic AI's separate Harness `StepPersistence` saves message-history snapshots per settled tool-call batch, but explicitly does not implement automatic execution recovery ([Pydantic AI StepPersistence docs](https://pydantic.dev/docs/ai/harness/step-persistence/), read 2026-12-20).
- **3. LangGraph (Graph API and Functional API):** Resume does **not** continue from the exact line where execution stopped; it loads the latest checkpoint and replays forward ([LangGraph checkpointers docs](https://docs.langchain.com/oss/python/langgraph/checkpointers), [LangGraph Functional API docs](https://docs.langchain.com/oss/python/langgraph/functional-api), read 2026-12-20):
  - **Graph API (`StateGraph`):** `graph.invoke(None, config)` loads the latest checkpoint and retries unfinished nodes. On `interrupt()`, `graph.invoke(Command(resume=answer), config)` re-executes the interrupted node **from its beginning**, supplying `answer` as the return value of `interrupt()` — so any non-idempotent side effect or LLM call placed before `interrupt()` in the same node re-runs unless split into an earlier node ([LangGraph interrupts docs](https://docs.langchain.com/oss/python/langgraph/interrupts), read 2026-12-20).
  - **Functional API (`@entrypoint` / `@task`):** Replay starts at the beginning of the `@entrypoint` function and restores completed `@task` and subgraph results from the checkpointer instead of recomputing them. Non-deterministic work and side effects must live inside `@task` functions ([LangGraph Functional API docs](https://docs.langchain.com/oss/python/langgraph/functional-api), read 2026-12-20).
- **4. Pydantic AI durable execution (`DBOSDurability`, `TemporalDurability`, `PrefectDurability`):** All three wrap model requests, tool calls, and MCP communications as durable steps/activities/tasks (`pydantic_ai/durable_exec/__init__.py:1-12`, version `2.66.0`, read 2026-12-20). After a kill:
  - Completed steps/activities/tasks return their persisted output from the durable store and do **not** re-run.
  - Workflow/flow orchestration code replays deterministically from the start to rebuild control flow up to the unfinished step.
  - An in-flight model request or tool call that crashed before persisting its output retries and may re-execute side effects unless idempotent.
  - For DBOS, recovery (`DBOS.recover_workflows`) re-enqueues `PENDING` workflows from `dbos.workflow_status` and replays steps using monotonically increasing `function_id` keys in `dbos.operation_outputs` ([DBOS System Database Tables](https://docs.dbos.dev/explanations/system-tables), [DBOS `recover_workflows`](https://docs.dbos.dev/python/prompting), read 2026-12-20).

### 4. Token streaming with Pydantic AI and `OpenRouterGateway.stream`

In this repository, `OpenRouterGateway.stream` (`src/ai_trainer/llm/gateway.py:175-303`, `docs/adr/0007-llm-integration.md:40`) runs `self.agent.run_stream(...)` inside a dedicated `asyncio.create_task(self._pump(...))` producer task that pushes deltas into an `asyncio.Queue`. The generator only reads from the queue, keeping Pydantic AI's anyio cancel scope entered and exited in a single task even if the consumer breaks early or cancels. It also guarantees exactly one `llm_calls` row per stream via `finally: await self._accountant.shielded(...)` and sets `debounce_by=None`.

- **1. Plain async functions:** Full compatibility. Calls `LlmGatewayPort.stream` directly; producer task, cancel-scope isolation, per-wait timeouts, `debounce_by=None`, and single `llm_calls` accounting work unchanged.
- **2. `pydantic-graph` (`2.66.0`):** Compatible in-process. A graph `Step` or `BaseNode` can call `LlmGatewayPort.stream` and push chunks into a caller-supplied queue or yield them, because `pydantic_graph` runs on the same asyncio event loop with no replay boundary or serialization sandbox (`.venv/lib/python3.14/site-packages/pydantic_graph/__init__.py`, version `2.66.0`, read 2026-12-20). Note the consumer must still close the generator cleanly (`contextlib.aclosing`) and keep the producer task pattern intact.
- **3. LangGraph (Graph API and Functional API):** `stream_mode="messages"` streams LangChain message chunks automatically only when nodes call LangChain models via `.invoke`/`.stream` ([LangGraph streaming docs](https://docs.langchain.com/oss/python/langgraph/streaming), read 2026-12-20). Because ADR-0007 invariant 2 forbids bypassing Pydantic AI for chat models, tokens from `OpenRouterGateway.stream` would have to be emitted manually via `stream_mode="custom"` and `get_stream_writer()`. Calling `OpenRouterGateway.stream` inside a node that also calls `interrupt()` risks re-running the stream on replay and writing duplicate `llm_calls` rows unless isolated in a separate node/`@task`.
- **4. Pydantic AI durable execution (`DBOSDurability`, `TemporalDurability`, `PrefectDurability`):**
  - Under all three capabilities, `ProcessEventStream` runs in workflow/flow code and must be deterministic: model events are **not** streamed as live deltas there, they are replayed from the final response after each model-request step/activity/task completes as one `PartStartEvent` per part ([Pydantic AI capabilities docs](https://pydantic.dev/docs/ai/api/pydantic-ai/capabilities/), read 2026-12-20).
  - `Agent.run_stream_sync()` is not for workflow code, and the deprecated wrapper classes (`DBOSAgent`, `PrefectAgent`) forbid `run_stream` inside workflows ([Pydantic AI DBOS docs](https://pydantic.dev/docs/ai/capabilities/durable_execution/dbos/), [Pydantic AI Prefect docs](https://pydantic.dev/docs/ai/capabilities/durable_execution/prefect/), read 2026-12-20).
  - For live token streaming with I/O side effects, each backend expects `event_stream_handler=` passed to the durability capability (running live inside model-request steps/tasks and per-event tasks/steps for tool events, which must be idempotent because retries can re-run them). Temporal additionally offers `AgentEventStream` + `workflow_stream_event_handler` over Temporal Workflow Streams (`drain_timeout=30s` default) ([Pydantic AI Temporal docs](https://pydantic.dev/docs/ai/capabilities/durable_execution/temporal/), read 2026-12-20).
  - This bypasses or wraps `OpenRouterGateway.stream`'s `self.agent.run_stream(...)` producer-task architecture and requires careful integration to preserve per-wait timeouts, `debounce_by=None`, cancel-scope safety, and single `llm_calls` accounting.

### 5. Compliance check against repository ADRs

| ADR / Constraint | 1. Plain async functions | 2. `pydantic-graph` (2.66.0) | 3. LangGraph (`graph` & `functional` + Postgres) | 4. Pydantic AI durable exec (`DBOS` / `Temporal` / `Prefect`) |
|---|---|---|---|---|
| **ADR-0004** (persistence: `user_id` NOT NULL FK `users` `ON DELETE CASCADE` indexed; scoped repos; Alembic owns schema; `timestamptz` UTC; never edit applied migration) | **Pass** — app tables follow every invariant via Alembic. | **Pass (with app persistence)** — no library tables; app tables follow ADR-0004 via Alembic. | **Fail as-is** — `PostgresSaver.setup()` runs runtime DDL (violates inv. 4) and creates tables with no `user_id` FK `ON DELETE CASCADE` (violates inv. 1–2). Would need custom Alembic migration/wrapper and scoped repo. | **Fail as-is** — DBOS (`dbos` schema + auto-migrate/`dbos migrate`), Temporal (separate server + `temporal-sql-tool`), and Prefect (separate server + own Alembic + `asyncpg`/`pg_trgm`) all manage schemas outside app Alembic (inv. 4) and lack `user_id` FKs to `users` (inv. 1–2). |
| **ADR-0007 invariant 2** (chat-model calls go through Pydantic AI only; embeddings through single adapter) | **Pass** — calls `LlmGatewayPort` / Pydantic AI directly. | **Pass** — calls `LlmGatewayPort` / Pydantic AI directly. | **Conditional pass** — passes only if every node calls `LlmGatewayPort` (never `langchain-core` chat models or `init_chat_model`); `langgraph` still pulls in `langchain-core==1.9.5` unused for models. | **Pass (inv. 3 open)** — wraps Pydantic AI `Agent` directly; `OpenRouterGateway.stream` integration still needs design for `llm_calls` accounting (inv. 3). |
| **ADR-0021** (conversations & retention: `purge-conversations`, saved plans/goals never FK to `conversations`/`chat_messages`, account deletion cascades) | **Pass** — plan/draft tables FK only to `users`, never to chat; account deletion cascades automatically. | **Pass (with app persistence)** — same as Option 1 if persisted in app tables. | **Fail as-is** — checkpoints can store chat/message blobs keyed only by `thread_id`, creating a second retention copy outside `ai-trainer purge-conversations` and outside `users` `ON DELETE CASCADE` unless explicit thread-to-user mapping, purge hook, and account-delete hook are built. | **Fail as-is** — workflow inputs/outputs persist prompt and message data in backend tables (`dbos.operation_outputs`, Temporal history, Prefect DB) outside `purge-conversations` and `users` `ON DELETE CASCADE` unless explicit retention/deletion hooks are added. |
| **ADR-0024** (migration safety: expand/contract, forward-only, Alembic + `squawk` + upgrade-with-data CI gates, no `DROP`/`TRUNCATE`/unscoped writes) | **Pass** — standard Alembic migrations pass `squawk` and `tests/migrations/`. | **Pass (with app persistence)** — same as Option 1. | **Fail as-is** — `setup()` runs outside Alembic, bypassing `squawk` and upgrade-with-data CI gates. | **Fail as-is** — DBOS/Temporal/Prefect own their own schemas and upgrades outside app Alembic, `squawk`, and `tests/migrations/`. |
| **ADR-0008** (brief note: deterministic pipeline, agents inside specialists, no prompt text in Python literals) | **Pass** — matches existing M1/M2 dispatcher pattern. | **Pass** — typed nodes can model the deterministic pipeline around specialist calls using `PromptRegistry`. | **Partial** — duplicates pipeline orchestration and adds LangChain abstractions while specialist prompts must remain in `PromptRegistry`. | **Pass** — keeps specialists as Pydantic AI agents, though durable workflow replay adds determinism constraints around code executed outside steps. |

Any choice that introduces tables outside Alembic, bypasses `users` FK cascades, or keeps conversation text outside `ai-trainer purge-conversations` contradicts ADR-0004, ADR-0021, and/or ADR-0024 and requires a proposed ADR update via `/update-docs` before adoption.

### 6. M4 measurement slice (draft, check, revise, propose, tweak)

To compare options objectively without real LLM spend (ADR-0007 invariant 5), use this minimal slice mirroring PRD 0014 **B9–B11** and **F4**:

#### Steps

| # | Step | Input | Output | Calls model / draft / human |
|---|---|---|---|---|
| 1 | `draft` | Athlete profile, goals (B9), availability (B10), recent load snapshot | `PlanDraft` v1 (phases + weekly slots) | Model (deterministic fake in tests) |
| 2 | `check` | `PlanDraft` vN, athlete limits/availability/conflicts (B12) | `CheckReport` (`ok: bool`, `issues: list[str]`) | Deterministic code (no model) |
| 3 | `revise` | `PlanDraft` vN, `CheckReport.issues` (runs only when `not ok`, max 2 loops) | `PlanDraft` vN+1 | Model (deterministic fake in tests) |
| 4 | `propose` | Checked `PlanDraft` | Saved pending proposal + choice card (Confirm / Tweak / Discard) | Draft write + **Human wait** (ADR-0015) |
| 5 | `tweak` | Athlete tweak choice/note, current `PlanDraft` | Updated `PlanDraft` (loops to `check`) or confirmed saved `Plan` (B11 keeps previous versions) | Optional model + DB save (never FKs to `conversations`) |

#### Fixtures

- Synthetic athlete (`user_a`, metric units, 1 climbing goal with target date, 3 sessions/week availability, 1 finger-load limit) and a second athlete (`user_b`) for tenancy checks.
- Frozen `Clock` port (ADR-0014) at a fixed UTC timestamp.
- Deterministic fake `LlmGatewayPort` / Pydantic AI `FunctionModel` returning scripted `PlanDraft` v1 (with one deliberate availability violation on run 1), `PlanDraft` v2 (valid), and scripted streaming deltas (`["Week 1: ", "easy endurance"]`). Zero real LLM calls.
- Real PostgreSQL test database (ADR-0013) with Alembic applied.

#### Eight numbered tests

1. **Happy path (draft → check → propose → confirm):** Fake model produces a valid `PlanDraft` v1; `check` passes; `revise` is skipped; `propose` emits a pending draft with zero writes to `plans`; human confirms; final `Plan` is saved with no FK to `conversations`.
2. **Revise loop on failed check:** Fake model returns an over-booked `PlanDraft` v1; `check` flags the conflict; `revise` runs once and produces valid `PlanDraft` v2; `check` passes; loop terminates before max-2 cap.
3. **Max-revision cap & graceful fallback:** Fake model returns invalid drafts on every call; `revise` stops at 2 iterations and `propose` surfaces the remaining conflict clearly on the proposal card instead of looping forever.
4. **Live token streaming & cancel safety:** During `propose` explanation streaming, deltas arrive unbuffered (`debounce_by=None`); cancelling the consumer mid-stream exits cleanly with no cancel-scope task error and writes exactly one `llm_calls` row.
5. **Process kill and resume mid-run:** Kill the worker process (hard termination of the runner) after `draft` completes and before `revise` finishes; restart against the same Postgres database; resume finishes the run without duplicating the already-persisted `draft` state (and records exactly what re-ran vs restored).
6. **Human answer after restart (tweak & confirm):** Reach `propose` and pause for athlete choice; restart the process completely with no in-memory state; post a `tweak` choice (loops through `check` → `propose`), restart again, then post `confirm`; previous plan version is preserved (B11).
7. **Tenancy isolation & account deletion cascade:** `user_b` cannot read, resume, tweak, or confirm `user_a`'s paused run or draft; deleting `user_a` removes all of `user_a`'s run/checkpoint/draft rows by cascade (ADR-0004 inv. 1, ADR-0021 inv. 5) while leaving `user_b`'s intact.
8. **Conversation purge independence:** Expire `user_a`'s conversation past `conversation_retention_days` and run `ai-trainer purge-conversations`; the conversation and its messages are deleted, while any confirmed `Plan` and previous plan versions remain untouched (ADR-0021 inv. 4).

## Recommendations for this project

This document informs and decides nothing; any architecture decision belongs in a future ADR reviewed by a human.

- **Start with Option 1 (plain async functions + app-owned Alembic tables) as the baseline for the M4 measurement slice.** It adds **0 packages** to `uv.lock`, passes ADR-0004, ADR-0007 inv. 2, ADR-0021, ADR-0024, and ADR-0008 without exceptions, preserves `OpenRouterGateway.stream`'s producer-task / cancel-scope pattern untouched, and cleanly handles human-in-the-loop waits across restarts by storing draft/proposal rows in PostgreSQL.
- **Keep Option 2 (`pydantic-graph` 2.66.0) only as a thin in-memory helper if the slice shows plain async control flow gets hard to follow.** It adds 0 packages, but because `pydantic_graph.persistence` was removed in V2 it does not solve crash/restart durability on its own.
- **Do not adopt Option 3 (LangGraph + `langgraph-checkpoint-postgres`) without a strong measured need and an `/update-docs` ADR amendment.** It adds 20 packages (including unused `langchain-core` and `langsmith`), introduces runtime DDL outside Alembic (`setup()`), lacks `user_id` FK cascades and `purge-conversations` integration, and complicates `OpenRouterGateway.stream` replay/accounting.
- **Defer Option 4 (`DBOSDurability`, `TemporalDurability`, `PrefectDurability`) unless the app needs durable mid-step recovery for long-running background workflows.** DBOS has the smallest footprint (+3 packages, Postgres-only) compared with Temporal (separate server) and Prefect (+45 packages, downgrades `fastapi`, requires `asyncpg` + `pg_trgm`). Even DBOS requires an `/update-docs` amendment for ADR-0004 (schema outside Alembic), ADR-0021 (data retention/deletion in `dbos` schema), ADR-0024 (migrations outside `squawk`/upgrade-with-data), and ADR-0007 (streaming `event_stream_handler` integration with `llm_calls`).

## Open questions

- **DBOS exact DDL and `user_id` deletion/retention behavior:** Verify the exact `dbos` schema tables and indexes created by `dbos==3.9.0` (including whether `dbos migrate` emits SQL that passes `squawk` and how to cascade-delete or purge a single user's workflow rows). Settle by inspecting `dbos==3.9.0` migration SQL in a spike if DBOS is shortlisted.
- **Temporal full table list:** Official visibility docs confirm `executions_visibility` on Postgres 12+ (`pluginName: postgres12`), but the complete set of core persistence tables created by `temporal-sql-tool` was not enumerated in the fetched doc excerpt. Settle from Temporal's versioned PostgreSQL schema files in `temporalio/temporal` only if Temporal is seriously considered.
- **Prefect exact table list and migration compatibility:** Confirm whether Prefect's server Alembic schema can coexist in the same PostgreSQL database as the app (given `pg_trgm` and `asyncpg` requirements) without conflicting `alembic_version` tables. Settle only if Prefect is shortlisted.
- **`langgraph-checkpoint-postgres` 3.3.0 exact migration SQL:** Confirm whether the SQL migrations inside `langgraph-checkpoint-postgres==3.3.0` can be copied into an app-owned Alembic revision and pass `squawk` and `tests/migrations/`, and verify the exact behavior of `checkpointer.prune()` / `delete_thread()` on account deletion. Settle by inspecting the installed wheel in a spike if LangGraph is shortlisted.
- **`pydantic_ai.durable_exec` `event_stream_handler` vs `OpenRouterGateway.stream`:** Confirm whether a durability capability's `event_stream_handler` can preserve `OpenRouterGateway.stream`'s per-wait timeout, `debounce_by=None`, cancel-scope isolation, and single-row `llm_calls` accounting without double-recording on replay/retry. Settle with a prototype against the deterministic fake model in test #4 and #5.

## House style

Measured baseline for Option 1 (plain async functions over `typing.Protocol` ports, ADR-0003) implementing the M4 slice from section 6 (measured 2026-12-20). The runnable spike scripts stay in the session scratchpad outside this repository (no `.py` spike files committed, `uv.lock` unchanged); the flow module source is appended below as required by #824.

### Measured figures

| Metric | Value | Command | Result |
|---|---:|---|---|
| Flow module lines | 445 | `wc -l <scratch>/planning_slice_flow.py` | `445` lines |
| Test module lines | 592 | `wc -l <scratch>/test_planning_slice_flow.py` | `592` lines (`1037` total) |
| Files touched for a load-conflict check | 2 (baseline) | manual inspection of `planning_slice_flow.py` + `test_planning_slice_flow.py` | Add rule in `check_plan` + test; in production (ADR-0003) a new limit field also adds the profile model/port and an Alembic migration |
| Ruff `C901` McCabe complexity | max 5 | `uv run ruff check --select C901 --config "lint.mccabe.max-complexity=0" <scratch>/planning_slice_flow.py` | Max `5`: `stream_proposal_explanation` (5), `run_planning_slice` (5), `answer_proposal` (5); `check_plan` (3), `_pump_stream` (3), `_finish_stream` (3), `_format_explanation` (2), `_check_revise_propose` (2); 11 `Protocol` stubs (1 each) |
| Mypy strict check | 0 errors | `uv run mypy --strict <scratch>/planning_slice_flow.py` | `Success: no issues found in 1 source file` (exit `0`) |
| Scratchpad pytest run | 9 passed | `uv run pytest -v -n0 <scratch>/test_planning_slice_flow.py` | `9 passed in 0.09s` (exit `0`, zero real LLM calls) |

### Eight numbered tests + retry edge case

Fake gateway counts distinguish `phases`, `week`, `revise`, `tweak`, and `stream` calls (`total` is their sum). Zero real LLM calls were made.

| # | Test | Status | Model calls (`phases` / `week` / `revise` / `tweak` / `stream` = **total**) | Notes / gap without new infrastructure |
|---|---|---|---|---|
| 1 | `test_01_happy_path` | Passed | `1 / 1 / 0 / 0 / 0` = **2** | Valid v1 skips `revise`; `propose` writes zero `plans` rows; `confirm` saves `PlanVersion` with no `conversation_id` field. |
| 2 | `test_02_revise_loop_on_failed_check` | Passed | `1 / 1 / 1 / 0 / 0` = **3** | Over-booked v1 fails `check_plan`; single `revise` produces valid v2 and stops before cap. |
| 3 | `test_03_max_revision_cap_and_fallback` | Passed | `1 / 1 / 2 / 0 / 0` = **4** | Always-invalid drafts stop at `MAX_REVISIONS = 2`; proposal explanation surfaces `unresolved:` issues. |
| 4 | `test_04_live_token_streaming_and_cancel_safety` | Passed | `0 / 0 / 0 / 0 / 1` = **1** | Fake-gateway only: producer task + `asyncio.Queue` with `asyncio.shield` in `finally`; mid-stream cancel records 1 `llm_calls` row (`outcome="cancelled"`, `debounce_by=None`) cleanly. Does not exercise `OpenRouterGateway.stream`'s per-wait timeout or retry accounting, and `_pump_stream` records `outcome="error"` without preserving the exception cause. |
| 5 | `test_05_resume_after_mid_run_failure_simulated` | Passed on fake only | `1 / 1 / 2 / 0 / 0` = **4** | Resumes from saved `phases` + `draft` after injected `RuntimeError` during `revise` (first `revise` fails, second succeeds). **Real test gap:** hard OS process kill and durable PostgreSQL persistence require real planning-run tables + worker harness. |
| 6 | `test_06_human_answer_after_restart_simulated` | Passed on fake only | `1 / 1 / 0 / 1 / 0` = **3** | Recreates fresh repos over shared store between `propose`, `tweak`, and `confirm`; previous plan version is preserved (B11). **Real test gap:** true cross-process restart requires PostgreSQL persistence. |
| 7 | `test_07_tenancy_isolation_and_delete_cascade_simulated` | Passed on fake only | `2 / 2 / 0 / 0 / 0` = **4** | `user_b` cannot read or confirm `user_a`'s run; simulated delete removes `user_a` and keeps `user_b`. **Real test gap:** verifying PostgreSQL FK `ON DELETE CASCADE` (ADR-0004 inv. 1, ADR-0021 inv. 5) requires migrated tables and a real DB test. |
| 8 | `test_08_conversation_purge_independence_simulated` | Passed on fake only | `1 / 1 / 0 / 0 / 0` = **2** | Domain model has no FK to conversations; simulated purge leaves saved `PlanVersion` intact. **Real test gap:** running the real `ai-trainer purge-conversations` CLI against PostgreSQL requires migrated plan tables. |
| Edge | `test_edge_week_draft_retry_skips_phases_call` | Passed | `1 / 2 / 0 / 0 / 0` = **3** | Injected `RuntimeError` in `draft_week` after `draft_phases` is saved; retry reuses saved `phases` (`phases == 1`, `week == 2`). |

### Load-conflict check footprint

Adding a deterministic load-conflict rule in the house style touches **2 files** in this baseline:
- `planning_slice_flow.py`: add the rule check inside `check_plan`.
- `test_planning_slice_flow.py`: add a test covering the new conflict.

In the production repository layout (ADR-0003), introducing a *new* athlete limit field rather than reusing an existing one also touches the profile domain model/port and an Alembic migration.

### Verbatim flow source (`planning_slice_flow.py`)

```python
"""M4 planning slice baseline measured in the house style (plain async functions).

Scratchpad measurement script for issue #824. Never committed to the repo.
Follows ADR-0003 (Protocol ports, no Any in public signatures, explicit user_id),
ADR-0008 (no prompt text in Python literals), and ADR-0014 (ClockPort).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import date, datetime
from typing import Final, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

MAX_REVISIONS: Final[int] = 2

UnitSystem = Literal["metric"]
ChoiceOption = Literal["confirm", "tweak", "discard"]
RunStatus = Literal["drafting", "awaiting_choice", "confirmed", "discarded"]
CallOutcome = Literal["success", "cancelled", "timeout", "error"]


class _Done:
    pass


_DONE: Final[_Done] = _Done()


class Goal(BaseModel):
    model_config = ConfigDict(frozen=True)

    sport: str
    description: str
    target_date: date


class Availability(BaseModel):
    model_config = ConfigDict(frozen=True)

    sessions_per_week: int
    max_finger_load_units: int


class AthleteProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    unit_system: UnitSystem
    goal: Goal
    availability: Availability
    recent_load_units: int


class PlannedSession(BaseModel):
    model_config = ConfigDict(frozen=True)

    day: str
    focus: str
    finger_load_units: int


class PhasesDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    phases: tuple[str, ...]


class WeekDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    sessions: tuple[PlannedSession, ...]


class PlanDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int
    phases: PhasesDraft
    week: WeekDraft


class CheckReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    issues: tuple[str, ...]


class PlanProposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    draft: PlanDraft
    check: CheckReport
    explanation: str
    options: tuple[ChoiceOption, ...] = ("confirm", "tweak", "discard")


class PlanningRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    user_id: UUID
    status: RunStatus
    phases: PhasesDraft | None = None
    draft: PlanDraft | None = None
    check: CheckReport | None = None
    revisions_used: int = 0
    proposal: PlanProposal | None = None
    updated_at: datetime


class PlanVersion(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan_id: UUID
    user_id: UUID
    version: int
    draft: PlanDraft
    created_at: datetime


class LlmCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    step: str
    outcome: CallOutcome
    debounce_by: None = None
    recorded_at: datetime


class ClockPort(Protocol):
    def now(self) -> datetime: ...


class PlanningGatewayPort(Protocol):
    async def draft_phases(self, *, user_id: UUID, profile: AthleteProfile) -> PhasesDraft: ...

    async def draft_week(
        self, *, user_id: UUID, profile: AthleteProfile, phases: PhasesDraft
    ) -> WeekDraft: ...

    async def revise_plan(
        self,
        *,
        user_id: UUID,
        profile: AthleteProfile,
        draft: PlanDraft,
        issues: tuple[str, ...],
    ) -> PlanDraft: ...

    async def tweak_plan(
        self, *, user_id: UUID, profile: AthleteProfile, draft: PlanDraft, note: str
    ) -> PlanDraft: ...

    def stream_explanation_deltas(
        self, *, user_id: UUID, draft: PlanDraft, check: CheckReport
    ) -> AsyncIterator[str]: ...


class PlanningRunRepositoryPort(Protocol):
    async def get(self, *, user_id: UUID, run_id: UUID) -> PlanningRun | None: ...

    async def save(self, run: PlanningRun) -> None: ...


class PlanRepositoryPort(Protocol):
    async def list_versions(self, *, user_id: UUID) -> list[PlanVersion]: ...

    async def append_version(
        self, *, user_id: UUID, draft: PlanDraft, created_at: datetime
    ) -> PlanVersion: ...


class LlmCallLogPort(Protocol):
    async def record(self, entry: LlmCallRecord) -> None: ...


def check_plan(draft: PlanDraft, profile: AthleteProfile) -> CheckReport:
    """Deterministic checks against availability and finger-load limits."""
    issues: list[str] = []
    session_count = len(draft.week.sessions)
    if session_count > profile.availability.sessions_per_week:
        issues.append(f"sessions_exceeded:{session_count}>{profile.availability.sessions_per_week}")
    finger_load = sum(s.finger_load_units for s in draft.week.sessions)
    if finger_load > profile.availability.max_finger_load_units:
        issues.append(
            f"finger_load_exceeded:{finger_load}>{profile.availability.max_finger_load_units}"
        )
    return CheckReport(ok=not issues, issues=tuple(issues))


async def _pump_stream(
    queue: asyncio.Queue[str | Exception | _Done],
    source: AsyncIterator[str],
) -> None:
    try:
        async for delta in source:
            await queue.put(delta)
    except Exception as exc:
        await queue.put(exc)
        return
    await queue.put(_DONE)


async def _finish_stream(
    producer: asyncio.Task[None],
    log: LlmCallLogPort,
    *,
    user_id: UUID,
    outcome: CallOutcome,
    recorded_at: datetime,
) -> None:
    if not producer.done():
        producer.cancel()
        try:
            await producer
        except asyncio.CancelledError, Exception:
            pass
    await log.record(
        LlmCallRecord(
            user_id=user_id,
            step="propose_explanation",
            outcome=outcome,
            debounce_by=None,
            recorded_at=recorded_at,
        )
    )


async def stream_proposal_explanation(
    *,
    user_id: UUID,
    draft: PlanDraft,
    check: CheckReport,
    gateway: PlanningGatewayPort,
    llm_calls: LlmCallLogPort,
    clock: ClockPort,
    wait_seconds: float = 5.0,
) -> AsyncGenerator[str]:
    """Stream explanation deltas using OpenRouterGateway.stream's producer-task pattern."""
    queue: asyncio.Queue[str | Exception | _Done] = asyncio.Queue()
    source = gateway.stream_explanation_deltas(user_id=user_id, draft=draft, check=check)
    producer = asyncio.create_task(_pump_stream(queue, source))
    outcome: CallOutcome = "cancelled"

    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=wait_seconds)
            except TimeoutError:
                outcome = "timeout"
                break
            if isinstance(item, Exception):
                outcome = "error"
                break
            if isinstance(item, _Done):
                outcome = "success"
                break
            yield item
    finally:
        await asyncio.shield(
            _finish_stream(
                producer,
                llm_calls,
                user_id=user_id,
                outcome=outcome,
                recorded_at=clock.now(),
            )
        )


def _format_explanation(draft: PlanDraft, check: CheckReport) -> str:
    base = f"Draft v{draft.version}: {len(draft.week.sessions)} sessions"
    if check.ok:
        return base
    return f"{base}; unresolved: {', '.join(check.issues)}"


async def _check_revise_propose(
    run: PlanningRun,
    *,
    profile: AthleteProfile,
    gateway: PlanningGatewayPort,
    runs: PlanningRunRepositoryPort,
    clock: ClockPort,
    max_revisions: int,
) -> PlanningRun:
    assert run.draft is not None
    draft = run.draft
    revisions_used = run.revisions_used
    report = check_plan(draft, profile)

    while not report.ok and revisions_used < max_revisions:
        draft = await gateway.revise_plan(
            user_id=run.user_id,
            profile=profile,
            draft=draft,
            issues=report.issues,
        )
        revisions_used += 1
        report = check_plan(draft, profile)
        run = run.model_copy(
            update={
                "draft": draft,
                "check": report,
                "revisions_used": revisions_used,
                "updated_at": clock.now(),
            }
        )
        await runs.save(run)

    proposal = PlanProposal(
        run_id=run.run_id,
        draft=draft,
        check=report,
        explanation=_format_explanation(draft, report),
    )
    run = run.model_copy(
        update={
            "status": "awaiting_choice",
            "draft": draft,
            "check": report,
            "revisions_used": revisions_used,
            "proposal": proposal,
            "updated_at": clock.now(),
        }
    )
    await runs.save(run)
    return run


async def run_planning_slice(
    *,
    user_id: UUID,
    run_id: UUID,
    profile: AthleteProfile,
    gateway: PlanningGatewayPort,
    runs: PlanningRunRepositoryPort,
    clock: ClockPort,
    max_revisions: int = MAX_REVISIONS,
) -> PlanningRun:
    """Run or resume draft (phases -> week), check, revise (<=2), and propose."""
    run = await runs.get(user_id=user_id, run_id=run_id)
    if run is None:
        run = PlanningRun(
            run_id=run_id,
            user_id=user_id,
            status="drafting",
            updated_at=clock.now(),
        )
        await runs.save(run)

    if run.status != "drafting":
        return run

    if run.phases is None:
        phases = await gateway.draft_phases(user_id=user_id, profile=profile)
        run = run.model_copy(update={"phases": phases, "updated_at": clock.now()})
        await runs.save(run)

    if run.draft is None:
        assert run.phases is not None
        week = await gateway.draft_week(user_id=user_id, profile=profile, phases=run.phases)
        draft = PlanDraft(version=1, phases=run.phases, week=week)
        run = run.model_copy(update={"draft": draft, "updated_at": clock.now()})
        await runs.save(run)

    return await _check_revise_propose(
        run,
        profile=profile,
        gateway=gateway,
        runs=runs,
        clock=clock,
        max_revisions=max_revisions,
    )


async def answer_proposal(
    *,
    user_id: UUID,
    run_id: UUID,
    profile: AthleteProfile,
    choice: ChoiceOption,
    note: str = "",
    gateway: PlanningGatewayPort,
    runs: PlanningRunRepositoryPort,
    plans: PlanRepositoryPort,
    clock: ClockPort,
    max_revisions: int = MAX_REVISIONS,
) -> PlanningRun | PlanVersion:
    """Handle human choice after propose (works across restarts from persisted state)."""
    run = await runs.get(user_id=user_id, run_id=run_id)
    if run is None:
        raise KeyError(f"planning_run_not_found:{run_id}")
    if run.status != "awaiting_choice" or run.draft is None:
        raise ValueError(f"planning_run_not_awaiting_choice:{run.status}")

    if choice == "discard":
        discarded = run.model_copy(update={"status": "discarded", "updated_at": clock.now()})
        await runs.save(discarded)
        return discarded

    if choice == "confirm":
        saved_version = await plans.append_version(
            user_id=user_id,
            draft=run.draft,
            created_at=clock.now(),
        )
        confirmed = run.model_copy(update={"status": "confirmed", "updated_at": clock.now()})
        await runs.save(confirmed)
        return saved_version

    tweaked = await gateway.tweak_plan(
        user_id=user_id,
        profile=profile,
        draft=run.draft,
        note=note,
    )
    reset_run = run.model_copy(
        update={
            "status": "drafting",
            "draft": tweaked,
            "check": None,
            "revisions_used": 0,
            "proposal": None,
            "updated_at": clock.now(),
        }
    )
    await runs.save(reset_run)
    return await _check_revise_propose(
        reset_run,
        profile=profile,
        gateway=gateway,
        runs=runs,
        clock=clock,
        max_revisions=max_revisions,
    )
```

## pydantic-graph

Measured evaluation of Option 2 (`pydantic-graph==2.66.0`, `GraphBuilder` / `Step` / `Decision` API) implementing the M4 slice from section 6 (measured 2026-12-20). The runnable spike scripts stay in the session scratchpad outside this repository (no `.py` spike files committed, `uv.lock` unchanged); the flow module source is appended below.

### Stability label

**Stable (graduated from beta in V2).** In V2, `GraphBuilder` moved out of `pydantic_graph.beta` to the top-level `pydantic_graph` module ([Pydantic AI — Changelog](https://pydantic.dev/docs/ai/project/changelog/) referencing PR `#5470`; [Pydantic AI — Migration Guide](https://pydantic.dev/docs/ai/overview/migration/), read 2026-12-20). Per [Pydantic AI — Version Policy (Beta Features)](https://pydantic.dev/docs/ai/project/version-policy/) (read 2026-12-20), beta features are indicated by a `beta` module; confirmed in installed `.venv/lib/python3.14/site-packages/pydantic_graph/__init__.py` (`2.66.0`, read 2026-12-20), which exports `GraphBuilder`, `Graph`, `GraphRun`, `Step`, `StepContext`, and `Decision` at top level with no `beta` module.

### Measured figures

| Metric | Value | Command | Result |
|---|---:|---|---|
| Flow module lines | 539 | `wc -l <scratch>/planning_slice_pydantic_graph.py` | `539` lines (+94 vs House style `445`, mostly `JsonFilePlanningRunRepository` and graph wiring) |
| Test module lines | 634 | `wc -l <scratch>/test_planning_slice_pydantic_graph.py` | `634` lines (`1173` total; +42 vs House style `592`, due to real subprocess `SIGKILL` and restart harnesses) |
| Files touched for a load-conflict check | 2 (baseline) | manual inspection of `planning_slice_pydantic_graph.py` + `test_planning_slice_pydantic_graph.py` | Same as House style: add rule in `check_plan` + test; graph topology unchanged |
| Ruff `C901` McCabe complexity | max 9 | `uv run ruff check --select C901 --config "lint.mccabe.max-complexity=0" <scratch>/planning_slice_pydantic_graph.py` | Exit `1` (28 functions flagged against cap `0`). Max **`9`**: `_build_planning_graph` (counts nested `@g.step` bodies inside the builder function); `stream_proposal_explanation` (`5`), `answer_proposal` (`5`), `run_planning_slice` (`3`), `draft_phases_step` (`3`), `check_plan` (`3`), `_pump_stream` (`3`), `_finish_stream` (`3`), `JsonFilePlanningRunRepository.get` (`3`), `check_step` (`2`), `_format_explanation` (`2`); remaining stubs/steps (`1` each) |
| Mypy strict check | 40 errors | `uv run mypy --strict <scratch>/planning_slice_pydantic_graph.py` | Exit `1`: `Found 40 errors in 1 file (checked 1 source file)` (`mypy 2.4.1`, `pydantic-graph 2.66.0`). `"Graph" expects no type arguments, but 4 given [type-arg]` (`2`), `"StepContext" expects no type arguments, but 3 given [type-arg]` (`5`), `StateT?`/`DepsT? has no attribute ... [attr-defined]` (`28`), `no-any-return` (`1`), `match(Literal[...])` `[arg-type]` (`4`) |
| Scratchpad pytest run | 9 passed | `uv run pytest -v -n0 <scratch>/test_planning_slice_pydantic_graph.py` | `9 passed in 1.59s` (exit `0`, zero real LLM calls) |
| Cold import time | 41.95 ms | `.venv/bin/python -c "import time; t0=time.perf_counter(); import pydantic_graph; print(f'{(time.perf_counter()-t0)*1000:.2f} ms')"` | `41.95 ms` (exit `0`) |
| Resident memory (RSS) delta | +14.34 MiB | `.venv/bin/python -c "import resource; before=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss; import pydantic_graph; after=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss; print(f'before={before} B ({before/1048576:.2f} MiB) after={after} B ({after/1048576:.2f} MiB) delta={(after-before)/1048576:.2f} MiB')"` | `before=14680064 B (14.00 MiB) after=29720576 B (28.34 MiB) delta=14.34 MiB` (exit `0`; macOS `ru_maxrss` is bytes, divided by `1048576` for MiB) |

### Eight numbered tests + retry edge case

Fake gateway counts distinguish `phases`, `week`, `revise`, `tweak`, and `stream` calls (`total` is their sum). Zero real LLM calls were made.

| # | Test | Status | Model calls (`phases` / `week` / `revise` / `tweak` / `stream` = **total**) | Notes / gap without new infrastructure |
|---|---|---|---|---|
| 1 | `test_01_happy_path` | Passed | `1 / 1 / 0 / 0 / 0` = **2** | Valid v1 skips `revise`; `propose` writes zero `plans` rows; `confirm` saves `PlanVersion` with no `conversation_id` field. |
| 2 | `test_02_revise_loop_on_failed_check` | Passed | `1 / 1 / 1 / 0 / 0` = **3** | Over-booked v1 fails `check_step`; `Decision` routes to `revise` once, produces valid v2, and routes to `propose` before cap. |
| 3 | `test_03_max_revision_cap_and_fallback` | Passed | `1 / 1 / 2 / 0 / 0` = **4** | Always-invalid drafts stop at `MAX_REVISIONS = 2`; proposal explanation surfaces `unresolved:` issues. |
| 4 | `test_04_live_token_streaming_and_cancel_safety` | Passed | `0 / 0 / 0 / 0 / 1` = **1** | Producer task + `asyncio.Queue` with `asyncio.shield` in `finally` works identically to House style; mid-stream cancel records 1 `llm_calls` row (`outcome="cancelled"`, `debounce_by=None`). Does not exercise `OpenRouterGateway.stream`'s per-wait timeout or retry accounting. |
| 5 | `test_05_process_kill_and_resume` | Passed (JSON file store; no real DB) | pre-kill: `1 / 1 / 1(killed) / 0 / 0`; resumed: `0 / 0 / 1 / 0 / 0` = **4** attempts (**3** completed) | Real child `.venv/bin/python` process killed with `SIGKILL` after `draft` is persisted and while blocked in `revise_plan`, then resumed in-process with a fresh `JsonFilePlanningRunRepository` against `<scratch>/state/<run_id>.json`. See surviving-state note below. |
| 6 | `test_06_human_answer_after_restart` | Passed (JSON file store; no real DB) | propose: `1 / 1 / 0 / 0 / 0`; tweak: `0 / 0 / 0 / 1 / 0`; confirm: `0 / 0 / 0 / 0 / 0` = **3** | Three separate fresh Python subprocesses (`propose`, `tweak`, `confirm`) sharing only `<scratch>/state/<run_id>.json` and `plans_restart.json`; previous plan version `1` is preserved alongside confirmed version `2` (B11). **Real test gap:** production requires PostgreSQL persistence. |
| 7 | `test_07_tenancy_isolation_and_delete_cascade_simulated` | Passed on fake only | `2 / 2 / 0 / 0 / 0` = **4** | `user_b` cannot read or confirm `user_a`'s run; simulated delete removes `user_a` and keeps `user_b`. **Real test gap:** verifying PostgreSQL FK `ON DELETE CASCADE` (ADR-0004 inv. 1, ADR-0021 inv. 5) requires migrated tables and a real DB test. |
| 8 | `test_08_conversation_purge_independence_simulated` | Passed on fake only | `1 / 1 / 0 / 0 / 0` = **2** | Domain model has no FK to conversations; simulated purge leaves saved `PlanVersion` intact. **Real test gap:** running the real `ai-trainer purge-conversations` CLI against PostgreSQL requires migrated plan tables. |
| Edge | `test_edge_week_draft_retry_skips_phases_call` | Passed | `1 / 2 / 0 / 0 / 0` = **3** | Injected `RuntimeError` in `draft_week` after `draft_phases` is saved; retry re-enters `draft_phases_step`, skips the gateway call because `run.phases` is present, and calls `draft_week` (`phases == 1`, `week == 2`). |

**`test_05_process_kill_and_resume` surviving state and storage location:**
- **Storage location:** `<scratch>/state/00000000-0000-0000-0000-000000000055.json` (written atomically via temp file + `os.replace` by the hand-written `JsonFilePlanningRunRepository`).
- **Surviving fields verified after `SIGKILL`:** `run_id`, `user_id`, `status` (`"drafting"`), `phases`, `draft` (v1), `revisions_used` (`0`), `updated_at`.
- **What `pydantic-graph` itself loses:** the entire in-memory `GraphRun` (current node pointer, `StepContext`, pending `GraphTask` queue, and any unsaved state mutation).
- **What re-runs vs is restored:** `draft_phases` and `draft_week` gateway calls are **not** re-run (their outputs are restored from the JSON file, though the `draft_phases` step node itself still runs once on re-entry to read `run.phases`/`run.draft` and route via `draft_route` directly to `check`). The in-flight `revise_plan` call that was interrupted by `SIGKILL` **re-runs** in full.
- **Production gap:** PostgreSQL + Alembic planning-run tables with `user_id` FK `ON DELETE CASCADE` (ADR-0004, ADR-0021, ADR-0024) are still required; `pydantic-graph` provides none.

### Pause / state-saving support and what had to be hand-written

`pydantic-graph` `2.66.0` has **no built-in pause-across-restart or state snapshotting**. `pydantic_graph.persistence` was removed in V2 due to the complexity of consistent snapshotting with parallel execution ([Pydantic AI — Graph Builder (Persistence and Resumability)](https://pydantic.dev/docs/ai/graph/builder/), [Pydantic AI — Changelog](https://pydantic.dev/docs/ai/project/changelog/), read 2026-12-20). `Graph.iter()` / `GraphRun.next()` only pause in memory within a live Python process ([Pydantic AI — API reference (`GraphRun.next`, `iter`)](https://pydantic.dev/docs/ai/api/pydantic_graph/graph_builder/), read 2026-12-20).

To support `test_05`, `test_06`, and `test_edge_week_draft_retry_skips_phases_call`, the following had to be hand-written outside `pydantic-graph`:
- The `JsonFilePlanningRunRepository` adapter with atomic temp-file write + `os.replace` and `user_id` check on `get()`.
- Explicit `await ctx.deps.runs.save(run)` calls inside `draft_phases_step`, `draft_week_step`, `revise_step`, and `propose_step`.
- Re-entry guards and conditional routing in `draft_phases_step` (`need_week` vs `have_draft`) so restarting enters the graph at `g.start_node` without re-calling completed LLM steps.
- External `answer_proposal` handling for human-in-the-loop waits (`confirm`, `tweak`, `discard`) because `GraphRun` cannot hibernate across HTTP requests or process restarts.
- The `stream_proposal_explanation` producer-task / `asyncio.Queue` / `asyncio.shield` wrapper (identical to House style).

### Load-conflict check footprint vs House style

Adding a deterministic load-conflict rule touches **2 files** — identical to House style:
- `planning_slice_pydantic_graph.py`: add the rule check inside `check_plan`.
- `test_planning_slice_pydantic_graph.py`: add a test covering the new conflict.

The `GraphBuilder` topology (`check_step` → `check_route` → `revise` / `propose`) does not need to change unless a rule introduces a new step or route branch.

### Verbatim flow source (`planning_slice_pydantic_graph.py`)

```python
"""M4 planning slice measured in pydantic-graph 2.66.0 (GraphBuilder API).

Scratchpad measurement script for issue #827. Never committed to the repo.
Matches the domain models, Protocol ports, deterministic check_plan, MAX_REVISIONS,
and producer-task streaming pattern from the House style baseline.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic_graph import Graph, GraphBuilder, StepContext

MAX_REVISIONS: Final[int] = 2

UnitSystem = Literal["metric"]
ChoiceOption = Literal["confirm", "tweak", "discard"]
RunStatus = Literal["drafting", "awaiting_choice", "confirmed", "discarded"]
CallOutcome = Literal["success", "cancelled", "timeout", "error"]
DraftRoute = Literal["need_week", "have_draft"]
CheckRoute = Literal["revise", "propose"]


class _Done:
    pass


_DONE: Final[_Done] = _Done()


class Goal(BaseModel):
    model_config = ConfigDict(frozen=True)

    sport: str
    description: str
    target_date: date


class Availability(BaseModel):
    model_config = ConfigDict(frozen=True)

    sessions_per_week: int
    max_finger_load_units: int


class AthleteProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    unit_system: UnitSystem
    goal: Goal
    availability: Availability
    recent_load_units: int


class PlannedSession(BaseModel):
    model_config = ConfigDict(frozen=True)

    day: str
    focus: str
    finger_load_units: int


class PhasesDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    phases: tuple[str, ...]


class WeekDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    sessions: tuple[PlannedSession, ...]


class PlanDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: int
    phases: PhasesDraft
    week: WeekDraft


class CheckReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    issues: tuple[str, ...]


class PlanProposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    draft: PlanDraft
    check: CheckReport
    explanation: str
    options: tuple[ChoiceOption, ...] = ("confirm", "tweak", "discard")


class PlanningRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: UUID
    user_id: UUID
    status: RunStatus
    phases: PhasesDraft | None = None
    draft: PlanDraft | None = None
    check: CheckReport | None = None
    revisions_used: int = 0
    proposal: PlanProposal | None = None
    updated_at: datetime


class PlanVersion(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan_id: UUID
    user_id: UUID
    version: int
    draft: PlanDraft
    created_at: datetime


class LlmCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    step: str
    outcome: CallOutcome
    debounce_by: None = None
    recorded_at: datetime


class ClockPort(Protocol):
    def now(self) -> datetime: ...


class PlanningGatewayPort(Protocol):
    async def draft_phases(self, *, user_id: UUID, profile: AthleteProfile) -> PhasesDraft: ...

    async def draft_week(
        self, *, user_id: UUID, profile: AthleteProfile, phases: PhasesDraft
    ) -> WeekDraft: ...

    async def revise_plan(
        self,
        *,
        user_id: UUID,
        profile: AthleteProfile,
        draft: PlanDraft,
        issues: tuple[str, ...],
    ) -> PlanDraft: ...

    async def tweak_plan(
        self, *, user_id: UUID, profile: AthleteProfile, draft: PlanDraft, note: str
    ) -> PlanDraft: ...

    def stream_explanation_deltas(
        self, *, user_id: UUID, draft: PlanDraft, check: CheckReport
    ) -> AsyncIterator[str]: ...


class PlanningRunRepositoryPort(Protocol):
    async def get(self, *, user_id: UUID, run_id: UUID) -> PlanningRun | None: ...

    async def save(self, run: PlanningRun) -> None: ...


class PlanRepositoryPort(Protocol):
    async def list_versions(self, *, user_id: UUID) -> list[PlanVersion]: ...

    async def append_version(
        self, *, user_id: UUID, draft: PlanDraft, created_at: datetime
    ) -> PlanVersion: ...


class LlmCallLogPort(Protocol):
    async def record(self, entry: LlmCallRecord) -> None: ...


class JsonFilePlanningRunRepository:
    """Scratchpad-only atomic JSON file store for cross-process kill/restart tests."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir

    def path_for(self, run_id: UUID) -> Path:
        return self._state_dir / f"{run_id}.json"

    async def get(self, *, user_id: UUID, run_id: UUID) -> PlanningRun | None:
        path = self.path_for(run_id)
        if not path.exists():
            return None
        loaded = PlanningRun.model_validate_json(path.read_text(encoding="utf-8"))
        if loaded.user_id != user_id:
            return None
        return loaded

    async def save(self, run: PlanningRun) -> None:
        self._state_dir.mkdir(parents=True, exist_ok=True)
        target = self.path_for(run.run_id)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(run.model_dump_json(), encoding="utf-8")
        os.replace(tmp, target)


def check_plan(draft: PlanDraft, profile: AthleteProfile) -> CheckReport:
    """Deterministic checks against availability and finger-load limits."""
    issues: list[str] = []
    session_count = len(draft.week.sessions)
    if session_count > profile.availability.sessions_per_week:
        issues.append(f"sessions_exceeded:{session_count}>{profile.availability.sessions_per_week}")
    finger_load = sum(s.finger_load_units for s in draft.week.sessions)
    if finger_load > profile.availability.max_finger_load_units:
        issues.append(
            f"finger_load_exceeded:{finger_load}>{profile.availability.max_finger_load_units}"
        )
    return CheckReport(ok=not issues, issues=tuple(issues))


async def _pump_stream(
    queue: asyncio.Queue[str | Exception | _Done],
    source: AsyncIterator[str],
) -> None:
    try:
        async for delta in source:
            await queue.put(delta)
    except Exception as exc:
        await queue.put(exc)
        return
    await queue.put(_DONE)


async def _finish_stream(
    producer: asyncio.Task[None],
    log: LlmCallLogPort,
    *,
    user_id: UUID,
    outcome: CallOutcome,
    recorded_at: datetime,
) -> None:
    if not producer.done():
        producer.cancel()
        try:
            await producer
        except asyncio.CancelledError, Exception:
            pass
    await log.record(
        LlmCallRecord(
            user_id=user_id,
            step="propose_explanation",
            outcome=outcome,
            debounce_by=None,
            recorded_at=recorded_at,
        )
    )


async def stream_proposal_explanation(
    *,
    user_id: UUID,
    draft: PlanDraft,
    check: CheckReport,
    gateway: PlanningGatewayPort,
    llm_calls: LlmCallLogPort,
    clock: ClockPort,
    wait_seconds: float = 5.0,
) -> AsyncGenerator[str]:
    """Stream explanation deltas using OpenRouterGateway.stream's producer-task pattern."""
    queue: asyncio.Queue[str | Exception | _Done] = asyncio.Queue()
    source = gateway.stream_explanation_deltas(user_id=user_id, draft=draft, check=check)
    producer = asyncio.create_task(_pump_stream(queue, source))
    outcome: CallOutcome = "cancelled"

    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=wait_seconds)
            except TimeoutError:
                outcome = "timeout"
                break
            if isinstance(item, Exception):
                outcome = "error"
                break
            if isinstance(item, _Done):
                outcome = "success"
                break
            yield item
    finally:
        await asyncio.shield(
            _finish_stream(
                producer,
                llm_calls,
                user_id=user_id,
                outcome=outcome,
                recorded_at=clock.now(),
            )
        )


def _format_explanation(draft: PlanDraft, check: CheckReport) -> str:
    base = f"Draft v{draft.version}: {len(draft.week.sessions)} sessions"
    if check.ok:
        return base
    return f"{base}; unresolved: {', '.join(check.issues)}"


@dataclass
class _GraphState:
    run: PlanningRun
    max_revisions: int


@dataclass(frozen=True)
class _GraphDeps:
    profile: AthleteProfile
    gateway: PlanningGatewayPort
    runs: PlanningRunRepositoryPort
    clock: ClockPort


def _build_planning_graph() -> Graph[_GraphState, _GraphDeps, None, PlanningRun]:
    """Construct the M4 planning slice graph using pydantic-graph GraphBuilder."""
    g = GraphBuilder(
        name="m4_planning_slice",
        state_type=_GraphState,
        deps_type=_GraphDeps,
        input_type=type(None),
        output_type=PlanningRun,
        auto_instrument=False,
    )

    @g.step(node_id="draft_phases")
    async def draft_phases_step(
        ctx: StepContext[_GraphState, _GraphDeps, object],
    ) -> DraftRoute:
        run = ctx.state.run
        if run.phases is None:
            phases = await ctx.deps.gateway.draft_phases(
                user_id=run.user_id, profile=ctx.deps.profile
            )
            run = run.model_copy(update={"phases": phases, "updated_at": ctx.deps.clock.now()})
            ctx.state.run = run
            await ctx.deps.runs.save(run)
        if run.draft is None:
            return "need_week"
        return "have_draft"

    @g.step(node_id="draft_week")
    async def draft_week_step(
        ctx: StepContext[_GraphState, _GraphDeps, object],
    ) -> None:
        run = ctx.state.run
        assert run.phases is not None
        week = await ctx.deps.gateway.draft_week(
            user_id=run.user_id, profile=ctx.deps.profile, phases=run.phases
        )
        draft = PlanDraft(version=1, phases=run.phases, week=week)
        run = run.model_copy(update={"draft": draft, "updated_at": ctx.deps.clock.now()})
        ctx.state.run = run
        await ctx.deps.runs.save(run)

    @g.step(node_id="check")
    async def check_step(
        ctx: StepContext[_GraphState, _GraphDeps, object],
    ) -> CheckRoute:
        run = ctx.state.run
        assert run.draft is not None
        report = check_plan(run.draft, ctx.deps.profile)
        run = run.model_copy(update={"check": report, "updated_at": ctx.deps.clock.now()})
        ctx.state.run = run
        if not report.ok and run.revisions_used < ctx.state.max_revisions:
            return "revise"
        return "propose"

    @g.step(node_id="revise")
    async def revise_step(
        ctx: StepContext[_GraphState, _GraphDeps, object],
    ) -> None:
        run = ctx.state.run
        assert run.draft is not None
        assert run.check is not None
        revised = await ctx.deps.gateway.revise_plan(
            user_id=run.user_id,
            profile=ctx.deps.profile,
            draft=run.draft,
            issues=run.check.issues,
        )
        report = check_plan(revised, ctx.deps.profile)
        run = run.model_copy(
            update={
                "draft": revised,
                "check": report,
                "revisions_used": run.revisions_used + 1,
                "updated_at": ctx.deps.clock.now(),
            }
        )
        ctx.state.run = run
        await ctx.deps.runs.save(run)

    @g.step(node_id="propose")
    async def propose_step(
        ctx: StepContext[_GraphState, _GraphDeps, object],
    ) -> PlanningRun:
        run = ctx.state.run
        assert run.draft is not None
        assert run.check is not None
        proposal = PlanProposal(
            run_id=run.run_id,
            draft=run.draft,
            check=run.check,
            explanation=_format_explanation(run.draft, run.check),
        )
        run = run.model_copy(
            update={
                "status": "awaiting_choice",
                "proposal": proposal,
                "updated_at": ctx.deps.clock.now(),
            }
        )
        ctx.state.run = run
        await ctx.deps.runs.save(run)
        return run

    g.add(
        g.edge_from(g.start_node).to(draft_phases_step),
        g.edge_from(draft_phases_step).to(
            g.decision(node_id="draft_route")
            .branch(g.match(Literal["need_week"]).to(draft_week_step))
            .branch(g.match(Literal["have_draft"]).to(check_step))
        ),
        g.edge_from(draft_week_step).to(check_step),
        g.edge_from(check_step).to(
            g.decision(node_id="check_route")
            .branch(g.match(Literal["revise"]).to(revise_step))
            .branch(g.match(Literal["propose"]).to(propose_step))
        ),
        g.edge_from(revise_step).to(check_step),
        g.edge_from(propose_step).to(g.end_node),
    )
    return g.build()


PLANNING_GRAPH: Final[Graph[_GraphState, _GraphDeps, None, PlanningRun]] = _build_planning_graph()


async def run_planning_slice(
    *,
    user_id: UUID,
    run_id: UUID,
    profile: AthleteProfile,
    gateway: PlanningGatewayPort,
    runs: PlanningRunRepositoryPort,
    clock: ClockPort,
    max_revisions: int = MAX_REVISIONS,
) -> PlanningRun:
    """Run or resume draft (phases -> week), check, revise (<=2), and propose via pydantic-graph."""
    run = await runs.get(user_id=user_id, run_id=run_id)
    if run is None:
        run = PlanningRun(
            run_id=run_id,
            user_id=user_id,
            status="drafting",
            updated_at=clock.now(),
        )
        await runs.save(run)

    if run.status != "drafting":
        return run

    state = _GraphState(run=run, max_revisions=max_revisions)
    deps = _GraphDeps(profile=profile, gateway=gateway, runs=runs, clock=clock)
    return await PLANNING_GRAPH.run(state=state, deps=deps, inputs=None)


async def answer_proposal(
    *,
    user_id: UUID,
    run_id: UUID,
    profile: AthleteProfile,
    choice: ChoiceOption,
    note: str = "",
    gateway: PlanningGatewayPort,
    runs: PlanningRunRepositoryPort,
    plans: PlanRepositoryPort,
    clock: ClockPort,
    max_revisions: int = MAX_REVISIONS,
) -> PlanningRun | PlanVersion:
    """Handle human choice after propose (works across restarts from app-persisted state)."""
    run = await runs.get(user_id=user_id, run_id=run_id)
    if run is None:
        raise KeyError(f"planning_run_not_found:{run_id}")
    if run.status != "awaiting_choice" or run.draft is None:
        raise ValueError(f"planning_run_not_awaiting_choice:{run.status}")

    if choice == "discard":
        discarded = run.model_copy(update={"status": "discarded", "updated_at": clock.now()})
        await runs.save(discarded)
        return discarded

    if choice == "confirm":
        saved_version = await plans.append_version(
            user_id=user_id,
            draft=run.draft,
            created_at=clock.now(),
        )
        confirmed = run.model_copy(update={"status": "confirmed", "updated_at": clock.now()})
        await runs.save(confirmed)
        return saved_version

    tweaked = await gateway.tweak_plan(
        user_id=user_id,
        profile=profile,
        draft=run.draft,
        note=note,
    )
    reset_run = run.model_copy(
        update={
            "status": "drafting",
            "draft": tweaked,
            "check": None,
            "revisions_used": 0,
            "proposal": None,
            "updated_at": clock.now(),
        }
    )
    await runs.save(reset_run)
    state = _GraphState(run=reset_run, max_revisions=max_revisions)
    deps = _GraphDeps(profile=profile, gateway=gateway, runs=runs, clock=clock)
    return await PLANNING_GRAPH.run(state=state, deps=deps, inputs=None)
```

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| Local repo `uv.lock` + temp `uv add --no-sync <pkg>` diffs | Upstream code / local measurement | `uv 0.13.6`, baseline 141 pkgs; measured & re-verified 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_ai_slim-2.66.0.dist-info/METADATA` | Upstream code | `pydantic-ai-slim 2.66.0`, read 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_graph/__init__.py` | Upstream code | `pydantic-graph 2.66.0`, read 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_graph/step.py`, `decision.py`, `graph_builder.py` | Upstream code | `pydantic-graph 2.66.0`, read 2026-12-20 |
| [Pydantic AI — Changelog (V2 `GraphBuilder` promotion & `pydantic_graph.persistence` removal, PR `#5470`)](https://pydantic.dev/docs/ai/project/changelog/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Version Policy (Beta Features)](https://pydantic.dev/docs/ai/project/version-policy/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — `GraphBuilder` / `GraphRun.next` / `iter` API reference](https://pydantic.dev/docs/ai/api/pydantic_graph/graph_builder/) | Official docs (via Context7) | read 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_ai/durable_exec/__init__.py` | Upstream code | `pydantic-ai-slim 2.66.0`, read 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_ai/durable_exec/temporal/__init__.py` | Upstream code | `pydantic-ai-slim 2.66.0`, read 2026-12-20 |
| [Pydantic AI — Graph Builder (Persistence and Resumability)](https://pydantic.dev/docs/ai/graph/builder/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Migration Guide (`pydantic_graph.persistence`)](https://pydantic.dev/docs/ai/overview/migration/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — StepPersistence](https://pydantic.dev/docs/ai/harness/step-persistence/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Capabilities API (`ProcessEventStream`)](https://pydantic.dev/docs/ai/api/pydantic-ai/capabilities/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Durable Execution (DBOS)](https://pydantic.dev/docs/ai/capabilities/durable_execution/dbos/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Durable Execution (Temporal)](https://pydantic.dev/docs/ai/capabilities/durable_execution/temporal/) | Official docs (via Context7) | read 2026-12-20 |
| [Pydantic AI — Durable Execution (Prefect)](https://pydantic.dev/docs/ai/capabilities/durable_execution/prefect/) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Add Memory](https://docs.langchain.com/oss/python/langgraph/add-memory) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Functional API](https://docs.langchain.com/oss/python/langgraph/functional-api) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) | Official docs (via Context7) | read 2026-12-20 |
| [LangGraph — Streaming](https://docs.langchain.com/oss/python/langgraph/streaming) | Official docs (via Context7) | read 2026-12-20 |
| [DBOS — System Database Tables](https://docs.dbos.dev/explanations/system-tables) | Official docs (via Context7) | read 2026-12-20 |
| [DBOS — Python Reference (`DBOS.migrate`)](https://docs.dbos.dev/python/reference/dbos-class) | Official docs (via Context7) | read 2026-12-20 |
| [DBOS — Python CLI Reference (`dbos migrate`)](https://docs.dbos.dev/python/reference/cli) | Official docs (via Context7) | read 2026-12-20 |
| [DBOS — `dbosctl sysdb migrate`](https://docs.dbos.dev/conductor/reference/dbosctl) | Official docs (via Context7) | read 2026-12-20 |
| [DBOS — `recover_workflows`](https://docs.dbos.dev/python/prompting) | Official docs (via Context7) | read 2026-12-20 |
| [Temporal — Self-Hosted PostgreSQL Visibility](https://docs.temporal.io/self-hosted-guide/visibility/postgresql) | Official docs (via Context7) | read 2026-12-20 |
| [Temporal — Upgrade Server Schema](https://docs.temporal.io/self-hosted-guide/upgrade-server) | Official docs (via Context7) | read 2026-12-20 |
| [Prefect — Self-Hosted Advanced (Migrations)](https://www.prefect.io/docs/v3/advanced/self-hosted) | Official docs (via Context7) | read 2026-12-20 |
| [Prefect — Server CLI (`database upgrade`)](https://www.prefect.io/docs/v3/how-to-guides/self-hosted/server-cli) | Official docs (via Context7) | read 2026-12-20 |
| `src/ai_trainer/llm/gateway.py` (`OpenRouterGateway.stream`) | Repo code | read 2026-12-20 |
| `docs/adr/0004-persistence.md`, `0007-llm-integration.md`, `0008-conversation-routing-and-prompt-templates.md`, `0021-conversations-and-retention.md`, `0024-production-data-and-migration-safety.md` | Repo ADRs | read 2026-12-20 |
| `docs/prd/0014-ai-training-companion.md` (B9–B11, F4) | Repo PRD | read 2026-12-20 |
