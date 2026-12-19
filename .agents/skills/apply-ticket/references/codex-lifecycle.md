# Codex full delivery lifecycle

Use this reference after shared fetch, worktree setup and maintenance classification. For `--review`, follow the review-mode entry. Shared [apply-ticket](../SKILL.md) owns the steps and gates. Load only the matching phase below, then only its conditional references. Do not load inactive phase material for the builder. Keep all evidence in the ticket's `.acceptance/<n>/` (local only).

## Gate contract and local dry run

Every comma-separated item in a row is required. Evaluate a row using current evidence; missing, stale, failed or unknown items block that action. Approval means an explicit owner answer when the shared gate requires one; otherwise record the reason it is inapplicable. For a dry run, populate the evidence set with fixture values rather than invoking GitHub, then remove each required item in turn and check that the corresponding action is blocked. Run the harness tests for these cases; no remote writes in the dry run.

| Action | Required evidence |
| --- | --- |
| plan | current plan PASS, required owner approval |
| build | approved plan, cited requirements, state, worktree, manifest, red/green, coverage |
| fast-track | low risk, non-UI, at most 3 ACs, at most 2 modules, fast model or tiny edits |
| resume plan | plan digest, requirements digest, labels, model tier, approval |
| resume review | revision, diff digest, AC digest, model tier, approval |
| publish non-UI | current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, draft only, non-UI |
| publish UI | current checks PASS, current review PASS, both provider smokes PASS, rollout safeguards PASS, draft only, human acceptance, UI pilot complete |
| review mode | merge only, current checks PASS, current review PASS, applicable acceptance, draft preserved, next-ticket report |

## Evidence and resume

Record each checkpoint in `state.md` against the absolute worktree and branch, exact issue number, current issue body and labels, plan SHA-256, cited requirements SHA-256 (path and contents), AC SHA-256, current revision and diff SHA-256, approved model tier ordering and actual/requested reviewer identities and reasoning efforts, applicable owner answers and verdicts. For uncommitted changes include the working diff and untracked manifest in the revision evidence. A reviewer verdict names the actual inputs it reviewed; obtain a scoped owner exception for unverified required model identity per [review routing](codex-review.md).

Capture each verification command, cwd, revision and complete stdout/stderr together with its actual exit code in a uniquely named local log under `logs/`. Include the command, log path, exit code and concise relevant output in state and PR evidence. Keep red and green runs separate. Never pipe a check into output filters; capture to a file and read it after the process exits. Missing logs or exit codes mean the run is unverified.

On resume refresh issue/labels, worktree, base and evidence inputs. A changed plan, cited requirements, labels affecting routing, model tier or approval invalidates the plan gate and its dependent build/review decisions. A changed revision, diff, ACs or review routing invalidates affected review/check/acceptance evidence; it does not by itself invalidate an unchanged approved plan. If new touches alter the manifest or requirements, recheck the plan too. Keep unaffected evidence. Rerun the earliest invalidated gate and subsequent dependent gates before continuing. Never reuse a verdict against changed input. If inputs are unchanged, continue at the first incomplete gate instead of repeating completed work.

## Phase A

Use shared steps 3–7 and [review routing](codex-review.md). Post the plan, obtain a current plan-critic PASS (or the documented human resolution after the second failure), and collect any required human plan approval. Record inputs and verdict, then transition to `status:in-progress` and append phase A done. Missing approval or stale verdict blocks Phase B.

## Phase B

Use shared steps 8–9 and the model routing in the skill index. Fast-track only within the contract above. Otherwise start one isolated builder with `fork_turns="none"`; send the exact issue, absolute worktree and branch, approved plan and state paths, cited requirement ranges, exact read/write manifest, owner decisions and run-tdd/coverage instructions. Omit parent history and logs. Sequential milestones when required. For each AC capture its named failing test before implementing, then green output, coverage, lint and type checks. No executable production changes means coverage is inapplicable; record the reason. Verify the builder's actual model and effort. The builder commits on the ticket branch and never pushes. The main session reads the summary and confirms the evidence before marking B done.

## Phase C

Follow shared steps 10–13 and [review routing](codex-review.md), including the independent review gates, fix and re-review of affected inputs. Recheck evidence after syncing with main. Before first push rebase only as shared steps specify; after first push merge only. Record the first push revision in state and reconcile remote branch existence on resume if interrupted. No push with missing or failed applicable checks or review.

Before enabling delivery, verify clean and sibling worktree rollout safeguards from ADR-0001: scoped rules, role discovery, required MCP availability, actual hook allow/deny/failure behavior, model selection and local stack handoff. Run the existing harness suite and smoke both Codex and Antigravity, recording outcomes. Missing required safeguards block the affected action. UI ticket delivery stays disabled pending a successful two-worktree UI pilot with isolated ports, correct worktree and DB, screenshot parity evidence and human acceptance for each. Even after pilot completion, every UI ticket requires the existing human acceptance gate. Never self-certify it. Non-UI delivery captures local test/verification commands and output in the draft PR Acceptance section.

Only open a draft PR after all applicable gates pass. Transition issue to `status:in-review` after draft creation, report next parallel-safe tickets, append phase C done and stop. No deployment, release, merge to main or automatic next ticket.

## Review mode

Follow [review-mode](review-mode.md). Read owner comments, record planned actions and rerun affected TDD, coverage, review/check and applicable human acceptance gates. Merge origin/main, never rebase after first push. Keep the existing PR draft, verify logs and review inputs before pushing and post one summary after the push. Run `make next-tickets` and report ready parallel-safe tickets. Preserve the review state and record the updated revision.
