# UI acceptance gate (`apply-ticket` step 12)

Read at step 12 of a UI ticket, once `/code-review` and its fixes are done. A UI ticket is one with the plan's `UI: yes`, or whose diff touched templates, static files or a rendered route. A human tries the change before the PR opens (ADR-0001 invariant 10, ADR-0035 invariant 4). Never self-certify it. Step numbers below are those of `.claude/skills/apply-ticket/SKILL.md`.

- **Stack.** One `make start` serves one worktree at a time on :8000 (ADR-0035). The agent runs it.
  1. Run `make stack-owner`. If it prints `other <path>`, ask with `AskUserQuestion` (Replace / Wait) before running `make stop`. That stack is another tab's acceptance gate.
  2. Run `make start` as a background task in this worktree. It serves this branch against `ai_trainer_wt<n>` and reloads code, templates and CSS live.
  3. Poll `make health` until it answers. Seed a scenario account with `make seed s="<scenario>"` (or `uv run python -m scripts.seed <scenario> --cookie <path|->` when an agent needs the cookie; `scripts/dev_session.py` stays for the default dev user).
  4. A new migration or dependency is picked up only at start, so restart the background task after one.
  5. After the gate passes, run `make stop`.

  Never run `make up` alongside it: they use the same ports.
- **Script.** In the gate message, write a numbered step-by-step click-through, one section per AC or behavior. Start it with "hard-reload first (⌘⇧R, or DevTools → Network → Disable cache)": the live CSS rebuild can leave the browser on a stale `app.css`. Each section gives:
  - the **account**: which one and how to get it into the needed state (for a human click-through, `make seed s="gym" open=1`; for an agent browser, `uv run python -m scripts.seed <scenario> --cookie <path|->`; an admin email from `ADMIN_EMAILS`, a second Google account left `pending`, or the default dev user from `scripts/dev_session.py`);
  - the **start URL**, as a full `http://localhost:8000/…` link;
  - **each action** spelled out ("click *Continue with Google*", "type `…` in the composer and press Enter");
  - the **expected result** after each step, with the viewport (390×844 phone or desktop) and theme where layout matters.

  At least one section exercises an edge or error case from the AC.
- **Screenshots.** When the ticket saved any:
  - list every file as a clickable link under `.acceptance/<n>/`, paired mock | app per viewport and theme;
  - include the probe table.
- **Show it.** Do both yourself before asking, without being asked, in every round of the gate. The owner should never have to run a command or find a file to see the change; the commands in the script are there to repeat a step or switch accounts.
  - **Signed-in app.** Run `make seed s="<scenario>" open=1` as a background task, for the first account of the script. It rebuilds that user, opens a headed signed-in window and runs until the window is closed. Then apply any state the seed can't make (such as a faked external connection), check that it took, and tell the owner to reload. When the owner needs another account, or the window was closed, run it again. If no scenario can reach the account (`pending`, the default dev user), say so in the gate message with the steps to get there. Stop the task once the gate passes.
  - **Screenshots**, when the ticket saved any. Write one page with every comparison image, each under its file name, then open it in the owner's browser:
    1. `python3 -c 'from pathlib import Path; d = Path(".acceptance/<n>/parity"); (d / "index.html").write_text("<meta charset=utf-8>" + "".join(f"<h3>{p.name}</h3><img src=\"{p.name}\" style=\"max-width:100%\">" for p in sorted(d.glob("*-compare-*.png"))))'`
    2. `open <absolute worktree path>/.acceptance/<n>/parity/index.html`
- **Ask.** Make one `AskUserQuestion` call with:
  - the click-through question: Pass / Fail / Blocked;
  - when screenshots exist, "Screenshots match the mock": Approve / Request changes.
- **Loop.** On Fail, Blocked or Request changes, ask what went wrong if the answer doesn't say. Fix it in the tab when it's a few lines. For anything larger, spawn phase B again with the failure as its task (step 8). Then:
  1. commit the fix;
  2. re-verify every AC the fix can affect with fresh evidence: its tests, and the real run if its paths changed (step 10);
  3. run this gate again with an updated script.

  Don't repeat `ac-skeptic` or `/code-review` in a failed round; the check after Pass covers the code. Record every round.
- **After Pass.** If code changed since `reviewed=` in `state.md` (`git diff --name-only <reviewed>..HEAD`) and there is no `re-reviewed=` line yet, run `/code-review medium` once more, on the changed paths only. Never pass `--comment`.
  - Fix what holds, commit each fix, and append `re-reviewed=<commit>` (the current `HEAD`) to `state.md`.
  - A fix from that review returns to this gate, through the same three steps as a failed round.
  - This happens once per ticket. Code changed after it is named in the PR as not re-reviewed: append `not-re-reviewed=<paths>` to `state.md`.
- Keep `.acceptance/<n>/` after the gate, and never commit it.
