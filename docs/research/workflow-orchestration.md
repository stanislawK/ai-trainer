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

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| Local repo `uv.lock` + temp `uv add --no-sync <pkg>` diffs | Upstream code / local measurement | `uv 0.13.6`, baseline 141 pkgs; measured & re-verified 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_ai_slim-2.66.0.dist-info/METADATA` | Upstream code | `pydantic-ai-slim 2.66.0`, read 2026-12-20 |
| `.venv/lib/python3.14/site-packages/pydantic_graph/__init__.py` | Upstream code | `pydantic-graph 2.66.0`, read 2026-12-20 |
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
