# Codex UI pilot record

The result of the two-worktree pilot ADR-0035 asks for before Codex delivers UI tickets. [Lifecycle](codex-lifecycle.md) reads `UI pilot complete` from here. How to run the pilot: [COMMANDS.md](../../../../docs/COMMANDS.md#prove-the-codex-review-handoff-adr-0035).

`UI delivery` is `enabled` only when every check is `PASS`, every blocker is `resolved` and the owner has confirmed explicitly. Only the owner's own answer fills in `Owner confirmation`, as `yes, <date>`. Never infer it from a passing run or an approved plan.

## Status

| Item | Value |
| --- | --- |
| UI delivery | disabled |
| Revision | none |
| Run date | none |
| Owner confirmation | none |

## Checks

Use `NOT RUN`, `PASS` or `FAIL`.

| Check | Result | Pilot test |
| --- | --- | --- |
| Fresh worktree opens populated History | NOT RUN | `test_fresh_worktree_opens_history_and_recovers_expiry` |
| Expired session blocks approval and recovers | NOT RUN | `test_fresh_worktree_opens_history_and_recovers_expiry` |
| Change request hands the slot over without leaks | NOT RUN | `test_change_request_hands_off_without_leaks` |
| First worktree rejoins with fresh screenshots | NOT RUN | `test_first_worktree_rejoins_with_fresh_evidence` |
| Cancellation keeps the queue order | NOT RUN | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| Killed controller is recovered in order | NOT RUN | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| External stack and shared database stay untouched | NOT RUN | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| Owner used each window without a terminal or sign-in | NOT RUN | The attended run |

## Compatibility blockers

Use `open` or `resolved`.

| Blocker | State | Evidence |
| --- | --- | --- |
| Live Codex session not repeated in this pilot | open | The pilot runs the review controller, not Codex itself: `codex` was not on PATH. Earlier evidence covers the hooks (#779, 2026-12-19) and the tools, models and skills (#777, #788, #836). The owner decides whether it is enough |
