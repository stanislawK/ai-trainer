---
trigger: glob
globs: "**/AGENTS.md, **/.agents/**"
---

# Antigravity workspace configuration rules and gotchas

These rules load automatically whenever editing `AGENTS.md` or anything under `.agents/`. They capture platform-specific differences between Antigravity and Claude Code discovered while setting up this workspace.

- **Coexistence with Claude Code:** `CLAUDE.md`, `.claude/`, and `.mcp.json` remain active for Claude Code. Never modify or delete them when editing Antigravity configs unless the user explicitly asks. When an ADR changes stack or workflow, update both `.agents/` and `.claude/` (see [docs.md](docs.md)).
- **`AGENTS.md` and rule 24 KB limit:** Antigravity caps each rule file at **24,000 bytes** and truncates beyond that on line boundaries. `AGENTS.md` is close to that cap (~23.5 KB); check `wc -c AGENTS.md` after every edit. If it approaches 24,000 bytes, shorten superseded PRD history in `Status` (linking `docs/prd/README.md`) rather than letting Antigravity silently truncate the bottom.
- **Rule frontmatter (never Claude's `paths:` list):**
  - Path-scoped rules use `trigger: glob` with a **single comma-separated `globs:` string** where every workspace-relative path is prefixed with `**/` (e.g., `globs: "**/src/**/*.py, **/tests/**/*.py"`). Expand braces (`*.{ts,tsx}` → `*.ts, *.tsx`).
  - Content/topic-scoped rules (like [context7.md](context7.md) and [openrouter-mcp.md](openrouter-mcp.md)) use `trigger: model_decision` with a `description:` field.
  - Index/reference markdown files inside `.agents/rules/` (such as `README.md`) must set `trigger: manual` so they are not injected as always-on rules.
- **Skill frontmatter & tool names (`.agents/skills/<name>/SKILL.md`):**
  - Required YAML frontmatter: `name` (must match the folder name exactly) and a non-empty `description`.
  - Do not leave Claude placeholders (`$ARGUMENTS`, `$1`) or Claude-only tool names (`AskUserQuestion`, `EnterWorktree`, `ExitWorktree`, `Read`, `Write`, `WebSearch`). Use Antigravity native tools (`ask_question`, `read_file`, `write_file`, `edit_file`, `run_command`, `search_web`, `invoke_subagent`).
  - For side-effecting skills (`/apply-ticket`, `/create-tickets`, `/tune-prompt`), state explicitly in `description` that they only run when the user invokes them directly.
- **Workspace subagents:** Place project subagents in `.agents/plugins/ai-trainer-agents/agents/<name>.md` with `name`, `description`, `subagent: true`, `mainAgent: false`, and an explicit `tools: [...]` list (omitting `tools` falls back to a minimal default).
- **`PreToolUse` hook contract (`.agents/hooks.json` & `.agents/hooks/guard_release.py`):**
  - Antigravity runs hook commands with CWD set to the directory containing `hooks.json` (`.agents/`) and reloads `.agents/hooks.json` live on the next turn.
  - Unlike Claude Code (which passes silently on empty stdout), Antigravity's `PreToolUse` **requires an explicit `"decision"`** (`"allow"`, `"deny"`, `"ask"`, or `"force_ask"`) in stdout JSON. Returning `{}` or printing nothing causes Antigravity to **deny every matched tool call**.
  - Keep all command-inspection logic in `.claude/hooks/guard_release.py` and delegate to `denial_reason()` from `.agents/hooks/guard_release.py` so the guard stays single-source-of-truth.
  - Because `"decision": "allow"` only approves from the hook's perspective while sandbox checks run separately, verify permission prompt behavior if ever editing `_allow()` or testing unsandboxed commands.
- **MCP servers, browser tooling & `claude-design`:**
  - MCP server names share **one global namespace** across `~/.gemini/config/` and workspace plugins. Do not duplicate servers (such as `playwright` or `openrouter`) in a workspace plugin while they are active in `~/.gemini/config/plugins/migrated-settings/mcp_config.json`.
  - Use Antigravity's built-in `browser` subagent (`invoke_subagent`, `TypeName: "browser"`) for ad-hoc web checks in `/apply-ticket` so DOM inspections stay out of the main context; keep Playwright MCP for `/implement-design`'s deterministic visual parity screenshots and computed-style probes (and `pytest-playwright` for `tests/e2e/`).
  - `claude-design` (`https://api.anthropic.com/v1/design/mcp`) relies on Claude Code's session/consent auth and cannot authenticate in Antigravity; keep it out of Antigravity MCP configs. In Antigravity, use the Local Design Studio (`make design-studio` on `http://127.0.0.1:8010`): archived Claude Design exports live in `.designs/claude-archive/` (gitignored, symlinked into worktrees by `scripts/worktree.py`), new Antigravity mocks live in `docs/design/mocks/` (authored with `/design-screen` and audited by `design-critic`), and `/implement-design` verifies parity via stitched side-by-side PNGs and `/compare/<n>`.
- **Worktrees without `EnterWorktree`:** Each `run_command` starts a fresh shell. When operating on a sibling worktree `<worktree>` from the main checkout, always pass explicit directory flags (`git -C <worktree>`, `make -C <worktree>`, `uv --directory <worktree> run ...`) instead of bare commands or `cd <worktree> && ...`.
