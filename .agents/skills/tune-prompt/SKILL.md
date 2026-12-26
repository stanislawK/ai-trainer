---
name: tune-prompt
description: Only run when the user explicitly invokes /tune-prompt. Change a prompt template, a Jev decision set or its thresholds, a model ID, provider routing or the router — update the smoke set from real chats, make the change, pass the smoke set, and show the run in the draft PR. Full eval runs only on demand.
---

# Tune prompt (ADR-0008, ADR-0020, ADR-0034)

Apply this to the `template-id` (or decision ID) the user asked for. Only run when explicitly requested by the user (smoke runs call real models and cost money).

Smoke runs call real models through OpenRouter. They cost cents, but say so before the first run.

The same loop covers a **Jev decision set** (`src/ai_trainer/llm/decisions/<id>/v<N>.en.yaml`):
- Its cases carry expected labels.
- The change is a new `v<N+1>.en.yaml`, a `DECISION_MODEL` change or a threshold change in `Settings`.
- A new set starts at a conservative threshold. A threshold moves on feedback (`uv run ai-trainer feedback-report`), with the counts quoted in the PR.

## Smoke loop (every change)

1. **Cases from real chats.** Update `evals/smoke/<template-id>.yaml`, about 5–10 cases.
   - Cut them from `evals/field/` transcripts first, keep the athlete's wording as typed, and set `metadata.field` to the transcript.
   - Add a synthetic case only for a reported bug or a safety rule. A new specialist's case, or a case for scope a PRD adds before any field chat covers it, may be worded by that PRD's acceptance criteria (`metadata.prd`, ADR-0034 #421 and #622 amendments). Such cases don't count against the field majority.
   - An answer case may carry knowledge passages, written for it until a field chat cites the knowledge base (`metadata.knowledge_source: synthetic`), and grade the cited titles with `expect.cites` (ADR-0034 #428 amendment).
   - Imperial units and V/YDS grades are best effort (G15): don't add cases for them.
   - Cases can come with the change; they don't have to come first.
2. **Change.** Write the new version as `src/ai_trainer/llm/prompts/<template-id>/v<N+1>.en.md`, or change the model ID, provider routing or reasoning effort in `Settings`.
   - Never edit a version that has a committed baseline.
   - For a model or routing change, shortlist candidates with the OpenRouter MCP first (`.agents/rules/openrouter-mcp.md`): stable/GA, the parameters the template needs, the `reasoning` block from `get-model`, and price and live latency from `list-model-endpoints`.
   - Record why each candidate was picked or dropped (ADR-0026).
3. **Run.** `uv run ai-trainer-evals smoke <template-id> --max-usd <USD>` runs the app's version once per case, code-graded with no judge.
   - Before each paid run, state its planned calls and its `--max-usd` limit in USD. The command prints the planned calls and the last recorded cost before its first call.
   - Every case passes, or the case is listed under `known_gaps` with a ticket number.
   - A model swap compares smoke sets: run the set once per case on the current model and on each candidate (`--model <id>`), each with its `--max-usd` limit.
   - When the change touches routing, replies or safety, also run the safety set (`smoke safety --max-usd <USD>`). It runs with its judge and must pass.
4. **Show.** Paste the run's summary into the draft PR's Acceptance section. The owner's review of the draft PR is the approval (ADR-0035); there is no separate promote gate.

## Full run (only when the owner asks)

Run the full suite only for:
- a release the owner wants checked;
- when the owner asks.

A model swap is not a reason for one: it compares smoke sets (step 3 above).

Steps:
1. **Run.** State the planned calls and the limit in USD, then `uv run ai-trainer-evals run <template-id> --max-usd <USD> [--version N]` runs the existing datasets with repeats and `LLMJudge`, and diffs against the committed baseline.
2. **Report.** Report regressions per grader and per case, with imperial and V/YDS regressions on their own line. A change aimed at latency also reports p50, p95 and USD per log turn from the latency scenario (ADR-0026).
3. **Promote.** `--promote` writes `evals/baselines/<template-id>.json` as a reference point, never as a gate.

The judge model is set explicitly with `set_default_judge_model(OpenRouterModel(settings.eval_judge_model))` and must differ from the model under test.

Until the `smoke` command exists (M1e), a change runs `uv run ai-trainer-evals run <template-id> --max-usd <USD>` on the existing dataset once and shows the result in the draft PR, without a promote.
