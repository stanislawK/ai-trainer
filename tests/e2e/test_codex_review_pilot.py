"""The two-worktree pilot of the Codex review handoff (ADR-0035 *Pilot check*, #776).

It drives the unmodified review controller as real processes, on the real review queue, Docker
stack and a visible Chromium, so it needs a desktop and holds :8000 for several minutes. CI skips
it. Run it from a ticket worktree, serially, with nothing else on the stack:

    CODEX_PILOT=1 uv run pytest tests/e2e/test_codex_review_pilot.py -n 0 -s

The tests share two disposable worktrees and run in order. Each builds on the one before.
"""

import os
import signal
from collections.abc import Iterator

import pytest

from tests.e2e import codex_pilot as cp

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("CODEX_PILOT") != "1",
        reason="opt-in: CODEX_PILOT=1 takes :8000, the review queue and a visible browser",
    ),
    pytest.mark.xdist_group("codex_pilot"),
]


@pytest.fixture(scope="module")
def pilot() -> Iterator[cp.Pilot]:
    with cp.running_pilot(attended=os.environ.get("CODEX_PILOT_ATTENDED") == "1") as running:
        yield running


def test_fresh_worktree_opens_history_and_recovers_expiry(pilot: cp.Pilot) -> None:
    with pilot.scenario("fresh"):
        alpha = pilot.launch(pilot.alpha)
        with pilot.check("fresh worktree opens populated history"):
            alpha.expect("History ready.", timeout=cp.READY_SECONDS)
            pilot.verify_app(pilot.alpha, other=pilot.beta)
        pilot.pause("first-worktree")

        with pilot.check("expired session blocks approval") as facts:
            # The owner may have moved around or closed the window. Start from a valid review, so
            # the expired session is the only thing left that can block the approval.
            mark = alpha.mark()
            alpha.send("refresh")
            alpha.expect("History refreshed.", after=mark)
            first = pilot.evidence_of(alpha)
            session = pilot.open_session(pilot.alpha)
            cp.check_accepted(session)
            pilot.expire_sessions(pilot.alpha)
            cp.check_refused(session)
            mark = alpha.mark()
            alpha.send("approve")
            alpha.expect("Approval blocked: missing or stale evidence", after=mark)
            alpha.check_no_failure(after=mark)
            cp.check_no_approval(pilot.alpha.path)
            facts["revision"] = first.revision

        with pilot.check("refresh signs in and seals a new round") as facts:
            mark = alpha.mark()
            alpha.send("refresh")
            alpha.expect("History refreshed.", after=mark)
            second = pilot.evidence_of(alpha)
            cp.check_new_round(first, second)
            facts["images"] = sorted(second.files.values())


def test_change_request_hands_off_without_leaks(pilot: cp.Pilot) -> None:
    with pilot.scenario("handoff", after="fresh"):
        alpha = pilot.latest(pilot.alpha)
        beta = pilot.launch(pilot.beta)
        with pilot.check("second worktree waits behind the first"):
            beta.expect("review queue position: 1")
            pilot.check_waiting(beta)
        session = pilot.open_session(pilot.alpha)
        cp.check_accepted(session)
        window = pilot.browser_of(alpha)

        with pilot.check("change request ends the first review and its browser"):
            alpha.send("rebuild")
            alpha.finish(expected=0)
            pilot.check_gone(window)

        with pilot.check("second worktree starts by itself without leaks"):
            beta.expect("History ready.", timeout=cp.READY_SECONDS)
            pilot.verify_app(pilot.beta, other=pilot.alpha)
            cp.check_refused(session)
            cp.check_separate_profiles(window, pilot.browser_of(beta))
        pilot.pause("second-worktree")


def test_first_worktree_rejoins_with_fresh_evidence(pilot: cp.Pilot) -> None:
    with pilot.scenario("rejoin", after="handoff"):
        beta = pilot.latest(pilot.beta)
        old = pilot.evidence_of(pilot.latest(pilot.alpha))
        pilot.commit_fix(pilot.alpha)
        alpha = pilot.launch(pilot.alpha)
        with pilot.check("first worktree queues again and voids its old evidence"):
            alpha.expect("review queue position: 1")
            cp.check_stale(old)

        with pilot.check("second worktree is approved and releases the slot"):
            # The owner may have moved around in the window during an attended run.
            mark = beta.mark()
            beta.send("refresh")
            beta.expect("History refreshed.", after=mark)
            beta.send("approve")
            beta.finish(expected=0)
            beta.expect("Approval recorded")

        with pilot.check("first worktree shows the fix with fresh screenshots") as facts:
            alpha.expect("History ready.", timeout=cp.READY_SECONDS)
            pilot.verify_app(pilot.alpha, other=pilot.beta, text=cp.FIXED_HEADING)
            new = pilot.evidence_of(alpha)
            cp.check_rejoined(old, new)
            facts["revision"] = new.revision
            facts["images"] = sorted(new.files.values())
        pilot.pause("first-worktree-again")


def test_cancel_and_crash_preserve_fifo_and_external_stacks(pilot: cp.Pilot) -> None:
    with pilot.scenario("recovery", after="rejoin"):
        owner = pilot.latest(pilot.alpha)
        # A later launch supersedes an earlier review of the same checkout, so the first waiter,
        # which has to reach its preview, is the only one from the second worktree.
        first = pilot.launch(pilot.beta)
        first.expect("review queue position: 1")
        middle = pilot.launch(pilot.alpha)
        middle.expect("review queue position: 2")
        last = pilot.launch(pilot.alpha)
        last.expect("review queue position: 3")

        with pilot.check("cancelling the middle waiter keeps the order"):
            middle.signal(signal.SIGINT)
            middle.finish(expected=1)
            last.expect("review queue position: 2")
            pilot.check_queue(owner, [first, last])

        with pilot.check("a killed owner pauses the queue while its services run"):
            dead = pilot.crash(owner)
            first.expect("review queue paused: cannot recover review reservation")
            pilot.check_waiting(first)
            pilot.check_queue(owner, [first, last])
            pilot.check_services_unchanged(dead)

        with pilot.check("the first waiter gets the slot after proven recovery"):
            pilot.recover(dead)
            first.expect("review queue acquired", timeout=cp.END_SECONDS)
            last.expect("review queue position: 1")
            pilot.check_queue(first, [last])
            first.expect("History ready.", timeout=cp.READY_SECONDS)
            pilot.verify_app(pilot.beta, other=pilot.alpha)

        with pilot.check("the last waiter follows"):
            first.send("cancel")
            first.finish(expected=0)
            last.expect("History ready.", timeout=cp.READY_SECONDS)
            last.send("cancel")
            last.finish(expected=0)

        with pilot.check("a waiting review leaves an external stack alone"):
            external = pilot.start_external(pilot.alpha)
            waiter = pilot.launch(pilot.beta)
            waiter.expect("review queue position: 1")
            pilot.check_waiting(waiter)
            pilot.check_services_unchanged(external)
            waiter.signal(signal.SIGINT)
            waiter.finish(expected=1)
            pilot.check_services_unchanged(external)
            pilot.stop_external(external)
