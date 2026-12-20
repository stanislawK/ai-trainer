# ADR 0038 — Agent production read access

| | |
|---|---|
| Status | Proposed |
| Date | 2026-12-20 |
| Related | PRD-0014 (G1, G6, G12), ADR-0005, ADR-0009, ADR-0021, ADR-0023, ADR-0024, ADR-0030, ADR-0034, ADR-0036, [docs/research/agent-production-access.md](../research/agent-production-access.md) |

## Context

Several accepted invariants historically forbade every agent read of production: ADR-0023 prohibited agent deployment API calls, ADR-0024 barred host and database access, ADR-0030 barred Grafana Cloud API calls, and ADR-0036 treated knowledge staging tokens as the sole agent route to production.

Production diagnostics and evaluation workflows (PRD-0014 G6) need narrow, read-only visibility into deployed release state, bounded telemetry, and selected application facts — while preserving per-user isolation (PRD-0014 G1) and owner-only release authority (PRD-0014 G12). Research in [agent-production-access.md](../research/agent-production-access.md) (#793) identifies three minimal read-only channels and rules out direct SQL roles, backup restores, and broad Grafana MCP access.

## Decision

Permit agents read-only access to production solely through the three named channels below once the owner accepts this ADR. No host, SSH, database, write, release-tag, dispatch, approval, or backup-restore credential is granted.

1. **GitHub deployment records** — `GET /repos/{owner}/{repo}/deployments` (production environment only) and `GET /repos/{owner}/{repo}/deployments/{deployment_id}/statuses`, using a fine-grained repository Deployments read token if required. Owner-only release authority (ADR-0023) is unchanged.
2. **Grafana Cloud read-only telemetry** — a separate stack-restricted Cloud Access Policy token (never Alloy's ingestion credential) with read scopes `logs:read` (Loki `GET /loki/api/v1/query_range`), `metrics:read` (Mimir `GET <prefix>/api/v1/query` and `GET <prefix>/api/v1/query_range`), and `traces:read` (Tempo `GET /api/search` and `GET /api/traces/<traceID>`). Alert-state scopes (`alerts:read`, `alert-state-history:read`) remain deferred until the stack's endpoint and minimum credential are verified. Queries use bounded, allowlisted templates with small result limits and redacted output omitting opaque `user_id`.
3. **Scoped app HTTPS read routes** — served through existing Cloudflare + Caddy Authenticated Origin Pulls ingress with separate read-only bearer tokens stored hashed at rest, expiring within 30 days, revocable, and re-checking `active` and `ADMIN_EMAILS` on every request (same verification pattern as ADR-0036, distinct scope from knowledge staging). Routes enforce rate and response limits and record every read:
   - *Ops / aggregate routes*: aggregate diagnostics only, with zero user identifiers (not even opaque `user_id`).
   - *Self-chat export route*: returns only the token owner's own chats, bounded by the ADR-0021 retention window.

**Future chat-text stores.** Any later store of chat text (export tables, caches, staging tables, or debug stores) falls under the same allow-list and purge schedule as `conversations` and `chat_messages` (ADR-0021).

### Invariants

1. No host, SSH, database, write, release-tag, dispatch, approval, or backup-restore credential is granted to agents.
2. All agent-callable production read routes across all three channels are `GET` only.
3. Every app read made with an agent bearer token is recorded (timestamp, token ID/actor, route, outcome — no chat content, secrets, or query PII).
4. Ops and telemetry responses returned to agents carry no user identifier (no opaque `user_id`, email, name, client IP, or message content).
5. A chat-export route returns only the token owner's own chats within the ADR-0021 retention window; no cross-user chat read exists.
6. Any later store of chat text falls under the same allow-list and purge schedule as `conversations` and `chat_messages` (ADR-0021).
7. Credentials are separated per channel (Grafana read ≠ Alloy ingestion; diagnostics/export ≠ knowledge staging). App read tokens are stored hashed, expire within 30 days, are revocable, and re-check `active` and `ADMIN_EMAILS` on every request.
8. Alert-state read scopes (`alerts:read`, `alert-state-history:read`) stay unprovisioned until the stack's endpoint and minimum credential are confirmed.

## Alternatives considered

- **Read-only SQL role** — crosses the private host/database boundary (ADR-0023, ADR-0024) and allows arbitrary queries over athlete records without route-level projection or per-request access checks ([agent-production-access.md](../research/agent-production-access.md)).
- **Backup restore for diagnostics** — creates an extra copy of unrelated production data and lags behind live incidents; keep backups strictly for recovery (ADR-0023).
- **Broad Grafana MCP** — exposes a wider tool surface than the known read queries require; prefer a narrowly scoped HTTP client ([upstream tool configuration](https://github.com/grafana/mcp-grafana/blob/main/docs/sources/configure/enable-and-disable-tools.md)).

## Consequences

- **Amended ADRs (dated notes added, all remain `Accepted`):** [ADR-0005](0005-auth-and-tenancy.md) (invariants 1–3), [ADR-0009](0009-prompt-evaluation-pipeline.md) (invariant 5), [ADR-0023](0023-production-deployment-and-release.md) (invariant 1 and line 237), [ADR-0024](0024-production-data-and-migration-safety.md) (invariant 5), [ADR-0030](0030-production-observability-on-grafana-cloud.md) (invariants 1 and 6), [ADR-0034](0034-lean-evaluation.md) (invariant 5), and [ADR-0036](0036-knowledge-ingestion-at-scale.md) (invariants 2 and 8).
- **Harness and rules:** `CLAUDE.md`, `AGENTS.md`, `.claude/rules/operability.md`, `.agents/rules/operability.md`, `.claude/rules/python.md`, and `.agents/rules/python.md` cross-reference this proposed ADR.
- **Open items carried from #793:**
  - Confirm live `scripts/knowledge_client.py` reachability through Cloudflare using an owner-supplied production URL and token.
  - Confirm the Grafana Cloud alert-state endpoint and minimum read-only credential before provisioning `alerts:read` or `alert-state-history:read`.
  - Define exact query templates, application projections, lookback windows, and result limits in the follow-up implementation tickets.
- **Activation gate:** this ADR remains `Proposed` until the owner accepts it. No implementation ticket provisions credentials, tokens, or read routes until acceptance.
