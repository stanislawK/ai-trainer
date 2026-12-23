# Cleanup (the owner replies "merged")

1. Check `gh pr view <pr> --json state`. If it isn't `MERGED`, say its state and stop.
2. `ExitWorktree` with `action: keep`. It never removes a worktree that `make worktree` created.
3. Back in the main checkout:
   - `git pull --ff-only` on `main`;
   - `make worktree-prune`, which removes this worktree, `ai_trainer_wt<n>`, `ai_trainer_wt<n>_test` and the branch.
4. Report what was removed. Prune finds `ai-trainer-<n>` folders beside the repo or in `.worktrees/`, and any other worktree (Antigravity's) by its `<area>/<n>-<slug>` branch. For a worktree elsewhere on a branch without a ticket number, it prints no line and removes nothing: tell the owner that the folder, `ai_trainer_wt<n>`, `ai_trainer_wt<n>_test` and the branch are still there, with their exact names, and leave them.

A tab closed before this step loses nothing. The next `/apply-ticket` run prunes merged worktrees first (step 2).
