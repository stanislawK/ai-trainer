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
| [coverage](coverage/SKILL.md) | Raise line coverage to 100% in touched modules | After tests pass, before committing | `/coverage` |
| [run-tdd](run-tdd/SKILL.md) | Test-first development loop | When coding features with TDD (red → green → refactor) | `/run-tdd` |
| [explain](explain/SKILL.md) | Plain-language explanation of a ticket, PR, commit, branch, or code area | Onboarding to a change or area with a worked ai-trainer example and doc citations; read-only | `/explain [#<n> \| <commit> \| <branch> \| <path-or-topic>]` |

## Non-invokable references

**OpenRouter facts:** There is no skill for this. For model, upstream, price, benchmark or live-latency questions, the [openrouter-mcp rule](../rules/openrouter-mcp.md) applies: read-only OpenRouter MCP tools, cited with the date.

**Library lookups:** There is no skill for this. When you need to look up a library, framework, or SDK API, the [context7 rule](../rules/context7.md) applies automatically — it tells you to use Context7 MCP instead of training data. See the rule for the workflow.

## Execution gates

How `/apply-ticket` gates a ticket (ADR-0001 as amended by ADR-0035):

- **Plan.** The `plan-critic` checks the plan against a closed checklist (same-vendor subagent for `risk:low`, cross-vendor `swarm` worker on the opposite vendor's top tier for `risk:high`, with subagent fallback). A human plan gate (`ask_question`) is added for `risk:high`, a second failed check, a doc conflict, a migration contract step or an L size. The plan is always posted on the issue. No product code before it passes.
- **Acceptance.** For UI tickets only: a human tries the change on `make start`, served from the ticket's worktree, following the agent's step-by-step script. They also approve any screenshots under `.acceptance/<issue#>/`. The answer is Pass / Fail / Blocked; the agent never self-certifies (ADR-0001). Other tickets put their commands and output in the PR's Acceptance section.
- **Review.** On `risk:low`, one combined two-pass cross-vendor `swarm` worker runs both AC skepticism (`acs.md`) and `code-reviewer` (`diff.patch`) in one pass (with `"flash"` subagent fallback). On `risk:high`, `ac-skeptic` (same-vendor `"pro"` subagent) and cross-vendor `code-reviewer` (opposite vendor top tier, with `"pro"` subagent fallback) run separately in parallel. Then the agent opens a **draft** PR. The owner reviews it on GitHub, marks it ready and merges it. `/apply-ticket <n> --review` answers the review comments.

## Subagents

`.agents/plugins/ai-trainer-agents/agents/` holds the read-only subagent definitions (and canonical rubrics for cross-vendor `swarm` review workers) the delivery loop spawns:
- `plan-critic`: a closed-checklist gate on the plan (subagent on `risk:low`; cross-vendor `swarm` worker on `risk:high` with subagent fallback);
- `design-critic`: a closed-checklist Liquid Glass v4 & ADR-0019 gate on Design Studio mocks before human review (`/design-screen`);
- `ac-skeptic`: tries to disprove each AC from the diff alone (separate parallel subagent on `risk:high`; folded into Pass 1 of the combined cross-vendor reviewer on `risk:low`);
- `code-reviewer`: structured local diff reviewer for bugs, security, tenancy, typing, and ADR compliance (cross-vendor `swarm` worker with subagent fallback; combined two-pass with AC skepticism on `risk:low`, separate parallel pass on `risk:high`).

Two orchestration shapes recur in the skills: Fan Out & Synthesize (`add-sport`) and Adversarial Verification (`apply-ticket`'s skeptic). Reuse those terms rather than inventing a new shape when editing a skill.

## Related

- **Rules** (path- and topic-based coding standards): [../rules/README.md](../rules/README.md)
- **Main instructions**: [../../AGENTS.md](../../AGENTS.md)
- **Ticket templates**: [../../docs/templates/README.md](../../docs/templates/README.md)
