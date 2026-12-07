---
name: design-screen
description: Design a new screen, component, or visual state in Antigravity — ground in Liquid Glass v4, author 2–3 distinct options in docs/design/mocks/, self-audit with design-critic and Playwright MCP, gate on the human's option pick and final approval via Design Studio, then record in docs/design/README.md.
---

# Design screen (ADR-0019)

Design a new screen, component, or visual state locally in Antigravity without touching Claude Design. Produces committed, zero-CDN HTML mocks under `docs/design/mocks/` verified live in Local Design Studio (`make design-studio`, `http://127.0.0.1:8010`).

1. **Ground.**
   - Read `docs/adr/0019-visual-design-system.md`, `docs/design/README.md`, `docs/design/claude-design-prompt.md`, `src/ai_trainer/web/static/css/glass.css`, and (if present) `.designs/claude-archive/design-system/LIQUID-GLASS-V3.md`.
   - Read the PRD requirement IDs and ticket scope for the screen so every state, constraint, and piece of copy matches real athlete workflows (metric units and European grades first, PRD G15).

2. **Draft 2–3 distinct options (mandatory).**
   - Author `docs/design/mocks/<slug>-options.html` using `/studio.css` (compiled Tailwind 4 + daisyUI 5 + `theme.css` + `glass.css`), `/mocks/studio-shell.js`, and `/static/icons/lucide/` via `<studio-icon name="…">` — **zero runtime CDN, zero web fonts, zero custom CSS beyond `theme.css`/`glass.css`**.
   - Include at least **2–3 genuinely distinct layout or interaction options** (different visual hierarchy, grouping, or interaction model — not trivial spacing tweaks), each with a stable ID (`A`, `B`, `C` or `1a`, `1b`, `1c`).
   - Render every option at both viewports (**`390×844` phone first**, then **`1440×900` desktop**) and in both themes (**`trainer-dark`**, **`trainer-light`**).
   - Use realistic athlete sample copy (no lorem ipsum or placeholder gibberish).
   - Follow Liquid Glass v4 invariants strictly:
     - Content cards, lists, and sheets use `mat-content` with `lbl-1` / `lbl-2` / `lbl-3`; floating chrome and navigation use `glass-*` / `lgs` / `lgs-thick` (always with explicit `relative`, `absolute`, `fixed`, or `sticky`).
     - Controls are `lg` + `lg-tinted` (one primary per group, never `primary-content`), `lg-clear`, `lg-quiet`, `lg-ghost`, `lg-danger`, or `lg-chip`; press scales up, never down.
     - Never glass on glass (`lg` never inside `glass-*` / `lgs` or another `lg`); never v1 controls (`btn-primary`, `btn-ghost`, `glass-regular` content cards); never daisyUI `tooltip` on `.lg`.
     - One accent color only; sports distinguished by Lucide icon and label, never color; tap targets ≥ 44 px (32 px chips / 28 px buttons carry an invisible ≥ 44 px hit-area child).

3. **Self-audit before showing the human.**
   - Invoke the read-only `design-critic` subagent (`invoke_subagent`, `TypeName: "design-critic"`, `Role: "Design Critic"`, `Model: "flash"`) with the path `docs/design/mocks/<slug>-options.html` and mode `options`.
   - Start `make design-studio` as a background daemon (`run_command`, `IsDaemon: true`) and wait until `http://127.0.0.1:8010/health` returns OK.
   - Run Playwright MCP probes against `http://127.0.0.1:8010/mocks/<slug>-options.html` at `390×844` and `1440×900` in both `trainer-dark` and `trainer-light`:
     - wait for every visible `<studio-icon>` SVG to load;
     - assert zero horizontal overflow (`document.documentElement.scrollWidth <= window.innerWidth`);
     - assert interactive tap targets are ≥ 44 px;
     - check `browser_console_messages` and `browser_network_requests`: zero console errors, zero 4xx/5xx responses, and zero requests leaving `127.0.0.1`;
     - save option screenshots (`browser_take_screenshot` with explicit absolute `filename`) under `.acceptance/design-<slug>/`.
   - Fix every `design-critic` `FAIL` and every Playwright probe failure, then re-audit before proceeding.

4. **HUMAN GATE (Options — hard stop).**
   - Open `http://127.0.0.1:8010/mocks/<slug>-options.html` in Antigravity's built-in `browser` subagent (`invoke_subagent`, `TypeName: "browser"`, `Role: "Design Options Preview"`) so the user can inspect and interact with the options live (theme switch, hover/press states, disclosures).
   - Copy the option PNGs from `.acceptance/design-<slug>/` into the conversation's artifact directory (`<appDataDir>/brain/<conversation-id>/`) and create a user-facing **Design Options Artifact** (`write_file` with `ArtifactMetadata: {UserFacing: true, RequestFeedback: true, Summary: ...}`) containing:
     - a Markdown **Carousel** of the option screenshots (do not `read_file` full-size PNGs into context);
     - a crisp **trade-offs table** comparing each option (layout/interaction, strengths, trade-offs, edge-case fit) and the Playwright probe summary.
   - Call `ask_question` with the option IDs (`Option A`, `Option B`, `Option C`, `Combine or tweak`).
   - **Hard stop:** Never draft the final mock before the owner picks. On `Combine or tweak`, update `docs/design/mocks/<slug>-options.html`, re-run step 3, and re-gate.

5. **Finalize mock.**
   - Author `docs/design/mocks/<slug>.html` implementing the owner's chosen option plus all required visual states: default, empty, loading (skeleton matching real layout), error, edge cases (long text, zero/many items, missing media), and interactive disclosures, at `390×844` and `1440×900` in both `trainer-dark` and `trainer-light`.
   - Re-run `design-critic` (`TypeName: "design-critic"`, `Role: "Design Critic"`, `Model: "flash"`, mode `final`) on `docs/design/mocks/<slug>.html`.
   - Re-run the Playwright MCP probes and capture final screenshots to `.acceptance/design-<slug>/`. Fix any critic `FAIL` or probe failure before showing the human.

6. **HUMAN GATE (Final approval).**
   - Open `http://127.0.0.1:8010/mocks/<slug>.html` via the `browser` subagent so the user can interact with the finalized mock live.
   - Copy the final PNGs into the conversation's artifact directory and present a user-facing **Final Design Artifact** (`RequestFeedback: true`) with a Carousel of the final frames and the probe results.
   - Call `ask_question` with `Approve` / `Request changes`.
   - On `Request changes`, update `docs/design/mocks/<slug>.html`, re-run step 5, and run this gate again.

7. **Record & Ship.**
   - Keep `docs/design/mocks/<slug>-options.html` committed as design history alongside `docs/design/mocks/<slug>.html`.
   - Update `docs/design/README.md` with the local mock path(s), chosen option ID, approval date, covered states, target templates, and any owner-approved deviations.
   - Stop the `make design-studio` daemon task via `manage_task` (`Action: "kill"`).
   - Never commit `.acceptance/design-<slug>/` (gitignored).

## Anti-patterns

- Skipping the 2–3 distinct options step or drafting only minor spacing tweaks.
- Proceeding past either human gate without an explicit owner answer via `ask_question`.
- Designing in template code instead of mocking under `docs/design/mocks/` first.
- Loading external CDNs, remote icons, or web fonts in `docs/design/mocks/`.
- Writing custom CSS outside `theme.css` and `glass.css`.
- Putting glass on glass, adding v1 controls on new elements, omitting positioning on `.lgs`, or placing daisyUI `tooltip` on `.lg`.
- Committing `.acceptance/` PNG screenshots.
