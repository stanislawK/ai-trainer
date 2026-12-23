# Codex UI pilot record

The result of the two-worktree pilot ADR-0035 asks for before Codex delivers UI tickets. [Lifecycle](codex-lifecycle.md) reads `UI pilot complete` from here. How to run the pilot: [COMMANDS.md](../../../../docs/COMMANDS.md#prove-the-codex-review-handoff-adr-0035).

`UI delivery` is `enabled` only when every check is `PASS`, every blocker is `resolved` and the owner has confirmed explicitly. Only the owner's own answer fills in `Owner confirmation`, as `yes, <date>`. Never infer it from a passing run or an approved plan.

## Status

| Item | Value |
| --- | --- |
| UI delivery | disabled |
| Revision | 46388a34aa087c1f3b39a7bcbea71c4ada756b55 |
| Run date | 2026-12-23 |
| Owner confirmation | none |

## Checks

Use `NOT RUN`, `PASS` or `FAIL`.

| Check | Result | Pilot test |
| --- | --- | --- |
| Fresh worktree opens populated History | PASS | `test_fresh_worktree_opens_history_and_recovers_expiry` |
| Expired session blocks approval and recovers | PASS | `test_fresh_worktree_opens_history_and_recovers_expiry` |
| Change request hands the slot over without leaks | PASS | `test_change_request_hands_off_without_leaks` |
| First worktree rejoins with fresh screenshots | PASS | `test_first_worktree_rejoins_with_fresh_evidence` |
| Cancellation keeps the queue order | PASS | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| Killed controller is recovered in order | PASS | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| External stack and shared database stay untouched | PASS | `test_cancel_and_crash_preserve_fifo_and_external_stacks` |
| Owner used each window without a terminal or sign-in | PASS | The attended run |

## Compatibility blockers

Use `open` or `resolved`.

| Blocker | State | Evidence |
| --- | --- | --- |
| Live Codex session not repeated in this pilot | open | The pilot runs the review controller, not Codex itself: `codex` was not on PATH. Earlier evidence covers the hooks (#779, 2026-12-19) and the tools, models and skills (#777, #788, #836). On 2026-12-23 the owner decided that this is not enough, so UI delivery stays disabled although every check passed. To resolve it, repeat the check in a live Codex session, then ask the owner to confirm |
