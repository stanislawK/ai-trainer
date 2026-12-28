# ADR 0041 — Onboarding completion with or without answers

| | |
|---|---|
| Status | Proposed |
| Date | 2026-12-28 |
| Related | #1012 · [PRD 0016](../prd/0016-onboarding.md) B33–B36, F6, F18–F21 · Would supersede [ADR 0028](0028-athlete-profile-and-ai-onboarding.md) on acceptance, carrying forward all unaffected decisions and invariants. |

## Context

[PRD 0015](../prd/0015-ai-training-companion.md) requires confirmation even when every question was skipped. ADR 0028 already records the athlete’s sport and timezone at selection. Its summary protects model output, but an athlete with no answers has no such output to review.

## Decision

Keep the server as the authority for completion. At the explicit finish action, check the signed-in athlete’s current sports, answers and completion state in the same transaction as the write. Serialize completion with answer changes and reject stale edits after completion.

Check both the unique answer row identity and its revision when applying a background read or validating a summary for confirmation. Compare the full set of reviewed answers with the current set. An athlete switching away and back to a sport can create a new answer at revision 1. Discard a read for the old row and require fresh review of the replacement, even when revisions match.

- **Start without details.** Require a chosen sport and valid timezone. Allow only absent or explicitly skipped rows with no prose, pending reads or draft facts across all sports. Otherwise resume the saved flow or review. Keep the selected sports and corrected timezone, set `users.onboarded_at` and delete skip rows together. Write no profile or goals. Make no model call.
- **Skip remaining.** Mark only unanswered questions skipped. Preserve existing rows and revisions. At summary, wait for pending reads or retry as in ADR 0028. After repeated read failure, leave fields editable and empty. Never treat a failed or empty result as permission to bypass review.
- **Confirm and open chat.** Validate the edited summary against current revisions. A changed answer requires fresh review. In one transaction write only reviewed profile facts and goals, retain the selected sports and validated timezone, mark completion and delete all `onboarding_answers`. On rollback, keep answers and leave onboarding incomplete.

### Invariants

1. Preserve ADR 0028 invariants 1–6. Only review can authorize a model-derived write. Late reads cannot recreate deleted answers.
2. No skip action completes onboarding. Both successful finishes leave zero answer rows and only then admit the athlete to chat.
3. Neither finish grants location consent. [ADR 0027](0027-venues-gym-grading-and-device-location.md) still governs location.

## Alternatives considered

- Keep universal review — retains a redundant confirmation for athletes who supplied no answers.
- Trust an empty form — a stale tab could discard a newer answer.

## Consequences

PRD 0015 and ADR 0028 remain binding until human approval of the revision and acceptance of the affected ADRs. Merge alone grants no authority. Before implementation, rescope any partial decision and keep rejected or undecided branches blocked. Future tests must cover sport changes during a read or review, concurrent edits, retries, rollback, cleanup and isolation across athletes.
