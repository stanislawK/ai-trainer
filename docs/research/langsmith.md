# Research — LangSmith for traces of real chats

| | |
|---|---|
| Ticket | #810 |
| Read on | 2026-12-20 |
| Feeds | ADR-0007, ADR-0018, ADR-0030, ADR-0034; evaluation/observability decisions for PRD-0014 G6 |

## Questions

1. What leaves the machine in each LangSmith tracing mode — default tracing, hiding inputs/outputs, and `LANGSMITH_OTEL_ONLY` — specifically whether prompt and completion text leaves the machine?
2. What are LangSmith's current pricing, free-tier limits, EU endpoint, and trace retention rules?
3. Are OpenTelemetry spans from Pydantic AI accepted by LangSmith (and can they be sent over OTLP without the `langsmith` SDK)?
4. How does LangSmith compare with what `ai-trainer` already has: Grafana Cloud traces via Alloy, PostgreSQL `llm_calls`, and Pydantic Evals / lean smoke sets?

## Findings

All primary sources below were read on **2026-12-20**.

### 1. What leaves the machine in each tracing mode

| Mode | Prompt & completion text leaves the machine? | What still leaves the machine | Source |
|---|---|---|---|
| **Default tracing** (`LANGSMITH_TRACING=true`) | **Yes** — full inputs, outputs, prompts, completions, and message payloads are uploaded to LangSmith. | Metadata, tags, run name/tree, latency, token counts, errors, and tool calls/arguments. | [mask-inputs-outputs](https://docs.langchain.com/langsmith/mask-inputs-outputs) (read 2026-12-20) |
| **Inputs & outputs hidden** (`LANGSMITH_HIDE_INPUTS=true`, `LANGSMITH_HIDE_OUTPUTS=true`, or `Client(hide_inputs=..., hide_outputs=...)`) | **No** (when both flags are `true` or callbacks return `{}`) — SDK suppresses inputs and outputs before sending. | Metadata unless `LANGSMITH_HIDE_METADATA=true` or `hide_metadata` is also set; run structure, tags, timing, and errors. | [mask-inputs-outputs](https://docs.langchain.com/langsmith/mask-inputs-outputs) (read 2026-12-20) |
| **`LANGSMITH_OTEL_ONLY="true"`** (with `LANGSMITH_OTEL_ENABLED="true"`, `langsmith >= 0.4.1`, recommended `>= 0.4.25`) | **Depends on the exporter/instrumentation and target endpoint** — this flag only disables LangSmith's native ingest path and sends spans exclusively to `OTEL_EXPORTER_OTLP_ENDPOINT`. It does **not** strip prompt or completion text on its own. If Pydantic AI sets `include_content=False`, prompt and completion text stays out; if `include_content=True` (the default), prompt and completion text leaves the machine to whatever OTLP backend is configured. | Whatever OpenTelemetry span attributes and events the instrumentation emits (plus resource attributes) to the configured OTLP endpoint. | [trace-with-opentelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry) (read 2026-12-20); `docs/adr/0018-observability-and-llm-call-accounting.md:42-44` |

Additional notes from official docs:

- `LANGSMITH_HIDE_INPUTS=true` and `LANGSMITH_HIDE_OUTPUTS=true` apply globally to the LangSmith SDK (Python and TypeScript) and LangChain integrations; `Client(hide_inputs=..., hide_outputs=...)` allows custom per-client transformation functions ([mask-inputs-outputs](https://docs.langchain.com/langsmith/mask-inputs-outputs), read 2026-12-20).
- `LANGSMITH_HIDE_METADATA=true` (or `hide_metadata=True` / callable) separately strips or transforms the `metadata` dictionary on all runs created or updated by the client ([mask-inputs-outputs](https://docs.langchain.com/langsmith/mask-inputs-outputs), read 2026-12-20).
- `tracing_context` allows selective per-invocation masking (e.g., by tenant or feature flag) or conditionally disabling tracing altogether ([mask-inputs-outputs](https://docs.langchain.com/langsmith/mask-inputs-outputs), read 2026-12-20).
- For secret redaction, `LangSmithSecret` wraps values so the Python SDK replaces them with `[LANGSMITH SECRET]` before upload ([redact-secrets](https://docs.langchain.com/langsmith/redact-secrets), read 2026-12-20).
- Note that `LANGSMITH_OTEL_ONLY="true"` is documented under *Send traces to an alternate provider* as a way to bypass LangSmith's native ingest API and route spans only to an OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`), not as a content-redaction switch ([trace-with-opentelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry), read 2026-12-20).

### 2. Pricing, free-tier limits, EU endpoint, and retention

- **Developer plan (free tier):** **$0 / seat per month**, **1 seat**, up to **5,000 base traces / month** free with community support. Personal organizations are rate-limited to 5,000 traces per month until a credit card is added; after that, excess usage moves to pay-as-you-go ([pricing](https://www.langchain.com/pricing), [billing](https://docs.langchain.com/langsmith/billing), [usage-and-billing](https://docs.langchain.com/langsmith/usage-and-billing), read 2026-12-20).
- **Plus plan:** **$39 / seat per month**, unlimited seats, up to **10,000 base traces / month** included, then pay-as-you-go; manually created shared organizations require Plus ([pricing](https://www.langchain.com/pricing), [billing](https://docs.langchain.com/langsmith/billing), read 2026-12-20).
- **Enterprise plan:** Custom pricing for advanced hosting, security, and support ([pricing](https://www.langchain.com/pricing), read 2026-12-20).
- **Usage unit:** LangSmith meters pay-as-you-go usage in LangChain Standard Units (**LSU**, **$1.00 / LSU**) ([pricing](https://www.langchain.com/pricing), [billing](https://docs.langchain.com/langsmith/billing), read 2026-12-20). Exact per-1,000 trace overage rates were not readable from static documentation HTML and are listed in *Open questions*.
- **Hourly ingestion rate limits:** Developer (no payment on file) is capped at **50,000 events / hour**; Developer (with payment on file) **250,000 events / hour**; Startup/Plus **500,000 events / hour**; Enterprise custom ([usage-and-billing](https://docs.langchain.com/langsmith/usage-and-billing), read 2026-12-20).
- **EU endpoint and data residency:**
  - UI URL: `https://eu.smith.langchain.com` ([cloud-regions](https://docs.langchain.com/langsmith/cloud-regions), read 2026-12-20).
  - API URL (`LANGSMITH_ENDPOINT`): `https://eu.api.smith.langchain.com` ([cloud-regions](https://docs.langchain.com/langsmith/cloud-regions), read 2026-12-20).
  - OTLP base URL: `https://eu.api.smith.langchain.com/otel` (OTLP/HTTP exporters append `/v1/traces`) ([trace-with-opentelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry), read 2026-12-20).
  - Infrastructure for **GCP EU**: GCP `europe-west4` (Netherlands), AWS `eu-central-1` (Germany), ClickHouse Cloud `europe-west4` (Netherlands), deployments under `*.eu.langgraph.app` ([cloud-regions](https://docs.langchain.com/langsmith/cloud-regions), read 2026-12-20).
- **Trace retention tiers:**
  - **Cloud:** **14 days** base retention; **180 days** extended retention default (Enterprise can choose 30, 60, 90, 120, 150, or 180 days) ([usage-and-billing](https://docs.langchain.com/langsmith/usage-and-billing), [pricing](https://www.langchain.com/pricing), read 2026-12-20).
  - **BYOC:** **14 days** base (data plane default); **400 days** extended (Enterprise configurable: 30–400 days) ([usage-and-billing](https://docs.langchain.com/langsmith/usage-and-billing), read 2026-12-20).
  - **Self-hosted:** **14 days** base (Helm chart default); **400 days** extended (Helm chart default) ([usage-and-billing](https://docs.langchain.com/langsmith/usage-and-billing), read 2026-12-20).

### 3. OpenTelemetry & Pydantic AI span compatibility

- **Official Pydantic AI integration uses OpenTelemetry + the `langsmith` SDK:** LangSmith documents `pip install langsmith pydantic-ai opentelemetry-exporter-otlp` (`langsmith>=0.4.26` recommended), calling `langsmith.integrations.otel.configure()` and `Agent.instrument_all()` ([trace-with-pydantic-ai](https://docs.langchain.com/langsmith/trace-with-pydantic-ai), read 2026-12-20).
- **Direct OTLP without the `langsmith` SDK is supported:** LangSmith accepts OTLP/HTTP traces at `<LANGSMITH_ENDPOINT>/otel` (e.g., `https://eu.api.smith.langchain.com/otel`; exporters append `/v1/traces`) with `OTEL_EXPORTER_OTLP_HEADERS="x-api-key=<key>"` (and optional project routing headers; agent-routing headers cannot be mixed with `Langsmith-Project` — LangSmith rejects mismatched combinations with HTTP `400`) ([trace-with-opentelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry), read 2026-12-20).
- **Span attribute and event mapping:** LangSmith's OTLP ingest maps standard `gen_ai.*` attributes (`gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.prompt.*`, `gen_ai.completion.*`, `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions`, `gen_ai.tool.name`, `gen_ai.usage.*`), `llm.request.type`, core `langsmith.*` attributes (`langsmith.span.kind`, `langsmith.trace.name`, `langsmith.metadata.*`), OpenInference/TraceLoop attributes, and Logfire attributes (`prompt`, `all_messages_events`, `events`), plus OpenTelemetry events (`gen_ai.content.prompt`, `gen_ai.content.completion`, `gen_ai.system.message`) ([trace-with-opentelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry), read 2026-12-20).
- **Constraint check with `ai-trainer`:** Using the `langsmith` SDK inside `src/` would violate ADR-0018 invariant 3 ("No telemetry vendor SDK in application code"). Direct OTLP through Alloy would avoid a vendor SDK, **but** with `include_content=False` (ADR-0018 invariant 4, ADR-0030 invariant 3), LangSmith would still not receive the prompt text, completion text, or tool arguments that motivate wanting to inspect real chats (the router's intent, safety result, and tool calls).

### 4. Comparison with what `ai-trainer` already has

| Need | Current `ai-trainer` setup | LangSmith |
|---|---|---|
| **Operational tracing (latency, errors, DB/HTTP/LLM spans)** | **Grafana Cloud via Grafana Alloy** over OTLP (`compose.prod.yaml`, `deploy/alloy/config.alloy`). `include_content=False`, no user ID on spans (ADR-0018, ADR-0030). | Accepts OTLP at `eu.api.smith.langchain.com/otel`, focused on LLM run trees and prompt/output inspection. Adds a second trace vendor and credentials (or a second Alloy exporter). |
| **Per-call cost & accounting** | **PostgreSQL `llm_calls` table** with `user_id` (`ON DELETE CASCADE`), template ID/version, model, tokens, billed OpenRouter cost, latency, outcome (ADR-0018, ADR-0007). | Tracks token usage and costs per trace ([cost-tracking](https://docs.langchain.com/langsmith/cost-tracking), read 2026-12-20), but is a third-party store not cascaded by account deletion (G7). |
| **Evaluation on real chats (G6)** | **Pydantic Evals / lean smoke sets** (`evals/smoke/*.yaml`, 5–10 cases mostly cut from anonymised `evals/field/` transcripts, code-graded, judge only for safety/G3 and `exercise.simple_howto`) + `feedback_events` table (ADR-0009, ADR-0034). | Built-in datasets and evaluation workflows ([manage-datasets](https://docs.langchain.com/langsmith/manage-datasets), [evaluation](https://docs.langchain.com/langsmith/evaluation), read 2026-12-20) — valuable only if real prompts/outputs are sent to LangSmith, which ADR-0018/ADR-0030 forbid for production athletes. |
| **Inspecting router intent, safety result, and tool calls** | Not visible in Grafana traces (content stripped) or `llm_calls` (no prompt/output). Available only locally or from anonymised field transcripts (`evals/field/`). | Shows full router intent, safety result, and tool calls when content is sent — **but** doing so for production athletes breaks ADR-0018 invariant 4 and ADR-0030 invariant 3 unless those decisions change. |

## Recommendations for this project

1. **Production (`ai-trainer`) — Do not adopt LangSmith.**
   - Current constraints explicitly forbid sending athlete prompts, completions, tool arguments, or user IDs to a third-party trace store (ADR-0018 invariant 4, ADR-0030 invariant 3) and forbid vendor telemetry SDKs in application code (ADR-0018 invariant 3).
   - If you run LangSmith with `include_content=False` (or inputs/outputs hidden), it loses the exact capability that motivated this ticket (seeing router intent, safety result, and tool calls), while duplicating Grafana Cloud tracing and PostgreSQL `llm_calls` accounting.
   - To inspect router intent, safety result, or tool names *without* violating privacy invariants, a low-risk alternative is emitting bounded, non-content span attributes or structured metadata (e.g., closed-set intent label, safety boolean, tool name — never free text or tool arguments) into the existing Alloy → Grafana Cloud pipeline via a small change/ADR proposal under `/update-docs`.
   - Keep `evals/field/` anonymised transcripts and lean smoke sets (ADR-0034, PRD-0014 G6) as the evaluation workflow.

2. **Learning sandbox (separate LangGraph sandbox with stub data) — Recommended to try on the Developer free tier (EU region).**
   - With stub data only (no real athlete data, no production credentials), LangSmith's Developer plan (**$0/seat, 5,000 base traces/month, 14-day retention**) is free and lets the owner inspect LangGraph/router/tool-call traces interactively.
   - Point the sandbox at the EU endpoint (`LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com`) if desired for parity with European hosting habits.
   - This hands-on step stays with the owner (requires creating an account); its findings can be appended here later.

## Open questions

- **Exact pay-as-you-go per-1,000 trace overage rates (base vs. extended retention):** `https://www.langchain.com/pricing` confirms `$0` Developer (5k base traces/mo), `$39/seat` Plus (10k base traces/mo), and `$1.00 / LSU`, but the static HTML does not list the exact LSU-per-1,000-trace rate for base traces or extended-retention upgrades (the interactive usage calculator requires client-side rendering). Confirm in the LangSmith billing UI before budgeting paid usage.
- **Exact behavior of `hide_inputs`/`hide_outputs` combined with `LANGSMITH_OTEL_ONLY="true"`:** The official docs verify `LANGSMITH_HIDE_INPUTS`/`LANGSMITH_HIDE_OUTPUTS` for the LangSmith SDK/LangChain and `LANGSMITH_OTEL_ONLY` for routing exclusively to an OTLP endpoint, but do not explicitly confirm whether `LANGSMITH_HIDE_INPUTS`/`LANGSMITH_HIDE_OUTPUTS` also scrub spans emitted through the OTel bridge. Confirm by inspecting exported spans in the sandbox if ever combined.
- **Pydantic AI direct OTLP (without `langsmith` SDK) rendering fidelity:** `trace-with-opentelemetry` documents `gen_ai.*` and Logfire attribute mappings, and `trace-with-pydantic-ai` demonstrates setup using `langsmith.integrations.otel.configure()`. It was not confirmed from docs alone whether Pydantic AI's raw `OTLPSpanExporter` spans (with no `langsmith` SDK installed) map every tool-call and nested-agent span cleanly in LangSmith's UI. Settle in the owner's sandbox run if direct OTLP is ever evaluated.
- **Per-user / GDPR erasure API for individual traces:** `usage-and-billing` confirms automatic purge at the end of the retention period (14 days base, 180 days extended on Cloud), but this research did not verify whether LangSmith provides a self-serve API to delete an individual athlete's traces on demand (relevant to PRD-0014 G7 if production use were ever reconsidered).
- **EU billing/auth exception:** `cloud-regions` states GCP EU stores trace/app data in `europe-west4` and AWS `eu-central-1`; confirm in LangSmith's DPA/legal docs whether billing or any metadata leaves the EU if production residency ever becomes relevant.

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [Prevent logging of sensitive data in traces](https://docs.langchain.com/langsmith/mask-inputs-outputs) | official docs | 2026-12-20 |
| [Redact secrets from traces](https://docs.langchain.com/langsmith/redact-secrets) | official docs | 2026-12-20 |
| [Trace with OpenTelemetry](https://docs.langchain.com/langsmith/trace-with-opentelemetry) | official docs | 2026-12-20 |
| [Trace PydanticAI agents](https://docs.langchain.com/langsmith/trace-with-pydantic-ai) | official docs | 2026-12-20 |
| [Cloud regions](https://docs.langchain.com/langsmith/cloud-regions) | official docs | 2026-12-20 |
| [Usage and billing](https://docs.langchain.com/langsmith/usage-and-billing) | official docs | 2026-12-20 |
| [Billing](https://docs.langchain.com/langsmith/billing) | official docs | 2026-12-20 |
| [LangSmith pricing](https://www.langchain.com/pricing) | official docs | 2026-12-20 |
| [Cost tracking](https://docs.langchain.com/langsmith/cost-tracking) | official docs | 2026-12-20 |
| [Manage datasets](https://docs.langchain.com/langsmith/manage-datasets) | official docs | 2026-12-20 |
| [Evaluation](https://docs.langchain.com/langsmith/evaluation) | official docs | 2026-12-20 |
