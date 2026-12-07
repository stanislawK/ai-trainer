---
name: implement-design
description: Turn a Claude Design mock into daisyUI/Jinja templates and prove parity with Playwright — harvest tokens and markup, implement, then compare mock and app side by side at mobile and desktop sizes in both themes.
---

# Implement design (ADR-0019)

Apply this to the screen name or design file path the user asked for.

> **Antigravity note:** The remote `claude-design` MCP endpoint (`https://api.anthropic.com/v1/design/mcp`) relies on Claude Code's own session auth and cannot be authenticated from Antigravity. When harvesting tokens/markup or rendering a remote Claude Design preview from Antigravity, ask the user for an exported local copy of the mock/CSS files (or run the Claude Design read steps in Claude Code), then run the implementation and Playwright parity steps here.

Runs inside a web ticket (`/apply-ticket`), between tests-first and the acceptance gate. It reads Claude Design and never writes to it. Visual changes to a design are the owner's job in the Claude Design editor, or a separate design session.

1. **Locate.** Find the screen in `docs/design/README.md`: its project, its file and its target template. If the ticket names no design file, or no mock file is accessible, stop and ask. Don't design in code.
2. **Harvest the tokens.**
   - Read the design system's `theme.css` (decode `&amp; &lt; &gt;` if entity-escaped).
   - Also read the screen file. Any `<style id="__om-edit-overrides">` rule there is an owner tweak. When it changes a token value, it belongs in the theme; when it changes one element, it belongs in that element's utilities. List every override in the plan and never drop one silently.
   - Map each `[data-theme="trainer-*"]` block to an `@plugin "daisyui/theme" { name; default; prefersdark; color-scheme; --color-* … }` block in `src/ai_trainer/web/static/css/theme.css`, keeping the variable names unchanged. Map the glass classes to `@utility` blocks in `static/css/glass.css`.
   - **Liquid Glass v4** (ADR-0019, 2026-10-24). If the mock loads `glass-v2.css`, read the design system's `glass-v2.css` and `LIQUID-GLASS-V3.md` too, and harvest only the v4 set the mock uses (`mat-content`, `lbl-1/2/3`, `lg`, `lg-tinted`, `lg-clear`, `lg-quiet`, `lg-chip`) as `@utility` blocks, with their `::before` / `::after`, `:hover` / `:active` and reduced-transparency, more-contrast and reduced-motion rules. The proposal-only classes (`fill-chip`, `btn-gem*`, `btn-plain*`, `chip-recess`, `ld-*`) are never harvested.
   - If the mock gives a **new** element a v1 control (`btn-primary` / `btn-ghost` on a card, a `glass-regular` content card) or puts glass on glass (`lg` on a `glass-*` surface or inside another `lg`), stop and ask: the mock needs a v4 pass in Claude Design first.
   - Diff the result against the repo's current files. Token changes that the ticket didn't ask for go into the plan, not in silently.
3. **Harvest the markup.**
   - Copy the frame's daisyUI markup into its target: `layouts/`, `pages/<feature>/`, `partials/<feature>/`, or a macro in `components/`.
   - Replace sample data with context variables and move every user-facing string into the template (G5).
   - Add the htmx 4 attributes (`.agents/rules/web.md`).
   - Drop editor-only attributes: `data-dc-*`, `data-screen-label`, `data-comment-anchor`, `{{ }}` DC holes, `sc-for` and `sc-if`. Keep the classes.
   - Replace inline SVGs with the `icon()` macro.
4. **Build.** Check `make -C <worktree> stack-owner` (omit `-C` if already rooted in the worktree). If it prints `other <path>`, ask with `ask_question` (Replace / Wait) before running `make -C <worktree> stop`. If `none`, start `make -C <worktree> start` as a background daemon task (`IsDaemon: true`), wait until `make -C <worktree> health` answers, and seed a session for gated pages with `uv --directory <worktree> run python scripts/dev_session.py` (ADR-0035). It recompiles CSS and reloads templates live, so there is no `make css` or rebuild step.
5. **Parity check with Playwright MCP.** Keep Playwright MCP (not the built-in `browser` subagent) for design parity: it gives exact deterministic viewports, clean cookie injection (`context.addCookies`), structured JS probes, and direct PNG writes to `.acceptance/<issue#>/parity/` (ad-hoc UI behavior checks in `/apply-ticket` use the `browser` subagent). For each viewport (390×844, then 1440×900) and each theme (`trainer-dark`, `trainer-light`):
   - **Mock.** Navigate Playwright (`browser_navigate`) to the local exported mock preview (never paste any temporary Claude Design `serve_url` into chat, commits, or files), then:
     - `browser_resize`
     - set the theme with `browser_evaluate` (`document.documentElement.dataset.theme = '…'`)
     - `browser_take_screenshot` with an explicit absolute `filename` under the repo's gitignored `.acceptance/<issue#>/parity/` (e.g. `.acceptance/<n>/parity/<screen>-mock-<viewport>-<theme>.png`) — not the tool's default ephemeral output path, so the file survives for the human to open at the acceptance gate.
   - **App.** Add the session cookie with `browser_run_code_unsafe` (`context.addCookies`), then navigate to `http://localhost:8000/<route>`, set the theme the same way, and take a screenshot the same way (`.acceptance/<n>/parity/<screen>-app-<viewport>-<theme>.png`).
   - **Probe.** Run `browser_evaluate` on both pages and compare:
     - `getComputedStyle` of the key surfaces: background, `backdrop-filter`, border radius, font family and size
     - `document.documentElement.scrollWidth <= innerWidth` (no horizontal overflow)
     - that interactive targets are at least 44 px tall.
   - **Gate.** Check `browser_console_messages` and `browser_network_requests`: no errors, no 404s, and no request leaves localhost.
   - The screenshots are the ground truth for the human; the probes are yours. Fix what the probes show differs and repeat. Don't `read_file` the full-size PNGs into context. When the probes can't explain a difference, downscale only that mock | app pair (`sips -Z 800 <png> --out <scratchpad>/<name>.png`) and read those two. After three rounds that don't converge on the same element, measure the element and its parent, state the root cause in one sentence, and make one decisive edit.
6. **Hand off to the acceptance gate (parity).** This check is never self-certified (ADR-0019). Once every viewport/theme combination looks right, don't ask on your own. `/apply-ticket`'s acceptance gate copies the PNGs into the conversation's artifact directory to show them in a Carousel artifact (paired mock `<!-- slide -->` app per viewport and theme, with the probe table right below, without reading full-size PNGs into context) alongside clickable links to `.acceptance/<n>/parity/`, and asks "Screenshots match the mock" (Approve / Request changes) alongside the click-through. Parity isn't settled until that answer is Approve; on Request changes, fix the difference, re-shoot, and run the gate again. Never delete the screenshots; they stay in `.acceptance/<n>/parity/` for the human to revisit.
7. **Evidence.** For the draft PR's body, reference the same screenshots (mock | app) per viewport and theme, the probe table, and any intended differences with their reasons (e.g. real data is longer than the sample), plus a note that the parity question passed at the acceptance gate. Don't commit the screenshots.
8. **Behavior specs.** `tests/e2e/` is expensive and reserved for critical flows (ADR-0013) — only add or extend a pytest-playwright spec here when this screen's flow is one of those; otherwise the parity check above is the verification, and no new spec is needed.
9. **Map.** Fill in the screen's row in `docs/design/README.md` (file, template, ticket) in the same change.

## Anti-patterns

- Hand-writing custom CSS instead of harvesting theme tokens.
- Building a new element with v1 controls (`btn-primary`, `btn-ghost`, `glass-regular` cards), or nesting glass in glass, instead of v4 (`mat-content` for content, lists and sheets included, with `lg-*` controls on it).
- Restyling an existing v1 element on the side of an unrelated ticket.
- Inventing a design where no mock exists.
- Writing to the Claude Design project from this skill.
- Pasting a `serve_url` anywhere.
- Committing pixel snapshots.
- Loading a CDN, a web font or a remote icon in the app.
- Declaring parity before the human approves it at the acceptance gate, or deleting the screenshots before the human has looked at them.
- Reading every parity PNG into context to check it yourself; the human looks at them at the gate.
- Adding a `tests/e2e/` spec for a screen whose flow isn't critical — the parity check already covers it.
