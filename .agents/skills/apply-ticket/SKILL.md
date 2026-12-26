---
name: apply-ticket
description: Only run when the user explicitly invokes /apply-ticket. Deliver one GitHub issue in its own worktree through the TDD delivery loop — plan checked by a critic (human plan gate when risky), tests first, implement against the docs, verify, acceptance gate for UI tickets, automated review, draft pull request. Supports --review to handle PR review comments.
---

# Apply ticket

Apply to the requested issue number (and optional `--review`). Only run when explicitly requested (writes to GitHub and pushes branches). Implements ADR-0001 as amended by ADR-0035. Before any provider-specific action, read only the matching provider section of the [skill index](../README.md#execution-gates); it supplies the worktree, maintenance, progress, model, review and human-interaction actions for this workflow. Shared references with conditional instructions apply only to the current provider.

- **If `--review` was passed:** read `references/review-mode.md` and follow it; skip the steps below.
- **If the owner replies `"merged"`:** read `references/worktree-setup.md` (*Cleanup*) and follow it.

**Codex and Antigravity, automatic dispatch (ADR-0035).** For a new or resumed ticket, run steps 1–2 first. Before normal resume, planning or model routing, check the issue, labels and touches. For potential low-risk harness-only maintenance or a saved lightweight/hybrid run, use the maintenance reference selected by the current provider section. `--classify` only recommends a tier; permission to use a reduced workflow requires `--max-tier <lightweight|hybrid>` to exit 0. Otherwise continue the full workflow. No flag or selection prompt. For full delivery follow the current provider’s lifecycle routing in the skill index before normal resume, and revalidate recorded inputs as required by that provider.

**Phases (ADR-0035):** **A** is steps 1–7 (main session). **B** is steps 8–9 (one builder subagent, 2–3 sequential milestone builder subagents for large tickets, or in-session fast-track for tiny `risk:low` non-UI tickets). **C** is steps 10–13 (main session).
- **`.acceptance/<n>/state.md`** stores progress across sessions/compaction. Append `phase=<A|B|C> done <UTC ISO>` per finished phase, reviewer provenance (`reviewer=... model=...`), and a `decision:` line for every owner answer or gotcha.
- **Progress:** Track Plan / Build / Verify & PR and active work using the selected provider actions. Use the provider’s model routing and review lifecycle for every gate (ADR-0035).
- **Resume:** After step 2, if `state.md` exists, read `state.md` + `plan.md` and resume at the phase after the last `done` line. Never re-plan an unchanged passed plan.
  Codex applies the [pause checkpoint](references/codex-lifecycle.md#pause-checkpoint) before choosing the next action and at interruptions in steps 8–10.

## Phase A — Plan (main session)

1. **Fetch.** `gh issue view <n> --json number,title,body,labels,state`. Stop if closed, if any `Blocked by #N` is open (`gh issue view N --json state`), or if a non-issue blocker holds (e.g., an ADR still `Proposed`).
2. **Worktree.** Run in the checkout returned by the provider’s worktree action on `<area>/<n>-<slug>` with DB `ai_trainer_wt<n>` (one session per ticket):
   - Already on `<area>/<n>-<slug>` → continue.
   - Otherwise follow the current provider’s worktree action and the matching entry of `references/worktree-setup.md`. If Postgres is down, run `docker compose up -d --wait db` and retry once.
3. **Ground (read minimally, once).**
   - **PRD/ADR:** Grep cited requirement IDs in `docs/prd/<current>.md` and `^## ` in cited `docs/adr/<file>`; read only those ranges (*Decision* + *Consequences*; whole ADR only when amending it).
   - **Rules & area:** Select rules by path and topic using the skill index; repeat for newly discovered paths. Read matching `.agents/rules/` and only the matching entry in `references/area-branches.md` when needed.
   - **Avoid double-reading before Phase B:** When Phase B will run in a subagent, inspect only target file paths, signatures, or small excerpts needed to plan — do not read large implementation files that Phase B will immediately re-read.
   - Batch independent reads in one turn. Copy binding doc lines (with `file:line`) into `plan.md`. If a ticket contradicts an Accepted ADR / Approved PRD or needs an undocumented decision, put a doc proposal in `plan.md` — never code around it.
4. **Plan.** Write `<worktree>/.acceptance/<n>/plan.md` with:
   - effort `S` / `M` / `L`;
   - AC → test mapping (one named test per AC);
   - file-level steps and docs to touch;
   - **UI: yes/no** (`yes` if touching `templates/`, `static/`, rendered HTML route, or `/implement-design`);
   - **Seed data**: when the change introduces new persisted data or reviewable UI state, plan to extend or add a `scripts/seed/` scenario/builder so `make seed s="<scenario>" open=1` can show it at the acceptance gate;
   - **Real run**: `Real run: <command, expected result, paths it exercises>` or `Real run: none — <reason>`. Required when the ticket changes tooling (`scripts/`, `deploy/`, the `Makefile`, a compose file, a hook) that, when run, drives a browser, Docker, ports, the network or a non-test database. A run that needs production, a release or paid model calls is `none — needs <which>` and keeps its existing owner gate. When the `Cost:` line puts the run over 2 minutes, add `; smoke: <command of 2 minutes or less, expected result>`.
   - **Cost**: `Cost: size <S|M|L>; code <n> new lines; tests <n> new lines; live runs <n>, <length each>; paid runs <n> calls, $<max USD>; owner pauses <n>; agent <n> min`, where the size is the issue's `size:` label. Budget: S 300 new code lines, M 800; at most one live run over 2 minutes. Helpers under `tests/` count as code; `test_*.py`, `conftest.py` and generated files don't. Over budget, add a `Smaller version:` paragraph saying what it leaves out, ACs included, with its own `Cost:` line within budget.
   - **Concurrency**: `Concurrency: lock order <order against account deletion>; failure <who learns of it>; shutdown <what it does to the write>` when the plan has a background write (one that can outlive the request or turn that started it, or that a worker or scheduled job makes) or a write to a table with a cascading foreign key. Otherwise `Concurrency: n/a — <reason>`.
   - **Module size**: `Module size: <module> <lines now> → <lines after>, <what moves where>` for each `src/` module the plan grows to 380 lines or more, within 20 of ADR-0003's limit of 400. A module exempt in `tests/unit/test_module_size.py` says `exempt` in place of a move. Otherwise `Module size: n/a — <reason>`.
   - **data-safety** paragraph when touching `migrations/` (ADR-0024: expand/contract, existing rows, backfill).
   - Post on the issue: `gh issue comment <n> --body-file <worktree>/.acceptance/<n>/plan.md`.
5. **Plan critic.**
   - For low and high risk, invoke the selected provider’s read-only plan critic with issue number, issue body, `size:` label and `<worktree>/.acceptance/<n>/plan.md`. Follow that provider’s model and review lifecycle.
   - **PASS** → step 7 (or step 6 if a human plan gate holds). **FAIL** → when the only failure is `4 Size: FAIL (budget)`, go to step 6 without a retry. Otherwise fix, a missing `Cost:` line or smaller version included, and re-run once (`plan-critic-r2`); a second FAIL goes to step 6 with both verdicts. Record verdict and model in `state.md`.
6. **HUMAN GATE (plan)** — only if `risk:high`, second critic FAIL, doc proposal, migration contract step (ADR-0024), size `L`, or a plan over budget. Present the plan and critic verdict(s) using the selected provider’s feedback action and ask: Approve / Split / Request changes / Cancel. Over budget, show both versions with their `Cost:` lines and say in the question that Approve accepts the full plan at its stated cost and Request changes asks for the smaller version, unless the owner names other changes. For the smaller version, take the ACs it leaves out off the issue and offer them for `/create-tickets`, post it as the plan, run step 5 on it and bring it back to this gate, even after a PASS. No product code before Approve. On `L` or Split, stop and ask the user to run `/create-tickets`.
7. **Start.** `gh issue edit <n> --add-label status:in-progress --remove-label status:todo`. Append `phase=A done <UTC>` and any `decision:` lines to `state.md`.

## Phase B — Build

8. **Build (subagent(s), or tiny fast-track).**
   - Codex follows [routine tool output](references/codex-lifecycle.md#routine-tool-output).
   - **Fast-track (in-session, no subagent spawn):** Permitted **only** when the ticket is **`risk:low`, non-UI, ≤3 ACs, ≤2 touched modules** *and* either (a) this main session is on a fast/orchestrator model (Flash/Orchestrator) or (b) the implementation is tiny (1–3 small edits where subagent cold-start outweighs the build loop). Follow `/run-tdd` + `/coverage` directly here, commit on the ticket branch, append `build=fast-track` and `phase=B done <UTC>` to `state.md`, and jump to step 10.
   - **Standard (builder subagent — single or sequential milestones):** Invoke one Phase B Builder using the selected provider’s builder action and model routing:
     - **Milestone splitting (large tickets):** If `plan.md` spans multiple layers or touches more than ~6–8 files, split Phase B into 2–3 **sequential** builder subagents by logical milestone (e.g., Milestone 1: Models/Migrations, Milestone 2: Services/API, Milestone 3: UI/Tests/Coverage) instead of one long subagent session. Wait for each milestone subagent to finish before launching the next; never run two coding agents concurrently (ADR-0035 invariant 7).
     - **Brief (pass exact paths, manifest, and rules):**
       - worktree absolute path + branch (verify with `git branch --show-current` first);
       - `<worktree>/.acceptance/<n>/plan.md`, `state.md`, issue `#<n>`, and the **exact file manifest** (exact files to read and modify from `plan.md`, scoped to the current milestone when split) so the builder does not spend turns rediscovering files;
       - follow `.agents/skills/run-tdd/SKILL.md` and `.agents/skills/coverage/SKILL.md` (failing test per AC first, implement against docs, 100% coverage on touched modules, ruff, mypy; regenerate OpenAPI if HTTP changed; for designed screens run `/implement-design` steps 1–3; read cited PRD/ADR ranges only; commit on ticket branch, never on `main`, never push);
       - **Batch verification commands:** Do **not** run `pytest`, `ruff`, or `mypy` after every single file edit. Complete a full logical slice (implementation + unit tests), then run a single compound command (e.g., `pytest <target> && ruff check && mypy <target>`). Measure 100% touched-module coverage after the logical change. Codex batches intermediate checks using its provider instructions and reserves full `make check` for the final gate after fixes and sync. Other providers retain their milestone / final checks;
       - **Circuit breaker:** If you hit 3 consecutive failed attempts on the same test or type error, stop immediately and return a concise blocker report (error, attempted fixes, relevant files) to the parent agent instead of looping;
       - stop and return any doc conflict, undocumented decision, or `/tune-prompt` need instead of guessing;
       - run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep` (a pipe hides the exit code, and the exit code is the evidence);
       - on the final milestone (or single subagent), append `build=subagent` and `phase=B done <UTC>` to `state.md` and return ≤350 words (commits; for each AC, its test and the one-line failure that test gave before the implementation existed; coverage/ruff/mypy results; open questions). A test that passed before its implementation doesn't prove the AC: say so.
9. **Back in main session.** Read Phase B's summary, not the diff. An AC whose test never failed first goes back to Phase B. If a milestone subagent returned a circuit-breaker blocker report or open question, resolve it (inspect, use the provider’s human-feedback action, or `/update-docs`), record `decision:` in `state.md`, and resume Phase B via the provider’s agent messaging action (or launch the next milestone). Run `/tune-prompt` in the main session if needed.

## Phase C — Verify, review & draft PR (main session)

10. **Verify & automated review.**
    - **Real run first**, only when the plan's `Real run:` line names a command: read `references/real-run.md` and run the command on committed code, before any reviewer is spawned. Save the output with the commit it ran on. Repeat it only when `git diff <that commit>..HEAD -- <its paths>` is not empty, whatever changed them (a review fix, the gate, the rebase). When the plan's `Cost:` line puts the run over 2 minutes, only its smoke command runs here, and the one full run waits for step 13.
    - Codex uses [repair verification](references/codex-lifecycle.md#repair-verification) for step 9 handoffs, this review and step 12.
    - Gather AC evidence (test names, command output, the provider’s browser check for ad-hoc UI checks, smoke run for `llm` tickets; Playwright MCP probes + parity PNGs under `.acceptance/<n>/parity/` for designed screens — never read full-size PNGs). From here to the PR, run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep`: a pipe hides the exit code, and the exit code is the evidence.
    - Commit, write `diff.patch` (`git diff origin/main...HEAD > <worktree>/.acceptance/<n>/diff.patch`) and `<worktree>/.acceptance/<n>/acs.md`, then run the selected provider’s automated review:
      - **`risk:low` (combined two-pass):** AC skepticism against `acs.md` + `diff.patch` and structured code review against the diff.
      - **`risk:high` (split parallel):** acceptance skeptic and code reviewer independently in parallel.
    - Never post review findings as PR comments under the owner's token. Fix every AC challenge and valid finding; record outcomes and reviewer model(s) in `state.md`. Commit each review fix before the next review starts, one commit per fix, with a message naming the finding. For Codex these commits sit inside one fix batch, before the next reservation. Run `make check-quick` after each review fix, as `make -C <worktree> check-quick` if not rooted in the worktree (Codex: `codex_verify <n> fresh make check-quick`). For every AC answered `NEEDS RUN`, do that run now and keep its output for the PR's evidence table; it needs no code change.
11. **HUMAN GATE (acceptance) — UI tickets only.** If `UI: yes` (or diff touched templates, static files, or rendered HTML routes), read `references/ui-acceptance.md` and run the full human gate for the current provider before opening the PR. For Codex use the managed live handoff and record the explicit decision and current `approval.json`. Its approval covers one exact revision, so **Codex UI tickets establish the final revision before the gate:** finish step 13's docs updates, `git fetch origin && git rebase origin/main`, its Alembic, OpenAPI, real-run and `make check` items and the last commit, then start the handoff. After approval change nothing and go to step 13's `--verify-approval`. Non-UI tickets skip this gate and put verification commands + captured output in the PR's **Acceptance** section.
12. **Re-review after acceptance fixes (if any).** If step 11 modified code, regenerate `diff.patch` and re-run step 10's review using the selected provider’s re-review action before step 13. For Codex UI work then repeat step 11, since the fixes changed the approved revision.
13. **Finish** (on ticket branch, passing `-C <worktree>` / `--directory <worktree>` if not rooted in the worktree):
    - If stack/workflow changed, run `/update-docs`; if build/run/ops changed, update `README.md` + `Makefile` (`.agents/rules/operability.md`).
    - `git fetch origin && git rebase origin/main` (only rebase — before first push).
    - Verify `uv run alembic heads` (one head), regenerate OpenAPI if HTTP changed, repeat the real run if the rebase changed its paths, or do a long run's one full run (step 10), run `make check-quick`, then `make check`.
    - Commit referencing `#<n>` if needed.
    - For Codex UI work the items above were done at step 11, so start here: run `uv run python -m scripts.codex_review_browser --verify-approval <path-to-approval.json>` and verify the controller released its slot. If it fails, or a commit, rebase or fix changed the revision, repeat step 11 on the current revision before publication.
    - `git push -u origin <area>/<n>-<slug>`.
    - Open a **draft** PR (`gh pr create --draft --base main --title "<issue title> (#<n>)" --body-file <file>`) holding: summary; AC → evidence table (with the run for each `NEEDS RUN` AC); how Phase B ran (`build=fast-track` or `build=subagent`); plan critic verdict & model (plus human plan answer if asked); AC-skeptic challenges & fixes; local diff review findings, outcomes & reviewer model (noting combined vs split, cross-vendor or fallback); **Acceptance** section; data-safety + squawk/upgrade-with-data results when `migrations/` changed; the real run's command, commit and output if the plan names one (for a long run, the full run, never the smoke run), and any fix made after a failed full run, as not re-reviewed; `Closes #<n>`. Every number and every output in the body is pasted from a command run after the last code change, never written from memory; a claim with no run or test behind it is left out. The only exception is the real run's output, which stays valid until its paths change (step 10).
    - `gh issue edit <n> --add-label status:in-review --remove-label status:in-progress`.
    - Report the PR URL and ask the owner to reply **"merged"** once merged.
    - **Suggest next tickets, unasked:** Run `uv run python -m scripts.next_tickets` (pass `--in-flight <n>` if GitHub hasn't reflected `status:in-review` yet) and present its output cleanly without dumping raw issue bodies into context. Never start a ticket.
    - Append `phase=C done <UTC>` to `state.md` and stop. Never merge, commit to, or push to `main`.

## Anti-patterns

- Coding before `plan-critic` passes (or before human plan gate when required); skipping PRD/ADR ranges; implementing blocked work; silently changing the locked stack.
- Working/committing in `main`; asking the owner to run `make worktree` or prune manually; rebasing/force-pushing after first push; opening a non-draft PR; posting per-thread PR review replies; merging your own PR.
- Self-certifying a UI acceptance gate; vague acceptance scripts; reading full-size parity PNGs into context.
- Creating/pushing tags, approving deployments, or touching the production host (ADR-0023, ADR-0024).
- Leaving a review worker alive contrary to the provider’s review lifecycle, or using a reviewer to split Phase B coding (ADR-0035 invariant 7).
