# ADR 0040 — Cycling platform integration via Intervals.icu (for Auuki)

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-21 |
| Related | PRD-0015 (B51–B53, F26, G1, G7), ADR-0003, ADR-0005, ADR-0007, ADR-0024, ADR-0029, ADR-0032, [docs/research/cycling-intervals-icu.md](../research/cycling-intervals-icu.md), [docs/research/workflow-orchestration.md](../research/workflow-orchestration.md) |

## Context

Athletes training indoors on Auuki need a smooth way to import completed rides into `ai-trainer` and later push planned structured cycling workouts to Auuki (PRD-0015 B51–B53, F26). Auuki has no public backend API of its own, but natively syncs planned workouts and completed `.fit` rides with Intervals.icu. Because `ai-trainer` is multi-user (ADR-0005) and M4 workflow orchestration is still under evaluation (`#829`), the integration must protect per-user credentials, keep onboarding beginner-friendly, preserve draft confirmation, and stay independent of the chat/planning orchestrator.

## Decision

Integrate Auuki through the **Intervals.icu REST API v1** behind a hexagonal port and adapter (ADR-0003):

1. **Per-user OAuth 2.0 authentication (Authlib).** Production users connect Intervals.icu via standard OAuth 2.0 (`https://intervals.icu/oauth/authorize` and `https://intervals.icu/api/oauth/token`) using `authlib` (already in `pyproject.toml`), requesting minimal scopes: `ACTIVITY:READ` for ride import and `CALENDAR:WRITE` when workout push lands. A personal API key fallback is permitted only in local development behind an explicit dev flag while awaiting Intervals.icu OAuth app approval, never in production.
2. **Encrypted per-user connection storage.** Add a `user_id`-scoped `external_connections` table (`provider`, `external_athlete_id`, encrypted `access_token` / optional `refresh_token`, `scopes`, `expires_at`, timestamps) via an expand-only Alembic migration (ADR-0024) with `ON DELETE CASCADE` on `users.id` (G7). Tokens are encrypted at rest with authenticated symmetric encryption using a key from `.env` (`Settings`), and are never logged, traced, returned to templates, or passed to an LLM.
3. **Hexagonal port and orchestrator-agnostic use cases.** Define `CyclingPlatformPort` (`typing.Protocol`) in `src/ai_trainer/application/ports/cycling_platform.py` and `IntervalsIcuAdapter` in `src/ai_trainer/adapters/intervals_icu.py`, wired in `main.py`. Application use cases in `src/ai_trainer/application/cycling_sync.py` take `user_id` explicitly (ADR-0003 invariant 5) and can be called from web routes, plain async flows, `pydantic-graph`, or LangGraph nodes without importing LangChain models (ADR-0007 invariant 2).
4. **Draft confirmation and idempotency.**
   - *Phase 1–2 (Import):* On-demand sync pulls completed rides (`GET /api/v1/athlete/0/activities`) and turns each new ride into a cycling session draft for the athlete to confirm, deduplicated by `(user_id, provider, external_activity_id)`.
   - *Phase 3 (Workout push):* Planned structured workouts are rendered in Intervals.icu text DSL and upserted via `POST /api/v1/athlete/0/events/bulk?upsert=true` with a deterministic `external_id`, strictly after explicit athlete confirmation.
5. **Beginner-friendly setup UI.** Settings provides a guided 3-step card (F26): (1) one-click "Connect Intervals.icu", (2) concise beginner instructions to link Auuki to Intervals.icu, and (3) a "Check connection" / "Sync rides" button with clear disconnect and revoke controls.
6. **Webhooks deferred.** Ship on-demand sync first. A later ticket may add a secret-verified `POST /webhooks/intervals-icu` endpoint that triggers background pull/draft creation for connected athletes, respecting ADR-0029 rate limits and noting that Intervals.icu excludes Strava-originated activities.

### Invariants

1. Every external connection and synced record is strictly scoped to `user_id` and deleted on account deletion (`ON DELETE CASCADE`, G1, G7).
2. OAuth tokens and API keys are stored encrypted at rest, never written to logs, traces, prompts, or HTML responses.
3. No Intervals.icu HTTP call happens inside `domain/`, prompt templates, or LangChain `@tool` wrappers; all external I/O goes through `CyclingPlatformPort` so pytest runs without network access.
4. No imported ride is saved as a confirmed session and no planned workout is pushed to Intervals.icu without explicit athlete confirmation.
5. Ride imports are deduplicated by `(user_id, provider, external_activity_id)` and workout pushes are idempotent via `external_id`.
6. No LangChain chat model is introduced by this integration (ADR-0007 invariant 2).

## Alternatives considered

- **Personal API key for all users** — poor beginner UX (copying secrets from Developer Settings), harder revocation, and higher leakage risk than OAuth 2.0 ([cycling-intervals-icu.md](../research/cycling-intervals-icu.md)).
- **Direct Auuki fork / browser integration** — Auuki has no public backend API and runs locally in the browser over Web Bluetooth; maintaining a custom fork duplicates trainer-control work ([dvmarinoff/Auuki](https://github.com/dvmarinoff/Auuki)).
- **`.zwo` XML file generation/upload** — verbose and error-prone for LLMs compared to Intervals.icu's native plain-text workout DSL ([cycling-intervals-icu.md](../research/cycling-intervals-icu.md)).
- **Webhooks in v1** — adds public ingress, secret rotation, and async debrief plumbing before the core OAuth + draft-import loop is proven.

## Consequences

- **Delivery order:** Depends on basic cycling activity tables (ADR-0032) and remains compatible with `#829`'s M4 orchestrator decision.
- **Open items to settle before implementation tickets:**
  - Confirm Intervals.icu OAuth token expiry/refresh behavior and exact rate limits from their live API spec.
  - Register the Intervals.icu OAuth app (`https://intervals.icu/oauth/apply`) and confirm redirect URIs for local and production (`public_base_url`).
  - Confirm the exact async HTTP client dependency and encryption library (`cryptography` / `fernet` or `joserfc`) at the first implementation ticket's plan gate.
  - Validate Auuki's rendering of Intervals.icu workout text DSL on a real indoor ride before Phase 3 workout push.
- **Activation gate:** Accepted by the owner on 2026-12-21; open items above remain to be settled before or at the first implementation ticket's plan gate.
