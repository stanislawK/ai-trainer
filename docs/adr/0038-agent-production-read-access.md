# ADR 0038 — Agent production read access

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-20 |
| Related | PRD-0014 (G1, G6, G12), ADR-0005, ADR-0009, ADR-0021, ADR-0023, ADR-0024, ADR-0029, ADR-0030, ADR-0034, ADR-0036, [docs/research/agent-production-access.md](../research/agent-production-access.md) |

## Context

Several accepted invariants historically forbade every agent read of production: ADR-0023 prohibited agent deployment API calls, ADR-0024 barred host and database access, ADR-0030 barred Grafana Cloud API calls, and ADR-0036 treated knowledge staging tokens as the sole agent route to production.

Production diagnostics and evaluation workflows (PRD-0014 G6) need narrow, read-only visibility into deployed release state, bounded telemetry, and selected application facts — while preserving per-user isolation (PRD-0014 G1) and owner-only release authority (PRD-0014 G12). Research in [agent-production-access.md](../research/agent-production-access.md) (#793) identifies three minimal read-only channels and rules out direct SQL roles, backup restores, and broad Grafana MCP access.

## Decision

Permit agents read-only access to production solely through the three named channels below once the owner accepts this ADR. No host, SSH, database, write, release-tag, dispatch, approval, or backup-restore credential is granted.

1. **GitHub deployment records** — `GET /repos/{owner}/{repo}/deployments` (filtered to `environment=production`) and `GET /repos/{owner}/{repo}/deployments/{deployment_id}/statuses`, using a fine-grained repository Deployments read token if required. Owner-only release authority (ADR-0023) is unchanged. Because a repository `Deployments: read` token covers all environments, the caller must verify `deployment.environment == "production"` before reading statuses; while a raw token sits in the agent environment, that filter is an honest-mistake guard rather than a hard boundary (hard enforcement requires an out-of-agent broker or proxy).
2. **Grafana Cloud read-only telemetry** — a separate stack-restricted Cloud Access Policy token (never Alloy's ingestion credential) with read scopes `logs:read` (Loki `GET /loki/api/v1/query_range`), `metrics:read` (Mimir `GET <prefix>/api/v1/query` and `GET <prefix>/api/v1/query_range`), and `traces:read` (Tempo `GET /api/search` and `GET /api/traces/<traceID>`). Alert-state scopes (`alerts:read`, `alert-state-history:read`) remain deferred until the stack's endpoint and minimum credential are verified. Queries use bounded, allowlisted templates with small result limits and redacted output omitting opaque `user_id`. Because Loki log lines currently carry opaque `user_id` (ADR-0030), enforcing invariant 4 as a hard boundary requires either an out-of-agent proxy/broker that enforces allowlisted templates, result caps, and `user_id` stripping or Alloy-side `user_id` removal; while a raw `logs:read` token sits in the agent environment, client-side filtering is an honest-mistake guard only.
3. **Scoped app HTTPS read routes** — served through existing Cloudflare + Caddy Authenticated Origin Pulls ingress with separate read-only bearer tokens stored hashed at rest, expiring within 30 days, revocable, and re-checking `active` and `ADMIN_EMAILS` on every request (same verification pattern as ADR-0036, distinct scope from knowledge staging). Routes extend ADR-0029's per-token and failing-auth (`CF-Connecting-IP`) rate limits plus explicit response-size caps, and record every read in a structured app audit log/table:
   - *Ops / aggregate routes*: aggregate diagnostics only, with zero user identifiers (not even opaque `user_id`).
   - *Self-chat export route*: returns only the token owner's own chats, bounded by the ADR-0021 retention window.

**Future chat-text stores.** Any later store of chat text (export tables, caches, staging tables, or debug stores) falls under the same allow-list (owner-only, permitted routes and fields defined by this ADR or the export contract — never arbitrary cross-user dumps) and ADR-0021's retention and purge controls: on-read `conversation_retention_days` filtering, daily `ai-trainer purge-conversations` hard delete, and `ON DELETE CASCADE` on account deletion (G7).

### Invariants

1. No host, SSH, database, write, release-tag, dispatch, approval, or backup-restore credential is granted to agents.
2. All agent-callable production read routes across all three channels are `GET` only.
3. Every production read is recorded: app bearer-token reads (channel 3) write a structured audit log/table row per request (timestamp, token ID, internal actor ID, route, outcome — no chat content, secrets, or query PII); GitHub deployment-record reads (channel 1) and Grafana Cloud telemetry reads (channel 2) rely on their platform audit/query logs (plus any broker/proxy log if introduced).
4. Ops and telemetry responses returned to agents carry no user identifier (no opaque `user_id`, email, name, client IP, or message content). Hard enforcement for channel 2 requires stripping `user_id` in Alloy or an out-of-agent proxy/broker.
5. A chat-export route returns only the token owner's own chats within the ADR-0021 retention window; no cross-user chat read exists.
6. Any later store of chat text falls under the same allow-list (owner-only, explicitly permitted routes/fields) and ADR-0021 retention/purge controls (on-read `conversation_retention_days` filter, daily `ai-trainer purge-conversations` hard delete, and `ON DELETE CASCADE` on account deletion).
7. Credentials are separated per channel (Grafana read ≠ Alloy ingestion; diagnostics/export ≠ knowledge staging). App read tokens are stored hashed, expire within 30 days, are revocable, and re-check `active` and `ADMIN_EMAILS` on every request.
8. Alert-state read scopes (`alerts:read`, `alert-state-history:read`) stay unprovisioned until the stack's endpoint and minimum credential are confirmed.

## Alternatives considered

- **Read-only SQL role** — crosses the private host/database boundary (ADR-0023, ADR-0024) and allows arbitrary queries over athlete records without route-level projection or per-request access checks ([agent-production-access.md](../research/agent-production-access.md)).
- **Backup restore for diagnostics** — creates an extra copy of unrelated production data and lags behind live incidents; keep backups strictly for recovery (ADR-0023).
- **Broad Grafana MCP** — exposes a wider tool surface than the known read queries require; prefer a narrowly scoped HTTP client ([upstream tool configuration](https://github.com/grafana/mcp-grafana/blob/main/docs/sources/configure/enable-and-disable-tools.md)).

## Consequences

- **Amended ADRs (dated amendments applied, all remain `Accepted`):** [ADR-0005](0005-auth-and-tenancy.md) (invariants 1–2; invariant 3 already exempts `GET`), [ADR-0009](0009-prompt-evaluation-pipeline.md) (invariant 5), [ADR-0021](0021-conversations-and-retention.md) (retention/purge extension to future chat-text stores), [ADR-0023](0023-production-deployment-and-release.md) (invariant 1 and inline update at line 237), [ADR-0024](0024-production-data-and-migration-safety.md) (invariant 5), [ADR-0029](0029-request-and-model-call-limits.md) (per-token and failing-auth limits + response-size caps), [ADR-0030](0030-production-observability-on-grafana-cloud.md) (invariants 1 and 6), [ADR-0034](0034-lean-evaluation.md) (invariant 5), and [ADR-0036](0036-knowledge-ingestion-at-scale.md) (invariant 2 and inline update to invariant 8 at line 97).
- **Harness and rules:** `CLAUDE.md`, `AGENTS.md`, `.claude/rules/operability.md`, `.agents/rules/operability.md`, `.claude/rules/python.md`, and `.agents/rules/python.md` cross-reference this ADR.
- **Open items carried from #793:**
  - Confirm live `scripts/knowledge_client.py` reachability through Cloudflare using an owner-supplied production URL and token.
  - Confirm the Grafana Cloud alert-state endpoint and minimum read-only credential before provisioning `alerts:read` or `alert-state-history:read`.
  - Define exact query templates, application projections, lookback windows, result/response-size limits, and whether channels 1–2 sit behind a broker/proxy (or strip `user_id` in Alloy) in the follow-up implementation tickets.
  - Update `.claude/hooks/guard_release.py`, `tests/unit/test_guard_release_hook.py`, and `docs/adr/0023-production-deployment-and-release.md:88-95` under an owner-approved follow-up on acceptance so `GET` on `production` deployments/statuses is permitted without opening mutating calls or non-`production` reads (`.agents/rules/operability.md`, `.claude/rules/operability.md`).
- **Activation gate:** accepted by the owner on 2026-12-22. Follow-up implementation tickets may proceed under the invariants above; alert-state scopes remain deferred until confirmed.
- **2026-12-22 (#800, admin-token scopes):** Implemented `admin_tokens.scopes text[]` with the closed scope set `knowledge`, `ops:read`, and `field:read`, and enforced **exactly one scope per token** (`cardinality(scopes) = 1`) in both domain validation and PostgreSQL `CHECK` constraints, fulfilling ADR-0036 invariant 2 and ADR-0038 invariant 7 (one purpose per token; knowledge staging, ops diagnostics, and self-chat export never share a token). Pre-migration rows default to `['knowledge']`.
- **2026-12-23 (#805, self-chat export):** `GET /api/admin/field/chats` returns the token owner's conversations active since a date, whole, inside the ADR-0021 window. The owner must also be listed in `FIELD_EXPORT_USER_IDS` (empty by default); otherwise the list is empty. Caps: 50 conversations and 1,000 turns per response, newest first, with `truncated`. Emails, phone numbers and the owner's name are replaced in every text, best effort, and a photo turn is its label only. The export stores nothing.
- **2026-12-24 (#807, local review inbox):** Approved by the owner at #807's plan gate. `scripts/prod/field_export.py` writes the self-chat export to the git-ignored `evals/field/inbox/` on the owner's laptop, which counts as a later store of chat text (invariant 6). Each run first deletes inbox transcripts whose last message is more than 14 days old (ADR-0021's default), and touches only files that carry the script's marker line. A transcript the owner has read and moved out of the inbox is a field transcript (ADR-0034) and is never touched. Limits: the purge happens when the script runs, not daily, and deleting a chat or an account in the app doesn't reach the laptop. The `field:read` token has its own Keychain entry (invariant 7), and a run against a loopback host reads `FIELD_API_TOKEN` instead.
- **2026-12-24 (#806, drafts in the self-chat export, owner-approved at the plan gate):** each exported turn also carries `drafts`, the drafts extracted from it, oldest first, under the same allow-list, retention and scrub. One message can log two sports; a turn without a draft has an empty list.
  - `proposed_payload` is the draft as the extraction first made it ([ADR-0022](0022-training-session-schema.md)), `null` for a draft stored before that was kept, and for an imported ride ([ADR-0040](0040-cycling-intervals-icu-integration.md)), which no model proposed.
  - `confirmed_payload` is the draft as the athlete confirmed it, not the `training_sessions` row: a session can merge logs from outside the retention window and be edited later in history. It is `null` for a draft with no saved session: pending, discarded, undone, or its session deleted.
  - `edited` is true when a `draft_edited` event names the draft ([ADR-0034](0034-lean-evaluation.md)), so it can be false for one edited before the link existed. Only the edit form records that event: a choice answer, a photo fill and a machine label typed at confirm also change the draft, so the two payloads can differ with `edited` false. An edit before a sport change doesn't count, since the change makes a new proposal. `discarded` is the draft's own status, since the event is best effort.
  - A payload holds `occurred_on`, `date_source`, `started_at`, `duration_min`, `rpe`, `feeling`, `notes` and the sport `payload`. `timezone` is left out: it hints at a location and no eval reads it.
  - Every string value in both payloads is scrubbed, at any depth, except one that is wholly a UUID or an ISO date or time. Keys are schema names and stay.
  - Cap: 1,000 drafts per response, newest first; a cut sets `truncated`.
