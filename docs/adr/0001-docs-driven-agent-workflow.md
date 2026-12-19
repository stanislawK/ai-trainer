# ADR 0001 — Docs-driven agent workflow

| | |
|---|---|
| Status | Accepted |
| Date | 2026-09-16 |
| Related | PRD-0001 (all), ADR-0013 |

## Context

The project is built AI-first: coding agents (Claude Code) do most of the implementation. Without a written source of truth, decisions drift between chat sessions and agents reopen settled questions. [PRD-0001](../prd/0001-ai-training-companion.md) is the product source; this ADR fixes how docs, agent instructions and tickets relate, and how one ticket is delivered.

## Decision

Use these layers:

| Layer | Owns | Lives in | Rule |
|---|---|---|---|
| PRD | What and why | `docs/prd/NNNN-*.md` | Exactly one Approved |
| ADR | How | `docs/adr/NNNN-*.md` | Context → Decision → Invariants → Consequences |
| Research | Cited findings that tickets and ADRs build on; decides nothing | `docs/research/<topic>.md` | Trusted sources only |
| Templates | Shape of docs and tickets | `docs/templates/` | Copy, never invent |
| `CLAUDE.md` | Always-on conventions | repo root | Points at the PRD and ADR indexes |
| Rules | Path-scoped conventions | `.claude/rules/*.md` with `paths:` frontmatter | Cite ADRs; never contradict an Accepted ADR |
| Skills | Repeatable workflows | `.claude/skills/<name>/SKILL.md` | Checklists with human gates |
| Hooks | Hard enforcement | `.claude/settings.json` | Added from M0, once code exists |
| Tickets | One shippable slice | GitHub Issues, `stanislawK/ai-trainer` | Body from `docs/templates/ticket.md` |

**Tracker.** GitHub Issues through the `gh` CLI. Labels: `area:{backend,web,llm,e2e,knowledge,infra,docs}`, `status:{todo,in-progress,in-review}`, `size:{S,M}`. Done means closed. The first `/create-tickets` run creates missing labels.

**Branches and pull requests.** Every change lives on its own branch from `main` and reaches `main` only through a pull request that a human merges. Nothing is committed or pushed to `main` directly.

- Ticket branch: `<area>/<issue#>-<slug>`, where `<area>` is the ticket's `area:` label and `<slug>` is the issue title without its `area:` prefix, lowercase kebab-case, at most five words — e.g. `infra/3-start-stack-with-docker-compose`.
- Doc-only work without an issue: `docs/<slug>`.
- The PR body carries `Closes #<issue#>`, so merging it closes the issue.

**ADR research.** Before a new ADR's Decision or Alternatives considered is filled in, factual claims about a third-party library or service are checked against current docs (context7) or `WebSearch`, not written from memory. Unresolved items are flagged explicitly in Consequences instead of being carried as an untested assumption.

**Delivery loop** (`/apply-ticket <issue#>`):

1. Fetch the ticket (status, AC, blockers).
2. Ground it in the docs: the current PRD, the referenced ADRs and the matching rules and skills.
3. Estimate S / M / L and write a step plan in chat.
4. **Plan gate** — Approve / Split / Request changes / Cancel.
5. L → stop and split with `/create-tickets`.
6. Label `status:in-progress`, create the ticket branch from an up-to-date `main`.
7. Tests first: every AC maps to a failing test.
8. Implement against the docs: TDD → coverage → lint → types → contract snapshot.
9. Verify every AC with evidence.
10. **Acceptance gate** — Pass / Fail / Blocked. A human tries the change on the running `make start` stack, following a step-by-step script the agent writes: which account, the start URL, each click and the expected result, or the exact commands for a change with no UI. When the ticket saved screenshots, the same gate asks a second question about them (Approve / Request changes), and the files are listed where the human can open them. Fail, Blocked or Request changes goes back to step 8.
11. **Review gate** — Approve / Request changes / Reject.
12. Commit on the ticket branch, push it, open a PR against `main` with the AC evidence, the acceptance script and its result, and `Closes #<issue#>`, then move the issue to `status:in-review`. A human merges the PR, which closes the issue. Update docs in the same PR if stack or workflow changed. The agent then suggests the best next ticket without being asked.

Human gates use Claude Code's `AskUserQuestion` with exactly those options.

### Invariants

1. Never bury a product or stack decision only in chat: update the PRD or add an ADR first.
2. Exactly one PRD is Approved. Only a human sets a PRD to Approved or an ADR to Accepted.
3. An ADR that locks stack or workflow patches `CLAUDE.md`, rules and skills in the same change.
4. No product code before the plan gate; no review gate before the acceptance gate passes; no commit, push or PR before the review gate.
5. `/create-tickets` never creates an issue before its draft gate is approved.
6. If a ticket contradicts an Accepted ADR or the Approved PRD, stop and propose a doc change in the plan gate. Never code around it.
7. Never implement a ticket whose `Blocked by` issue is still open. Never implement an L ticket.
8. A new ADR's claims about a third-party library or service are checked against current docs or web search before the ADR is marked Proposed.
9. `main` changes only when a human merges a pull request. Agents never commit to, push to or merge into `main`, and never merge their own PR.
10. The acceptance gate is never self-certified. The agent writes the script and presents the evidence; a human runs the script and gives the answer.
11. Every ticket is demoable: its body names what a human opens or runs at the acceptance gate.

## Alternatives considered

- Linear (previous project) — needs an MCP server and a second tool; GitHub Issues sits next to the code and `gh` already works.
- Markdown tickets in the repo — no board, notifications or cross-linking with commits.

## Consequences

- Implemented by `CLAUDE.md`, `.claude/rules/docs.md` and the skills `create-tickets`, `apply-ticket` and `update-docs`.
- `CLAUDE.md` and rules are guidance, not enforcement. M0 adds hooks where a hard stop is worth it (e.g. no commits on `main`, formatting after edits). Invariant 9 is enforced locally by `permissions.deny` in `.claude/settings.json` and by `.claude/hooks/guard_release.py`, which denies a push to `main`, a force push, `gh pr merge`, and a commit, merge, cherry-pick, revert or am while the hook input's `cwd` is on `main` (#350).
- Amended 2026-09-22 at the project owner's direction: delivery moved from local merges into `main` to pull requests merged by a human; ticket branches renamed from `ticket/<n>-<slug>` to `<area>/<n>-<slug>`; `status:in-review` added.
- Amended 2026-09-29 at the project owner's direction: a third human gate, the **acceptance gate**, sits between verify and review.
  - **Why.** The app now has a UI, and the owner wants every change tried by hand before its diff is read. The dev loop (#62–#64, `make start`) reloads code, templates, CSS and migrations, so re-trying a fix needs no rebuild.
  - **Parity check.** The separate human parity check of ADR-0019 (2026-09-24) becomes the gate's second question.
  - **Screenshots** move from the session scratchpad to `.acceptance/<issue#>/` at the repo root. The folder is gitignored and kept after the gate, so the human can find and reopen them.
  - **Demo line.** The ticket template gains a required **Demo** line (invariant 11).
  - **Where it's carried.** `apply-ticket`, `create-tickets`, `implement-design`, `docs/templates/ticket.md`, `.claude/rules/web.md` and `CLAUDE.md` carry this.
- Moving to Linear later means a new ADR superseding the tracker section, plus skill changes.
- Amended 2026-10-11 at the project owner's direction: after opening the PR the agent suggests the best next ticket unasked, from the open `status:todo` issues and their blockers.
- Amended 2026-10-31 at the project owner's direction: new areas can start with a research ticket whose findings live in `docs/research/`, cited, from trusted sources only ([README](../research/README.md)). Tickets that implement the area reference the document. A finding that should change a decision goes through `/update-docs`.
- Superseded in part by [ADR-0035](0035-parallel-agent-delivery.md), 2026-10-30: invariants 4 and 10 and the three-gate loop. The plan gate becomes a critic check with a human gate only when risky, the acceptance gate applies to UI tickets only, and the review gate is the owner's review of a draft PR.

### Amendment for Codex integration (2026-12-19)

Approved by the owner. Rollout is subject to the checks below.

- Codex shares [AGENTS.md](../../AGENTS.md), the [rule index](../../.agents/rules/README.md) and [skills](../../.agents/skills/README.md) with Antigravity. Keep the shared entry point short. Resolve rules explicitly by task and touched paths, including new paths discovered during implementation. Codex [instruction discovery](https://developers.openai.com/codex/guides/agents-md/) and [skill discovery](https://developers.openai.com/codex/skills/) do not establish that Antigravity glob triggers ran.
- Keep one workflow per shared skill. Load only the current provider's instructions for tools, worktrees, review and human interaction. Keep Codex configuration and agent roles under `.codex/`. A third copy of every skill would let gates drift. Preserve Antigravity's registrations, triggers, file limits, browser artifacts and model routing. Leave Claude Code and its MCP configuration intact.
- Before enabling ticket delivery, test from a clean checkout and a sibling ticket worktree. Verify scoped rules, role discovery, required MCP availability and actual [hook](https://developers.openai.com/codex/hooks/) execution. Reuse the existing release guard policy through a portable adapter. Exercise allow, deny and hook failure with harmless fixtures. Never test against production. Keep secrets and machine paths out of tracked configuration.
- Extend [harness checks](../../tests/ops/test_agent_harness.py) to catch missing references, provider leakage and changes to existing gates. Run the existing suite and smoke-test both shared consumers before rollout. A missing required safeguard blocks the affected action.

**Open for verification.** Confirm hook coverage and trust in each worktree, OpenRouter MCP discovery, reviewer model selection and shared stack handoff before relying on them. See [ticket delivery](0035-parallel-agent-delivery.md#amendment-for-codex-delivery-2026-12-19) and [design review](0019-visual-design-system.md#amendment-for-codex-design-review-2026-12-19).
