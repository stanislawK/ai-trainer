---
trigger: manual
---

# Agent rules by topic

Rules load automatically when editing files that match their path scope or topic. Read the relevant rule before working in that area.

| Rule | Scope | Governs |
|---|---|---|
| [context7.md](context7.md) | *Model decision* | **When:** working with or asked about a library, framework, SDK, API, CLI or cloud service (React, Prisma, FastAPI, Tailwind, htmx 4, Pydantic AI v2, FastMCP, etc.). **How:** Use Context7 MCP to fetch current docs instead of training data. Fetch one concept per query. Do not use for: refactoring, business logic, code review. |
| [openrouter-mcp.md](openrouter-mcp.md) | *Model decision* | **When:** choosing or comparing a model or provider routing, explaining a slow or failing OpenRouter call, checking prices or benchmarks. **How:** OpenRouter MCP read-only tools (`list-models`, `get-model`, `list-model-endpoints`, `get-endpoint-uptime-history`, `get-generation`); cite tool and date. Paid tools only when the owner asks, never with athlete data. Not for app traffic or evals (ADR-0026). |
| [python.md](python.md) | `**/src/**/*.py` | Layering (hexagonal), strict typing, Pydantic validation at boundaries, user scoping, time port, external source ports, Europe-first units and grade scales (PRD 0008 G15), SOLID principles. Never `datetime.now()` outside Clock; never prompt text outside tests. |
| [llm.md](llm.md) | `**/src/ai_trainer/llm/**`, `**/src/ai_trainer/mcp/**`, `**/src/ai_trainer/knowledge/**`, `**/evals/**` | Prompts as files only (TemplateStr), model IDs from Settings, Europe-first units and grades in templates and datasets with imperial and V/YDS best effort (PRD 0008 G15), eval runs with `/tune-prompt`, an `llm_calls` row per call plus content-free OTLP traces, safety-first (wellbeing_or_injury), dates carry timezone, clarifications as choice cards, external data cached with source attribution, Jev decision sets as files with conservative thresholds tuned on feedback and a fallback (ADR-0020, ADR-0034). |
| [mcp.md](mcp.md) | `**/src/ai_trainer/mcp/**` | FastMCP 4 as a direct dependency, tool names, descriptions and result sizes, the `ToolResult` name clash, `mask_error_details`, `tool_error_behavior` left at `'retry'`, identity guarded in the host hook and in `current_user_id(ctx)`, no session state, tests through `Client(server)` and the real hook (ADR-0010, `docs/research/mcp.md`). |
| [tests.md](tests.md) | `**/tests/**/*.py` | TDD (red → green → refactor), unit/integration/e2e split, no network (models.ALLOW_MODEL_REQUESTS = False), frozen time, fakes over mocks, tenancy tests, MCP tools via FastMCP Client(), pytest-asyncio auto mode, e2e asserts behavior not pixels. |
| [web.md](web.md) | `**/src/ai_trainer/web/**` | htmx 4 (not 2), type→feature template layout, partials for HX-Request, daisyUI 5 + Tailwind with the Liquid Glass theme and glass utilities only, Liquid Glass v4 for new elements (`mat-content`, `lg-*` controls, no glass on glass) (ADR-0019), built from the Claude Design mock via `/implement-design`, mobile first, dark default, skeletons and the thinking indicator, SSE streams, user strings in templates, CSRF on POST, AI changes as confirm/edit/discard cards, ambiguity as choice card with option IDs. |
| [migrations.md](migrations.md) | `**/migrations/**`, `**/tests/migrations/**` | Alembic autogenerate + review, never edit applied migrations, new user tables get user_id + CASCADE delete + index, vectors use HNSW index, expand/contract and forward-only in production, squawk + upgrade-with-data test (ADR-0024). |
| [docs.md](docs.md) | `**/docs/**/*.md` | PRD owns *what*, ADR owns *how*. Exact one Approved PRD at a time. Only humans set Approved/Accepted. Stack decisions lock rules/skills. File numbers never change. Supersede old docs with links. |
| [antigravity.md](antigravity.md) | `**/AGENTS.md`, `**/.agents/**` | Antigravity-specific rules and gotchas: 24 KB rule cap, `trigger`/`globs` frontmatter, skill/subagent schemas, `PreToolUse` explicit `decision` requirement, global MCP namespace, and Claude Code coexistence. |
| [operability.md](operability.md) | `**/README.md`, `**/Makefile`, `**/Dockerfile`, `**/compose.yaml`, `**/compose.prod.yaml`, `**/deploy/**`, `**/.github/workflows/**` | Keep README and the Makefile in sync with what the app actually does; Makefile targets wrap existing commands rather than inventing new ones; record non-obvious build/runtime gotchas in the relevant ADR's Consequences. |

## Quick lookup

- **"I'm editing Python code"** → read [python.md](python.md)
- **"I'm writing tests"** → read [tests.md](tests.md)
- **"I'm building an LLM feature"** → read [llm.md](llm.md)
- **"I'm adding an MCP tool or changing the server"** → read [mcp.md](mcp.md)
- **"I'm adding a web page or form"** → read [web.md](web.md)
- **"I'm writing a database migration"** → read [migrations.md](migrations.md)
- **"I need a library API"** → read [context7.md](context7.md)
- **"I'm picking a model, an upstream, or debugging a slow LLM call"** → read [openrouter-mcp.md](openrouter-mcp.md)
- **"I'm creating or updating docs"** → read [docs.md](docs.md)
- **"I'm editing `AGENTS.md` or `.agents/`"** → read [antigravity.md](antigravity.md)
- **"I'm touching the Dockerfile, compose.yaml, README or Makefile"** → read [operability.md](operability.md)

## Related

- **Skills** (how to execute structured tasks): [../skills/README.md](../skills/README.md)
- **Main instructions**: [../../AGENTS.md](../../AGENTS.md)
- **Architecture & decisions**: [../../docs/adr/README.md](../../docs/adr/README.md)
