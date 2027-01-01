# ADR 0008 — Conversation routing and prompt templates

| | |
|---|---|
| Status | Accepted |
| Date | 2026-09-16 |
| Related | PRD-0001 (G2, G3, G5, G6, G9, B1, B3, B14, B17), PRD-0003 (B23, F15), ADR-0006, ADR-0007, ADR-0009, ADR-0010, ADR-0014, ADR-0015 |

## Context

A chat message can log a session, ask a question, change a plan, or several of these at once (B14). One large agent prompt is expensive, hard to test and inconsistent. The project owner proposed classifying each message first and then running an intent-specific prompt template.

## Decision

**Pipeline** — a deterministic workflow; agents run only inside specialists:

```
message + recent turns
  → Router (template "router", small model) → list[Intent]
  → Dispatcher: safety first, then message order
  → one specialist per intent (template; tools only where data is needed)
  → outputs combined into one streamed reply
```

**Intents** — a discriminated union on `kind`; every intent carries a confidence (0–1) and the text span it covers:
`log_session(sport)` · `edit_session` · `ask_training_question` · `request_plan` · `adjust_plan` · `request_report` · `update_profile` · `wellbeing_or_injury` · `chitchat` · `unclear`.
The `sport` values are generated from `SportRegistry` (ADR-0006). For `log_session`, the specialist is the sport plugin's extraction template.
From router v3 the output carries the same choice as one intent object with a `kind` enum and a `sport` that only `log_session` names, in place of the union (ADR-0026 step 7, #191).

**Router rules:** `wellbeing_or_injury` is handled first (G3). `unclear`, or a confidence below the threshold in settings, produces a structured `Clarification` — a short list of options to pick from, not a free-text question (B3, B17, ADR-0015). The router and every specialist see the last `chat_history_turns` messages (one setting), so follow-ups like "oh, and 2 more 6B" resolve.

**Sport inference (B23).** The router infers the `sport` of every `log_session` intent and does not ask when it can guess. Its deps carry the athlete's own sports and the sports of their most recent sessions, next to the recent turns. An athlete with one sport gets that sport without a model guess. A sport confidence below its own threshold in settings produces a `Clarification` offering only the athlete's sports that stay plausible, never the full registry. When Jev's likeliest sport for a log is not one of a multi-sport athlete's, there is no question and the LLM router decides ([ADR-0020](0020-decision-models.md), #1022). A confident guess goes straight to the extraction specialist; the draft card shows it and the athlete can change it there. Each reply part records the sports it is about, so the UI can draw the reply glyph (F15, ADR-0019).

**Prompt templates:**

- A typed registry in `src/ai_trainer/llm/prompts/`. Each `PromptTemplate` declares `id`, `version`, `locale` (only `en` in v1), a deps model (the template's variables), a Pydantic output model, and a model settings key.
- Bodies are files at `src/ai_trainer/llm/prompts/<id>/v<N>.<locale>.md`, loaded as Pydantic AI `TemplateStr` (Handlebars-style `{{var}}`). Variable names are validated against the deps model when the agent is built.
- The persona (`src/ai_trainer/llm/prompts/_persona/v<N>.en.md`) is the static instruction of every user-facing agent; the specialist template is added as dynamic instructions.
- Every user-facing template's deps model carries `today`, `now_local` and `timezone`, so relative dates resolve without a tool call (ADR-0014).
- Pydantic AI's YAML `AgentSpec` is not used: it describes outputs as JSON schema and would lose the Python output types.
- MCP prompts are user-selected templates in MCP clients, not an internal pipeline step. Selected templates may later be exposed through FastMCP `@mcp.prompt`, generated from this registry.

### Invariants

1. No prompt text in Python string literals outside tests.
2. A template version with a committed eval baseline is never edited in place. A change is a new `v<N+1>` file; the registry selects the active version.
3. A template gets an eval dataset before it becomes active (G6, ADR-0009).
4. The safety intent is always handled before any other intent in the message.
5. The router never writes data; specialists produce drafts and proposals (ADR-0010).

## Consequences

- Owner-directed amendment, 2026-09-23 (PRD 0003, B23 and F15): sport inference and the recorded reply sports. The router eval dataset gains sport-inference cases (single-sport athlete, sport given by units or grades, a sport settled by recent sessions, a truly ambiguous message).

- The `/tune-prompt` skill implements invariants 2–3.
- Owner-directed amendment, 2026-09-29: chat history and the M1 skeleton.
  - **History.** Each user's chat is stored in a user-owned `chat_messages` table. A row holds the role, the text, the sports the reply is about (F15), the template ID and version that produced it, and `created_at`.
  - The router and every specialist get the same last `chat_history_turns` messages. There is no summarisation; a new ADR takes that up once real conversations outgrow the window.
  - **Skeleton routing.** Until each specialist exists:
    - the dispatcher sends `chitchat`, `unclear` and `wellbeing_or_injury` to the `chitchat` specialist. The persona carries G3, the chitchat eval dataset includes safety cases, and invariant 4's ordering still holds;
    - every other intent gets a fixed "not yet" reply rendered from a template file, with no model call;
    - as each specialist ships, it replaces its intent's fallback;
    - `unclear` produces a `Clarification` again once ADR-0015's choice card lands with M1 logging.
- Owner-directed amendment, 2026-10-09 (#81): text output for replies. A template that writes the athlete's reply declares `str` output instead of a Pydantic output model, so the reply can stream as text (F1). The first such template is the `chitchat` specialist. Templates whose output the app reads, such as the router and extraction, keep their Pydantic output model. Its eval dataset grades the text with `LLMJudge` rubrics (ADR-0009).
- Skeleton dispatcher details, approved at #82's plan gate, 2026-10-09:
  - Intents bound for the same specialist share one call. `chitchat`, `unclear` and `wellbeing_or_injury` make one `chitchat` call that sees the whole message, so "my knee hurts, also hi" is one reply with the pain first. Every intent without a specialist shares one "not yet" reply. Parts are ordered safety first, then by message order.
  - Each part is its own `chat_messages` row, with its template ID and version and the sports it is about (the "not yet" part carries its `log_session` sports).
  - The "not yet" text is a fixed reply file, `llm/prompts/not_yet/v<N>.en.md`, read through `PromptRegistry.load_fixed_reply`. It is never sent to a model, so it needs no eval dataset.
  - Nothing is saved until every part came through. A router or specialist failure ends the stream with a retryable error, and a retry streams a fresh reply. A message already answered replays its saved reply with no model call.
  - A reply belongs to the athlete message it follows: its rows come after that message and before the next one, by `created_at`. Each part is stamped one microsecond after what it follows, counted from the message, not from when the reply was saved. A reply that finishes after the athlete has already sent their next message still sorts under the message it answers, and that next message never replays it. The parts are saved together in a task the reader's disconnect can't cancel.
  - Router confidence is not used yet. A low-confidence intent is routed like any other until ADR-0015's choice card brings back the threshold setting.
  - The app sends the model the same instructions the eval runs sent: `PromptRegistry.render_instructions` renders persona and template exactly as `build_agent` does, and the eval CLI loads its templates from the app's `build_prompt_registry`.
- A mixed-tier fan-out inside a specialist (several fast/cheap model calls gathering or summarizing sources in parallel, one stronger model composing the final reply) is worth considering once a multi-source specialist exists (e.g. multi-session report generation) — not decided here; revisit in the ADR that introduces that specialist.
- Owner-directed amendment, 2026-10-10 ([ADR-0020](0020-decision-models.md)): a **Jev fast path** may run before the router. A message the decision set `router_fast` answers with one intent above its thresholds is dispatched straight from that answer, with the whole message as its span. Everything else (several requests, low confidence, `unclear`, a timeout) goes to the LLM router as before. A Jev **safety screen** runs in parallel and can only add `wellbeing_or_injury` (invariant 4 holds). The sport probabilities from `router_fast` are where B23's plausible sports come from once the choice card lands. Decision sets are versioned files under `src/ai_trainer/llm/decisions/`, so invariants 1–3 cover them too.
- Router call settings, approved at #127's plan gate, 2026-10-10: the router samples at temperature 0 and allows 2 output retries (`PromptTemplate.temperature` and `output_retries`, applied by `build_agent` and passed to `LlmGatewayPort.run`), so one malformed reply no longer aborts a 132-call eval run. Each intent's fields are ordered `kind`, `sport` (on `log_session`), `span`, `confidence`, so the number is written after the intent is chosen. On its own, this ordering made no measurable difference; the upstream pin in ADR-0007 did.
- Amended by [ADR-0021](0021-conversations-and-retention.md), accepted 2026-10-12: chat history is scoped to a conversation. Each `chat_messages` row belongs to one conversation, and the router and every specialist get the last `chat_history_turns` messages **within the current conversation** only. A new conversation sends no turns (B13, B24).
- Owner-directed amendment, 2026-10-21, at #161's plan gate (PRD 0005 B1, B14, F15, G14): a reply with several parts no longer fails whole when one extraction fails. This narrows the #82 rule "nothing is saved until every part came through".
  - **Partial failure.** An extraction that fails while another part of the reply came through is saved as its own part: the fixed reply `llm/prompts/draft_failed/v<N>.en.md`, carrying that sport. The other parts and their drafts are saved as usual. The reply fails whole, and a retry streams a fresh one, only when no part made by a model came through, or when the chitchat stream fails.
  - **Retry.** A failed part's Retry (`POST /messages/{part_id}/retry-draft`) re-runs only its sport's extraction, reading the log as of when it was sent (ADR-0014). It then rewrites that `chat_messages` row in place: the text and template become the draft's intro line and the extraction template, and the row keeps its place and sports. The pending draft is stored under it. The rewrite is a conditional update on the `draft_failed` template, so two retries at once leave one draft. A retry that fails changes nothing, and no session is written (ADR-0022 invariant 3).
  - **Concurrency.** The extractions of one message start at once and are streamed in message order, so a log of two sports waits about as long as its slower extraction (G14).
- Owner-directed amendment, 2026-11-02, at [#421](https://github.com/stanislawK/ai-trainer/issues/421)'s plan gate (PRD 0011 B40, G3, M2q): the first answer specialist, and how a question counts as a sport.
  - **Answer templates.** A plugin may name an answer template (`SportPlugin.answers`, `<sport>.answer`). It writes a streamed text reply from the athlete's own history, read through the MCP tools (ADR-0010). Gym's is `gym.answer`. Its deps carry the message, the recent turns and the time context, never the athlete's identity.
  - **Which intents.** `ask_training_question` and `request_report` are both questions here: "How is my bench going?" routes as either. They share one answer part, placed like any other part, after safety (invariant 4).
  - **Which sport.** The intents carry no sport. A Jev set, `question_sport` (ADR-0020), picks `climbing`, `gym`, `cycling` or `none` from the bare message, at `question_sport_threshold` in `Settings`. It runs only when the message holds a question, so a log turn pays nothing (G14). Then:
    - a confident sport with an answer template goes to that sport's specialist;
    - a confident sport without one gets "not yet", carrying that sport;
    - no confident sport, or a Jev failure: the athlete's only sport stands in, when they have exactly one;
    - otherwise "not yet", with no guess and no choice card.
  - **Why no card.** The rule never guesses between sports, so B3, B17 and ADR-0015 hold. A card was weighed and left out: it needs a new resume path, and most of its options would answer "not yet". Its cost: a multi-sport athlete whose question names no sport ("How was my week?") gets "not yet" until more sports have specialists or cross-sport reports land (M2).
  - **Failure.** An answer that fails, including a tool that keeps failing or a loop past its request cap, fails the reply whole, like chitchat: the chat's retry row, and a retry streams a fresh reply.
  - **"Not yet".** `not_yet/v2.en.md` replaces v1's outdated text. v1 stays on disk, because saved rows name it.
- Owner-directed amendment, 2026-11-30 (PRD 0014 B23, B40): a follow-up question takes its sport from the conversation's latest answer. This narrows the #421 rule above, for questions only, the way [ADR-0026](0026-llm-latency-plan.md) step 5 already does for follow-up logs.
  - **The rule.** When Jev's `question_sport` names no confident sport, or fails, the sport of the conversation's latest answer stands in, before the athlete's only sport. It applies when the latest reply in the recent turns (`chat_history_turns`, this conversation only, ADR-0021) has an answer part of exactly one sport (its row's `<sport>.answer` template and `sports`), and that sport is still one of the athlete's. Otherwise the #421 order holds: the athlete's only sport, else "not yet". A confident Jev sport always wins, so "and my climbing?" after a gym answer is not sent to gym.
  - **Why it holds B3 and B17.** It never guesses between sports: B23 already counts the current conversation as context, and the latest reply is what the athlete is answering. It reads the turns the reply already loads, so it adds no model call and no query, and a log turn pays nothing (G14).
  - **Left out.** A short follow-up that the router or Jev reads as chitchat ("And squat?") still goes to chitchat. No field chat shows this yet. Changing how a message's intent is read is its own change, made when a chat shows it.
- Owner-directed amendment, 2027-01-01, at [#1087](https://github.com/stanislawK/ai-trainer/issues/1087)'s plan gate (PRD 0019 B8, B58): a question about the athlete's own training plan goes to a cross-sport answer specialist, `plan.answer`.
  - **Detection.** `question_sport` v2 asks a second question in the same Jev call, `about_plan`: a probability that the question is about the athlete's own training plan or planned schedule. It still runs only when the message holds a question, so there is no extra call and no router change. At or above `question_plan_threshold` (default 0.7, in `Settings`) the question goes to `plan.answer`. Below it, or when Jev fails, the #421 and 2026-11-30 rules hold unchanged.
  - **Sport.** A plan question's sport is Jev's confident sport, else none. With none, the tool returns every active plan, at most one per sport, so nothing is guessed and no card is needed (B3, B17, ADR-0015). The sport needs no answer template of its own, so climbing plans work.
  - **Follow-up.** When Jev names no confident sport and the conversation's latest reply was a `plan.answer`, the question stays with `plan.answer` ("and Friday?"), unless Jev puts `about_plan` below `question_plan_floor` (default 0.2, in `Settings`): "how was my week?" needs the history `plan.answer` can't read, so it is answered as any other question, in the plan answer's sport if it had one. When Jev fails, it stays. This mirrors the 2026-11-30 rule. A confident sport always wins.
  - **Tool scope.** `plan.answer` is offered `get_active_plan`, `search_knowledge` and `cite_sources` only, and no other specialist is offered `get_active_plan`. `gym.answer` and `cycling.answer` keep their tools, prompts and smoke sets.
  - **Alternative considered.** A router intent `ask_plan_question`. It needs a new router prompt and `router_fast` set, and collides with #1084, which edits the router's smoke set.
  - ⚠ Until #1084, a reply about a missing plan offers to make one, but asking for it in chat still answers "not yet". The owner accepted this; #1084 is released together with it.
- Amended by [ADR-0037](0037-machine-photos-and-athlete-machines.md), accepted 2026-11-30 from the owner-reviewed machine-photo plan (PRD 0014 B47–B50): a new template, `gym.machine_read`, reads a machine photo into a `MachineReading`. A message with a photo routes to gym without asking, since only athletes with gym see the camera; text sent with it goes through gym extraction, and a question with it goes to `gym.answer` with the reading. The chat history holds the reading as text, never the image.
