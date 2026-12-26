# Skills: structured workflows

Skills are step-by-step checklists for complex, recurring tasks. Invoke with `/skill-name` or ask for the workflow explicitly.

| Skill | Purpose | When to use | Run with |
|---|---|---|---|
| [update-docs](update-docs/SKILL.md) | Add or revise PRDs and ADRs | Writing product or architecture docs; need to supersede old docs | `/update-docs [prd\|adr] [title]` |
| [create-tickets](create-tickets/SKILL.md) | Scaffold GitHub issues from a template | Planning work for a milestone (e.g., M0, M1) | `/create-tickets <scope>` |
| [apply-ticket](apply-ticket/SKILL.md) | Implement a single GitHub issue end-to-end | Delivering a ticket in its own worktree; a plan critic (human plan gate when risky), the acceptance gate for UI tickets, automated review, a draft PR, then the parallel-safe next tickets; `--review` handles PR comments | `/apply-ticket <issue#> [--review]` |
| [tune-prompt](tune-prompt/SKILL.md) | Smoke-checked change to a prompt, decision set, threshold, model or router (ADR-0034) | Changing LLM behavior; smoke set from real chats, full runs only on demand | `/tune-prompt <template-id>` |
| [design-screen](design-screen/SKILL.md) | Design a new screen, component, or visual state locally in Antigravity (`docs/design/mocks/`) | Designing a new screen or visual state — 2–3 distinct options, `design-critic` audit, human option pick & final approval via `make design-studio` (ADR-0019) | `/design-screen <slug>` |
| [implement-design](implement-design/SKILL.md) | Turn a Design Studio or Claude Design mock into daisyUI/Jinja and prove side-by-side parity with Playwright | Any web ticket that builds or changes a designed screen (ADR-0019) | `/implement-design <screen>` |
| [add-endpoint](add-endpoint/SKILL.md) | Checklist for adding or changing a web route | Adding a page, form, API endpoint, or SSE stream | `/add-endpoint` |
| [add-mcp-tool](add-mcp-tool/SKILL.md) | Add a tool or resource to the MCP server | Exposing app behavior to agents | `/add-mcp-tool <tool-name>` |
| [add-decision](add-decision/SKILL.md) | Add a Jev decision set (classify, route, gate, score, closed-set draft field) | A step only picks a label, a yes/no, a level or a draft field's value from a fixed set, and Jev is faster or cheaper than an LLM call (ADR-0020) | `/add-decision <decision-id>` |
| [add-sport](add-sport/SKILL.md) | Add a new sport as a plugin | Extending training domain with the sport's own tables, without touching core (ADR-0006, ADR-0032) | `/add-sport <sport-key>` |
| [research-knowledge](research-knowledge/SKILL.md) | Find well-sourced knowledge-base candidates for a topic, ranked by evidence tier | Before sources are added at `/admin/knowledge`; with `KNOWLEDGE_API_URL` and `KNOWLEDGE_API_TOKEN` set it reads production's covered list through `scripts/knowledge_client.py list`, and without a token it says so and skips that check (ADR-0033, ADR-0036). Reports in chat with PMC IDs, DOIs and licences from Europe PMC where found; stages nothing | `/research-knowledge <topic> [covered list]` |
| [stage-knowledge](stage-knowledge/SKILL.md) | Stage the shortlist the owner approved in chat as `proposed` knowledge sources | After `/research-knowledge`; needs `KNOWLEDGE_API_URL` and a `KNOWLEDGE_API_TOKEN` from `/admin/tokens`. Papers go by PMC ID (`stage-pmc`), local files by presigned PUT from disk (`stage-file`), both through `scripts/knowledge_client.py`. Reports staged, covered, refused and what the owner must obtain; never approves, deletes or re-ingests (ADR-0036) | `/stage-knowledge <approved shortlist>` |
| [prod-status](prod-status/SKILL.md) | Report the latest production deploy status, firing alerts, and last-hour error count via `scripts/prod/deploy_status.py` and `scripts/prod/obs.py` | When asked about production status or the last production deploy (read-only, ADR-0038) | `/prod-status` |
| [prod-logs](prod-logs/SKILL.md) | Map a production telemetry question to one `scripts/prod/obs.py` subcommand and the narrowest window | When asked about production errors, jobs, deploys, alerts, a request/trace ID, or a metric (read-only, ADR-0038) | `/prod-logs` |
| [field-export](field-export/SKILL.md) | Export the owner's own chats to the git-ignored review inbox with `scripts/prod/field_export.py`; report names and counts | When asked to export or refresh field transcripts; a file moves out only after the owner approves its text in the session (ADR-0038) | `/field-export` |
| [coverage](coverage/SKILL.md) | Raise line coverage to 100% in touched modules | After tests pass, before committing | `/coverage` |
| [run-tdd](run-tdd/SKILL.md) | Test-first development loop | When coding features with TDD (red → green → refactor) | `/run-tdd` |
| [seed-data](seed-data/SKILL.md) | Seed local synthetic athletes and open a signed-in browser (ADR-0013) | Setting up repeatable local data or opening a seeded account (`make seed-list` lists scenarios) | `/seed-data` |
| [audit-token-usage](audit-token-usage/SKILL.md) | OpenAI Codex ticket delivery and automatic approval usage | Compare workflow cost from local telemetry | `/audit-token-usage` |
| [explain](explain/SKILL.md) | Plain-language explanation of a ticket, PR, commit, branch, or code area | Onboarding to a change or area with a worked ai-trainer example and doc citations; read-only | `/explain [#<n> \| <commit> \| <branch> \| <path-or-topic>]` |

## Rule selection

Before editing, list the known paths and topics from the request and proposed touches. Consult the [rule index](../rules/README.md) and each rule's frontmatter. For `trigger: glob`, match the workspace-relative paths against the comma-separated `globs` (including root-level matches for `**/`). For `trigger: model_decision`, select by the described task topic even when no path matches. Read all matching rules and the relevant PRD/ADR sections. Repeat this selection for newly discovered paths and topics before working on them. Antigravity's automatic triggers still apply. Codex performs this selection explicitly.

For example, `migrations/versions/<revision>.py` selects [migrations.md](../rules/migrations.md). Adding `tests/migrations/<test>.py` also selects [tests.md](../rules/tests.md). Neither path selects [web.md](../rules/web.md). A library API question additionally selects [context7.md](../rules/context7.md); OpenRouter facts select [openrouter-mcp.md](../rules/openrouter-mcp.md).

## Execution gates

Use one shared workflow per skill. Determine the provider from the running session, not the presence of configuration files. Load only the matching provider section below and its applicable references. Where a shared skill describes native provider actions, apply the current provider's action mapping to its common workflow. Claude Code uses its existing separate entry point and configuration.

- **Plan.** For full delivery, post the plan on the issue and pass the read-only plan critic. Human approval is required for high risk, a second failed check, a doc conflict, migration contract, L size or a plan over its cost budget. No product code before approval. Eligible maintenance uses the base checker and the conditional procedure below before standard planning or resume (ADR-0035).
- **Build.** Use a single builder or sequential milestones; the tiny low-risk fast-track and maintenance tiers have their documented exceptions. Record phase markers and decisions in `.acceptance/<n>/state.md`.
- **Acceptance.** UI tickets require human click-through on `make start` in the ticket worktree and screenshot approval for designed screens. Pass / Fail / Blocked; the agent never self-certifies. Non-UI tickets capture commands and output in the PR.
- **Review.** Review every full delivery against its ACs and diff; low risk combines the two passes, high risk keeps acceptance and code review independent. Hybrid maintenance has one bounded independent review, lightweight maintenance uses local checks. Open a **draft** PR for the owner to review and merge. `/apply-ticket <n> --review` handles comments. After opening the PR run `make next-tickets` and report ready parallel-safe tickets.

## Codex actions

Follow the [routine tool output procedure](apply-ticket/references/codex-lifecycle.md#routine-tool-output) throughout delivery.

- Use the [Codex delivery amendment](../../docs/adr/0035-parallel-agent-delivery.md#amendment-for-codex-delivery-2026-12-19) for phase, model and independent-review routing. Select the [Codex maintenance procedure](apply-ticket/references/codex-maintenance.md) first for eligible tickets. Automatically run `make codex-worktree issue=<n>` from the main checkout before planning and operate in the returned checkout as described in the [worktree reference](apply-ticket/references/worktree-setup.md).
- For full ticket delivery, use the [Codex lifecycle](apply-ticket/references/codex-lifecycle.md) for active-phase routing, current evidence and publication gates after maintenance classification.
- For plan and review, follow the [Codex review routing procedure](apply-ticket/references/codex-review.md) and the approved model tiers in the Codex delivery amendment. For Phase B, use one isolated builder (or sequential milestones), and use the tiny fast-track only under its existing limits. Use native Codex tools for progress, file operations and human gates (`request_user_input_async` when available). For delegated work use `collaboration.spawn_agent` with the approved role and model tier. Resolve [plan-critic](../../.codex/agents/plan-critic.toml), [ac-skeptic](../../.codex/agents/ac-skeptic.toml), and [code-reviewer](../../.codex/agents/code-reviewer.toml) from the current checkout. Use a fresh read-only reviewer for the combined or separate code review per ADR-0035. Record the actual models and reasoning effort; obtain an explicit exception if a required tier cannot be selected.
- Start each Phase B builder with `fork_turns="none"` and the selected builder model and effort. Send the Phase B brief including the approved plan, state and cited requirement paths, exact manifest, owner decisions and these execution instructions. Omit parent history and logs. Verify actual model and effort as usual.
- In every phase, group related reads and batch compatible checks per logical change within the same permission scope. Keep red and green runs separate. Preserve required approvals, individual exit codes and full local logs. Return only summaries and relevant failure lines. After review, address all valid findings together before requesting fresh review of the revised diff.
- Automatically use `.venv/bin/python -m scripts.codex_verify <n>` in the ticket root for test and verification commands. Pass this instruction to every builder and use it on resume, fixes and PR feedback. Append `red <AC> <node>` then `green <AC> <node>` for each criterion. Between mandatory gates append `check <targets...>` for affected tests only. Use `static` for the intermediate Ruff and mypy batch. Use `fresh <command...>` for mandatory suites, coverage and external-state checks. Start sandboxed. Escalate only the operation that requires it and return to normal permissions for the next command. Run `.venv/bin/python -m scripts.codex_verify <n> fresh make check-quick` after each review fix and before `make check`. Append `final` for the unconditional final `make check`. Follow the [verification guide](../../docs/COMMANDS.md#automatic-codex-verification) and keep all existing gates.
- For noninteractive checks, set `yield_time_ms=30000` on both launch and subsequent waits. Continue waiting on the same process until it exits. Avoid one-second polling and duplicate launches. When independent work runs out, use `wait_agent` with `timeout_ms=600000`. Messages wake it early. Avoid status polling, short sleeps and repeated roster reads. Send clarifications to the running builder. Resume an idle builder via `followup_task` with only the changed inputs. Never resume reviewers for a new verdict.
- For a design workflow use the [Codex design amendment](../../docs/adr/0019-visual-design-system.md#amendment-for-codex-design-review-2026-12-19) and native review and browser evidence tools while retaining the human gates. Check the required MCP availability below first.

### Specialist tool mapping

| Skill | Action | Codex path |
|---|---|---|
| `add-sport` | parallel drafting | `collaboration.spawn_agent` (or sequential in-session drafting if parallel subagents are unavailable), reconciling all four files against the shared spec before step 2. |
| `research-knowledge` | web search | Codex web search tool (when enabled in the session; otherwise report web search unavailable and continue with Europe PMC). |
| `stage-knowledge` | scratch manifest write | local temp directory outside the repository (e.g., `/tmp` or OS temp dir), metadata only, never committed to git or reading source file bytes. |

### MCP availability

For Codex, check the live tool inventory in the current worktree before using a required MCP server. The prompt `Check Codex MCP availability without paid calls` runs the following discovery for all three servers. Repeat it in a fresh Codex session in each checkout being verified, including a sibling ticket worktree.

- Report Context7, Playwright and OpenRouter individually as available or unavailable, based on the live tool catalog in that session. Configuration in `.codex/config.toml` alone cannot establish availability. Use read-only tool discovery, without invoking paid tools or passing athlete data.
- If a required server is absent or its discovery fails, block only the dependent operation and continue unrelated work. For Context7, restore the Context7 integration and restart Codex before library/API work. For Playwright, restore the Playwright MCP registration and runtime in Codex before browser or parity work. For OpenRouter, restore the project MCP registration if missing, have the owner authorize the registered server in Codex if needed (`codex mcp login openrouter`), and restart the session before retrying required model or provider lookups. Follow the existing topic rules for documented fallbacks.
- Report only the server name, availability and applicable recovery steps. Never include raw connection errors, credentials, private configuration, environment variables or athlete data in the report. Do not sign in or change global configuration as part of the check.

### Codex delivery benchmarking

Use this optional, read-only measurement procedure when reviewing Codex delivery usage. Compare **OpenAI-only** personal audit summaries supplied by the owner from the same observation period and with the same accounting definitions. Keep summaries private; use synthetic values in shared examples. Leave the existing delivery instructions, model routing, eligibility and approval gates in force.

1. Group completed tickets by risk label, UI scope (yes/no), build mode (`lightweight`, `hybrid`, `fast-track`, or delegated full), and comparable size and scope. Report sample sizes, date range and model/effort provenance. Separate full build modes when comparing usage; combine comparable full low-risk harness PRs for the quality review. Flag unmatched cohorts and exclude them from comparisons. Compare medians per ticket and retain the role breakdown for Phase A/C automatic reviews, Phase B builders and main-session work, including child usage. Count each child once when computing ticket totals; if a parent total includes children and cannot be disaggregated, flag coverage as ambiguous.
2. For each role report fresh input (total input minus cached input when both are measured), cache share (cached input / total input), output, measured request count where available, and child invocations/usage. Include retries, review findings and confirmed defects, time from work start to draft PR, and human interventions. Keep actual request counts separate from approximations based on turns or tool calls. Label estimated counts and unknown values individually; an absent field is unknown, and exclude it from the corresponding median. Report the resulting denominator for each metric. If data cannot distinguish repeated reads from large tool results, record that gap. Do not extrapolate savings from incomplete or unmatched data.
3. Rank avoidable repeated reads (including repeated logs and context across review calls) and oversized tool results by observed fresh-input volume before considering model changes. Preserve independent reviews and every applicable gate; use existing scoped reads, batched checks and bounded results. Treat any model change as a separate proposal subject to the existing routing rules and quality evidence.

**Worked example — entirely synthetic, no local telemetry.** Two comparable low-risk, non-UI full tickets of the same size, both delegated, using the same OpenAI-only accounting period and model tiers. Tokens are in thousands; role rows are exclusive and the main-session row excludes children. `R` is a measured request count; `E` means estimated. Review and builder rows are child usage. Cache share uses cached / (fresh + cached).

| Ticket / role | Fresh input | Cached input / share | Output | Requests | Child invocations | Retries |
|---|---:|---:|---:|---:|---:|---:|
| A automatic reviews | 24 | 6 / 20% | 3 | 8 R | 2 | 1 |
| A builder | 18 | 12 / 40% | 4 | 12 R | 1 | 2 |
| A main | 8 | 2 / 20% | 1 | 4 R | 0 | 0 |
| B automatic reviews | 12 | 8 / 40% | 3 | 6 E | 2 | 0 |
| B builder | 20 | 20 / 50% | 5 | 10 R | 1 | 1 |
| B main | 8 | 2 / 20% | 1 | unknown | 0 | 0 |

A totals 50k fresh input, 20k cached (28.6% share), 8k output, 24 actual requests, three children and three retries. B totals 40k fresh, 30k cached (42.9%), 9k output, three children and one retry. B has ten confirmed requests in the builder alone; its whole-ticket request count is unknown. The two-ticket medians are 45k fresh, 8.5k output and three child invocations (n=2 each); the actual whole-ticket request median is 24 (n=1). Modest sample sizes give no savings estimate. A recorded two pre-merge review corrections, B one; draft times were 35 and 45 minutes (median 40), human interventions 0 and 1 (median 0.5). Post-merge defects are unknown until linked evidence matures. A third UI ticket or a high-risk ticket would occupy a separate, unmatched cohort.

Synthetic attribution for A's 24k review fresh input identifies 9k from repeated reads of the same excerpts and 5k from large tool results, measured as distinct portions; remaining 10k is unattributed. First investigate repeated reads (9k), then bound results (5k), then consider model changes only with valid quality and usage evidence. B's attribution is missing. These are investigation priorities, not achievable token savings; existing gates still apply.

**Ten-merge quality review (ADR-0035).** At ten merged lightweight tickets and every ten thereafter, compare mature lightweight, hybrid and comparable full low-risk harness PRs with a fixed 30-day observation window after each merge. Count each mature PR once if a linked fix or revert confirms a regression introduced by that PR within its window. Report affected PRs / mature PRs per group and separately list immature, missing or ambiguous cases, review corrections and metrics from step 2. Prefer comparable risk, UI scope and size across modes. Investigate any escaped safeguard change immediately; use the existing ADR review and eligibility process for recurring defects. Small samples and incomplete links cannot establish safety.

Synthetic ten-merge checkpoint, with complete links for mature records:

| Mode | Merged | Mature | Immature | PRs with confirmed regressions | 30-day rate | Pre-merge review corrections |
|---|---:|---:|---:|---:|---:|---:|
| Lightweight | 10 | 8 | 2 | 1 | 1/8 = 12.5% | 3 |
| Comparable full | 9 | 6 | 3 | 1 | 1/6 = 16.7% | 4 |
| Hybrid | 4 | 3 | 1 | 0 | 0/3 = 0% | 2 |

One additional unmatched full UI PR is excluded. If a mature record has a missing link or ambiguous attribution, list it separately and report both the known count and the evidence gap rather than presenting an apparent zero-defect record as verified. Review corrections are findings addressed before merge and do not enter the regression numerator. For the checkpoint also report per-mode median fresh input, output, invocations, time to draft PR and human interventions; here those summaries are unavailable, so no usage or safety advantage is established.

## Antigravity actions

- Read the [Antigravity rule](../rules/antigravity.md) for scoped triggers, file limits, native tool contracts, workspace subagents and design/browser artifacts. Use the [Antigravity maintenance procedure](apply-ticket/references/harness-maintenance.md) for eligible tickets. Use `make antigravity-worktree issue=<n>` for a fresh Antigravity worktree as described in the [worktree reference](apply-ticket/references/worktree-setup.md).
- Use `update_steps` and `update_focus` for progress, `ask_question` for the human gates, and `write_file` with `ArtifactMetadata` and `RequestFeedback: true` for plan/design artifacts. Use `invoke_subagent` with the following routing for full delivery (ADR-0035):
  - Plan critic: low risk uses `TypeName: "plan-critic", Model: "flash"`; high risk uses a cross-vendor top-tier reviewer with `plan-critic` roster and `"pro"` fallback. For review gates, `risk:high` or `model:opus` selects `"pro"` and `risk:low` selects `"flash"` where the gate uses a same-vendor reviewer.
  - Builder: `TypeName: "self", Role: "Phase B Builder"`, model `"inherit"` by default, `"flash"` for routine CRUD, UI templates or test-only work, `"pro"` only for `builder:pro`. Use `send_message` to resume the same builder after resolving a blocker.
  - Review: low risk uses one combined AC-skeptic and code-reviewer on the opposite vendor's standard tier, with two parallel `"flash"` reviewers as fallback. High risk uses `ac-skeptic` on `"pro"` in parallel with a cross-vendor top-tier code reviewer, falling back to `code-reviewer` on `"pro"`.
  - Load the [cross-vendor reference](apply-ticket/references/cross-vendor-review.md) only for high-risk plan criticism and Phase C reviews. `swarm` (`models`, `add`, `kill`) is authorized for those read-only gates; kill immediately after the verdict and never use it for Phase B. Re-review under `code-reviewer-r2` after acceptance fixes.
- Use the [workspace subagent definitions](../plugins/ai-trainer-agents/agents/) for `plan-critic`, `design-critic`, `ac-skeptic` and `code-reviewer`. Use the native `browser` subagent for ad-hoc checks and Playwright MCP for design parity.

### Specialist tool mapping

| Skill | Action | Antigravity path |
|---|---|---|
| `add-sport` | parallel drafting | concurrent `invoke_subagent` calls or a `run_workflow` script. |
| `research-knowledge` | web search | `search_web`. |
| `stage-knowledge` | scratch manifest write | `write_file` into the conversation scratch directory (`<appDataDir>/brain/<conversation-id>/scratch/`), never into the repo. |

## Subagents

The plan critic runs a closed checklist, the design critic audits mocks, the acceptance skeptic challenges ACs against the diff, and the code reviewer checks correctness, security, tenancy, typing and ADR compliance. Two orchestration shapes recur in the skills: Fan Out & Synthesize (`add-sport`) and Adversarial Verification (`apply-ticket`'s skeptic).

## Related

- **Rules** (path- and topic-based coding standards): [../rules/README.md](../rules/README.md)
- **Main instructions**: [../../AGENTS.md](../../AGENTS.md)
- **Ticket templates**: [../../docs/templates/README.md](../../docs/templates/README.md)
