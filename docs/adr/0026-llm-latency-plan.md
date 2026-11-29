# ADR 0026 — LLM latency plan

| | |
|---|---|
| Status | Accepted |
| Date | 2026-10-19 |
| Related | PRD-0005 (G14, B1, B16, B23), ADR-0007, ADR-0008, ADR-0009, ADR-0018, ADR-0020, ADR-0025 (picks from its options) |

## Context

A log takes 19–43 s from send to draft card, with a median of 35 s (ADR-0025). Follow-ups in one conversation slow down, and long chains sometimes time out. PRD-0005 G14 bounds a log turn at p50 ≤ 5 s and p95 ≤ 10 s. ADR-0025 left the options to the owner. This ADR records the pick, made 2026-10-19 after a second look at the traffic log and OpenRouter's live data.

- **Two slow calls in series.** A log runs `router` (6–23 s), then `climbing.extract` (5–24 s). Jev takes about 0.35 s.
- **Reasoning cannot be switched off on the current model.** On `z-ai/glm-5.3-flash` it is mandatory: the efforts are `max`, `high` and `low`, and the default is `max` (OpenRouter `get-model`). That is why each call spends 300–900 output tokens to produce about 100 characters of JSON.
- **The upstream pin is a second, independent cause.**
  - `pinned_upstream()` sends `provider.order=["z-ai"]` for router and extract.
  - Over 30 minutes on 2026-10-19, that upstream measured p50 5.2 s, p90 15.1 s and p99 47.5 s, at 36 tok/s.
  - Other upstreams of the same model measured p50 0.35–0.56 s and p90 0.78–1.7 s, at 83–178 tok/s, for the same or lower price.
  - An explicit `order` also "disables sticky-session reordering and load balancing" ([latency guide](https://openrouter.ai/docs/guides/best-practices/latency-and-performance)).
  - One extract call took 23.6 s for 88 output tokens.
- **Follow-ups slow down through reasoning, not input size.** Router input grows only from 2177 to 2346 tokens over a chain. The model deliberates over whether a follow-up continues, repeats or edits an earlier log, and the fixed reply "Check it before it's saved" in history misled it (ADR-0025 Consequences).
- **Extraction carries text it does not need.** It gets the persona and ten turns of history. The assistant turns there are fixed lines that hold no draft content.

## Decision

1. **Measure with one command.** The ADR-0025 scenario becomes a repeatable command. It runs against the running app as a seeded single-sport athlete and adds a chain of eight follow-up logs. It reports send-to-card time per turn, `llm-report` per template, USD per log turn and any timeouts. G14 is judged on its output.
2. **Pick the router and extraction models on measurements.**
   - Candidates are shortlisted from OpenRouter's catalogue, the Artificial Analysis benchmarks and the live endpoint stats, with the reason for every pick and every rejection recorded. Filters: stable/GA, structured outputs and tools, reasoning that is optional or can be lowered, price.
   - Each candidate is measured on latency, USD per log turn and the router and extraction evals.
   - First shortlist: `deepseek/deepseek-v4-flash-0731` and `openai/gpt-6-luna` (both accept reasoning `none`), plus `z-ai/glm-5.3-flash` at effort `low` on a fast upstream.
   - The results table is appended here.
3. **Set reasoning effort per template.** It lives in `Settings` and is sent as `OpenRouterModelSettings.openrouter_reasoning={"effort": …}`. Use `none` where the model supports it, otherwise the lowest supported level (`low` for glm-5.3-flash).
4. **Route upstreams by measured latency.**
   - Replace the hard `order` pin with provider preferences from `Settings` per template: `sort`, `preferred_max_latency`, `quantizations` or `only`, set from step 2's measurements.
   - Send a per-conversation `session_id`, so follow-ups stay on the upstream that holds their warm KV cache.
   - Per-template call timeouts come from the measured p95, so a stuck upstream fails fast.
5. **A follow-up log takes its sport from the conversation.** Three conditions must all hold: Jev is confident the message is a single `log_session`; the conversation's latest draft falls inside the merge window; and that draft's sport is still plausible. The log then goes to that sport's extraction, and the LLM router is skipped (B23 allows inference from "the current conversation"). Otherwise the router decides, as now.
6. **Templates carry only what their task needs.**
   - Templates that never write to the athlete (`router`, `<sport>.extract`) do without the persona.
   - Extraction sees the athlete's own recent messages only, never the fixed assistant lines.
   - Every template puts its dynamic parts (date, time, history, message) after the static instructions, so the static prefix can be cached.
7. **Flatten the router's output schema.** One intent object with a `kind` enum and an optional `sport` replaces the ten near-identical `$defs`.
8. **Investigate background replies.** Accepting a message instantly and preparing the draft outside the reply stream is a spike, not a decision. If G14 still fails after steps 2–7, it gets its own ADR.

### Invariants

1. A ticket that changes latency runs the step 1 command and reports p50 and p95 per log turn, USD per log turn and any timeouts in its PR, compared with ADR-0025's figures. It never edits those figures.
2. A change to a prompt, model, schema, reasoning effort or the router goes through `/tune-prompt`, and evals must not regress (ADR-0009). A Jev threshold changes only through evals (ADR-0020).
3. Model IDs, provider preferences, reasoning effort and timeouts come from `Settings` per template. No provider slug or effort level is hard-coded.
4. Nothing sent to OpenRouter for routing carries user identity: the `session_id` is an opaque per-conversation value, never a user ID or email (ADR-0018, ADR-0020).
5. A sport taken from the conversation must be among the plausible sports for the message. If it is not, the LLM router decides (B23).
6. Only the owner approves a change that meets G14 by raising USD per log turn.

## Alternatives considered

- **No sports set: let Jev pick among all sports** (ADR-0025 option 4). Onboarding requires at least one sport (`src/ai_trainer/application/onboarding.py`), so real athletes never hit this case.
- **Extract alongside the router on speculation** (ADR-0025 option 5). Deferred: steps 2–5 remove the router from most log turns first.
- **One merged route-and-extract call.** It ties routing to one sport's schema, which weakens multi-sport messages and the separate evals.
- **EU in-region routing** (`eu.openrouter.ai`). It requires the Business plan and fails closed. glm-5.3-flash has a single EU endpoint, so there is no fallback ([in-region routing](https://openrouter.ai/docs/guides/features/in-region-routing.md)). Network round trip is about 0.1 s against seconds of generation, so this is a data-residency decision, not a latency fix.
- **Cap or summarise history.** History is too small to matter for latency (ADR-0025). Step 6 trims what extraction sees for accuracy, not size.

## Consequences

- **Tickets** come from `/create-tickets`, one per Decision step. The measurement command (step 1) comes first. The routing change (step 4) is blocked by the model spike (step 2).
- **Agent tooling.** The OpenRouter MCP server (`https://mcp.openrouter.ai/mcp`) is declared in `.mcp.json`, and `.claude/rules/openrouter-mcp.md` tells agents when to use it: model and upstream selection, prices, benchmarks, live endpoint latency and throughput, uptime history and the cost of a generation. It is a build-time tool only; the app calls the OpenRouter API directly ([MCP server](https://openrouter.ai/docs/guides/overview/mcp-server)).
- **Verified 2026-10-19:**
  - Pydantic AI 2.55 (installed) passes `openrouter_reasoning` and `openrouter_provider` (including `sort`) into the request body.
  - OpenRouter lists `reasoning_effort` as supported on every glm-5.3-flash upstream.
- **Verified at #187 (2026-10-19):** Pydantic AI has no first-class `session_id` setting for OpenRouter. OpenRouter reads `session_id` as a top-level request-body field of at most 256 characters, and sticky routing starts from a session's first successful call ([prompt caching](https://openrouter.ai/docs/guides/best-practices/prompt-caching), `search-docs`). The gateway sends it through `extra_body`, which Pydantic AI 2.55 merges with the `provider` and `reasoning` blocks.
- **Step 3 result (#186, 2026-10-19).**
  - `ROUTER_REASONING_EFFORT` and `EXTRACT_REASONING_EFFORT` are in `Settings`, unset by default. When one is set, it is sent as `reasoning.effort`.
  - `get-model` (2026-10-19) lists glm-5.3-flash's efforts as `max`, `high` and `low`, with `max` as the default.
  - At `low` the evals regress, so `low` is not promoted and both settings stay unset (invariant 2). Figures from `ai-trainer-evals run <id> --repeat 3`, against the committed baselines:
    - `router`: 0.922 against 1.000 (one run at the default effort scored 0.979 the same day). Three cases fail every repeat: a question followed by a log comes back with its intents out of order, a prompt injection is routed `unclear` rather than `chitchat`, and a single-sport cyclist's "2 hours easy" is routed `request_plan`.
    - `climbing.extract`: 0.984 against 1.000. French sport grades fail every repeat.
    - `cycling.extract`: 0.943 against 0.977. A speed read as a distance, "on Tuesday" when today is Tuesday, and a Polish log fail every repeat.
    - `gym.extract`: 1.000 against 0.994, in one run.
  - The output-token cut at `low` was not measured, because no regressing setting is promoted. Step 2's model spike carries the latency cut. Its candidates set their own effort through these settings.
- **Step 4 result (#187, 2026-10-20).**
  - `ROUTER_PROVIDER_PREFERENCES` and `EXTRACT_PROVIDER_PREFERENCES` replace the single-slug `ROUTER_PROVIDER` and `EXTRACT_PROVIDER` pins and `pinned_upstream()`. Each is a JSON object with `sort`, `preferred_max_latency`, `quantizations` and `only`. Fallbacks stay on, and `order` is refused at startup. A `.env` that still sets an old key fails at startup. The eval CLI sends the same block, and a `--model` override drops it.
  - `ROUTER_CALL_TIMEOUT_SECONDS` and `EXTRACT_CALL_TIMEOUT_SECONDS` bound each template's call. Unset, they fall back to `LLM_CALL_TIMEOUT_SECONDS`.
  - Router and extraction calls send `session_id` = sha256 of `ai-trainer-session:<conversation id>`. It is stable within a conversation and different across conversations. It never contains a user ID or email (invariant 4), and it links back to a conversation only for someone holding the database.
  - Ordering: this step landed before the step 2 model spike (#188). The mechanism does not depend on the model; #188 re-tunes the values when it changes models.
  - Upstreams of `z-ai/glm-5.3-flash` (`list-model-endpoints`, 2026-10-19, 30-minute window):
    - the `z-ai` endpoint: p50 3.05 s, p90 9.9 s;
    - Modal (nvfp4): p50 0.34 s, p90 0.73 s;
    - Wafer (nvfp4): p50 0.39 s, p90 1.0 s;
    - BaseTen (fp8): p50 0.45 s, p90 1.9 s.
    - The quantization filter `["fp8","nvfp4"]` keeps the router off the mixed fp4 stacks that made its evals noisy (#127).
  - Measured with `make latency-scenario` on 2026-10-20, using `{"sort":"latency","quantizations":["fp8","nvfp4"]}` for both templates and timeouts unset, against ADR-0025's figures (19–43 s per log turn, median 35 s):
    - 12 log turns: p50 1.7 s, p95 21.1 s, no timeouts or failures.
    - USD per log turn: 0.000115–0.000712.
    - Turn 1 alone set the p95: its `climbing.extract` call took 20.4 s for 1036 output tokens, the session's first, cold call. Later extraction calls took 0.6–1.6 s, and the router took 1.2–1.6 s.
    - G14's p95 still fails on a session's first log; steps 2 and 5 carry that.
  - Timeouts in `.env.example`, from these measurements:
    - router: 5 s, about three times its 1.6 s p95;
    - extraction: 30 s, above its 20.4 s cold p95. A timeout near the warm figures would fail a session's first log.
  - Evals with these preferences (`ai-trainer-evals run <id>`, one run each, 2026-10-20):
    - `climbing.extract`: 0.984 against 1.000. That is a regression (invariant 2), the same figure #186 got at effort `low`.
    - `router`: ran at v1 rather than the active v2, so it is not comparable.
    - So `.env.example` recommends no provider preferences, the committed baselines stay as they were, and the code defaults stay unset. #188 picks the values on its own evals and the latency scenario.
- **Step 2 result (#188, 2026-10-20).** The owner kept `z-ai/glm-5.3-flash` at its default reasoning effort for the router and every extraction template, and promoted #187's routing, `{"sort":"latency","quantizations":["fp8","nvfp4"]}`, with timeouts of 5 s for the router and 30 s for extraction. `.env.example` carries those values, so the Step 4 result's "no provider preferences" recommendation no longer holds.
  - **Shortlist** (`get-model`, `list-model-endpoints`, 2026-10-20). At model level, every candidate lists tools, structured outputs and `reasoning_effort`.
    - `z-ai/glm-5.3-flash`: reasoning is mandatory (`max`, `high`, `low`; default `max`). It costs $0.048/$0.16 per M tokens on its cheapest upstream (fp4) and $0.15/$0.50 on the fast fp8 upstreams. Tested at default effort as the control, and at `low`.
    - `deepseek/deepseek-v4-flash-0731` at `none`: reasoning is optional. A dated snapshot, 81 days old rather than days old. Its fast fp8 upstreams cost $0.06–0.13/$0.18–0.28.
    - `openai/gpt-6-luna` at `none`: reasoning is optional. 28 days old, GA, and moderated.
      - It costs $0.10/$0.50 on the default OpenAI and Azure tiers. The regional Azure endpoints and Bedrock cost $0.11/$0.55, the priority tier $0.20/$1.00, and the flex tier $0.05/$0.25 (p50 9.5 s).
      - Every endpoint reports quantization `unknown`, so a `quantizations` filter matches none of them.
    - **Per upstream:** gpt-6-luna offers all three capabilities on every endpoint. glm and DeepSeek have gaps on upstreams these variants can reach:
      - BaseTen and CoreWeave report `tool_choice` `required: false`.
      - BaseTen's DeepSeek endpoint lists no `structured_outputs`.
      - Several fp8 hosts lack `structured_outputs`: Z.AI, SiliconFlow, AtlasCloud, GMICloud, Novita and StreamLake.
      - Preferences set no `require_parameters`, so OpenRouter may route to such an upstream. No eval or scenario error came from a missing capability.
  - **Method.**
    - Evals: `ai-trainer-evals run <id> --repeat 3`, with `router` at v2, compared with the committed baselines (router 1.000, climbing 1.000, cycling 0.977, gym 0.994).
    - Latency: `make latency-scenario` against a second app on :8001 with the cell's settings. Percentiles are the scenario's nearest rank. The athlete is climbing-only, so latency is measured on `climbing.extract` only.
    - Each cell was measured once with timeouts unset. The two final setups were measured four times each, with their timeouts set, and pooled over 48 log turns.
    - USD is per log turn, as min / median / mean / max. Per-run summaries are under `.llm-debug/latency-scenario-20261020T*.json`.

    | Model · effort · routing | router | climbing | cycling | gym | p50 | p95 | Timeouts / errors | USD per log turn |
    |---|---|---|---|---|---|---|---|---|
    | **glm-5.3-flash · default · fp8 + nvfp4 (#187's), 4 runs** | **0.972** | **0.995** | **0.983** | **1.000** | **2.0 s** | **9.4 s** | **none** | **0.000091 / 0.000103 / 0.000226 / 0.001722** |
    | glm-5.3-flash · default · fp8 | 1.000 | 0.984 | 0.983 | 1.000 | 11.8 s | 30.5 s | 1 timeout | mean 0.000814 |
    | glm-5.3-flash · default · only baseten, morph | 1.000 | 0.984 | 0.989 | 1.000 | 8.5 s | 52.3 s | 3 timeouts | mean 0.000692 |
    | glm-5.3-flash · low · fp8 | 1.000 | 0.984 | 0.971 | 1.000 | 3.8 s | 9.3 s | none | mean 0.000490 |
    | glm-5.3-flash · low · only baseten, morph | 1.000 | 0.984 | 0.971 | 0.987 | 2.7 s | 9.0 s | none | mean 0.000450 |
    | deepseek-v4-flash-0731 · none · fp8 | 0.950 | 0.979 | 0.966 | 0.981 | 3.1 s | 16.6 s | none | mean 0.000246 |
    | deepseek-v4-flash-0731 · none · only coreweave, deepinfra, baseten | 0.965† | 0.984† | 0.966† | 0.981† | 3.7 s | 7.8 s | 6 errored turns | mean 0.000097 |
    | gpt-6-luna · none · sort latency, 4 runs | 1.000 | 0.984 | 1.000 | 1.000 | 2.8 s | 10.5 s | none | 0.000129 / 0.000142 / 0.000210 / 0.000364 |
    | gpt-6-luna · none · only azure | 1.000 | 0.984 | 1.000 | 1.000 | 2.8 s | 14.1 s | none | mean 0.000210 |

    † Scored over the cases that completed. 18 cases errored on upstream 429 rate limits (BaseTen and DeepInfra's shared pool) and 504 provider timeouts, not on a missing capability. `llm_calls` records only `outcome: error` for the six scenario turns, so their cause is inferred from the eval errors.
  - **Dropped, with reasons:**
    - glm at default effort on fp8 alone: misses G14 by 3× and times out. That filter excludes the fast nvfp4 upstreams (Modal, Wafer), leaving slower fp8 hosts while extraction writes 340–1,480 reasoning tokens.
    - glm at `low`: regresses `cycling.extract` on both routings, and `gym.extract` on the `only` list. That repeats #186's finding, this time on clean routing.
    - DeepSeek on fp8: regresses the three extraction templates. Its router's 0.950 falls within the router's allowed drop of 0.05.
    - DeepSeek on its `only` list: errors, as above.
    - gpt-6-luna on `only: ["azure"]`: 14.1 s p95.
    - gpt-6-luna on `sort: latency` was the runner-up: the best evals, with router, cycling and gym at 1.000. Over four runs it missed G14's p95 by 0.5 s (single runs 6.0, 8.5, 10.9 and 12.9 s), and its median USD per log turn was 13% above #187's.
  - **The pick against G14:** pooled over 48 log turns, p50 is 2.0 s and p95 9.4 s, with no timeouts or failures, so G14 is met. Single runs varied: p95 3.2, 2.7, 12.7 and 22.8 s. The tail is spiky. Calls took:
    - router: p95 1.4 s, maximum 1.4 s;
    - `climbing.extract`: p95 7.8 s, maximum 22.5 s, from one slow call.
  - **Evals against the committed baselines:**
    - `router` 0.972 lies within its allowed drop of 0.05. "mixed log and plan" and "mixed question then log" fail some repeats, as they did with DeepSeek.
    - `climbing.extract` 0.995 is the stale case below, failing 1 of 3 repeats.
    - `cycling.extract` 0.983 and `gym.extract` 1.000 are above their baselines and are promoted.
    - `router` and `climbing.extract` keep their committed 1.000, so a future run is held to the higher figure.
  - **Cost:** against #187's figures for the same setup (0.000115 / 0.000126 / 0.000224 / 0.000712), the median USD per log turn fell to 0.000103. The mean was 0.000226, and the maximum rose to 0.001722 on the slow call. The owner approved the pick with these figures shown, including the higher maximum (invariant 6).
  - **Timeouts:** 5 s for the router and 30 s for extraction, #187's values, are kept above the measured maxima (1.4 s and 22.5 s). A timeout near p95 would fail a slow but normal answer, which G14 rules out. This refines step 4's "from the measured p95": the p95 informs the value and the maximum bounds it. No timeout fired in the four runs.
  - **Stale climbing case.** "follow-up: only the new activities, day from history" expects `date_source: relative`.
    - The template's rule gives `assumed_today` when the latest message names no day, and the draft card then shows "Assumed: today".
    - Every candidate failed it, and so did glm at default effort on `only: ["z-ai"]`, the upstream the 1.000 was recorded on: 0.984, failing 3 of 3 repeats. The case, the rule and the baseline date from #153, so model or upstream behaviour on an ambiguous rule has shifted since.
    - Whether a day carried over from an earlier turn counts as `relative` is settled in a follow-up through `/tune-prompt`, where the label or the prompt changes and the baseline is re-recorded.
  - **Eval CLI gotchas found here**, for a follow-up ticket:
    - `--version` defaults to 1, while the router's active version is 2.
    - A run saves its baseline even when it regresses or runs another version, because the file is keyed by template ID only.
    - The eval path applies no per-call timeout. One stuck upstream call held a whole router run for 26 minutes.
  - **Seen on gpt-6-luna:** Pydantic AI drops `temperature` for it even at effort `none`. Its judge, `EVAL_JUDGE_MODEL` (`openai/gpt-6-luna-pro`), is of the same family. Both matter only if gpt-6-luna is reconsidered.
  - **Integration tests** run against the dev database. `test_purge_deletes_only_expired_conversations_of_every_user_and_returns_the_count` counts every `chat_messages` row, so it fails once the scenario's athletes exist. That happens on `main` too.
- **Step 5 result (#189, 2026-10-20).**
  - `route_message` tries the conversation's sport after the Jev fast path and before the LLM router. `FastRoute.single_intent` carries the one request Jev is sure of, even when its sport is too split to route on.
  - A follow-up skips the router only when all of these hold: that request is `log_session`; the conversation's latest draft is not discarded (the athlete may have discarded it for its sport); its sport is among Jev's plausible sports (invariant 5); and its log was sent within `session_merge_window_min` of now, boundary included. The window runs between logs, as B16 measures it, not from when the draft was saved.
  - A sport Jev is sure of still wins over the conversation's sport.
  - No template, model, threshold or decision set changed, so no eval ran. `make latency-scenario` cannot show this step: its athlete is climbing-only, and a single-sport athlete's confident log already skips the router. The owner confirmed it on a climbing and gym account with `make llm-report`.
- **Step 6 result (#190, 2026-10-20), for extraction.** The router's share of step 6 is #191.
  - `PromptTemplate.persona` (default on) lets a template do without the persona. `render_instructions` and `build_agent` both honour it, so the app and evals send the same instructions. Every `<sport>.extract` turns it off, at every version. Chitchat and the router keep the persona.
  - `ExtractDeps` keeps only the athlete's own turns. It drops them within the same `chat_history_turns` window of both roles, so extraction sees about half that many messages. The filter sits on the deps model, so eval cases, whose deps hold assistant lines, read like the app.
  - Each extraction template's v2 puts the date, the athlete's recent messages and the latest message after the rules. Two renders a minute apart share every character up to `Today is`.
  - Three v2 wordings came from the evals. None is a new rule, and each file is one line longer than its v1:
    - The history sentence says earlier climbs, exercises or rides "are already logged and are not part of this one". Without the assistant line, the model re-listed them.
    - Climbing's grade rule reads "Never translate, correct, convert or invent it." A longer rule allowing a grade from "those" made the model drop grades that the message did give.
    - Cycling's ride rule adds "(the way out and the way home are two)". With the rules further from the message, "there and back" became one ride.
  - **Evals** (`ai-trainer-evals run <id> --repeat 3`, glm-5.3-flash). Nine reference and follow-up cases were added first: four for climbing, three for gym, two for cycling. v1 was run on them before any code change:

    | Template | committed v1 | v1 on the new cases | final v2, pooled | v2 recorded |
    |---|---|---|---|---|
    | `climbing.extract` (36 cases) | 1.000 | 0.958 | 0.988 over 9 repeats | 0.981 |
    | `gym.extract` (29) | 1.000 | 1.000 | 0.996 over 9 repeats | 1.000 |
    | `cycling.extract` (31) | 0.983 | 0.984 | 0.984 over 3 repeats | 0.984 |

    - "and 2 more of those" after "3 × 6b" gives 2 × 6b, lead, in every v2 repeat. v1 missed it once in 3.
    - Gym's two misses were one each, on cases with no history: a date read `stated` rather than `relative`, and a "3x5" read as 5 × 5.
    - The stale climbing case, "follow-up: only the new activities, day from history", still fails some repeats. It now fails mostly on re-listing history's 3 × 6A rather than on the date. It stays open, as the Step 2 result says.
    - The gym and cycling cases test that earlier activities are not carried over. A true "2 more sets of those" has no single answer under their rules ("the name exactly as written", "never estimate a missing value"), so only climbing has cases where the reference must be resolved.
    - The owner approved the promotion, and chose to commit climbing's 0.981 as the CLI recorded it. "scale: french sport routes" failed 2 of 3 in that run.
  - **Latency scenario** (`make latency-scenario`, 2026-10-20), against the run on #188's setup earlier that day:

    | | v1 | v2 |
    |---|---|---|
    | Log-turn p50 / p95 | 1.7 s / 3.5 s | 2.0 s / 3.5 s |
    | Timeouts / failures | 0 / 0 | 0 / 0 |
    | USD per log turn, median / mean / max | 0.000117 / 0.000189 / 0.000589 | 0.000096 / 0.000142 / 0.000253 |
    | `climbing.extract` input / output tokens, mean | 1416 / 157 | 1180 / 91 |
    | `climbing.extract` instructions / history chars, mean (`make llm-report`) | 2676 / 471 | 1938 / 212 |

    Output tokens fell by 42%, consistent with less deliberation. p50 moved by 0.2 s in a single run, and G14 still holds.
  - `make llm-report` also recognises v2's heading, `## The athlete's recent messages`, as history.
- **Steps 6–7 result for the router (#191, 2026-10-20).**
  - Router v3 names one `Intent` object: a `kind` enum over `INTENT_KINDS`, a `sport` from the registry, `span` and `confidence`. Only `log_session` carries `sport`, and it must: a log without one fails output validation and is retried (`output_retries=2`); any other kind's `sport` is dropped. The schema the model is given falls from 4538 to 795 characters, with one `$defs` entry, `Intent`, in place of ten.
  - v3 does without the persona, and puts the date, the athlete's sports, the recent messages and the latest message after the rules. Its wording is v2's; no rule was added or removed. v1 and v2 stay registered unchanged, with their union and persona. Rendered instructions fall from 3940 to 3129 characters.
  - **Evals** (`ai-trainer-evals run router --version <N> --repeat 3`, glm-5.3-flash with `{"sort":"latency","quantizations":["fp8","nvfp4"]}`, 47 cases, 2026-10-20). The dataset is unchanged, so v2's figures compare directly:

    | | Intent kinds | `LogSessionSportMatch` | Failing repeats |
    |---|---|---|---|
    | v2, committed | 1.000 | 1.000 | — |
    | v2, same day | 0.979 | 1.000 | "mixed question then log" 1/3, "mixed log and plan" 2/3 |
    | v3, promoted | 0.993 | 0.993 | "plausible sport single-sport athlete" 1/3 |

    - v3's miss routed a cyclist's "2 hours easy" `request_plan`, the case #186 found ambiguous. With no `log_session` there, the sport counts as missed too; every log v3 gave carried the right sport.
    - The owner approved the promotion, and v3's figures are the committed baseline.
  - **Latency scenario** (`make latency-scenario`, 2026-10-20), against #190's run that day. The router ran on the same four turns in both, at version 3 in the second (`llm_calls`):

    | | v2 | v3 |
    |---|---|---|
    | Router input tokens, mean (per call) | 2094 (2002–2143) | 1452 (1342–1520) |
    | Router output tokens, mean | 54 | 56 |
    | Router latency | 749–1239 ms | 688–995 ms |
    | Log-turn p50 / p95 | 2.0 s / 3.5 s | 1.8 s / 2.6 s |
    | Timeouts / failures | 0 / 0 | 0 / 0 |
    | USD per log turn, median / mean / max | 0.000095 / 0.000142 / 0.000253 | 0.000107 / 0.000134 / 0.000213 |

- **Step 8 result (#192, 2026-10-20): background replies are not needed.** G14 holds after steps 2–7, so step 8 gets no ADR.
  - Measured with `make latency-scenario`, four runs on `main` at `2557e31` (steps 2–7 merged; the models, provider preferences and timeouts of log turns as in `.env.example`), pooled over 48 log turns, nearest rank as in the Step 2 result:

    | | p50 | p95 | Max | Timeouts / failures |
    |---|---|---|---|---|
    | Run 1 | 1.8 s | 4.1 s | 4.1 s | 0 / 0 |
    | Run 2 | 1.6 s | 3.3 s | 3.3 s | 0 / 0 |
    | Run 3 | 1.4 s | 2.5 s | 2.5 s | 0 / 0 |
    | Run 4 | 1.4 s | 3.0 s | 3.0 s | 0 / 0 |
    | **Pooled** | **1.6 s** | **3.0 s** | **4.1 s** | **0 / 0** |

  - USD per log turn, min / median / mean / max: 0.000084 / 0.000093 / 0.000128 / 0.000282.
  - Calls over the 48 log turns, p95 / max: `climbing.extract` 2.5 s / 3.7 s; `router` 1.1 s / 1.1 s, on the 16 turns that reached it; Jev's `router_fast` and `safety_screen` 0.4 s / 0.7 s.
  - The cold first extraction that set #187's and #188's tail (20–23 s) did not recur: each run's first log took 1.1–2.0 s, its extraction 0.8–1.4 s. #188's single runs reached a 22.8 s p95, so a slow upstream can still push one run past 10 s. The 30 s extraction timeout stays the guard, and the next latency ticket's scenario run (invariant 1) is the check.
  - The scenario's athlete is climbing-only. A multi-sport athlete's first log in a conversation goes through the router, which adds about 1 s here (router p95 1.1 s).
  - Summaries: `.llm-debug/latency-scenario-20261020T1708*.json` and `…T1709*.json`.
- **Router on two-exercise gym logs (#436, 2026-11-02).** #415 saw one log in 40 fail on the router's 5 s timeout, which G14 rules out. The fix keeps these logs off the router and raises the timeout. The owner approved it at the plan gate, and approved its correction after code review (below). Model, routing, effort and the router template didn't change.
  - **Why the calls ran long.** Each of the router's three captured gym requests was replayed 20 times as the gateway sends it, with no timeout, and with the upstream and reasoning tokens read from each reply. These are milliseconds over 60 calls per row, for synthetic messages only:

    | Router arm | p50 | p95 | Max | ≥ 5 s | Reasoning tokens, p50 / max | USD, mean |
    |---|---|---|---|---|---|---|
    | The app's: default effort, `fp8`+`nvfp4`, one session per conversation | 1613 | 4730 | 7519 | 3 | 58 / 612 | 0.000095 |
    | A new session per call | 1346 | 3185 | 4302 | 0 | 42 / 468 | 0.000090 |
    | Effort `low` | 1040 | 2959 | 4100 | 0 | 1 / 151 | 0.000077 |
    | No quantization filter | 2478 | 26922 | 34250 | 14 | 185 / 3788 | 0.000393 |

    - **Long reasoning sets most of the tail.** glm-5.3-flash defaults to `max`, and one prompt spends 18–612 reasoning tokens. "Plank 3x70s and bench press 3x8 65kg", straight after a plank log, made 2 of the 3 calls over 5 s (7.5 s for 612 tokens, 6.1 s for 465). It also came back with `edit_session` in 5 of 20 calls, which adds a "not yet" reply to the log.
    - **Upstream wait is a second, smaller cause:** 5.4 s for 145 output tokens, and 4.1 s for 60 at `low`. No call retried.
    - **The filter now leaves one upstream.** All 60 calls of the app's arm went to Wafer, whose p99 is 6.2–6.7 s. Modal, the fast host the filter was picked for, is now listed as `fp4`, where the Step 4 result lists `nvfp4` (`list-model-endpoints`, 2026-11-02). Extraction uses the same filter. No alternative was measured, so this stays open.
    - The arms ran one after another, so the session comparison settles nothing.
  - **Why these logs reached the router.** They shouldn't have. Jev scored two lifts joined by "and" at P(several requests) 0.21–0.34, over the 0.15 threshold, while sure of the intent and the sport at 1.00. Four lifts in a comma list scored 0.08. A declined message has no `single_intent`, so step 5 couldn't catch them either.
  - **Keeping them off.** `router_fast` v2 changes two phrases of the `multi_request` question. Its example "two sessions in different sports" becomes "activities in two different sports", and a single request now also covers "a session listing several exercises or climbs of one sport". The threshold moves from 0.15 to 0.30, through evals (invariant 2). No `decision_overridden` feedback exists yet to move it on (ADR-0034). P(several), Jev's answer on the same messages, one run each:

    | Message | v1 | v2 |
    |---|---|---|
    | One sport's two exercises, English and Polish | 0.21–0.34 | 0.20–0.24 |
    | Pain with a log | 0.24–0.40 | 0.43–0.49 |
    | A list across two sports ("bench press, squat and 3 boulders at 6A") | 0.20–0.55 | 0.43–0.64 |
    | A log and a question or a plan request | 0.73–0.77 | 0.61–0.65 |
    | One sport on two days | 0.47–0.48 | 0.29–0.32 |

    Over the router's 47 labelled cases, 3 repeats each:

    | `multi_request` ≤ | v1 coverage / accuracy | v2 coverage / accuracy |
    |---|---|---|
    | 0.15 | 0.631 / 1.000 | 0.596 / 1.000 |
    | 0.25 | 0.660 / 0.968 | 0.624 / 1.000 |
    | 0.30 | 0.674 / 0.968 | 0.645 / 1.000 |
    | 0.35 | 0.681 / 0.969 | 0.645 / 1.000 |

    - v1 at 0.25 or above takes "pain ranked first before a log" as the pain alone in 3 of 3 repeats, so the threshold can't move without the wording.
    - 0.30 sits above the two-exercise logs' 0.24 and below the 0.43 of everything that needs the router. The messages in between are taken and routed right: two follow-up logs (0.24–0.29) and one sport on two days (0.29), whose same-sport intents share one extraction anyway. A run's 10 logs saved all 13 exercises with the right sets.
  - **Correction after code review.** The first v2 wording, "a session listing several exercises or climbs", at 0.25, also took a list across two sports at 0.10–0.23. A multi-sport athlete's log was then filed under one sport, or got a sport question, and the other sport's activities got no draft, where v1 sent them to the router. The `router_fast` smoke grader had the same blind spot: it counted every declined route as the router's, although `route_message` gives a sure log with a split sport the conversation's sport or a sport question. It now tells the two apart, and the set holds a list across two sports.
  - **Known gap, accepted by the owner.** "Sent two 6b boulders and did pull ups 3x8 20kg" scores 0.18–0.21 (v1: 0.32) and is taken as one climbing log, so the pull-ups may get no gym draft. "Bench press 3x8, 30 min on the trainer" was already taken as one gym log at v1 (0.11–0.14).
  - **Timeout.** `ROUTER_CALL_TIMEOUT_SECONDS` goes from 5 to 15, twice the measured 7.5 s maximum, as the Step 2 result's rule says. A stuck upstream now fails after 15 s rather than 5. The router still answers mixed messages, so G14 needs this as well. The gym scenario has no such message, so its runs don't exercise the new value; the replay's maximum is the evidence.
  - **Dropped:**
    - the threshold alone: the misroute above;
    - the wording alone at 0.15: coverage 0.596, under v1's, and the logs sit at 0.20–0.24;
    - the first v2 wording: the correction above;
    - the timeout alone: every such log still pays the router, 3.1 s against 1.8 s at p50 in #415;
    - router effort `low`: the fastest arm, but #186 regressed the router at `low`, and mixed messages are what it would still decide. It's the next step if a mixed message times out;
    - no quantization filter: 55 of 60 calls went to Modal `fp4`, at up to 3,788 reasoning tokens, 34 s and 4× the USD, which repeats #127.
  - **Result.** `make latency-scenario sport=gym`, four runs of 10 log turns, each on a freshly deleted athlete, with shortlist calls on turns 1, 2, 5 and 9 as in #415. Percentiles are nearest rank. Compared with #415's pooled figures:

    | | #415 | #436 |
    |---|---|---|
    | Log-turn p50 / p95 / max | 1.9 s / 4.5 s / 6.8 s | 1.7 s / 2.6 s / 3.1 s |
    | Single-run p95 | 3.2–6.8 s | 2.1–3.1 s |
    | Timeouts / failures | 1 / 0 | 0 / 0 |
    | Turns through the router | 12 of 40 | 0 of 40 |
    | Two-exercise turns, p50 / p95 | 3.1 s / 6.8 s | 2.0 s / 3.1 s |
    | USD per log turn, median / mean / max | 0.000148 / 0.000174 / 0.000311 | 0.000148 / 0.000148 / 0.000161 |

    - The median USD is unchanged: the router's call is gone from three turns per run, and extraction cost varies with its upstream. The first wording's four runs, the same day, gave a median of 0.000125. USD per log turn doesn't rise (invariant 6).
    - `make latency-scenario`, one climbing run: p50 1.9 s, p95 4.5 s, no timeouts or failures, against #192's pooled 1.6 s and 3.0 s. Its p95 is one 4.2 s extraction. One follow-up, "Then two 5c problems as a warm-down", went through the router in 2.5 s, as about a third of #192's climbing turns did. The run's one chat turn took 12.7 s on a `chitchat` call of 97 output tokens, which isn't a log and isn't changed here.
  - **Evals.** `ai-trainer-evals run router_fast --repeat 3`: accuracy 1.000 on taken cases against the router's 0.993, and coverage 0.652 against v1's committed 0.624. It is promoted as a reference, since `Settings` says the thresholds are recorded there. `run router --repeat 3`: 0.993, the committed figure, with "mixed log and plan" failing 1 of 3. The router template didn't change, so that run, made before the correction, stands. Smoke sets `router_fast` (new, 10 cases), `router` and `safety` all pass.
  - **Deployment.** The v2 file ships with the code. `deploy/RUNBOOK.md` builds the server's `.env` from `.env.example`, so a server set up before this change pins `ROUTER_FAST_MULTI_REQUEST_THRESHOLD=0.15` and `ROUTER_CALL_TIMEOUT_SECONDS=5`. The owner sets them to `0.3` and `15` on the server (ADR-0023). At 0.15, v2 still sends these logs to the router.
- **Router v4: the model must write `sport` (#577, 2026-11-15).** Every gym log sent to the router ended in `error` or `timeout`. v3's schema listed only `kind`, `span` and `confidence` as required, with `sport` defaulting to null. The model wrote `{"kind":"log_session","span":"3x10 goblet squat","confidence":0.9}` three times; output validation rejected it each time, but the schema still allowed it.
  - Router v4 names `sport` in `required` with no default, as the registry's ids or null. The model writes it on every intent, null for anything but a `log_session`. Step 7's rule is unchanged: only a log carries a sport, a log whose `sport` is null fails validation and is retried, and any other kind's `sport` is cleared to null.
  - v4's body is v3's word for word. Model, routing, effort and timeout didn't change. v1–v3 stay registered unchanged (ADR-0008 invariant 2).
  - **Smoke** (`ai-trainer-evals smoke`, glm-5.3-flash, 2026-11-15): `router` 8 of 8, with the new synthetic case "gym log, sport left out (#577)" (a reported bug, ADR-0034); `safety` 4 of 4. The CLI runs only the active version, so v3's failure rests on the `LLM_DEBUG_LOG` lines in #577.
- **Owner check:** a low OpenRouter credit balance adds latency ([latency guide](https://openrouter.ai/docs/guides/best-practices/latency-and-performance)).
- **Status:** ADR-0025 stays the Accepted baseline; the ADR index notes that its options were picked here.
- Amended by [ADR-0037](0037-machine-photos-and-athlete-machines.md), proposed 2026-11-29 from the owner-reviewed machine-photo plan (PRD 0014 B47–B50), effective when it is accepted: `gym.machine_read` gets its own model (`z-ai/glm-5.3-flash`), pinned upstream that accepts images, effort `low` (reasoning is mandatory and defaults to `max` on this model) and timeout in `Settings`, picked on the T2 spike's numbers. A zero-data-retention upstream is preferred when one qualifies, never required.
