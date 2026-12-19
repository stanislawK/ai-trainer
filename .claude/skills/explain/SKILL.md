---
name: explain
description: Explain a ticket, PR, commit, branch, or code area in plain language with a worked ai-trainer example, data flow, and repo doc citations.
argument-hint: "[#<issue-or-pr> | <commit> | <branch> | <path-or-topic>]"
---

# Explain

Explain a ticket, pull request, commit, branch, or code area in plain language. Stay read-only and ground every claim in repo files, git history, and docs.

## Target resolution

Accept `#<n>` (issue or PR), a PR URL, a commit SHA, a branch name, or a code path or topic:

1. **GitHub issue or PR (`#<n>`):** run `gh issue view <n>` or `gh pr view <n>` and `gh pr diff <n>`, then pair with `git log --grep="#<n>"` and `git show` for local commits.
2. **Commit or branch:** inspect with `git show <sha>` or `git diff main...<branch>` and `git log --oneline main..<branch>`.
3. **Code path or topic:** search the workspace and read the relevant modules and tests directly.
4. **Docs and acceptance context:** check relevant entries in `docs/prd/README.md`, `docs/adr/README.md`, `docs/research/README.md`, `docs/design/README.md`, and `.acceptance/<n>/` when present.

## Budgets and pre-send check

- **Prose:** ≤10 sentences total (overrideable when the user explicitly asks for more detail). Any sentence >25 words counts as 2 sentences.
- **Code blocks:** ≤4 fenced code blocks, each ≤10 lines. The worked `Example` block is extra and does not count toward the 4-block cap.
- **Follow-ups:** ≤5 sentences per follow-up reply unless the user asks for deeper detail.
- **Beginner glosses:** define jargon or acronyms inline on first use in ≤6 plain words (for example, "pgvector (vector search inside Postgres)").
- **Pre-send check:** before replying, count prose sentences (counting >25-word sentences as 2), code blocks, and lines per block; trim until within budget.

## Reply order

Always present sections in this exact order:

1. **Title** — short plain-language heading naming the target (`#<n>`, PR, commit, branch, or topic).
2. **Why** — the goal or problem being solved, grounded in the issue, PR, commits, or docs (`docs/prd/README.md`, `docs/adr/README.md`, `docs/research/README.md`, `docs/design/README.md`, `.acceptance/<n>/`).
3. **Path** — the key files and symbols, linked with placeholders filled in from real files such as `[<label>](<path>)` or `[<symbol>](<path>#L<line>)`.
4. **Example** — one concrete worked example from the ai-trainer domain (climbing, gym, or cycling) using metric units and European grade scales (for example, a 6b+ lead climb, 7A boulder, 80 kg squat, or 45 km ride) showing input → output.
5. **How it works** — concise step-by-step data flow through the layers (web/MCP, domain, ports, adapters).
6. **Closing lines** — next reading links and a short prompt for follow-up questions.

## Read-only and privacy rules

- **Chat-only** unless the user explicitly asks to write a file.
- Never edit files, create commits, push branches, open PRs, or make paid model calls.
- Never inspect, quote, or summarize `.env`, secrets, tokens, or athlete PII (names, emails, raw personal logs, or location data).

## Edge cases

- **Empty args:** if no target is supplied, ask what to explain and offer the current branch diff or recent commits (`git log -n 5 --oneline`).
- **Oversized diff:** focus on the core flow and include a `"Left out"` menu listing skipped files or areas the user can ask to expand next.
- **Unrecorded rationale:** if the reason is not recorded in issues, PRs, commits, or docs, say so plainly instead of inventing one.
- **Unavailable `gh`:** if `gh` is missing or unauthenticated, fall back to local `git log --grep`, `git show`, and `git diff`, and note that GitHub metadata could not be fetched.
