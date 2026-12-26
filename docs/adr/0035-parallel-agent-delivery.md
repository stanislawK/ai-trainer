# ADR 0035 — Parallel agent delivery

| | |
|---|---|
| Status | Accepted |
| Date | 2026-10-30 |
| Related | PRD-0009 (G12, G13), ADR-0001 (supersedes invariants 4 and 10 and the three-gate loop in part), ADR-0013, ADR-0019 (the parity gate stays for UI tickets), ADR-0023, ADR-0024 (the contract yes stays a human plan gate) |

## Context

ADR-0001 runs every ticket through three blocking human gates in chat: plan, acceptance and review. Every ticket also shares one checkout, one `make start` stack and one Postgres database, which tests use too. So only one agent works at a time.

Baseline, 2026-10-30, from the session transcripts (`~/.claude/projects/…/*.jsonl`, `usage` per message):

| Ticket | Model | Session start → commit | Main session tokens (new / cache read / out) | Subagent tokens (new / cache read / out) |
|---|---|---|---|---|
| #333 | Opus | 8 min | 55k / 1.39M / 12k | 90k / 297k / 3k |
| #331 | Opus | 9 min | 86k / 2.44M / 25k | 164k / 991k / 11k |
| #310 | Sonnet | 7 min | 68k / 2.39M / 21k | 155k / 565k / 13k |
| #346 | Sonnet | 7 min | 76k / 1.90M / 19k | 71k / 310k / 3k |
| #329 | Sonnet | 6 min | 59k / 1.62M / 13k | 97k / 451k / 6k |
| #326 | Sonnet | 6 min | 51k / 1.21M / 10k | 88k / 247k / 5k |

All six are S-sized refactors. Agent time is short. Sessions left open across the owner's breaks ran for hours instead: #319 22.7 h, #325 4.2 h. So throughput is limited by the owner being needed in a serial chain, not by the agent.

Anthropic's guidance points the same way:
- Parallelize independent tasks, not one tightly coupled task. Most coding has "fewer truly parallelizable tasks than research" ([multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)).
- Route by difficulty: small models for easy inputs ([building effective agents](https://www.anthropic.com/research/building-effective-agents)).
- Give unattended work a pass/fail check, and have a person approve the result at the end ([Claude Code best practices](https://code.claude.com/docs/en/best-practices)).

The owner works in the Claude Code VS Code extension. A tab can move its session into an existing git worktree with `EnterWorktree`. So one ticket means one git worktree, run from one Claude tab in the main window (amended 2026-10-31, #366).

## Decision

**Routing.** `/create-tickets` gives every ticket two labels, and the next-ticket suggestion repeats them.
- `model:sonnet` or `model:opus`:
  - **Opus** for `risk:high`, size M across three or more modules, a new sport plugin, a cross-cutting refactor, or `/tune-prompt` work;
  - **Sonnet** for everything else.
- `risk:low` or `risk:high`. `risk:high` is any ticket touching:
  - `migrations/`;
  - auth or sessions, admin rights, or tenancy;
  - an ADR or PRD change;
  - the router, the decision gateway, or a prompt or model setting;
  - deploy or release;
  - `.claude/settings.json` or `.claude/hooks/`.

**Plan step.**
1. The agent writes `.acceptance/<n>/plan.md` and posts it as an issue comment, so the owner can stop it later.
2. A read-only `plan-critic` subagent (`.claude/agents/`) reviews it: Sonnet by default, Opus for `risk:high` (in Antigravity, `risk:high` uses a cross-vendor `swarm` worker; amended 2026-12-09, see Consequences). It answers PASS only when this closed checklist holds:
   - every AC maps to a named test;
   - the cited ADRs and the `CLAUDE.md` non-negotiables hold;
   - a data-safety paragraph is present when `migrations/` is touched, and the plan has a `Concurrency:` line (item 7);
   - the size is at most M, and the plan has a `Cost:` line within budget (item 6) and a `Module size:` line (item 8);
   - no undocumented decision is made.
3. One re-check is allowed after a fix. A plan whose only failure is the budget goes straight to the human plan gate.
4. The human plan gate (ADR-0001) remains for:
   - `risk:high`;
   - a second failed check;
   - a plan over budget, shown with its smaller version;
   - a doc conflict;
   - any migration contract step (ADR-0024).
5. Every full-delivery plan carries a `Real run:` line: a command, its expected result and the paths it exercises, or `none` with a reason. A command is required when the ticket changes tooling that, when run, drives a browser, Docker, ports, the network or a non-test database. A run that needs production, a release or paid model calls is `none` and keeps its own owner gate. A run the `Cost:` line puts over 2 minutes also names a smoke command of 2 minutes or less (amended 2026-12-23, see Consequences).
6. Every full-delivery plan carries a `Cost:` line: size (the issue's `size:` label), new code lines, new test lines, live runs with their length, paid model runs in calls and USD (amended 2026-12-26, see Consequences), owner pauses and agent minutes. Budget: S 300 new code lines, M 800; at most one live run over 2 minutes. Helpers under `tests/` count as code; `test_*.py`, `conftest.py` and generated files don't. A plan over budget adds a `Smaller version:` paragraph saying what it leaves out, with its own `Cost:` line within budget (amended 2026-12-23, see Consequences).
7. Every full-delivery plan carries a `Concurrency:` line: `Concurrency: lock order <order against account deletion>; failure <who learns of it>; shutdown <what it does to the write>` when the plan has a background write (one that can outlive the request or turn that started it, or that a worker or scheduled job makes) or a write to a table with a cascading foreign key. Otherwise `Concurrency: n/a — <reason>`. (Amended 2026-12-24, see Consequences.)
8. Every full-delivery plan carries a `Module size:` line: `Module size: <module> <lines now> → <lines after>, <what moves where>` for each `src/` module the plan grows to 380 lines or more, within 20 of ADR-0003's limit of 400. A module exempt in `tests/unit/test_module_size.py` says `exempt` in place of a move. Otherwise `Module size: n/a — <reason>`. (Amended 2026-12-24, see Consequences.)

**Phases (amended 2026-11-07, see Consequences).** `/apply-ticket` runs a ticket in three phases. `.acceptance/<n>/state.md` records each finished phase, plus every answer the owner gave and every decision made in chat, so a `/clear` or a closed tab loses nothing and `/apply-ticket <n>` resumes from the next phase.
- **A, plan:** fetch, worktree, ground, plan, critic and plan gate, in the ticket's tab. Grounding reads by section: the PRD requirements the ticket cites, and the cited ADRs' Decision and Consequences. A whole ADR is read only when the ticket amends it.
- **B, build:** tests first, implementation, coverage, lint, type check, commit. It runs as one subagent on the ticket's `model:` label while the tab waits, starting from `plan.md` and `state.md` alone. When it needs a decision, it returns the question to the tab instead of guessing. (In Antigravity, tiny `risk:low` non-UI tickets may fast-track in-session when cheaper than a subagent cold start; amended 2026-12-09, see Consequences.)
- **C, verify and PR:** the real run when the plan names one (only its smoke run when it is over 2 minutes; the full run follows the rebase), evidence, skeptic, `/code-review`, the acceptance gate (UI tickets only) and the draft PR, back in the tab (order amended 2026-12-23, see Consequences).

New tabs start on Sonnet, and a `model:opus` ticket stops until its tab runs on Opus. Agents don't read parity screenshots into context. They check with computed-style probes, and look only at a downscaled pair the probes can't explain. The human still confirms parity (ADR-0019).

**Acceptance step.**
- **Tickets that change what a person sees** (templates, static files, a rendered route, `/implement-design`) keep ADR-0001's acceptance gate unchanged, including ADR-0019's parity screenshots. How its "goes back to step 8" applies after a failed round is stated under *Review step* (amended 2026-12-23).
- **Every other ticket** skips the gate. The PR's Acceptance section gives each command with its captured output.

**Review step.** Before the first push:
1. One read-only `ac-skeptic` subagent checks every AC against `.acceptance/<n>/diff.patch`.
2. `/code-review medium` runs locally, with no `--comment`. Agents use the owner's token, so comments would appear as the owner's. In Claude Code it runs before the UI acceptance gate (amended 2026-12-23). (In Antigravity, Phase C runs a combined two-pass cross-vendor `swarm` review — AC skepticism + `code-reviewer` — on `risk:low`, and separate parallel `ac-skeptic` + cross-vendor `code-reviewer` on `risk:high`; amended 2026-12-09, see Consequences.)
3. Rebase on `origin/main`, check `uv run alembic heads` shows one head, regenerate the OpenAPI snapshot, do the full run of a real run over 2 minutes (amended 2026-12-23), and run the full checks.
4. Then push and open a **draft** PR. Its body holds the AC → evidence table, the critic verdict, every finding with its outcome, and the Acceptance section.

Around those steps (amended 2026-12-23, see Consequences):
- **Real run.** It runs on committed code before any reviewer starts, and repeats only when the paths it exercises change. When it is over 2 minutes, that applies to its smoke run, and one full run follows the reviews and the rebase. A run the owner takes part in replaces the full run. A fix made after a failed full run is not re-reviewed, and the PR names it; one that changes what a person sees returns to the acceptance gate and its review rules.
- **Fix commits.** Each review fix is its own commit, made before the next review starts.
- **A failed acceptance round.** The agent fixes, commits and re-verifies every AC the fix can affect with fresh evidence, then runs the gate again. In Claude Code it doesn't repeat the skeptic or `/code-review` each round.
- **Code changed at the gate.** In Claude Code it gets one more `/code-review medium` after Pass, on the changed paths. A fix from that review returns to the gate. This happens once per ticket; code the owner asks for later is named in the PR as not re-reviewed.

After the first push:
- Update from `origin/main` by merging, never by rebasing (no force push).
- Handle PR comments with `/apply-ticket <n> --review`, which posts one summary comment.
- The owner's review of the draft PR is the review gate: they mark it ready and merge it.

**Parallel lanes.**
- **One ticket per tab:** `/apply-ticket <n>`, started in a Claude tab of the main window, enters the ticket's worktree with `EnterWorktree` wherever `git worktree list` shows it, or creates `../ai-trainer-<n>` with `make worktree issue=<n>` when there is none. If another agent made the worktree, Claude first asks the owner once whether that session is closed (invariant 7; amended 2026-12-23). When the owner replies "merged", the agent leaves the worktree and runs `make worktree-prune`. Every run also prunes worktrees whose PR is merged first.
- **One database per worktree:** each worktree has its own `ai_trainer_wt<n>`, used by its `make start`, and `ai_trainer_wt<n>_test` beside it, used by its tests (ADR-0013). Removing the worktree drops both (amended 2026-12-23, #878, at the owner's direction).
- **The shared stack:** the compose project is pinned to `ai-trainer`, so one `make start` serves one worktree at a time on :8000.

### Invariants

1. Only a human merges into `main`. Agents never commit on `main`, push to it, force-push, or run `gh pr merge`. Branch rules, deny rules and the guard hook all enforce this.
2. An agent opens a PR without waiting for a human only as a draft, and only after the skeptic, `/code-review` and the full checks have run.
3. A `risk:high` ticket, a migration contract step and a doc conflict always reach the human plan gate.
4. A ticket that changes what a person sees never reaches its PR without the human acceptance gate (ADR-0001 invariant 10, ADR-0019).
5. At most one ticket that adds a migration is in flight at a time. ADR and PRD numbers are taken only on `docs/*` branches.
6. A worktree's `make start` uses that worktree's own `ai_trainer_wt<n>` and its tests use `ai_trainer_wt<n>_test`, never another checkout's (amended 2026-12-23, #878).
7. One ticket is never split across concurrent agents; parallelism is between tickets. Its build phase may run as one subagent while the ticket's tab waits (amended 2026-11-07), and Phase C may run read-only verification (`ac-skeptic` and `code-reviewer`) concurrently after Phase B commits (amended 2026-12-09).

## Alternatives considered

- **Drop the plan gate outright:** the reviewer can't judge intent, and Anthropic says human review stays necessary for fit with the wider system ([building effective agents](https://www.anthropic.com/research/building-effective-agents)). Posting the plan to the issue keeps an asynchronous veto.
- **Open-ended evaluator-optimizer critic:** "a reviewer that's asked to find problems will always find *something*" ([best practices](https://code.claude.com/docs/en/best-practices)). A closed checklist with a PASS rule is used instead.
- **Agents as Claude Code teammates, or headless `claude -p` fan-out:** both are CLI-first, and teammates have no worktree isolation ([agent teams](https://code.claude.com/docs/en/agent-teams)). The owner works in the VS Code extension.
- **Creating worktrees through the extension (`EnterWorktree` with a `name`, subagent `isolation: worktree`):** they branch under generated names and can't create the database without a `WorktreeCreate` hook, and that hook disables `.worktreeinclude` ([worktrees](https://code.claude.com/docs/en/worktrees)). Entering a worktree that `make worktree` made (`EnterWorktree` with a `path`) is the chosen path, since #366.
- **A port and database offset per worktree for the whole stack:** Google OAuth admits only `http://localhost:8000/auth/callback`. One shared :8000 stack, served to one worktree at a time, keeps sign-in working.

## Consequences

**Rollout, one merge at a time.** Each step needs the one before it to have merged. The skill text changes last, so it never asks for tooling that hasn't shipped yet.
1. #350 adds the local guard: deny rules and the hook.
2. This ADR is accepted.
3. #351 adds `make worktree`, the pinned compose name, `APP_DB_NAME`, and the ignore files.
4. A docs PR edits `apply-ticket`, `create-tickets`, `implement-design`, `tune-prompt`, `rules/web.md`, `rules/llm.md`, `docs/templates/ticket.md`, `.claude/skills/README.md` and `CLAUDE.md`, and adds `.claude/agents/plan-critic.md` and `ac-skeptic.md`.
5. A two-ticket dry run, then an allowlist covering only the permission prompts that actually came up.

**Propagation.** ADR-0001 invariant 3 normally wants that propagation in this change. It is deferred to step 4 at the owner's direction (plan approved 2026-10-30), because the new `apply-ticket` would otherwise require `make worktree` before step 3 ships it. Until then `CLAUDE.md` lists this ADR as Proposed, and the ADR-0001 gates still apply.

**Guards that already exist.** `main` was hardened in #215 (ADR-0023): direct pushes are refused, and the only bypass is "for pull requests only". Agents can't read rulesets or branch protection, because the guard hook denies those APIs. The owner checks the rule.

**Claude Code facts this rests on**, read 2026-10-30:
- Auto mode allows pushes to the default branch and blocks force pushes ([permission modes](https://code.claude.com/docs/en/permission-modes)).
- Deny rules apply in every mode ([permissions](https://code.claude.com/docs/en/permissions)).
- Subagent frontmatter supports `tools`, `model` and `omitClaudeMd` (v2.1.271+) ([subagents](https://code.claude.com/docs/en/sub-agents)).

**Flagged.** Whether agents in the VS Code extension start in auto mode depends on the owner's user settings. Step 5 records the prompts that actually come up.

**Amended 2026-10-31 at the owner's direction (#366): one Claude tab per ticket, not one window.**
- **Why.** The owner tried the window-per-worktree flow on the CI tickets (#357, #358). Each ticket needed a `make` command, a new window, the trust prompt, enabling the extension, its permissions, a second `/apply-ticket`, and cleanup by hand: more manual work than before ADR-0035.
- **What changed.** `EnterWorktree` with a `path` moves a running tab into an existing worktree. It was tested in the extension on 2026-10-31: no approval prompt, and the guard hook still denied `git push origin HEAD:main` from inside. So `/apply-ticket` now creates or enters the worktree itself and cleans up after the merge.
- **New commands.** `make worktree` no longer opens VS Code. `make worktree-prune` removes merged worktrees with their database and branch. `make stack-owner` tells the acceptance gate whether `make start` already serves another tab's checkout.
- **Gotcha.** A session inside a worktree refuses compound shell commands it can't prove stay inside it, so `apply-ticket` runs plain commands and writes files with the Write tool.

**Measuring.** After step 5, compare tickets with the table above, using the same transcript sums plus time from `status:in-progress` to the PR opening.

**Amended 2026-11-07 at the owner's direction: phased tickets, to cut agent usage.**
- **Why.** The owner's Claude usage limit ran out before a week's tickets were done. The transcripts of 2026-10-31 to 2026-11-07 (69 ticket and main tabs, 137 subagent runs, summed with `~/.claude/scripts/claude_usage.py`) show the cost is session length times context size:
  - a ticket tab ran 150–356 requests, and its context grew from 56k to 400–600k tokens, because the 1M window never compacted;
  - cache re-reads were about 95% of tokens, and still about 70% when weighted at API prices (cache read 0.1× input, output 5×). How the subscription limit weights them isn't published;
  - the worst tabs (#423, #429, #462) used 86–102M tokens each;
  - context grew from 187 parity PNGs read into it, from whole-ADR re-reads (ADR-0036 was read 7 times in one tab), and from long test output;
  - the user-level default model was Opus, so `model:sonnet` tickets often ran on Opus, and so did `/code-review`'s reviewers.
- **What changed.** The **Phases** paragraph and invariant 7 above.
  - `.claude/settings.json` compacts at 250k (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`) and gives subagents without a model of their own Sonnet (`CLAUDE_CODE_SUBAGENT_MODEL`). An explicit `model` and an agent's frontmatter still win, so the risk:high critic keeps Opus.
  - `run-tdd` and `coverage` print short output and never pipe it through `tail`, which would hide the exit code.
  - `create-tickets` splits a ticket with more than 5 AC or more than 5 modules on its Touches line, since a long session costs more per request.
- **Every gate stays.** These are unchanged: the plan critic, the human plan gate, tests first with 100% coverage on touched modules, the skeptic, `/code-review medium`, the acceptance gate with parity, and the draft PR.
- **Claude Code facts this rests on**, read 2026-11-07:
  - [env vars](https://code.claude.com/docs/en/env-vars.md): `CLAUDE_CODE_AUTO_COMPACT_WINDOW` (100000–1000000 tokens), `CLAUDE_CODE_SUBAGENT_MODEL`;
  - [subagents](https://code.claude.com/docs/en/sub-agents.md#choose-a-model): model resolution order, Agent `model` parameter, then frontmatter, then the variable, then the main model;
  - [settings](https://code.claude.com/docs/en/settings.md): `model` is the initial choice for a new session.
- **Flagged.**
  - The docs don't say whether `/code-review` sets its reviewers' model itself. The next tickets' transcripts show it.
  - Compaction summaries lose detail. If a phase compacts often, raise the window before anything else.
- **Measuring.** Compare the next 2–3 tickets with #455–#463, on two sets of numbers. If quality drops, move the build back to Opus first, then raise the compaction window.
  - **Usage:** `python3 -I ~/.claude/scripts/claude_usage.py --since <date>`. Context per phase should stay under ~200k, and weighted tokens per ticket should fall by at least 35%.
  - **Quality:** the critic's first-pass rate, the skeptic's and `/code-review`'s findings, the owner's review comments per PR, and re-opened ACs.

**Amended 2026-12-09 at the owner's direction: cross-vendor review in Antigravity.**
- **Why.** Models from the same vendor share blind spots and coding habits, for the same reason ADR-0009 separates `EVAL_JUDGE_MODEL` from the model under test. Claude Code runs only Claude models, so `.claude/` stays unchanged; Antigravity has access to models from multiple vendors (e.g., Gemini and Claude), letting a different model family review high-leverage gates without slowing down Phase B's TDD loop.
- **What changed (Antigravity `.agents/` only; `.claude/` and `CLAUDE.md` unchanged).**
  - **Phase C `code-reviewer`** runs on a cross-vendor model for every ticket, in parallel with the same-vendor `ac-skeptic` subagent.
  - **Phase A `plan-critic`** runs on a cross-vendor model for `risk:high` tickets (`risk:low` stays a fast same-vendor `plan-critic` subagent).
  - **Model routing.** The coordinator inspects `swarm(action="models")` dynamically and picks a model from a **different vendor** than its own session, tiered by risk (`risk:high` → top reasoning/pro tier of the opposite vendor, e.g., Claude Opus when on Gemini or Gemini Pro when on Claude; `risk:low` → standard tier of the opposite vendor, e.g., Claude Sonnet when on Gemini or Gemini Flash/Pro when on Claude).
  - **Fallback & provenance.** If no opposite-vendor model is listed or the worker fails due to quota/capacity, `/apply-ticket` falls back immediately to `invoke_subagent` (`code-reviewer` or `plan-critic`, `Model: "pro"` for `risk:high` else `"flash"`). The reviewer model (cross-vendor or fallback reason) is recorded in `.acceptance/<n>/state.md` and the draft PR body.
- **Tooling constraint & guardrails.** In Antigravity, `invoke_subagent` and `run_workflow` accept only same-vendor tier presets (`inherit`, `flash_lite`, `flash`, `pro`), whereas `swarm` (`action: "models"`, `action: "add"`, `action: "kill"`) accepts an explicit model name and permits skills to invoke it. Because `swarm` spawns a general worker rather than a tool-restricted custom subagent, `/apply-ticket` enforces read-only discipline in the worker's `brief` (no file edits, no mutating commands, no PR comments), passes `workspace: "inherit"` so it reads the ticket worktree directly, points it at the canonical rubric file (`.agents/plugins/ai-trainer-agents/agents/code-reviewer.md` or `plan-critic.md`) as the single source of truth, and calls `swarm(action="kill")` immediately after collecting the verdict.
- **Every gate stays.** Plan critic, human plan gate, TDD with 100% coverage on touched modules, AC skeptic, local diff review, acceptance gate with parity for UI tickets, and draft PRs are unchanged.

**Amended 2026-12-09 at the owner's direction: Antigravity usage-efficiency trims (preserving #720 cross-vendor review).**
- **Why.** Running Antigravity `/apply-ticket` sessions on Gemini 4 Neon (High) depleted the owner's weekly usage allowance after only a few tickets. Four repo-side multipliers compounded the burn: a 24 KB `AGENTS.md` loaded on every turn of every agent/subagent/`swarm` worker, a 26 KB `apply-ticket/SKILL.md` carrying conditional sections on every run, Step 13 dumping all open GitHub issue bodies into peak end-of-session context, and spawning two separate Phase C reviewers on `risk:low` tickets.
- **What changed (Antigravity `.agents/`, `AGENTS.md`, and shared `scripts/next_tickets.py`; `.claude/` and `CLAUDE.md` unchanged; #720's `risk:high` cross-vendor `plan-critic` unchanged).**
  - **Slimmed `AGENTS.md` + `docs/COMMANDS.md`.** Moved the full CLI/ops command catalog to `docs/COMMANDS.md`, condensed the ADR summary (pointing to `docs/adr/README.md`), and trimmed historical PRD status, keeping every *Non-negotiable* verbatim. Cuts ~4k tokens from the base context of every turn across all agents and `swarm` workers.
  - **Split `.agents/skills/apply-ticket/SKILL.md` into core + `references/`.** Moved `--review`, UI acceptance/parity, worktree fallback/cleanup, cross-vendor `swarm` details, and area branches into on-demand files under `.agents/skills/apply-ticket/references/`.
  - **Deterministic `scripts/next_tickets.py` (`make next-tickets`).** Replaces Step 13's peak-context LLM issue scan with one `gh issue list` call parsed locally against ADR-0035's blocker, `Proposed` ADR, `Touches`, migration, and ADR/PRD numbering rules.
  - **Combined two-pass Phase C review on `risk:low`.** On `risk:low` tickets, the single cross-vendor `swarm` worker (opposite vendor standard tier, with `invoke_subagent` `"flash"` fallback) executes both Pass 1 (AC skepticism against `acs.md` + `diff.patch`) and Pass 2 (`code-reviewer`) in one read-only run using `.agents/plugins/ai-trainer-agents/agents/code-reviewer.md`, eliminating a duplicate subagent spawn and duplicate `diff.patch` / `AGENTS.md` reads. On `risk:high`, `ac-skeptic` (`Model: "pro"`) and cross-vendor `code-reviewer` (top tier) remain separate parallel runs.
  - **Guarded Phase B fast-track & minimal Phase A reads.** Phase A avoids reading full implementation files that Phase B will re-read. Phase B may run in-session only when a ticket is `risk:low`, non-UI, ≤3 ACs, ≤2 touched modules *and* either the main session is on a fast/orchestrator model or the change is tiny (1–3 edits where subagent cold-start outweighs the build loop); otherwise Phase B stays on a `"flash"` (or `"pro"` for `model:opus`/`risk:high`) subagent so a Neon (Medium/High) main session does not absorb long TDD loops.
- **Every gate stays.** Plan critic (including #720's top-tier cross-vendor `plan-critic` on `risk:high`), human plan gate, TDD with 100% coverage on touched modules, AC skepticism, cross-vendor code review, UI acceptance gate with parity, and draft PRs are unchanged.

**Amended 2026-12-10 at the owner's direction: three of the 2026-12-09 trims ported to Claude Code.**
- **Why.** The transcripts of 2026-11-25 to 2026-12-10 (18 ticket tabs, 24 Phase B builders) show a ticket tab starting at 62–71k tokens of context and a builder at 41–50k, before any work. Part of that was instruction text no session needed: `.claude/rules/README.md` had no `paths:` list, and Claude Code loads every such file under `.claude/rules/` into every session ([memory](https://code.claude.com/docs/en/memory.md), read 2026-12-10). Step 13 also still scanned the open issues by hand at the tab's largest context.
- **What changed (`.claude/` only, plus two wording fixes in `.agents/`).**
  - **Rules index moved** to `.claude/RULES.md`, so it is read on demand. `context7.md` and `openrouter-mcp.md` stay loaded in every session on purpose, and `tests/ops/test_agent_harness.py` fails when another rule loses its `paths:` list.
  - **Step 13 runs `scripts/next_tickets.py`**, as Antigravity has since 2026-12-09.
  - **Phase A reads less:** paths, signatures and short excerpts, not the implementation files Phase B reads again.
  - **`CLAUDE.md` slimmed** from 23.6 KB to about 11 KB, the way `AGENTS.md` was: the command catalog is `docs/COMMANDS.md`, the Stack section is a grouped summary pointing at `docs/adr/README.md`, and Status drops the PRD history. Every Non-negotiable stays verbatim, and `tests/ops/test_agent_harness.py` fails if the two harnesses' copies differ. The tab, the builder and `plan-critic` all load `CLAUDE.md` on every request.
  - **`apply-ticket` split into core + `references/`** (18.3 KB to about 13 KB): `--review`, the UI acceptance procedure, cleanup and the area branches are read when a step names them. Every gate's trigger, "never self-certify" and the anti-patterns stay in the core. Claude Code keeps only the first 5,000 tokens of an invoked skill after compaction ([skills](https://code.claude.com/docs/en/skills.md), read 2026-12-10), and the old file was about that long.
  - **`plan-critic`** uses the Non-negotiables already in its context and doesn't read `CLAUDE.md` a second time.
- **Risk to watch.** The long Stack lines were always-on reminders of each ADR. Step 3 still reads the cited ADRs, the path rules carry the detail, and the critic still checks "Docs hold". Compare the next three tickets on the 2026-11-07 quality measures; if the critic's first-pass rate or the review findings worsen, restore the Stack section first.
- **Gate accuracy, both harnesses** (ideas from Zego's engineering standards for Claude Code, adapted):
  - **`ac-skeptic` answers `NEEDS RUN`** for an AC that only a run can show. In #656, #658, #691, #695 and #708 it challenged an AC because "the run is not in the diff", which cost a round each and taught the tab to wave challenges away. `NEEDS RUN` is not a challenge: the tab does the run and puts its output in the PR's evidence table. `HOLDS` now means the diff shows the AC done, not "could not check".
  - **Phase B returns the red evidence:** for each AC, its test and the one-line failure the test gave before the implementation. A test that never failed doesn't prove its AC, and that AC goes back to B.
  - **Checks run without a pipe.** `run-tdd` already said so, and the tab never loads `run-tdd`: 230 of 449 pytest, ruff, mypy and `make` calls in those transcripts were piped into `tail`, `head` or `grep`, which hides the exit code. The rule is now in `apply-ticket` for phase C and in the Phase B prompt.
  - **PR body evidence:** every number and output is pasted from a command run after the last code change.
  - **Antigravity `code-reviewer`:** a finding names its concrete failure, a class of bug is reported once, and a bug the diff didn't introduce is marked `[Pre-existing]`.
  - **Antigravity `risk:low` fallback** runs `ac-skeptic` and `code-reviewer` as two subagents. One same-vendor `flash` run doing both passes was the weakest review in the flow.
  - **Antigravity `state.md`** records `build=fast-track` or `build=subagent`, so the 2026-12-09 fast-track can be measured.
- **Guard hook (`.claude/hooks/guard_release.py`, which Antigravity's adapter calls too).**
  - **A crash denies.** An uncaught exception made the hook exit non-zero, which Claude Code treats as a failed hook and runs the command anyway ([hooks](https://code.claude.com/docs/en/hooks.md)). The hook now denies with the error and tells the agent to stop for the owner, never to repair the hook itself. A hook that cannot start (a syntax error, no `python3`) never reaches that code, so the command in `.claude/settings.json` turns any non-zero exit into exit 2, which blocks. Antigravity's adapter denies with the error too. Input that isn't a Bash command still passes. Branch rules stay the real control (invariant 1).
  - **A piped check is denied.** pytest, ruff, mypy, lint-imports or a `make` target that runs them, piped into another command without `pipefail` or `PIPESTATUS`. The written rule alone was broken in half the calls. It is a pattern over the command text, a guard against a habit: a check started in a way the pattern doesn't know gets past it, and `--help`, `--version` and `--collect-only` pass.
  - **pytest output is shorter by default** (`--no-header --tb=short` in `pyproject.toml`), so a run has less reason for a pipe. `-q` stays with the caller, because `tests/unit/test_xdist_groups.py` reads the default output.
- **Not ported, on the same transcripts.** The combined two-pass review: the Claude `ac-skeptic` starts at 5k tokens and runs 3 requests, and it found real defects (#692, #705), so merging it into a reviewer saves little and costs its independence. The in-session Phase B fast-track: a tab starts about 21k tokens heavier than a builder, so building in the tab costs more per request. Cross-vendor review needs a second vendor, which Claude Code doesn't have.
- **Every gate stays.**

**Amended 2026-12-23 at the owner's direction (#872): ticket problems surface before the owner's gate.**
- **Why.** On #775, faults that only a real run shows surfaced late, and unfinished work was hard for another agent to take over. In Claude Code, `/code-review` also ran after the acceptance gate, so its fixes could change code the owner had already approved.
- **What changed.** In the Decision: the *Plan step*'s `Real run:` line, the order of phase C, the *Acceptance step*'s pointer, the *Review step*'s rules on the real run, fix commits and gate changes, and where Claude finds a ticket's worktree. The real run and fix commits apply to every provider. The new review order applies to Claude Code: Codex and Antigravity already review before the gate, and keep their own re-review rules and round limits.
- **Evidence reuse.** The 2026-12-10 rule stays: PR evidence comes from a command run after the last code change. The real run is its only exception. Its output stays valid, with its commit named, while `git diff <that commit>..HEAD -- <its paths>` is empty, because such a run is slow and holds shared resources.
- **Cost.** A ticket with no UI and no real run gains only the plan line and the fix commits.
- **Every gate and invariant stays.** `plan-critic`'s checklist is unchanged.

**Amended 2026-12-23 at the owner's direction (#890): a plan states its cost and keeps to a budget.**
- **Why.** #776's plan was approved without a cost, then took 2,653 lines and six live runs.
- **What changed.** The *Plan step*'s `Cost:` line, budget and smaller version (item 6), checked under `plan-critic`'s existing size item. A plan that fails only on budget skips the re-check, because only the owner can accept the cost: they approve the full plan, or request changes to get the smaller one. The ACs it leaves out come off the issue, and it returns to the gate after its own critic check.
- **Every gate and invariant stays.** The critic keeps five items and the plan gate its four choices. `lightweight` and `hybrid` maintenance post no plan, so they gain no step.

**Amended 2026-12-23 at the owner's direction (#892): a long real run happens once, after the reviews.**
- **Why.** #872 put the real run before every review. On #776, review fixes made a 5-minute run stale.
- **What changed.** For a run the plan's `Cost:` line puts over 2 minutes, the order is smoke run, reviews, rebase, one full run, `make check`. This narrows #872's "before any reviewer starts" to the smoke run. In the Decision: the *Plan step*'s item 5, phase C, and the *Review step*'s item 3 and real-run rule. A run of 2 minutes or less keeps #872's order and repeat rule.
- **Evidence.** The PR shows the full run, never the smoke run. #872's evidence reuse applies to the full run once it passes.
- **Accepted risk.** A fix made after a failed full run ships without another automated review. The PR names it, so the owner can look at it in theirs.
- **Every gate and invariant stays.** A fix that changes what a person sees still returns to the acceptance gate (invariant 4).

**Amended 2026-12-24 at the owner's direction (#923): a plan names its code risks.**
- **Why.** On #812, a deadlock with account deletion, a write that could hold shutdown with no limit, and a module over the 400-line limit were all found after the code was written.
- **What changed.** The *Plan step*'s `Concurrency:` line (item 7) and `Module size:` line (item 8), checked under `plan-critic`'s existing data-safety and size items. Either may be `n/a` with a reason. Module size is measured after the change, so 370 → 385 lines counts. It covers `src/` only, as ADR-0003's size test does, and an exempt module is named but needs no move. The critic no longer answers `n/a` on data safety, because every plan has a `Concurrency:` line to check.
- **Every gate and invariant stays.** The critic keeps five items. `lightweight` and `hybrid` maintenance post no plan, so they gain nothing.

**Amended 2026-12-26, owner-approved at #986's plan gate: a plan states its paid runs.**
- **Why.** A plan's `Cost:` line gave the number and length of live runs, not what the paid ones would spend.
- **What changed.** The *Plan step*'s `Cost:` line (item 6) also states the paid model runs in calls and USD.
- **Every gate and invariant stays.** The budget and `plan-critic`'s checklist are unchanged.

### Codex repair evidence (2026-12-21)

Owner-directed Codex change for review in this draft. Before repeat full delivery or feedback reviews, reconcile findings and verify revision-bound repairs under the existing reservation lock. A checklist alone cannot detect missing or stale proof. Retain the original rounds, permissions, model choices, independent reviewers and owner decisions. Keep detailed evidence local, outside reviewer packets. Reconstruct legacy evidence or escalate. See [repeat review evidence](../../.agents/skills/apply-ticket/references/codex-review.md#repeat-review-evidence).

The owner authorized one combined draft without tickets and one independent review for this harness change only. Ordinary delivery remains one ticket per worktree and session. No change to automatic compaction.

### Codex review limits and writable worktrees (2026-12-20)

Owner-directed amendment to Codex delivery. Repeated reviews and approvals consumed substantial context in the ticket usage audits. Keep model routing, independent reviewers, human gates, maintenance limits and other providers unchanged.

- Allow two automatic rounds per full-delivery step. Count combined or parallel reviews together. Persist reservations and verdicts across fixes, syncs and resumes. Plan failures retain the two-round human gate. Only a valid new HIGH finding from round two that required a fix permits one fresh third verification of the changed revision. At exhaustion escalate unresolved findings, severity, evidence and recommended action to the owner. Never launch an automatic fourth round or publish without current passing evidence. See [review limits](../../.agents/skills/apply-ticket/references/codex-review.md#automatic-round-limits).
- Automatically create new Codex ticket worktrees inside the main workspace under ignored `.worktrees/` before planning. Preserve legacy siblings, branch and database isolation, rollback and safe cleanup. Reject redirected or conflicting locations. Exclude nested checkouts from Git and Docker build inputs. Verify ordinary sandbox writes without widening permissions. Protected operations can still require approval. See [worktree setup](../../.agents/skills/apply-ticket/references/worktree-setup.md).

### Amendment for Codex delivery (2026-12-19)

Approved by the owner. Preserve all existing gates and both existing providers' behavior.

**Delivery and usage.** Keep one ticket per worktree and session. Load only the active phase and conditional references. Pass the approved plan, cited requirements, worktree and state paths to one isolated builder. Retain the existing tiny low-risk fast-track limits. Keep complete logs and exit codes locally. Return concise evidence per criterion and resume from recorded decisions. Recheck changed inputs before reusing a verdict.

- **Review by model tier.** Codex uses a separate read-only reviewer with fresh context. No second vendor is required. For a build below the highest available tier, use the next stronger model tier for code review. At the top tier use a fresh reviewer at that tier. High-risk tickets use the strongest approved tier for plan criticism and code review, with a separate acceptance skeptic in parallel with code review. On low risk retain a read-only plan critic and combine acceptance and code review in one two-pass review. Preserve human plan gates and Antigravity's swarm rules.
- Define the ordered model tiers from available, approved models before delivery. Record the actual builder and reviewer models, reasoning effort and verdicts separately. Higher reasoning effort alone does not count as a stronger model. If the required reviewer cannot be selected, report the limitation and obtain an explicit exception before proceeding.
- Compare similar tickets by risk, UI scope and build mode using only OpenAI-provider Codex records from the personal usage audit. Separate automatic approval reviews from delegated work. Track uncached input, cache share, output, request count and child work alongside retries and defects. Record missing telemetry. Treat file sizes as investigation leads. Keep raw logs private. Optimize repeated reads and large tool results before changing model routing. Never trade away a gate for a token target.

**Queue shared infrastructure.** One local FIFO queue across ticket worktrees grants exclusive access to the shared app and any required shared Studio port. Queue only when ready for the live step. Planning, builds, isolated tests, screenshot inspection and mock work on independent ports continue concurrently.

- Acquire the required resources together under an atomic reservation keyed by worktree and session. Recheck `make stack-owner` before starting. Wait automatically behind an existing owner, including a manual, Claude Code or Antigravity session outside the queue. Never replace another stack. Report queue position on change without asking the owner to schedule reviews.
- Hold the reservation through setup and active human review. On approval, cancellation, setup failure or a change request requiring a rebuild, stop only owned services, verify release and wake the next ready task. Rejoin after fixes. Keep evidence for later review. Never leave a stale authenticated tab pointing at the next ticket's app. Isolate browser sessions and close the owned preview on release.
- Remove cancelled waiters. Recover an abandoned reservation only after checking owner liveness and actual service ownership. Silence during human review is not abandonment. If ownership is ambiguous, pause and surface the conflict.

**Live application handoff.** For every UI ticket, including those without a mock, and standalone design implementation, the agent owns setup before asking for approval.

1. Acquire the shared review slot. Start the ticket branch with `make start`, verify health and confirm the isolated worktree database. Use [the dev session helper](../../scripts/dev_session.py) for authentication and separately seed repeatable synthetic records for the exact account, dates, roles and relationships under review. Never copy production data or expose cookies in chat, logs or screenshots.
2. Open the actual user-visible browser with that session, refresh it and verify the intended account, route and visible records. For History, show dated sessions with a populated detail ready to inspect. For an empty, pending or signed-out criterion, prepare that state deliberately alongside the populated baseline. A logged-in automation context alone proves nothing about the owner's tab.
3. Exercise the criteria first. Leave the browser at the first decision. Embed current screenshots in chat, including [parity comparisons](0019-visual-design-system.md#amendment-for-codex-design-review-2026-12-19) when applicable. Give a direct return link and a short action → expected result per criterion, including an edge case. Ask **Approve** or **Request changes**. The owner should only need to judge the behavior.
4. If the browser, data, session or images are missing, repair the handoff before requesting approval. Keep it running while waiting. After fixes or a resume, recheck the session and data, regenerate evidence and repeat applicable reviews. Record explicit approval against the reviewed revision before push and draft PR. Release the slot as soon as the live step ends, before PR work.

**Pilot check.** Queue two worktrees, verify automatic handoff without session or data leakage, and test cancellation and crash recovery. Demonstrate a populated History review from a fresh worktree, an expired-session recovery and a change request. Verify the owner can interact immediately without terminal commands, signing in, finding files or creating records.

### Codex lightweight harness maintenance (2026-12-19)

At the owner's direction, Codex automatically selects a lighter path for routine harness changes. This narrow exception to the delivery loop, invariant 2 and the earlier Codex review requirements reduces setup and repeated context for work such as adding a skill. Claude Code and Antigravity retain every existing gate. The tiny Phase B fast-track remains a separate rule.

**Eligibility.** Require an open, unblocked, explicitly low-risk S or M ticket whose outcome, declared touches and actual changes are exclusively agent instructions, skills, rules, role definitions, non-sensitive tool discovery or local harness helpers and their focused tests or operator documentation. Shared instructions qualify only if other providers retain their behavior. A skill about design can qualify. Implementing a screen, changing a rendered mock or handling a live session cannot.

**Default to full delivery** for unknown or mixed scope, any high-risk trigger regardless of labels, any human plan or UI gate, a new decision, a change to safeguards or permissions, shared runtime or infrastructure ownership, product or deployment changes. Recheck on resume, before expanding scope and before publishing. If eligibility is lost, preserve work and restart full planning before continuing. Never carry lightweight completion markers into skipped full gates.

**Path veto.** The [checker](../../scripts/codex_maintenance.py) must allow every proposed and actual path. Its narrow list deliberately sends even some low-risk work through full delivery, including changes to the dispatcher, reviewer policy, root instructions and the checker itself. Passing the check never overrides the risk assessment. The required CI pipeline repeats the check from the base revision for PRs declaring `Codex delivery: build=lightweight`. An absent marker cannot establish eligibility. The owner checks the declared mode against the evidence before merge.

**Exception.** Keep one isolated worktree, blocker checks, scoped grounding, a local AC checklist, status changes and a draft PR for human review. Build in session without posting a plan, invoking a critic, delegating the build or requesting independent automated review. Use TDD and touched-module coverage for executable logic. Verify instructions with representative scenarios. Targeted checks and a local diff review replace the full local suite and automated reviewers only on this path. Preserve required CI, release protection, evidence, approval boundaries and merge-only updates after first push.

Record the reason, checks and `build=lightweight` in ticket state and PR evidence so usage and defects can be compared by build mode. The [Codex procedure](../../.agents/skills/apply-ticket/references/codex-maintenance.md) defines selection and recovery.


**Follow-up.** At the first ten merged lightweight tickets and every ten thereafter, include a quality comparison in the Codex usage review. Use a fixed 30-day observation window after each merge. Count each mature PR once if a linked fix or revert confirms a regression it introduced. Report affected PRs / mature PRs separately for lightweight and comparable full low-risk harness work, alongside review corrections and usage. List immature, missing or ambiguous records separately. Small samples and incomplete links cannot establish safety. Investigate any escaped safeguard change immediately and narrow eligibility when recurring defects outweigh the savings.

### Three-tier harness maintenance across all providers (2026-12-19)

Extend deterministic harness maintenance to **Codex, Antigravity, and Claude Code** using a three-tier classifier that replaces binary pass/fail gating. Codex's legacy `scripts/codex_maintenance.py` stays intact for compatibility with in-flight PRs.

- **Automatic escalation (`--classify` vs `--max-tier`):** [harness_maintenance.py](../../scripts/harness_maintenance.py) classifies each planned and changed path and returns the **highest applicable tier** (`lightweight` < `hybrid` < `full`). `--classify` is query-only (exits 0 with recommendation); **enforcement requires `--max-tier <lightweight|hybrid>`** (exits 1 when the classified tier exceeds the allowed cap).
  - **Tier 1 (`lightweight`):** Low-risk skill/rule markdown (including `.agents/rules/README.md` and paired `.claude/` paths for Antigravity/Claude), `apply-ticket/references/area-branches.md`, `docs/COMMANDS.md` and `docs/design/README.md` **only when paired with a skill or rule update** (standalone escalates to `hybrid`), `design-critic` (provider-specific), and `tests/ops/test_agent_harness.py`. No plan comment, critic, builder, or independent review.
  - **Tier 2 (`hybrid`):** Root instructions (`AGENTS.md`, `CLAUDE.md`, `.claude/RULES.md`), `apply-ticket/SKILL.md` and `*maintenance*.md` references, `docs/adr/README.md`, and the maintenance checkers/tests themselves. Skip posted plan, `plan-critic`, and delegated Phase B builder; keep **one** bounded independent review plus CI and human merge.
  - **Tier 3 (`full`):** Unknown paths, `risk:high`, critic/reviewer definitions, `.github/`, `.codex/hooks.json`, `.codex/config.toml`, ADRs/PRDs, product code, UI mocks, migrations, deploy configs, or any mixed scope containing a Tier 3 path. Mixed Tier 1 + Tier 2 qualifies for Tier 2. Agents may escalate voluntarily and may never downgrade the classifier.
- **Self-modification protection:** Both local enforcement and CI run the **base revision's** checker (`git show "$BASE:scripts/harness_maintenance.py" | python3 -I - ...`). Recheck before implementation, on scope expansion, and before publication.
- **Exact PR-body declaration:** All three providers declare maintenance PRs with two exact top-level lines (complete lines outside fenced code blocks; prose and code examples are ignored; duplicate, partial, or conflicting declarations fail CI):
  ```text
  Harness-Provider: codex|antigravity|claude
  Harness-Delivery: lightweight|hybrid
  ```
- **Bounded `hybrid` review contract:** Tier 2 uses a fresh reviewer context given only the issue ACs, final diff, and relevant ADR excerpts; one combined correctness + AC review; no repeated repository exploration unless necessary; and delta-only re-review after fixes while keeping full-diff awareness.
- **Three-tier measurement:** Extend the ten-ticket quality review (30-day post-merge window) to compare `lightweight`, `hybrid`, and comparable `full` low-risk harness work on median fresh input tokens, median output tokens, agent invocations, time to draft PR, review findings, 30-day regression rate, and human intervention count. Set no savings target until comparable observations exist.
- **Procedures:** [Antigravity](../../.agents/skills/apply-ticket/references/harness-maintenance.md), [Claude Code](../../.claude/skills/apply-ticket/references/harness-maintenance.md), and [Codex](../../.agents/skills/apply-ticket/references/codex-maintenance.md).
