# Codex full-delivery review routing

Use this reference from the Codex actions for full delivery (ADR-0035, Codex amendment). The reduced maintenance procedures retain their own gates. The review roles are project roles discovered from the current checkout: plan-critic, ac-skeptic and code-reviewer.

## Preflight and provenance

1. Before delivery, call the live model inventory (`functions.list_agent_models` when exposed). Obtain the owner's approved ordering of distinct exact model IDs from weakest to strongest. Record the approved order, available IDs, supported reasoning efforts and the inventory source in state.md. Do not rank unknown IDs by their names or reasoning efforts. Higher reasoning effort alone cannot qualify as a stronger model.
2. Check the current session's native role roster for all three required roles; check the current worktree's role definitions. A file existing is only configuration evidence, not proof of runtime discovery. Restart in the correct checkout if the roster is stale; require verified discovery before relying on a role.
3. Before Phase B, confirm the actual intended builder model and effort and their relationship to the approved list. Keep the existing builder selection (default inherited or the approved builder label route); confirm the effective actual builder model and effort after the build from native runtime/session metadata. A requested or inherited model is not independent proof of execution. If identity cannot be verified, stop under the exception procedure. Before each gate and on resume, recheck changed inventory, roles, labels, actual builder identity, review inputs and owner decisions.
4. Keep model:opus and model:sonnet as plan-routing inputs, alongside risk:high and risk:low. High risk always takes precedence. For high risk or model:opus use the top approved tier for the plan critic; otherwise use the approved standard tier (first in the order). The code reviewer depends on risk and the actual builder model, not the plan critic's model or effort. On low risk select the next stronger approved tier, or a fresh peer at the top tier if the builder is at the top. On high risk select the top approved tier for code reviewer and separate AC skeptic. An absent intermediate intended tier does not authorize skipping that tier; an absent intended top tier does not make the builder top-tier by default.
5. For each requested selection validate the exact ID and supported effort against the live inventory. If any required tier, actual identity, effort, role, spawn, or resulting provenance is unavailable or unverified, stop the affected gate for an explicit scoped owner exception. Report the reason, intended selection, available alternatives and effect on the gate. Record owner decision and approved fallback ID/effort, if any, before continuing. Never silently downgrade or count an effort change as a model upgrade. An exception for one gate or run does not authorize another.

## Automatic round limits

Full Codex delivery only. Save the original issue body from the existing fetch as `issue.md` beside `plan.md`. Refresh it if the scope changes. Check the recorded issue and AC digests before each gate. For delivery or feedback regenerate the exact `git diff origin/main...HEAD` as `diff.patch` and the complete AC list as `acs.md`. Before spawning, reserve once per step and revision with
`.venv/bin/python -m scripts.codex_review_round .acceptance/<n>/state.md <step> <digest>` from the ticket checkout.
The helper snapshots only the required inputs into the returned review packet. On failure correct stale or missing inputs before launch. Give each fresh reviewer only its assigned file paths in that packet, the worktree and the role instructions. Plan critics receive issue and plan, with the issue's `size:` label in the prompt, AC skeptics receive ACs and diff, combined reviewers receive both ACs and diff, split code reviewers receive the diff only. Never pass prior verdicts, builder history or state. Read assigned inputs once, then only cited requirement ranges and specific source lines needed to resolve a concrete question. Preserve complete diff coverage and every rubric check. Avoid scans of unrelated files, logs and skills.

Use `plan` with the plan SHA-256, `delivery` with the full reviewed commit SHA, or `feedback` for owner PR feedback with the reviewed commit SHA. A combined two-pass review or parallel review pair consumes one reservation. Record verdicts and findings alongside the reservation. Resume pending reviews without relaunching. Never reset on fixes, syncs, acceptance, or resume. For legacy state, reconcile earlier launches into ordered `review-round <step> <number> <digest> -` records before reserving. Escalate uncertain history.

Apply this table only after input checks and [repeat review evidence](#repeat-review-evidence) for every repeat delivery or feedback reservation.

| Condition | Action |
| --- | --- |
| First or second round | Launch |
| Third round after a valid new HIGH in round two and its fix | Verify |
| Any other third round or any fourth round | Escalate |

The plan gate always goes to the owner after two failures. A smaller version chosen after two plan rounds goes straight to the plan gate without a third, and the owner's answer there resolves it. For delivery or feedback only, the parent must verify and record a new, in-scope reviewer-rated HIGH from round two, its finding ID, fix and test evidence and append `review-fixed <step> 2 <round-two-digest> new HIGH <id> <fixed-digest>` to state.md before passing `--fixed-new-high <id>` to the reservation command for the changed revision. Repeated, pre-existing, ungraded or lower-severity findings do not qualify. Keep fresh independent review and existing model selection for verification.

On a blocked reservation or exhausted budget with unresolved findings, stop before another launch or push. Give the owner the findings, severity, evidence, current revision and recommended next action. Record the decision. No automatic fourth round or publication without current passing evidence. Retain stricter maintenance limits.

## Fresh independent reviewer lifecycle

- Spawn each review using native `collaboration.spawn_agent` with the discovered agent_type, explicit selected model and reasoning_effort, and `fork_turns="none"` for a fresh context. Pass exact ticket worktree and only needed inputs, rubric and applicable rules; require strictly read-only review (no edits, mutating commands or GitHub comments). Project role instructions carry this restriction. Role config inherits parent session authority; do not claim independent sandbox enforcement. If independently enforced read-only execution is available, use it; otherwise enforce the read-only brief and confirm the review did not mutate the checkout.
- Phase A: run plan-critic with issue body, plan path and cited requirements. Record verdict. Follow the ordinary critic retry and human plan gate.
- Phase C low risk: spawn one code-reviewer with both AC list and diff; run Pass 1 AC skepticism then Pass 2 structured code review. Record both verdicts from that one fresh reviewer.
- Phase C high risk: spawn the code-reviewer with diff only and separate ac-skeptic in parallel with AC list and diff. Await both independent verdicts. Do not combine high-risk review. All reviewers use the selected top tier.
- Within the automatic round limits, fix valid findings and challenges and rerun affected reviews using fresh context and current evidence per shared workflow. Do not reuse a reviewer from Phase B, Phase A or an earlier review.
- Record for each builder/reviewer invocation in state.md: gate, role, input revision or digest, agent/session identifier, requested_model, requested_effort, actual model and effort separately, verdict (or both pass verdicts), source of actual identity, and exception decision if applicable. Record actual_model=unverified and actual_effort=unverified when runtime metadata does not establish them; do not copy request values into actual fields. Check runtime/session metadata correlated to that invocation, then stop under the exception procedure if identity or effort still cannot be verified. Include provenance and verdicts in the draft PR. Never expose raw private session logs.

## Read-only simulation

For the prompt “Simulate low, high and unavailable review tiers without GitHub writes”, use synthetic approved tier IDs standard < stronger < top and a fixture inventory, with an ordinary model:sonnet label unless specified. The table demonstrates expected decisions before reviewer launch. Standard is the weakest approved model in this fixture. A missing required tier, unknown builder or an unsupported requested effort blocks the preflight rather than launching a reviewer. Model:opus on low risk changes the plan critic to top; it retains the low-risk combined code review route.

| Risk | Actual builder | Available | Plan critic | Code reviewer | Mode |
| --- | --- | --- | --- | --- | --- |
| low | standard | all | standard | stronger | combined |
| low | top | all | standard | top | combined |
| high | standard | all | top | top | split |
| low | standard | stronger absent | stop | stop | exception |
| high | standard | top absent | stop | stop | exception |
| low | unknown | all | stop | stop | exception |
| low | standard | unsupported effort | stop | stop | exception |

Run in fresh Codex sessions from a clean checkout and sibling ticket worktree; capture the live role roster and inventory separately from fixture routing. For available cases use approved real model IDs to demonstrate fresh reviewer selection, collect runtime provenance and verify resulting mode. For unavailable cases demonstrate a stop and the exception request without spawning the unavailable selection. No GitHub writes or production access. Distinguish simulated routing, configuration checks and actual live discovery/selection; a blocked execution remains blocked evidence.

## Repeat review evidence

Before another delivery or feedback reservation, reconcile **all** original verdicts under the [repair procedure](codex-lifecycle.md#repair-verification). Keep the following JSON records beside state.md, outside packets. Use the exact source key `<step>-<round>-<reviewed-sha>`. For legacy rounds reconstruct from original verdicts or escalate if uncertain. Never change steps or reset a budget.

1. Before fixes, save `findings-<key>.json` and append exactly one `review-inventory <step> <round> <reviewed-sha> <sha256-of-file>` line to state.md. Use mode `combined` for one two-pass reviewer or `parallel` with both code-reviewer and ac-skeptic verdicts. Preserve both pass results in state. Normalize each role to PASS only with no open obligations, FAIL otherwise. Never record a pending review as complete. Use unique IDs, retaining original reviewer IDs in state with any necessary role qualification.
2. Save `repair-<key>.json` against the fixed commit. Proof paths are ticket-relative and digests cover exact bytes. Red and green refer to runner JSON files with adjacent logs, matching AC and command. Capture red from the reviewed HEAD with the failing test added. Keep pre-commit green proof and rerun green on the clean fixed commit for the repair record. A clean prior verdict permits a documented AC or routing change at the same SHA for round two. Use `executable:false` in the inventory only for allowed non-executable cases and supply `rationale` and proof instead. Owner and disputed items require actual resolution, proof and the exact text following `decision: ` in state as `decision`. Never classify a required code fix as an owner check.
3. For sync or acceptance changes after clean verdicts use empty findings and responses plus a nonempty repair `reason`. For an isolated smaller fix only id, fix and applicable evidence are needed. Severity is HIGH, MEDIUM, LOW or ungraded. Kinds are code, challenge, owner and disputed.

Synthetic example with placeholder digests and paths, one object per file in order:

```json
{"version":1,"mode":"combined","verdicts":{"code-reviewer":"FAIL"},"findings":[{"id":"F1","role":"code-reviewer","severity":"HIGH","ac":"AC1","kind":"code","new":true,"recurring":false}]}
{"version":1,"fixed":"<commit>","responses":[{"id":"F1","fix":"clear debug flags before launch","rule":"no debug output","entry_points":"CLI and direct","adjacent":"launch failure","counterexample":"direct call with debug enabled","risk":"manual transport check remains","proof":{"path":"inspection.md","sha256":"<digest>"},"red":{"path":"verification/<red>.json","sha256":"<digest>"},"green":{"path":"verification/<green>.json","sha256":"<digest>"}}]}
```

The reservation helper checks structure and evidence under the state lock before packet creation. A complete record never grants an extra round, a passing review or owner acceptance. Keep the existing third-round conditions and escalation limits.
