# Antigravity harness maintenance

Only for Antigravity after [apply-ticket](../SKILL.md) steps 1–2. Preserve the existing review and merged entry points. Codex uses [codex-maintenance.md](codex-maintenance.md) instead.

## Select automatically

Read the issue outcome, ACs, labels, Touches and applicable rules. Inspect the intended files and any existing work. Require **all** of these:

- Exactly `risk:low` and size S or M, with clear, consistent scope. Area, model, number of ACs and title wording do not determine eligibility.
- Only harness instructions, skill references, rules, the `design-critic` definition or dedicated harness tests (`tests/ops/test_agent_harness.py`). Paired `.claude/` skill or rule updates needed for parity are allowed. Preserve other providers' behavior.
- No ADR-0035 high-risk trigger, approval gate, undocumented decision, permissions or safety policy change, shared service coordination, live session handling, product change, rendered UI or mock.

Missing labels, uncertain effects or a mixed diff require full delivery. Changing model tiers, release hooks, critic/reviewer agents, `AGENTS.md`, `CLAUDE.md`, `apply-ticket/`, or the checker itself also requires full delivery.

## Mandatory path check

From the ticket root, before selecting lightweight delivery, run `python3 -I scripts/harness_maintenance.py --provider antigravity --plan <file> ...` with every intended repository-relative file, expanding directory-level Touches to exact files. Repeat on resume and before adding paths. Never substitute a hand-selected subset. The checker includes committed, staged, unstaged and non-ignored untracked changes. It treats renames as deletion plus addition.

After committing and syncing, run `python3 -I scripts/harness_maintenance.py --provider antigravity` without planned files. Require a clean worktree and save the output with the verified HEAD. Rerun after any change. Only exit 0 permits continuing. Missing checker, unknown paths, empty scope or errors require full delivery. The allowlist can veto an otherwise eligible ticket. It cannot grant an exception to risk rules.

## Run in the current session

1. **A.** Apply step 3's minimal grounding. Save a short local `.acceptance/<n>/plan.md` with scope, selection reason and one check per AC. No issue plan comment, critic or builder. Use step 7 for labels and state. Record `build=lightweight` and the file list in `state.md`.
2. **B.** Implement directly. For executable changes use [TDD](../../run-tdd/SKILL.md) and [coverage](../../coverage/SKILL.md), including a failing test first and 100% touched-module coverage. For instruction-only changes exercise an expected case and a refusal or fallback with local fixtures, without performing ticket side effects. Record phase completion and decisions as usual.
3. **C.** Synchronize with `origin/main` before final verification per step 13 (merge only after first push). Review the whole diff locally against each AC. Run `git diff --check origin/main...HEAD` after committing, `uv run pytest tests/ops/test_agent_harness.py`, relevant targeted tests and applicable lint, typing, config or link checks. Verify paired updates preserve Claude Code and Codex behavior. Save commands, actual output and exit codes. A failing or missing check blocks publication.
4. **Publish.** Use step 13's ticket commit, push, draft PR, status, next-ticket and completion instructions. Substitute targeted verification for full local checks. Include the literal line `Antigravity delivery: build=lightweight` in the initial PR body so CI rechecks the base branch policy. Report the checked revision, allowed paths, why it qualified, per-AC evidence and self-review results. Mark posted plan, critic and independent reviews as waived by ADR-0035. Never claim they passed. CI and human merge remain required.

## Resume and escalation

Check eligibility on resume, before each scope expansion and again after synchronization before push. Include both sides of renames, committed changes since the merge base, staged, unstaged and untracked files. Recheck changed labels and blockers. Never downgrade a full run. If a pushed PR expands, retain its marker until the full gates are complete. Then document escalation, replace the marker with the actual full build mode and rerun CI on the updated head. Resume eligible lightweight work from its saved phase, repeating checks invalidated by new inputs.

On lost eligibility stop lightweight work immediately. Preserve edits and evidence, record the reason, invalidate lightweight phase markers and restart full step 3 before further implementation or publication. Apply all full gates to the entire diff, including existing edits. Surface any missing test-first evidence. A closed or blocked ticket stops at step 1.
