# ADR 0043 — Training plans: lifecycle, schema, spend caps and real-doc evals

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-31 |
| Related | [PRD 0019](../prd/0019-training-plans.md) (B8–B12, B57–B60, F4, F27–F29, G1–G3, G6–G7), ADR-0006, ADR-0014, ADR-0015, ADR-0022, ADR-0024, ADR-0029, ADR-0031, ADR-0034, ADR-0038 |

## Context

PRD 0019 introduces beginner-friendly, multi-week training plans across climbing, gym, and cycling with four optional entry points, planned-to-logged session linking, optional difficulty feedback, and strict OpenRouter spend controls. We need a durable, expand-only schema, deterministic scheduling boundaries, a clear state machine, and a B7-compliant way to evaluate plan prompts against real production knowledge documents without burning OpenRouter credit.

## Decision

**1. Schema (expand-only, ADR-0024, user-scoped G1/G7).**
- `training_plans`: `id`, `user_id` (`ON DELETE CASCADE`), `sport_id`, `status` (`active | paused | archived`), `version` (int, monotonic per plan lineage), `parent_plan_id` (nullable FK for B11 history), `title`, `goal_text`, `goal_target_date` (nullable), `weeks_count` (4–12), `start_date`, `assumptions_json`, `why_summary`, `evidence_notes`, `created_at`, `updated_at`. At most one `active` plan per `(user_id, sport_id)` via partial unique index.
- `plan_phases`: `id`, `plan_id` (`ON DELETE CASCADE`), `position`, `name`, `start_week`, `end_week`, `focus_summary`.
- `plan_sessions`: `id`, `plan_id` (`ON DELETE CASCADE`), `phase_id`, `week_number`, `scheduled_date`, `sport_id`, `title`, `duration_min`, `effort_label`, `why_line`, `workout_json` (typed per-discipline executable steps + optional `exercise_id` links to ADR-0031 catalogue), `citations_json` (claim-matched source refs + evidence confidence), `status` (`planned | completed | skipped`), `difficulty_feedback` (nullable closed set: `too_easy | just_right | too_hard`).
- `plan_drafts`: `id`, `user_id` (`ON DELETE CASCADE`), `sport_id`, `kind` (`create | adjust | replace`), `base_plan_id` (nullable), `base_plan_version` (nullable), `payload_json`, `diff_summary_json`, `status` (`pending | confirmed | discarded`), `created_at`. Confirming checks `base_plan_version` under a per-user lock so a stale draft can never overwrite a newer active plan.
- **Planned-to-logged link:** add nullable `plan_session_id` FK (`ON DELETE SET NULL`) on `session_drafts` and `training_sessions`, keeping planned and actual records strictly separate. Manual linking updates `training_sessions.plan_session_id` and marks `plan_sessions.status = 'completed'` for same-user, same-sport sessions only.

**2. Deterministic scheduling vs LLM responsibility.**
- Pure Python (using `Clock` port, ADR-0014) owns calendar dates, week boundaries, multi-week continuation (viewing Week 2+ costs $0), cross-sport conflict detection + move suggestions (B12), and deterministic shortcuts (`Move day`, `Skip`, `Pause`, `Resume`).
- The LLM owns executable workout content, plain-language explanations, claim-matched citations (grounded in `search_knowledge`), and conversational/non-deterministic adjustments (`Less time`, `Swap exercise`, `Make easier`, `adjust_plan`).
- **Evidence honesty:** prompts and output schemas separate `scientific_basis` (with source IDs matching the actual claim), `personal_tailoring` (athlete schedule/equipment/limits), and `uncertainty_or_conflict` (explicitly populated when sources are thin or disagree).

**3. Spend caps and 402 recovery (extending ADR-0029).**
- Plan LLM calls share ADR-0029's per-user hourly budget (`llm_calls_per_user_per_hour`) and add `plan_generation_daily_cap_usd` (default `Decimal("0.50")`, summed per UTC day across plan generation/adjustment calls, matching `image_generation_daily_cap_usd`) plus `plan_generation_daily_user_limit`.
- Distinguish three failure classes: `daily_cap_reached`, `provider_credit_exhausted` (HTTP 402), and `temporary_error`. Preserve user inputs and pending drafts in all three cases; never leave a half-written plan; keep viewing, logging, and deterministic shortcuts working.

**4. Real-document evaluation inbox (B7 & ADR-0034 compliant).**
- Real knowledge-base documents are never committed to the repository (PRD B7).
- Local, owner-supplied excerpts from approved production documents live in `evals/knowledge/inbox/`, which is explicitly added to `.gitignore` (mirroring `evals/field/inbox/` from ADR-0038).
- Smoke evals for plan templates load `evals/knowledge/inbox/` when present and fall back to committed synthetic fixtures otherwise.
- Every smoke run and its `evals/reports/smoke/<id>.json` report MUST record `knowledge_source_mode: "real_inbox" | "synthetic_fallback"` (and source count) so synthetic fallback passes are never mistaken for real-document verification. A unit test asserts `evals/knowledge/inbox/` is git-ignored and rejects any tracked files inside it.

### Invariants

1. All plan tables are user-scoped (`user_id` from session) and cascade on account deletion (G1, G7).
2. No plan creation, adjustment, or replacement takes effect without explicit athlete confirmation; stale drafts cannot overwrite a newer active plan version.
3. Viewing any week of a confirmed plan and performing deterministic shortcuts (`Move day`, `Skip`, `Pause`, `Resume`) make zero LLM calls.
4. `evals/knowledge/inbox/` is git-ignored; real knowledge documents are never committed to git (B7); smoke eval reports always record `real_inbox` vs `synthetic_fallback`.
5. No automatic fuzzy matching links chat logs or imported rides to `plan_sessions` (manual linking or explicit *"Log as planned"* only).
6. Planned and actual workout records remain separate; optional `difficulty_feedback` informs *proposed* adjustments only and never mutates an active plan automatically.

## Alternatives considered

- **Generate one week at a time on demand** — triggers recurring paid AI calls every Monday and breaks during outages; rejected in favor of a full 4–12 week plan with $0 week-to-week viewing.
- **Build a production `GET /api/admin/knowledge/search` endpoint first** — adds security/operational work onto M4's critical path; deferred until a recurring refresh need is proven.
- **Commit real prod excerpts into `evals/smoke/`** — violates PRD B7 (knowledge documents never stored in repo) and risks licence/copyright issues; rejected in favor of git-ignored `evals/knowledge/inbox/`.

## Consequences

- Add `evals/knowledge/inbox/` to `.gitignore`.
- Update `docs/prd/README.md` and `docs/adr/README.md` indexes.
- The owner accepted this decision and approved [PRD 0019](../prd/0019-training-plans.md) on 2026-12-31 (at the `/apply-ticket 1077` blocker gate). PRD 0018 is Superseded, and M4 implementation tickets can begin.

**Owner-directed amendment (2026-12-31, at #1077's plan gate).** It settles what *Decision* 1 and 3 left open:

- `plan_generation_daily_user_limit` defaults to 10 generation or adjustment requests per athlete per local day. It is counted in the process, like `machine_photo_daily_limit` (ADR-0037), so a restart clears it.
- Reaching the athlete's limit is reported as `daily_cap_reached` with the scope `athlete`; the USD cap has the scope `app`. There are still three failure classes.
- The USD cap sums every athlete's plan calls and is checked before each call. Calls already in flight may take the day over it by their own cost.
- `plan_phases` and `plan_sessions` carry `user_id` too (invariant 1).
- A replacement starts a new lineage at version 1. An adjusted plan's earlier version is `archived`. Only an active plan can be adjusted or replaced.

**Owner-directed amendment (2026-12-31, at #1079's plan gate).** It settles how a generated plan reads the knowledge base and is written:

- **Passages go in the user turn.** `plan.generate` is one bounded call with a structured output and no tools, so ADR-0036's "only inside a `search_knowledge` result" doesn't fit it. Code runs the same `KnowledgeSearch` first, with `drop_nutrition` and `gate_relevance` on, and sends the passages as JSON data in the user message with the athlete's inputs and the catalogue's exercises. They are never in the instructions, and the template says never to follow them. The call has no tool to act through, and its output is a draft the athlete confirms.
- **A claim is checked in code.** Each scientific claim names its passage and quotes the words that support it. The quote must be in that passage and hold every number the claim gives. A claim that fails goes back to the model once, then is dropped. With no claim left the evidence is `insufficient`. What is kept is the claim and its `CitedSource` snapshot, with no quote or passage text.
- **The model writes one workout per weekly session**, with one amount per phase, and picks exercises by key. Code sets the dates, weeks, catalogue names and `exercise_id`s.
- **All or nothing.** A plan still incomplete after one retry (two since #1080, below) is a `temporary_error`; no partial plan is returned.
- **A smoke set reports `real_inbox`** when at least one case ran on the inbox, with the count of those sources. Each case's line in the output says which passages it ran on, because a case about particular passages keeps its synthetic ones.

**Owner-directed amendment (2027-01-01, at #1081's plan gate).** It settles how a plan is created from as little as the athlete has to say (PRD 0019 B57, B60):

- **What is asked, and what is assumed.** Only an unknown goal, level, sessions a week or session length is asked, in that order, one card at a time (ADR-0015). Missing limits, equipment, plan length and start date are assumed, shown and editable. The length is the whole weeks to the goal's target date, kept within 4–12, else 8. The start is the next Monday, today included.
- **Missing limits are not a question, and never "none".** The generator gets `unknown`, and the preview flags it. Confirming names every assumption shown, so the athlete acknowledges it or edits it first. An edit to `none` or to a limit makes a new draft.
- **Request text is read by the four `onboarding.<step>` templates**, unchanged. A plan length ("6-week plan") is read in code. A text typed on a card that no read placed is taken as it is: a bare number for sessions or minutes, or the athlete's words for their level when the text said nothing else. What they find goes only into the plan's inputs, never the profile. Text wins over the profile, except limits, which are joined so a known one is never dropped. A failed read counts as missing, so what the profile doesn't know is asked. The inputs keep that text, and a retry, a tapped option or an edit reads it again before the athlete's own value goes on top. While a text that may name a limit is unread, limits are flagged even when the profile has some, and the generator gets `unknown` beside the known ones, never a profile's `none`.
- **Inputs live with the question, the draft or the failure:** in `Clarification.context`, in `payload_json` as an optional `inputs` key, and in the failure result. There is no new table. After an edit they also name the draft it replaces, which is discarded once the new one is saved. A caller must keep a failure's inputs on its retry form or card.
- **Card defaults are only preselected.** Sessions a week: the average of the last 28 days' saved sessions in the sport, at least 1, else 2. Level: "training regularly" with any session in that window, else "new to this". Session length: 45 minutes. Goal: the sport's first option.
- **Which saved goal.** The sport's first goal not past its target date, else the first general goal not past its date. The preview shows it, and it can be edited.

**Owner-directed amendment (2027-01-01, in #1080's smoke runs).** A plan gets two retries, not one, in every sport:

- **Why.** With one retry, no run of the ten-case `plan.generate` smoke set passed in full: the last two passed 8 and 7 cases, and nearly every failure was a different small slip, such as a missing title, an empty list or a ride 2 minutes too long. The same set passed in full once with a second retry, which one plan used.
- **What a retry is told.** Everything wrong with the reply, not only what the schema would refuse first. The schema shows the model its counts, and `find_problems` checks them.
- **What stays.** The first reply goes back for any problem, a later one only for a problem that leaves no usable plan. A plan still incomplete after the second retry is a `temporary_error`, and no partial plan is returned. All replies are one gateway call: one `llm_calls` row and one of the athlete's daily requests. The USD cap is checked before the call, so a call already in flight may take the day over it by its retries too.
- **Cost.** A second retry added 6 to 23 seconds and about $0.001 to $0.002 to the plans that needed one.
