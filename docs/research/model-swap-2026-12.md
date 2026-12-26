# DeepSeek V4.1 Flash and newer Jev versions against today's defaults

Measured for [#914](https://github.com/stanislawK/ai-trainer/issues/914) on 2026-12-26, on this project's own smoke sets and datasets. It informs a decision and makes none (ADR-0026 owns the text models, ADR-0020 owns Jev). The owner stopped the runs because of their cost, so some comparisons are missing. They are listed under *Not measured*.

- **Text models:** `z-ai/glm-5.3-flash` (today) and `deepseek/deepseek-v4.1-flash-1214`, on fp8/nvfp4 upstreams sorted by latency. How-to and answers used fp8 only.
- **Jev:** `typesafe/jev-1.13` (today), `jev-1.14` and `jev-1.16`.

## Summary

| Area | Finding |
|---|---|
| Router and workout extraction | DeepSeek at effort `low` matches or beats GLM's committed baselines, except `gym.extract` (98.5% against 99.0%), and answered faster |
| Effort `none` for extraction | Rejected: `gym.extract` 90.1%, `cycling.extract` 94.9% |
| Machine photos | Keep GLM: DeepSeek read one leg press as a chest press in 3 of 3 runs |
| Jev | Keep 1.13: 1.16 and 1.14 each regress on at least one set |

## Text models

Full datasets, 3 repeats per case, at most 4 cases at once. GLM's column is its committed baseline, some of it from older template versions, not a same-day run.

| Template | GLM baseline | DeepSeek `none` | DeepSeek `low` |
|---|---|---|---|
| `router` | 99.3% | 100% | 100% |
| `gym.extract` | 99.0% | 90.1% | 98.5% |
| `climbing.extract` | 92.8% | 93.2% | 95.4% |
| `cycling.extract` | 99.0% | 94.9% | 99.8% |

At `low`, two `gym.extract` cases fail in all three repeats: the date when an earlier turn gave the day, and a log in pounds (best effort, PRD 0008 G15).

Smoke sets, one run per case:

| Smoke set | GLM | DeepSeek |
|---|---|---|
| `gym.extract` | 16/25 | 25/25, at `none` and at `low` |
| `cycling.extract` | 6/7 | 6/7 at `none`, 7/7 at `low` |
| `exercise.simple_howto` | 5/7 | 6/7 |
| `media.picture_brief` | 7/8 | 8/8 |
| `gym.machine_read` | 7/7 | 6/7, on `wafer/us` and on `parasail/fp8` |
| `router`, `climbing.extract`, `gym.answer`, `safety`, four `onboarding.*` | all pass | all pass |

GLM failed 9 or 10 `gym.extract` smoke cases in each of three runs that day, often with missing sets or reps ("Gym 8 pull ups 3x" lost its 3 sets). The cause is unknown: the model, an upstream, or this setup. Production was not checked.

Time per call in the full runs. The two columns are not a controlled comparison: GLM's calls come from a run with uncapped concurrency in which most calls were refused.

| Template | GLM p50 / p95 | DeepSeek `low` p50 / p95 |
|---|---|---|
| `router` | 1.5 s / 2.4 s (51 calls) | 0.5 s / 0.9 s (141) |
| `gym.extract` | 2.1 s / 2.9 s (50) | 0.7 s / 1.3 s (135) |
| `climbing.extract` | 2.0 s / 2.5 s (51) | 0.9 s / 1.5 s (195) |
| `cycling.extract` | 1.7 s / 7.6 s (49) | 0.9 s / 1.8 s (138) |

DeepSeek's slowest call took 12.2 s (`cycling.extract`).

**Routing.** `DEFAULT_SIMPLE_HOWTO_PROVIDER` pins `z-ai/fp8`, which doesn't serve DeepSeek; `{"quantizations": ["fp8"], "sort": "latency"}` worked. DeepSeek's $0.02/$0.10 per million tokens is an mxfp4 upstream our filter excludes; fp8 starts at about $0.05/$0.30 (OpenRouter public endpoints API, 2026-12-26).

## Jev

| Set | 1.13 | 1.14 | 1.16 |
|---|---|---|---|
| `router_fast` accuracy / coverage at `multi_request` 0.3 | 1.000 / 0.624 | 1.000 / 0.574 | **0.944** / 0.631 |
| `exercise_shortlist` wrong in repeated runs (5 each) | none new | misses "Biceps Curls With Barbell" 4/5 | "Shrugs, Dumbbells" and "Butterfly" → *Butterfly Yoga Pose*, 5/5 |
| `picture_brief_check` | pass | regresses at `keeps_rules` 0.45 | pass, clearer separation |
| `safety_screen`, `goal_kind`, `exercise_simple_howto_check` | pass | pass | pass |

- **1.16 `router_fast`:** "Did 5x5 squats at 100 kg, but my knee really hurts on the way down" was taken as pain only, which drops the log. At `multi_request` 0.1 it still failed once. At 0.06, accuracy was 1.000 over 10 repeats and coverage 0.591.
- **1.16 `exercise_shortlist`:** thresholds of 0.95 to 0.99 never fixed "Shrugs" and began losing right picks.
- `live rising straight arms` fails on every version here, because this setup had no search embeddings.

## How realistic the cases were

Of the 184 smoke cases, 16 name a field transcript (`metadata.field`), and all of them come from one gym session on 2026-10-28. None of the 365 dataset cases names one. Router, climbing and cycling results therefore rest on written cases, not on what athletes typed. Real chats can now be exported (`scripts/prod/field_export.py`, ADR-0038), so a later comparison should start from those.

## Not measured

- USD per log turn, and p50/p95 from the latency scenario (ADR-0026).
- A same-day full GLM run to compare with. The first attempt was mostly refused with HTTP 402.
- Complete DeepSeek full runs for `chitchat` and `onboarding.*`. The chitchat run scored 98.5%, with one judge call refused.

## Cost

The API key's usage for the whole day was $2.55, which is an upper limit for these runs. The amount per run was not recorded. The runs made more than 5,000 model calls, far too many for what they showed.
