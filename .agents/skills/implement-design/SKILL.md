---
name: implement-design
description: Turn a Design Studio or Claude Design mock into daisyUI/Jinja templates and prove side-by-side parity with Playwright — harvest tokens and markup, implement, stitch Design | Implementation composites, and confirm with a human at mobile and desktop sizes in both themes.
---

# Implement design (ADR-0019)

Apply this to the screen name or mock file path the user asked for.

Runs inside a web ticket (`/apply-ticket`, steps 1–3 in Phase B and steps 4–6 in Phase C) or standalone. It reads local mocks through Local Design Studio (`make design-studio`, `http://127.0.0.1:8010`) and never modifies mocks in place — new designs or visual changes go through `/design-screen` first.

1. **Locate.** Find the screen in `docs/design/README.md` (and `.designs/INDEX.md` for archived Claude Design exports):
   - **New Antigravity mocks:** committed under `docs/design/mocks/<slug>.html`, served at `http://127.0.0.1:8010/mocks/<slug>.html`.
   - **Archived Claude Design mocks:** under `.designs/claude-archive/<project>/<file>.dc.html` (gitignored, symlinked into ticket worktrees by `scripts/worktree.py`), served at `http://127.0.0.1:8010/archive/<project>/<encoded-file>.dc.html`.
   - If the ticket names no design file, or an archived Screens `.dc.html` file is not yet exported, stop and ask (or run `/design-screen` for a new screen). Don't design in code.

2. **Harvest the tokens.**
   - **New `docs/design/mocks/` files** already render against the repo's live `/studio.css` (`theme.css` + `glass.css`), so token harvesting is normally a no-op unless the design ticket explicitly added a token.
   - **Archived `.dc.html` files:** read `.designs/claude-archive/design-system/theme.css` (decode `&amp; &lt; &gt;` if entity-escaped) and the screen `.dc.html` file. Any `<style id="__om-edit-overrides">` rule is an owner tweak: fold token changes into `theme.css` and one-off element tweaks into utilities, listing every override in the plan and never dropping one silently.
   - Map `[data-theme="trainer-*"]` blocks to `@plugin "daisyui/theme"` blocks in `src/ai_trainer/web/static/css/theme.css` (unchanged variable names), and glass classes to `@utility` blocks in `src/ai_trainer/web/static/css/glass.css`.
   - **Liquid Glass v4** (ADR-0019, 2026-10-24). If an archived mock loads `glass-v2.css`, read `.designs/claude-archive/design-system/glass-v2.css` and `LIQUID-GLASS-V3.md` too, and harvest only the v4 set the mock uses (`mat-content`, `lbl-1/2/3`, `lg`, `lg-tinted`, `lg-clear`, `lg-quiet`, `lg-chip`, `lgs*`, etc.) as `@utility` blocks, with their `::before` / `::after`, `:hover` / `:active`, reduced-transparency, more-contrast, and reduced-motion rules. Proposal-only classes (`fill-chip`, `btn-gem*`, `btn-plain*`, `chip-recess`, `ld-*`) are never harvested.
   - Verify Liquid Glass v4 invariants: no v1 controls (`btn-primary` / `btn-ghost` on a card, `glass-regular` content cards) on **new** elements, no glass on glass (`lg` never inside `glass-*`/`lgs` or another `lg`), explicit positioning (`relative`/`absolute`/`fixed`/`sticky`) on every `.lgs` / `.lgs-thick` surface, and no daisyUI `tooltip` on any `.lg` element (use native `title`). If the mock breaks these, stop and ask for a v4 pass via `/design-screen`.
   - Diff token changes against the repo's current files; any unexpected token change goes into the plan, never in silently.

3. **Harvest the markup.**
   - Copy the frame's daisyUI markup into its target: `layouts/`, `pages/<feature>/`, `partials/<feature>/`, or a macro in `components/`.
   - Replace sample data with context variables and keep every user-facing string in templates (G5).
   - Add htmx 4 attributes (`.agents/rules/web.md`).
   - Drop mock-only wrappers and attributes: `data-dc-*`, `data-screen-label`, `data-comment-anchor`, `{{ }}` DC holes, `sc-for`, `sc-if`, and Design Studio shell wrappers (`studio-shell`). Keep the classes.
   - Replace `<lucide-icon>` / `<studio-icon>` and inline SVGs with the `icon()` macro.

4. **Build & start servers.**
   - **Codex:** Use the [shared Codex live handoff](../apply-ticket/references/ui-acceptance.md#codex-live-handoff-ticket-and-standalone) from an isolated numbered worktree, including standalone implementations. Take the options for the route from its table: a mock needs `--mock`, `--changed`, a `--difference` with its reason for each intended difference, and `--frame` when the reference holds several frames. Keep the controller and its visible browser open. It reserves both services and captures the four stitched pairs with the first window's account. Follow step 5's readiness and style probes, then use the shared gate for step 6 before proceeding.
   - **Antigravity:** Follow the server setup below.
   - Check `make -C <worktree> stack-owner` (omit `-C` if already rooted in the worktree). If it prints `other <path>`, ask with `ask_question` (`Replace` / `Wait`) before running `make -C <worktree> stop`. If `none`, start `make -C <worktree> start` as a background daemon (`IsDaemon: true`), wait until `make -C <worktree> health` answers, and seed a session cookie for Playwright MCP with `uv --directory <worktree> run python -m scripts.seed <scenario> --cookie <path|->` (use `make -C <worktree> seed s="<scenario>" open=1` only for a human's own browser; `scripts/dev_session.py` stays for the default dev user, ADR-0035). It compiles CSS and reloads templates live.
   - Start `make -C <worktree> design-studio` (or `make design-studio` when rooted in the worktree) as a background daemon (`IsDaemon: true`) and wait until `http://127.0.0.1:8010/health` answers.

5. **Parity check with Playwright MCP.**
   For Codex, use the managed controller’s authenticated captures and current `evidence.json` for the four pairs. Run the same readiness, geometry, theme, icon, touch-target, console and network probes with Playwright MCP. Keep authentication in the managed browser and do not paste cookies into tool calls; use native browser inspection of the authenticated live state. For Antigravity, keep Playwright MCP (not the built-in `browser` subagent) for design parity: it gives exact deterministic viewports, clean cookie injection (`context.addCookies`), structured JS probes, and direct PNG writes to `.acceptance/<n>/parity/`. For each viewport (`390×844`, then `1440×900`) and each theme (`trainer-dark`, `trainer-light`):
   - **Mock readiness & capture.** Navigate Playwright (`browser_navigate`) to the Local Design Studio URL:
     - **Archived `.dc.html`** (`/archive/<project>/<percent-encoded-file>.dc.html`, e.g. `/archive/design-system/History%20v4.dc.html`):
       - Pass `?theme=dark` when capturing `trainer-dark` so `support.js` paints the dark canvas surround (`#2e2c26` instead of `#f0eee6`).
       - Wait until `#dc-root` is mounted (and `#root` for hybrid inline-JS files like `Gym Measures v2.dc.html` / `Machine Photos.dc.html`), Tailwind browser JIT styles are applied, and every visible `<lucide-icon>` has a populated `shadowRoot` `<svg>`.
       - Target the frame with `[data-screen-label]` first, falling back to `[data-theme].wallpaper`. (Archived `.dc.html` files load CDN React/Tailwind/daisyUI/Lucide for mock preview only.)
     - **Native `docs/design/mocks/` HTML** (`/mocks/<slug>.html`):
       - Wait until every visible `<studio-icon>` SVG has loaded from `/static/icons/lucide/`. Verify zero external network requests.
     - `browser_resize`, set the theme (`document.documentElement.dataset.theme = '…'`), and call `browser_take_screenshot` with an explicit absolute `filename` under the gitignored `.acceptance/<n>/parity/` (e.g. `.acceptance/<n>/parity/<screen>-mock-<viewport>-<theme>.png`).
   - **App capture.** Add the session cookie with `browser_run_code_unsafe` (`context.addCookies`), navigate to `http://localhost:8000/<route>`, set the theme the same way, and save `.acceptance/<n>/parity/<screen>-app-<viewport>-<theme>.png`.
   - **Probes.** Run `browser_evaluate` on both pages (optionally saving structured results to `.acceptance/<n>/parity/probes.json`) and compare:
     - `getComputedStyle` of key surfaces: background, `backdrop-filter`, border radius, font family, and size;
     - `document.documentElement.scrollWidth <= window.innerWidth` (no horizontal overflow);
     - interactive targets are at least 44 px tall.
   - **Network & console gate.** Check `browser_console_messages` and `browser_network_requests` on the app: zero errors, zero 404s, and zero requests leaving `localhost`/`127.0.0.1`.
   - Fix what the probes show differs and repeat. Don't `read_file` full-size PNGs into context; if probes cannot explain a difference, downscale only that mock/app pair (`sips -Z 800 <png> --out <scratchpad>/<name>.png`) and inspect those two. After three non-converging rounds on the same element, measure the element and its parent, state the root cause in one sentence, and make one decisive edit.
   - **Stitch side-by-side composites.** Run `uv --directory <worktree> run python -m scripts.design_studio stitch <worktree>/.acceptance/<n>/parity` (omit `--directory` if rooted in the worktree) to generate `<screen>-compare-<viewport>-<theme>.png` (**Design left | Implementation right**) from every matching `*-mock-*` and `*-app-*` pair.

6. **Side-by-side human verification gate.**
   Parity is never self-certified (ADR-0019).
   - **Codex:** For standalone work, finish steps 8 and 9 first: they edit tracked files, and any edit voids the approval. Complete the shared live handoff from step 4. Exercise each criterion, leave the authenticated browser at the populated first decision, embed current screenshots and show all four labeled **Design left / App right** pairs inline (390×844 and 1440×900 in both trainer themes). Lead with the changed area, state intended differences and offer the Studio curtain-slider link and direct app return link. Ask **Approve** or **Request changes**, wait with the visible browser open, and enter the controller approval command only after explicit approval. Record the revision-bound `approval.json` from the successful closed controller, including verified release. After a fix or resume, refresh evidence and repeat affected reviews before approval. Standalone approval must precede commit; for tickets, step 11 of `/apply-ticket` owns approval after the final commit and rebase and before publication. Continue at the commit gate rule below.
   - **Antigravity:** Use the artifact and questions below.
   - Copy the stitched side-by-side PNGs (`*-compare-<viewport>-<theme>.png`) into the conversation's artifact directory (`<appDataDir>/brain/<conversation-id>/`) and create a user-facing **Carousel Artifact** (`write_file` with `ArtifactMetadata: {UserFacing: true, RequestFeedback: true, Summary: ...}`) showing **Design (left) | Implementation (right)** per viewport × theme, with the computed-style probe table right below (never `read_file` full-size PNGs into context).
   - Offer the interactive comparison page at `http://127.0.0.1:8010/compare/<n>` (and open it via the `browser` subagent if curtain-slider review is helpful), alongside clickable links to `.acceptance/<n>/parity/`.
   - Ask `"Screenshots match the mock"` (`Approve` / `Request changes`) via `ask_question` (when inside `/apply-ticket`, this is folded into Step 11's acceptance gate alongside the click-through).
   - **Commit gate rule (owner-approved 2026-12-07):**
     - **Standalone `/implement-design`:** **Do not commit** until the human selects `Approve`.
     - **Inside `/apply-ticket`:** Phase B may make local worktree commits (steps 1–3), and Phase C requires `Approve` at this gate before the final commit, push, and draft PR. Codex commits and rebases first, because its approval is bound to that revision, and requires `Approve` before the push and draft PR.
   - On `Request changes`, fix the difference, re-shoot, re-stitch, and run this gate again. For Codex use the controller to release and reacquire the resources; for Antigravity, once approved, stop the `make design-studio` daemon via `manage_task`. Never delete `.acceptance/<n>/parity/`.

7. **Evidence.** In the draft PR body, reference the stitched side-by-side screenshots (`*-compare-*`) per viewport and theme, the probe table, any intended differences with reasons, and confirmation that the parity gate passed. Never commit screenshots.

8. **Behavior specs.** `tests/e2e/` is reserved for critical flows (ADR-0013) — only add or extend a pytest-playwright spec when this screen's flow is critical; otherwise the parity check above is the verification.

9. **Map.** Update the screen's row in `docs/design/README.md` (mock file, template, ticket, and any intended differences) in the same change.

## Anti-patterns

- Hand-writing custom CSS instead of harvesting theme tokens.
- Building a new element with v1 controls (`btn-primary`, `btn-ghost`, `glass-regular` cards), nesting glass in glass, omitting positioning on `.lgs`, or putting `tooltip` on `.lg`.
- Restyling an existing v1 element on the side of an unrelated ticket.
- Inventing a design where no mock exists (use `/design-screen` first).
- Editing a mock inside `/implement-design` or pasting any temporary `serve_url`.
- Committing standalone `/implement-design` changes before human `Approve`, or opening a UI ticket PR before the parity gate passes.
- Committing `.acceptance/` screenshots or loading a CDN/web font/remote icon in the app.
- Reading every full-size parity PNG into context to self-certify it.
- Adding a `tests/e2e/` spec for a non-critical screen.
