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
3. No Intervals.icu HTTP call happens inside `domain/`, prompt templates, or LangChain `@tool` wrappers; every Intervals.icu REST API call (`/api/v1`) goes through `CyclingPlatformPort`. The OAuth redirect and token exchange go through an OAuth client `Protocol` in `web/`, implemented by an Authlib adapter, as Google sign-in does (ADR-0005). Both are faked in pytest, so it runs without network access. (Reworded 2026-12-23, see the amendment.)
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
- **Open items to settle before implementation tickets** (all but the Auuki rendering are answered in the 2026-12-23 amendment)**:**
  - Confirm Intervals.icu OAuth token expiry/refresh behavior and exact rate limits from their live API spec.
  - Register the Intervals.icu OAuth app (`https://intervals.icu/oauth/apply`) and confirm redirect URIs for local and production (`public_base_url`).
  - Confirm the exact async HTTP client dependency and encryption library (`cryptography` / `fernet` or `joserfc`) at the first implementation ticket's plan gate.
  - Validate Auuki's rendering of Intervals.icu workout text DSL on a real indoor ride before Phase 3 workout push.
- **Activation gate:** Accepted by the owner on 2026-12-21; open items above remain to be settled before or at the first implementation ticket's plan gate.

### Amendment for the OAuth connection (2026-12-23)

Approved by the owner at the plan gate of #853. It answers the open items above and rewords invariant 3.

1. **Encryption.** `cryptography`'s `Fernet` (AES-128-CBC with HMAC-SHA256), with one key in `EXTERNAL_TOKEN_ENCRYPTION_KEY`. There is no rotation: after the key is lost or changed, a stored connection reads as not connected and the athlete reconnects. `joserfc` would need more code for the same guarantee.
2. **Token expiry.** Intervals.icu documents none, and its author says it uses only access tokens, no refresh tokens ([forum](https://forum.intervals.icu/t/intervals-icu-oauth-support/2759), read 2026-12-23). `refresh_token` and `expires_at` stay nullable and are filled only if a response carries them. No refresh branch is built.
3. **Redirect URI.** `PUBLIC_BASE_URL` plus `/integrations/intervals/callback`. Localhost needs no registration; the production URI is registered on the OAuth app. Nothing connects until Intervals.icu approves that app, which the owner applies for.
4. **Pending and disabled users.** Under `/integrations/` they get the status screen (ADR-0005) with a 403, so a refused connect or disconnect never reads as done. Every other path keeps its 200.
5. **Disconnect is local.** It deletes our row, and with it our only copy of the token. The app stays listed in the athlete's Intervals.icu account until it is revoked there. The remote call, `DELETE /api/v1/disconnect-app`, goes through `CyclingPlatformPort` and belongs to #855. (Replaced 2026-12-24, see item 7 of the ride import amendment.)
6. **HTTP client.** `httpx2`, which the app and Authlib's Starlette client already use.
7. **Rate limits.** An OAuth app gets 100 requests per user per day up to 500 users, at least 5,000 a day; a rolling 15-minute limit of 1/8 of the daily one, at least 2,500; and 10 calls a second per IP. Over the limit is a 429 with `Retry-After` ([forum](https://forum.intervals.icu/t/api-access-to-intervals-icu/609), read 2026-12-23). A connect makes one call, so it needs no limiter; #855 handles the 429.
8. **The OAuth exchange stays outside `CyclingPlatformPort`.** Decision 1 prescribes Authlib for it, while invariant 3 sent all external I/O through the port. The reworded invariant keeps its purpose: no network in tests.

**Still open.** The real token exchange is unproven until the OAuth app is approved. Auuki's rendering of the workout DSL waits for Phase 3.

### Amendment for the ride import (2026-12-24)

Approved by the owner at the plan gate of #855. It settles what decision 4 leaves open about an imported draft, and replaces item 5 of the amendment above.

1. **Where an imported draft lives.** A draft belongs to a conversation and a message (ADR-0022), so a sync that finds new rides starts one new conversation: the line "Import rides from Intervals.icu" on the athlete's side, one fixed reply (template `rides_imported`), and one card per ride. It is never added to an open conversation, where a reply may still be streaming. A sync with nothing new writes nothing. Unconfirmed imports go with their conversation after 14 days without activity (PRD B26), like every other draft.
2. **What counts as already imported.** A saved ride, a pending draft, a discarded draft, and a draft whose session the athlete deleted from History (`session_drafts.session_deleted_at`, ADR-0022). A ride the athlete discarded or deleted stays gone. One they confirmed and then undid in Chat can be imported again. (Deleted rides added 2026-12-25, owner-directed, #931. A ride deleted before that shipped has no mark and can be offered again while it is in the window.)
3. **"Recent" is the last 14 days**, today included, in the athlete's timezone. It is never longer than chats are kept (`CONVERSATION_RETENTION_DAYS`), so a discarded or deleted ride leaves the window before the draft that remembers it is purged: the import's conversation is never older than the ride, and it is kept at least that many days after the import.
4. **An imported ride is always its own session.** The "same session?" question (PRD B16, ADR-0014) isn't asked, and an import is not matched against a ride the athlete typed: they discard one of the two. A ride typed later never joins a saved import either: the import's log carries the time of the sync, not of the ride.
5. **No sport switch.** A switch reads the log's text again (PRD B23), and an import has none. The card offers none and the route refuses it.
6. **What is read.** Duration (`moving_time`), distance, average and weighted power, average heart rate and training load. A measure that is missing or out of range stays empty. An activity of another sport, a Strava stub, and a ride with neither duration nor distance are skipped and counted.
7. **Disconnect also revokes.** It calls `DELETE /api/v1/disconnect-app` with the athlete's token, best effort, and then deletes our row whatever the answer. With no token we can read, it only deletes the row. Deleting the account stays local.
8. **Errors.** A 401 or 403 asks the athlete to reconnect; a timeout, a 429, a 5xx or an unusable answer asks them to try again, passing on `Retry-After`. Neither writes anything.

**Still open.** No local API key was added, so nothing has run against the real Intervals.icu. The units (read as seconds and metres), the shape of a real response and the revoke call are unproven until the OAuth app is approved.
