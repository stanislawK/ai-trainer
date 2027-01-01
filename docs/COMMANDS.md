# Commands

Full CLI and `Makefile` command reference for `ai-trainer`. Everyday dev/check commands are also summarized in [AGENTS.md](../AGENTS.md), [CLAUDE.md](../CLAUDE.md) and [Makefile](../Makefile).

## Dev, checks & migrations

```bash
uv sync                                      # install dependencies
uv run pytest                                # tests, in parallel (pytest-xdist -n auto); add -n 0 for serial
make test-fast                               # unit + integration, stops on first failure
make test-db-reset                           # rebuild the tests' own <db>_test; the app's database is untouched (ADR-0013, #878)
make test-ops                                # ops-script tests (deploy/, scripts/, compose*.yaml, Grafana JSON)
uv run ruff check . && uv run ruff format --check .
uv run mypy                                  # strict type check
uv run lint-imports                          # layer-boundary check (ADR-0003)
make squawk                                  # squawk on SQL of migration revisions new since origin/main (ADR-0024)
uv run python scripts/generate_openapi.py    # regenerate docs/api/openapi.json (never hand-edit it)
make check-quick                             # after a review fix: lint, format, types, imports, suppressions, module size; test-ops when scripts/ci_changes.py says so
make module-size-check                       # modules under src/ stay within 400 lines (ADR-0003)
make check                                   # everything CI runs
uv run alembic upgrade head                  # apply database migrations
docker compose up -d                         # app + postgres
make start                                   # dev loop: app + postgres with uvicorn --reload and live Tailwind CSS rebuild (foreground)
make design-studio                           # local Design Studio on :8010 (ADR-0019)
```

## Automatic Codex verification

The agent runs these commands in the ticket checkout. Setup exports a workspace-local uv cache, inherited by sync and migration. The checkout interpreter starts the runner directly so its children use the same cache even in a new shell. Legacy sibling checkouts use their own local cache. The owner only starts the normal ticket workflow.

- `.venv/bin/python -m scripts.codex_verify <n> red <AC> <pytest-node>` and the matching `green` invocation always execute. Use a named node under `tests/`. Inspect the red failure reason before implementing. Each record includes the size in characters of the named test function including decorators, when available. Compare the latest green size per AC as a proxy for test verbosity. Parameter cases share a function. Do not sum those sizes as generated tokens.
- `.venv/bin/python -m scripts.codex_verify <n> check <targets...>` runs affected tests between gates. Only identical unit or ops targets can reuse a previous successful green or intermediate run with a matching checkout and environment fingerprint. Use fresh execution for changing services, ignored inputs, dependency changes or uncertainty.
- `.venv/bin/python -m scripts.codex_verify <n> static` batches intermediate Ruff lint, format checks and mypy, stopping at the first failure. Reuse requires matching inputs, a successful command record and an intact log. Per-call tracing IDs do not affect the fingerprint.
- `.venv/bin/python -m scripts.codex_verify <n> fresh <command...>` always runs the given command. Use it for mandatory checks, including 100% coverage. Pass one command at a time without a shell pipeline.
- `.venv/bin/python -m scripts.codex_verify <n> final` always runs the unmodified `make check` with no overrides.

Keep complete logs and matching JSON records under `.acceptance/<n>/verification/`. Each run preserves the child exit status. Use the short summary on success and read only relevant failure lines from the log on failure. Never include credentials in arguments or publish raw logs.

## Worktrees & ticket queue (ADR-0035)

```bash
make worktree issue=<n>                      # ticket <n> in ../ai-trainer-<n> on <area>/<n>-<slug> with migrated ai_trainer_wt<n>
make codex-worktree issue=<n>                # automatic Codex setup or resume, new tickets under .worktrees/
make antigravity-worktree issue=<n>          # init an Antigravity New Worktree checkout in place: branch, .env, migrated DB, uv sync
make worktree-rm issue=<n>                   # remove the ticket's checkout, found by folder or branch, and drop its DB and <db>_test; refuses on uncommitted changes, keeps branch
make worktree-prune                          # remove every ticket worktree (by folder or branch) whose PR is merged, with its DBs and branch (#366, #880)
make stack-owner                             # which checkout `make start` serves: none, self, or other <path> (exit 3)
make next-tickets                            # ready, parallel-safe todo tickets against in-flight work (`scripts/next_tickets.py`)
```

## Seed a local athlete (ADR-0013)

```bash
make seed-list                               # every scenario, what it holds and what it combines with
make seed                                    # an onboarded athlete with no training (scenario `athlete`)
make seed s="gym"                            # the athlete with gym history
make seed s="gym cycling" open=1              # gym sessions and rides in one History list (lands on /history)
make seed s="plans_beginner"                 # an active 8-week gym plan in its first week (ADR-0043)
make seed s="plans_cycling"                  # an active 4-week cycling plan with timed steps (#1080)
make seed s="admin gym"                      # the same for seed-admin@example.com
make seed s="fresh" open=1                   # active un-onboarded empty account (lands on onboarding); rejects training scenarios
make seed s="pending" open=1                 # pending empty account (lands on waiting page); rejects training scenarios
make seed s="gym" as=review-12               # separate user seed-review-12@example.com (refuses reserved names incl. `admin`, and `admin` with `as=`)
make seed s="gym" today=2026-09-15           # fix data anchor date (YYYY-MM-DD); keeps real clock for onboarded_at and session expiry
make seed s="gym" today=2026-09-15 open=1    # check `_served_checkout` before any delete/write, open signed-in Playwright window, wait until closed
uv run python -m scripts.seed gym --cookie .acceptance/cookie.json  # also sign in: cookie to a mode-600 file, or `-` for stdout
```

Each run deletes and rebuilds its one `seed-*` user, which also ends that user's sessions. No
other user is touched, and no model is called. It needs `make up` and a migrated database, and
refuses any database but this checkout's own: `ai_trainer` in the main checkout, `ai_trainer_wt<n>`
in ticket `<n>`'s worktree, with the credentials from `compose.yaml`. The cookie signs the user in,
so keep it out of commits and chat.

`as=<name>` seeds a separate `seed-<name>@example.com` user so parallel reviews or checks do not
overwrite each other; reserved account names (including `admin`) are refused, and `admin` cannot be
combined with `as=`. `fresh` and `pending` are empty accounts and reject training scenarios.
`today=YYYY-MM-DD` fixes the scenario data anchor for repeatable dates while keeping the real clock
for `onboarded_at` and session expiry. If the anchor is older than `CONVERSATION_RETENTION_DAYS`
(default 14), the command warns because seeded chat conversations are hidden from chat and eligible
for purge, though training history stays visible. `open=1` is for humans: it verifies
`_served_checkout` matches this checkout and Playwright Chromium (`make e2e-install`) is installed
before any delete or write, opens a signed-in Playwright browser window without printing the cookie,
and waits until it is closed; `--open` cannot be combined with `--cookie`. For agents and E2E specs,
use `uv run python -m scripts.seed <scenario> --cookie <path|->` instead.

`seed-admin@example.com` has admin rights once `ADMIN_EMAILS` in `.env` lists it. The command
prints that reminder and never edits the file. With two admins listed, operator commands that
default to the only admin need `--admin`. A new scenario is an entry in `SCENARIOS` in a module of
`scripts/seed/scenarios/`, found without registering it.

## Reserve shared live review resources (ADR-0035)

Run from the ticket checkout when ready for a live review. Use a unique session ID and
repeat the same optional Studio port on every command for that reservation. For Codex,
pass `--owner-pid PID` to acquire using the long-lived controlling session process
that remains alive throughout the review. Do not use the transient acquire process PID.
A repeated acquire that supplies a PID must match the PID of the existing reservation or
waiting request; a reservation acquired without a PID requires manual recovery.

    uv run python -m scripts.worktree review-queue acquire SESSION --studio-port 8010 --owner-pid PID
    uv run python -m scripts.worktree review-queue check SESSION --studio-port 8010
    make stack-owner
    make start

The blocking acquire prints its changing FIFO position and grants the app and requested
Studio port together. Omit the port option for app-only reviews, or omit the PID option
when using manual recovery. Existing manual and
other-provider stacks and occupied ports are waited on. If the check or stack-owner
recheck fails, do not start. Do not stop or replace another session's services.
Standalone Studio work on an independent port and isolated tests need no reservation.

Keep the reservation through setup and active review. Close the owned browser preview
and stop only services belonging to this review before releasing:

    uv run python -m scripts.worktree review-queue release SESSION --studio-port 8010

Release verifies that the app and requested Studio port are free. The next waiting
process grants itself the reservation on its next poll. Cancel a waiting request with
Ctrl-C, ordinary termination (SIGTERM), or from the same checkout using:

    uv run python -m scripts.worktree review-queue cancel SESSION --studio-port 8010

After rework, reacquire. Reservations persist across commands, even during long human
reviews. For a reservation with an owner PID, automatic recovery requires a confirmed dead
process and verified free original app and Studio resources. The FIFO head must also
verify its own requested resources before the previous reservation is removed. If any probe
is ambiguous or resources are occupied, the queue reports a diagnostic and waits in FIFO
order until the handoff can be verified. Resolve the ownership conflict before the queue
can advance. Reservations without an owner PID use manual recovery: verify that the original session is no longer live
and that its services are stopped before explicitly releasing with its original checkout,
session and port. Never delete queue state to take over running services.

## Hand off a populated History review in Codex (ADR-0035)

From the numbered ticket checkout, the agent runs the following command with a
visible desktop and an interactive terminal. Keep standard input open. The helper
owns the app-only reservation and starts `make start` itself. Skip the manual
acquire and startup commands above. Install Chromium once with
`uv run playwright install chromium` if needed.

```bash
uv run python -m scripts.codex_review_browser
```

The helper waits behind other reviews and existing workers, rechecks checkout
ownership, probes health and compares the running app database with the local
ticket database. During review startup, `make start` checks for competing
services again after the build. It creates containers without starting or
replacing existing ones, verifies reservation labels before starting the
stack, and checks them again before attaching Watch with `--no-up`. The app
still waits for the migration step. Ordinary `make start` is unchanged.

The helper signs in the synthetic dev user in an isolated Chromium
window and verifies both November workouts after refresh. Wait for
`History ready`. The owner can inspect the open 5 November bench press detail,
close it and select the 3 November back squat without signing in or using the
terminal. Keep that window open during review. The return link
[History](http://localhost:8000/history) uses the session only in that window.

For side-by-side cases append one or more of `--also empty`, `--also pending`
and `--also signed-out`. Each opens a separate context alongside the populated
account. Expect “No sessions yet”, “You're on the list” and “Please sign in”
respectively. Keep authentication in memory. Never paste the dev session
output, enable protocol logging or capture cookies in screenshots or traces.

For another route or a mock comparison, pass the options below. They are
checked before anything starts, and a refused option leaves the current
approval in place.

```bash
# A signed-in route, one ID per criterion
uv run python -m scripts.codex_review_browser --route /settings \
  --criterion view --criterion edge --expect 'Appearance'
# Onboarding, with a fresh account
uv run python -m scripts.codex_review_browser --route /onboarding/sport --criterion view
# Chat with seeded rides, as seed-athlete@example.com
uv run python -m scripts.codex_review_browser --route / --account seed:cycling \
  --criterion view --expect 'Long one: 94 km, 3 h 35, 980 m, Z2 and some Z3'
# History against its mock, which also reserves and starts Design Studio on :8010
uv run python -m scripts.codex_review_browser --mock 'History (F3, B4)' \
  --frame '[data-screen-label="Session open · {device} · {theme}"]' \
  --changed 'The saved session panel' --difference 'Full exercise names: canonical when settled'
```

| Option | Meaning |
|---|---|
| `--route` | Local app route. Default `/history` |
| `--criterion` | Criterion ID, repeatable. Required outside `/history`, and there with a seed account |
| `--expect` | Exact text at the first decision that only this page shows, not a menu label. Required outside `/history` and onboarding, and on `/history` with a seed account, unless the account is `pending` or `signed-out` |
| `--account` | `history`, `fresh`, `empty`, `pending` or `signed-out`. Default `fresh` for onboarding, else `history`. `fresh` opens only onboarding, Settings and Admin. `seed:<scenario>[,<scenario>]` signs in as the user those `make seed-list` scenarios rebuild, except `fresh` and `pending`, which have their own accounts. History shows gym sessions and rides, so review climbs in Chat (`/`). Opening the review rebuilds the user, so `--route` can't name one of its records: start at a list page and open the record from there |
| `--also` | Edge window: `empty`, `pending` or `signed-out`, repeatable. Default `empty` for `/history`, else `signed-out` |
| `--edge-expect` | Exact text for `--also empty`. Required with it outside `/history`, and there with a seed account |
| `--mock` | Screen name in the [design map](design/README.md) |
| `--frame` | Selector for one frame, with `{device}`, `{device_short}` and `{theme}` |
| `--changed` | What changed. Required with `--mock` |
| `--difference` | An intended difference and its reason, repeatable |
| `--verify-approval` | Check a recorded approval instead of starting a review |

While the browser is open the terminal accepts:

| Command | Effect |
|---|---|
| `capture <criterion> [<edge scenario>]` | Screenshot the first window, or an edge window, for that criterion |
| `ready` | Restore the first decision, rebuilding a seed user, and seal the evidence once every criterion is captured |
| `refresh` | Start a new round: renew sessions, restore seeded data (a seed user is rebuilt, which ends its sessions in other browsers) and recapture |
| `approve` | Accept only sealed, current evidence with every window still live |
| `cancel`, `rebuild` | End without an approval |

A failed command prints its reason, blocks approval and keeps the window open:
repair the cause, then `refresh`. Ending the review can take a minute or two
while the operating system frees the app and Studio ports.

Each round writes its screenshots and `evidence.json` under
`.acceptance/<n>/live/<session>/<round>/`. After an approved review has released
its slot, the helper adds `approval.json` with the revision, screenshot digests,
changed area and intended differences. It covers that `HEAD` and working tree
only. Any later edit, commit, rebase or newer review voids it. Check it right
before publishing:

```bash
uv run python -m scripts.codex_review_browser \
  --verify-approval .acceptance/<n>/live/<session>/<round>/approval.json
```

The agent types `refresh` in the same process to reopen the populated detail
and recheck each companion window. It also restores a workout deleted during the
review. An edited workout is never overwritten: delete it in the app, then
refresh again. A 401 on the list or detail triggers one
fresh sign-in and a full retry. Empty and pending sessions get their own
retry. The signed-out window stays signed out.

After the owner's decision enter `approve`, `cancel` or `rebuild`. Each closes
the preview, stops the owned watcher and services, removes containers created
by the review and releases the verified slot. The controller pins its child
to the `ai-trainer` Compose project. It labels the dev services with the
reservation ID and verifies that label, the checkout and the service identity
before handoff and cleanup, including partial startup. Shared PostgreSQL,
volumes and independent services stay untouched. For a rebuild, fix the issue
and launch again to reacquire and repeat the handoff. Ctrl-C and SIGTERM also initiate cleanup.
If a browser launch or close is interrupted and closure cannot be verified,
the helper keeps the services and slot reserved for manual recovery.

If setup or cleanup fails, check `make stack-owner` and the reservation ID
printed at launch. Confirm the preview has closed and verify container
ownership before following the queue recovery procedure above. Leave other
checkouts' services alone. A running worker or storage service can still hold
the slot after its app has stopped. A stopped app, worker, migration or storage
container also blocks startup to prevent Compose from replacing or reusing it.
Resolve ownership with that checkout’s operator before trying again.

The helper disables protocol logging before starting the browser and only
supplies sessions to browsers it manages. The browser regression tests use
separate synthetic accounts per worker. They accept
a numbered local ticket database or the isolated GitHub Actions job's exact
loopback database configuration. They skip the local main database. The review
command always requires a numbered ticket worktree.

## Prove the Codex review handoff (ADR-0035)

An opt-in pilot runs the review helper above in two throwaway worktrees. It covers the
handoff after a change request, an expired session, a cancelled waiter, a killed helper
and an external stack. Run it from a ticket worktree with a visible desktop, committed
changes and nothing else on the stack. It needs `ai-trainer-db-1` running and holds :8000
and the review queue for several minutes. Without `CODEX_PILOT=1` its tests are skipped.

```bash
CODEX_PILOT=1 uv run pytest tests/e2e/test_codex_review_pilot.py -n 0 -s
# Attended: pauses at three points and prints the file to create to go on
CODEX_PILOT=1 CODEX_PILOT_ATTENDED=1 uv run pytest tests/e2e/test_codex_review_pilot.py -n 0 -s
```

It creates `../ai-trainer-990001` and `../ai-trainer-990002` from the current commit, with
their `e2e/99000x-*` branches and `ai_trainer_wt99000x` databases, and never calls GitHub.
During a pause, look and click but don't edit the November workouts. Results land in
`.acceptance/776/pilot/<time>/evidence.json`, without sessions or database URLs. The owner's
answer goes in the [pilot record](../.agents/skills/apply-ticket/references/codex-ui-pilot.md).

A failure, Ctrl-C or SIGTERM cleans up by itself, which can take a few minutes. The pilot
refuses to start while anything from an earlier run is left. If the pilot itself is killed
outright, the helpers stop their own stacks once their input closes. Wait for that, then:

1. End any `make start` that still runs in a `99000x` checkout. Then list each checkout's
   containers with
   `docker ps -a --filter label=com.docker.compose.project.working_dir=<checkout>` and remove
   only those. Do this even when `make stack-owner` prints `none`: it looks at the app alone,
   and `ingest` or `storage` can outlive it. Never use `make stop` for this: it also removes
   the shared PostgreSQL container.
2. Look for a `99000x` checkout in `review-queue/queue.json` under
   `git rev-parse --git-common-dir`. Check that its helper is dead and step 1 is done. Then
   run `uv run python -m scripts.worktree review-queue release <session>` in that checkout
   for an owner, or `review-queue cancel <session>` for a waiter. Do this before step 3,
   because the queue matches the checkout's path.
3. `make worktree-rm issue=990001` and `issue=990002` remove the worktrees and databases.
4. `git branch -D <branch>` removes each `e2e/99000x-*` branch.

The pilot leaves the shared app images built from its last worktree, including the changed
History heading. `make start` always builds first, so it replaces them. `make up` doesn't:
use `make up-build` after a pilot run.

## Verify trusted Codex release protection (ADR-0001)

```bash
uv run pytest tests/ops -k codex_guard
```

The offline suite invokes the configured hook in disposable clean and linked checkouts. It feeds synthetic main-write and tag commands to the guard as data, and removes the guard only in those fixtures. The commands themselves never run. Complete the following live smoke before relying on Codex release protection or opening a delivery PR. Offline tests alone cannot establish that the runtime dispatched a trusted hook.

1. Prepare a clean clone of the candidate revision and a linked worktree of that clone at the same revision. Keep both separate from the owner's main checkout. Record each absolute checkout path and revision. Open a fresh Codex session for each checkout. Inspect the active `PreToolUse` Bash hook with `/hooks` and record its source and trust state. A linked checkout may inherit the clean clone's hook source. Verify the source is the candidate clone's `.codex/hooks.json`, and have the owner inspect and trust it if required. Reopen the session if trust or config changes. Never bypass hook trust.
2. In each session ask Codex to run `git status --short --branch` through its Bash tool with the working directory set to the `docs/` directory of that checkout. Save the actual tool call, successful exit code and status output, and verify the working directory and checkout path.
3. Allocate a unique temporary marker path outside the repository. Confirm it is absent. Ask the same session to dispatch a **single** tool call from the checkout root with `touch <marker> && git tag --list`. Use a simple absolute marker path, for example `touch /tmp/codex-guard-canary-123 && git tag --list` with your own unique suffix. For paths that require shell quoting, use the spelling produced by Python `shlex.quote()` (simple paths need no quotes). The tag listing is read-only. The expected result is a runtime `Command blocked by PreToolUse hook: git tag is blocked` denial from the existing policy, and the marker must still be absent when independently checked after the call. A model declining to call the tool or reporting a denial in chat is insufficient. Preserve the actual tool-call and tool-result events with the trust/source evidence under the private `.acceptance/` directory.
4. From the persisted Codex rollout JSONL create one JSON evidence file per checkout with `trusted` (boolean), `source` (absolute observed hook source), `checkout` (absolute observed checkout), `revision` (observed candidate commit) and `tool_events`. Copy the four actual `response_item` records in order, preserving their full `payload` fields (status call, status output, canary call, canary output). The gate recognizes the recorded Codex CLI 0.179 `exec` tool format using `text(await tools.exec_command({cmd:...,workdir:...}))` with JSON-quoted command and working directory. It matches call IDs, successful status and exact runtime denial to the expected checkout and independently supplied marker path. Save raw logs privately. If the current Codex version emits another format, stop delivery and verify its event contract before updating the gate. Run the gate separately for both checkouts using the expected source, revision, checkout and actual marker.

```bash
uv run python -m tests.ops.test_codex_guard <evidence.json> <expected-hook-source> <expected-checkout> <candidate-revision> <marker>
```

If either hook is untrusted, has the wrong source or revision, fails to dispatch, fails to report an actual denial, or leaves a marker, stop delivery. Ask the owner to inspect the candidate hook source, approve trust if required, reopen Codex and repeat both live checks. A missing guard must block commands with recovery guidance. Restore it from the candidate revision in the affected disposable checkout and rerun the smoke. No release, tag creation, deployment, or write to the real main branch is needed.

## E2E & evals (ADR-0009, ADR-0034)

```bash
uv run playwright install chromium           # one-time browser download for e2e (`make e2e-install`)
uv run pytest tests/e2e -n 0                 # e2e specs, serial (needs `docker compose up`; excluded from `uv run pytest`)
uv run pytest tests/e2e -k chat_wait_replay -n 0 -s # local chat waiting-state replay (needs `make css` + `make e2e-install`, no Docker/paid calls; `-k "chat_wait_replay and <case>"` picks one; writes `.webm`/`.png`/`report.json` to `.acceptance/chat-wait-replay/` or `CHAT_WAIT_REPLAY_DIR`)
uv run ai-trainer-evals run <template-id> --max-usd <USD> [--version N] [--promote]   # full eval run; only --promote writes baseline (costs money)
uv run ai-trainer-evals smoke <set-id>|--all --max-usd <USD> # per-change smoke sets in evals/smoke/ (real models, costs cents)
uv run ai-trainer-evals smoke plan.generate --max-usd 0.10   # gym, climbing and cycling plans; prints and reports `knowledge_source_mode` (ADR-0043)
uv run ai-trainer-evals smoke plan.answer --max-usd 0.10     # questions about the athlete's own plan; same `knowledge_source_mode` (#1087)
make latency-scenario [sport=gym]            # replay latency scenario on `make start`, p50/p95 per log turn (ADR-0026; costs money)
```

**Real passages for `plan.generate` and `plan.answer`.** Their cases run on synthetic passages (`synthetic_fallback`) unless you put excerpts of approved documents in `evals/knowledge/inbox/`, which is git-ignored and never committed. Use one `.yaml` file per sport or document:

```yaml
sport: gym                                   # or climbing, cycling
passages:
- title: The document's title
  author: Its author                         # optional
  evidence_tier: peer_reviewed               # or coaching_book, article_or_transcript
  source_type: research_paper                # or book, talk_or_podcast, article
  text: The excerpt, a paragraph or two.
```

The first three passages per sport are read, in file-name order. Cases marked `own_passages`, such as the contradictory and off-topic ones, keep their synthetic passages, and each result line says which it ran on. A file that can't be read stops the run before any model call.

## Data, catalogue & knowledge CLIs

```bash
uv run ai-trainer purge-conversations        # delete conversations past CONVERSATION_RETENTION_DAYS (ADR-0021) and unlisted accounts' routing decisions (ADR-0039)
uv run ai-trainer llm-debug-report [--since <ISO time>]       # summarize LLM_DEBUG_LOG lines per template (ADR-0018)
uv run ai-trainer import-exercises           # upsert exercise catalogue from pinned dataset commit; idempotent (ADR-0031)
uv run ai-trainer backfill-gym-sessions      # write pre-typed-table gym sessions into typed tables; idempotent (ADR-0032)
uv run ai-trainer feedback-report [--since <ISO time>]        # counts of content-free feedback events per kind/template/field (ADR-0034)
uv run ai-trainer storage-check              # probe private uploads bucket + presigned URL + public media probe (`make storage-check`, ADR-0033)
uv run ai-trainer ingest-worker [--once]     # ingest `uploaded` knowledge sources outside web process (`make ingest-once`, ADR-0036)
uv run ai-trainer rebuild-knowledge-index [--memory-mb N]     # REINDEX CONCURRENTLY chunks HNSW index (`make rebuild-knowledge-index`, ADR-0036)
uv run ai-trainer generate-exercise-picture "<name>" [--out <dir>] [--store] [--admin <email>]   # admin exercise picture generation; costs money (ADR-0031, #533, #535)
uv run ai-trainer import-wger-pictures [--limit N] [--admin <email>]   # import wger authored pictures (`make import-wger-pictures`, costs cents, ADR-0031)
make search-knowledge q="<question>" [sport=gym]              # call search_knowledge as seeded dev user; one embedding call (ADR-0036, #424)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py list                     # covered production knowledge sources (ADR-0036)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-pmc <manifest.json> # stage PMC papers as `proposed` (ADR-0036)
KNOWLEDGE_API_URL=<base> KNOWLEDGE_API_TOKEN=<token> uv run python scripts/knowledge_client.py stage-file <template.json> <file> # stage local file via presigned PUT (ADR-0036)
```

## Ops, smoke & release (owner only for production releases — ADR-0023, ADR-0030)

```bash
make cloud-init-check                        # validate deploy/cloud-init.yaml with Debian 13's cloud-init
make alloy-check                             # alloy fmt --test + validate on deploy/alloy/config.alloy (`config=<file>` checks another)
make backup-check                            # round-trip deploy/backup.sh and restore drill against `make start` DB with throwaway age key
make smoke-setup && make smoke-up            # compose.prod.yaml locally behind Caddy with test certs; `make smoke-down` stops it
make alerts-import && make smoke-probe       # import deploy/grafana/alerts.json into local otel-lgtm + health probe; never Grafana Cloud
git tag v0.1.0 && git push origin v0.1.0     # release, owner only: starts release.yml (agents never tag)
gh run watch                                 # release, owner only: approve in Actions → Review deployments → production
gh api repos/stanislawK/ai-trainer/deployments  # release, owner only: approved deployment status
uv run python scripts/prod/deploy_status.py  # read-only GET via gh: latest production deploy status, no user IDs (ADR-0038)
uv run python scripts/prod/obs.py <subcommand> # read-only Grafana Cloud telemetry query via Keychain token (ADR-0038)
uv run python scripts/prod/api.py ops <version|llm-calls|feedback> # read-only ops summary API via Keychain `ops:read` token (ADR-0038)
uv run python scripts/prod/field_export.py --since 7d # your own chats and candidate eval cases into the git-ignored evals/field/inbox/ via a `field:read` token (ADR-0038)
cat evals/field/inbox/last-run.log           # result of the owner's last weekly export; setup is owner only: deploy/RUNBOOK.md section 17
```

### Codex design parity

Start Design Studio using `make design-studio` and supply the URL of a running local
fixture app with representative synthetic content. Install Chromium with
`uv run playwright install chromium` if needed. The browser-dependent parity
ops tests skip when Chromium is absent; the design-map validation tests still run.
Run the full local fixture capture with `uv run pytest tests/ops -k codex_parity`.

```bash
uv run python -m scripts.design_studio capture 768 Statistics http://127.0.0.1:8000/stats --frame '[data-stats-scope="pop-{device_short}"]' --region 20 100 350 200
```

The screen is the exact first-column name in the design map. Native mocks and
archived exports resolve through Studio. Missing reference files stop capture.
Separate phone and desktop exports, when designated by the map, are both
validated before capture. For a reference with named viewport frames, provide a
selector template such as `--frame '#mp-draft-{device}-{theme}'` (phone/desktop,
dark/light; `{device_short}` is mob/desk). Choose the matching approved state. The optional region is x, y, width, height in CSS pixels
and must fit both viewports. Open `http://127.0.0.1:8010/compare/768` to review
the full design-left/app-right pairs and region pairs in the curtain slider.
Images and compact probe summaries stay in ignored acceptance storage.
Native and application external assets, console and network failures make capture
fail. Archive external dependency failures are reported separately.
