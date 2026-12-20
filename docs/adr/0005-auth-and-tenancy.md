# ADR 0005 — Auth and tenancy (POC)

| | |
|---|---|
| Status | Accepted |
| Date | 2026-09-16 |
| Related | PRD-0001 (G1, G5, G7, G8, F6, F7, F8), ADR-0004, ADR-0010 |

## Context

The app is multi-user from day one (G1) and users can delete everything (G7). For the POC the project owner chose Google sign-in only, running locally. Anyone with a Google account can complete that sign-in, so access is approval-gated (G8): only people the owner admits can use the app, and admitting them must not need a redeploy.

## Decision

- **Google OAuth 2.0 / OpenID Connect is the only login method.** Use Authlib's Starlette client, registered with `server_metadata_url='https://accounts.google.com/.well-known/openid-configuration'` and scopes `openid email profile`.
- Users are keyed by Google `sub`. Email and name are stored for display and for matching `ADMIN_EMAILS`. No passwords exist.
- Authlib needs Starlette's `SessionMiddleware` (a signed cookie) for OAuth state. That cookie holds only transient OAuth state and an opaque session ID.
- The authenticated session record lives in PostgreSQL, so it can expire and be revoked. The cookie is HttpOnly and SameSite=Lax. `Secure` comes from a setting that defaults to on. Chrome and Firefox treat `http://localhost` as a secure context, so the default works for local development there. It is turned off for a local run only when that run needs it: serving the POC over plain HTTP to another device (a phone on the LAN), or a browser that drops `Secure` cookies on `http://localhost` (see Consequences).
- **Every state-changing request is CSRF-checked** (#15) with a stateless, signed token bound to the session: the HMAC-SHA256 of the session id under a dedicated `csrf_secret_key` setting, kept separate from `session_secret_key` so the two signers don't share a key. `CsrfMiddleware` computes `request.state.csrf_token` from the `session_id` cookie on every request (`None` without one) so templates can expose it without knowing how it's derived, and rejects any non-`GET`/`HEAD`/`OPTIONS` request with `403` unless it carries a matching value in the `X-CSRF-Token` header. Nothing is stored server-side; the server just recomputes the expected token and compares. `layouts/base.html`'s `<html>` tag sets `hx-headers:inherited='{"X-CSRF-Token": "..."}'` (htmx 4's documented pattern, `/bigskysoftware/htmx/v4.0.0`), so every htmx-issued request from a rendered page carries the header automatically with no per-form wiring. A custom header defeats CSRF here because a cross-site form can't set one, and a cross-origin `fetch` that tries gets blocked by CORS since the app grants none.
- **Access is approval-gated (G8).** Every user has a status: `pending`, `active` or `disabled`. Signing in creates the account as `pending`, and only an `active` user may use the app. This replaces an email allowlist: it needs no redeploy, and a pending user can spend nothing.
- **Admins come from settings.** `ADMIN_EMAILS` is a list, even while it holds one address. It is matched case-insensitively against the Google email, and only when the `email_verified` claim is true. Admin rights are derived per request and never stored as a database role, so removing an address demotes that person immediately. An account whose verified email is in `ADMIN_EMAILS` is created `active`, which bootstraps the first admin — otherwise nobody could approve anyone. Every sign-in re-checks the list: an existing `pending` or `disabled` account whose verified email is listed becomes `active`, recorded as a status change with that admin as the actor. Signing in before `ADMIN_EMAILS` is set therefore never leaves the owner locked out.
- **Minimal admin view in M0 (F7).** An admin-only page lists users with their status and changes it. An admin cannot change their own status. A richer view comes later.
- **Status changes take effect at once.** Moving a user to `disabled` or `pending` revokes that user's sessions immediately, rather than waiting for them to expire.
- A `pending` or `disabled` user sees a neutral status screen and nothing else (F8). It never reveals anything about other accounts.
- The POC runs locally: the OAuth client uses `http://localhost` redirect URIs and secrets come from `.env`. Hosting, HTTPS and production redirect URIs belong to a later infra ADR.
- `User.locale` defaults to `en` — the seam for Polish (G5).
- Account deletion (G7) removes the user row; cascades remove all user-owned data (ADR-0004) and all sessions.

### Invariants

1. `user_id` comes only from the authenticated server-side session — never from a request body, query string, form field or LLM tool argument.
2. Every route except sign-in, the OAuth callback, sign-out and health requires an authenticated session.
3. Every request other than GET, HEAD or OPTIONS is CSRF-checked.
4. Google access and refresh tokens are not persisted; only `sub`, email and name are.
5. The session cookie's `Secure` flag defaults to on and is off only for a local plain-HTTP run that needs it. Any hosted deployment serves HTTPS with `Secure` on.
6. A new account is created `pending`, unless its verified email is in `ADMIN_EMAILS`. A sign-in with a listed, verified email activates a `pending` or `disabled` account. Every other status change is made by an admin.
7. Every route except sign-in, the OAuth callback, sign-out, health and the status screen requires an `active` user. The check happens when the session is resolved, on every request — never only at sign-in.
8. Admin rights come from `ADMIN_EMAILS` and a verified email, never from a stored role or a request value.
9. Every status change is recorded: actor, target, old status, new status and timestamp.
10. Moving a user out of `active` revokes that user's sessions immediately.

## Consequences

- Superseded when more login methods or hosting arrive.
- Tests cover: unauthenticated access is refused, tenancy across users, CSRF rejection, and complete account deletion.
- Tests also cover: a new account is `pending` and blocked from every feature; activation grants access; moving out of `active` ends live sessions at once; a non-admin cannot reach the admin view or its actions; admin rights follow `ADMIN_EMAILS` rather than the database; an admin cannot change their own status.
- Owner-directed amendment, 2026-09-29: `ADMIN_EMAILS` is re-checked on every sign-in, not only at account creation (Decision, invariant 6).
  - **Why.** Signing in once before the list was set left the owner `pending` for good, and the only way out was SQL.
  - **Consequence.** Disabling a listed admin lasts only until their next sign-in. To lock an admin out for good, remove their email from `ADMIN_EMAILS`: that demotes them at once, and the status an admin sets then sticks.
  - **Tests** cover: a listed `pending` account activated at sign-in, a listed `disabled` account re-activated, an unlisted `pending` account left alone, and an unverified email never promoted.
  - The same amendment reconciles the `Secure` wording: the Decision and invariant 5 now agree.
- ⚠ Unconfirmed: Safari has been reported to drop `Secure` cookies over `http://localhost`. If it does, the OAuth state cookie is lost and the callback fails with a state mismatch. The sign-in runbook ticket checks this in Safari and records the result here. Until then, Safari users set `SESSION_COOKIE_SECURE=false` locally.
- Admin-side deletion of a pending account joins G7 in a later change; M0 keeps self-deletion.
- MCP tools resolve the user from this session (ADR-0010).
- Superseded in part by [ADR-0023](0023-production-deployment-and-release.md), accepted 2026-10-12: "the POC runs locally" no longer holds. Production builds its OAuth redirect URI from `public_base_url` and uses a separate OAuth client from local development.
- Superseded in part by [ADR-0036](0036-knowledge-ingestion-at-scale.md), accepted 2026-11-03: invariants 1–3 on the staging routes under `/api/admin/knowledge/`. There the user comes from an admin token, hashed at rest, expiring within 30 days and re-checked as `active` and in `ADMIN_EMAILS` on every request (invariants 7 and 8 hold); the routes take bearer authentication instead of a session, and CSRF doesn't apply, because a browser never sends that header on its own. Every other route is unchanged.
- Proposed amendment, 2026-12-20 ([ADR-0038](0038-agent-production-read-access.md)): once ADR-0038 is accepted, scoped read-only bearer tokens add a second non-session read path alongside ADR-0036's staging routes, amending invariants 1–2 for those routes only (invariant 3 is unchanged because `GET`, `HEAD`, and `OPTIONS` are already CSRF-exempt). `user_id` comes from the hashed, revocable token expiring within 30 days and re-checked as `active` and in `ADMIN_EMAILS` on every request (invariants 7 and 8 hold). Ops read routes emit no user identifier, and the self-chat export route returns only the token owner's own chats.
