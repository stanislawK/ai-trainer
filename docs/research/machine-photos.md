# Research — Machine photos (`z-ai/glm-5.3-flash` vision spike)

| | |
|---|---|
| Ticket | #674 |
| Read on | 2026-12-07 |
| Feeds | [ADR-0037](../adr/0037-machine-photos-and-athlete-machines.md), [ADR-0026](../adr/0026-llm-latency-plan.md), [PRD-0014](../prd/0014-ai-training-companion.md) (B47, B48, G14); M2p `gym.machine_read` configuration |

This document decides nothing. It measures `z-ai/glm-5.3-flash` at `reasoning.effort: low` reading gym machine photos across OpenRouter upstreams so M2p can configure `gym.machine_read` (upstream, timeout, and cost expectations) and verify whether photo turns can meet G14. Paid model calls were approved by the owner at the plan gate (2026-11-30, $2.00 cap; actual spend $0.0285 across 155 calls). The measurement script, photos, labels, and raw responses stayed strictly in the session scratchpad outside the repository; no athlete data was sent anywhere.

## Methodology

- **Sample set (owner-approved 2026-12-07):** Because owner-captured gym photos were not available during this run, 15 diverse publicly available gym machine photos (no people in frame) were collected and confirmed by the owner before any paid call:
  - 7 close-up instructional stickers and mounted gym placards (6 flat decals, 1 real-gym smartphone photo of a mounted shroud placard with glass reflections);
  - 8 angled machine shots (7 real-gym / indoor floor shots across varied lighting and backgrounds, 1 clean studio profile), including 1 unbranded control machine (no printed brand or model anywhere) and 1 WebP source exercising Pillow format conversion;
  - 9 distinct commercial brands plus the unbranded control, spanning 14 machine kinds (seated/iso-lateral row, squat press, lat pulldown, chest press, leg extension, pec fly, functional trainer, rowing machine, stair climber, smith machine, hip abduction/adduction, stretch trainer, cable crossover, and 45-degree leg press).
- **Pre-processing:** Every image was re-encoded in memory with ADR-0037's `#678` Pillow pipeline (`ImageOps.exif_transpose`, alpha composited on white, `thumbnail((1024, 1024))`, JPEG quality 85, no EXIF or ICC metadata; output sizes 38–253 KB).
- **Request shape:** OpenRouter chat completions (`https://openrouter.ai/api/v1/chat/completions`) with `model: "z-ai/glm-5.3-flash"`, `reasoning: {"effort": "low"}`, `provider: {"only": [<upstream>], "allow_fallbacks": false}`, `usage: {"include": true}`, strict JSON schema matching ADR-0037's `MachineReading` (`is_machine`, `kind`, `brand`, `model`, `description`, `likely_exercises`), and a draft `gym.machine_read` system instruction asking about the machine only.
- **Image-token isolation:** One text-only baseline call (same system prompt and schema, no image attachment) was run per benchmarked upstream (`278` prompt tokens on all three). Image tokens per call = `prompt_tokens − 278`.
- **Repeats and percentiles:** Each of the 3 benchmarked upstreams ran 3 rounds over all 15 photos (45 image calls per upstream, alternating upstreams per photo to avoid burst rate limits and time-of-day skew). Latency percentiles use nearest rank, matching ADR-0026.
- **Hand-checked accuracy rules (fixed before the run):**
  - `is_machine`: must be `true`.
  - `kind`: matches the machine's pre-fixed synonym set (normalised lowercase, stripping trailing "machine"); hedging a leg press with "hack squat" is counted as a miss.
  - `brand`: matches when visibly printed (14/15 photos, 42 calls per upstream); must be `null` when not printed (1/15 photo, 3 calls per upstream).
  - `model`: matches when a specific series/model name or code is visibly printed (6/15 photos, 18 calls per upstream); must be `null` when none is printed (9/15 photos, 27 calls per upstream). Repeating a generic placard title into `model` is counted strictly as a miss.
  - `exercise`: at least one of the up-to-3 `likely_exercises` matches the machine's pre-fixed exercise set.

## Questions

1. Which `z-ai/glm-5.3-flash` upstreams on OpenRouter accept image inputs, which are ZDR, and what happens when an upstream refuses images?
2. What are the real image token counts, total prompt tokens, costs, and p50/p95 latencies per upstream at `reasoning.effort: low`?
3. How accurately does `z-ai/glm-5.3-flash` read machine kind, printed brand, printed model, and likely exercises across upstreams, and does it trigger the `google/gemini-3.1-flash-lite-image` fallback (`> 1/3` misread)?
4. Which upstream should `gym.machine_read` pin, and do photo turns meet PRD-0014 G14 (`p50 ≤ 5 s`, `p95 ≤ 10 s`)?

## Findings

### 1. Upstream image support, ZDR status, and refusing upstreams

- At the model level, `z-ai/glm-5.3-flash` declares `input_modalities: ["text", "image", "video"]`, mandatory reasoning (`low`, `high`, `max`; default `max`), and 37 endpoints (`get-model` and `list-model-endpoints`, OpenRouter MCP, 2026-12-07).
- `list-model-endpoints` does **not** report per-endpoint image support or a per-endpoint ZDR boolean. OpenRouter's [Provider Integration docs](https://openrouter.ai/docs/guides/providers/integration) (`search-docs`, 2026-12-07) confirm that an endpoint can disable image inputs (`supported_inputs.sources: []`) while the model still advertises `image`.
- ZDR eligibility comes from OpenRouter's [`GET /api/v1/endpoints/zdr`](https://openrouter.ai/api/v1/endpoints/zdr) (documented in OpenRouter's [ZDR guide](https://openrouter.ai/docs/guides/features/zdr), `search-docs`, 2026-12-07). Cross-checking all 37 endpoints on 2026-12-07 shows **32 of 37 are ZDR**; the 5 non-ZDR endpoints are `baidu/fp8`, `darkbloom/fp4`, `kt`, `siliconflow/fp8`, and `z-ai/fp8`.
- A 1-photo probe (`allow_fallbacks: false`, `reasoning.effort: low`) across 17 candidate upstreams cost $0.00376 total and directly revealed OpenRouter's image routing funnel (`Filter by Image Support: 37 -> 34`):

| Upstream tag | Quantization | ZDR | Catalog price (in / out per M) | Images accepted | Probe HTTP / error | Tool and date |
|---|---|---|---|---|---|---|
| `wafer/us` | `nvfp4` | Yes | $0.042 / $0.184 | Yes | 200 (1,258 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `wafer/nvfp4` | `nvfp4` | Yes | $0.065 / $0.240 | Yes | 200 (1,949 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `parasail/fp8` | `fp8` | Yes | $0.150 / $0.500 | Yes | 200 (1,160 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `baseten/fp8` | `fp8` | Yes | $0.150 / $0.500 | Yes | 200 (2,715 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `inceptron/fp8` | `fp8` | Yes | $0.150 / $0.500 | Yes | 200 (1,227 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `coreweave/nvfp4` | `nvfp4` | Yes | $0.120 / $0.380 | Yes | 200 (1,970 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `cohere/nvfp4` | `nvfp4` | Yes | $0.105 / $0.340 | Yes | 200 (2,346 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `together` | `unknown` | Yes | $0.150 / $0.500 | Yes | 200 (1,312 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `fireworks` | `unknown` | Yes | $0.150 / $0.500 | Yes | 200 (1,934 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `friendli/zdr` | `unknown` | Yes | $0.150 / $0.500 | Yes | 200 (3,105 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `modal/fp4` | `fp4` | Yes | $0.150 / $0.500 | Yes | 200 (1,919 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `deepinfra/fp4` | `fp4` | Yes | $0.150 / $0.500 | Yes | 200 (2,508 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `venice` | `unknown` | Yes | $0.150 / $0.500 | Yes | 200 (3,109 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `z-ai/fp8` | `fp8` | No | $0.150 / $0.500 | Yes | 200 (2,859 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `siliconflow/fp8` | `fp8` | No | $0.100 / $0.400 | Yes | 200 (3,137 ms) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `near-ai/fp8` | `fp8` | Yes | $0.080 / $0.500 | Unknown (rate-limited) | `HTTP 429`: `Provider returned error` — `z-ai/glm-5.3-flash is temporarily rate-limited upstream` (`limit_source: upstream_provider_shared_pool`, `Retry-After: 2`) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |
| `relace/fp4` | `fp4` | Yes | $0.0356 / $0.0815 | **No (refused)** | `HTTP 404`: `No allowed providers are available for the selected model. Providers serving z-ai/glm-5.3-flash-20260826: ... but your request's provider.only preference permits only: relace/fp4.` (`routing_funnel`: `Initial Endpoints: 37` → `Filter by Image Support: 34`) | `list-model-endpoints`, `/api/v1/endpoints/zdr`, OpenRouter chat probe, 2026-12-07 |

- Comparing `available_providers` in OpenRouter's 404 payload against all 37 catalog endpoints shows the 3 endpoints dropped by `Filter by Image Support` are `relace/fp4` (1) and `sail-research/us`, `sail-research/fp4` (2). The cheapest catalog endpoint (`relace/fp4`) does not serve images.

### 2. Image tokens, cost, and latency per benchmarked upstream

Three upstreams were selected for the full 15-photo × 3-repeat run (45 image calls + 1 text-only baseline each; 138 calls total, $0.02474): `wafer/us` (ZDR `nvfp4`, lowest cost and fast), `parasail/fp8` (ZDR `fp8`, fastest `fp8` in probe without BaseTen's shared-pool 429 history from `#670`), and `z-ai/fp8` (non-ZDR author `fp8`, already pinned for `exercise.simple_howto`). Every call (135/135) returned HTTP 200 with valid JSON matching the schema.

**Image token scaling (identical across all three upstreams, OpenRouter chat benchmark, 2026-12-07):**

| Re-encoded JPEG dimensions (px) | Pixel count | Total prompt tokens | Text-only baseline tokens | Image tokens (`prompt − baseline`) | Tool and date |
|---|---|---|---|---|---|
| 592 × 1024 | 606,208 | 1,094 | 278 | 816 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| 768 × 1024 / 1024 × 768 (4:3) | 786,432 | 1,316 | 278 | 1,038 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| 1024 × 881 | 902,144 | 1,464 | 278 | 1,186 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| 1024 × 1024 (1:1) | 1,048,576 | 1,649 | 278 | 1,371 | OpenRouter chat benchmark (`usage`), 2026-12-07 |

- Even at the worst-case 1:1 1024 × 1024 crop (`1,371` image tokens), actual image tokens sit below ADR-0037's `~1,500` estimate; standard 4:3 phone captures use `1,038` image tokens.
- At `reasoning.effort: low`, median reasoning tokens were `0` (`wafer/us`, `parasail/fp8`) and `1` (`z-ai/fp8`), with max `38–67` across all 135 calls, keeping median total output tokens to `81–85` (far below ADR-0037's `~1,000` output-token assumption).

#### Upstream 1: `wafer/us` (ZDR, `nvfp4`)

| Metric | Value | Tool and date |
|---|---|---|
| Images accepted | Yes (`45/45`, 0 errors) | OpenRouter chat benchmark, 2026-12-07 |
| ZDR | Yes | `GET /api/v1/endpoints/zdr`, 2026-12-07 |
| Quantization / Catalog price | `nvfp4` · $0.042 / $0.184 per M tokens (cache read $0.041/M) | `list-model-endpoints`, 2026-12-07 |
| Catalog 30m latency / uptime | p50 482 ms, p90 1,455 ms · 100% uptime (53,774 req) | `list-model-endpoints`, 2026-12-07 |
| Image tokens (min / med / max) | 816 / 1,038 / 1,371 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Prompt tokens (min / med / max) | 1,094 / 1,316 / 1,649 (text baseline: 278; cache hits: 36/45) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Completion tokens (min / med / max) | 66 / 81 / 154 (reasoning: med 0, max 60) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Cost per photo (min / med / mean / max) | $0.000059 / $0.000073 / $0.000075 / $0.000085 | OpenRouter chat benchmark (`usage.cost`), 2026-12-07 |
| Wall latency (p50 / p95 / max, n=45) | **1,749 ms / 3,101 ms / 3,620 ms** | OpenRouter chat benchmark (nearest rank), 2026-12-07 |

#### Upstream 2: `parasail/fp8` (ZDR, `fp8`)

| Metric | Value | Tool and date |
|---|---|---|
| Images accepted | Yes (`45/45`, 0 errors) | OpenRouter chat benchmark, 2026-12-07 |
| ZDR | Yes | `GET /api/v1/endpoints/zdr`, 2026-12-07 |
| Quantization / Catalog price | `fp8` · $0.150 / $0.500 per M tokens (cache read $0.030/M) | `list-model-endpoints`, 2026-12-07 |
| Catalog 30m latency / uptime | p50 503 ms, p90 1,092 ms · 100% uptime (25,676 req) | `list-model-endpoints`, 2026-12-07 |
| Image tokens (min / med / max) | 816 / 1,038 / 1,371 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Prompt tokens (min / med / max) | 1,094 / 1,316 / 1,649 (text baseline: 278; cache hits: 15/45) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Completion tokens (min / med / max) | 61 / 84 / 145 (reasoning: med 0, max 38) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Cost per photo (min / med / mean / max) | $0.000081 / $0.000237 / $0.000213 / $0.000294 | OpenRouter chat benchmark (`usage.cost`), 2026-12-07 |
| Wall latency (p50 / p95 / max, n=45) | **1,736 ms / 3,148 ms / 4,581 ms** | OpenRouter chat benchmark (nearest rank), 2026-12-07 |

#### Upstream 3: `z-ai/fp8` (non-ZDR, author `fp8`)

| Metric | Value | Tool and date |
|---|---|---|
| Images accepted | Yes (`45/45`, 0 errors) | OpenRouter chat benchmark, 2026-12-07 |
| ZDR | No | `GET /api/v1/endpoints/zdr`, 2026-12-07 |
| Quantization / Catalog price | `fp8` · $0.150 / $0.500 per M tokens (cache read $0.030/M) | `list-model-endpoints`, 2026-12-07 |
| Catalog 30m latency / uptime | p50 1,227 ms, p90 2,951 ms · 100% uptime (51,096 req) | `list-model-endpoints`, 2026-12-07 |
| Image tokens (min / med / max) | 816 / 1,038 / 1,371 | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Prompt tokens (min / med / max) | 1,094 / 1,316 / 1,649 (text baseline: 278; cache hits: 3/45) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Completion tokens (min / med / max) | 61 / 85 / 148 (reasoning: med 1, max 67) | OpenRouter chat benchmark (`usage`), 2026-12-07 |
| Cost per photo (min / med / mean / max) | $0.000203 / $0.000254 / $0.000257 / $0.000294 | OpenRouter chat benchmark (`usage.cost`), 2026-12-07 |
| Wall latency (p50 / p95 / max, n=45) | **2,600 ms / 3,172 ms / 3,334 ms** | OpenRouter chat benchmark (nearest rank), 2026-12-07 |

### 3. Reading accuracy against labels and fallback check

All 135 calls were hand-checked against the pre-confirmed labels (`n = 45` calls = 15 photos × 3 repeats per upstream; OpenRouter chat benchmark, 2026-12-07):

| Field / slice | `wafer/us` (ZDR `nvfp4`) | `parasail/fp8` (ZDR `fp8`) | `z-ai/fp8` (non-ZDR `fp8`) | Tool and date |
|---|---|---|---|---|
| `is_machine` | 45/45 (100.0%) | 45/45 (100.0%) | 45/45 (100.0%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `kind` | 40/45 (88.9%) | 39/45 (86.7%) | 39/45 (86.7%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `brand` — overall (printed + unprinted) | 42/45 (93.3%) | 41/45 (91.1%) | 42/45 (93.3%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `brand` — printed subset (`n=42`) | 39/42 (92.9%) | 38/42 (90.5%) | 39/42 (92.9%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `brand` — unprinted abstention (`n=3`) | 3/3 (100.0%) | 3/3 (100.0%) | 3/3 (100.0%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `model` — overall (printed + unprinted) | 42/45 (93.3%) | 40/45 (88.9%) | 40/45 (88.9%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `model` — printed subset (`n=18`) | 18/18 (100.0%) | 16/18 (88.9%) | 16/18 (88.9%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `model` — unprinted abstention (`n=27`) | 24/27 (88.9%) | 24/27 (88.9%) | 24/27 (88.9%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| `exercise` (match in top 3) | 43/45 (95.6%) | 41/45 (91.1%) | 41/45 (91.1%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| **Core overall** (`is_machine` + `kind` + `exercise`) | **40/45 (88.9%) · 13/15 photos** | **39/45 (86.7%) · 13/15 photos** | **39/45 (86.7%) · 13/15 photos** | Hand-scored OpenRouter benchmark, 2026-12-07 |
| **Strict all-fields** (core + `brand` + `model`) | **37/45 (82.2%) · 12/15 photos** | **34/45 (75.6%) · 11/15 photos** | **34/45 (75.6%) · 11/15 photos** | Hand-scored OpenRouter benchmark, 2026-12-07 |
| Close-up stickers/placards (`n=21`, 7 photos) | Core 21/21 (100%) · All 18/21 (85.7%) | Core 21/21 (100%) · All 18/21 (85.7%) | Core 21/21 (100%) · All 18/21 (85.7%) | Hand-scored OpenRouter benchmark, 2026-12-07 |
| Angled whole-machine shots (`n=24`, 8 photos) | Core 19/24 (79.2%) · All 19/24 (79.2%) | Core 18/24 (75.0%) · All 16/24 (66.7%) | Core 18/24 (75.0%) · All 16/24 (66.7%) | Hand-scored OpenRouter benchmark, 2026-12-07 |

- **Error patterns (aggregates only):**
  - **All core misreads happened on 2 of the 8 distant/angled whole-machine shots:** one lower-body selectorized machine whose dark placard was too small at 768 × 1024 was misread as a leg extension/curl on 8 of 9 calls (1 of 3 correct on `wafer/us`), and one dimly lit angled 45-degree leg press was called a hack squat or hedged as a leg press / hack squat on 9 of 9 calls (though 7 of 9 calls still included leg press in `likely_exercises`) while its small stylized frame logo was misread or dropped on 9 of 9 calls.
  - **Close-up stickers and mounted placards scored 100% (63/63) on core identification and 100% (63/63) on printed `brand`.**
  - **Invariant 4 compliance was clean:** `0/135` calls fabricated an unprinted brand or commercial series name (`9/9` `null` on the unbranded control and `72/81` `null` across all 9 unprinted-model photos; `0/81` fabricated an unprinted series name), `0/135` mentioned people or specific weight loads/settings, and the longest description was `202` characters (under ADR-0037's ~300-character limit). The only `model` abstention misses (`9/81` calls, `3/27` per upstream) came from copying a generic placard heading (e.g. the machine's printed exercise title) into `model`.
- **`google/gemini-3.1-flash-lite-image` fallback not triggered:** The measured photo misread rate was **13.3% (2/15)** on core identification across all three upstreams and **20.0%–26.7% (3–4/15)** on strict all-fields — well below the `> 1/3` (`> 5/15`, 33.3%) threshold. For context, `list-model-endpoints` (OpenRouter MCP, 2026-12-07) lists `google/gemini-3.1-flash-lite-image` at $0.25/$1.50 per M tokens with 30m latency p50 5,080–6,254 ms (Google AI Studio / Vertex), which would exceed G14's p50 budget on the vision call alone.

### 4. G14 latency budget check

PRD-0014 G14 bounds a log turn at **p50 ≤ 5 s** and **p95 ≤ 10 s** from send to draft card. Per ADR-0037, a machine photo routes directly to gym (skipping the LLM router):

- **Photo-only turn (no sets typed):** Pillow in-memory re-encode (~0.02–0.05 s) + `gym.machine_read` on `wafer/us` (p50 1.75 s, p95 3.10 s) + trigram lookup and Jev `machine_pick` / `exercise_pick` (~0.35–0.40 s p50, ~0.70 s p95 per ADR-0026) → estimated **~2.2–2.5 s p50** and **~4.0–4.5 s p95**, comfortably within G14.
- **Photo + typed text with sets:** adds `gym.extract` (~1.7 s p50, ~2.6–3.1 s p95 per ADR-0026 `#436`) → estimated **~3.8–4.2 s p50** and **~6.5–7.5 s p95**, still within G14, though a concurrent slow tail on both calls could approach 10 s.

## Recommendations for this project

- **Pin `wafer/us` (ZDR, `nvfp4`) as `gym.machine_read`'s primary upstream** in `Settings` (ADR-0037, ADR-0026), with `reasoning.effort: "low"` and a **10 s** per-call timeout (> 2× the measured 3.62 s max on `wafer/us` and 4.58 s max on `parasail/fp8`). It meets ADR-0037's ZDR preference, matched or beat both `fp8` endpoints on every accuracy metric, delivered the lowest p95 (3.10 s) and max (3.62 s), and cost median **$0.000073/photo** (3.2× cheaper than `fp8`, > 13× below ADR-0037's $0.001 estimate).
- **Keep `parasail/fp8` (ZDR, `fp8`) as the documented fallback choice** if `wafer/us` later shows 429s or quality drift in `evals/smoke/`: it is ZDR, 100% uptime, p50 1.74 s / p95 3.15 s, and $0.000237 median per photo. Avoid `relace/fp4` and `sail-research/*` (refuse images), avoid `near-ai/fp8` (shared-pool 429), and avoid `baseten/fp8` as a solo `only` pin given its `#670` shared-pool 429 history.
- **Keep `z-ai/glm-5.3-flash` at `effort: low`; do not switch to `google/gemini-3.1-flash-lite-image`.** No ADR-0037 amendment is needed: the model, effort, ZDR preference, and G14 budget all hold.
- **Carry two findings into `gym.machine_read` v1 and the camera UI (M2p):**
  1. Tighten `gym.machine_read` v1's rule for `model` to state explicitly that a placard's exercise/machine heading alone is not a model name, cutting the minor `model` over-extraction seen on unlabelled decals.
  2. Where the UI prompts the athlete to take a photo, nudge them to frame the machine's instructional placard or brand plate when one is present: close-up placards scored 100% on core identification and brand, whereas distant angled shots with unreadable placards accounted for every core misread.

## Open questions

- **Public photos vs. owner-captured gym photos:** This spike used 15 publicly available machine stickers and gym-floor photos rather than owner-captured smartphone photos in the owner's actual gyms. Real phone photos (motion blur, gym glare, European/Polish brands and multilingual stickers, or dirty/worn placards) may shift the error rate; M2p's photo smoke set (`evals/smoke/`, ADR-0034, ADR-0037) should verify `wafer/us` on the owner's own re-encoded photos before shipping.
- **End-to-end G14 latency with full turn orchestration:** This spike measured the vision call alone; real photo-turn p50/p95 (including multipart upload over mobile networks, Pillow re-encode, `machine_pick`, and optional `gym.extract`) must be verified once the M2p photo turn is wired.
- **Single-upstream pin vs. two-upstream ZDR allowlist:** ADR-0037 calls for a pinned upstream (`only: ["wafer/us"]`), whereas `#670` showed a single-provider `only` pin can fail during upstream rate limits. Whether `gym.machine_read` should pin `only: ["wafer/us"]` or allow `["wafer/us", "parasail/fp8"]` with `sort: "latency"` can be settled when M2p adds its `Settings` key.

## Sources

| Source | Kind | Version or date read |
|---|---|---|
| OpenRouter MCP `get-model` (`z-ai/glm-5.3-flash`) | OpenRouter MCP | 2026-12-07 |
| OpenRouter MCP `list-model-endpoints` (`z-ai/glm-5.3-flash`, `google/gemini-3.1-flash-lite-image`) | OpenRouter MCP | 2026-12-07 |
| OpenRouter [`GET /api/v1/endpoints/zdr`](https://openrouter.ai/api/v1/endpoints/zdr) and [ZDR guide](https://openrouter.ai/docs/guides/features/zdr) | Official docs / API | 2026-12-07 |
| OpenRouter [Provider Integration — Endpoints that do not accept media input](https://openrouter.ai/docs/guides/providers/integration) | Official docs (`search-docs`) | 2026-12-07 |
| Scratchpad OpenRouter chat completions probe (17 upstreams) & benchmark (3 upstreams × 15 photos × 3 repeats) | Measured spike (owner-approved $2 cap, $0.0285 spent) | 2026-12-07 |
| [ADR-0037](../adr/0037-machine-photos-and-athlete-machines.md), [ADR-0026](../adr/0026-llm-latency-plan.md), [PRD-0014](../prd/0014-ai-training-companion.md) | Project docs | 2026-12-07 |
