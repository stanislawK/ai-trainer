# PRD 0018 — Consent for onboarding suggestions

| | |
|---|---|
| Product | ai-trainer |
| Version | 1.10 (onboarding consent revision) |
| Status | Draft |
| Date | 2026-12-29 |
| Related | #1014 · Would supersede [PRD 0017](0017-general-nutrition-scope.md) and [PRD 0016](0016-onboarding.md) on approval. Carry forward the approved nutrition scope, unaffected onboarding rules and inherited [PRD 0015](0015-ai-training-companion.md) requirements. See [ADR 0042](../adr/0042-onboarding-consent.md). |

The [owner’s decision on #1012](https://github.com/stanislawK/ai-trainer/issues/1012#issuecomment-8179767732) settles all five rows of PRD 0016. Preserve the empty start, partial review, climbing options, progress and finish actions, and chat starters. This proposal changes how volunteered details reach review.

**Decision pending.** PRD 0017 and [ADR 0028](../adr/0028-athlete-profile-and-ai-onboarding.md) still govern. Keep current behaviour until a human approves the requirements and accepts each affected ADR, including [0041](../adr/0041-onboarding-completion.md) and 0042. Merging grants neither. Block rejected or undecided paths and rescope partial decisions and dependent tickets before implementation.

## Problem

A climber mentions a goal on About you. The app asks for goals again because each question reads only its own fields. If the climber skips Goals, the goal disappears from review. Reading across questions could also bring back a detail the athlete declined to share.

## Goals

- Let athletes volunteer a fact once, see what the app understood and control what survives review.

## Non-goals

- No new profile fields, automatic sport selection, automatic question skipping or changes to chat permissions.

## Personas

- **Ola — climber and lifter.** She shares a goal early, has no firm schedule and wants to keep some details private.

## Product shape and must-have UX

Before Send, explain that the AI can suggest details for other questions from that answer. Show where each suggestion came from and let the athlete correct or remove it. Only confirmation saves profile facts.

### Decision table · 2026-12-29

| Choice | Baseline including #1012 | Proposed outcome |
|---|---|---|
| Send · B33, B34, B45, F20 | Advance immediately. Read fields for this question. | Keep moving. Show relevant drafts as they arrive, even on a later question. Leave uncertain fields open. |
| Skip or Skip remaining · B36, F20 | Skip unanswered questions only. | Keep volunteered drafts visible even when the matching question says Skipped. |
| Refuse or discard · B35, B36 | Review is editable. No rule covers repeated suggestions. | Refuse a topic to exclude its fields. Confirm discard to exclude a specific suggestion. Neither action deletes submitted prose. |
| Retry · B34, B35, F21 | Review catches up on pending and failed reads. | Show failures separately. Preserve manual changes through retries. |
| Reload · F20, F21 | Resume submitted answers. | Offer unsent text separately for the same question when available. |
| Finish · B35, B36, F21 | Only an empty start bypasses review. | Keep review mandatory even if all suggestions were discarded. |

## Primary user flows

1. **Volunteer a goal.** With Climbing selected, send “I want stronger fingers for climbing and lift at the gym, maybe Tuesdays.” on About you. Goals opens immediately. When ready, show “Stronger fingers” once as a climbing draft from About you. Keep Goals open for additions. Leave the tentative day and any ambiguous kind blank. Do not select Gym or assign lifting to a sport when its scope is unclear.
2. **Decline a detail.** Skip Goals to keep that draft, or refuse Goals to exclude the topic. To remove just the goal, confirm discard instead. Skip remaining → Review → Confirm and open chat.

## Functional requirements

### General (G)

- **G1**, **G7** — Keep drafts private to the signed-in athlete and include them in account deletion.

### Backend (B)

- **B33**, **B34**, **B45** — Any sent answer may supply optional profile fields. Keep shared facts separate from sport facts. For overlapping sports, offer concrete selected-sport choices or leave the fact out. Never copy it to both by default. Keep existing unit and date rules and the six editable goal kinds. Leave uncertain picks empty.
- **B35**, **B36** — A refusal applies across questions and sports for the rest of onboarding. A discarded fact stays out even if repeated or reworded elsewhere. Only the athlete can explicitly reopen the scope and enter a replacement. Show the scope before acting. Cancelling discard changes nothing. Keep submitted answers until successful confirmation, including after refusal, read failure or a failed save.

### Frontend (F)

- **F20** — Back allows revision. On reload, offer Restore or Clear for recoverable unsent text in the same tab. Never send it automatically. After Send is acknowledged, resume from saved progress.
- **F21** — Review each distinct draft once. Show conflicting alternatives for the athlete to choose or leave blank. After two failed reads, identify the affected answer and offer manual entry or Retry. Keep edits and intentional blanks. Require fresh review if the draft changes.

## Configuration and contracts

No new settings. ADR 0042 defines recovery and confirmation. Explain when submitted answers are deleted on confirmation. Withhold “temporary use” or expiry promises until enforceable retention rules cover abandoned answers and all copies.

## Acceptance criteria

- [ ] The rich answer advances immediately and yields one editable goal without guessing a day, kind or sport.
- [ ] Skipping keeps drafts. Refused or discarded details stay out across sports, Back, retry and reload.
- [ ] After two failures and a manual edit, neither a retry nor a late response overwrites the edit.
- [ ] Reload distinguishes unsent text from submitted progress and submits nothing.
- [ ] Empty start writes no profile. With an answer, only successful confirmation saves reviewed facts and removes the prose.

## Success metrics

Count repeated requests to retype a volunteered goal and excluded details that return in the acceptance scenarios. Target zero for each.

## Out of scope / later

Set and enforce retention limits separately. This proposal changes no prompts, storage or runtime behaviour.
