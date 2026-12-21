---
name: audit-token-usage
description: Audit local OpenAI Codex ticket delivery, token usage, cache reuse, delegated agents, and automatic approval overhead for ai-trainer. Use for usage investigations and workflow comparisons.
---

Run from the target ai-trainer checkout or worktree:

```sh
uv run python scripts/audit_codex_usage.py --days 14
uv run python scripts/audit_codex_usage.py --days 14 --ticket 763
```

The report includes workspace totals and completed ticket deliveries, from the root session's start to the first successful draft PR creation. It matches the issue suffix `(#N)` in a draft `gh pr create` title to its successful tool result, including a linked command poll. Supported draft evidence is the structured command result for a direct create, or a create at the end of the standard PR-body heredoc and optional push command. Unsupported command shapes remain unattributed. It follows recorded parent-thread links to include delegated agents and automatic approval reviews. Separate model and effort and compare like workloads and sample counts. Confirm the delivery tier against the PR evidence. The report does not infer a tier from usage.

Only local sessions explicitly marked `model_provider=openai` are included. Missing, ambiguous, out-of-window and unlinked records are reported as coverage gaps. Known linked counter or read errors mark ticket results partial. All totals represent observed records, and scan caveats can affect any ticket. Request counts are distinct usage updates, not exact request counts. The ticket interval includes all work in the root session up to draft creation, so use the one-ticket-per-session workflow for comparable observations. The personal audit skill remains available for machine-wide and shared configuration inventory audits.

Report aggregate numbers only. Never paste raw records, tool arguments, session identifiers, telemetry paths, credentials or config contents. Never combine other providers' telemetry or infer billing, remaining quota, exact per-skill costs or savings from these records.

For approval overhead, compare approval fresh input and its share, approval request proxy counts and approval cache reuse separately from delegated reviews. Test safe batching of adjacent read-only checks and related sandboxed verification against comparable tickets. Preserve permission boundaries, independent reviews and human gates. Measure approval requests and fresh input per ticket, time to draft PR and review defects before and after the experiment. Recommend up to three changes in order of measured impact. Do not edit the harness during an audit unless asked.

For optional per-run diagnostics add `--diagnostics` to the ticket report. Read gap buckets as updates/fresh and large results as count/characters above 10,000 text characters. First and unknown predecessors stay separate. Rolling five-hour maxima use an open left boundary and measure usage only, never account quota. Approval updates are a proxy. Do not infer individual permission decisions or add overlapping breakdowns. Keep real comparisons private and report missing history.
