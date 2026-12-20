---
name: design-screen
description: Design a new screen, component, or visual state in Codex or Antigravity — ground in Liquid Glass v4, author 2–3 distinct options in docs/design/mocks/, self-audit with design-critic and Playwright MCP, gate on the human's option pick and final approval via Design Studio, then record in docs/design/README.md.
---

# Design screen (ADR-0019)

Design a new screen, component, or visual state locally in Codex or Antigravity without touching Claude Design. Load only the matching provider actions for the current session, following the [shared provider routing](../README.md#execution-gates). Produces committed, zero-CDN HTML mocks under `docs/design/mocks/` verified live in Local Design Studio (`make design-studio`, `http://127.0.0.1:8010`).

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
   - **Antigravity only:** Invoke the read-only `design-critic` subagent (`invoke_subagent`, `TypeName: "design-critic"`, `Role: "Design Critic"`, `Model: "flash"`) with the path `docs/design/mocks/<slug>-options.html` and mode `options`.
   - **Antigravity only:** Start `make design-studio` as a background daemon (`run_command`, `IsDaemon: true`) and wait until `http://127.0.0.1:8010/health` returns OK.
   - **Codex only:** Check Playwright availability and live role inventory before review. Resolve `.codex/agents/design-critic.toml` from the current checkout and invoke the native `design-critic` role via `collaboration.spawn_agent` with the absolute checkout and mock paths and mode `options`. During rollout, verify actual role discovery in a clean checkout and a linked worktree. A TOML file alone is insufficient: if the role is absent, restart the affected session and verify again before review. Do not substitute self-review.
   - **Codex only:** Use a free independent port with `make design-studio port=<port>` in the mock's checkout. Verify the loopback `/health` endpoint and the server's reported checkout root before opening the mock. Ensure the Studio CSS build directory is isolated: `.designs/_build` must resolve to private storage for this review. A linked `.designs` can share build output with other worktrees, so use a disposable checkout with its own real `.designs` if necessary, preserving the existing archive link and copying only the needed local build cache. Record the owned server process and port. Mock-only review needs no application login or app stack.
   - **Codex only:** After startup and after every mock edit, including revised options, run `make design-studio-css` in the serving checkout before any browser capture. Studio compiles at startup and can continue serving a fallback stylesheet if that build fails. Require a successful fresh compilation and verify the actual `/studio.css` response matches the newly compiled `.designs/_build/studio.css` (reload or bypass the browser cache). If compilation fails, the response is stale, or Studio uses the fallback stylesheet, stop and fix the build before probing or presenting evidence. Record the successful build and stylesheet check with the probe results.
   - Run Playwright MCP probes against `/mocks/<slug>-options.html` on the provider’s verified Studio port at `390×844` and `1440×900` in both `trainer-dark` and `trainer-light`:
     - wait for every visible `<studio-icon>` SVG to load;
     - assert zero horizontal overflow (`document.documentElement.scrollWidth <= window.innerWidth` for the screen, with Codex embedded-artboard checks below);
     - assert interactive tap targets are ≥ 44 px;
     - check `browser_console_messages` and `browser_network_requests`: zero console errors, zero 4xx/5xx responses, and zero requests leaving `127.0.0.1`;
     - save option screenshots (`browser_take_screenshot` with explicit absolute `filename`) under `.acceptance/design-<slug>/`.
   - **Codex only:** Select each option individually and exercise all visible interactive states, taking a legible capture of each option in each viewport/theme combination. Wait for readiness and theme application, verify actual SVG geometry and visibility (including missing icon placeholders and SVGs mounted in each `studio-icon` open shadow root), and inspect computed styles for Liquid Glass materials, labels, position, primary control color, press motion and touch hit areas. For compact controls, measure the effective hit-area child and verify it receives clicks. Check console and network from navigation through interaction, including failed fetches and blocked external attempts. Confirm actual page and frame geometry and the active theme. For a gallery with embedded artboards, measure each named artboard at its declared viewport and distinguish gallery chrome from screen overflow; any overflow inside the represented screen fails. Keep the gallery responsive or open the artboard in a viewport-sized frame for review. Retain screenshots with option/state, viewport and theme in filenames. Record the local probe results. Missing icons, external requests, any failed probe or absence of a critic PASS block the gate. Fix the issue and rerun the affected checks and critic on the current mock before showing it.
   - Fix every `design-critic` `FAIL` and every Playwright probe failure, then re-audit before proceeding.

4. **HUMAN GATE (Options — hard stop).**
   - **Antigravity only:** Open `http://127.0.0.1:8010/mocks/<slug>-options.html` in Antigravity's built-in `browser` subagent (`invoke_subagent`, `TypeName: "browser"`, `Role: "Design Options Preview"`) so the user can inspect and interact with the options live (theme switch, hover/press states, disclosures).
   - **Antigravity only:** Copy the option PNGs from `.acceptance/design-<slug>/` into the conversation's artifact directory (`<appDataDir>/brain/<conversation-id>/`) and create a user-facing **Design Options Artifact** (`write_file` with `ArtifactMetadata: {UserFacing: true, RequestFeedback: true, Summary: ...}`) containing:
     - a Markdown **Carousel** of the option screenshots (do not `read_file` full-size PNGs into context);
     - a crisp **trade-offs table** comparing each option (layout/interaction, strengths, trade-offs, edge-case fit) and the Playwright probe summary.
   - **Antigravity only:** Call `ask_question` with the option IDs (`Option A`, `Option B`, `Option C`, `Combine or tweak`).
   - **Codex only:** Present all current options together as inline images in the conversation with stable IDs, one meaningful difference per option, and the compact probe summary. Open a visible browser at the populated options page on the owned Studio port. Verify the owner can interact in the same browser session (including theme, hover/press and disclosures) and keep that tab and owned server available throughout active review. Offer each option ID and `Combine or tweak` using the native user question mechanism. Wait for explicit option selection; a link or file path alone, headless capture, or silence is insufficient.
   - **Hard stop:** Never draft the final mock before the owner picks. On `Combine or tweak`, update `docs/design/mocks/<slug>-options.html`, re-run step 3, and re-gate. Codex closes the owned tab and stops only the owned Studio process during option rework or cancellation, then reacquires an independent port before re-gating.

5. **Finalize mock.**
   - Author `docs/design/mocks/<slug>.html` implementing the owner's chosen option plus all required visual states: default, empty, loading (skeleton matching real layout), error, edge cases (long text, zero/many items, missing media), and interactive disclosures, at `390×844` and `1440×900` in both `trainer-dark` and `trainer-light`.
   - **Antigravity only:** Re-run `design-critic` (`TypeName: "design-critic"`, `Role: "Design Critic"`, `Model: "flash"`, mode `final`) on `docs/design/mocks/<slug>.html`.
   - **Codex only:** After writing the initial final mock and after every revision, recompile Studio CSS and verify the served stylesheet as in step 3 before capturing anything. Invoke the same discovered read-only `design-critic` role with the absolute checkout and mock paths and mode `final`. Apply the step 3 probes independently to every required final state and interactive disclosure in both viewports and themes. Capture each state under `.acceptance/design-<slug>/`, including the populated default, and require critic PASS and every probe to pass before proceeding.
   - Re-run the Playwright MCP probes and capture final screenshots to `.acceptance/design-<slug>/`. Fix any critic `FAIL` or probe failure before showing the human.

6. **HUMAN GATE (Final approval).**
   - **Antigravity only:** Open `http://127.0.0.1:8010/mocks/<slug>.html` via the `browser` subagent so the user can interact with the finalized mock live.
   - **Antigravity only:** Copy the final PNGs into the conversation's artifact directory and present a user-facing **Final Design Artifact** (`RequestFeedback: true`) with a Carousel of the final frames and the probe results.
   - **Antigravity only:** Call `ask_question` with `Approve` / `Request changes`.
   - **Codex only:** Present current legible inline captures of the final and required states, labelled by state, with the probe results. Open a visible browser at the final page with representative sample content and verify the owner can interact in that session. Ask for `Approve` / `Request changes` and wait for separate explicit approval of the final mock. Keep the owned server and tab available during this review. On rework or cancellation close the owned preview and stop only the owned Studio process. After a changes request restart on a verified free port, refresh evidence and repeat the final gate.
   - On `Request changes`, update `docs/design/mocks/<slug>.html`, re-run step 5, and run this gate again.

7. **Record & Ship.**
   - Keep `docs/design/mocks/<slug>-options.html` committed as design history alongside `docs/design/mocks/<slug>.html`.
   - Update `docs/design/README.md` with the local mock path(s), chosen option ID, approval date, covered states, target templates, and any owner-approved deviations.
   - **Antigravity only:** Stop the `make design-studio` daemon task via `manage_task` (`Action: "kill"`).
   - **Codex only:** On approval, close the owned preview and stop only the owned Studio process. Verify resource release. Never stop another session’s server. If using a disposable checkout, retain the approved mocks and evidence in the owning worktree before releasing it.
   - Never commit `.acceptance/design-<slug>/` (gitignored).

## Anti-patterns

- Skipping the 2–3 distinct options step or drafting only minor spacing tweaks.
- Proceeding past either human gate without an explicit owner answer through the current provider’s human gate.
- Designing in template code instead of mocking under `docs/design/mocks/` first.
- Loading external CDNs, remote icons, or web fonts in `docs/design/mocks/`.
- Writing custom CSS outside `theme.css` and `glass.css`.
- Putting glass on glass, adding v1 controls on new elements, omitting positioning on `.lgs`, or placing daisyUI `tooltip` on `.lg`.
- Committing `.acceptance/` PNG screenshots.
