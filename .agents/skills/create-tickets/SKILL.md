---
name: create-tickets
description: Only run when the user explicitly invokes /create-tickets. Product-manager workflow that slices PRD scope into GitHub Issues from the ticket template, with a human approval gate before anything is created.
---

# Create tickets

Apply this to the milestone or requirement IDs the user asked for (e.g., `M0` or `B1-B3`). Only run when explicitly requested by the user.

Role: product manager. Implements ADR-0001. Never write to GitHub before the draft gate is approved.

Read the shared [provider actions](../README.md#execution-gates) and only the active provider's section. Resolve the review presentation and human decision tools there. In Antigravity, retain the reviewable Markdown Artifact and feedback flow. In Codex, write a local Markdown draft and show its path and contents to the owner, then use the native human-input tool. If the tool is unavailable, ask in chat and wait for an explicit answer. A tool call, file write, elapsed time or absence of feedback never counts as approval.

When asked for a dry run on a local fixture, use its supplied issue inventory and scope instead of live GitHub reads, simulate dependency IDs locally, and exercise the same draft and decision gate. A dry run performs no GitHub writes even if the draft is approved. The [planning fixture](references/planning-fixture.md) exercises both planning skills without external writes.

1. **Ground.** Read `docs/prd/README.md` and the current PRD (delivery mapping, requirement IDs), `docs/adr/README.md` and the relevant ADRs, and `docs/templates/ticket.md`. If the PRD is not Approved, say so and ask whether to continue with drafts.
2. **Clarify.** Ask about anything ambiguous in the scope using the active provider’s human-input tool. If a product or stack decision is missing, propose `/update-docs` instead of guessing. Expect the gap to surface while drafting a testable AC, not while reading the ADR — an invariant that says *what* to record but not *where* reads as complete until you try to verify it.
3. **Check duplicates.** For a local fixture, compare against its supplied inventory. Otherwise, for each candidate, run `gh issue list --state all --search "<keywords>"`. Skip or reuse duplicates.
4. **Slice.** One independently shippable, user-visible contract per ticket, sized S or M (~0.5–1 day). Split when the title needs "and", there are more than 5 AC, its Touches line names more than 5 modules (a long agent session costs more per request, ADR-0035 as amended 2026-11-07), it mixes refactor and feature, or it can't be verified until later work lands. Never slice by layer.
   - A migration that drops, renames or narrows something that holds data is a **contract** step. It gets its own ticket, titled `… (contract)`, blocked by the ticket whose release stopped using that data (ADR-0024).
   - In a foundations milestone there is no user-visible feature to slice by. The contract is then a command or a gate — "`docker compose up` brings the stack up", "CI fails on OpenAPI drift" — which still isn't slicing by layer. "Add a repository" still is.
   - The title's `<area>` must come from the label set, so a ticket spanning layers takes the area of its substance, not its surface: Google sign-in is `backend`, not `web`.
   - A `web` ticket that implements a screen names its mock file (under `docs/design/mocks/` or a Claude Design file archived under `.designs/claude-archive/`) and target template from `docs/design/README.md` in References. If the screen has no design yet, the design comes first; don't ticket the UI blind (ADR-0019). A design ticket runs `/design-screen` (creating options + final mocks in `docs/design/mocks/`, or updates a Claude Design file when run in Claude Code) and asks for Liquid Glass v4 for every new element (`mat-content` for content, lists and sheets included, `lg-*` controls on it, no glass on glass; ADR-0019, 2026-10-24).
   - Every ticket is demoable (ADR-0001 invariant 11): a human can see it work at the acceptance gate, in the running app (`make start`) or through a command. If a slice can't be shown on its own, merge it into the ticket that makes it visible, or name the command that demonstrates it.
   - **Seed data.** When a feature introduces new persisted data or reviewable UI state, include extending or adding a `scripts/seed/` scenario/builder in the ticket's scope and **Demo** line so `make seed s="<scenario>" open=1` can show it.
   - **Parallel lanes (ADR-0035).** Tickets run concurrently, one worktree each, so slice to keep them apart:
     - prefer slices that touch disjoint modules;
     - chain tickets that add a migration (each `Blocked by` the previous), so at most one is in flight;
     - never leave two tickets that each take a new ADR or PRD number unchained.
   - **Research.** An area with a document in `docs/research/` gets it in each implementing ticket's References. An area that needs research first gets a `docs:` research ticket that writes the document from `docs/templates/research.md`, and the implementing tickets are `Blocked by` it (ADR-0001, 2026-10-31).
   - An ADR's milestone note covers its *feature*; its invariants bind as soon as any ticket touches them. ADR-0014 is scheduled M1, but its no-wall-clock rule binds the first ticket that stores a timestamp — so the `Clock` port comes forward with it.
5. **Draft** every ticket from `docs/templates/ticket.md`: title `<area>: <imperative outcome>` (≤70 characters, one verb, no "and"), body ≤200 words not counting `Blocked by` and References, 2–6 requirements, 3–7 AC including one error or edge case, a **Demo** line (the account and start URL, or the command a human runs), a **Touches** line (the modules or directories it changes, plus any hotspot: `migration`, `openapi`, `templates`, `CLAUDE.md`), an **Agent** line (`model:` and `risk:` with one sentence of why, from ADR-0035's routing rules), `Blocked by`, and References to real PRD/ADR/skill paths with requirement IDs. Order the tickets by dependency. `Blocked by` and References are links, not prose, so citing another ADR never costs an acceptance criterion. Auth- and gateway-shaped tickets still run past 200 words easily — spend the budget on acceptance criteria, not on prose.
6. **HUMAN GATE.** Present complete ticket drafts, including draft IDs and blockers, followed by a **wave table** of disjoint waves (wave 1 lists the tickets that can start now in parallel—ready, with no shared `Touches` entry or hotspot between them; wave 2 lists those unblocked by wave 1; and so on). Use the active provider's review presentation above. Ask the owner: Approve / Request changes / Cancel. On Request changes, revise the draft and present it again, including recalculated blockers and waves, then ask again. On Cancel, stop with no GitHub writes. Require explicit approval of the current draft before any GitHub write, including labels, issue creation, edits and comments. Keep drafts and decisions local until then.
7. **Create** (only after Approve): Skip this entire step in a dry run.
   - Check labels with `gh label list`; create any missing ones from `area:{backend,web,llm,e2e,knowledge,infra,docs}`, `status:{todo,in-progress,in-review}`, `size:{S,M}`, `model:{sonnet,opus}`, `risk:{low,high}` with `gh label create`.
   - Write each body to a scratchpad file with a placeholder token per blocker, then create in dependency order with `gh issue create --title "<title>" --body-file <file> --label "area:<area>,status:todo,size:<size>,model:<model>,risk:<risk>"`. Every blocker already has its number by then, so substitute at creation and skip the patch pass entirely.
   - Use `gh issue edit` only for a ticket that had to be created out of order, or to fix a body after creation.
   - Check before reporting: no placeholder survives, every blocker number is lower than its own (an acyclic graph), each body has 3–7 AC, a Demo, a Touches and an Agent line, and stays within 200 words before `Blocked by`, and every cited path exists.
8. **Report** a table: issue number, title, labels, blocked by, wave.

Never create an L ticket, never create issues before Approve, and never reference a path that doesn't exist.
