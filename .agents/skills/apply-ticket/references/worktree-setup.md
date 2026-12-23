# Worktree setup & cleanup (`apply-ticket` reference)

One ticket runs in its provider-selected checkout on `<area>/<n>-<slug>`, with its own database `ai_trainer_wt<n>`. One session per ticket (ADR-0035, #366).

## Entering the worktree (step 2)

- **Codex (including resume and review mode).** Resolve the main checkout from the parent of Git’s absolute common directory. For a fresh ticket, prune merged worktrees there with `UV_CACHE_DIR="$PWD/.acceptance/uv-cache" make worktree-prune` from that root. Run `make codex-worktree issue=<n>` there automatically. Retry once after starting the DB as below if needed. Use the returned absolute path for every command and handoff. New tickets use `.worktrees/ai-trainer-<n>`, existing siblings stay in place. Never fall through to sibling creation or ask the owner to prepare a checkout.
  - Before planning, verify the returned top level and `git branch --show-current` against the ticket. In an ordinary sandbox command with that working directory run `python3 -c 'import tempfile; tempfile.TemporaryFile(dir=".").close()'`. Report restrictions on failure. Use the existing approval process for blocked operations, never expand the sandbox or silently switch locations. Stop on a mismatched checkout or failed setup.
- **Already on `<area>/<n>-<slug>`** (`git branch --show-current`): continue directly.
- **Fresh Antigravity worktree** (linked worktree whose root differs from the main checkout, not yet on `<area>/<n>-<slug>`):
  1. Run `make antigravity-worktree issue=<n>` (if Postgres is unreachable, run `docker compose up -d --wait db` and retry once). It switches onto `<area>/<n>-<slug>` from `origin/main`, writes `.env` pointing at `ai_trainer_wt<n>`, creates and migrates that DB, and runs `uv sync`.
  2. Continue directly in this worktree — no `-C` / `--directory` flags needed.
- **Other providers in the main checkout (`main`):**
  1. Run `make worktree-prune` (removes merged worktrees with their DBs and branches; report its lines in one sentence).
  2. Check `git worktree list` for `../ai-trainer-<n>`.
  3. If missing: run `make worktree issue=<n>` (if Postgres is unreachable, run `docker compose up -d --wait db` and retry once).
  4. Operate inside `<worktree>` (`../ai-trainer-<n>`) for all edits and commands. Because CWD does not persist across `run_command` calls, pass explicit directory flags (`git -C <worktree>`, `make -C <worktree>`, `uv --directory <worktree> run ...`) instead of bare commands or `cd <worktree> && ...`. Never edit files or commit on `main`.
  5. Note the ticket's `model:` / `risk:` label; if `risk:high`, flag it to the user before proceeding.
- **Anywhere else:** stop and say where you are.
- **Keep shell commands plain and separate:** write files with `write_file` / `edit_file`, then run commands on their own.

## Cleanup (when the owner replies "merged")

1. Check `gh pr view <pr> --json state`. If not `MERGED`, report its state and stop.
2. Back in the main checkout:
   - `git pull --ff-only` on `main`;
   - `make worktree-prune`, which removes this worktree, `ai_trainer_wt<n>`, `ai_trainer_wt<n>_test`, and the branch.
3. Report what was removed.

A session closed before cleanup loses nothing; the next `/apply-ticket` prunes merged worktrees first.
