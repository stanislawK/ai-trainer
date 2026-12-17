"""Mobile chat bottom-anchoring behavior (#747): viewport interactive-widget, tab return
(`visibilitychange` / `pageshow`), virtual keyboard (`visualViewport` resize) and input focus
while anchored, re-anchoring on send/reply, and preserving position when scrolled up."""

from playwright.sync_api import Locator, Page, Request, Route, expect

from tests.e2e.conftest import BASE_URL

_ANCHOR_THRESHOLD_PX = 24


def _settle_frames(page: Page) -> None:
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def _open_long_chat_at_bottom(page: Page) -> Locator:
    page.goto(f"{BASE_URL}/c/new")
    expect(page.locator("[data-chat-input]")).to_be_visible()
    page.evaluate(
        """() => {
            const history = document.querySelector("#chat-history");
            const spacer = document.createElement("div");
            spacer.style.height = "4000px";
            history.appendChild(spacer);
            const latest = document.createElement("div");
            latest.className = "chat-message";
            latest.setAttribute("data-test-latest", "true");
            latest.textContent = "Latest message in thread";
            history.appendChild(latest);
            window.scrollTo(0, document.documentElement.scrollHeight);
        }"""
    )
    _settle_frames(page)
    return page.locator("[data-test-latest]")


def _is_at_bottom(page: Page) -> bool:
    return bool(
        page.evaluate(
            "(threshold) => window.scrollY + window.innerHeight"
            " >= document.documentElement.scrollHeight - threshold",
            _ANCHOR_THRESHOLD_PX,
        )
    )


def _set_visibility(page: Page, state: str, *, event_name: str = "visibilitychange") -> None:
    page.evaluate(
        """([state, eventName]) => {
            Object.defineProperty(document, "visibilityState", {
                configurable: true,
                get: () => state,
            });
            if (eventName === "pageshow") {
                window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
            } else {
                document.dispatchEvent(new Event("visibilitychange"));
            }
        }""",
        [state, event_name],
    )


def test_viewport_meta_has_interactive_widget(signed_in_page: Page) -> None:
    signed_in_page.goto(f"{BASE_URL}/")
    content = signed_in_page.locator('meta[name="viewport"]').get_attribute("content")
    assert content is not None
    parts = {part.strip() for part in content.split(",")}
    assert "width=device-width" in parts
    assert "initial-scale=1" in parts
    assert "viewport-fit=cover" in parts
    assert "interactive-widget=resizes-content" in parts


def test_returning_to_tab_while_anchored_keeps_composer_in_view(signed_in_page: Page) -> None:
    latest = _open_long_chat_at_bottom(signed_in_page)
    composer = signed_in_page.locator("#chat-composer")
    assert _is_at_bottom(signed_in_page)

    _set_visibility(signed_in_page, "hidden")
    signed_in_page.evaluate("window.scrollTo(0, 150)")
    assert signed_in_page.evaluate("window.scrollY") < 300

    _set_visibility(signed_in_page, "visible")
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "visibilitychange return did not scroll back to bottom"
    expect(composer).to_be_in_viewport()
    expect(latest).to_be_in_viewport()

    _set_visibility(signed_in_page, "hidden")
    signed_in_page.evaluate("window.scrollTo(0, 150)")
    _set_visibility(signed_in_page, "visible", event_name="pageshow")
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "pageshow return did not scroll back to bottom"
    expect(composer).to_be_in_viewport()
    expect(latest).to_be_in_viewport()


def test_focus_and_viewport_resize_while_anchored_keeps_bottom(signed_in_page: Page) -> None:
    latest = _open_long_chat_at_bottom(signed_in_page)
    composer = signed_in_page.locator("#chat-composer")
    chat_input = signed_in_page.locator("[data-chat-input]")

    chat_input.focus()
    signed_in_page.set_viewport_size({"width": 390, "height": 500})
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "thread left above bottom when keyboard opened"
    expect(composer).to_be_in_viewport()
    expect(latest).to_be_in_viewport()

    signed_in_page.set_viewport_size({"width": 390, "height": 844})
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "thread left unanchored when keyboard closed"
    expect(composer).to_be_in_viewport()
    expect(latest).to_be_in_viewport()


def test_sending_message_and_reply_reanchor_to_bottom(signed_in_page: Page) -> None:
    def fake_reply(route: Route, request: Request) -> None:
        message_id = request.url.rstrip("/").split("/")[-2]
        body = (
            f'data: <template hx type="partial" hx-target="#reply-{message_id}"'
            ' hx-swap="innerHTML">'
            '<div class="chat-message flex gap-2.5" data-test-reply>'
            '<p class="min-w-0 max-w-[65ch] text-[16px] leading-6">Nice session today!</p>'
            "</div></template>\n"
            'data: <template hx type="partial" hx-target="#chat-action" hx-swap="outerHTML">'
            '<span id="chat-action" class="contents">'
            '<button type="submit" class="lg lg-tinted lg-icon" aria-label="Send"'
            " disabled data-chat-send>Send</button>"
            "</span></template>\n\n"
        )
        route.fulfill(status=200, body=body, content_type="text/event-stream")

    signed_in_page.route("**/messages/*/reply", fake_reply)
    _open_long_chat_at_bottom(signed_in_page)

    signed_in_page.evaluate("window.scrollTo(0, 300)")
    _settle_frames(signed_in_page)
    assert signed_in_page.evaluate("window.scrollY") < 500

    signed_in_page.locator("[data-chat-input]").fill("Hello coach")
    signed_in_page.get_by_role("button", name="Send").click()

    reply = signed_in_page.locator("[data-test-reply]")
    expect(reply).to_be_visible()
    expect(signed_in_page.get_by_role("button", name="Send")).to_be_visible()
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "send/reply did not scroll thread to bottom"
    expect(reply).to_be_in_viewport()
    expect(signed_in_page.locator("#chat-composer")).to_be_in_viewport()

    signed_in_page.set_viewport_size({"width": 390, "height": 500})
    _settle_frames(signed_in_page)

    assert _is_at_bottom(signed_in_page), "thread did not stay re-anchored on resize after reply"
    expect(reply).to_be_in_viewport()
    expect(signed_in_page.locator("#chat-composer")).to_be_in_viewport()


def test_returning_to_tab_when_scrolled_up_preserves_position(signed_in_page: Page) -> None:
    _open_long_chat_at_bottom(signed_in_page)

    signed_in_page.evaluate("window.scrollTo(0, 400)")
    _settle_frames(signed_in_page)
    before_y = signed_in_page.evaluate("window.scrollY")
    assert 390 <= before_y <= 410

    _set_visibility(signed_in_page, "hidden")
    _set_visibility(signed_in_page, "visible")
    _set_visibility(signed_in_page, "visible", event_name="pageshow")
    _settle_frames(signed_in_page)

    after_y = signed_in_page.evaluate("window.scrollY")
    assert abs(after_y - before_y) <= 2, f"scroll jumped from {before_y} to {after_y}"
