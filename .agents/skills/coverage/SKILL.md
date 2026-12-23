---
name: coverage
description: After tests are green, raise line coverage of the modules touched by the current change to 100%.
---

# Coverage on touched modules (ADR-0013)

When operating on a ticket worktree `<worktree>` from the main checkout, pass `-C <worktree>` to `git` and `--directory <worktree>` to `uv`.

Codex runs the coverage command through the [verification runner](../../../docs/COMMANDS.md#automatic-codex-verification) in `fresh` mode with `--cov-fail-under=100`. Inspect missing lines in the saved log. Never substitute a cached test result for coverage.

1. List the touched modules: `git diff --name-only main...HEAD -- ':(glob)src/**/*.py' ':(glob)scripts/**/*.py'`, plus uncommitted changes in those folders from `git status --short`. Helpers under `tests/` are excluded. A test helper that deletes data or stops processes gets tests for those paths only.
2. Measure all touched modules in one run, printing only the lines still missing: `uv run pytest -q --no-header --cov=<module> [--cov=<module> …] --cov-report=term-missing:skip-covered --tb=short`. Pass only the tests that exercise those modules when you know them.
3. Cover each missing line through behaviour (the public API), not by testing private details.
4. Delete unreachable code rather than testing it. Use `# pragma: no cover` only for a genuinely untestable line, with a reason.
5. Report the coverage per module. Never lower the global floor.
