# Research — Cycling integration via Intervals.icu for Auuki

| | |
|---|---|
| Ticket | Planning pre-work (feeds M2c / M4c cycling tickets) |
| Read on | 2026-12-21 |
| Feeds | ADR-0040, PRD-0015; cycling sync and workout-push tickets after basic cycling tables and #829 |

## Questions

1. How does Auuki sync planned workouts and completed rides, and does it expose its own public API?
2. How should a multi-user web app authenticate against Intervals.icu (OAuth 2.0 vs personal API keys)?
3. Which Intervals.icu API endpoints, scopes, and workout formats support reading completed rides and pushing structured workouts?
4. How do Intervals.icu webhooks behave, and what data-source caveats apply?
5. How does this integration stay consistent with the M4 workflow-orchestration evaluation (`#818`, `#824`, `#827`, `#829`) and ADR-0007?

## Findings

### 1. Auuki workout and ride sync

- Auuki ([dvmarinoff/Auuki](https://github.com/dvmarinoff/Auuki), read 2026-12-21) is a browser-based indoor cycling app that controls smart trainers via Web Bluetooth.
- Auuki connects natively to Intervals.icu in its Settings to pull scheduled daily structured workouts from the athlete's Intervals.icu calendar and upload completed ride files back to Intervals.icu ([auuki.com](https://auuki.com), read 2026-12-21).
- Auuki does not expose a separate multi-user backend API; Intervals.icu acts as the canonical sync bridge.

### 2. Multi-user authentication on Intervals.icu

- Personal scripts use HTTP Basic Auth (`API_KEY:<key>`) generated under Intervals.icu Developer Settings, whereas multi-user applications register an OAuth 2.0 client via Intervals.icu (`https://intervals.icu/oauth/apply`) and manage `client_id`, `client_secret`, redirect URIs, and webhooks under `/settings/apps` ([Intervals.icu API & OAuth docs](https://intervals.icu), read 2026-12-21).
- OAuth 2.0 authorization uses `https://intervals.icu/oauth/authorize` and exchanges the code at `https://intervals.icu/api/oauth/token`, returning a Bearer token scoped strictly to the authorizing athlete ([Intervals.icu OAuth docs](https://intervals.icu), read 2026-12-21).
- `ai-trainer` already ships `authlib>=1.9.9` for Google OAuth (ADR-0005), so Intervals.icu OAuth can reuse the same client library without adding an auth framework.

### 3. Endpoints, scopes, and workout format

- Base URL: `https://intervals.icu/api/v1`; athlete path `0` targets the token owner (`GET /api/v1/athlete/0/activities?oldest=YYYY-MM-DD&newest=YYYY-MM-DD`) ([Intervals.icu API v1](https://intervals.icu), read 2026-12-21).
- Granular comma-separated scopes use `<AREA>:<READ|WRITE>` (where `WRITE` implies `READ`): `ACTIVITY:READ` covers completed activities and `CALENDAR:WRITE` covers planned workouts/events ([Intervals.icu OAuth scopes](https://intervals.icu), read 2026-12-21).
- Structured workouts can be upserted in bulk via `POST /api/v1/athlete/0/events/bulk?upsert=true` with `category: "WORKOUT"`, `type: "Ride"`, `start_date_local`, `name`, `description` (Intervals.icu plain-text workout DSL, avoiding verbose `.zwo` XML), and an optional `external_id` for idempotent updates ([Intervals.icu API v1](https://intervals.icu), read 2026-12-21).
- **Listing activities** ([OpenAPI spec](https://intervals.icu/api/v1/docs), read 2026-12-24): `oldest` is required and `newest` defaults to now; both are local dates, and the list is newest first. The import reads `id` (a string), `type`, `start_date_local`, `start_date`, `moving_time`, `distance`, `icu_average_watts`, `icu_weighted_avg_watts`, `average_heartrate` and `icu_training_load`. There is no `average_watts`.
- The spec gives no units for `moving_time`, `distance` or `icu_intensity`. The import assumes seconds and metres for the first two and leaves the third out.
- A Strava activity comes back as a stub: `id`, `icu_athlete_id`, `start_date_local`, `source` and `_note` ([OpenAPI spec](https://intervals.icu/api/v1/docs), read 2026-12-24).
- **Revoking** is `DELETE /api/v1/disconnect-app` with the Bearer token: 200, or 401 for a missing or invalid token. What the activities call answers to a revoked token is not documented ([OpenAPI spec](https://intervals.icu/api/v1/docs), read 2026-12-24).

### 4. Webhooks and caveats

- Intervals.icu OAuth apps can register a webhook callback URL for events such as `ACTIVITY_UPLOADED`, `ACTIVITY_ANALYZED`, and `CALENDAR_UPDATED`; payloads include an app-configured `secret` field and an `events` array containing `athlete_id` and event metadata ([Intervals.icu webhooks](https://intervals.icu), read 2026-12-21).
- Activities synced into Intervals.icu from Strava are restricted by Strava's API terms: Intervals.icu does not deliver activity webhooks or full metrics for Strava-sourced activities, whereas direct uploads (including Auuki `.fit` uploads) are delivered normally ([Intervals.icu API docs](https://intervals.icu), read 2026-12-21).

### 5. Consistency with M4 orchestration tickets (`#818`, `#824`, `#827`, `#829`)

- `#829` (`docs: Measure the planning slice in LangGraph`) is still open and has not settled whether M4 uses plain async, `pydantic-graph`, or LangGraph ([workflow-orchestration.md](workflow-orchestration.md), read 2026-12-21).
- Under ADR-0007 invariant 2, Pydantic AI makes every chat-model call and no LangChain chat model may be imported even if LangGraph is adopted (`#829` acceptance criteria).
- Placing Intervals.icu behind a hexagonal port (`application/ports/`) and application use cases (ADR-0003) keeps the integration independent of the M4 orchestrator choice and testable without network calls.

## Recommendations for this project

- Use the Intervals.icu API Bridge via OAuth 2.0 (`ACTIVITY:READ` first, `CALENDAR:WRITE` for workout push) with encrypted per-user token storage (`ON DELETE CASCADE` for G7).
- Provide a beginner-friendly Settings setup flow (one-click OAuth connect + 3-step plain-language Auuki linking guide + connection check), reserving personal API keys strictly for local dev while awaiting Intervals.icu OAuth app approval.
- Start with on-demand ride import into user-confirmed cycling drafts (deduplicated by external activity ID), then add confirm-before-push workout scheduling (using `external_id`), and defer webhooks until post-ride automation is needed.

## Open questions

- **OAuth token lifetime & refresh mechanics:** Answered from the author's posts, not yet from a live response. His example token response has only `token_type`, `access_token`, `scope` and `athlete {id, name}`, and he says Intervals.icu "doesn't use refresh tokens, only access tokens" ([forum 2759](https://forum.intervals.icu/t/intervals-icu-oauth-support/2759), read 2026-12-23). No lifetime is documented. Confirm with a real exchange once the OAuth app is approved.
- **OAuth app approval lead time:** Confirm lead time and required fields (privacy policy URL, redirect URIs) at `https://intervals.icu/oauth/apply` before scheduling the production OAuth rollout ticket.
- **API rate limits & HTTP client choice:** Answered. An OAuth app gets 100 requests per user per day up to 500 users (at least 5,000 a day), a rolling 15-minute limit of 1/8 of the daily one (at least 2,500) and 10 calls a second per IP; over the limit is a 429 with `Retry-After` ([forum 609](https://forum.intervals.icu/t/api-access-to-intervals-icu/609), read 2026-12-23). The HTTP client is `httpx2` (ADR-0040 amendment).
- **Real activity response:** Confirm the units of `moving_time` and `distance`, the cycling values of `type`, and the status a revoked token gets, with a real sync once the OAuth app is approved (#855).
- **Workout DSL validation:** Confirm the exact subset of Intervals.icu workout text syntax supported by Auuki's parser (e.g. `%` of FTP, cadence targets, ramp intervals) with a real ride test before M4c.

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| [dvmarinoff/Auuki](https://github.com/dvmarinoff/Auuki) | Upstream code | 2026-12-21 |
| [Auuki](https://auuki.com) | Official docs | 2026-12-21 |
| [Intervals.icu API v1 & OAuth](https://intervals.icu) | Official docs | 2026-12-21 |
| [Intervals.icu OpenAPI spec](https://intervals.icu/api/v1/docs) | Official docs | 2026-12-24 |
| [Intervals.icu OAuth support](https://forum.intervals.icu/t/intervals-icu-oauth-support/2759) | Post by the Intervals.icu author | 2026-12-23 |
| [API access to Intervals.icu](https://forum.intervals.icu/t/api-access-to-intervals-icu/609) | Post by the Intervals.icu author | 2026-12-23 |
| [workflow-orchestration.md](workflow-orchestration.md) | Repo research (`#818`, `#824`, `#827`, `#829`) | 2026-12-21 |
