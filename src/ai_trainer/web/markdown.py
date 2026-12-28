"""Zero-dependency allowlist Markdown renderer for assistant chat replies (ticket #1004)."""

import re

from markupsafe import Markup, escape

_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_BOLD_ITALIC_RE = re.compile(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*")
_BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?=\S)([^*\n]+?)(?<=\S)\*(?!\*)")
_BULLET_RE = re.compile(r"^(?:-|\*) (.+)$")
_NUMBERED_RE = re.compile(r"^\d+\. (.+)$")


def _format_bold_and_italic(text: str) -> str:
    parts = _BOLD_RE.split(text)
    return "".join(
        f"<strong>{_ITALIC_RE.sub(r'<em>\1</em>', part)}</strong>"
        if index % 2
        else _ITALIC_RE.sub(r"<em>\1</em>", part)
        for index, part in enumerate(parts)
    )


def _format_emphasis(text: str) -> str:
    parts = _BOLD_ITALIC_RE.split(text)
    return "".join(
        f"<strong><em>{part}</em></strong>" if index % 2 else _format_bold_and_italic(part)
        for index, part in enumerate(parts)
    )


def _format_inline(text: str) -> str:
    segments = _CODE_SPAN_RE.split(text)
    return "".join(
        f"<code>{segment}</code>" if index % 2 else _format_emphasis(segment)
        for index, segment in enumerate(segments)
    )


def _classify_line(line: str) -> tuple[str, str]:
    if not line.strip():
        return "blank", ""
    if bullet := _BULLET_RE.match(line):
        return "ul", bullet.group(1)
    if numbered := _NUMBERED_RE.match(line):
        return "ol", numbered.group(1)
    return "p", line


def _flush_block(kind: str, lines: list[str]) -> str:
    if kind == "p":
        body = "\n".join(_format_inline(line) for line in lines)
        return f"<p>{body}</p>"
    items = "".join(f"<li>{_format_inline(line)}</li>" for line in lines)
    return f"<{kind}>{items}</{kind}>"


def render_markdown(text: str) -> Markup:
    """Render a safe, allowlisted Markdown subset as pure semantic HTML Markup."""
    escaped = str(escape(text)).replace("\r\n", "\n")
    blocks: list[str] = []
    current_kind = "blank"
    current_lines: list[str] = []

    for line in escaped.split("\n"):
        kind, content = _classify_line(line)
        if kind != current_kind and current_lines:
            blocks.append(_flush_block(current_kind, current_lines))
            current_lines = []
        current_kind = kind
        if kind != "blank":
            current_lines.append(content)

    if current_lines:
        blocks.append(_flush_block(current_kind, current_lines))
    return Markup("".join(blocks))
