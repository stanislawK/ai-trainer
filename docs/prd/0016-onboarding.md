# PRD 0016 — From sport to first chat

| | |
|---|---|
| Product | ai-trainer |
| Version | 1.9 (onboarding revision) |
| Status | Draft |
| Date | 2026-12-28 |
| Related | #1012 · Would supersede [PRD 0015](0015-ai-training-companion.md) on approval. See [ADR 0028](../adr/0028-athlete-profile-and-ai-onboarding.md) and proposed [ADR 0041](../adr/0041-onboarding-completion.md). |

**Decision pending.** PRD 0015 and ADR 0028 still govern. A merge alone changes nothing. Dependent work requires explicit human approval of the requirements and human acceptance of each affected ADR. Keep rejected and undecided paths blocked. For partial approval, rescope the proposal and dependent tickets to the agreed paths before proceeding. Carry forward all unaffected requirements by reference.

## Problem

An athlete who wants to log a Gym session takes seven actions to reach chat even when they skip every question. The empty summary gives them little to review beyond the timezone. An athlete who has already answered a question needs a way to stop answering without losing control of what gets saved.

## Goals

- Reach a useful chat in two actions with a valid default timezone.
- Give athletes the final say over every fact read from their answers.

## Non-goals

- No new planning capability, extraction rules, gym management or design changes in this ticket.

## Personas

- **Ola — gym-focused climber.** Between shifts she wants to log a set immediately. If she has time to share a goal, she wants to check what the app understood.

## Product shape and must-have UX

### Decision table · 2026-12-28

The baseline is PRD 0015, especially flow 1, the all-skipped acceptance criterion and the M1o delivery note. Current controls are linked below. Each row proposes a change for review.

| Decision and IDs | Current rule or control | Proposal | Why and trade-off |
|---|---|---|---|
| 1. Empty start · B35, B36, F6, F21 | Even after skipping everything, correct the browser timezone on the summary and confirm. | **Gym → Start without details → Gym chat**. Show the editable timezone at entry and make correction available from chat. After the last Skip with no answers, offer the same explicit finish without an empty summary. | Saves five actions at entry. The timezone must stay visible outside review. |
| 2. Partial answers · B33–B36, F20, F21 | Skip advances one card. The summary shows every group in full. | **Skip remaining** skips only unanswered questions. Send all volunteered drafts to editable review. Collapse empty groups with an edit control and retain **Skipped** labels. | Fewer taps, but even a single submitted answer requires review. |
| 3. Climbing · F18, F19 | After climbing questions and before another sport, offer My gyms and the location check as their milestones ship. | Keep optional F18 (#972), then offer F19 once in that slot. Start without details bypasses both. Both remain available in Settings. Bypass grants no permission. | Climbers can log first and set up later. Automatic matching still needs opt-in. |
| 4. Progress and finish · F6, F20, F21 | Progress counts the pick. Another sport leads the next screen. “Looks right, build my plan” opens chat. | Count questions by sport, e.g. **Gym · 2 of 4**. Keep Back. Make **Review** primary with answers and **Add another sport** secondary. **Confirm and open chat** ends review. | Shows what remains and promises only the destination. A further sport starts its own count. |
| 5. Starters · F1, F13 | The #85 row includes “How was my week?” even on a first visit. | Show 3–4 chips in empty chat. Lead with sport logging, use confirmed context, require relevant history for lookbacks and use generic logging as the fallback. A tap fills the composer and never sends. | Athletes can start immediately. Some questions must wait for enough data. |

Current controls include the [sport choice](../../src/ai_trainer/web/templates/partials/onboarding/more.html), [confirmation](../../src/ai_trainer/web/templates/partials/onboarding/summary_form.html) and [starters](../../src/ai_trainer/web/templates/partials/chat/starter_chips.html).

## Primary user flows

1. **Log now.** An active athlete picks Gym and chooses **Start without details**. Chat opens with Gym selected and the composer empty.
2. **Share a goal.** Answer Goals → Skip remaining → Review → edit the goal → Confirm and open chat. Skipping never confirms anything.
3. **Add climbing.** Choose **Add another sport** after Gym → Climbing → three questions → optional My gyms → optional location check → review both sports together.

## Functional requirements

### General (G)

- **G1**, **G7** — Keep isolation and account deletion unchanged. Use only the signed-in athlete’s own records.

### Backend (B)

- **B33**, **B34** — Every field remains optional. Keep the existing fields for each question. Review every fact read within that scope, including editable goal kinds (B45). Never guess missing details.
- **B35**, **B36** — Only the first sport is required. With no answers, keep the selected sports and timezone alone as onboarding details. Resume existing answers on return. Even if a read yields no fields, wait for or retry outstanding reads at review, then require confirmation. Save only reviewed values and delete raw answers together on success. A failed save keeps the answers for retry.

### Frontend (F)

- **F6** — Show the browser timezone alongside the sport choice, using UTC if unavailable. Allow correction there, on review and through **Edit timezone** from chat without repeating onboarding.
- **F20** — Count About you once, then goals, level and schedule. Each additional sport starts at 1 of 3. Back allows revision. After the final question or Skip remaining, show the finish actions after any climbing options. With no answers, **Start without details** replaces **Review**. Offer another sport only if one remains.
- **F18**, **F19** — On the question path, even after Skip remaining, keep the climbing options before the finish actions. Each is independently skippable. Only an explicit yes to location can trigger the device prompt. Skipping or bypassing neither reads position nor changes consent. Later use Settings → My gyms or the location switch when available.
- **F21** — Keep the loading state and separate About you and sport groups. Show populated fields immediately when review is ready. Expand an empty group to see editable “Not mentioned” fields. Mark skipped steps even in collapsed groups. A failed read is distinct from a skip.
- **F1**, **F13** — Show starters only while chat and composer are empty. Hide them while typing and after the first message. Keep typing suggestions unchanged. Select distinct supported starters in this order.
  1. Lead with a log for the selected sport, such as “Log a gym session” or “Log a ride”.
  2. Prefer a relevant logging option when confirmed context supports it. For example, a confirmed Gym strength goal can promote “Log a set”. Never quote profile values, infer a completed workout or use unconfirmed answers.
  3. Include a retrospective only if chat supports it and this athlete has saved sessions for that sport and period. Other sports’ history cannot qualify it.
  4. Fill remaining places with generic logging prompts such as “Log today's session”, “Log yesterday's session” and “Log a past session”. Keep the sport log when only profile or history is missing. Use generic chips alone if the sport is unknown.

## Configuration and contracts

No new settings. [ADR 0041](../adr/0041-onboarding-completion.md) specifies how completion protects answers.

## Acceptance criteria

- [ ] Gym reaches chat in two actions. An athlete can correct the zone before or after entering chat.
- [ ] Skipping each question individually leaves an explicit finish with no empty summary or profile facts.
- [ ] A single answer followed by Skip remaining stays editable through retry. Confirmation removes the prose.
- [ ] Bypassing climbing setup causes no permission prompt. On the question path, both optional offers precede another sport.
- [ ] A second sport gets three questions and its own review group. Confirmation opens chat without promising a plan.
- [ ] Fresh Gym shows logging without a lookback. A returning athlete with relevant history can see a supported lookback. Populated chat shows no starters.

## Success metrics

Compare actions to reach chat from sport selection against seven today. Count direct completions separately from summary confirmations so the existing review metric remains interpretable.

## Out of scope / later

Gym management stays with #972. Cross-topic extraction stays with the later extraction ticket (T4).
