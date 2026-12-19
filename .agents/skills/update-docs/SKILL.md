---
name: update-docs
description: Add a PRD revision or a new ADR from the templates, update the indexes, supersede old docs, and patch AGENTS.md, CLAUDE.md, rules and skills when stack or workflow changes.
---

# Update docs (ADR-0001)

Apply this to the document type (`prd` or `adr`) and title the user asked for.

Read the shared [provider actions](../README.md#execution-gates) and only the active provider's section. In Antigravity, present a reviewable Markdown Artifact and use its feedback flow. In Codex, present a local Markdown proposal with its path and contents, then use the native human-input tool. If unavailable, ask in chat and wait for an explicit answer.

When a request conflicts with an Accepted ADR or Approved PRD, or exposes an undocumented decision, stop dependent implementation and prepare a dated proposal. Include the source decision and reference, the requested change, rationale, alternatives, consequences and affected requirements/files. Preserve existing status and behavior pending the owner's decision. A proposal does not authorize implementation, document acceptance or publication. For a dry run on a local fixture, use the supplied local documents and keep proposals and decisions local, with no automatic publication even after approval.

**Amending an existing ADR.** When an ADR's Consequences hand a fact to a later ticket (a verified version minimum, a chosen tool), record it in that ADR in place, cite the source and the ticket, and keep its status; skip steps 2 and 4–7. Changing a Decision or an Invariant needs a new ADR that supersedes it, or an amendment the project owner explicitly directs, noted with its date in Consequences. The amendment path retains the human gate below before publication.

1. **Pick the doc type.** What or why → a PRD revision. How → an ADR. If unsure, ask.
2. **Number.** Take the next free four-digit number in `docs/prd/` or `docs/adr/`.
3. **Research (ADR only).** Before drafting Decision or Alternatives considered, verify factual claims about a third-party library or service — use context7 for library/API behavior and `search_web` for comparing alternatives, current best practices and known pitfalls. Cite sources as links inline. Surface anything you couldn't resolve as a flagged item in Consequences, not a silent guess (ADR-0001).
4. **Copy the template** from `docs/templates/` and fill every section. PRD revisions keep existing requirement IDs; new requirements get the next free ID.
5. **Status.** PRD: Draft, or In review when ready. ADR: Proposed. Never set Approved or Accepted — a human does that.
6. **Index.** Add the row to `docs/prd/README.md` or `docs/adr/README.md` in the same change.
7. **Supersede.** When the new doc replaces another, note it in the new doc's Related field. After the human approves or accepts, mark the old doc Superseded with a link to the new one.
8. **Propagate.** If the ADR locks stack or workflow, patch `AGENTS.md`, `CLAUDE.md`, and the affected `.agents/` and `.claude/` rules and skills in the same change (unless the user specifies only one harness).
9. **Check.** Every path and requirement ID you cite exists.
10. **HUMAN GATE.** Present the complete draft for review (including proposed index, supersession and propagation changes, when applicable). Ask the owner: Approve / Request changes / Cancel. On Request changes, revise the draft and present it again, then ask again. On Cancel, stop with no GitHub writes and keep the proposal local. Require explicit approval of the current draft before any GitHub write or publication, including a push, PR, issue comment or edit. Approval to publish a draft does not set a PRD to Approved or ADR to Accepted. In a ticket, use the applicable human decision gate for the proposal before dependent implementation; ticket publication still follows `/apply-ticket`.
11. **Ship.** Skip this entire step in a dry run. Outside a ticket, work on a `docs/<slug>` branch from an up-to-date `main`, then commit, push and open a PR against `main` with `gh pr create` once the user approves the current draft and publication. Inside `/apply-ticket`, the doc change rides in the ticket's PR. Never commit to, push to or merge into `main` (ADR-0001).
