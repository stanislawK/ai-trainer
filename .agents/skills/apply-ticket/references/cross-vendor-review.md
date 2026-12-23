# Cross-vendor review via `swarm` (`apply-ticket` reference)

Authorized by ADR-0035 (2026-12-09 amendments) for read-only review gates only:
- **Step 5 (`plan-critic`, `risk:high` only):** opposite vendor's **top** reasoning/pro tier (`risk:low` uses same-vendor `invoke_subagent` on `"flash"`).
- **Step 10 & Step 12 (Phase C review):**
  - **`risk:low` (combined two-pass review):** ONE cross-vendor `swarm` worker on the opposite vendor's **standard/mid** tier runs both Pass 1 (AC skepticism against `acs.md` + `diff.patch`) and Pass 2 (structured `code-reviewer` against `diff.patch`). No separate `ac-skeptic` subagent spawn.
  - **`risk:high` (split independent review):** Run same-vendor `ac-skeptic` (`invoke_subagent`, `Model: "pro"`) **and** cross-vendor `code-reviewer` (`swarm` worker, opposite vendor's **top** tier) **in parallel**.

Never use `swarm` for Phase B coding (ADR-0035 invariant 7).

## Protocol

1. **Discover models.** Call `swarm(action="models")` (retry with `all: true` if the suggested list has no model from another vendor).
2. **Pick opposite vendor by risk tier** compared against this session's current model vendor (e.g., Gemini vs Claude):
   - **`risk:high`:** top reasoning/pro tier of the opposite vendor (e.g., Gemini → Claude Opus; Claude → Gemini Pro).
   - **`risk:low`:** standard/mid tier of the opposite vendor (e.g., Gemini → Claude Sonnet; Claude → Gemini Flash or Pro).
   - If another non-matching vendor is available when the primary opposite vendor is missing, pick its matching tier.
3. **Fallback.** If no opposite-vendor model is available, or spawning/running the worker fails (quota, capacity, error), fall back immediately to `invoke_subagent` and record the fallback reason (never block a ticket on cross-vendor capacity):
   - `plan-critic` (`risk:high`): `invoke_subagent(TypeName="plan-critic", Model="pro")`.
   - Phase C (`risk:low` combined): two same-vendor subagents in parallel, `invoke_subagent(TypeName="ac-skeptic", Model="flash")` with `diff.patch` and `acs.md`, and `invoke_subagent(TypeName="code-reviewer", Model="flash")` with `diff.patch` only (**Code review only** mode). One same-vendor `flash` run doing both passes would be the weakest review in the flow, so the fallback keeps the two readers apart.
   - Phase C (`risk:high` split): `invoke_subagent(TypeName="code-reviewer", Model="pro")` (alongside `ac-skeptic`).
4. **Spawn read-only worker.** Call `swarm(action="add")` with:
   - `name`: `plan-critic` or `code-reviewer` (append `-r2`, `-r3` on re-runs after a killed worker);
   - `model`: exact model name from step 2;
   - `workspace: "inherit"` (reads the ticket worktree without cloning);
   - `brief`: self-contained instructions (worker starts fresh with no conversation history):
     - **Hard read-only guardrail:** *"You are a strictly read-only reviewer. Do NOT edit or write files, do NOT run mutating commands, and do NOT post GitHub/PR comments."*
     - **Canonical rubric:**
       - `plan-critic`: *"First read `<worktree>/.agents/plugins/ai-trainer-agents/agents/plan-critic.md` and follow its rules and exact reply format."*
       - `code-reviewer` (`risk:low` combined): *"First read `<worktree>/.agents/plugins/ai-trainer-agents/agents/code-reviewer.md` and follow its **Combined two-pass mode (Pass 1 AC skepticism + Pass 2 code review)** rules and exact reply format."*
       - `code-reviewer` (`risk:high` split): *"First read `<worktree>/.agents/plugins/ai-trainer-agents/agents/code-reviewer.md` and follow its **Code review only** rules and exact reply format."*
     - **Inputs:** exact absolute paths:
       - `plan-critic`: issue `#<n>`, issue body, `size:` label, `<worktree>/.acceptance/<n>/plan.md`.
       - `code-reviewer` (`risk:low` combined): `<worktree>/.acceptance/<n>/diff.patch`, `<worktree>/.acceptance/<n>/acs.md`, and `<worktree>`.
       - `code-reviewer` (`risk:high` split): `<worktree>/.acceptance/<n>/diff.patch` and `<worktree>`.
     - **Completion:** *"Inspect any referenced repo/ADR/rule files needed to verify suspected issues, then reply to `@coordinator` on the board in the rubric's exact format and stop."*
5. **Collect & kill.** Wait for the worker's reply (on `risk:high` Phase C, run `ac-skeptic` via `invoke_subagent` in parallel while waiting). As soon as the verdict arrives, call `swarm(action="kill", name="<worker-name>")` so no review worker lingers.
6. **Record provenance.** Log `reviewer=<role> model=<chosen model or fallback(...)>` in `<worktree>/.acceptance/<n>/state.md` and include the model (and whether `risk:low` ran combined) in the draft PR body.
