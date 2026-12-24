# Review mode (`/apply-ticket <n> --review`)

Run in a fresh Claude tab after the owner left review comments on the PR. Enter the ticket's worktree first, as in step 2 of `.claude/skills/apply-ticket/SKILL.md`.

1. Find the PR with `gh pr list --head <area>/<n>-<slug> --json number,url`. Read its conversation with `gh pr view <pr> --comments`, and its inline threads with `gh api repos/{owner}/{repo}/pulls/<pr>/comments`.
2. List each comment with what you'll do about it.
   - An ambiguous one becomes an `AskUserQuestion` choice card.
   - One that asks for a decision no doc records becomes an `/update-docs` proposal.
3. Fix with `/run-tdd`, then `/coverage`, ruff and mypy. Run `make check-quick` after each review fix.
4. `git fetch origin && git merge origin/main`. **Never rebase after the first push**: that would need a force push, which is denied (ADR-0035). Then:
   - `uv run alembic heads` must show one head;
   - regenerate the OpenAPI snapshot if HTTP changed;
   - commit, then repeat the plan's real run if its paths changed, through a fix or the merge (`.claude/skills/apply-ticket/references/real-run.md`);
   - run `make check-quick`, then `make check`;
   - re-run the acceptance gate if a UI behavior changed.
5. Commit referencing `#<n>` and `git push`.
6. Post **one** summary comment with `gh pr comment <pr> --body-file <file>`: each thread, what changed (commit SHA) or why not, and the real run's new commit and output, if it was repeated, with any fix made after a failed full run named as not re-reviewed. Don't reply thread by thread; the comments would appear as the owner's.
