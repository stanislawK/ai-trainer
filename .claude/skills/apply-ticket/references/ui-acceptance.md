# UI acceptance gate (`apply-ticket` step 11)

Read at step 11 of a UI ticket (the plan's `UI: yes`, or the diff touched templates, static files or a rendered route). A human tries the change before the PR opens (ADR-0001 invariant 10, ADR-0035 invariant 4). Never self-certify it. Step numbers below are those of `.claude/skills/apply-ticket/SKILL.md`.

- **Stack.** One `make start` serves one worktree at a time on :8000 (ADR-0035). The agent runs it.
  1. Run `make stack-owner`. If it prints `other <path>`, ask with `AskUserQuestion` (Replace / Wait) before running `make stop`. That stack is another tab's acceptance gate.
  2. Run `make start` as a background task in this worktree. It serves this branch against `ai_trainer_wt<n>` and reloads code, templates and CSS live.
  3. Poll `make health` until it answers. Seed the dev user once per worktree database with `uv run python scripts/dev_session.py`.
  4. A new migration or dependency is picked up only at start, so restart the background task after one.
  5. After the gate passes, run `make stop`.

  Never run `make up` alongside it: they use the same ports.
- **Script.** In the gate message, write a numbered step-by-step click-through, one section per AC or behavior. Start it with "hard-reload first (⌘⇧R, or DevTools → Network → Disable cache)": the live CSS rebuild can leave the browser on a stale `app.css`. Each section gives:
  - the **account**: which one and how to get it into the needed state (an admin email from `ADMIN_EMAILS`, a second Google account left `pending`, or the seeded `scripts/dev_session.py` user, seeded once per worktree database);
  - the **start URL**, as a full `http://localhost:8000/…` link;
  - **each action** spelled out ("click *Continue with Google*", "type `…` in the composer and press Enter");
  - the **expected result** after each step, with the viewport (390×844 phone or desktop) and theme where layout matters.

  At least one section exercises an edge or error case from the AC.
- **Screenshots.** When the ticket saved any:
  - list every file as a clickable link under `.acceptance/<n>/`, paired mock | app per viewport and theme;
  - give `open .acceptance/<n>` to browse the folder;
  - include the probe table.
- **Ask.** Make one `AskUserQuestion` call with:
  - the click-through question: Pass / Fail / Blocked;
  - when screenshots exist, "Screenshots match the mock": Approve / Request changes.
- **Loop.** On Fail, Blocked or Request changes, ask what went wrong if the answer doesn't say. Fix it in the tab when it's a few lines. For anything larger, spawn phase B again with the failure as its task (step 8). Then re-verify (step 10) and run this gate again with an updated script. Record every round.
- Keep `.acceptance/<n>/` after the gate, and never commit it.
