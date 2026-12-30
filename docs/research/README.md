# Research

Cited findings that tickets and ADRs build on (ADR-0001, amended 2026-10-31). A research document informs and decides nothing: the PRD owns what, ADRs own how. A finding that should change a decision is proposed through `/update-docs`.

## Documents

| Document | Covers | Read it before |
|---|---|---|
| [onboarding-baseline.md](onboarding-baseline.md) | Six synthetic onboarding paths, repeated Gym answers, chat tasks and verified logs | Onboarding and first-useful-action tickets after #1011 (ADR-0028, PRD 0015 F1, F2, F6, F20, F21) |
| [onboarding-comparison.md](onboarding-comparison.md) | Counterbalanced tap vs tap + AI onboarding study protocol, scripted prototype counts (#1018), AC 4 rubric, and open human-cohort blocker (#1019) | Deciding on a tap-only vs optional-AI onboarding pilot or revising onboarding requirements (PRD 0018 / PRD 0015 F1, F2, F6, F20, F21; ADR-0042 / ADR-0028) |
| [mcp.md](mcp.md) | MCP tool design, server patterns, FastMCP and Pydantic AI versions | Building the MCP server or a tool (ADR-0010) |
| [knowledge-base.md](knowledge-base.md) | Ingestion, parsers, chunking, citation locators, evidence handling | Knowledge storage or ingestion (ADR-0011, ADR-0033) |
| [knowledge-ingestion-at-scale.md](knowledge-ingestion-at-scale.md) | Thousands of sources: bulk and bucket import, an admin token or MCP server for an agent pipeline, open-access supply (PMC, Europe PMC), licences, one document model and source template, enrichment, chunking by input type, ingestion load | Any ingestion, upload or chunking ticket after #422 (ADR-0033, #423–#427) |
| [hybrid-search.md](hybrid-search.md) | Vector and full-text fusion, HNSW, English and Polish search, cheap retrieval checks | Search, or a better exercise shortlist (ADR-0031, ADR-0033) |
| [exercise-media.md](exercise-media.md) | Where exercise pictures could come from: open sets and their licences, Gym visual, Claude-written SVGs, an image model; coverage of the first gym session; samples | Choosing or importing a media source for F24 (ADR-0031, M2m) |
| [machine-photos.md](machine-photos.md) | `z-ai/glm-5.3-flash` at `effort: low` reading gym machine photos across OpenRouter upstreams: image support, ZDR, image tokens, cost, latency, accuracy and G14 headroom | Configuring `gym.machine_read` and M2p machine-photo tickets (ADR-0037, ADR-0026) |
| [agent-production-access.md](agent-production-access.md) | Read-only deployment records, telemetry queries and scoped app reads | Production diagnostics or access changes (ADR-0023, ADR-0030, ADR-0036, #793) |
| [langsmith.md](langsmith.md) | Tracing privacy modes (`hide_inputs`/`hide_outputs`, `LANGSMITH_OTEL_ONLY`), pricing, EU endpoint, retention, Pydantic AI OTLP support, and comparison with Grafana/`llm_calls`/Pydantic Evals | Considering LangSmith or expanding LLM trace inspection (ADR-0007, ADR-0018, ADR-0030, ADR-0034, #810) |
| [workflow-orchestration.md](workflow-orchestration.md) | Plain async, `pydantic-graph`, LangGraph (Graph & Functional API), and Pydantic AI durable execution (`DBOS`, `Temporal`, `Prefect`): tables, migrators, saved state, crash replay, streaming, `uv.lock` footprint, ADR checks, and M4 measurement slice | Designing or building M4 planning-flow orchestration (PRD 0014 B9–B11, F4; #818) |
| [cycling-intervals-icu.md](cycling-intervals-icu.md) | Auuki ↔ Intervals.icu API bridge, OAuth 2.0 scopes, workout DSL, webhooks, Strava caveat, and orchestrator-agnostic design | Designing or building cycling platform sync and workout push (ADR-0040, PRD-0015) |
| [model-swap-2026-12.md](model-swap-2026-12.md) | `deepseek/deepseek-v4.1-flash-1214` against `z-ai/glm-5.3-flash`, and Jev 1.14 and 1.16 against 1.13, on our own evals: accuracy, effort, call times, what was not measured | Changing a text model default or `DECISION_MODEL` (ADR-0020, ADR-0026) |
| [osm-polish-climbing-gyms.md](osm-polish-climbing-gyms.md) | OpenStreetMap coverage of 34 active Polish climbing gyms, Eiger (Wrocław, Fabryczna 10) tag verification, token-safe Overpass QL filter, missing `indoor=yes` handling, Overpass vs Geofabrik fallback, and ODbL attribution | Building M2b `VenueDirectorySource` / `import-venues` (ADR-0027, PRD 0015 B32, G10; #1024) |

A link here may point at a document its research ticket hasn't written yet.

## Trusted sources

Cite only these, primary sources first:

1. **Specifications and official documentation:** the MCP specification, PostgreSQL's manual, a library's own docs (through context7, naming the version).
2. **Upstream code and release notes** of the project concerned.
3. **Engineering writing by the makers** of the technology, such as Anthropic on MCP and tool design, or pgvector's README on hybrid search.
4. **Peer-reviewed papers**, naming the venue, such as the reciprocal rank fusion paper.
5. **OpenRouter facts** from its MCP server, with the tool and the date (`.claude/rules/openrouter-mcp.md`).
6. **Law and court rulings** from their official publisher, such as EUR-Lex for EU legislation and CJEU judgments, citing the case number and the paragraph.

Never cite SEO or tutorial blogs, vendor marketing, forum answers, unattributed benchmarks or an AI-written summary. They can point to a primary source, and the primary source is what gets cited.

## Rules

- Copy [the template](../templates/research.md). One document per topic, named as above.
- Every claim links its source, with a version or read date. A claim with no trusted source goes under Open questions, never in as fact.
- Keep to choices this project has to make. Check every recommendation against the ADRs and the `CLAUDE.md` non-negotiables.
- Reading is free: a research ticket sends no athlete data anywhere and makes no paid model call, unless the ticket names the spend and the owner approves it in the plan gate (in which case the script stays outside the repo and no raw input, photo, or model response text is committed).
- Tickets that implement the area list the document in References, and `/apply-ticket` reads it while grounding the plan.
- When a later ticket proves a finding wrong, correct the document in that ticket's PR.
