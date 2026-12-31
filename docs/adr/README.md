# Architecture decision records (ADR)

ADRs own the *how*: stack, architecture, testing and agent workflow. The current PRD owns the *what and why* ([docs/prd/README.md](../prd/README.md)).

**Accepted nutrition opt-in amendment (2026-12-29, #1006 / #1008)** — Owner-accepted at `#1008` plan gate: [ADR-0036 `include_nutrition` amendment](0036-knowledge-ingestion-at-scale.md#consequences) (existing ADR-0036 status stays `Accepted`).

**Codex repair evidence (2026-12-21)** — [Repeat review verification](0035-parallel-agent-delivery.md#codex-repair-evidence-2026-12-21).

**Codex delivery (2026-12-20)** — [Review limits and writable worktrees](0035-parallel-agent-delivery.md#codex-review-limits-and-writable-worktrees-2026-12-20).

**Lightweight harness maintenance (2026-12-19)** — Three-tier delivery (`lightweight` / `hybrid` / `full`) for low-risk harness work across [Codex](0035-parallel-agent-delivery.md#codex-lightweight-harness-maintenance-2026-12-19), [Antigravity and Claude Code](0035-parallel-agent-delivery.md#three-tier-harness-maintenance-across-all-providers-2026-12-19).

**Owner-approved Codex amendments (2026-12-19)** for [workflow](0001-docs-driven-agent-workflow.md#amendment-for-codex-integration-2026-12-19), [design review](0019-visual-design-system.md#amendment-for-codex-design-review-2026-12-19) and [ticket delivery](0035-parallel-agent-delivery.md#amendment-for-codex-delivery-2026-12-19). Existing decisions retain their status.

| No | Title | Status | Date |
|---|---|---|---|
| 0001 | [Docs-driven agent workflow](0001-docs-driven-agent-workflow.md) | Accepted | 2026-09-16 |
| 0002 | [Runtime and tooling](0002-runtime-and-tooling.md) | Accepted | 2026-09-16 |
| 0003 | [Application architecture](0003-application-architecture.md) | Accepted | 2026-09-16 |
| 0004 | [Persistence](0004-persistence.md) | Accepted | 2026-09-16 |
| 0005 | [Auth and tenancy (POC)](0005-auth-and-tenancy.md) | Accepted | 2026-09-16 |
| 0006 | [Training domain and sport extensibility](0006-training-domain-and-sport-extensibility.md) | Accepted | 2026-09-16 |
| 0007 | [LLM integration](0007-llm-integration.md) | Accepted | 2026-09-16 |
| 0008 | [Conversation routing and prompt templates](0008-conversation-routing-and-prompt-templates.md) | Accepted | 2026-09-16 |
| 0009 | [Prompt evaluation pipeline](0009-prompt-evaluation-pipeline.md) | Accepted | 2026-09-16 |
| 0010 | [MCP tools](0010-mcp-tools.md) | Accepted | 2026-09-16 |
| 0011 | [Knowledge base and ingestion (outline)](0011-knowledge-base-and-ingestion.md) | Accepted | 2026-09-16 |
| 0012 | [Web UI](0012-web-ui.md) | Accepted | 2026-09-16 |
| 0013 | [Testing and quality](0013-testing-and-quality.md) | Accepted | 2026-09-16 |
| 0014 | [Time, timezone and session continuity](0014-time-timezone-and-session-continuity.md) | Accepted | 2026-09-16 |
| 0015 | [Structured clarification and the choice card](0015-structured-clarification.md) | Accepted | 2026-09-16 |
| 0016 | [External reference data: crags, routes and grades](0016-external-reference-data.md) | Accepted | 2026-09-16 |
| 0017 | [Geographic lookup (outline)](0017-geographic-lookup.md) | Proposed | 2026-09-16 |
| 0018 | [Observability and LLM call accounting](0018-observability-and-llm-call-accounting.md) | Accepted | 2026-09-21 |
| 0019 | [Visual design system and design handoff](0019-visual-design-system.md) | Accepted | 2026-09-23 |
| 0020 | [Decision models (System One)](0020-decision-models.md) | Accepted | 2026-10-10 |
| 0021 | [Conversations and retention](0021-conversations-and-retention.md) | Accepted | 2026-10-11 |
| 0022 | [Training-session schema](0022-training-session-schema.md) | Accepted | 2026-10-11 |
| 0023 | [Production deployment and release](0023-production-deployment-and-release.md) | Accepted | 2026-10-11 |
| 0024 | [Production data and migration safety](0024-production-data-and-migration-safety.md) | Accepted | 2026-10-11 |
| 0025 | [LLM token and latency baseline](0025-llm-token-and-latency-baseline.md) | Accepted (options picked in ADR-0026) | 2026-10-18 |
| 0026 | [LLM latency plan](0026-llm-latency-plan.md) | Accepted | 2026-10-19 |
| 0027 | [Venues, gym grading and device location](0027-venues-gym-grading-and-device-location.md) | Accepted | 2026-10-22 |
| 0028 | [Athlete profile and AI onboarding](0028-athlete-profile-and-ai-onboarding.md) | Superseded by 0041 | 2026-10-24 |
| 0029 | [Request and model-call limits](0029-request-and-model-call-limits.md) | Accepted | 2026-10-25 |
| 0030 | [Production observability on Grafana Cloud](0030-production-observability-on-grafana-cloud.md) | Accepted | 2026-10-25 |
| 0031 | [Exercise catalogue, name resolution and media links](0031-exercise-catalogue-and-name-resolution.md) | Accepted | 2026-10-30 |
| 0032 | [Per-sport activity tables](0032-per-sport-activity-tables.md) | Accepted | 2026-10-30 |
| 0033 | [Knowledge ingestion and admin upload](0033-knowledge-ingestion-and-admin-upload.md) | Accepted | 2026-10-30 |
| 0034 | [Lean evaluation](0034-lean-evaluation.md) | Accepted | 2026-10-30 |
| 0035 | [Parallel agent delivery](0035-parallel-agent-delivery.md) | Accepted | 2026-10-30 |
| 0036 | [Knowledge ingestion at scale](0036-knowledge-ingestion-at-scale.md) | Accepted | 2026-11-03 |
| 0037 | [Machine photos and athlete machines](0037-machine-photos-and-athlete-machines.md) | Accepted | 2026-11-29 |
| 0038 | [Agent production read access](0038-agent-production-read-access.md) | Accepted | 2026-12-20 |
| 0039 | [Per-message routing decisions](0039-per-message-routing-decisions.md) | Accepted | 2026-12-20 |
| 0040 | [Cycling platform integration via Intervals.icu (for Auuki)](0040-cycling-intervals-icu-integration.md) | Accepted | 2026-12-21 |
| 0041 | [Onboarding completion with or without answers](0041-onboarding-completion.md) | Superseded by 0042 | 2026-12-28 |
| 0042 | [Consent across onboarding answers](0042-onboarding-consent.md) | Accepted | 2026-12-29 |
| 0043 | [Training plans: lifecycle, schema, spend caps and real-doc evals](0043-training-plans.md) | Accepted | 2026-12-31 |

How to add an ADR: [docs/templates/README.md](../templates/README.md).
