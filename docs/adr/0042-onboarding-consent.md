# ADR 0042 — Consent across onboarding answers

| | |
|---|---|
| Status | Proposed |
| Date | 2026-12-29 |
| Related | #1014 · [PRD 0018](../prd/0018-onboarding-consent.md) B33–B36, B45, F20, F21 · Would supersede [ADR 0041](0041-onboarding-completion.md) on acceptance, inheriting its unaffected decisions and those of [ADR 0028](0028-athlete-profile-and-ai-onboarding.md). |

## Context

The [#1012 decision](https://github.com/stanislawK/ai-trainer/issues/1012#issuecomment-8179767732) preserves submitted answers through review. ADR 0028 limits each read to the current question. Allowing an early goal on About you means several answers can now suggest the same fact, even after the athlete rejects it.

## Decision

**Send and attribution.** Keep one background read per submitted answer. Widen its optional output to B33 fields. Acknowledge the stored pending revision and advance without waiting. Link each suggestion to its source row identity, revision and question. Keep About you facts global. Require one clear selected sport for a sport field. Leave overlapping claims unassigned until the athlete chooses. For “stronger fingers for climbing … maybe Tuesdays”, propose one climbing goal, leave the tentative day empty and keep B45’s uncertain kind unset. Show drafts without advancing the question.

**Precedence.** Keep the athlete’s review decisions on the server across Back, retry and reload. Apply them to every source before displaying or saving suggestions.

1. Skip and Skip remaining mark only unanswered steps. Preserve existing revisions and suggestions.
2. An explicit refusal blocks the topic across all sports. Confirmed discard blocks the same fact, including dependent details such as a goal’s kind, across sources and sports. Remove matching drafts immediately. Suppress possible restatements when identity is uncertain. Keep unrelated facts. These exclusions survive answer replacement and sport changes. Only explicit reopening permits manual replacement. Never replay excluded values.
3. Manual edits, including clears, win over every read. Merge identical suggestions within a field and sport, retaining all supporting sources. Offer conflicting values as choices with no default. Replacing an answer invalidates its old contributions. Retain independent support and flag affected manual edits for review.

**Read races.** At review await outstanding work or retry a lost or failed read once. After two failures open editable review with missing fields empty and the failure visible. Allow explicit Retry. Give every attempt a new identity. Accept a result once, only for the current pending attempt, source identity and revision, with unchanged sport scope and incomplete onboarding. Drop stale results even if a recreated row has the same revision. Serialize updates with athlete decisions and completion. Apply current exclusions and preserve even unsaved form edits when refreshing. Never recreate answers.

**Recovery.** Keep unsent text local to the tab, signed-in session, onboarding flow, sport and question, outside model reads. Bind it to the base answer’s row identity and revision. If the row is absent, record that absence with a server generation that changes whenever the answer or question is created, removed or recreated. On reload check server progress first, including after a lost acknowledgement. Offer Restore only on an exact match. Discard local text on any mismatch, even if another tab recreated the row at the same revision. Clear on explicit Clear, skip of that unsent question, refusal of that topic, acknowledged Send, sign-out or completion. Do not promise recovery after tab loss. Resume the next unanswered question or finish/review with submitted revisions intact. Never auto-submit.

**Finish.** Under the same athlete lock, recheck sports, valid timezone, incomplete state and all answer identities and revisions. Keep ADR 0041’s explicit empty start only for absent or skipped rows with no prose, reads or drafts. Save sports, timezone and completion and remove skips together, without profile writes or model calls. Any submission requires review even if nothing remains to save. For **Confirm and open chat**, also compare the reviewed version of suggestions, edits and exclusions. Reject stale confirmation for fresh review. Atomically save only reviewed, allowed profile fields and goals, retain sports and timezone, mark completion and delete all onboarding answers and associated draft state. Rollback preserves the answers and incomplete state.

### Invariants

1. Preserve ADR 0028 invariants 1–6 and ADR 0041 invariants 1–3, including session isolation, account deletion and no implied location consent.
2. Neither refusal nor discard authorizes prose cleanup. Only successful review confirmation removes submitted prose in onboarding. A failed or empty read cannot unlock the empty start.

## Alternatives considered

- Keep question-specific reads — simpler consent boundaries, but a goal given early can be lost.
- Let the last read win — cheaper to merge, but timing could reverse a correction or refusal.

## Consequences

Track sources, attempts and review changes and test races, repeated facts, sport switches and rollback. Withhold temporary-use claims pending enforceable retention rules for abandoned data and copies. [PRD 0017](../prd/0017-general-nutrition-scope.md) and ADR 0028 still govern. Merge grants no authority. Require human approval of requirements and acceptance of all affected ADRs before implementation. Block rejected or undecided branches and rescope partial decisions first.
