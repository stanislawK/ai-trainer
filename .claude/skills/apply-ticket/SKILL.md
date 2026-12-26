---
name: apply-ticket
description: Deliver one GitHub issue in its own worktree through the TDD delivery loop — plan checked by a critic (human plan gate when risky), tests first, implement against the docs, verify, automated review, acceptance gate for UI tickets, draft pull request. `--review` handles the PR's review comments.
argument-hint: "[issue-number] [--review]"
disable-model-invocation: true
---

# Apply ticket $ARGUMENTS

Implements the delivery loop of ADR-0001 as amended by ADR-0035. With `--review` in the arguments, read `.claude/skills/apply-ticket/references/review-mode.md` and follow it in place of the steps below.

The files under `references/` hold the parts only some runs need. Read one when a step names it, never before.

**Lightweight harness maintenance (ADR-0035).** For a new or resumed ticket, run steps 1–2 first. Before normal resume or planning, check the issue, labels and touches. For potential low-risk harness-only maintenance or a saved lightweight/hybrid run, follow `.claude/skills/apply-ticket/references/harness-maintenance.md`. `--classify` only recommends a tier; permission to use a reduced workflow requires `--max-tier <lightweight|hybrid>` to exit 0. Otherwise continue the full workflow.

**Phases (ADR-0035, amended 2026-11-07).** **A** is steps 1–7, in this tab. **B** is steps 8–9, run as one subagent. **C** is steps 10–13, back in this tab. Every request re-reads the whole session, so B runs in a fresh context and its file reads never reach this tab.
- **`.acceptance/<n>/state.md`** is the ticket's memory across `/clear`. Write it with the Write tool. Append a line per finished phase, `phase=<A|B|C> done <UTC time from date -u +%Y-%m-%dT%H:%M:%SZ>`, and a `decision:` line for every owner answer (plan gate, choice card, "don't touch X") and every gotcha the next phase needs.
- **Resume.** After step 2, if `state.md` exists, read it with `plan.md` and go straight to the phase after the last `done` line. Never re-plan a ticket whose plan passed.
- The owner can `/clear` at any point (the status line warns at 200k) and run `/apply-ticket <n>` again.

1. **Fetch.** `gh issue view <n> --json number,title,body,labels,state`. Stop if it is closed, if any `Blocked by #N` issue is still open (`gh issue view N --json state`), or if it names a non-issue blocker that still holds (an ADR still Proposed).
2. **Worktree.** The ticket runs in `../ai-trainer-<n>` on `<area>/<n>-<slug>`, with its own database `ai_trainer_wt<n>`. One Claude tab per ticket, all in the main VS Code window (ADR-0035, #366).
   - **Already in that worktree** (`git branch --show-current` is the ticket's branch): continue.
   - **In the main checkout (`main`):**
     1. Run `make worktree-prune`. It removes worktrees whose PR is merged and keeps the rest, with a line for each. Report those lines in one sentence.
     2. Look in `git worktree list --porcelain` for a worktree whose branch is `<area>/<n>-…`, or whose folder is named `ai-trainer-<n>`, wherever it is: `../ai-trainer-<n>`, `.worktrees/ai-trainer-<n>` (Codex) or Antigravity's folder.
        - If it isn't `../ai-trainer-<n>`, another agent made it: ask the owner once whether that agent's session is closed (ADR-0035 invariant 7). Stop if it isn't. Record the answer as a `decision:` line in that worktree's `state.md`, and don't ask again when the line is there.
        - Enter it with `EnterWorktree` (`path`, absolute). If it was listed as `detached`, a rebase probably stopped there: read `git status` and finish that first.
     3. Only when there is none:
        - if `make worktree` reports Postgres unreachable, run `docker compose up -d --wait db` and retry once;
        - run `make worktree issue=<n>`;
        - enter the printed path with `EnterWorktree`.
     4. If the ticket is `model:opus` or `risk:high` and the tab isn't on Opus, stop and ask the owner to run `/model opus`, then `/apply-ticket <n>` again. New tabs start on Sonnet, the default for every other ticket. For any other mismatch, say so in one line and carry on. A running tab can't switch its own model.
   - **Anywhere else:** stop and say where you are.
   - **Inside the worktree, keep shell commands plain and separate.** The session refuses compound commands it can't verify stay in the worktree (a heredoc chained with `gh` was refused at #366). Write files with the Write tool, then run the command on its own.
3. **Ground.** Read the current PRD's requirements the ticket cites, every referenced ADR and research document, the matching `.claude/rules/`, and the entry for the ticket's `area:` label in `.claude/skills/apply-ticket/references/area-branches.md`. Read by section, and read once. Everything you read is re-read on every later request of this session.
   - **PRD:** `grep -n '<ID>' docs/prd/<current>.md` for each cited requirement ID, then read only those ranges, not the whole PRD.
   - **ADR:** `grep -n '^## ' docs/adr/<file>` and read *Decision* and *Consequences* by line range. Read the whole ADR only when the ticket amends it.
   - Phase B runs in its own context and reads the code itself. Here, look only at the paths, signatures or short excerpts the plan needs, not whole implementation files.
   - Batch independent reads and read-only commands in one turn. Copy the binding lines into the plan with their file and line range, and quote from there instead of reading a document again. Use `Explore`, not `general-purpose`, for a broad search.

   If the ticket contradicts an Accepted ADR or the Approved PRD, or needs an undocumented decision, put a doc proposal into the plan — never code around it.
4. **Plan.** Write `.acceptance/<n>/plan.md`:
   - effort S / M / L;
   - the AC → test mapping, one named test per AC;
   - file-level steps and any docs to touch;
   - **UI: yes/no**. Yes when the diff will touch `src/ai_trainer/web/templates/`, `src/ai_trainer/web/static/`, a route that renders HTML, or runs `/implement-design`;
   - **Seed data**: when the change introduces new persisted data or reviewable UI state, plan to extend or add a `scripts/seed/` scenario/builder so `make seed s="<scenario>" open=1` can show it at the acceptance gate;
   - **Real run**: `Real run: <command, expected result, paths it exercises>` or `Real run: none — <reason>`. Required when the ticket changes tooling (`scripts/`, `deploy/`, the `Makefile`, a compose file, a hook) that, when run, drives a browser, Docker, ports, the network or a non-test database. A run that needs production, a release or paid model calls is `none — needs <which>` and keeps its existing owner gate. When the `Cost:` line puts the run over 2 minutes, add `; smoke: <command of 2 minutes or less, expected result>`.
   - **Cost**: `Cost: size <S|M|L>; code <n> new lines; tests <n> new lines; live runs <n>, <length each>; paid runs <n> calls, $<max USD>; owner pauses <n>; agent <n> min`, where the size is the issue's `size:` label. Budget: S 300 new code lines, M 800; at most one live run over 2 minutes. Helpers under `tests/` count as code; `test_*.py`, `conftest.py` and generated files don't. Over budget, add a `Smaller version:` paragraph saying what it leaves out, ACs included, with its own `Cost:` line within budget.
   - **Concurrency**: `Concurrency: lock order <order against account deletion>; failure <who learns of it>; shutdown <what it does to the write>` when the plan has a background write (one that can outlive the request or turn that started it, or that a worker or scheduled job makes) or a write to a table with a cascading foreign key. Otherwise `Concurrency: n/a — <reason>`.
   - **Module size**: `Module size: <module> <lines now> → <lines after>, <what moves where>` for each `src/` module the plan grows to 380 lines or more, within 20 of ADR-0003's limit of 400. A module exempt in `tests/unit/test_module_size.py` says `exempt` in place of a move. Otherwise `Module size: n/a — <reason>`.

   If the change touches `migrations/`, add a **data-safety** paragraph (ADR-0024): expand or contract, what happens to existing rows, and which backfill.

   Post the plan on the issue with `gh issue comment <n> --body-file .acceptance/<n>/plan.md`, so the owner can stop it later.
5. **Plan critic.** Spawn the `plan-critic` agent with the issue number, body and `size:` label, and the plan path. Pass `model: opus` when the ticket is `risk:high`; otherwise it runs on its default (Sonnet).
   - **PASS** → step 7.
   - **FAIL** → when the only failure is `4 Size: FAIL (budget)`, go to step 6 without a retry. Otherwise fix the failed items, a missing `Cost:` line or smaller version included, and run it once more. A second FAIL goes to the human plan gate with both verdicts.
6. **HUMAN GATE (plan)**, only when one of these holds:
   - the ticket is `risk:high`;
   - the critic failed twice;
   - the plan carries a doc proposal;
   - the plan carries a migration contract step, which needs the human's explicit yes (ADR-0024);
   - the size is L;
   - the plan is over budget.

   Use `AskUserQuestion`: Approve / Split / Request changes / Cancel, with the critic's verdict alongside. Over budget, show both versions with their `Cost:` lines and say in the question that Approve accepts the full plan at its stated cost and Request changes asks for the smaller version, unless the owner names other changes. For the smaller version, take the ACs it leaves out off the issue and offer them for `/create-tickets`, post it as the plan, run step 5 on it and bring it back to this gate, even after a PASS. No product code before Approve. On L or Split, stop and ask the user to run `/create-tickets` for the pieces.
7. **Start.** `gh issue edit <n> --add-label status:in-progress --remove-label status:todo`. Write `phase=A done` and every `decision:` line to `state.md`. This ends phase A.
8. **Phase B: build, one subagent.** Spawn one `general-purpose` Agent, with `description: "Phase B build #<n>"` and `model` set to the ticket's `model:` label (`sonnet` or `opus`). Wait for it; never run a second one alongside (ADR-0035 invariant 7). Its prompt gives only paths and rules, not file contents:
   - the worktree's absolute path and branch, to be checked with `git branch --show-current` before anything else;
   - `.acceptance/<n>/plan.md` and `state.md`, plus the issue number for `gh issue view <n> --json body`;
   - "Read `.claude/skills/run-tdd/SKILL.md` and `.claude/skills/coverage/SKILL.md` and follow them: one failing test per AC first, then implement against the docs only, then `/coverage`, ruff and mypy. Regenerate the OpenAPI snapshot if HTTP changed. For a designed screen, also follow `.claude/skills/implement-design/SKILL.md` steps 1–3; the parity check stays in phase C. Read the plan's cited ADR and PRD lines by range, never whole documents. Commit on the ticket branch, never on `main`; never push";
   - "Run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep`: a pipe hides the exit code, and the exit code is the evidence";
   - "If the plan contradicts a doc, needs a decision no doc records, or needs a prompt, model or router change (`/tune-prompt`), stop and return the question with the options. Don't guess";
   - "Finish by appending `phase=B done <UTC time>` to `state.md`, then return at most 350 words: the commits; for each AC, its test and the one-line failure that test gave before the implementation existed; the coverage, ruff and mypy results; and anything left open. If a test passed before its implementation, say so, since it doesn't prove the AC."
9. **Back in the tab.** Read the summary, not the diff. An AC whose test never failed first goes back to B. An open question from B becomes an `AskUserQuestion` card or an `/update-docs` proposal. Record the answer as a `decision:` line, then spawn B again with the same prompt plus the answer; it continues from its commits. `/tune-prompt` runs here in the tab. Phase C starts at step 10.
10. **Real run first**, only when the plan's `Real run:` line names a command: read `.claude/skills/apply-ticket/references/real-run.md` and run the command on committed code, before any reviewer is spawned. Save the output with the commit it ran on. Repeat it only when `git diff <that commit>..HEAD -- <its paths>` is not empty, whatever changed them (a review fix, the gate, the rebase). When the plan's `Cost:` line puts the run over 2 minutes, only its smoke command runs here, and the one full run waits for step 13.

    **Verify** every AC with evidence: test names, command output, a browser check for web tickets, the smoke run for llm tickets.
    - From here to the PR, run pytest, ruff, mypy and `make` checks without a pipe into `tail`, `head` or `grep`. A pipe hides the exit code, and the exit code is the evidence. Shorten output with flags (`-q --no-header --tb=short`) instead.
    - A visual/design check (`/implement-design`'s parity screenshots, or any other Playwright screenshot comparison) is never self-certified. Its screenshots are saved under `.acceptance/<n>/` and a human confirms the match at the acceptance gate (ADR-0019).
    - Then commit, write the diff with `git diff origin/main...HEAD > .acceptance/<n>/diff.patch` and the AC list to `.acceptance/<n>/acs.md`, and spawn **one** `ac-skeptic` agent with both paths. It tries to disprove each "this AC is done" claim from the diff and the AC text alone.
    - Fix every AC it successfully challenges. The challenge and its fix go in the PR body.
    - Commit each review fix before the next review starts, one commit per fix, with a message naming the finding. This covers step 11 too.
    - Run `make check-quick` after each review fix, step 11's included.
    - For every AC it answers `NEEDS RUN`, do that run now and keep its output for the PR's evidence table. It needs no code change.
11. **Automated review.** Run `/code-review medium` on the branch. Never pass `--comment`: agents post with the owner's token. Fix what holds. Record each finding with its outcome (fixed / not a bug, and why) for the PR body. For a UI ticket only, once the fixes are committed, append `reviewed=<commit>` (the current `HEAD`) to `state.md`.
12. **HUMAN GATE (acceptance)** — **UI tickets only** (the plan's `UI: yes`, or the diff touched templates, static files or a rendered route). A human tries the change before the PR opens (ADR-0001 invariant 10, ADR-0035 invariant 4). Never self-certify it. Read `.claude/skills/apply-ticket/references/ui-acceptance.md` now and follow all of it: serve this worktree on `make start`, write the step-by-step click-through script, list any screenshots, ask Pass / Fail / Blocked, loop until Pass, then do its *After Pass* check.

    **Non-UI tickets** skip this gate. They instead write an **Acceptance** section for the PR: each command a human can run, with its captured output.
13. **Finish**, all on the ticket branch:
    - If stack or workflow changed, run `/update-docs` so the doc change ships in the same PR.
    - If the ticket changed how to build, run or operate the app, update `README.md` and the `Makefile` in the same change (`.claude/rules/operability.md`).
    - `git fetch origin && git rebase origin/main`. This is the only rebase, before the first push.
    - Then:
      - `uv run alembic heads` must show one head;
      - regenerate the OpenAPI snapshot if HTTP changed;
      - repeat the real run if the rebase changed its paths, or do a long run's one full run (step 10);
      - `make check-quick`, then `make check`.
    - Commit with a message referencing `#<n>`, then `git push -u origin <area>/<n>-<slug>`.
    - `gh pr create --draft --base main --title "<issue title> (#<n>)" --body-file <file>`. Every number and every output in the body is pasted from a command run after the last code change, never written from memory; a claim with no run or test behind it is left out. The only exception is the real run's output, which stays valid until its paths change (step 10). The body holds:
      - the summary;
      - the AC → evidence table, with the run for each `NEEDS RUN` AC;
      - the plan critic's verdict (and the human plan answer, if asked);
      - the skeptic's challenges and their fixes;
      - the `/code-review` findings with their outcomes, and any `not-re-reviewed=` paths in `state.md`;
      - the real run's command, commit and output, if the plan names one (for a long run, the full run, never the smoke run), and any fix made after a failed full run, as not re-reviewed;
      - an **Acceptance** section: the script, the answer and any failed rounds for a UI ticket, or the commands and their output otherwise;
      - the data-safety paragraph with the squawk and upgrade-with-data results when `migrations/` changed (ADR-0024);
      - `Closes #<n>`.
    - `gh issue edit <n> --add-label status:in-review --remove-label status:in-progress`.
    - Report the PR URL. The owner reviews the draft PR on GitHub, marks it ready and merges it: that is the review gate (ADR-0035). Ask them to reply **"merged"** in this tab once it's merged. See **Cleanup** below.
    - **Suggest the next tickets, unasked.** Run `uv run python -m scripts.next_tickets` and present its output; add `--in-flight <n>` when GitHub doesn't show this ticket as `status:in-review` yet. It lists every ready, parallel-safe ticket against the work in flight by ADR-0035's rules (blockers, Proposed ADRs, shared `Touches` modules, concurrent migrations, ADR and PRD numbers), unblocking ones first, then smallest, each with its `model:` label. Don't read issue bodies to redo its work.
      - For each ticket give the line to paste: open a new Claude tab → pick <model> → `/apply-ticket <n>`.
      - When it lists none, pass on what blocks each ticket and name what the human can do (accept an ADR, merge a PR).
      - Never start one.
    - Append `phase=C done` to `state.md`.
    - Stop. Never merge the PR yourself, and never commit to, push to or merge into `main`.

## Cleanup (the owner replies "merged")

Read `.claude/skills/apply-ticket/references/worktree-cleanup.md` and follow it: check the PR is merged, leave the worktree, pull `main`, and prune.

## Anti-patterns

- Coding before the plan critic passes, or before the human plan gate when one is required.
- Working in the main checkout instead of the ticket's worktree.
- Asking the owner to open a new VS Code window, run `make worktree` or clean up by hand.
- Self-certifying the acceptance gate, or opening the PR of a UI ticket before that gate passes.
- An acceptance script that says "check the page works" instead of naming each click and its expected result.
- Opening a non-draft PR.
- Posting `/code-review` findings or per-thread replies as PR comments.
- Rebasing or force-pushing after the first push.
- Committing to, pushing to or merging into `main`; merging your own PR.
- Skipping the PRD or ADRs because the ticket "seems clear".
- Implementing blocked work.
- Silently changing the locked stack.
- Creating or pushing a tag, approving a deployment, or connecting to the production host (ADR-0023, ADR-0024).
