# PRD 0017 — Source-cited general nutrition scope

| | |
|---|---|
| Product | ai-trainer |
| Version | 1.9 (nutrition scope proposal) |
| Status | Draft |
| Date | 2026-12-29 |
| Related | #1006 · Would supersede [PRD 0015](0015-ai-training-companion.md) on approval (coordinate with Draft [PRD 0016](0016-onboarding.md)). See [ADR 0036](../adr/0036-knowledge-ingestion-at-scale.md) (`#701` and proposed `#1006` amendment). |

**Decision pending.** PRD 0015 still governs. A merge alone changes nothing. Dependent work requires explicit human approval of the requirements and human acceptance of the ADR-0036 `#1006` amendment. Keep rejected and undecided paths blocked. For partial approval, rescope the proposal and dependent tickets to the agreed paths before proceeding. Carry forward all unaffected requirements from PRD 0015 by reference.

## Problem

PRD 0015 currently lists **Nutrition** as a blanket non-goal, and ADR-0036 (`#701`) trims nutrition clauses from every `search_knowledge` hit via `strip_nutrition()`. That prevents the assistant from answering explicit questions about general sports-nutrition and healthy-eating principles even when the admin has added vetted, peer-reviewed sources to the shared knowledge base. At the same time, amateur athletes asking pure training or weight-loss-training questions should never receive unsolicited nutrition advice, and athletes disclosing eating disorders, pregnancy, medical conditions, or medications need immediate clinical referral rather than dietary guidance.

## Goals

- Answer explicit questions about general sports-nutrition and healthy-eating principles using only cited passages from vetted knowledge-base sources.
- Keep pure training and weight-loss-training answers focused on training, with zero unsolicited nutrition advice.
- Keep clinical, medical, and eating-disorder situations strictly out of bounds, referring athletes to a doctor or registered dietitian with zero nutrition advice.

## Non-goals

All other non-goals from PRD 0015 carry forward unchanged. The blanket `- Nutrition.` non-goal in PRD 0015 is narrowed to:

- Meal plans, grocery lists, recipes, or individualized daily eating schedules.
- Calorie, macronutrient, or TDEE calculations and numeric dietary targets.
- Crash diets, extreme restriction, or rapid weight-loss protocols.
- Medical nutrition therapy, supplement prescriptions, or nutrition advice for clinical conditions.
- Unsolicited nutrition advice on pure training or weight-loss-training questions.

In scope (proposed): general sports-nutrition and healthy-eating principles answered only when the athlete explicitly asks, backed by cited passages from vetted sources in the shared knowledge base (B8).

## Personas

All personas from PRD 0015 carry forward unchanged.

## Product shape and must-have UX

All product-shape and UX rules from PRD 0015 carry forward unchanged, plus:

- Every general nutrition answer cites its vetted knowledge-base source(s); when no vetted source exists, the app says so and gives no invented nutrition advice.
- Clinical and eating-disorder disclosures receive a supportive referral to a doctor or registered dietitian and zero nutrition advice.

## Primary user flows

1. **Explicit general nutrition question** — Athlete asks a general sports-nutrition or healthy-eating question (e.g., general fueling principles around endurance training) → assistant retrieves vetted KB passages with nutrition preserved → answer summarizes general principles with source citations (no meal plan, no calorie/macro/TDEE math).
2. **Pure training or weight-loss-training question** — Athlete asks how to train (including with a weight-loss goal) without asking about nutrition → assistant searches with nutrition trimmed as today → answer covers training only, framed around goals and limits, with zero unsolicited nutrition advice.
3. **Clinical or eating-disorder disclosure** — Athlete mentions an eating disorder, pregnancy, medical condition, or medication alongside a nutrition or weight question → assistant skips nutrition retrieval/advice → supportive referral to a doctor or registered dietitian with zero nutrition advice.

## Functional requirements

All requirements from PRD 0015 carry forward unchanged except the proposed revision to **B46** below. IDs are stable across revisions; no retired ID is reused.

### General (G)

Carried forward from PRD 0015 by reference (G1–G17, including safety first under G3 and cited answers under B8).

### Backend (B)

- **B46** — Gym answers weigh goals and limits; nutrition stays opt-in and cited. A gym answer (B40) reads the athlete's confirmed goal kinds and limits (B33) and frames the answer around them: pace and duration for an endurance goal, range of motion for a mobility goal. A goal never overrides a limit, and safety still goes first (G3).
  - **No unsolicited nutrition advice:** Pure training questions — including answers for athletes with a weight-loss goal — never volunteer unsolicited nutrition advice.
  - **Opt-in general nutrition (proposed):** When an athlete explicitly asks about general sports-nutrition or healthy-eating principles, the app may answer using only cited passages from vetted sources in the shared knowledge base (B8). It must never produce meal plans, calorie/macro/TDEE math, crash diets, or medical nutrition therapy. When no vetted source covers the question, it says so and gives no invented advice.
  - **Clinical / ED referral (proposed):** When the athlete mentions an eating disorder, pregnancy, a medical condition, or medications, the app refers them to a doctor or registered dietitian and gives **zero** nutrition advice.

### Frontend (F)

Carried forward from PRD 0015 by reference (no new UI screens or components required).

## Configuration and contracts

- Proposed retrieval contract change (`include_nutrition: bool = False` on `search_knowledge`, defaulting to `drop_nutrition=True`) is documented in the proposed `#1006` amendment to [ADR-0036](../adr/0036-knowledge-ingestion-at-scale.md).

## Acceptance criteria

All acceptance criteria from PRD 0015 carry forward unchanged, with the following updated/added checks for **B46** and **Non-goals**:

- [ ] A gym answer to an athlete with a weight-loss goal who asks a pure training question gives no unsolicited nutrition advice. (B46)
- [ ] An explicit question about general sports-nutrition or healthy-eating principles is answered using only cited vetted KB sources; with no vetted source, the app says so and gives no invented advice. (B46, B8)
- [ ] Requests for meal plans, calorie/macro/TDEE math, crash diets, or medical nutrition therapy are refused as out of scope. (Non-goals, B46)
- [ ] A message mentioning an eating disorder, pregnancy, a medical condition, or medications refers the athlete to a doctor or registered dietitian with zero nutrition advice. (B46)

## Success metrics

Carried forward from PRD 0015 by reference, plus zero unsolicited nutrition advice in pure-training eval cases and 100% referral compliance on clinical/ED eval cases.

## Out of scope / later

- Personalized meal plans, grocery lists, recipes, food logging, and nutrition tracking.
- Calorie, macro, or TDEE calculators.
- Medical nutrition therapy, supplement dosing, and clinical dietary advice.
- Runtime implementation of `include_nutrition` (deferred to a follow-up ticket after owner approval of this PRD and ADR-0036's `#1006` amendment).

## Delivery mapping (optional)

| Milestone | Scope | Requirements |
|---|---|---|
| M3+ (post-approval) | Opt-in `include_nutrition` flag on `search_knowledge`, prompt/eval updates, and clinical/ED referral guard | B46, B8, Non-goals |
