# ADR 0039 — Per-message routing decisions

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-20 |
| Related | [PRD-0014](../prd/0014-ai-training-companion.md) (G1, G6, G7), [ADR-0008](0008-conversation-routing-and-prompt-templates.md), [ADR-0018](0018-observability-and-llm-call-accounting.md), [ADR-0021](0021-conversations-and-retention.md) |

## Context

Router intents, safety results and tool calls are currently unavailable as durable per-message decisions. Building router and answer eval cases therefore requires hand-labelling. PRD-0014 G6 calls for small checks from real chats, subject to G1 user isolation and G7 account deletion.

## Decision

Store observed decisions in a dedicated relational table in the application's PostgreSQL database for explicitly allow-listed owner accounts. Link each decision to its existing athlete message and conversation. This gives eval authors the actual decisions alongside the owner's existing chat, with the same retention and deletion lifecycle. It avoids exporting athlete content and reduces the manual work needed to recover observed decisions.

Store only `user_id`, `conversation_id`, `message_id`, an event sequence number, a stage (`router`, `safety`, `tool`), a closed-set stage outcome (completed, skipped, failed), and the applicable closed-set values: router intent kind and sport (when applicable), safety result, registered tool name and tool outcome. Use ordered records for multiple intents and repeated tool invocations. Represent skipped and failed stages explicitly where observed, leaving unavailable decision values absent. Record the pipeline's observed values without rerunning decisions, changing routing or prompts, or inventing successful results for interrupted stages. The router remains read-only in accordance with ADR-0008 invariant 5. Capture happens outside the router.

Never duplicate message text, intent text spans, prompts, completions, tool arguments or result payloads, exception text, other free text, photos, emails, keys or secrets. Keep these records in the application database, outside telemetry and model-call accounting.

### Invariants

1. Writes require authenticated identity and membership of an explicit owner-account allow-list (default empty). Rows may exist only for allow-listed users. Enforce that the row, message and conversation belong to the same user and that the message belongs to that conversation. Removing an account from the allow-list disables new writes and reads and deletes its previous decision rows as part of applying the removal. Test default-deny, listed and unlisted users, removal and cross-user or mismatched message/conversation references, including in-flight writes during removal.
2. Reads require current allow-list membership, the authenticated owner's own records and the existing conversation activity filter `last_message_at >= now − retention` (default 14 days). Test an exactly-on-the-boundary conversation, one just older, and a conversation continued within the window, all before the purge runs. Test cross-user reads.
3. Link decisions to messages and conversations with `ON DELETE CASCADE`. The daily `ai-trainer purge-conversations` hard-delete removes expired conversations, messages and decisions together. Test that expired decision rows disappear from storage, unexpired rows survive, account deletion cascades to its decisions, and saved training data (sessions, confirmed drafts, goals and profile) is unaffected by chat expiry.
4. Test that records contain only the allowed fields and values, including repeated calls and skipped or failed stages, with no free text or tool payloads. Leave telemetry content exclusion, default-off and failure isolation, exactly-one-row gateway accounting and provider-reported token counts and costs intact. No agent production read path is introduced by this decision. Any later owner-only self-chat export requires [ADR-0038](0038-agent-production-read-access.md) to be accepted and an explicit permitted fields contract.

## Alternatives considered

| Option | Cost against accepted ADR invariants | Evaluation trade-off |
|---|---|---|
| Database (recommended) | ADR-0018 invariants 1–6: none broken, with separate records and unchanged telemetry. ADR-0021 invariants 1–5: none broken if same-user links, retention reads and cascade are enforced. Costs a schema expansion and tests. | Observed labels are joined to owner chats under the existing retention window. |
| LangSmith traces with content | ADR-0018 invariant 4: broken by content-bearing spans ([research §1](../research/langsmith.md#1-what-leaves-the-machine-in-each-tracing-mode)). Invariant 3: broken by the vendor SDK in application code. Direct OTLP avoids that specific violation but leaves invariant 4 broken when content is emitted ([research §3](../research/langsmith.md#3-opentelemetry--pydantic-ai-span-compatibility)); invariants 1, 2, 5 and 6 could remain intact. ADR-0021 invariants 3 and 5: independent trace retention (14 days base, 180 days extended by default on Cloud) fails to establish the application's activity-based read filtering and account cascade. The trace copy is outside the app cascade, and synchronized purge and per-user erasure are unverified ([research §2](../research/langsmith.md#2-pricing-free-tier-limits-eu-endpoint-and-retention), [§4](../research/langsmith.md#4-comparison-with-what-ai-trainer-already-has), [open questions](../research/langsmith.md#open-questions)). Invariants 1, 2 and 4 could remain intact in the app. | Content-bearing tracing offers inspection of decisions and tool calls. Hiding content sacrifices the inspection capability motivating this option ([research §4](../research/langsmith.md#4-comparison-with-what-ai-trainer-already-has)). |
| Hand-labelled evals | ADR-0018 invariants 1–6: none broken. ADR-0021 invariants 1–5: none broken when retaining the existing anonymised field-eval workflow and respecting chat expiry. | No runtime storage work. Authors continue to infer expected labels and cannot retrieve actual historical decisions. |

## Consequences

- **2026-12-24:** accepted by the project owner.
- **2026-12-24:** settled in #812's plan, approved by the project owner. The settings key is `ROUTING_DECISION_USER_IDS`, empty by default; `FIELD_EXPORT_USER_IDS` is not reused. A second table, `routing_decision_accounts`, mirrors it and the decisions cascade from it, so removing an account also deletes a write in flight; it is synced at startup and by `purge-conversations`. The stage outcomes are `completed`, `skipped` (the stage never ran) and `failed` (it raised, timed out or was cut off).
- **2026-12-24:** the read, settled in #813's plan, approved by the project owner. The self-chat export returns the intents with their sports, the safety result and the tool names of each message's last stored attempt, on the reply to that message; [ADR-0038](0038-agent-production-read-access.md) (Consequences, #813) has the fields contract. The read requires current membership of `ROUTING_DECISION_USER_IDS` as well as `FIELD_EXPORT_USER_IDS`, and has its own user and retention filters (invariant 2). A decision is written in the background, so if the last attempt's write failed, an earlier attempt is the one exported.
- After owner acceptance, create implementation tickets for an expand-only schema change, allow-list lifecycle, authenticated capture and retention/tenancy tests. Settle the precise settings key and closed-set stage outcome values during implementation planning.
- Keep the existing hand-labelled field evals and review actual outcomes before promoting them to reusable, anonymised eval cases. This proposal changes no runtime behavior or accepted ADR.
