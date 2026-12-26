# UI human acceptance gate (`apply-ticket` step 11 reference)

Required for **UI tickets only** (plan says `UI: yes`, or diff touched `src/ai_trainer/web/templates/`, `src/ai_trainer/web/static/`, a rendered HTML route, or `/implement-design`). Never self-certify (ADR-0001 invariant 10, ADR-0035 invariant 4).

## Codex live handoff (ticket and standalone)

Use the managed review controller from the isolated, numbered worktree. It takes the shared FIFO reservation (including the Studio port for a mock), verifies the checkout/database, starts and owns the services, and opens an isolated, user-visible authenticated browser. Keep its interactive terminal running throughout the gate. Do not separately start or stop the shared app or Studio.

1. For a ticket, first establish the final revision as [step 11](../SKILL.md) says, or [review mode](review-mode.md) after the first push: approval covers one exact `HEAD` and working tree, and any later commit, rebase or edit voids it. Prepare repeatable synthetic records for the exact account, role, dates and relationships under review. Choose the first decision and an edge case, then start the controller with the options for the route:

   | Route | Options after `uv run python -m scripts.codex_review_browser` |
   |---|---|
   | History (populated, opens the bench press detail) | `--also empty` |
   | Any other signed-in route | `--route /settings --criterion view --criterion edge --expect 'Appearance'` |
   | The same with an empty account as the edge | add `--also empty --edge-expect '<text the empty account sees>'` |
   | A route that needs training data | `--route / --account seed:cycling --criterion view --expect '<ride title>'` |
   | Onboarding | `--route /onboarding/sport --criterion view --criterion edge` |
   | Pending or signed-out first decision | `--route /settings --account pending --criterion view` |
   | Any of these against a mock | add `--mock '<screen name in the design map>' --changed '<changed area>'` |

   - `--criterion <id>`: once per AC or behavior, including the edge. Required for every route except History.
   - `--expect` and `--edge-expect`: exact text that only this page shows, not a menu label. `--expect` is required unless the route is History or onboarding, or the account is `pending` or `signed-out`. `--edge-expect` is required with `--also empty` outside History.
   - `--also empty|pending|signed-out`: repeatable edge windows. The default is `empty` for History and `signed-out` elsewhere.
   - `--account history|fresh|empty|pending|signed-out|seed:<scenario>[,<scenario>]`: the first window's account. The default is `fresh` for onboarding and `history` elsewhere. The fresh account always starts at `/onboarding/sport`; walk to later cards from there. A seed account is the user `make seed` rebuilds from those scenarios (`make seed-list`), not `fresh` or `pending`. It needs `--criterion` and `--expect` on History too, which shows gym sessions and rides: review climbs in Chat (`/`). Opening the review, `ready` and `refresh` rebuild the user, so record IDs change: `--route` can't name one of its records. Start at a list page and open the record from there.
   - `--changed` is required with `--mock`. Repeat `--difference '<what differs>: <why>'` for each intended difference. Both are printed and stored in the approval.
   - `--frame '<selector>'` picks one frame of a reference that holds several, with the `{device}` (`phone`, `desktop`), `{device_short}` and `{theme}` (`dark`, `light`) substitutions. For History v4: `--mock 'History (F3, B4)' --frame '[data-screen-label="Session open · {device} · {theme}"]'`.

   Refused options are reported before anything starts and leave the current approval in place.
2. In the actual visible browser, exercise each applicable criterion and verify the intended records, account, route and results, including the edge. For explicit criterion IDs, use `capture <id>` in the controller terminal after each exercise to capture the resulting browser state (or `capture <id> <edge scenario>` for a companion window), then `ready` to restore the first decision and seal the evidence. Keep the populated first decision in front. The default History exercise captures the list, second detail, first decision and edge automatically. A failed command prints its reason, blocks approval and keeps the window open. If evidence, data or the session are missing, repair the handoff and repeat the exercises before asking. Use `refresh` to renew expired sessions, restore the seeded data, recapture screenshots and invalidate the prior round; for code changes requiring a rebuild enter `rebuild` and reacquire. Complete the applicable Playwright readiness, geometry, theme, icon, network and console probes before requesting approval.
3. Wait for `Evidence ready` and read the printed `evidence.json` from the current round under `.acceptance/<n>/live/`. Check the captured images and embed current, legible screenshots inline in the conversation with short labels. Give the direct return link reported by the controller and an action → expected result for each criterion, including the edge. For a mock, lead with the printed changed area, show the four **Design left / App right** comparisons (390×844 and 1440×900, trainer-dark and trainer-light), label the printed intended differences with their reasons and provide the live Studio curtain slider `http://127.0.0.1:8010/compare/<n>`. Check the comparison page is live and embed all four pairs; a link or image path alone is insufficient.
4. Ask the owner **Approve** or **Request changes** (native Codex human input). Keep the live browser open and the slot reserved while waiting. Enter `approve` in the controller only after explicit human approval of the current screenshots and interactive behavior. Missing or altered evidence and a changed revision block approval. On a change request, cancel, or rebuild, terminate the current review with the matching controller command and wait for verified release before applying further changes. After fixes or any resume, recheck the session and state, regenerate evidence and repeat affected reviews and probes. Record the owner's decision and link the current `approval.json` in `.acceptance/<n>/state.md`; approval is valid only for the revision and evidence in that file. An earlier approval does not cover a revision changed by fixes, commits or rebases. For standalone work, finish every edit, including specs and the design map, then bind approval to the reviewed working tree before creating its commit.
5. The controller writes `approval.json` only after closing its browser, stopping owned services and releasing the slot. Run `uv run python -m scripts.codex_review_browser --verify-approval <path-to-approval.json>` and verify successful controller exit before standalone commit or ticket publication. Keep the ignored evidence on disk. If release fails, resolve the ownership conflict before PR work.

## Antigravity live handoff

### Stack (one `make start` on :8000 at a time)

Pass `-C <worktree>` / `--directory <worktree>` when not rooted in the worktree. Never run `make up` alongside `make start`.

1. Run `make -C <worktree> stack-owner`. If it prints `other <path>`, ask with `ask_question` (Replace / Wait) before running `make -C <worktree> stop` (that stack is another session's gate).
2. Run `make -C <worktree> start` as a background daemon (`IsDaemon: true`). Serves this branch against `ai_trainer_wt<n>` with live code/template/CSS reload.
3. Check `make -C <worktree> health` until it responds. Seed a scenario account with `make -C <worktree> seed s="<scenario>"` (or `uv --directory <worktree> run python -m scripts.seed <scenario> --cookie <path|->` when an agent needs the cookie; `scripts/dev_session.py` stays for the default dev user).
4. Restart the daemon after any new migration or dependency.
5. If parity screenshots exist under `<worktree>/.acceptance/<n>/parity/`, also start `make -C <worktree> design-studio` (`IsDaemon: true`) and wait for `http://127.0.0.1:8010/health` so `http://127.0.0.1:8010/compare/<n>` is live.
6. After the gate passes, run `make -C <worktree> stop` and kill the stack, Studio, and seed daemon tasks via `manage_task`.

### Click-through script

Write a numbered step-by-step script, one section per AC or behavior, starting with **"hard-reload first (⌘⇧R, or DevTools → Network → Disable cache)"** (live CSS rebuild can leave a stale `app.css`). Each section specifies:
- **account** and how to reach the needed state (for a human click-through, `make seed s="gym" open=1`; for an agent browser, `uv run python -m scripts.seed <scenario> --cookie <path|->`; admin email from `ADMIN_EMAILS`, pending Google account, or the default dev user from `scripts/dev_session.py`);
- **start URL** as a full `http://localhost:8000/…` link;
- **each action** spelled out ("click *Continue with Google*", "type `…` and press Enter");
- **expected result** after each step, including viewport (390×844 phone or desktop) and theme where layout matters.

At least one section must exercise an edge or error case from the AC.

### Parity screenshots (when `<worktree>/.acceptance/<n>/parity/` exists)

- Ensure stitched side-by-side PNGs (`*-compare-<viewport>-<theme>.png`) exist via `uv --directory <worktree> run python -m scripts.design_studio stitch <worktree>/.acceptance/<n>/parity`.
- Copy the stitched `*-compare-*.png` files into the conversation's artifact directory and present a user-facing Acceptance Artifact (`RequestFeedback: true`) containing a Markdown **Carousel** (**Design (left) | Implementation (right)** per viewport and theme) with the probe table beneath it. Do **not** `read_file` full-size PNGs into context.
- Include the interactive curtain-slider link `http://127.0.0.1:8010/compare/<n>` plus clickable links to `<worktree>/.acceptance/<n>/parity/` and `open <worktree>/.acceptance/<n>`.

### Show it

Do both yourself before asking, without being asked, in every round of the gate. The owner should never have to run a command or find a file to see the change; the commands in the script are there to repeat a step or switch accounts.

- **Signed-in app.** Run `make -C <worktree> seed s="<scenario>" open=1` as a background daemon (`IsDaemon: true`), for the first account of the script. It rebuilds that user, opens a headed signed-in window and runs until the window is closed. Then apply any state the seed can't make (such as a faked external connection), check that it took, and tell the owner to reload. When the owner needs another account, or the window was closed, run it again. If no scenario can reach the account (`pending`, the default dev user), say so in the gate message with the steps to get there. Kill the seed daemon task via `manage_task` once the gate passes.
- **Screenshots**, when `<worktree>/.acceptance/<n>/parity/` has comparison PNGs. Write one page with every comparison image, each under its file name, then open it in the owner's browser:
  1. `python3 -c 'from pathlib import Path; d = Path("<worktree>/.acceptance/<n>/parity"); (d / "index.html").write_text("<meta charset=utf-8>" + "".join(f"<h3>{p.name}</h3><img src=\"{p.name}\" style=\"max-width:100%\">" for p in sorted(d.glob("*-compare-*.png"))))'`
  2. `open <worktree>/.acceptance/<n>/parity/index.html`

### Ask & loop

- Make one `ask_question` call with:
  - click-through result: Pass / Fail / Blocked;
  - if screenshots exist, "Screenshots match the mock": Approve / Request changes.
- On Fail, Blocked, or Request changes: clarify what went wrong if omitted. Fix small edits in the main session; for larger fixes, spawn Phase B again (step 8). Then re-verify (step 10), re-review (step 12), and re-run this gate with an updated script. Record every round.
- Keep `.acceptance/<n>/` locally after the gate; never commit it.
