# Real run (`apply-ticket` step 10)

Read only when the plan's `Real run:` line names a command. Unit tests fake the browser, Docker, ports, the network and the database, so only a run shows whether the tooling works. It comes before any review, so its faults are fixed before a reviewer or the owner sees the change.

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
