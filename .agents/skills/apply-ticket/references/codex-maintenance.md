# Codex harness maintenance

Only for Codex after [apply-ticket](../SKILL.md) steps 1–2. Preserve the existing review and merged entry points. Never infer the provider from files installed in a checkout.

## Classify with the base revision's checker

Read the issue outcome, ACs, labels, Touches and applicable rules. Always classify using `origin/main`'s checker (never a modified working-copy checker):

```bash
git show origin/main:scripts/harness_maintenance.py | python3 -I - --provider codex --classify --plan <file> ...
```

Recheck before implementation, on scope expansion, and after committing/syncing (omitting `--plan`). `--classify` only recommends a tier (it exits 0 even for `full`); enforce permission before implementation and publication with `--max-tier <lightweight|hybrid>`, which exits 1 if exceeded. The highest applicable tier wins:

- **`lightweight` (Tier 1):** Skill/rule markdown (including `.agents/rules/README.md`), `apply-ticket/references/area-branches.md`, `docs/COMMANDS.md` / `docs/design/README.md` when paired with a skill or rule update (standalone escalates to `hybrid`), `.codex/agents/design-critic.toml`, and `tests/ops/test_agent_harness.py`.
- **`hybrid` (Tier 2):** Root instructions (`AGENTS.md`, `CLAUDE.md`, `.claude/RULES.md`), `apply-ticket/SKILL.md`, `*maintenance*.md` references, `docs/adr/README.md`, standalone `docs/COMMANDS.md` / `docs/design/README.md`, and `scripts/*_maintenance.py` with their tests. Mixed Tier 1 + Tier 2 qualifies for `hybrid`.
- **`full` (Tier 3):** Unknown paths, `risk:high`, critic/reviewer policies, `.claude/` paths, `.github/`, `.codex/hooks.json`, `.codex/config.toml`, ADRs/PRDs, product code, UI mocks, migrations, deploy configs, or any mixed diff containing a Tier 3 path.

Agents may escalate voluntarily and may **never** downgrade the checker's tier. Missing labels, uncertain effects, or checker errors force `full`. Legacy `scripts/codex_maintenance.py` remains available for compatibility with in-flight PRs.

## Shared ticket lifecycle (all reduced tiers)

1. At Phase A start: `gh issue edit <n> --add-label status:in-progress --remove-label status:todo`.
2. Record `build=<lightweight|hybrid>` and `phase=<A|B|C> done <UTC ISO>` in `.acceptance/<n>/state.md` after each phase so resume works consistently.
3. Enforce `git show origin/main:scripts/harness_maintenance.py | python3 -I - --provider codex --max-tier <lightweight|hybrid>` before publishing.
4. Draft PR body must include `Closes #<n>` plus the exact top-level `Harness-Provider:` and `Harness-Delivery:` lines.
5. After opening the draft PR: `gh issue edit <n> --add-label status:in-review --remove-label status:in-progress` and run `make next-tickets` (list ready, parallel-safe tickets; never start one).

## Execution by tier

### Tier 1 — `lightweight`
1. **A.** Minimal grounding, local `.acceptance/<n>/plan.md`, `state.md` with `build=lightweight`. No issue plan comment, critic, or builder.
2. **B.** Implement directly in session (TDD + 100% touched-module coverage for executable code; local scenario checks for docs).
3. **C.** Sync `origin/main`, review the full diff locally against each AC, run `git diff --check origin/main...HEAD`, `uv run pytest tests/ops/test_agent_harness.py`, relevant targeted checks, and re-run the base checker.
4. **Publish.** Open a draft PR with exact top-level lines (not inside code fences):
   ```text
   Harness-Provider: codex
   Harness-Delivery: lightweight
   ```
   Mark plan comment, critic, and independent review as waived by ADR-0035. CI and human merge remain required.

### Tier 2 — `hybrid`
1. **A.** Same as Tier 1, recording `build=hybrid` in `state.md`. No issue plan comment, `plan-critic`, or delegated Phase B builder.
2. **B.** Implement directly in session (TDD + 100% touched-module coverage for executable code).
3. **C.** Sync `origin/main`, run targeted checks, and run **one bounded independent review** in a fresh reviewer context:
   - Provide only the issue ACs, final diff, and relevant ADR excerpts.
   - Run one combined correctness + AC review; avoid repeated repo exploration unless necessary.
   - After fixes, re-review only affected changes while retaining full-diff awareness.
4. **Publish.** Open a draft PR with exact top-level lines:
   ```text
   Harness-Provider: codex
   Harness-Delivery: hybrid
   ```
   Include the bounded review verdict, AC evidence, and base checker output.

### Tier 3 — `full`
Stop lightweight/hybrid work immediately, preserve edits and evidence, invalidate lightweight/hybrid phase markers, and restart full step 3 of [apply-ticket](../SKILL.md). Surface any missing test-first evidence. A closed or blocked ticket stops at step 1.
