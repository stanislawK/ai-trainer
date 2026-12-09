# UI human acceptance gate (`apply-ticket` step 11 reference)

Required for **UI tickets only** (plan says `UI: yes`, or diff touched `src/ai_trainer/web/templates/`, `src/ai_trainer/web/static/`, a rendered HTML route, or `/implement-design`). Never self-certify (ADR-0001 invariant 10, ADR-0035 invariant 4).

## Stack (one `make start` on :8000 at a time)

Pass `-C <worktree>` / `--directory <worktree>` when not rooted in the worktree. Never run `make up` alongside `make start`.

1. Run `make -C <worktree> stack-owner`. If it prints `other <path>`, ask with `ask_question` (Replace / Wait) before running `make -C <worktree> stop` (that stack is another session's gate).
2. Run `make -C <worktree> start` as a background daemon (`IsDaemon: true`). Serves this branch against `ai_trainer_wt<n>` with live code/template/CSS reload.
3. Check `make -C <worktree> health` until it responds. Seed the dev user once per worktree DB: `uv --directory <worktree> run python scripts/dev_session.py`.
4. Restart the daemon after any new migration or dependency.
5. If parity screenshots exist under `<worktree>/.acceptance/<n>/parity/`, also start `make -C <worktree> design-studio` (`IsDaemon: true`) and wait for `http://127.0.0.1:8010/health` so `http://127.0.0.1:8010/compare/<n>` is live.
6. After the gate passes, run `make -C <worktree> stop` and kill both daemon tasks via `manage_task`.

## Click-through script

Write a numbered step-by-step script, one section per AC or behavior, starting with **"hard-reload first (⌘⇧R, or DevTools → Network → Disable cache)"** (live CSS rebuild can leave a stale `app.css`). Each section specifies:
- **account** and how to reach the needed state (admin email from `ADMIN_EMAILS`, pending Google account, or seeded `scripts/dev_session.py` user);
- **start URL** as a full `http://localhost:8000/…` link;
- **each action** spelled out ("click *Continue with Google*", "type `…` and press Enter");
- **expected result** after each step, including viewport (390×844 phone or desktop) and theme where layout matters.

At least one section must exercise an edge or error case from the AC.

## Parity screenshots (when `<worktree>/.acceptance/<n>/parity/` exists)

- Ensure stitched side-by-side PNGs (`*-compare-<viewport>-<theme>.png`) exist via `uv --directory <worktree> run python -m scripts.design_studio stitch <worktree>/.acceptance/<n>/parity`.
- Copy the stitched `*-compare-*.png` files into the conversation's artifact directory and present a user-facing Acceptance Artifact (`RequestFeedback: true`) containing a Markdown **Carousel** (**Design (left) | Implementation (right)** per viewport and theme) with the probe table beneath it. Do **not** `read_file` full-size PNGs into context.
- Include the interactive curtain-slider link `http://127.0.0.1:8010/compare/<n>` plus clickable links to `<worktree>/.acceptance/<n>/parity/` and `open <worktree>/.acceptance/<n>`.

## Ask & loop

- Make one `ask_question` call with:
  - click-through result: Pass / Fail / Blocked;
  - if screenshots exist, "Screenshots match the mock": Approve / Request changes.
- On Fail, Blocked, or Request changes: clarify what went wrong if omitted. Fix small edits in the main session; for larger fixes, spawn Phase B again (step 8). Then re-verify (step 10), re-review (step 12), and re-run this gate with an updated script. Record every round.
- Keep `.acceptance/<n>/` locally after the gate; never commit it.
