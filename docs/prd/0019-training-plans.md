# PRD 0019 — Beginner-friendly training plans (M4)

| | |
|---|---|
| Product | ai-trainer |
| Version | 1.11 (training plans revision) |
| Status | Approved |
| Date | 2026-12-31 |
| Related | Supersedes [PRD 0018](0018-onboarding-consent.md). Carries forward all unaffected requirements from PRD 0018, PRD 0017 (nutrition scope), PRD 0016 (onboarding), and [PRD 0015](0015-ai-training-companion.md) (including B8–B12, B33–B36, F4, G1–G17). See [ADR 0043](../adr/0043-training-plans.md). |

**Approved 2026-12-31 (owner, at the `/apply-ticket 1077` blocker gate).** The owner approved PRD 0019 and accepted [ADR 0043](../adr/0043-training-plans.md). All unaffected requirements from PRD 0018 and the revisions it carries forward stay in force.

## Problem

Amateur athletes — especially total beginners — struggle to turn a goal into concrete weekly workouts across climbing, gym, and cycling. Existing plans are often either vague summaries ("45 min full-body") that a beginner cannot execute without external research, or jargon-heavy schedules that break the moment a session is missed. Athletes also need one cross-sport view of their week so a heavy gym session does not undermine the next day's climb.

## Goals

- Let any athlete — including a complete beginner — create, understand, follow, log, and adapt a realistic training plan across climbing, gym, and cycling.
- Keep plan creation optional everywhere: never block onboarding, logging, or chat.
- Ground training advice in cited scientific sources while keeping everyday copy plain, concise, and honest about what science supports versus what is tailored or uncertain.
- Keep AI spend predictable and bounded, with graceful recovery when limits are hit.

## Non-goals

- Automatic fuzzy matching of free-text chat logs or imported rides to planned sessions (manual linking is in scope; automatic matching waits for a later revision).
- Pushing structured cycling workouts to Intervals.icu / Auuki (stays in M4c, B53).
- Paid coaching, team plans, or medical rehabilitation plans (G3 stays strict).

## Personas

- **Marek — total beginner.** Wants to start going to the gym twice a week to feel fitter and less intimidated. Has no deadline, doesn't know gym jargon, and needs clear step-by-step instructions.
- **Kasia — cross-training climber.** Climbs twice a week, lifts once, rides on weekends. Needs one combined weekly view that avoids stacking heavy pulling days back to back.

## Product shape and must-have UX

- **Overarching bar:** A complete beginner can create a suitable plan, understand why it was chosen, complete and log their first workout, recover from a missed session, and continue into the next week without external knowledge or re-entering details the app already knows.
- **Three independent quality bars:** (1) scientific accuracy with claim-matched citations, (2) beginner comprehension, and (3) practical actionability. Passing one never compensates for failing another.
- **Four optional entry points:**
  1. **After onboarding (optional):** a dismissible starter-plan card in the first chat after confirmed onboarding (preserving PRD 0016/0018's 2-action empty start and *"Confirm and open chat"*).
  2. **Chat:** asking naturally (`request_plan`).
  3. **Plans page (`/plans`):** direct `[Create a training plan]` button in the empty state.
  4. **Settings:** a **Training plans** section to start, pause, resume, create a new plan, or archive a plan per sport.
- **Plain, beginner-first language everywhere:** Use everyday labels (*What's coming next*, *Change my plan*, *Create a new plan*, *Workouts completed*, *Use this plan*). Avoid unexplained jargon (`mesocycle`, `periodisation`, `RPE`, `FTP`, `TSS`, `VO2max`, `deload`); explain any necessary term on first use.
- **Supportive progress:** Never show red missed-session badges, broken streaks, or guilt-tripping copy (G2).
- **Three levels of explanation:**
  1. *What to do* (always visible): concrete, executable steps.
  2. *Why this helps* (short line on the plan/session): tied to the athlete's goal and recent training.
  3. *The science & sources* (on demand): evidence, citations, and explicit separation of what science supports, what was tailored to the athlete's schedule, and where evidence is insufficient or contradictory.

### Concrete beginner reference example (illustrative UX copy)

> **Your first 8 weeks at the gym** · Monday & Thursday · ~45 min each
> **Goal:** Feel comfortable using gym equipment and build a regular habit.
> **What's coming next:** Weeks 1–2 Learn the movements · Weeks 3–5 Build steady strength · Weeks 6–8 Build on your progress and review.
> **Monday · Getting familiar with the gym (45 min)**
> 1. **Leg press** (*View picture · How to use*) — Do 10 repetitions, rest 90 seconds, repeat twice more (3 sets total). *How heavy?* Pick a weight that feels steady where you could still do 2–3 more reps. *Why?* Builds leg strength while the machine supports your back.

## Primary user flows

1. **Create with minimal input** — Athlete taps `[Create a training plan]` (from `/plans`, Settings, first-chat card, or asks in chat) → app reuses confirmed profile/history and asks only missing material inputs via concrete choice cards (ADR-0015) → shows concise draft preview (schedule + Week 1 + editable assumptions + explicit replacement notice if replacing an active plan) → `[Use this plan]` saves it.
2. **Follow and log today's workout** — Open `/plans` → see **Today** first (or a purposeful Rest day card) → open workout steps → tap `[Log what I did]` → pick *As planned* (prefills a confirmable session draft) + optional 1-tap difficulty feedback (*Too easy / Just right / Too hard*). Or manually link an already-logged same-sport session to that planned workout.
3. **Ask and adjust together** — Ask in chat (*"Why is Thursday rest?"*, *"I missed Tuesday"*, *"Only 30 min today"*) or tap a quick shortcut on `/plans` (`Move day`, `Skip`, `Less time`, `Swap exercise`, `Make easier`) → review exact changes on a confirmable draft → `[Use this plan]` saves a new version while keeping prior versions (B11).
4. **Continue week to week** — When a week ends, next week's sessions are already visible without another AI call. Completed workouts and optional difficulty feedback inform proposed adjustments (always confirmed before applying).

## Functional requirements

### Backend (B)

- **B9 (refined)** — Goals may be qualitative or numerical, with an optional target date. A whole plan spans 4–12 weeks in named, beginner-friendly stages.
- **B10 (refined)** — Executable workouts per discipline:
  - *Gym:* warm-up, ordered exercises (reusing ADR-0031 catalogue, pictures, beginner how-tos), sets/reps in plain words, starting-weight guidance, rest, alternatives.
  - *Climbing:* warm-up, what to climb, difficulty guidance, attempts/duration, rest, stop cue.
  - *Cycling:* warm-up, riding sections with duration, effort feel cues, recovery, cool-down (structured enough for future M4c push).
- **B11 (refined)** — Full plan lifecycle: `draft`, `active`, `paused`, `archived`. Supports `pause`, `resume`, `adjust` (new version keeping prior versions), `replace` (explicitly naming what is replaced, preserving past logs), and `archive`. Stale drafts never overwrite newer confirmed plans.
- **B12 (refined)** — Cross-sport scheduling considers all active plans and offers concrete one-tap conflict resolutions (e.g. moving a conflicting session), not only warnings.
- **B57** — Minimal-input plan creation: reuse confirmed profile, goals, limits, and history; ask only missing material inputs via choice cards (ADR-0015). Known injuries/limits are explicit constraints; missing safety details never silently become an assumption of "no limitations."
- **B58** — Evidence honesty: citations (B8) must support the actual training claim made. Separate scientific evidence from individual scheduling choices. When evidence is insufficient or contradictory across sources, state that plainly instead of fabricating certainty.
- **B59** — Planned-to-logged relationship & difficulty feedback: a confirmed log may link to a `plan_session` via prefilled *"Log as planned"* or manual linking of an existing same-sport session (no automatic fuzzy matching). Optional 1-tap difficulty feedback (*Too easy / Just right / Too hard*) is stored with the athlete's data (G1, G7) and informs *proposed* weekly adjustments, which always require explicit confirmation.
- **B60** — Spend protection & graceful cap recovery: plan generation/adjustment enforces a configurable daily USD cap alongside ADR-0029's per-user call cap. On daily cap, HTTP 402, or outage, preserve user inputs/drafts and keep viewing plans, logging, and deterministic schedule moves working.

### Frontend (F)

- **F4 (refined)** — `/plans` page in the main navigation (phone dock + desktop sidebar): **Today** hero (workout or intentional Rest day), combined **This week** across all sports with `[All sports] [Climbing] [Gym] [Cycling]` filter, **Your goal & what's coming next**, empty-state creation button, and supportive progress copy.
- **F27** — Workout detail & quick actions: 3-level progressive disclosure (*What to do* / *Why* / *Science & sources*), `[Log what I did]` (*As planned* prefill + optional difficulty feedback), `[Link a logged session]`, and quick adjustment shortcuts (`Less time`, `Move day`, `Skip`, `Swap exercise`, `Make easier`).
- **F28** — Concise plan preview confirmation card: schedule summary, Week 1 overview, `[See full plan]`, editable assumptions, replacement warning when applicable, and `[Use this plan]` / `[Discard]`.
- **F29** — Entry points in Settings (**Training plans** card to create/pause/resume/replace/archive per sport) and a dismissible starter-plan card in first chat after confirmed onboarding.

## Configuration and contracts

- `plan_generation_daily_cap_usd` (Decimal, default `0.50`, provisional until measured).
- `plan_generation_daily_user_limit` (int, per-user daily cap).
- Smoke evals require `--max-usd` (provisional `0.15` per run) and distinguish `real_inbox` vs `synthetic_fallback` knowledge results.

## Acceptance criteria

- [ ] A beginner with an empty, partial, or complete profile creates an executable plan for climbing, gym, or cycling without re-entering known facts.
- [ ] Every session passes the beginner comprehension rubric (actionable, complete, explained vocabulary, clear effort, purpose, progression, claim-matched citations, adaptability).
- [ ] Insufficient or contradictory evidence is disclosed plainly, and personal scheduling choices are distinguished from scientific claims.
- [ ] Completing a workout via *As planned* prefills a confirmable draft with optional difficulty feedback; an existing same-sport log can be manually linked.
- [ ] Missed sessions, quick shortcuts, and chat adjustments produce confirmable diff previews, keep prior versions, and never break week-to-week continuation (viewing Week 2+ costs $0).
- [ ] Hitting the daily cap or HTTP 402 preserves user inputs and keeps viewing, logging, and deterministic schedule moves working.

## Success metrics

- Beginner comprehension acceptance pass rate (human rubric).
- Workouts completed per week (planned sessions linked to confirmed logs).
- Share of plans created without hitting an error or abandoning mid-flow.
- Median OpenRouter USD cost per generated plan and per adjustment.

## Out of scope / later

- Automatic fuzzy matching of free-text chat logs or imported rides to planned sessions.
- M4c pushing cycling workouts to Intervals.icu / Auuki (B53).
- Automated production knowledge search endpoint for eval fixture refresh.
