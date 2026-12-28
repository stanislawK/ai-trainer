"""Assistant chat Markdown rendering and XSS safety (ticket #1004)."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from markupsafe import Markup

from ai_trainer.web.templating import build_templates
from tests.unit.test_chat_cards_liquid_glass import _Element, _Elements

_MESSAGE_ID = UUID("00000000-0000-4000-8000-000000001004")


def _render(template: str, **context: object) -> str:
    env = build_templates().env
    env.globals["reply_glyph"] = lambda sports: "app-mark"
    env.globals["failed_draft_sport"] = lambda message: None
    return env.get_template(template).render(**context)


def _markdown(text: str) -> Markup:
    result = build_templates().env.filters["markdown"](text)
    assert isinstance(result, Markup)
    return result


def _message(role: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(id=_MESSAGE_ID, role=role, text=text, sports=[], sources=())


def _elements(html: str) -> list[_Element]:
    return _Elements(html).elements


def test_renders_bold_italic_code_and_lists_as_semantic_html() -> None:
    text = (
        "Warm up with **easy problems** and *light mobility*.\n\n"
        "- Do `10 min` of traversal\n"
        "* Keep rests short\n\n"
        "1. First *easy* boulder\n"
        "2. Second **moderate** boulder"
    )

    rendered = str(_markdown(text))
    expected = (
        "<p>Warm up with <strong>easy problems</strong> and <em>light mobility</em>.</p>"
        "<ul><li>Do <code>10 min</code> of traversal</li><li>Keep rests short</li></ul>"
        "<ol><li>First <em>easy</em> boulder</li>"
        "<li>Second <strong>moderate</strong> boulder</li></ol>"
    )
    assert rendered == expected
    assert 'class="' not in rendered

    html = _render(
        "partials/chat/message.html",
        message=_message("assistant", text),
        draft_cards={},
        choice_cards={},
    )
    elements = _elements(html)
    (wrapper,) = [e for e in elements if e.tag == "div" and "max-w-[65ch]" in e.classes]
    assert {
        "[&_ul]:list-disc",
        "[&_ol]:list-decimal",
        "[&_code]:bg-base-content/10",
        "[&_code]:font-mono",
    } <= wrapper.classes
    assert any(e.tag == "strong" for e in wrapper.descendants)
    assert any(e.tag == "em" for e in wrapper.descendants)
    assert any(e.tag == "code" for e in wrapper.descendants)
    assert any(e.tag == "ul" for e in wrapper.descendants)
    assert any(e.tag == "ol" for e in wrapper.descendants)


@pytest.mark.parametrize(
    ("payload", "expected_fragment"),
    [
        ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        ('<img src=x onerror="alert(1)">', "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;"),
        ("[x](javascript:alert(1))", "[x](javascript:alert(1))"),
        ("**<script>x</script>**", "<strong>&lt;script&gt;x&lt;/script&gt;</strong>"),
        ("`<img onerror=1>`", "<code>&lt;img onerror=1&gt;</code>"),
    ],
    ids=["script-tag", "img-onerror", "javascript-link", "bold-script", "code-img"],
)
def test_escapes_raw_html_and_xss_payloads(payload: str, expected_fragment: str) -> None:
    rendered = str(_markdown(payload))

    assert "<script" not in rendered
    assert "<img" not in rendered
    assert "<a " not in rendered
    assert expected_fragment in rendered

    html = _render(
        "partials/chat/message.html",
        message=_message("assistant", payload),
        draft_cards={},
        choice_cards={},
    )
    assert "<script" not in html
    assert "<img" not in html
    assert expected_fragment in html


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5 * 3", "<p>5 * 3</p>"),
        ("5 * 3 * 2", "<p>5 * 3 * 2</p>"),
        ("lone **", "<p>lone **</p>"),
        ("**unclosed", "<p>**unclosed</p>"),
        ("*unclosed", "<p>*unclosed</p>"),
        ("`unclosed", "<p>`unclosed</p>"),
        ("** **", "<p>** **</p>"),
        ("`*literal* **bold**`", "<p><code>*literal* **bold**</code></p>"),
        ("***bold italic***", "<p><strong><em>bold italic</em></strong></p>"),
        ("**a*b** and **c*d**", "<p><strong>a*b</strong> and <strong>c*d</strong></p>"),
        ("*a **b* c**", "<p>*a <strong>b* c</strong></p>"),
        ("line 1\r\nline 2", "<p>line 1\nline 2</p>"),
        ("", ""),
        ("   ", ""),
    ],
    ids=[
        "multiply-spaces",
        "chained-multiply",
        "lone-double-star",
        "unclosed-bold",
        "unclosed-italic",
        "unclosed-code",
        "spaced-bold",
        "markers-inside-code",
        "bold-italic-triple-star",
        "two-bold-spans-with-star",
        "overlapping-emphasis-markers",
        "crlf-paragraph",
        "empty",
        "whitespace",
    ],
)
def test_literal_and_unclosed_markers_stay_plain_text(text: str, expected: str) -> None:
    assert str(_markdown(text)) == expected


def test_user_messages_remain_literal_plain_text() -> None:
    text = "**bold** and *italic* and `code`\n- item\n1. step"

    user_html = _render(
        "partials/chat/message.html",
        message=_message("user", text),
        draft_cards={},
        choice_cards={},
    )
    assistant_html = _render(
        "partials/chat/message.html",
        message=_message("assistant", text),
        draft_cards={},
        choice_cards={},
    )

    assert text in user_html
    for tag in ("<strong>", "<em>", "<code>", "<ul>", "<ol>", "<li>"):
        assert tag not in user_html
        assert tag in assistant_html


def test_reply_done_and_reply_saved_match_thread_rendering() -> None:
    assistant = _message(
        "assistant",
        "Good session.\n\n- Keep **protein** steady\n1. Log `recovery` tomorrow",
    )
    context = {
        "message_id": _MESSAGE_ID,
        "messages": [assistant],
        "draft_cards": {},
        "choice_cards": {},
    }

    done_html = _render("partials/chat/reply_done.html", **context)
    saved_html = _render("partials/chat/reply_saved.html", **context)
    index_html = _render(
        "partials/chat/index.html",
        history=[assistant],
        draft_cards={},
        choice_cards={},
        conversation_id=None,
        error=None,
        max_length=4000,
        text="",
        part_of_day="morning",
        first_name=None,
        list_oob=False,
    )

    expected_fragment = (
        "<p>Good session.</p>"
        "<ul><li>Keep <strong>protein</strong> steady</li></ul>"
        "<ol><li>Log <code>recovery</code> tomorrow</li></ol>"
    )
    assert expected_fragment in done_html
    assert expected_fragment in saved_html
    assert expected_fragment in index_html


def test_assistant_reply_wraps_within_65ch() -> None:
    text = "Intro with **bold** and `code`.\n\n- Item one\n- Item two"
    plain_html = _render(
        "partials/chat/message.html",
        message=_message("assistant", text),
        draft_cards={},
        choice_cards={},
    )
    plain_elements = _elements(plain_html)
    (wrapper,) = [e for e in plain_elements if e.tag == "div" and "max-w-[65ch]" in e.classes]
    assert {
        "min-w-0",
        "max-w-[65ch]",
        "text-[16px]",
        "leading-6",
        "break-words",
        "flex",
        "flex-col",
        "gap-2",
        "[&_p]:whitespace-pre-wrap",
    } <= wrapper.classes
    assert not [e for e in plain_elements if e.tag == "p" and "max-w-[65ch]" in e.classes]

    card = SimpleNamespace(
        names_first=False,
        named=(),
        template="partials/chat/draft_removed.html",
        draft=SimpleNamespace(id=_MESSAGE_ID),
    )
    draft_html = _render(
        "partials/chat/message.html",
        message=_message("assistant", text),
        draft_cards={_MESSAGE_ID: [card]},
        choice_cards={},
    )
    draft_elements = _elements(draft_html)
    (intro,) = [e for e in draft_elements if e.tag == "div" and "pl-9" in e.classes]
    assert {"min-w-0", "max-w-[65ch]", "pl-9", "break-words"} <= intro.classes
    assert "<strong>bold</strong>" in draft_html
