"""Local Design Studio server, Tailwind CSS builder and parity image stitcher (ADR-0019).

Run via `make design-studio` / `make design-studio-css` or:
  uv run python -m scripts.design_studio serve [--host 127.0.0.1] [--port 8010] [--root <path>]
  uv run python -m scripts.design_studio build-css [--root <path>]
  uv run python -m scripts.design_studio stitch <parity_dir> [--json]
"""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import parse_qs, quote, unquote, urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import Browser, ConsoleMessage, Page, Response, Route, sync_playwright
from playwright.sync_api import Error as PlaywrightError

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8010

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_PARITY_PNG_RE = re.compile(
    r"^(?P<prefix>.+)-(?P<kind>mock|app)-(?P<viewport>[^-]+)"
    r"-(?P<theme>(?:trainer-)?(?:dark|light)|[^-]+)\.png$"
)
_OPTIONS_FILENAMES = frozenset(
    {
        "Draft Card v2.dc.html",
        "Loader v2.dc.html",
        "Conversation list v2.dc.html",
    }
)
_CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".md": "text/markdown; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}
_HEADER_HEIGHT = 32
_DIVIDER_WIDTH = 2
_HEADER_BG = (24, 28, 36)
_HEADER_TEXT = (238, 242, 246)
_DIVIDER_COLOR = (90, 102, 120)
_PAD_BG = (18, 21, 26)
_PROBE_LIST_KEYS = ("probes", "checks", "results", "rows", "items")


class CommandRunner(Protocol):
    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]: ...


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    content_type: str
    body: bytes


@dataclass(frozen=True, slots=True)
class ParityPair:
    prefix: str
    viewport: str
    theme: str
    mock_path: Path
    app_path: Path

    @property
    def label(self) -> str:
        return f"{self.prefix} · {self.viewport} · {self.theme}"

    @property
    def compare_filename(self) -> str:
        return f"{self.prefix}-compare-{self.viewport}-{self.theme}.png"


@dataclass(frozen=True, slots=True)
class ArchiveItem:
    project: str
    filename: str

    @property
    def relpath(self) -> str:
        return f"{self.project}/{self.filename}"


@dataclass(frozen=True, slots=True)
class ParityReviewItem:
    issue: str
    png_count: int
    pair_count: int


def default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _run_subprocess(
    args: Sequence[str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            list(args), returncode=127, stdout="", stderr=f"{args[0]}: command not found"
        )


def _is_safe_segment(segment: str) -> bool:
    return (
        bool(segment) and segment not in {".", ".."} and bool(_SAFE_SEGMENT_RE.fullmatch(segment))
    )


def _safe_resolve(base: Path, relpath: str) -> Path | None:
    if not relpath or "\x00" in relpath or relpath.startswith("/") or "\\" in relpath:
        return None
    if not base.is_dir():
        return None
    base_resolved = base.resolve()
    candidate = (base_resolved / relpath).resolve()
    if not candidate.is_relative_to(base_resolved) or not candidate.is_file():
        return None
    return candidate


def _content_type(path: Path) -> str:
    if path.name.endswith(".dc.html"):
        return "text/html; charset=utf-8"
    suffix = path.suffix.lower()
    if suffix in _CONTENT_TYPES:
        return _CONTENT_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _encode_relpath(relpath: str) -> str:
    return "/".join(quote(part, safe="") for part in relpath.split("/"))


def _is_options_file(filename: str) -> bool:
    return "options" in filename.lower() or filename in _OPTIONS_FILENAMES


# --- Parity pairing & Pillow stitching --------------------------------------------------------


def find_parity_pairs(parity_dir: Path) -> list[ParityPair]:
    """Match `<prefix>-mock-<viewport>-<theme>.png` with its `-app-` counterpart."""
    if not parity_dir.is_dir():
        return []
    mocks: dict[tuple[str, str, str], Path] = {}
    apps: dict[tuple[str, str, str], Path] = {}
    for entry in sorted(parity_dir.iterdir()):
        if not entry.is_file():
            continue
        match = _PARITY_PNG_RE.fullmatch(entry.name)
        if match is None:
            continue
        key = (match.group("prefix"), match.group("viewport"), match.group("theme"))
        if match.group("kind") == "mock":
            mocks[key] = entry
        else:
            apps[key] = entry
    return [
        ParityPair(
            prefix=key[0],
            viewport=key[1],
            theme=key[2],
            mock_path=mocks[key],
            app_path=apps[key],
        )
        for key in sorted(mocks.keys() & apps.keys())
    ]


def stitch_pair(pair: ParityPair, *, output_dir: Path) -> Path:
    """Create a labeled side-by-side comparison PNG for one mock/app pair."""
    with Image.open(pair.mock_path) as raw_mock, Image.open(pair.app_path) as raw_app:
        mock_img = raw_mock.convert("RGB")
        app_img = raw_app.convert("RGB")

    width = mock_img.width + _DIVIDER_WIDTH + app_img.width
    body_height = max(mock_img.height, app_img.height)
    canvas = Image.new("RGB", (width, _HEADER_HEIGHT + body_height), _PAD_BG)
    canvas.paste(mock_img, (0, _HEADER_HEIGHT))
    canvas.paste(app_img, (mock_img.width + _DIVIDER_WIDTH, _HEADER_HEIGHT))

    draw = ImageDraw.Draw(canvas)
    draw.rectangle([(0, 0), (width - 1, _HEADER_HEIGHT - 1)], fill=_HEADER_BG)
    divider_x = mock_img.width
    draw.rectangle(
        [(divider_x, 0), (divider_x + _DIVIDER_WIDTH - 1, _HEADER_HEIGHT + body_height - 1)],
        fill=_DIVIDER_COLOR,
    )
    draw.text((10, 10), "DESIGN (Mock)", fill=_HEADER_TEXT)
    draw.text((divider_x + _DIVIDER_WIDTH + 10, 10), "IMPLEMENTATION (App)", fill=_HEADER_TEXT)

    out_path = output_dir / pair.compare_filename
    canvas.save(out_path, format="PNG")
    return out_path


def stitch_parity_dir(parity_dir: Path, *, as_json: bool = False) -> int:
    """Stitch every matched mock/app PNG pair inside `parity_dir`."""
    if not parity_dir.is_dir():
        print(f"design-studio: parity directory not found: {parity_dir}", file=sys.stderr)
        return 1
    pairs = find_parity_pairs(parity_dir)
    if not pairs:
        if as_json:
            print("[]")
        else:
            print(f"design-studio: no matched mock/app PNG pairs found in {parity_dir}")
        return 0
    written = [stitch_pair(pair, output_dir=parity_dir) for pair in pairs]
    if as_json:
        print(json.dumps([str(path) for path in written]))
    else:
        for path in written:
            print(path)
    return 0


# --- Standalone Tailwind CSS build ------------------------------------------------------------


def studio_input_css(root: Path, build_dir: Path) -> str:
    """Build `.designs/_build/studio-input.css` scanning mocks and Jinja templates."""
    build_resolved = build_dir.resolve()
    mocks_rel = Path(os.path.relpath((root / "docs/design/mocks").resolve(), build_resolved))
    templates_rel = Path(
        os.path.relpath((root / "src/ai_trainer/web/templates").resolve(), build_resolved)
    )
    return "\n".join(
        [
            "/* Generated by scripts/design_studio.py — do not edit by hand. */",
            '@import "tailwindcss" source(none);',
            '@plugin "./daisyui.js" {',
            "  themes: false;",
            "}",
            f'@source "{mocks_rel.as_posix()}";',
            f'@source "{templates_rel.as_posix()}";',
            '@import "./theme.css";',
            '@import "./glass.css";',
            "@custom-variant dark "
            "(&:where([data-theme=trainer-dark], [data-theme=trainer-dark] *));",
            "",
        ]
    )


def _ensure_css_tools(
    root: Path, *, tools_dir: Path, build_dir: Path, run: CommandRunner
) -> str | None:
    tailwind_bin = tools_dir / "tailwindcss"
    daisy_js = build_dir / "daisyui.js"
    daisy_theme_js = build_dir / "daisyui-theme.js"
    if tailwind_bin.is_file() and daisy_js.is_file() and daisy_theme_js.is_file():
        return None
    versions_sh = root / "scripts" / "css_versions.sh"
    tools_sh = root / "scripts" / "css_tools.sh"
    if not versions_sh.is_file() or not tools_sh.is_file():
        return "scripts/css_versions.sh or scripts/css_tools.sh is missing"
    tools_dir.mkdir(parents=True, exist_ok=True)
    fetch_cmd = [
        "bash",
        "-c",
        'set -euo pipefail; source "$1"; source "$2"; fetch_css_tools "$3" "$4"',
        "_",
        str(versions_sh),
        str(tools_sh),
        str(tools_dir),
        str(build_dir),
    ]
    result = run(fetch_cmd, cwd=root)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"exit {result.returncode}"
        return f"failed to fetch Tailwind/daisyUI tools: {detail}"
    if not tailwind_bin.is_file():
        return f"Tailwind CLI not found after fetch at {tailwind_bin}"
    return None


def build_css(root: Path, *, run: CommandRunner = _run_subprocess) -> int:
    """Compile `.designs/_build/studio.css` using the repo's standalone Tailwind CLI."""
    css_src = root / "src" / "ai_trainer" / "web" / "static" / "css"
    theme_css = css_src / "theme.css"
    glass_css = css_src / "glass.css"
    if not theme_css.is_file() or not glass_css.is_file():
        print(
            f"design-studio: missing theme.css or glass.css under {css_src}",
            file=sys.stderr,
        )
        return 1

    build_dir = root / ".designs" / "_build"
    tools_dir = build_dir / "tools"
    build_dir.mkdir(parents=True, exist_ok=True)

    fetch_error = _ensure_css_tools(root, tools_dir=tools_dir, build_dir=build_dir, run=run)
    if fetch_error is not None:
        print(f"design-studio: {fetch_error}", file=sys.stderr)
        return 1

    shutil.copy2(theme_css, build_dir / "theme.css")
    shutil.copy2(glass_css, build_dir / "glass.css")
    input_css = build_dir / "studio-input.css"
    output_css = build_dir / "studio.css"
    input_css.write_text(studio_input_css(root, build_dir), encoding="utf-8")

    compile_cmd = [
        str(tools_dir / "tailwindcss"),
        "-i",
        str(input_css),
        "-o",
        str(output_css),
        "--minify",
    ]
    result = run(compile_cmd, cwd=root)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"exit {result.returncode}"
        print(f"design-studio: Tailwind CSS build failed: {detail}", file=sys.stderr)
        return 1
    print(f"design-studio: compiled {output_css}")
    return 0


# --- Dashboard & comparison page rendering ----------------------------------------------------


def _list_mocks(root: Path) -> list[str]:
    mocks_dir = root / "docs" / "design" / "mocks"
    if not mocks_dir.is_dir():
        return []
    return sorted(
        path.relative_to(mocks_dir).as_posix()
        for path in mocks_dir.rglob("*.html")
        if path.is_file()
    )


def _list_archive_groups(root: Path) -> tuple[list[ArchiveItem], list[ArchiveItem]]:
    archive_root = root / ".designs" / "claude-archive"
    active: list[ArchiveItem] = []
    options: list[ArchiveItem] = []
    for project in ("design-system", "screens"):
        project_dir = archive_root / project
        if not project_dir.is_dir():
            continue
        for entry in sorted(project_dir.glob("*.dc.html")):
            if not entry.is_file():
                continue
            item = ArchiveItem(project=project, filename=entry.name)
            if _is_options_file(entry.name):
                options.append(item)
            else:
                active.append(item)
    active.sort(key=lambda item: (item.filename.lower(), item.project))
    options.sort(key=lambda item: (item.filename.lower(), item.project))
    return active, options


def _parity_sort_key(issue: str) -> tuple[int, int, str]:
    return (0, int(issue), issue) if issue.isdigit() else (1, 0, issue)


def _list_parity_reviews(root: Path) -> list[ParityReviewItem]:
    acceptance_dir = root / ".acceptance"
    if not acceptance_dir.is_dir():
        return []
    items: list[ParityReviewItem] = []
    for entry in acceptance_dir.iterdir():
        parity_dir = entry / "parity"
        if not entry.is_dir() or not _is_safe_segment(entry.name) or not parity_dir.is_dir():
            continue
        pngs = [p for p in parity_dir.glob("*.png") if p.is_file()]
        if not pngs:
            continue
        items.append(
            ParityReviewItem(
                issue=entry.name,
                png_count=len(pngs),
                pair_count=len(find_parity_pairs(parity_dir)),
            )
        )
    items.sort(key=lambda item: _parity_sort_key(item.issue))
    return items


def _render_archive_list(items: Sequence[ArchiveItem], empty_label: str) -> str:
    if not items:
        return f'<p class="empty">{html.escape(empty_label)}</p>'
    rows: list[str] = []
    for item in items:
        encoded = _encode_relpath(item.relpath)
        title = html.escape(item.filename.removesuffix(".dc.html"))
        project = html.escape(item.project)
        rows.append(
            f'<li><a class="item-link" href="/archive/{encoded}?theme=dark">'
            f'<span class="item-name">{title}</span>'
            f'<span class="pill">{project}</span></a>'
            f'<a class="sub-link" href="/archive/{encoded}" '
            'title="Open light canvas">light</a></li>'
        )
    return '<ul class="item-list">' + "".join(rows) + "</ul>"


def _render_mocks_list(mocks: Sequence[str]) -> str:
    if not mocks:
        return (
            '<p class="empty">No local mocks in <code>docs/design/mocks/</code> yet. '
            "See <code>docs/design/mocks/README.md</code>.</p>"
        )
    rows = [
        f'<li><a class="item-link" href="/mocks/{_encode_relpath(rel)}">'
        f'<span class="item-name">{html.escape(rel)}</span>'
        '<span class="pill">mock</span></a></li>'
        for rel in mocks
    ]
    return '<ul class="item-list">' + "".join(rows) + "</ul>"


def _render_parity_list(reviews: Sequence[ParityReviewItem]) -> str:
    if not reviews:
        return (
            '<p class="empty">No parity reviews found under '
            "<code>.acceptance/&lt;issue&gt;/parity/</code>.</p>"
        )
    rows = [
        f'<li><a class="item-link" href="/compare/{quote(item.issue, safe="")}">'
        f'<span class="item-name">Issue #{html.escape(item.issue)}</span>'
        f'<span class="pill">{item.pair_count} pairs · {item.png_count} PNGs</span></a></li>'
        for item in reviews
    ]
    return '<ul class="item-list">' + "".join(rows) + "</ul>"


_STUDIO_BASE_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0; font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: radial-gradient(circle at 20% 0%, #192638 0%, #0d121a 55%, #090c11 100%);
  color: #eef2f6; min-height: 100vh; line-height: 1.5;
}
.shell { max-width: 1120px; margin: 0 auto; padding: 28px 20px 64px; }
header {
  display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between;
  gap: 12px; margin-bottom: 24px; border-bottom: 1px solid rgba(255,255,255,0.09);
  padding-bottom: 16px;
}
h1 { margin: 0; font-size: 1.5rem; font-weight: 650; letter-spacing: -0.01em; }
h2 { margin: 0 0 12px; font-size: 1.05rem; font-weight: 600; color: #dbe7f5; }
h3 {
  margin: 16px 0 8px; font-size: 0.85rem; text-transform: uppercase;
  letter-spacing: 0.06em; color: #8fa6c2;
}
.meta { color: #94a8c0; font-size: 0.875rem; }
.card {
  background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.09);
  border-radius: 18px; padding: 18px 20px; margin-bottom: 18px;
}
.item-list {
  list-style: none; padding: 0; margin: 0; display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 8px;
}
.item-list li {
  display: flex; align-items: center; gap: 6px;
  background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07);
  border-radius: 12px;
}
.item-list li:hover {
  border-color: rgba(114, 184, 248, 0.45); background: rgba(114,184,248,0.07);
}
.item-link {
  flex: 1; min-width: 0; display: flex; align-items: center; justify-content: space-between;
  gap: 8px; padding: 9px 12px; color: #eef2f6; text-decoration: none; font-size: 0.9rem;
}
.item-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sub-link {
  padding: 4px 8px; margin-right: 6px; font-size: 0.75rem; color: #94a8c0;
  text-decoration: none; border-radius: 8px; border: 1px solid rgba(255,255,255,0.1);
}
.sub-link:hover { color: #eef2f6; border-color: rgba(255,255,255,0.28); }
.pill {
  flex: none; font-size: 0.72rem; padding: 2px 8px; border-radius: 999px;
  background: rgba(114,184,248,0.14); color: #a9d4ff;
}
.empty { margin: 4px 0; color: #8fa6c2; font-size: 0.9rem; }
code {
  background: rgba(255,255,255,0.08); padding: 1px 6px; border-radius: 6px; font-size: 0.85em;
}
a.btn {
  display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border-radius: 999px;
  border: 1px solid rgba(255,255,255,0.16); color: #eef2f6; text-decoration: none;
  font-size: 0.85rem;
}
a.btn:hover { border-color: rgba(114,184,248,0.6); }
"""


def render_dashboard(root: Path) -> str:
    """Render the dark-default Design Studio dashboard HTML."""
    mocks = _list_mocks(root)
    active_archive, options_archive = _list_archive_groups(root)
    reviews = _list_parity_reviews(root)
    css_status = (
        "compiled (.designs/_build/studio.css)"
        if (root / ".designs" / "_build" / "studio.css").is_file()
        else "fallback (src/ai_trainer/web/static/css/app.css)"
    )
    return (
        "<!doctype html>\n"
        '<html lang="en" data-theme="trainer-dark">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>ai-trainer · Design Studio</title>\n"
        f"  <style>{_STUDIO_BASE_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '  <main class="shell">\n'
        "    <header>\n"
        "      <h1>ai-trainer · Design Studio</h1>\n"
        f'      <span class="meta">CSS: <code>{html.escape(css_status)}</code></span>\n'
        "    </header>\n"
        '    <section class="card">\n'
        "      <h2>New Design Studio Mocks</h2>\n"
        f"      {_render_mocks_list(mocks)}\n"
        "    </section>\n"
        '    <section class="card">\n'
        "      <h2>Side-by-Side Parity Reviews</h2>\n"
        f"      {_render_parity_list(reviews)}\n"
        "    </section>\n"
        '    <section class="card">\n'
        "      <h2>Archived Claude Design Files</h2>\n"
        f"      <h3>Active ({len(active_archive)})</h3>\n"
        f"      {_render_archive_list(active_archive, 'No active archived files found.')}\n"
        f"      <h3>Options history ({len(options_archive)})</h3>\n"
        f"      {_render_archive_list(options_archive, 'No options history files found.')}\n"
        "    </section>\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )


def _format_probe_cell(value: object) -> str:
    if isinstance(value, bool):
        cls = "probe-pass" if value else "probe-fail"
        label = "PASS" if value else "FAIL"
        return f'<span class="{cls}">{label}</span>'
    if value is None:
        return "—"
    return html.escape(str(value))


def _render_probe_table(rows: Sequence[dict[str, object]]) -> str:
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    head = "".join(f"<th>{html.escape(col)}</th>" for col in columns)
    body_rows = [
        "<tr>"
        + "".join(f"<td>{_format_probe_cell(row.get(col))}</td>" for col in columns)
        + "</tr>"
        for row in rows
    ]
    return (
        '<div class="table-wrap"><table class="probes">'
        f"<thead><tr>{head}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div>"
    )


def _extract_probe_rows(payload: object) -> tuple[str | None, list[dict[str, object]]]:
    app_url: str | None = None
    if isinstance(payload, list):
        return None, [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return None, []
    for url_key in ("app_url", "url"):
        candidate = payload.get(url_key)
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            app_url = candidate
            break
    for list_key in _PROBE_LIST_KEYS:
        nested = payload.get(list_key)
        if isinstance(nested, list):
            return app_url, [item for item in nested if isinstance(item, dict)]
    scalar_rows = [
        {"key": str(k), "value": v} for k, v in payload.items() if k not in {"app_url", "url"}
    ]
    return app_url, scalar_rows


def _load_probes_section(parity_dir: Path) -> tuple[str | None, str]:
    probes_path = parity_dir / "probes.json"
    if not probes_path.is_file():
        return None, ""
    try:
        payload: object = json.loads(probes_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return None, (
            '<section class="card"><h2>Probes</h2>'
            f'<p class="empty">Could not parse probes.json: {html.escape(str(error))}</p>'
            "</section>"
        )
    app_url, rows = _extract_probe_rows(payload)
    if not rows:
        return app_url, ""
    return app_url, f'<section class="card"><h2>Probes</h2>{_render_probe_table(rows)}</section>'


_COMPARE_EXTRA_CSS = """
.toolbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 12px; margin-bottom: 14px;
}
.tabs, .modes { display: flex; flex-wrap: wrap; gap: 6px; }
button.tab, button.mode {
  background: rgba(255,255,255,0.05); color: #dbe7f5; border: 1px solid rgba(255,255,255,0.12);
  border-radius: 999px; padding: 6px 12px; font-size: 0.82rem; cursor: pointer;
}
button.tab[aria-selected="true"], button.mode[aria-pressed="true"] {
  background: rgba(114,184,248,0.22); border-color: rgba(114,184,248,0.65); color: #fff;
}
.side-by-side { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.pane {
  background: rgba(0,0,0,0.28); border: 1px solid rgba(255,255,255,0.09);
  border-radius: 14px; overflow: hidden;
}
.pane-head {
  padding: 8px 12px; font-size: 0.78rem; font-weight: 600; letter-spacing: 0.04em;
  background: rgba(255,255,255,0.04); border-bottom: 1px solid rgba(255,255,255,0.08);
  color: #a9d4ff;
}
.pane img { display: block; width: 100%; height: auto; }
.curtain-wrap { display: none; flex-direction: column; gap: 12px; align-items: center; }
.curtain-stage {
  position: relative; display: inline-block; max-width: 100%; overflow: hidden;
  border-radius: 14px; border: 1px solid rgba(255,255,255,0.12);
  cursor: ew-resize; user-select: none;
}
.curtain-stage img { display: block; max-width: 100%; height: auto; }
.curtain-mock {
  position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain;
  object-position: top left; clip-path: inset(0 calc(100% - var(--split, 50%)) 0 0);
  pointer-events: none;
}
.curtain-line {
  position: absolute; top: 0; bottom: 0; left: var(--split, 50%); width: 2px;
  background: #72b8f8; box-shadow: 0 0 8px rgba(114,184,248,0.8); pointer-events: none;
}
.curtain-range { width: min(520px, 100%); accent-color: #72b8f8; }
.stage[data-mode="curtain"] .side-by-side { display: none; }
.stage[data-mode="curtain"] .curtain-wrap { display: flex; }
.table-wrap { overflow-x: auto; }
table.probes { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
table.probes th, table.probes td {
  text-align: left; padding: 8px 10px; border-bottom: 1px solid rgba(255,255,255,0.08);
}
table.probes th { color: #8fa6c2; font-weight: 600; }
.probe-pass { color: #6ee7b7; font-weight: 600; }
.probe-fail { color: #fca5a5; font-weight: 600; }
"""

_COMPARE_SCRIPT = """
(() => {
  const stage = document.getElementById("compare-stage");
  if (!stage) return;
  const mockSide = document.getElementById("img-mock-side");
  const appSide = document.getElementById("img-app-side");
  const mockCurtain = document.getElementById("img-mock-curtain");
  const appCurtain = document.getElementById("img-app-curtain");
  const range = document.getElementById("curtain-range");
  const curtainStage = document.getElementById("curtain-stage");
  const setSplit = (pct) => {
    const clamped = Math.max(0, Math.min(100, pct));
    curtainStage.style.setProperty("--split", clamped + "%");
    range.value = String(Math.round(clamped));
  };
  document.querySelectorAll("button.tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("button.tab").forEach((b) => {
        b.setAttribute("aria-selected", "false");
      });
      btn.setAttribute("aria-selected", "true");
      mockSide.src = mockCurtain.src = btn.dataset.mock;
      appSide.src = appCurtain.src = btn.dataset.app;
    });
  });
  document.querySelectorAll("button.mode").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("button.mode").forEach((b) => {
        b.setAttribute("aria-pressed", "false");
      });
      btn.setAttribute("aria-pressed", "true");
      stage.dataset.mode = btn.dataset.mode;
    });
  });
  range.addEventListener("input", () => setSplit(Number(range.value)));
  let dragging = false;
  const updateFromPointer = (ev) => {
    const rect = curtainStage.getBoundingClientRect();
    if (rect.width > 0) setSplit(((ev.clientX - rect.left) / rect.width) * 100);
  };
  curtainStage.addEventListener("pointerdown", (ev) => { dragging = true; updateFromPointer(ev); });
  window.addEventListener("pointermove", (ev) => { if (dragging) updateFromPointer(ev); });
  window.addEventListener("pointerup", () => { dragging = false; });
})();
"""


def _render_compare_stage(issue: str, pairs: Sequence[ParityPair]) -> str:
    if not pairs:
        return (
            '<section class="card"><p class="empty">No matched '
            "<code>*-mock-&lt;viewport&gt;-&lt;theme&gt;.png</code> and "
            "<code>*-app-&lt;viewport&gt;-&lt;theme&gt;.png</code> pairs found.</p></section>"
        )
    encoded_issue = quote(issue, safe="")
    tab_buttons: list[str] = []
    for index, pair in enumerate(pairs):
        mock_url = f"/parity/{encoded_issue}/{quote(pair.mock_path.name, safe='')}"
        app_url = f"/parity/{encoded_issue}/{quote(pair.app_path.name, safe='')}"
        selected = "true" if index == 0 else "false"
        tab_buttons.append(
            f'<button type="button" class="tab" role="tab" aria-selected="{selected}" '
            f'data-mock="{mock_url}" data-app="{app_url}">{html.escape(pair.label)}</button>'
        )
    first_mock = f"/parity/{encoded_issue}/{quote(pairs[0].mock_path.name, safe='')}"
    first_app = f"/parity/{encoded_issue}/{quote(pairs[0].app_path.name, safe='')}"
    return (
        '<section class="card stage" id="compare-stage" data-mode="side-by-side">\n'
        '  <div class="toolbar">\n'
        f'    <div class="tabs" role="tablist">{"".join(tab_buttons)}</div>\n'
        '    <div class="modes">\n'
        '      <button type="button" class="mode" data-mode="side-by-side" aria-pressed="true">'
        "Side-by-Side</button>\n"
        '      <button type="button" class="mode" data-mode="curtain" aria-pressed="false">'
        "Curtain Slider</button>\n"
        "    </div>\n"
        "  </div>\n"
        '  <div class="side-by-side">\n'
        '    <div class="pane"><div class="pane-head">DESIGN (Mock)</div>'
        f'<img id="img-mock-side" src="{first_mock}" alt="Design mock"></div>\n'
        '    <div class="pane"><div class="pane-head">IMPLEMENTATION (App)</div>'
        f'<img id="img-app-side" src="{first_app}" alt="App implementation"></div>\n'
        "  </div>\n"
        '  <div class="curtain-wrap">\n'
        '    <div class="curtain-stage" id="curtain-stage" style="--split: 50%">\n'
        f'      <img id="img-app-curtain" src="{first_app}" alt="App implementation">\n'
        f'      <img id="img-mock-curtain" class="curtain-mock" '
        f'src="{first_mock}" alt="Design mock">\n'
        '      <div class="curtain-line"></div>\n'
        "    </div>\n"
        '    <input id="curtain-range" class="curtain-range" type="range" min="0" max="100" '
        'value="50" aria-label="Curtain slider position">\n'
        "  </div>\n"
        "</section>"
    )


def render_compare_page(root: Path, issue: str) -> str | None:
    """Render the interactive parity comparison page for `.acceptance/<issue>/parity/`."""
    if not _is_safe_segment(issue):
        return None
    parity_dir = root / ".acceptance" / issue / "parity"
    if not parity_dir.is_dir():
        return None
    pairs = find_parity_pairs(parity_dir)
    app_url, probes_html = _load_probes_section(parity_dir)
    live_link = (
        f'<a class="btn" href="{html.escape(app_url, quote=True)}" target="_blank" '
        'rel="noreferrer">Open live app</a>'
        if app_url
        else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="en" data-theme="trainer-dark">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>Parity Review #{html.escape(issue)} · Design Studio</title>\n"
        f"  <style>{_STUDIO_BASE_CSS}{_COMPARE_EXTRA_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '  <main class="shell">\n'
        "    <header>\n"
        f"      <h1>Parity Review · Issue #{html.escape(issue)}</h1>\n"
        '      <div class="modes">'
        f'{live_link}<a class="btn" href="/">All Designs</a></div>\n'
        "    </header>\n"
        f"    {_render_compare_stage(issue, pairs)}\n"
        f"    {probes_html}\n"
        "  </main>\n"
        f"  <script>{_COMPARE_SCRIPT}</script>\n"
        "</body>\n"
        "</html>\n"
    )


# --- HTTP routing & server --------------------------------------------------------------------


def _not_found() -> HttpResponse:
    return HttpResponse(status=404, content_type="text/plain; charset=utf-8", body=b"Not Found\n")


def _file_response(path: Path | None) -> HttpResponse:
    if path is None:
        return _not_found()
    return HttpResponse(status=200, content_type=_content_type(path), body=path.read_bytes())


def _resolve_studio_css(root: Path) -> HttpResponse:
    compiled = root / ".designs" / "_build" / "studio.css"
    if compiled.is_file():
        return _file_response(compiled)
    fallback = root / "src" / "ai_trainer" / "web" / "static" / "css" / "app.css"
    return _file_response(fallback if fallback.is_file() else None)


def _resolve_parity_asset(root: Path, rest: str) -> HttpResponse:
    issue, sep, filename = rest.partition("/")
    if not sep or not _is_safe_segment(issue):
        return _not_found()
    parity_dir = root / ".acceptance" / issue / "parity"
    return _file_response(_safe_resolve(parity_dir, filename))


def resolve_request(root: Path, raw_path: str) -> HttpResponse:
    """Resolve one GET/HEAD path against `root` with strict path-traversal guards."""
    decoded = unquote(urlsplit(raw_path).path)
    if decoded == "/health":
        return HttpResponse(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps({"status": "ok"}).encode("utf-8"),
        )
    if decoded == "/":
        return HttpResponse(
            status=200,
            content_type="text/html; charset=utf-8",
            body=render_dashboard(root).encode("utf-8"),
        )
    if decoded == "/studio.css":
        return _resolve_studio_css(root)
    if decoded.startswith("/archive/"):
        return _file_response(
            _safe_resolve(root / ".designs" / "claude-archive", decoded.removeprefix("/archive/"))
        )
    if decoded.startswith("/mocks/"):
        return _file_response(
            _safe_resolve(root / "docs" / "design" / "mocks", decoded.removeprefix("/mocks/"))
        )
    if decoded.startswith("/static/"):
        return _file_response(
            _safe_resolve(
                root / "src" / "ai_trainer" / "web" / "static", decoded.removeprefix("/static/")
            )
        )
    if decoded.startswith("/parity/"):
        return _resolve_parity_asset(root, decoded.removeprefix("/parity/"))
    if decoded.startswith("/compare/"):
        issue = decoded.removeprefix("/compare/").rstrip("/")
        page = render_compare_page(root, issue)
        if page is None:
            return _not_found()
        return HttpResponse(
            status=200, content_type="text/html; charset=utf-8", body=page.encode("utf-8")
        )
    return _not_found()


def _make_handler(root: Path, *, quiet: bool) -> type[BaseHTTPRequestHandler]:
    class DesignStudioHandler(BaseHTTPRequestHandler):
        def _send(self, *, include_body: bool) -> None:
            response = resolve_request(root, self.path)
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if include_body:
                self.wfile.write(response.body)

        def do_GET(self) -> None:
            self._send(include_body=True)

        def do_HEAD(self) -> None:
            self._send(include_body=False)

        def log_message(self, format: str, *args: object) -> None:
            if not quiet:
                super().log_message(format, *args)

    return DesignStudioHandler


def create_server(
    root: Path, *, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, quiet: bool = False
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), _make_handler(root, quiet=quiet))


def serve(
    *,
    root: Path,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    build_css_first: bool = True,
) -> int:
    if build_css_first and build_css(root) != 0:
        print(
            "design-studio: continuing with fallback stylesheet (/studio.css -> app.css)",
            file=sys.stderr,
        )
    server = create_server(root, host=host, port=port)
    actual_port = server.server_address[1]
    print(f"design-studio: serving http://{host}:{actual_port}/ (root={root})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# --- CLI --------------------------------------------------------------------------------------


# --- Codex parity capture --------------------------------------------------------------------

_ARCHIVE_PROJECTS = {
    "d1ddc556-11d3-4434-8e02-9fee28f2efbb": "design-system",
    "a68b0219-f02b-4a26-8f38-99410521ad2d": "screens",
}
_VIEWPORTS = ((390, 844, "phone"), (1440, 900, "desktop"))
_THEMES = ("trainer-dark", "trainer-light")


def _resolve_reference(root: Path, link: str, screen: str) -> tuple[str, str]:
    if link.startswith("mocks/"):
        relative = link.removeprefix("mocks/")
        base = root / "docs/design/mocks"
        source = "native"
    else:
        url = urlsplit(link)
        project = _ARCHIVE_PROJECTS.get(url.path.rsplit("/", 1)[-1])
        filename = parse_qs(url.query).get("file", [""])[0]
        if url.hostname != "claude.ai" or project is None or not filename:
            raise ValueError(f"design map has no approved reference for {screen!r}")
        relative = f"{project}/{filename}"
        base = root / ".designs/claude-archive"
        source = "archive"
    if _safe_resolve(base, relative) is None:
        raise ValueError(f"{source} export missing: {relative}")
    mount = "mocks" if source == "native" else "archive"
    return source, f"/{mount}/{_encode_relpath(relative)}"


def resolve_design(root: Path, screen: str) -> dict[str, tuple[str, str]]:
    """Resolve and validate the designated phone and desktop references before capture."""
    for line in (root / "docs/design/README.md").read_text().splitlines():
        cells = line.split("|")
        if len(cells) < 3 or cells[1].strip() != screen:
            continue
        links = re.findall(r"\[([^]]+)\]\(([^)]+)\)", cells[2])
        if not links:
            break
        phone = _resolve_reference(root, links[0][1], screen)
        desktop_link = next((link for label, link in links[1:] if "desktop" in label.lower()), None)
        desktop = _resolve_reference(root, desktop_link, screen) if desktop_link else phone
        return {"phone": phone, "desktop": desktop}
    raise ValueError(f"design map has no approved reference for {screen!r}")


_PROBE_JS = """(element) => {
  const box = element.getBoundingClientRect();
  const style = getComputedStyle(element);
  const visible = el => el.getBoundingClientRect().width > 0 &&
    el.getBoundingClientRect().height > 0 && getComputedStyle(el).visibility === 'visible';
  const controls = [...element.querySelectorAll('button,a,input,select,[role=button]')]
    .filter(visible);
  const icons = [...element.querySelectorAll('svg,img')].filter(visible);
  return {
    ready: document.readyState === 'complete',
    actual_theme: element.closest('[data-theme]')?.dataset.theme,
    geometry: [Math.round(box.width), Math.round(box.height), element.scrollWidth],
    style: {color: style.color, background: style.backgroundColor, font: style.fontFamily},
    icons: {count: icons.length, broken: icons.filter(el => el.tagName === 'IMG' &&
      (!el.complete || !el.naturalWidth)).length},
    touch: {total: controls.length, small: controls.filter(el => {
      const r = el.getBoundingClientRect();
      return r.width < 44 || r.height < 44;
    }).length}
  };
}"""


# The archived exports render through these pinned files. Native mocks and the app stay local.
ARCHIVE_DEPENDENCIES = {
    "unpkg.com": (
        "/react@18.3.1/umd/react.production.min.js",
        "/react-dom@18.3.1/umd/react-dom.production.min.js",
        "/@babel/standalone@7.29.0/babel.min.js",
    ),
    "cdn.jsdelivr.net": (
        "/npm/daisyui@5.7.43",
        "/npm/@tailwindcss/browser@4.3.3",
        "/npm/lucide-static@1.47.0/icons/",
    ),
}

# `icons.js` fetches each SVG after the frame is already visible.
_ICONS_READY_JS = """() => [...document.querySelectorAll('lucide-icon')]
  .filter(el => el.getClientRects().length)
  .every(el => el.shadowRoot?.querySelector('svg'))"""


def _archive_dependency(url: str) -> bool:
    target = urlsplit(url)
    return target.scheme == "https" and any(
        target.path == allowed or (allowed.endswith("/") and target.path.startswith(allowed))
        for allowed in ARCHIVE_DEPENDENCIES.get(target.netloc, ())
    )


def frame_selector(frame: str | None, device: str, theme: str) -> str | None:
    """Fill a `--frame` template for one viewport and theme."""
    if frame is None:
        return None
    return frame.format(
        device=device,
        device_short={"phone": "mob", "desktop": "desk"}[device],
        theme=theme.removeprefix("trainer-"),
    )


_PLACEHOLDER_ERROR = re.compile(r'Error: <\w+> attribute [\w-]+: Expected .*"\{\{[^{}]*\}\}"\.')

# A frame at a fractional offset is shot one pixel row or column too large.
_ALIGN_JS = """(element) => {
  const box = element.getBoundingClientRect();
  const root = document.documentElement;
  const shift = at => `${Math.ceil(at) - at}px`;
  root.style.position = 'relative';
  root.style.left = shift(box.left + scrollX);
  root.style.top = shift(box.top + scrollY);
}"""


class _PageLog:
    """Block and record what one captured page loads and logs."""

    def __init__(self, page: Page, url: str, *, source: str, status: int | None) -> None:
        self.url = url
        self.source = source
        self.status = status
        self.external: set[str] = set()
        self.blocked: set[str] = set()
        self.errors: list[str] = []
        self.network: list[str] = []
        page.route("**/*", self.on_request)
        page.on("console", self.on_console)
        page.on("pageerror", lambda _: self.errors.append("pageerror"))
        page.on("requestfailed", lambda request: self.network.append(urlsplit(request.url).path))
        page.on("response", self.on_response)

    def on_request(self, route: Route) -> None:
        origin, target = urlsplit(self.url), urlsplit(route.request.url)
        if target.scheme in {"http", "https"} and target[:2] != origin[:2]:
            self.external.add(target.netloc)
            if self.source != "archive" or not _archive_dependency(route.request.url):
                self.blocked.add(target.netloc)
                route.abort()
                return
        route.continue_()

    def on_console(self, message: ConsoleMessage) -> None:
        # Chromium also logs the page's own expected status, such as a signed-out 401.
        expected = (
            self.status is not None
            and self.status >= 400
            and message.location["url"] == self.url
            and message.text.startswith("Failed to load resource")
        )
        # An export's SVG is parsed once before its script fills the `{{ … }}` placeholders.
        unfilled = self.source == "archive" and _PLACEHOLDER_ERROR.fullmatch(message.text)
        if message.type == "error" and not expected and not unfilled:
            self.errors.append(message.type)

    def on_response(self, response: Response) -> None:
        if response.status >= 400 and (response.status, response.url) != (self.status, self.url):
            self.network.append(str(response.status))

    def row(self) -> dict[str, object]:
        return {
            "external": sorted(self.external),
            "blocked": sorted(self.blocked),
            "console": len(self.errors),
            "network": len(self.network),
        }


def _probe_and_shoot(
    page: Page, *, source: str, size: tuple[int, int], theme: str, selector: str | None, path: Path
) -> dict[str, object]:
    target = page.locator(selector or "html")
    target.wait_for(state="visible")
    if source == "archive":
        page.wait_for_load_state("networkidle")
        page.wait_for_function(_ICONS_READY_JS)
    page.evaluate("document.fonts.ready")
    result: dict[str, object] = target.evaluate(_PROBE_JS)
    ready = bool(result["ready"]) and result.get("actual_theme") == theme
    if selector:
        ready = ready and cast("list[int]", result["geometry"])[:2] == list(size)
        target.evaluate(_ALIGN_JS)
        target.screenshot(path=path, animations="disabled")
    else:
        if source != "app" and page.locator("[data-screen-label]").count() > 1:
            ready = False
            result["error"] = "frame selector required"
        page.screenshot(path=path, animations="disabled")
    with Image.open(path) as image:
        result["ready"] = ready and image.size == size
    return result


def _capture_page(
    browser: Browser,
    url: str,
    *,
    source: str,
    size: tuple[int, int],
    theme: str,
    selector: str | None,
    path: Path,
    sign_in: Callable[[Page], None] | None = None,
    status: int | None = None,
) -> dict[str, object]:
    """Capture and probe one page. With `status`, `url` itself must answer with it, unredirected."""
    width, height = size
    context = browser.new_context(
        viewport={"width": width, "height": height}, device_scale_factor=1
    )
    try:
        page = context.new_page()
        if sign_in is not None:
            sign_in(page)
        page.set_default_timeout(15000 if source == "archive" else 5000)
        page.add_init_script(f"localStorage.setItem('theme', {json.dumps(theme)});")
        log = _PageLog(page, url, source=source, status=status)
        try:
            opened = page.goto(url, wait_until="load")
            result = _probe_and_shoot(
                page, source=source, size=size, theme=theme, selector=selector, path=path
            )
            if status is not None and (
                opened is None or (opened.status, page.url) != (status, url)
            ):
                result.update(ready=False, error="unexpected page")
        except PlaywrightError as error:
            result = {"ready": False, "error": type(error).__name__}
    finally:
        context.close()
    return {
        "source": source,
        "viewport": f"{width}x{height}",
        "theme": theme,
        **result,
        **log.row(),
    }


def _crop_pair(pair: ParityPair, region: tuple[int, int, int, int]) -> None:
    x, y, width, height = region
    for path in (pair.mock_path, pair.app_path):
        with Image.open(path) as image:
            region_path = path.with_name(
                path.name.replace(f"{pair.prefix}-", f"{pair.prefix}-region-", 1)
            )
            image.crop((x, y, x + width, y + height)).save(region_path)


def _clear_capture(parity: Path, prefix: str) -> None:
    """Remove stale artifacts for this reference before capturing it again."""
    for width, height, _ in _VIEWPORTS:
        for theme in _THEMES:
            for name in (prefix, f"{prefix}-region"):
                for kind in ("mock", "app", "compare"):
                    (parity / f"{name}-{kind}-{width}x{height}-{theme}.png").unlink(missing_ok=True)


def _write_capture_probes(
    parity: Path, screen: str, app_url: str, rows: list[dict[str, object]]
) -> None:
    path = parity / "probes.json"
    previous: list[dict[str, object]] = []
    if path.is_file():
        _, previous = _extract_probe_rows(json.loads(path.read_text()))
    retained = [row for row in previous if row.get("screen") != screen]
    for row in rows:
        row.update(screen=screen, app_url=app_url)
    path.write_text(json.dumps({"app_url": app_url, "probes": retained + rows}, indent=2))


def capture_parity(
    root: Path,
    issue: str,
    screen: str,
    app_url: str,
    *,
    studio_url: str,
    frame: str | None = None,
    region: tuple[int, int, int, int] | None = None,
) -> int:
    """Capture four viewport/theme pairs through Studio against a running fixture app."""
    try:
        references = resolve_design(root, screen)
        if not _is_safe_segment(issue):
            raise ValueError("invalid ticket identifier")
        if region and (
            min(region) < 0
            or min(region[2:]) == 0
            or region[0] + region[2] > 390
            or region[1] + region[3] > 844
        ):
            raise ValueError("region must fit both viewports")
    except (ValueError, OSError) as error:
        print(f"design-studio: {error}", file=sys.stderr)
        return 1
    parity = root / ".acceptance" / issue / "parity"
    parity.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r"[^a-z0-9]+", "-", screen.lower()).strip("-")
    _clear_capture(parity, prefix)
    rows: list[dict[str, object]] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for width, height, device in _VIEWPORTS:
                source, reference = references[device]
                for theme in _THEMES:
                    suffix = f"{width}x{height}-{theme}.png"
                    mock_url = f"{studio_url.rstrip('/')}{reference}?theme={theme}"
                    rows.append(
                        _capture_page(
                            browser,
                            mock_url,
                            source=source,
                            size=(width, height),
                            theme=theme,
                            selector=frame_selector(frame, device, theme),
                            path=parity / f"{prefix}-mock-{suffix}",
                        )
                    )
                    rows.append(
                        _capture_page(
                            browser,
                            app_url,
                            source="app",
                            size=(width, height),
                            theme=theme,
                            selector=None,
                            path=parity / f"{prefix}-app-{suffix}",
                        )
                    )
        finally:
            browser.close()
    if region:
        for pair in find_parity_pairs(parity):
            if pair.prefix == prefix:
                _crop_pair(pair, region)
    _write_capture_probes(parity, screen, app_url, rows)
    stitch_parity_dir(parity)
    for row in rows:
        print(
            f"{row['source']} {row['viewport']} {row['theme']}: "
            f"ready={row.get('ready')} external={row.get('external')} "
            f"console={row.get('console', 0)} network={row.get('network', 0)}"
        )
    return int(
        any(
            not row.get("ready")
            or (
                row["source"] != "archive"
                and (row.get("external") or row.get("console") or row.get("network"))
            )
            for row in rows
        )
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the local Design Studio HTTP server")
    serve_parser.add_argument("--host", default=DEFAULT_HOST)
    serve_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve_parser.add_argument("--root", type=Path, default=None)
    serve_parser.add_argument("--no-build-css", action="store_true")

    css_parser = subparsers.add_parser("build-css", help="Compile .designs/_build/studio.css")
    css_parser.add_argument("--root", type=Path, default=None)

    stitch_parser = subparsers.add_parser(
        "stitch", help="Generate side-by-side compare PNGs in a parity directory"
    )
    stitch_parser.add_argument("parity_dir", type=Path)
    stitch_parser.add_argument("--json", action="store_true", dest="as_json")

    capture = subparsers.add_parser("capture", help="Capture Codex parity evidence")
    capture.add_argument("issue")
    capture.add_argument("screen")
    capture.add_argument("app_url")
    capture.add_argument("--root", type=Path, default=None)
    capture.add_argument("--studio-url", default="http://127.0.0.1:8010")
    capture.add_argument(
        "--frame", help="Frame selector with {device}, {device_short} and {theme} placeholders"
    )
    capture.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "WIDTH", "HEIGHT"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "build-css":
        return build_css(args.root or default_root())
    if args.command == "capture":
        return capture_parity(
            args.root or default_root(),
            args.issue,
            args.screen,
            args.app_url,
            studio_url=args.studio_url,
            frame=args.frame,
            region=tuple(args.region) if args.region else None,
        )
    if args.command == "stitch":
        return stitch_parity_dir(args.parity_dir, as_json=args.as_json)
    return serve(
        root=args.root or default_root(),
        host=args.host,
        port=args.port,
        build_css_first=not args.no_build_css,
    )


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via direct script execution, not import
