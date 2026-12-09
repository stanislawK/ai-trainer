---
name: apply-ticket
description: Only run when the user explicitly invokes /apply-ticket. Deliver one GitHub issue in its own worktree through the TDD delivery loop — plan checked by a critic (human plan gate when risky), tests first, implement against the docs, verify, acceptance gate for UI tickets, automated review, draft pull request. Supports --review to handle PR review comments.
---

# Apply ticket

Apply this to the issue number (and optional `--review` flag) the user asked for. Only run when explicitly requested by the user (it writes to GitHub and pushes branches).

Implements the delivery loop of ADR-0001 as amended by ADR-0035. If the user passed `--review`, skip to **Review mode** below.

**Phases (ADR-0035, amended 2026-11-07).** **A** is steps 1–7, in this session. **B** is steps 8–9, run as one subagent. **C** is steps 10–13, back in this session. B runs in a fresh subagent context so its file reads do not bloat the main session.
- **`.acceptance/<n>/state.md`** is the ticket's memory across sessions/compaction. Write it with `write_file`. Append a line per finished phase, `phase=<A|B|C> done <UTC time from date -u +%Y-%m-%dT%H:%M:%SZ>`, and a `decision:` line for every owner answer (plan gate, choice card, "don't touch X") and every gotcha the next phase needs.
- **Progress UI.** Track the three phases (Plan, Build, Verify & PR) with `update_steps` and finer-grained steps with `update_focus` so parallel ticket sessions show live status in Antigravity.
- **Model routing (ADR-0035).** Map ticket labels to `invoke_subagent`'s `Model` parameter: `risk:high` or `model:opus` → `"pro"` (or `"inherit"`); `risk:low` + `model:sonnet` → `"flash"` (unless the user explicitly asks to inherit).
- **Cross-vendor review (ADR-0035, 2026-12-09).** Because `invoke_subagent` only accepts same-vendor tier presets, this skill explicitly authorizes using `swarm` (`action: "models"`, `action: "add"`, `action: "kill"`) for two read-only review gates only: **Phase C `code-reviewer` on every ticket** and **Phase A `plan-critic` on `risk:high` tickets**. See **Cross-vendor review (`swarm`)** below for opposite-vendor selection, read-only guardrails, cleanup, and `invoke_subagent` fallback. Never use `swarm` for Phase B coding.
- **Resume.** After step 2, if `state.md` exists, read it with `plan.md` and go straight to the phase after the last `done` line. Never re-plan a ticket whose plan passed.

1. **Fetch.** `gh issue view <n> --json number,title,body,labels,state`. Stop if it is closed, if any `Blocked by #N` issue is still open (`gh issue view N --json state`), or if it names a non-issue blocker that still holds (an ADR still Proposed).
2. **Worktree.** The ticket runs in `../ai-trainer-<n>` on `<area>/<n>-<slug>`, with its own database `ai_trainer_wt<n>`. One session per ticket (ADR-0035, #366).
   - **Already in that worktree** (`git branch --show-current` is the ticket's branch): continue.
   - **In a fresh Antigravity worktree** (linked worktree whose root differs from the main checkout, not yet on `<area>/<n>-<slug>`):
     1. Run `make antigravity-worktree issue=<n>` (if it reports Postgres unreachable, run `docker compose up -d --wait db` and retry once). It switches this worktree onto `<area>/<n>-<slug>` from `origin/main`, writes `.env` pointing at `ai_trainer_wt<n>`, creates and migrates that database, and runs `uv sync`.
     2. Continue directly in this worktree—it is already your workspace root, so no `-C` / `--directory` flags are needed.
   - **In the main checkout (`main`):**
     1. Run `make worktree-prune`. It removes worktrees whose PR is merged and keeps the rest, with a line for each. Report those lines in one sentence.
     2. Check `git worktree list` for `../ai-trainer-<n>`.
     3. If it does not exist:
        - if `make worktree` reports Postgres unreachable, run `docker compose up -d --wait db` and retry once;
        - run `make worktree issue=<n>`.
     4. Operate inside the worktree's absolute path (`<worktree>`, i.e., `../ai-trainer-<n>`) for all file edits and shell commands. Because each `run_command` runs in a fresh shell (CWD does not persist), pass explicit directory flags (`git -C <worktree>`, `make -C <worktree>`, `uv --directory <worktree> run ...`) instead of bare commands (which would hit `main` and the main DB) or `cd <worktree> && ...` (which breaks prefix-matching approvals). Never edit files or commit in the main checkout on `main`.
     5. Note the ticket's `model:` / `risk:` label; if it is `risk:high`, flag that to the user before proceeding.
   - **Anywhere else:** stop and say where you are.
   - **Keep shell commands plain and separate.** Write files with `write_file` / `edit_file`, then run commands cleanly on their own.
3. **Ground.** Read the current PRD's requirements the ticket cites, every referenced ADR and research document, the matching `.agents/rules/`, and the area branch below. Read by section, and read once.
   - **PRD:** grep for each cited requirement ID in `docs/prd/<current>.md`, then read only those ranges, not the whole PRD.
   - **ADR:** grep for `^## ` in `docs/adr/<file>` and read *Decision* and *Consequences* by line range. Read the whole ADR only when the ticket amends it.
   - Batch independent reads and read-only commands in one turn. Copy the binding lines into the plan with their file and line range, and quote from there instead of reading a document again. Use the `research` subagent for broad searches.

   If the ticket contradicts an Accepted ADR or the Approved PRD, or needs an undocumented decision, put a doc proposal into the plan — never code around it.
4. **Plan.** Write `<worktree>/.acceptance/<n>/plan.md`:
   - effort S / M / L;
   - the AC → test mapping, one named test per AC;
   - file-level steps and any docs to touch;
   - **UI: yes/no**. Yes when the diff will touch `src/ai_trainer/web/templates/`, `src/ai_trainer/web/static/`, a route that renders HTML, or runs `/implement-design`.

   If the change touches `migrations/`, add a **data-safety** paragraph (ADR-0024): expand or contract, what happens to existing rows, and which backfill.

   Post the plan on the issue with `gh issue comment <n> --body-file <worktree>/.acceptance/<n>/plan.md`, so the owner can stop it later.
5. **Plan critic.**
   - **`risk:low`:** Invoke the `plan-critic` subagent (`invoke_subagent`, `TypeName: "plan-critic"`, `Model: "flash"`) with the issue number, issue body, and plan path (`<worktree>/.acceptance/<n>/plan.md`).
   - **`risk:high`:** Run `plan-critic` on a **cross-vendor `swarm` worker** (top tier of the opposite vendor via **Cross-vendor review (`swarm`)** below; roster name `plan-critic`, rubric `.agents/plugins/ai-trainer-agents/agents/plan-critic.md`, `workspace: "inherit"`), giving it the issue number, issue body, and `<worktree>/.acceptance/<n>/plan.md`. Kill the worker once its verdict arrives. Fall back to `invoke_subagent` (`TypeName: "plan-critic"`, `Model: "pro"`) if no opposite-vendor model is available or errors/hits quota.
   - **PASS** → step 7 (or step 6 when a human plan gate holds).
   - **FAIL** → fix the failed items and run it once more (for a cross-vendor re-check, use roster name `plan-critic-r2`). A second FAIL goes to the human plan gate with both verdicts.
   - Record the critic verdict and model used (cross-vendor model name or fallback reason) in `state.md`.
6. **HUMAN GATE (plan)**, only when one of these holds:
   - the ticket is `risk:high`;
   - the critic failed twice;
   - the plan carries a doc proposal;
   - the plan carries a migration contract step, which needs the human's explicit yes (ADR-0024);
   - the size is L.

   Write a user-facing Plan Artifact (`RequestFeedback: true`) containing the plan and the critic's verdict so the owner can review inline and click Proceed, and pair it with `ask_question`: Approve / Split / Request changes / Cancel. No product code before Approve. On L or Split, stop and ask the user to run `/create-tickets` for the pieces.
7. **Start.** `gh issue edit <n> --add-label status:in-progress --remove-label status:todo`. Write `phase=A done` and every `decision:` line to `state.md`. This ends phase A.
8. **Phase B: build, one subagent.** Invoke one `self` subagent (`invoke_subagent`, `TypeName: "self"`, `Role: "Phase B Builder"`, `Model: "pro"` for `model:opus`/`risk:high` else `"flash"`). Wait for it; never run a second one alongside (ADR-0035 invariant 7). Its prompt gives only paths and rules, not file contents:
   - the worktree's absolute path and branch, to be checked with `git -C <worktree> branch --show-current` before anything else;
   - `<worktree>/.acceptance/<n>/plan.md` and `state.md`, plus the issue number for `gh issue view <n> --json body`;
   - "Read `.agents/skills/run-tdd/SKILL.md` and `.agents/skills/coverage/SKILL.md` and follow them: one failing test per AC first, then implement against the docs only, then `/coverage`, ruff and mypy. Always pass `-C <worktree>` to `git`/`make` and `--directory <worktree>` to `uv` when not rooted in the worktree. Regenerate the OpenAPI snapshot if HTTP changed. For a designed screen, also follow `.agents/skills/implement-design/SKILL.md` steps 1–3; the parity check stays in phase C. Read the plan's cited ADR and PRD lines by range, never whole documents. Commit on the ticket branch inside the worktree, never on `main`; never push";
   - "If the plan contradicts a doc, needs a decision no doc records, or needs a prompt, model or router change (`/tune-prompt`), stop and return the question with the options. Don't guess";
   - "Finish by appending `phase=B done <UTC time>` to `state.md`, then return at most 300 words: the commits, the test that covers each AC, the coverage, ruff and mypy results, and anything left open."
9. **Back in the main session.** Read the summary, not the diff. An open question from B becomes an `ask_question` card or an `/update-docs` proposal. Record the answer as a `decision:` line, then continue phase B via `send_message` (or a new subagent with the same prompt plus the answer); it continues from its commits. `/tune-prompt` runs here in the main session. Phase C starts at step 10.
10. **Verify & automated review.** Verify every AC with evidence: test names, command output, a `browser` subagent check for ad-hoc web behavior, the smoke run for llm tickets.
    - **Ad-hoc web checks:** Delegate live UI behavior checks (rendering, HTMX swaps, forms, console/network errors) to Antigravity's built-in `browser` subagent (`invoke_subagent`, `TypeName: "browser"`). It runs in its own context so DOM snapshots don't bloat this session. Give it the start URL, exact interactions, and clear pass/fail criteria (seed a dev session first if needed).
    - **Design parity:** Visual parity checks (`/implement-design` step 5) still use Playwright MCP for exact viewports, clean cookie injection, computed-style probes, and saving PNGs under `<worktree>/.acceptance/<n>/parity/`. Parity is never self-certified; a human confirms the match at the acceptance gate (ADR-0019).
    - Then commit, write the diff with `git -C <worktree> diff origin/main...HEAD > <worktree>/.acceptance/<n>/diff.patch` and the AC list to `<worktree>/.acceptance/<n>/acs.md`, and run **`ac-skeptic`** and **`code-reviewer`** **in parallel**:
      - `ac-skeptic`: `invoke_subagent` (`TypeName: "ac-skeptic"`, `Model: "pro"` for `risk:high` else `"flash"`), read-only, trying to disprove each AC from `diff.patch` and `acs.md` alone.
      - `code-reviewer`: **cross-vendor `swarm` worker** (risk-tiered opposite vendor via **Cross-vendor review (`swarm`)** below; roster name `code-reviewer`, rubric `.agents/plugins/ai-trainer-agents/agents/code-reviewer.md`, `workspace: "inherit"`) performing the structured local diff review (bugs, security, tenancy, typing, ADR compliance) against `diff.patch` and `<worktree>`. Kill the worker immediately once its verdict arrives. Fall back to `invoke_subagent` (`TypeName: "code-reviewer"`, `Model: "pro"` for `risk:high` else `"flash"`) if no opposite-vendor model is available or errors/hits quota. Never post review findings directly as PR comments with the owner's token.
    - Fix every AC challenge and valid review finding, and record each with its outcome (fixed / not a bug, and why) plus the `code-reviewer` model used (cross-vendor or fallback) in `state.md` and for the PR body.
11. **HUMAN GATE (acceptance)** — **UI tickets only** (the plan's `UI: yes`, or the diff touched templates, static files or a rendered route). A human tries the change before the PR opens (ADR-0001 invariant 10, ADR-0035 invariant 4). Never self-certify it.
    - **Stack.** One `make start` serves one worktree at a time on :8000 (ADR-0035). The agent runs it (always passing `-C <worktree>` / `--directory <worktree>` when not rooted in the worktree).
      1. Run `make -C <worktree> stack-owner`. If it prints `other <path>`, ask with `ask_question` (Replace / Wait) before running `make -C <worktree> stop`. That stack is another session's acceptance gate.
      2. Run `make -C <worktree> start` as a background daemon task (`IsDaemon: true`). It serves this branch against `ai_trainer_wt<n>` and reloads code, templates and CSS live.
      3. Check `make -C <worktree> health` until it answers. Seed the dev user once per worktree database with `uv --directory <worktree> run python scripts/dev_session.py`.
      4. A new migration or dependency is picked up only at start, so restart the background task after one.
      5. If the ticket has parity screenshots under `<worktree>/.acceptance/<n>/parity/`, also start `make -C <worktree> design-studio` as a background daemon (`IsDaemon: true`) and wait for `http://127.0.0.1:8010/health` so `http://127.0.0.1:8010/compare/<n>` is live for interactive curtain-slider review.
      6. After the gate passes, run `make -C <worktree> stop` and kill both the `make start` and `make design-studio` daemon tasks via `manage_task` if still running.

      Never run `make up` alongside it: they use the same ports.
    - **Script.** In the gate message, write a numbered step-by-step click-through, one section per AC or behavior. Start it with "hard-reload first (⌘⇧R, or DevTools → Network → Disable cache)": the live CSS rebuild can leave the browser on a stale `app.css`. Each section gives:
      - the **account**: which one and how to get it into the needed state (an admin email from `ADMIN_EMAILS`, a second Google account left `pending`, or the seeded `scripts/dev_session.py` user, seeded once per worktree database);
      - the **start URL**, as a full `http://localhost:8000/…` link;
      - **each action** spelled out ("click *Continue with Google*", "type `…` in the composer and press Enter");
      - the **expected result** after each step, with the viewport (390×844 phone or desktop) and theme where layout matters.

      At least one section exercises an edge or error case from the AC.
    - **Screenshots.** When the ticket saved any under `<worktree>/.acceptance/<n>/parity/`:
      - ensure stitched side-by-side PNGs (`*-compare-<viewport>-<theme>.png`) exist via `uv --directory <worktree> run python -m scripts.design_studio stitch <worktree>/.acceptance/<n>/parity` (omit `--directory` if rooted in the worktree);
      - copy the stitched `*-compare-*.png` files into the conversation's artifact directory and present a user-facing Acceptance Artifact (`RequestFeedback: true`) containing a Markdown **Carousel** showing **Design (left) | Implementation (right)** per viewport and theme, with the probe table right beneath it (do **not** `read_file` those full-size PNGs into context);
      - include the live interactive curtain-slider comparison link `http://127.0.0.1:8010/compare/<n>` (served by `make design-studio`, optionally opened in the `browser` subagent) alongside clickable links to `<worktree>/.acceptance/<n>/parity/` and `open <worktree>/.acceptance/<n>` if the owner wants to browse in Finder.
    - **Ask.** Make one `ask_question` call with:
      - the click-through question: Pass / Fail / Blocked;
      - when screenshots exist, "Screenshots match the mock": Approve / Request changes.
    - **Loop.** On Fail, Blocked or Request changes, ask what went wrong if the answer doesn't say. Fix it in the main session when it's a few lines. For anything larger, spawn phase B again with the failure as its task (step 8). Then re-verify (step 10) and run this gate again with an updated script. Record every round.
    - Keep `.acceptance/<n>/` after the gate, and never commit it.

    **Non-UI tickets** skip this gate. They instead write an **Acceptance** section for the PR: each command a human can run, with its captured output.
12. **Re-review after acceptance fixes (if any).** If the acceptance gate loop modified code, regenerate `<worktree>/.acceptance/<n>/diff.patch` and re-run `ac-skeptic` (`invoke_subagent`) and `code-reviewer` (a fresh cross-vendor `swarm` worker, e.g., `name: "code-reviewer-r2"`, killed after reply, with the same fallback) in parallel against the updated `diff.patch` before finishing. Otherwise proceed directly to step 13 (both already ran in step 10).
13. **Finish**, all on the ticket branch (passing `-C <worktree>` / `--directory <worktree>` when not rooted in the worktree):
    - If stack or workflow changed, run `/update-docs` so the doc change ships in the same PR.
    - If the ticket changed how to build, run or operate the app, update `README.md` and the `Makefile` in the same change (`.agents/rules/operability.md`).
    - `git -C <worktree> fetch origin && git -C <worktree> rebase origin/main`. This is the only rebase, before the first push.
    - Then:
      - `uv --directory <worktree> run alembic heads` must show one head;
      - regenerate the OpenAPI snapshot if HTTP changed (`uv --directory <worktree> run python scripts/generate_openapi.py`);
      - `make -C <worktree> check`.
    - Commit with a message referencing `#<n>` (`git -C <worktree> commit ...`), then `git -C <worktree> push -u origin <area>/<n>-<slug>`.
    - `gh pr create --draft --base main --title "<issue title> (#<n>)" --body-file <file>`. The body holds:
      - the summary;
      - the AC → evidence table;
      - the plan critic's verdict and model (noting cross-vendor or fallback, plus the human plan answer if asked);
      - the skeptic's challenges and their fixes;
      - the local diff review findings with their outcomes and reviewer model (noting cross-vendor or fallback);
      - an **Acceptance** section: the script, the answer and any failed rounds for a UI ticket, or the commands and their output otherwise;
      - the data-safety paragraph with the squawk and upgrade-with-data results when `migrations/` changed (ADR-0024);
      - `Closes #<n>`.
    - `gh issue edit <n> --add-label status:in-review --remove-label status:in-progress`.
    - Report the PR URL. The owner reviews the draft PR on GitHub, marks it ready and merges it: that is the review gate (ADR-0035). Ask them to reply **"merged"** once it's merged. See **Cleanup** below.
    - **Suggest the next tickets, unasked.** Read-only:
      1. List the candidates with `gh issue list --state open --label status:todo --json number,title,labels,body`.
      2. List the work in flight with `gh issue list --state open --label status:in-progress` and `status:in-review`.
      3. A candidate is **ready** when every `Blocked by` issue is closed (`gh issue view N --json state`) and no non-issue blocker holds.
      4. It is **parallel-safe** when, compared with every ticket in flight:
         - its `Touches` line names no shared module;
         - it adds no migration while another in-flight ticket does;
         - neither takes an ADR or PRD number.
      5. List every ready, parallel-safe ticket, unblocking ones first, then smallest, with its `model:` label and one sentence of why (ADR-0035 routing), plus `/apply-ticket <n>`.

      When nothing is ready, say so, list what blocks each ticket, and name what the human can do (accept an ADR, merge a PR). Never start one.
    - Append `phase=C done` to `state.md`.
    - Stop. Never merge the PR yourself, and never commit to, push to or merge into `main`.

## Cleanup (the owner replies "merged")

1. Check `gh pr view <pr> --json state`. If it isn't `MERGED`, say its state and stop.
2. Back in the main checkout:
   - `git pull --ff-only` on `main`;
   - `make worktree-prune`, which removes this worktree, `ai_trainer_wt<n>` and the branch.
3. Report what was removed.

A session closed before this step loses nothing. The next `/apply-ticket` run prunes merged worktrees first (step 2).

## Review mode (`/apply-ticket <n> --review`)

Run after the owner left review comments on the PR. Operate in the ticket's worktree (`../ai-trainer-<n>`), as in step 2.

1. Find the PR with `gh pr list --head <area>/<n>-<slug> --json number,url`. Read its conversation with `gh pr view <pr> --comments`, and its inline threads with `gh api repos/{owner}/{repo}/pulls/<pr>/comments`.
2. List each comment with what you'll do about it.
   - An ambiguous one becomes an `ask_question` choice card.
   - One that asks for a decision no doc records becomes an `/update-docs` proposal.
3. Fix with `/run-tdd`, then `/coverage`, ruff and mypy.
4. `git -C <worktree> fetch origin && git -C <worktree> merge origin/main`. **Never rebase after the first push**: that would need a force push, which is denied (ADR-0035). Then:
   - `uv --directory <worktree> run alembic heads` must show one head;
   - regenerate the OpenAPI snapshot if HTTP changed;
   - run `make -C <worktree> check`;
   - re-run the acceptance gate if a UI behavior changed.
5. Commit referencing `#<n>` (`git -C <worktree> commit ...`) and `git -C <worktree> push`.
6. Post **one** summary comment with `gh pr comment <pr> --body-file <file>`: each thread, what changed (commit SHA) or why not. Don't reply thread by thread; the comments would appear as the owner's.

## Cross-vendor review (`swarm`)

Used by step 5 (`plan-critic` on `risk:high`), step 10 (`code-reviewer` on every ticket), and step 12 (re-review after acceptance fixes).

1. **Discover models.** Call `swarm(action="models")` (and retry with `all: true` if the suggested list has no model from another vendor).
2. **Pick opposite vendor by risk tier.** Compare against this session's current model vendor (e.g., Gemini vs Claude):
   - **`risk:high`:** top reasoning/pro tier of the opposite vendor (e.g., if running on Gemini → Claude Opus; if running on Claude → Gemini Pro).
   - **`risk:low`:** standard/mid tier of the opposite vendor (e.g., if running on Gemini → Claude Sonnet; if running on Claude → Gemini Flash or Pro).
   - If another non-matching vendor is available when the primary opposite vendor is missing, pick its matching tier.
3. **Fallback.** If no model from a different vendor is available, or if spawning/running the worker fails (quota, capacity, unavailability), fall back immediately to `invoke_subagent` (`TypeName: "code-reviewer"` or `"plan-critic"`, `Model: "pro"` for `risk:high` else `"flash"`) and record the fallback reason. Never block a ticket waiting on cross-vendor capacity.
4. **Spawn read-only worker.** Call `swarm(action="add")` with:
   - `name`: `plan-critic` / `code-reviewer` (append `-r2`, `-r3` on re-runs after a killed worker);
   - `model`: the exact model name chosen in step 2;
   - `workspace: "inherit"` (reads the same worktree without cloning);
   - `brief`: self-contained instructions (the worker starts fresh with no conversation history):
     - **Hard read-only guardrail:** *"You are a strictly read-only reviewer. Do NOT edit or write files, do NOT run mutating commands, and do NOT post GitHub/PR comments."*
     - **Canonical rubric:** *"First read `<worktree>/.agents/plugins/ai-trainer-agents/agents/<code-reviewer|plan-critic>.md` and follow its rules and exact reply format."*
     - **Inputs:** exact absolute paths (`<worktree>/.acceptance/<n>/diff.patch` and `<worktree>` for `code-reviewer`; issue `#<n>`, the issue body, and `<worktree>/.acceptance/<n>/plan.md` for `plan-critic`).
     - **Completion:** *"Inspect any referenced repo/ADR/rule files needed to verify suspected issues, then reply to `@coordinator` on the board in the rubric's exact format and stop."*
5. **Collect & kill.** Wait for the worker's reply (in Phase C, run `ac-skeptic` via `invoke_subagent` in parallel while waiting). As soon as the verdict arrives, call `swarm(action="kill", name="<worker-name>")` so no review worker lingers.
6. **Record provenance.** Log `reviewer=<role> model=<chosen model or fallback(...)>` in `<worktree>/.acceptance/<n>/state.md` and include the model in the draft PR body.

## Area branches

- **backend** — layering (ADR-0003), user scoping (ADR-0004), migrations; use `/add-endpoint` for HTTP routes.
- **web** — htmx 4 + daisyUI (ADR-0012, ADR-0019). Design tickets run `/design-screen` (whose mandatory 2–3 options gate and final approval gate satisfy the human design gate before the PR opens). Implementation tickets build designed screens from their mock (`docs/design/mocks/` or `.designs/claude-archive/`) with `/implement-design`, whose Playwright parity screenshots (390×844 and 1440×900, dark and light) are saved under `.acceptance/<n>/parity/`, stitched into `*-compare-*.png` side-by-side composites (`scripts/design_studio.py stitch`), and confirmed by a human at the acceptance gate (presented in a Carousel artifact plus `http://127.0.0.1:8010/compare/<n>`), not by the agent's own read of them. Don't `read_file` those full-size PNGs into context. Check with the computed-style probes, and look only at a downscaled pair the probes can't explain (`/implement-design` step 5). Verify other UI behavior ad hoc with Antigravity's built-in `browser` subagent (`invoke_subagent`, `TypeName: "browser"`) against the running app; add a pytest-playwright spec under `tests/e2e/` only for a flow critical enough to guard against regression forever, not by default (ADR-0013).
- **llm** — templates and evals (ADR-0008, ADR-0034); `TestModel` in tests; the smoke run is evidence.
- **knowledge** — ADR-0011; ingestion details follow ADR-0036.
- **e2e** — committed specs against the running compose stack; external services mocked at the API boundary; signed-in pages through the seeded session from `scripts/dev_session.py`; behavior, not pixels.
- **infra** — compose, Dockerfile, CI; verify with `make start` / `docker compose up` and a CI run; the Acceptance section is the commands and their output.
- **docs** — `/update-docs`; no code.

If the area label doesn't match the work, say so in the plan and ask.

## Anti-patterns

- Coding before the plan critic passes, or before the human plan gate when one is required.
- Working in the main checkout instead of the ticket's worktree.
- Asking the owner to run `make worktree` or clean up by hand.
- Self-certifying the acceptance gate, or opening the PR of a UI ticket before that gate passes.
- An acceptance script that says "check the page works" instead of naming each click and its expected result.
- Opening a non-draft PR.
- Posting per-thread review replies as PR comments.
- Rebasing or force-pushing after the first push.
- Committing to, pushing to or merging into `main`; merging your own PR.
- Skipping the PRD or ADRs because the ticket "seems clear".
- Implementing blocked work.
- Silently changing the locked stack.
- Creating or pushing a tag, approving a deployment, or connecting to the production host (ADR-0023, ADR-0024).
- Leaving a cross-vendor review `swarm` worker alive after collecting its verdict, or using `swarm` to split Phase B implementation across concurrent workers (ADR-0035 invariant 7).
