# Review mode (`/apply-ticket <n> --review`)

Run after the owner leaves review comments on the PR. Operate in the ticket's worktree following [worktree setup](worktree-setup.md). Codex applies the [automatic round limits](codex-review.md#automatic-round-limits) to the feedback step before any reviewer launch.

For Codex, follow the Review mode and Evidence and resume sections of [codex-lifecycle.md](codex-lifecycle.md) in addition to the steps below. Apply the [pause checkpoint](codex-lifecycle.md#pause-checkpoint) to feedback interruptions too.

1. Find the PR: `gh pr list --head <area>/<n>-<slug> --json number,url`. Read conversation comments (`gh pr view <pr> --comments`) and inline threads (`gh api repos/{owner}/{repo}/pulls/<pr>/comments`).
2. List every comment with your planned action:
   - Ambiguous comment → `ask_question` choice card.
   - Undocumented product/stack decision → `/update-docs` proposal.
3. Implement fixes with `/run-tdd`, then `/coverage`, `ruff`, and `mypy`. Run `make -C <worktree> check-quick` after each review fix (Codex: `codex_verify <n> fresh make check-quick`).
4. Sync by merge — **never rebase after the first push** (force push is denied, ADR-0035):
   - `git -C <worktree> fetch origin && git -C <worktree> merge origin/main`
   - `uv --directory <worktree> run alembic heads` (must show one head)
   - regenerate `docs/api/openapi.json` if HTTP changed
   - commit, then repeat the plan's real run if its paths changed, through a fix or the merge ([real-run.md](real-run.md))
   - `make -C <worktree> check-quick`, then `make -C <worktree> check`
   - re-run `references/ui-acceptance.md` if UI behavior changed. **Codex:** first commit step 3's fixes, this merge and any regenerated file, because approval covers one exact revision. Where that guide points to step 11's rebase, this merge replaces it.
5. Commit referencing `#<n>` (Codex UI work is already committed: run `--verify-approval` instead, and repeat the gate if it fails) and `git -C <worktree> push`.
6. Post **one** summary comment with `gh pr comment <pr> --body-file <file>`: each thread, what changed (commit SHA), or why not, and the real run's new commit and output, if it was repeated, with any fix made after a failed full run named as not re-reviewed. Never reply thread by thread (comments appear under the owner's token).
