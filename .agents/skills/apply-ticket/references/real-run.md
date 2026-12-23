# Real run (`apply-ticket` steps 10 and 13)

Read only when the plan's `Real run:` line names a command. Unit tests fake the browser, Docker, ports, the network and the database, so only a run shows whether the tooling works. It comes before any review, so its faults are fixed before a reviewer or the owner sees the change. A run over 2 minutes is split in two: see *Long run*.

1. **Commit first.** `git status --short` shows no uncommitted change to the run's paths. Note `git rev-parse HEAD`.
2. **Check what it needs is free.** This applies to anything that uses the shared stack or :8000. Never stop another session's stack unasked.
   - **Codex:** take the shared reservation first with `review-queue acquire`, as *Reserve shared live review resources* in `docs/COMMANDS.md` says, and hold it through the run. A run of the managed review controller takes its own, so don't acquire one for it.
   - **Antigravity:** run `make stack-owner`. If it prints `other <path>`, follow step 1 of *Antigravity live handoff* in `ui-acceptance.md`.
3. **Run the plan's command** from the ticket's worktree, against that worktree's own database. Don't pipe it into `tail`, `head` or `grep`. Never use production, a release or a paid model call: those keep their own owner gate.
4. **Exercise the failure path too** when the change touches startup, cleanup, a timeout, a lock or error handling: cause one failure (a taken port, a stopped container, an interrupt) and check the message and the exit code.
5. **Check it shut down cleanly,** after success and after a failure: no process, container, port, lock or temporary file it started is left. Stop only what the run started. Then release the reservation if you acquired one.
6. **Save the evidence** in `.acceptance/<n>/real-run.md`: the commit, the command, the exit code, the output and the shutdown check. Leave out secrets, cookies and personal data.

**It failed.** Fix it, with a test that fails first when a test can catch it, commit, and run it again. No review starts until it gives the expected result. If it can't run here, ask the owner and record the answer as a `decision:` line; never report it as done.

**When to repeat it.** Only when `git diff <that commit>..HEAD -- <its paths>` is not empty. Check after the review fixes, after a failed acceptance round and after the rebase in step 13. When it is empty, the saved output stays valid evidence for the PR, with its commit named. When a fix makes the run use a new path, add that path to the plan's line first.

## Long run

This section applies only when the plan's `Cost:` line puts the run over 2 minutes. The order is: smoke run, reviews, rebase, one full run, `make check`. A run of 2 minutes or less follows the rules above and nothing here.

- **Smoke run.** At step 10, run the plan's `smoke:` command in place of the full one, with the numbered steps above. Repeat it after the review fixes or a failed acceptance round if the run's paths changed. If an older plan names no `smoke:` command, add one to the plan and run it before the reviews.
- **Full run.** Do it once, with the same numbered steps, after the rebase in step 13 and before `make check`, even if no path changed. An AC that only this run can prove, such as one answered `NEEDS RUN`, stays open until then. A Codex UI ticket does step 13's items at step 11, so its full run comes before the handoff. Repeat it later only if its paths change, for example in a `make check` fix. In review mode there is no new smoke run: repeat the full run after the merge if its paths changed.
- **Attended run.** When the ticket needs a run the owner takes part in, that run replaces the full run, at the same point. Don't also do an unattended one.
- **The full run fails.** Commit the fix, repeat the full run, append `not-re-reviewed=<paths>` to `state.md`, and name the fix in the PR as not re-reviewed. Don't repeat the reviews for it. A fix that changes what a person sees is different: it returns to the acceptance gate and follows its review rules.
- **PR evidence.** It comes from the full run, never from the smoke run. Save both in `real-run.md`, each marked as smoke or full.
