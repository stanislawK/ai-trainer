---
name: apply-ticket
description: Only run when the user explicitly invokes /apply-ticket. Deliver one GitHub issue in its own worktree through the TDD delivery loop — plan checked by a critic (human plan gate when risky), tests first, implement against the docs, verify, acceptance gate for UI tickets, automated review, draft pull request. Supports --review to handle PR review comments.
---

# Apply ticket

Apply to the requested issue number (and optional `--review`). Only run when explicitly requested (writes to GitHub and pushes branches). Implements ADR-0001 as amended by ADR-0035.

- **If `--review` was passed:** read `references/review-mode.md` and follow it; skip the steps below.
- **If the owner replies `"merged"`:** read `references/worktree-setup.md` (*Cleanup*) and follow it.

**Codex and Antigravity, automatic dispatch (ADR-0035).** For a new or resumed ticket, run steps 1–2 first. Before normal resume, planning or model routing, check the issue, labels and touches. For potential low-risk harness-only maintenance or a saved lightweight/hybrid run, Codex follows [Codex maintenance](references/codex-maintenance.md) and Antigravity follows [Antigravity maintenance](references/harness-maintenance.md). `--classify` only recommends a tier; permission to use a reduced workflow requires `--max-tier <lightweight|hybrid>` to exit 0. Otherwise continue the full workflow. No flag or selection prompt.

**Phases (ADR-0035):** **A** is steps 1–7 (main session). **B** is steps 8–9 (one `self` subagent, 2–3 sequential milestone `self` subagents for large tickets, or in-session fast-track for tiny `risk:low` non-UI tickets). **C** is steps 10–13 (main session).
- **`.acceptance/<n>/state.md`** stores progress across sessions/compaction. Append `phase=<A|B|C> done <UTC ISO>` per finished phase, reviewer provenance (`reviewer=... model=...`), and a `decision:` line for every owner answer or gotcha.
- **Progress UI:** Track Plan / Build / Verify & PR with `update_steps` and active work with `update_focus`.
- **Model routing (ADR-0035):**
  - Review/critic gates (`plan-critic`, `ac-skeptic`, `code-reviewer`): `risk:high` or `model:opus` → `"pro"` (or cross-vendor `swarm` per `references/cross-vendor-review.md`); `risk:low` → `"flash"`.
  - Phase B Builder (`TypeName: "self"`): default `"inherit"` (including `risk:high`, assuming the parent session runs on a `medium` model); `"flash"` for low-complexity / routine CRUD / UI templates / test-only tickets; `"pro"` **only** when the ticket explicitly has a `builder:pro` label (reserved for tricky async/SQLAlchemy state, expand/contract migrations, or complex `mypy --strict` edge cases).
- **Cross-vendor review (`swarm`, ADR-0035 2026-12-09):** Explicitly authorizes `swarm` (`models`, `add`, `kill`) for read-only review gates only: **Phase A `plan-critic` on `risk:high`** and **Phase C review on every ticket** (combined AC-skeptic + code review on `risk:low`; separate `code-reviewer` alongside `ac-skeptic` on `risk:high`). Read `references/cross-vendor-review.md` when invoking a cross-vendor gate. Never use `swarm` for Phase B coding.
- **Resume:** After step 2, if `state.md` exists, read `state.md` + `plan.md` and resume at the phase after the last `done` line. Never re-plan a passed plan.

## Phase A — Plan (main session)

1. **Fetch.** `gh issue view <n> --json number,title,body,labels,state`. Stop if closed, if any `Blocked by #N` is open (`gh issue view N --json state`), or if a non-issue blocker holds (e.g., an ADR still `Proposed`).
2. **Worktree.** Run in `../ai-trainer-<n>` on `<area>/<n>-<slug>` with DB `ai_trainer_wt<n>` (one session per ticket):
   - Already on `<area>/<n>-<slug>` → continue.
   - Fresh Antigravity worktree → `make antigravity-worktree issue=<n>` (if Postgres is down, `docker compose up -d --wait db` and retry once), then continue directly with no `-C` / `--directory` flags.
   - In `main` checkout or elsewhere → read `references/worktree-setup.md` and follow it.
3. **Ground (read minimally, once).**
   - **PRD/ADR:** Grep cited requirement IDs in `docs/prd/<current>.md` and `^## ` in cited `docs/adr/<file>`; read only those ranges (*Decision* + *Consequences*; whole ADR only when amending it).
   - **Rules & area:** Read matching `.agents/rules/` and only the matching entry in `references/area-branches.md` when needed.
   - **Avoid double-reading before Phase B:** When Phase B will run in a subagent, inspect only target file paths, signatures, or small excerpts needed to plan — do not read large implementation files that Phase B will immediately re-read.
   - Batch independent reads in one turn. Copy binding doc lines (with `file:line`) into `plan.md`. If a ticket contradicts an Accepted ADR / Approved PRD or needs an undocumented decision, put a doc proposal in `plan.md` — never code around it.
4. **Plan.** Write `<worktree>/.acceptance/<n>/plan.md` with:
   - effort `S` / `M` / `L`;
   - AC → test mapping (one named test per AC);
   - file-level steps and docs to touch;
   - **UI: yes/no** (`yes` if touching `templates/`, `static/`, rendered HTML route, or `/implement-design`);
   - **data-safety** paragraph when touching `migrations/` (ADR-0024: expand/contract, existing rows, backfill).
   - Post on the issue: `gh issue comment <n> --body-file <worktree>/.acceptance/<n>/plan.md`.
5. **Plan critic.**
   - **`risk:low`:** `invoke_subagent(TypeName="plan-critic", Model="flash")` with issue number, issue body, and `<worktree>/.acceptance/<n>/plan.md`.
   - **`risk:high`:** Cross-vendor `swarm` worker on the opposite vendor's **top** tier (follow `references/cross-vendor-review.md`; roster `plan-critic`, fallback `invoke_subagent(TypeName="plan-critic", Model="pro")`). Kill immediately after verdict.
   - **PASS** → step 7 (or step 6 if a human plan gate holds). **FAIL** → fix and re-run once (`plan-critic-r2`); a second FAIL goes to step 6 with both verdicts. Record verdict and model in `state.md`.
6. **HUMAN GATE (plan)** — only if `risk:high`, second critic FAIL, doc proposal, migration contract step (ADR-0024), or size `L`. Write a user-facing Plan Artifact (`RequestFeedback: true`) with plan + critic verdict(s) and call `ask_question`: Approve / Split / Request changes / Cancel. No product code before Approve. On `L` or Split, stop and ask the user to run `/create-tickets`.
7. **Start.** `gh issue edit <n> --add-label status:in-progress --remove-label status:todo`. Append `phase=A done <UTC>` and any `decision:` lines to `state.md`.

## Phase B — Build

8. **Build (subagent(s), or tiny fast-track).**
   - **Fast-track (in-session, no subagent spawn):** Permitted **only** when the ticket is **`risk:low`, non-UI, ≤3 ACs, ≤2 touched modules** *and* either (a) this main session is on a fast/orchestrator model (Flash/Orchestrator) or (b) the implementation is tiny (1–3 small edits where subagent cold-start outweighs the build loop). Follow `/run-tdd` + `/coverage` directly here, commit on the ticket branch, append `build=fast-track` and `phase=B done <UTC>` to `state.md`, and jump to step 10.
   - **Standard (`self` subagent — single or sequential milestones):** Invoke `self` (`TypeName: "self"`, `Role: "Phase B Builder"`):
     - **Model routing:** Default `"inherit"` (including `risk:high`); `"flash"` for low-complexity / routine CRUD / UI templates / test-only tickets; `"pro"` **only** if the ticket has an explicit `builder:pro` label.
     - **Milestone splitting (large tickets):** If `plan.md` spans multiple layers or touches more than ~6–8 files, split Phase B into 2–3 **sequential** `self` subagents by logical milestone (e.g., Milestone 1: Models/Migrations, Milestone 2: Services/API, Milestone 3: UI/Tests/Coverage) instead of one long subagent session. Wait for each milestone subagent to finish before launching the next; never run two coding agents concurrently (ADR-0035 invariant 7).
     - **Brief (pass exact paths, manifest, and rules):**
       - worktree absolute path + branch (verify with `git branch --show-current` first);
       - `<worktree>/.acceptance/<n>/plan.md`, `state.md`, issue `#<n>`, and the **exact file manifest** (exact files to read and modify from `plan.md`, scoped to the current milestone when split) so the builder does not spend turns rediscovering files;
       - follow `.agents/skills/run-tdd/SKILL.md` and `.agents/skills/coverage/SKILL.md` (failing test per AC first, implement against docs, 100% coverage on touched modules, ruff, mypy; regenerate OpenAPI if HTTP changed; for designed screens run `/implement-design` steps 1–3; read cited PRD/ADR ranges only; commit on ticket branch, never on `main`, never push);
       - **Batch verification commands:** Do **not** run `pytest`, `ruff`, or `mypy` after every single file edit. Complete a full logical slice (implementation + unit tests), then run a single compound command (e.g., `pytest <target> && ruff check && mypy <target>`). Reserve full `make check` and 100% coverage verification for the end of each milestone / final step;
       - **Circuit breaker:** If you hit 3 consecutive failed attempts on the same test or type error, stop immediately and return a concise blocker report (error, attempted fixes, relevant files) to the parent agent instead of looping;
       - stop and return any doc conflict, undocumented decision, or `/tune-prompt` need instead of guessing;
       - run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep` (a pipe hides the exit code, and the exit code is the evidence);
       - on the final milestone (or single subagent), append `build=subagent` and `phase=B done <UTC>` to `state.md` and return ≤350 words (commits; for each AC, its test and the one-line failure that test gave before the implementation existed; coverage/ruff/mypy results; open questions). A test that passed before its implementation doesn't prove the AC: say so.
9. **Back in main session.** Read Phase B's summary, not the diff. An AC whose test never failed first goes back to Phase B. If a milestone subagent returned a circuit-breaker blocker report or open question, resolve it (inspect, `ask_question`, or `/update-docs`), record `decision:` in `state.md`, and resume Phase B via `send_message` (or launch the next milestone). Run `/tune-prompt` in the main session if needed.

## Phase C — Verify, review & draft PR (main session)

10. **Verify & automated review.**
    - Gather AC evidence (test names, command output, `browser` subagent for ad-hoc UI checks, smoke run for `llm` tickets; Playwright MCP probes + parity PNGs under `.acceptance/<n>/parity/` for designed screens — never `read_file` full-size PNGs). From here to the PR, run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep`: a pipe hides the exit code, and the exit code is the evidence.
    - Commit, write `diff.patch` (`git diff origin/main...HEAD > <worktree>/.acceptance/<n>/diff.patch`) and `<worktree>/.acceptance/<n>/acs.md`, then run automated review per `references/cross-vendor-review.md`:
      - **`risk:low` (combined two-pass):** ONE cross-vendor `swarm` worker (opposite vendor standard tier) running both Pass 1 (AC skepticism against `acs.md` + `diff.patch`) and Pass 2 (structured `code-reviewer`), killed immediately after reply. Fallback: two same-vendor subagents in parallel, `invoke_subagent(TypeName="ac-skeptic", Model="flash")` with `diff.patch` and `acs.md`, and `invoke_subagent(TypeName="code-reviewer", Model="flash")` with `diff.patch` only.
      - **`risk:high` (split parallel):** `ac-skeptic` (`invoke_subagent`, `Model: "pro"`) **in parallel** with cross-vendor `code-reviewer` (`swarm` worker, opposite vendor top tier, killed immediately after reply; fallback `invoke_subagent(TypeName="code-reviewer", Model="pro")`).
    - Never post review findings as PR comments under the owner's token. Fix every AC challenge and valid finding; record outcomes and reviewer model(s) in `state.md`. For every AC answered `NEEDS RUN`, do that run now and keep its output for the PR's evidence table; it needs no code change.
11. **HUMAN GATE (acceptance) — UI tickets only.** If `UI: yes` (or diff touched templates, static files, or rendered HTML routes), read `references/ui-acceptance.md` and run the full human gate before opening the PR. Non-UI tickets skip this gate and put verification commands + captured output in the PR's **Acceptance** section.
12. **Re-review after acceptance fixes (if any).** If step 11 modified code, regenerate `diff.patch` and re-run step 10's review (`code-reviewer-r2` for `swarm`) before step 13.
13. **Finish** (on ticket branch, passing `-C <worktree>` / `--directory <worktree>` if not rooted in the worktree):
    - If stack/workflow changed, run `/update-docs`; if build/run/ops changed, update `README.md` + `Makefile` (`.agents/rules/operability.md`).
    - `git fetch origin && git rebase origin/main` (only rebase — before first push).
    - Verify `uv run alembic heads` (one head), regenerate OpenAPI if HTTP changed, run `make check`.
    - Commit referencing `#<n>` and `git push -u origin <area>/<n>-<slug>`.
    - Open a **draft** PR (`gh pr create --draft --base main --title "<issue title> (#<n>)" --body-file <file>`) holding: summary; AC → evidence table (with the run for each `NEEDS RUN` AC); how Phase B ran (`build=fast-track` or `build=subagent`); plan critic verdict & model (plus human plan answer if asked); AC-skeptic challenges & fixes; local diff review findings, outcomes & reviewer model (noting combined vs split, cross-vendor or fallback); **Acceptance** section; data-safety + squawk/upgrade-with-data results when `migrations/` changed; `Closes #<n>`. Every number and every output in the body is pasted from a command run after the last code change, never written from memory; a claim with no run or test behind it is left out.
    - `gh issue edit <n> --add-label status:in-review --remove-label status:in-progress`.
    - Report the PR URL and ask the owner to reply **"merged"** once merged.
    - **Suggest next tickets, unasked:** Run `uv run python -m scripts.next_tickets` (pass `--in-flight <n>` if GitHub hasn't reflected `status:in-review` yet) and present its output cleanly without dumping raw issue bodies into context. Never start a ticket.
    - Append `phase=C done <UTC>` to `state.md` and stop. Never merge, commit to, or push to `main`.

## Anti-patterns

- Coding before `plan-critic` passes (or before human plan gate when required); skipping PRD/ADR ranges; implementing blocked work; silently changing the locked stack.
- Working/committing in `main`; asking the owner to run `make worktree` or prune manually; rebasing/force-pushing after first push; opening a non-draft PR; posting per-thread PR review replies; merging your own PR.
- Self-certifying a UI acceptance gate; vague acceptance scripts; reading full-size parity PNGs into context.
- Creating/pushing tags, approving deployments, or touching the production host (ADR-0023, ADR-0024).
- Leaving a cross-vendor `swarm` worker alive after its verdict, or using `swarm` to split Phase B coding (ADR-0035 invariant 7).
