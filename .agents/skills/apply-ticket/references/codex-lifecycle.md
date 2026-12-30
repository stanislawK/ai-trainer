# Codex full delivery lifecycle

Use this reference after shared fetch, worktree setup and maintenance classification. For `--review`, follow the review-mode entry. Shared [apply-ticket](../SKILL.md) owns the steps and gates. Load only the matching phase below, then only its conditional references. Do not load inactive phase material for the builder. Keep all evidence in the ticket's `.acceptance/<n>/` (local only).

## Gate contract and local dry run

Evaluate each action in order. Every comma-separated prerequisite must have a current PASS; missing, stale, failed or unknown evidence blocks the action. Record the outcome only after the actual operation succeeds. Approval means an explicit owner answer when the shared gate requires one; otherwise record the reason it is inapplicable. For the documented human resolution after the second failed critic or a budget-only failure, record the owner decision explicitly as the plan gate resolution. In a local dry run, use fixture values and simulate observable outcomes rather than invoke GitHub. For the invalidation rows compare saved and current input values, including missing values, and invalidate the named outcomes whenever any value differs. No remote writes in the dry run.

| Action | Required evidence or compared inputs | Outcome |
| --- | --- | --- |
| plan | current plan PASS, required owner approval | plan approved |
| start issue | plan approved | status:in-progress |
| start isolated | plan approved, cited requirements, state, worktree, manifest | builder started |
| start fast-track | plan approved, cited requirements, state, worktree, manifest, low risk, non-UI, at most 3 ACs, at most 2 modules, fast model or tiny edits | builder started |
| finish build | builder started, every named AC red and green, coverage, builder provenance | build complete |
| invalidate plan | plan digest, requirements digest, routing labels, issue scope digest, model tier, approval, manifest | plan and downstream |
| invalidate review | plan digest, requirements digest, routing labels, issue scope digest, model tier, approval, manifest, revision, diff digest, AC digest, review routing | review checks acceptance |
| push non-UI | status:in-progress, plan approved, build complete, current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, draft only, non-UI | pushed |
| push UI | status:in-progress, plan approved, build complete, current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, draft only, human acceptance, UI pilot complete | pushed |
| create draft | pushed, draft only | draft created |
| review issue | draft created | status:in-review |
| report next | status:in-review | next-ticket report |
| review non-UI | merge only, current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, applicable acceptance, draft preserved, non-UI | review pushed |
| review UI | merge only, current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, applicable acceptance, draft preserved, human acceptance, UI pilot complete | review pushed |
| review summary | review pushed | summary posted |
| report review next | summary posted | next-ticket report |

## Evidence and resume

Apply the [automatic round limits](codex-review.md#automatic-round-limits) before every full-delivery review launch. Invalidating evidence never resets reservations. Use the same delivery counter after acceptance fixes or base sync.

Record each checkpoint in `state.md` against the absolute worktree and branch, exact issue number, current issue body SHA-256 (the full issue scope, including text outside ACs) and routing-relevant labels, plan SHA-256, cited requirements SHA-256 (path and contents), AC SHA-256, current revision and diff SHA-256, approved model tier ordering and actual/requested reviewer identities and reasoning efforts, applicable owner answers and verdicts. For uncommitted changes include the working diff and untracked manifest in the revision evidence. A reviewer verdict names the actual inputs it reviewed; obtain a scoped owner exception for unverified required model identity per [review routing](codex-review.md).

Capture each verification command, cwd, revision and complete stdout/stderr together with its actual exit code in the runner’s unique log and JSON under `verification/`. Include the command, log path, exit code and concise relevant output in state and PR evidence. Keep red and green runs separate. Never pipe a check into output filters; capture to a file and read it after the process exits. Missing logs or exit codes mean the run is unverified.

On resume refresh issue/labels, worktree, base and evidence inputs. A changed plan, cited requirements, full issue body/scope, routing-relevant labels, manifest, model tier or approval invalidates the plan gate and its dependent build/review decisions. Status-only label transitions such as `status:todo` to `status:in-progress` do not invalidate a plan. A changed revision, diff, ACs or review routing invalidates affected review/check/acceptance evidence; it does not by itself invalidate an unchanged approved plan. If new touches alter the manifest or requirements, recheck the plan too. Keep unaffected evidence. Rerun the earliest invalidated gate and subsequent dependent gates before continuing. Never reuse a verdict against changed input. If inputs are unchanged, continue at the first incomplete gate instead of repeating completed work.

## Phase A

Use shared steps 3–7 and [review routing](codex-review.md). Post the plan, obtain a current plan-critic PASS (or the documented human resolution after the second failure or a budget-only failure), and collect any required human plan approval. Record inputs and verdict, then transition to `status:in-progress` and append phase A done. Missing approval or stale verdict blocks Phase B.

## Phase B

Record the builder handle, milestone and latest verified AC evidence in state. On interruption reconcile the live builder once. Resume that same builder for the same milestone after a clarification or fix. Replace only if unavailable or required by routing or milestone boundaries. Confirm the prior builder stopped first. Supply completed ACs, remaining work and changes since the checkpoint. Reuse verified evidence for unchanged inputs within the same gate. Never replay completed red tests against implemented code. Keep red and green evidence distinct, rerun affected tests and retain mandatory coverage and the final full gate.

Use shared steps 8–9 and the model routing in the skill index. Fast-track only within the contract above. Otherwise start one isolated builder with `fork_turns="none"`; send the exact issue, absolute worktree and branch, approved plan and state paths, cited requirement ranges, exact read/write manifest, owner decisions and run-tdd/coverage instructions. Omit parent history and logs. Sequential milestones when required. For each AC capture its named failing test before implementing, then green output, coverage, lint and type checks. Derive the completion gate from the named ACs in the approved plan: each must have both its own expected red failure and green pass in the recorded logs; an absent or unverified run blocks completion. No executable production changes means coverage is inapplicable; record the reason. Verify the builder's actual model and effort. The builder commits on the ticket branch and never pushes. The main session reads the summary and confirms the evidence before marking B done.

## Phase C

Use the [verification runner](../../../../docs/COMMANDS.md#automatic-codex-verification) automatically. Recheck affected tests after fixes and batch all compatible review fixes before full verification. Run `.venv/bin/python -m scripts.codex_verify <n> fresh make check-quick` after each review fix and before `make check`. For the final gate run `.venv/bin/python -m scripts.codex_verify <n> final` once after the last change and sync. This runs the required `make check` directly. Require a fresh zero exit on the current revision, including in review mode. Rerun after any subsequent change. Never reuse an intermediate pass as final evidence.

Follow shared steps 10–13 and [review routing](codex-review.md), including the independent review gates, fix and re-review of affected inputs. Recheck evidence after syncing with main. Before first push rebase only as shared steps specify; after first push merge only. Record the first push revision in state and reconcile remote branch existence on resume if interrupted. No push with missing or failed applicable checks or review. The only exception, throughout this file and the review routing: a fix made after a [failed full run](real-run.md#long-run) keeps the recorded review current and is named in the PR as not re-reviewed, unless it changes what a person sees.

Before enabling delivery, verify clean and sibling worktree rollout safeguards from ADR-0001: scoped rules, role discovery, required MCP availability, actual hook allow/deny/failure behavior, model selection and local stack handoff. Run the existing harness suite and smoke both Codex and Antigravity, recording outcomes. Missing required safeguards block the affected action. UI ticket delivery stays disabled pending the ADR-0035 two-worktree UI pilot: verify isolated ports, correct worktree and DB, automatic handoff without session or data leakage, cancellation, crash recovery, populated History from a fresh worktree, expired-session recovery and a change request. Demonstrate screenshot parity where applicable and immediate owner interaction without terminal commands, signing in, finding files or creating records. `UI pilot complete` is PASS only when the [pilot record](codex-ui-pilot.md) says `enabled`; any other value, or a missing record, blocks `push UI` and `review UI`. Even after pilot completion, every UI ticket requires the existing human acceptance gate. Never self-certify it. Non-UI delivery captures local test/verification commands and output in the draft PR Acceptance section.

Only open a draft PR after all applicable gates pass. Transition issue to `status:in-review` after draft creation, report next parallel-safe tickets, append phase C done and stop. No deployment, release, merge to main or automatic next ticket.

## Review mode

Follow [review-mode](review-mode.md). Read owner comments, record planned actions and rerun affected TDD, coverage, review/check and applicable human acceptance gates. Merge origin/main, never rebase after first push. Keep the existing PR draft. Before every review-mode push, enforce the current Phase C rollout safeguards, both provider smokes, checks, review and applicable acceptance gates; UI review mode remains blocked until the same pilot and human acceptance requirements pass. Verify the logs and review inputs before pushing and post one summary after the push. Run `make next-tickets` and report ready parallel-safe tickets. Preserve the review state and record the updated revision.

## Routine tool output

Use these Codex commands from the ticket checkout. Replace N with the issue number.

- On resume, run `.venv/bin/python -m scripts.codex_verify N resume` once. It reports the branch, revision, dirty path count, up to ten paths and hashes of local checkpoint files. Read the required state and plan, compare saved inputs and inspect the full manifest when changed or truncated. Send a returning builder only the changed inputs and outstanding work. Reuse valid evidence under the rules above.
- Before a Docker-backed database suite, run `.venv/bin/python -m scripts.codex_verify N preflight` in place of a separate checkout summary. It records a fresh Compose PostgreSQL readiness probe. Resolve startup failures before the expensive suite. A sandbox denial is not evidence that the database is down. Keep the final check fresh and verify the ticket database separately.
- Before browser work, group read-only checks of port ownership, private Studio storage and browser availability. Reuse the active tab and process while valid. Before the live guard smoke, check both candidate revisions, hook sources and trust together. For missing trust, identify the exact CLI profile and both checkouts in one owner request. Reopen after approval and verify both live dispatches.
- Return a concise result per operation. Keep full output and screenshots local. Read the relevant failure range once. Do not repeatedly poll a running command or reopen unchanged setup instructions. Keep each permission scope separate.
- For publication, preserve the structured command result including exit code. For a private diagnosis, run `uv run python scripts/audit_codex_usage.py --ticket N --diagnostics`. Investigate fresh updates over 30,000 after an hour and automatic review shares of at least 25%. These are diagnostic flags, not quota estimates or reasons to skip checks. Only after independently confirming a successful draft, add `--verified-pr P` for a wrapper missing status. To include standalone guard runs add `--guard-revision SHA` with the full verified candidate commit and existing private `clean.json` and `linked.json` under `.acceptance/N/`. Use the live guard validator first. The audit never establishes trust or approves publication.

At phase entry group adjacent sandboxed reads of known paths with identical permissions. Reuse the current issue, routing labels, manifest, revision and cited ranges until inputs change. Start with filenames and line matches. Aim for 8,000 characters per ordinary read, identify omitted ranges and fetch further context whenever correctness requires it. Preserve full local sources, logs and complete review inputs.

Keep individual red and green runs per AC. Group compatible affected nodes in one runner check before the static batch. Use fresh for mandatory suites, coverage and external state. On failure inspect the relevant log section and exact exit first. Distinguish environment failures from assertions, retain failed evidence and reproduce the check after correction within the three-attempt circuit breaker. Always run final fresh.

Isolate only the operation requiring escalation. Return to sandboxed reads immediately. Never combine privileged writes with reads, broaden prefixes or retry unrelated reads with elevated permissions. Compare automatic review usage and tool volume independently on matched runs.

## Pause checkpoint

At a required owner decision, interrupted builder, exhausted review budget or completed milestone append one checkpoint to state.md. Aim for 250 words. Include phase, unfinished action, revision, proof and decision references, active builder and milestone, completed ACs, unresolved finding IDs, current reservation, pending owner decision, live resources and next permitted action. Link detailed proof and logs separately. Include every unresolved safety issue regardless of length.

Read state and plan on resume. The checkpoint only helps locate evidence in the authoritative state history. Apply [Evidence and resume](#evidence-and-resume) first, checking branch, live agents and UI resources too. Missing or contradictory proof blocks dependent actions including publication. Combine applicable rows below, applying the earliest invalidation first. Never infer approval, reset the budget or launch duplicate work.

| Action | Required evidence or compared inputs | Outcome |
| --- | --- | --- |
| failed AC | current milestone, same builder available, failed log | resume the same available builder |
| reserved pair | live reservation, reviewer handles | wait for both verdicts |
| owner question | pending decision | wait for an explicit answer |
| live UI | live resources, pending acceptance | retain resources until release is authorized |
| legacy state | state, plan | reconstruct from state and plan |
| issue body | changed scope | repeat Phase A |
| cited requirements | changed requirements | repeat Phase A |
| revision | changed revision | repeat affected checks |
| status-only | same routing, unchanged inputs | keep current evidence |

Use the legacy state row whenever a checkpoint is missing. For changed inputs rerun all affected downstream gates as described above.

## Repair verification

In Phase C and feedback, inventory findings by ID, severity, reviewer, revision and AC before sending compatible fixes to the builder. Group related causes without losing obligations. Separate defects, owner evidence and disputes. Keep manual checks open until performed, escalate disputes, and return new design or manifest changes to the plan gate.

For HIGH, challenged AC or recurring causes require the invariant, entry points, adjacent failure and cancellation paths, counterexample, red and green proof, fixed revision and remaining risk. Record smaller fixes proportionately. Preserve mandatory TDD. The coordinator compares each answer to the original verdicts, inspects changed ranges and sibling paths and verifies counterexamples and logs. For example, exercise direct callers and failure output even when a CLI check passes. Test competing startup and interrupted cleanup independently. Follow [repeat review evidence](codex-review.md#repeat-review-evidence) before reservation. Fresh reviewers receive only the existing packets and never debug or implement repairs.
