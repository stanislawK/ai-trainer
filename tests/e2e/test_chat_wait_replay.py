"""Local Playwright replay specs for chat waiting states (#1094).

Run all cases locally (zero paid calls, no Postgres/Docker needed):
    uv run pytest tests/e2e -k chat_wait_replay -n 0 -s

Run a single case:
    uv run pytest tests/e2e -k "chat_wait_replay and timing" -n 0 -s

Artifacts (`.webm`, `.png`, `report.json`) land under `.acceptance/chat-wait-replay/`
(override with `CHAT_WAIT_REPLAY_DIR`). Observed baseline UI/runtime defects are recorded in
`report.json` and printed under `BASELINE DEFECTS` without failing the replay fixture.
"""

import asyncio
from typing import cast

import pytest
from playwright._impl._api_structures import ViewportSize
from playwright.sync_api import Browser, Page, expect

from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.extraction import GymQuestion
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from scripts.seed.builders.chat import local_day
from scripts.seed.builders.gym import gym_session, lift
from tests.chat_support import FROZEN_NOW, ScriptedConversation
from tests.e2e.chat_wait_replay_support import (
    BaselineDefect,
    ReplayCaseReport,
    gym_extraction_from_draft,
    open_recorded_page,
    resolve_replay_dir,
    start_replay_server,
)

_MOBILE: ViewportSize = {"width": 390, "height": 844}
_NARROW_MOBILE: ViewportSize = {"width": 320, "height": 640}
_DESKTOP: ViewportSize = {"width": 1440, "height": 900}


def _send_message(page: Page, text: str) -> None:
    composer_input = page.locator("[data-chat-input]")
    composer_input.fill(text)
    page.locator("[data-chat-send]").click()


def _finalize_report(report: ReplayCaseReport, case_name: str) -> None:
    case_dir = resolve_replay_dir() / case_name
    assert report.video is not None, "Expected Playwright replay video to be recorded."
    video_path = case_dir / report.video
    assert video_path.is_file(), f"Expected replay video at {video_path}."
    assert video_path.stat().st_size > 0, f"Expected non-empty replay video at {video_path}."
    report.write(case_dir)
    print("\n" + report.format_summary())


def test_chat_wait_replay_immediate_text(browser: Browser) -> None:
    """AC 1a: Immediate chitchat text with zero delay using real templates and SSE."""
    case_name = "immediate_text"
    case_dir = resolve_replay_dir() / case_name
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        chunks=["Quick ", "baseline reply."],
    )
    with (
        start_replay_server(conversation, seed_history=True) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_MOBILE) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")
        _send_message(page, "Hey coach!")
        expect(page.get_by_text("Quick baseline reply.")).to_be_visible(timeout=5_000)
        expect(page.locator("[data-thinking]")).to_have_count(0)
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("done.png")

    report = ReplayCaseReport(
        case=case_name,
        metrics={"reply_text": "Quick baseline reply."},
        screenshots=rec.screenshots,
        video=rec.video_name,
    )
    _finalize_report(report, case_name)


def test_chat_wait_replay_direct_choice_without_phases(browser: Browser) -> None:
    """AC 1b: `log_session` -> `ExtractionQuestion` choice card with no streamed prose."""
    case_name = "direct_choice_without_phases"
    case_dir = resolve_replay_dir() / case_name
    question = GymQuestion(
        about="movement",
        exercise="press",
        readings=["bench press", "overhead press"],
    )
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
        extractions=[question],
    )
    with (
        start_replay_server(conversation) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_MOBILE) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")
        _send_message(page, "press 3x8 @ 50 kg")
        card = page.locator("[data-choice-card]")
        expect(card).to_be_visible(timeout=5_000)
        expect(card.locator('[data-choice-option="bench press"]')).to_be_visible()
        expect(card.locator('[data-choice-option="overhead press"]')).to_be_visible()
        expect(page.locator("[data-draft-id]")).to_have_count(0)
        expect(page.locator("[data-reply-text]")).to_have_count(0)
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("choice_card.png")

    report = ReplayCaseReport(
        case=case_name,
        metrics={"choice_options": ["bench press", "overhead press"]},
        screenshots=rec.screenshots,
        video=rec.video_name,
    )
    _finalize_report(report, case_name)


def test_chat_wait_replay_draft_only_completion(browser: Browser) -> None:
    """AC 1c: `log_session` -> gym draft built via `scripts/seed/builders/gym.py`, no prose."""
    case_name = "draft_only_completion"
    case_dir = resolve_replay_dir() / case_name
    seed_draft = gym_session(
        local_day(FROZEN_NOW, 0),
        lift("Back squat", sets=3, reps=5, kg=100),
        lift("Bench press", sets=3, reps=8, kg=70),
        duration_min=55,
        rpe=8,
    )
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
        extractions=[gym_extraction_from_draft(seed_draft)],
    )
    with (
        start_replay_server(conversation) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_MOBILE) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")
        _send_message(page, "Back squat 3x5 100kg, bench press 3x8 70kg")
        draft_card = page.locator("[data-draft-id]")
        expect(draft_card).to_be_visible(timeout=5_000)
        expect(draft_card.get_by_text("Back squat")).to_be_visible()
        expect(draft_card.get_by_text("Bench press")).to_be_visible()
        expect(draft_card.get_by_role("button", name="Confirm")).to_be_visible()
        expect(page.locator("[data-reply-text]")).to_have_count(0)
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("draft_card.png")

    report = ReplayCaseReport(
        case=case_name,
        metrics={"exercises": ["Back squat", "Bench press"], "rpe": 8, "duration_min": 55},
        screenshots=rec.screenshots,
        video=rec.video_name,
    )
    _finalize_report(report, case_name)


def test_chat_wait_replay_routing_then_replying_timing(browser: Browser) -> None:
    """AC 2: Routing then replying across 7-10 s with repeatable first-token timing."""
    case_name = "routing_then_replying_timing"
    case_dir = resolve_replay_dir() / case_name
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        route_delay=2.2,
        chitchat_first_chunk_delay=6.8,
        chitchat_chunk_delay=0.5,
        chitchat_chunks_per_call=[
            ["First token ", "streamed after phases."],
            ["Second token ", "streamed with repeatable timing."],
        ],
    )
    first_token_latencies: list[float] = []
    hint_texts: list[str] = []
    defects: list[BaselineDefect] = []

    with (
        start_replay_server(conversation) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_MOBILE) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")
        turns = [
            (
                "How should I pace my next block?",
                "First token",
                "First token streamed after phases.",
            ),
            (
                "And what about recovery days?",
                "Second token",
                "Second token streamed with repeatable timing.",
            ),
        ]
        for idx, (prompt, first_token, expected_reply) in enumerate(turns, start=1):
            # Track exact first-token arrival in the browser via MutationObserver so a fast
            # stream-to-saved swap can never slip between Playwright poll intervals.
            page.evaluate(
                """(token) => {
                    window.__firstTokenAt = null;
                    window.__turnStartAt = performance.now();
                    if (window.__tokenObserver) window.__tokenObserver.disconnect();
                    const root = document.getElementById("chat-history");
                    window.__tokenObserver = new MutationObserver(() => {
                        if (window.__firstTokenAt !== null) return;
                        const spans = root.querySelectorAll("[data-reply-text]");
                        for (const span of spans) {
                            if (span.textContent && span.textContent.includes(token)) {
                                window.__firstTokenAt = performance.now();
                                window.__tokenObserver.disconnect();
                                return;
                            }
                        }
                    });
                    window.__tokenObserver.observe(root, {
                        childList: true,
                        subtree: true,
                        characterData: true,
                    });
                }""",
                first_token,
            )
            _send_message(page, prompt)
            phase = page.locator("[id$='-phase']").last
            expect(phase).to_contain_text("Reading your message…", timeout=4_000)
            if idx == 1:
                rec.capture("turn1_routing.png")

            expect(phase).to_contain_text("Writing your reply…", timeout=5_000)
            if idx == 1:
                rec.capture("turn1_replying.png")

            hint = page.locator("[data-thinking-hint]").last
            expect(hint).to_be_visible(timeout=10_000)
            expect(hint).to_contain_text("Still working")
            hint_texts.append(hint.inner_text().strip())
            if idx == 1:
                rec.capture("turn1_hint_8s.png")

            expect(page.get_by_text(expected_reply)).to_be_visible(timeout=6_000)
            first_token_ms = cast(
                float | None,
                page.evaluate(
                    "() => window.__firstTokenAt === null"
                    " ? null : window.__firstTokenAt - window.__turnStartAt"
                ),
            )
            assert first_token_ms is not None, f"Turn {idx} did not observe first token stream span"
            first_token_latencies.append(round(first_token_ms / 1000.0, 3))
            expect(page.locator("[data-chat-send]")).to_be_visible(timeout=3_000)

        rec.capture("done.png")

    for index, latency in enumerate(first_token_latencies, start=1):
        # Generous fixture bound avoids CI/load flakes; exact 7-10 s window is recorded below.
        assert 6.5 <= latency <= 12.0, (
            f"Turn {index} first-token latency {latency}s outside fixture sanity bounds"
        )
        if not (7.0 <= latency <= 10.0):
            defects.append(
                BaselineDefect(
                    id=f"first-token-outside-window-turn-{index}",
                    summary=f"Turn {index} first-token latency {latency}s outside 7-10 s target.",
                    details={"turn": index, "first_token_s": latency},
                )
            )
    variance = round(abs(first_token_latencies[0] - first_token_latencies[1]), 3)
    assert variance <= 2.0, f"Repeat variance {variance}s exceeded fixture bound"
    if variance > 1.0:
        defects.append(
            BaselineDefect(
                id="first-token-repeat-variance",
                summary=f"First-token repeat variance {variance}s exceeded 1.0 s target.",
                details={"latencies": list(first_token_latencies), "variance_s": variance},
            )
        )

    report = ReplayCaseReport(
        case=case_name,
        metrics={
            "turn_1_first_token_s": first_token_latencies[0],
            "turn_2_first_token_s": first_token_latencies[1],
            "variance_s": variance,
            "within_7_to_10s": all(7.0 <= lat <= 10.0 for lat in first_token_latencies),
            "hint_texts": list(hint_texts),
        },
        screenshots=rec.screenshots,
        video=rec.video_name,
        baseline_defects=defects,
    )
    _finalize_report(report, case_name)


@pytest.mark.parametrize("theme", ["trainer-dark", "trainer-light"])
def test_chat_wait_replay_timer_320px_and_doubled_text_overflow(
    browser: Browser, theme: str
) -> None:
    """AC 3: Capture 320 px timer alignment and 200% text-scale phase clipping in both themes."""
    case_name = f"timer_320px_and_doubled_text_{theme}"
    case_dir = resolve_replay_dir() / case_name
    gate = asyncio.Event()
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        route_delay=0.3,
        chitchat_after=gate,
        chunks=["Done."],
    )
    defects: list[BaselineDefect] = []

    with (
        start_replay_server(conversation) as server,
        open_recorded_page(
            browser, case_dir=case_dir, server=server, viewport=_NARROW_MOBILE, theme=theme
        ) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")
        active_theme = page.evaluate("() => document.documentElement.getAttribute('data-theme')")
        assert active_theme == theme, f"Expected theme {theme}, got {active_theme}"

        _send_message(page, "Check 320px timer and doubled text")
        phase = page.locator("[id$='-phase']").last
        expect(phase).to_contain_text("Writing your reply…", timeout=4_000)

        hint = page.locator("[data-thinking-hint]").last
        expect(hint).to_be_visible(timeout=12_000)
        rec.capture("320px_timer.png")

        timer_geom = cast(
            dict[str, float | bool],
            page.evaluate(
                """() => {
                    const row = document.querySelector('[data-thinking]');
                    const ball = row.querySelector('.ld-ball').getBoundingClientRect();
                    const phase = row.querySelector("[id$='-phase']").getBoundingClientRect();
                    const hint = row.querySelector('[data-thinking-hint]').getBoundingClientRect();
                    const phaseMidY = phase.top + phase.height / 2;
                    const hintMidY = hint.top + hint.height / 2;
                    return {
                        viewport_width: window.innerWidth,
                        ball_top: Math.round(ball.top * 10) / 10,
                        phase_top: Math.round(phase.top * 10) / 10,
                        phase_bottom: Math.round(phase.bottom * 10) / 10,
                        hint_top: Math.round(hint.top * 10) / 10,
                        hint_right: Math.round(hint.right * 10) / 10,
                        hint_wrapped: hint.top >= phase.bottom - 2,
                        mid_y_delta: Math.round(Math.abs(hintMidY - phaseMidY) * 10) / 10,
                        hint_overflows_viewport: hint.right > window.innerWidth + 1,
                    };
                }"""
            ),
        )
        if (
            timer_geom["hint_wrapped"]
            or timer_geom["hint_overflows_viewport"]
            or float(timer_geom["mid_y_delta"]) > 8.0
        ):
            defects.append(
                BaselineDefect(
                    id=f"timer-320px-alignment-{theme}",
                    summary=(
                        f"At 320 px ({theme}), elapsed hint wrapped or misaligned relative to "
                        f"phase label (wrapped={timer_geom['hint_wrapped']}, "
                        f"mid_y_delta={timer_geom['mid_y_delta']}px)."
                    ),
                    details={k: v for k, v in timer_geom.items()},
                )
            )

        # Double root font size (200% text scale) while phase label is visible.
        page.evaluate(
            """() => new Promise((resolve) => {
                document.documentElement.style.fontSize = '200%';
                requestAnimationFrame(() => requestAnimationFrame(resolve));
            })"""
        )
        rec.capture("doubled_text_phase.png")

        overflow_geom = cast(
            dict[str, float | bool],
            page.evaluate(
                """() => {
                    const phase = document.querySelector("[id$='-phase']");
                    const child = phase.querySelector('span:not(.sr-only)');
                    const pRect = phase.getBoundingClientRect();
                    const cRect = child ? child.getBoundingClientRect() : pRect;
                    return {
                        client_height: phase.clientHeight,
                        scroll_height: phase.scrollHeight,
                        client_width: phase.clientWidth,
                        scroll_width: phase.scrollWidth,
                        child_height: Math.round(cRect.height * 10) / 10,
                        container_height: Math.round(pRect.height * 10) / 10,
                        vertical_clipped:
                            phase.scrollHeight > phase.clientHeight + 1
                            || cRect.bottom > pRect.bottom + 1,
                        horizontal_clipped:
                            phase.scrollWidth > phase.clientWidth + 1
                            || cRect.right > pRect.right + 1,
                    };
                }"""
            ),
        )
        if overflow_geom["vertical_clipped"] or overflow_geom["horizontal_clipped"]:
            defects.append(
                BaselineDefect(
                    id=f"phase-overflow-200pct-{theme}",
                    summary=(
                        f"At 200% text scale ({theme}), #reply-*-phase clips phase text "
                        f"(vertical={overflow_geom['vertical_clipped']}, "
                        f"horizontal={overflow_geom['horizontal_clipped']})."
                    ),
                    details={k: v for k, v in overflow_geom.items()},
                )
            )

        server.release(gate)
        expect(page.get_by_text("Done.")).to_be_visible(timeout=5_000)

    report = ReplayCaseReport(
        case=case_name,
        metrics={
            "theme": theme,
            "timer_320px": {k: v for k, v in timer_geom.items()},
            "doubled_text_phase": {k: v for k, v in overflow_geom.items()},
        },
        screenshots=rec.screenshots,
        video=rec.video_name,
        baseline_defects=defects,
    )
    _finalize_report(report, case_name)


def test_chat_wait_replay_desktop_enter_guidance_vs_behaviour(browser: Browser) -> None:
    """AC 4: Desktop Enter guidance vs behaviour before, during, and after streaming."""
    case_name = "desktop_enter_guidance_vs_behaviour"
    case_dir = resolve_replay_dir() / case_name
    gate = asyncio.Event()
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        chitchat_after_per_call={0: gate},
        chitchat_chunks_per_call=[
            ["First ", "desktop reply."],
            ["Second ", "desktop reply."],
        ],
    )
    defects: list[BaselineDefect] = []

    with (
        start_replay_server(conversation, seed_history=True) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_DESKTOP) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/")
        guidance = page.locator("#chat-composer form span", has_text="send")
        composer = page.locator("[data-chat-input]")
        history = page.locator("#chat-history")

        # 1. Before streaming (idle, on an existing conversation): type follow-up + press Enter.
        guidance_before = guidance.is_visible()
        before_follow_up = "Before-stream follow-up"
        composer.fill(before_follow_up)
        rec.capture("before_streaming.png")
        composer.press("Enter")
        page.wait_for_timeout(300)
        submitted_before = history.get_by_text(before_follow_up).count() > 0
        if not submitted_before:
            defects.append(
                BaselineDefect(
                    id="desktop-enter-failed-before-streaming",
                    summary="Pressing Enter on desktop before streaming did not submit follow-up.",
                    details={"guidance_visible_before": guidance_before},
                )
            )
            page.locator("[data-chat-send]").click()
            expect(history.get_by_text(before_follow_up)).to_be_visible(timeout=5_000)
        expect(page.locator("[data-chat-stop]")).to_be_visible(timeout=5_000)

        # 2. During streaming: Stop is shown; type follow-up + press Enter and observe behaviour.
        guidance_during = guidance.is_visible()
        during_follow_up = "During-stream follow-up"
        composer.fill(during_follow_up)
        composer.press("Enter")
        page.wait_for_timeout(300)

        submitted_during = history.get_by_text(during_follow_up).count() > 0
        composer_value_during = composer.input_value()
        rec.capture("during_streaming.png")

        if guidance_during and not submitted_during:
            defects.append(
                BaselineDefect(
                    id="desktop-enter-guidance-during-streaming",
                    summary=(
                        "Desktop composer still displays '⏎ send' guidance while Stop is active "
                        "and pressing Enter does not submit."
                    ),
                    details={
                        "guidance_visible_during_stream": guidance_during,
                        "enter_submitted_during_stream": submitted_during,
                    },
                )
            )
        if submitted_during:
            defects.append(
                BaselineDefect(
                    id="desktop-enter-submitted-during-streaming",
                    summary="Pressing Enter submitted a follow-up while a reply was streaming.",
                    details={"guidance_visible_during_stream": guidance_during},
                )
            )
        elif composer_value_during != during_follow_up:
            defects.append(
                BaselineDefect(
                    id="desktop-composer-lost-draft-during-streaming",
                    summary=(
                        "Typed follow-up was altered or cleared after pressing Enter mid-stream."
                    ),
                    details={"expected": during_follow_up, "actual": composer_value_during},
                )
            )

        # 3. After streaming completes: check draft preservation and Enter submission.
        server.release(gate)
        expect(history.get_by_text("First desktop reply.")).to_be_visible(timeout=5_000)
        expect(page.locator("[data-chat-send]")).to_be_visible(timeout=5_000)
        guidance_after = guidance.is_visible()
        draft_preserved_after = composer.input_value() == during_follow_up
        if not draft_preserved_after:
            defects.append(
                BaselineDefect(
                    id="desktop-composer-cleared-after-streaming",
                    summary=(
                        "Typed follow-up was not preserved in composer when streaming finished."
                    ),
                    details={"expected": during_follow_up, "actual": composer.input_value()},
                )
            )
            composer.fill(during_follow_up)

        composer.focus()
        composer.press("Enter")
        page.wait_for_timeout(400)
        submitted_after = history.get_by_text(during_follow_up).count() > 0
        if not submitted_after:
            defects.append(
                BaselineDefect(
                    id="desktop-enter-failed-after-streaming",
                    summary="Pressing Enter after streaming completed did not submit follow-up.",
                    details={"guidance_visible_after": guidance_after},
                )
            )
        else:
            expect(history.get_by_text("Second desktop reply.")).to_be_visible(timeout=5_000)
        rec.capture("after_streaming.png")

    report = ReplayCaseReport(
        case=case_name,
        metrics={
            "guidance_visible_before": guidance_before,
            "guidance_visible_during": guidance_during,
            "guidance_visible_after": guidance_after,
            "submitted_before_stream": submitted_before,
            "submitted_during_stream": submitted_during,
            "draft_preserved_after_stream": draft_preserved_after,
            "submitted_after_stream": submitted_after,
        },
        screenshots=rec.screenshots,
        video=rec.video_name,
        baseline_defects=defects,
    )
    _finalize_report(report, case_name)


def test_chat_wait_replay_failure_retry_and_stop_late_events(browser: Browser) -> None:
    """AC 5: Replay failure + Retry recovery, then Stop + late SSE event check + Retry recovery."""
    case_name = "failure_retry_and_stop_late_events"
    case_dir = resolve_replay_dir() / case_name
    stop_gate = asyncio.Event()
    conversation = ScriptedConversation(
        intents=[[Intent(kind="chitchat")]],
        chitchat_outcomes=[
            LlmCallOutcome.ERROR,  # Call 0: turn 1 fails
            LlmCallOutcome.SUCCESS,  # Call 1: turn 1 retry succeeds
            LlmCallOutcome.SUCCESS,  # Call 2: turn 2 held open until Stop, then released
            LlmCallOutcome.SUCCESS,  # Call 3: turn 2 retry succeeds
        ],
        chitchat_after_per_call={2: stop_gate},
        chitchat_chunks_per_call=[
            [],
            ["Recovered ", "after error."],
            ["Late ", "event payload."],
            ["Recovered ", "after stop."],
        ],
    )
    defects: list[BaselineDefect] = []

    with (
        start_replay_server(conversation) as server,
        open_recorded_page(browser, case_dir=case_dir, server=server, viewport=_MOBILE) as rec,
    ):
        page = rec.page
        page.goto(f"{server.base_url}/c/new")

        # Turn 1: Failure -> error row + Retry + Send restored -> Retry succeeds.
        _send_message(page, "Turn 1 will fail first")
        expect(page.get_by_text("The reply didn't come through.")).to_be_visible(timeout=5_000)
        retry_btn = page.get_by_role("button", name="Retry")
        expect(retry_btn).to_be_visible()
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("turn1_failed.png")

        retry_btn.click()
        expect(page.get_by_text("Recovered after error.")).to_be_visible(timeout=5_000)
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("turn1_retry_recovered.png")

        # Turn 2: Hold stream open -> Stop -> verify Stopped row -> release late event gate.
        _send_message(page, "Turn 2 will be stopped")
        stop_btn = page.locator("[data-chat-stop]")
        expect(stop_btn).to_be_visible(timeout=5_000)
        expect(page.locator("[id$='-phase']").last).to_contain_text(
            "Writing your reply…", timeout=5_000
        )
        stop_btn.click()

        stopped_row = page.locator("[id^='reply-']", has_text="Stopped").last
        expect(stopped_row).to_be_visible(timeout=5_000)
        stopped_row_id = stopped_row.get_attribute("id")
        assert stopped_row_id is not None, "Expected stopped reply row to keep its #reply-<id>."
        turn2_retry = page.get_by_role("button", name="Retry")
        expect(turn2_retry).to_be_visible()
        expect(page.locator("[data-chat-send]")).to_be_visible()
        rec.capture("turn2_stopped.png")

        # 1) Release the server-side gate after Stop to confirm the cancelled stream does not
        # revive the stopped row, and 2) actively dispatch a late SSE partial event targeting
        # `#reply-<id>` to verify the stopped row has no live SSE consumer attached.
        server.release(stop_gate)
        late_partial = (
            f'<template hx type="partial" hx-target="#{stopped_row_id}" hx-swap="innerHTML">'
            '<div class="chat-message"><p>Late event payload.</p></div>'
            "</template>"
        )
        late_event_dispatched = bool(
            page.evaluate(
                """([rowId, data]) => {
                    const row = document.getElementById(rowId);
                    if (!row) return false;
                    const evt = new CustomEvent("htmx:sse:message", {
                        bubbles: true,
                        detail: { data },
                    });
                    row.dispatchEvent(evt);
                    return true;
                }""",
                [stopped_row_id, late_partial],
            )
        )
        assert late_event_dispatched, "Expected stopped reply row in DOM for late-event probe."
        page.wait_for_timeout(450)
        late_payload_visible = page.get_by_text("Late event payload.").count() > 0
        stopped_row_intact = stopped_row.get_by_text("Stopped").count() > 0
        revived = late_payload_visible or not stopped_row_intact
        rec.capture("turn2_after_late_event.png")

        if late_payload_visible:
            defects.append(
                BaselineDefect(
                    id="stop-revived-by-late-sse-event",
                    summary=(
                        "Late SSE event after Stop revived or overwrote the stopped reply row."
                    ),
                    details={
                        "late_payload_visible": late_payload_visible,
                        "stopped_row_intact": stopped_row_intact,
                    },
                )
            )
        elif not stopped_row_intact:
            defects.append(
                BaselineDefect(
                    id="stopped-row-disappeared-after-stop",
                    summary="Stopped reply row disappeared after Stop without late payload.",
                    details={"stopped_row_intact": stopped_row_intact},
                )
            )
        else:
            turn2_retry.click()
            expect(page.get_by_text("Recovered after stop.")).to_be_visible(timeout=5_000)
            expect(page.locator("[data-chat-send]")).to_be_visible()
            rec.capture("turn2_retry_recovered.png")

    report = ReplayCaseReport(
        case=case_name,
        metrics={
            "turn1_recovered": True,
            "late_event_dispatched": late_event_dispatched,
            "late_payload_visible": late_payload_visible,
            "stopped_row_intact": stopped_row_intact,
            "stopped_row_revived_by_late_event": revived,
            "closed_streams": conversation.closed_streams,
        },
        screenshots=rec.screenshots,
        video=rec.video_name,
        baseline_defects=defects,
    )
    _finalize_report(report, case_name)
