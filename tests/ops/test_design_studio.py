"""Tests for the local Design Studio server, CSS builder and parity stitcher (ADR-0019)."""

from __future__ import annotations

import http.client
import json
import socket
import subprocess
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from playwright.sync_api import Page, Route, sync_playwright

from scripts import design_studio as ds


def _make_png(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _make_workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "docs" / "design" / "mocks").mkdir(parents=True)
    (root / ".designs" / "claude-archive" / "design-system").mkdir(parents=True)
    (root / ".designs" / "claude-archive" / "screens").mkdir(parents=True)
    (root / "src" / "ai_trainer" / "web" / "static" / "css").mkdir(parents=True)
    (root / "src" / "ai_trainer" / "web" / "static" / "icons" / "lucide").mkdir(parents=True)
    (root / "src" / "ai_trainer" / "web" / "templates").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    return root


def _send_http(
    root: Path, path: str, *, method: str = "GET", quiet: bool = True
) -> tuple[int, str, bytes]:
    """Drive the real `BaseHTTPRequestHandler` over an in-process socketpair (no TCP ports)."""
    handler_cls = ds._make_handler(root, quiet=quiet)
    server_sock, client_sock = socket.socketpair()
    client_sock.settimeout(5.0)
    server_sock.settimeout(5.0)

    def _serve_one() -> None:
        try:
            handler_cls(server_sock, ("127.0.0.1", 0), None)  # type: ignore[arg-type]
        finally:
            server_sock.close()

    thread = threading.Thread(target=_serve_one, daemon=True)
    thread.start()
    try:
        raw_req = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        client_sock.sendall(raw_req.encode())
        response = http.client.HTTPResponse(client_sock, method=method)
        response.begin()
        body = response.read()
        return response.status, response.getheader("Content-Type", ""), body
    finally:
        client_sock.close()
        thread.join(timeout=5)


# --- Dashboard & routing ----------------------------------------------------------------------


def test_dashboard_lists_mocks_archive_groups_and_parity_reviews(tmp_path: Path) -> None:
    root = _make_workspace(tmp_path)
    (root / "docs" / "design" / "mocks" / "chat draft.html").write_text("<h1>Chat</h1>")
    (root / "docs" / "design" / "mocks" / "alpha.html").write_text("<h1>Alpha</h1>")

    ds_dir = root / ".designs" / "claude-archive" / "design-system"
    (ds_dir / "Components Core v4.dc.html").write_text("<x-dc></x-dc>")
    (ds_dir / "Exercise Card options.dc.html").write_text("<x-dc></x-dc>")
    (ds_dir / "Draft Card v2.dc.html").write_text("<x-dc></x-dc>")
    (ds_dir / "subdir.dc.html").mkdir()  # ignored non-file

    screens_dir = root / ".designs" / "claude-archive" / "screens"
    (screens_dir / "Chat.dc.html").write_text("<x-dc></x-dc>")

    # Parity reviews: numeric + non-numeric + empty dir + file under .acceptance
    _make_png(
        root / ".acceptance" / "682" / "parity" / "chat-mock-390x844-dark.png", (10, 10), (1, 2, 3)
    )
    _make_png(
        root / ".acceptance" / "682" / "parity" / "chat-app-390x844-dark.png", (10, 10), (4, 5, 6)
    )
    _make_png(root / ".acceptance" / "9" / "parity" / "solo.png", (10, 10), (7, 8, 9))
    _make_png(root / ".acceptance" / "spike" / "parity" / "solo.png", (10, 10), (7, 8, 9))
    (root / ".acceptance" / "100" / "parity").mkdir(parents=True)  # empty: omitted
    (root / ".acceptance" / "note.txt").write_text("ignore")

    html_doc = ds.render_dashboard(root)

    assert 'data-theme="trainer-dark"' in html_doc
    assert "/mocks/alpha.html" in html_doc
    assert "/mocks/chat%20draft.html" in html_doc
    assert "/archive/design-system/Components%20Core%20v4.dc.html?theme=dark" in html_doc
    assert "/archive/screens/Chat.dc.html?theme=dark" in html_doc
    assert "/archive/design-system/Exercise%20Card%20options.dc.html?theme=dark" in html_doc
    assert "/archive/design-system/Draft%20Card%20v2.dc.html?theme=dark" in html_doc
    assert "Active (2)" in html_doc
    assert "Options history (2)" in html_doc
    assert "/compare/9" in html_doc
    assert "/compare/682" in html_doc
    assert "/compare/spike" in html_doc
    assert "/compare/100" not in html_doc
    # Numeric ordering: #9 appears before #682, which appears before spike.
    assert (
        html_doc.index("/compare/9")
        < html_doc.index("/compare/682")
        < html_doc.index("/compare/spike")
    )
    assert "fallback (src/ai_trainer/web/static/css/app.css)" in html_doc

    # Compiled studio.css updates the CSS status indicator.
    (root / ".designs" / "_build").mkdir(parents=True)
    (root / ".designs" / "_build" / "studio.css").write_text("body{}")
    assert "compiled (.designs/_build/studio.css)" in ds.render_dashboard(root)


def test_dashboard_handles_missing_directories_cleanly(tmp_path: Path) -> None:
    empty_root = tmp_path / "empty"
    empty_root.mkdir()

    html_doc = ds.render_dashboard(empty_root)

    assert "No local mocks" in html_doc
    assert "No parity reviews found" in html_doc
    assert "No active archived files found." in html_doc
    assert "No options history files found." in html_doc


def test_http_handler_serves_routes_and_mime_types(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_workspace(tmp_path)
    ds_dir = root / ".designs" / "claude-archive" / "design-system"
    (ds_dir / "Components Core v4.dc.html").write_text("<x-dc>ok</x-dc>")
    (ds_dir / "support.js").write_text("console.log('ok');")
    (ds_dir / "theme.css").write_text(":root{}")
    (ds_dir / "notes.md").write_text("# Notes")
    (ds_dir / "icon.svg").write_text("<svg></svg>")
    (ds_dir / "blob.unknownext999").write_bytes(b"\x00\x01")
    _make_png(ds_dir / "preview.png", (4, 4), (10, 20, 30))

    (root / "docs" / "design" / "mocks" / "demo.html").write_text("<p>mock</p>")
    (
        root / "src" / "ai_trainer" / "web" / "static" / "icons" / "lucide" / "dumbbell.svg"
    ).write_text("<svg/>")
    (root / "src" / "ai_trainer" / "web" / "static" / "css" / "app.css").write_text(".app{}")
    _make_png(
        root / ".acceptance" / "42" / "parity" / "card-mock-390x844-dark.png", (8, 8), (1, 2, 3)
    )
    _make_png(
        root / ".acceptance" / "42" / "parity" / "card-app-390x844-dark.png", (8, 8), (4, 5, 6)
    )

    status, ctype, body = _send_http(root, "/health", quiet=False)
    assert status == 200
    assert "application/json" in ctype
    assert json.loads(body) == {"status": "ok"}
    assert "GET /health" in capsys.readouterr().err

    status, _, body = _send_http(root, "/health", method="HEAD", quiet=True)
    assert status == 200
    assert body == b""
    assert capsys.readouterr().err == ""

    status, ctype, body = _send_http(root, "/")
    assert status == 200
    assert "text/html" in ctype
    assert b"Design Studio" in body

    status, ctype, body = _send_http(
        root, "/archive/design-system/Components%20Core%20v4.dc.html?theme=dark"
    )
    assert status == 200
    assert ctype == "text/html; charset=utf-8"
    assert body == b"<x-dc>ok</x-dc>"

    assert (
        _send_http(root, "/archive/design-system/support.js")[1]
        == "application/javascript; charset=utf-8"
    )
    assert _send_http(root, "/archive/design-system/theme.css")[1] == "text/css; charset=utf-8"
    assert _send_http(root, "/archive/design-system/notes.md")[1] == "text/markdown; charset=utf-8"
    assert _send_http(root, "/archive/design-system/icon.svg")[1] == "image/svg+xml"
    assert _send_http(root, "/archive/design-system/preview.png")[1] == "image/png"
    assert (
        _send_http(root, "/archive/design-system/blob.unknownext999")[1]
        == "application/octet-stream"
    )

    assert _send_http(root, "/mocks/demo.html")[2] == b"<p>mock</p>"
    assert _send_http(root, "/static/icons/lucide/dumbbell.svg")[2] == b"<svg/>"
    assert _send_http(root, "/studio.css")[2] == b".app{}"

    # Compiled studio.css takes priority over app.css fallback.
    (root / ".designs" / "_build").mkdir(parents=True)
    (root / ".designs" / "_build" / "studio.css").write_text(".studio{}")
    assert _send_http(root, "/studio.css")[2] == b".studio{}"

    status, ctype, _ = _send_http(root, "/parity/42/card-mock-390x844-dark.png")
    assert status == 200
    assert ctype == "image/png"

    status, ctype, body = _send_http(root, "/compare/42")
    assert status == 200
    assert "text/html" in ctype
    assert b"Curtain Slider" in body

    assert _send_http(root, "/does-not-exist")[0] == 404


def test_create_server_wires_threading_http_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    class FakeThreadingServer:
        def __init__(self, addr: tuple[str, int], handler: type[Any]) -> None:
            captured["addr"] = addr
            captured["handler"] = handler

    monkeypatch.setattr(ds, "ThreadingHTTPServer", FakeThreadingServer)
    ds.create_server(tmp_path, host="127.0.0.1", port=8010, quiet=True)
    assert captured["addr"] == ("127.0.0.1", 8010)
    assert captured["handler"].__name__ == "DesignStudioHandler"


def test_studio_css_returns_404_when_neither_compiled_nor_fallback_exists(tmp_path: Path) -> None:
    root = _make_workspace(tmp_path)
    assert ds.resolve_request(root, "/studio.css").status == 404


@pytest.mark.parametrize(
    "path",
    [
        "/archive/../../secret.txt",
        "/archive/%2e%2e/%2e%2e/secret.txt",
        "/archive/",
        "/archive//etc/passwd",
        "/archive/a\\b",
        "/archive/foo%00bar",
        "/mocks/../secret.txt",
        "/static/../../secret.txt",
        "/parity/42/../../secret.txt",
        "/parity/../secret.txt",
        "/parity/only-issue",
        "/compare/..",
        "/compare/999",
    ],
)
def test_path_traversal_and_missing_targets_return_404(tmp_path: Path, path: str) -> None:
    root = _make_workspace(tmp_path)
    (tmp_path / "secret.txt").write_text("top-secret")
    (root / ".acceptance" / "42" / "parity").mkdir(parents=True)

    resp = ds.resolve_request(root, path)
    assert resp.status == 404


def test_symlink_escape_outside_mount_returns_404(tmp_path: Path) -> None:
    root = _make_workspace(tmp_path)
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    escape = root / ".designs" / "claude-archive" / "escape.txt"
    escape.symlink_to(secret)

    assert ds.resolve_request(root, "/archive/escape.txt").status == 404
    assert ds.resolve_request(tmp_path / "no-such-root", "/archive/a.html").status == 404


# --- Compare page & probes.json ---------------------------------------------------------------


def test_compare_page_renders_tabs_modes_and_probes_object(tmp_path: Path) -> None:
    root = _make_workspace(tmp_path)
    parity = root / ".acceptance" / "682" / "parity"
    _make_png(parity / "chat-mock-390x844-trainer-dark.png", (20, 20), (1, 2, 3))
    _make_png(parity / "chat-app-390x844-trainer-dark.png", (20, 20), (4, 5, 6))
    _make_png(parity / "chat-mock-1440x900-trainer-light.png", (40, 20), (7, 8, 9))
    _make_png(parity / "chat-app-1440x900-trainer-light.png", (40, 20), (10, 11, 12))
    (parity / "probes.json").write_text(
        json.dumps(
            {
                "app_url": "http://localhost:8000/c/1",
                "probes": [
                    {"check": "bg", "pass": True, "note": None},
                    {"check": "radius", "pass": False, "note": "24px vs 20px"},
                ],
            }
        )
    )

    page = ds.render_compare_page(root, "682")
    assert page is not None
    assert "Side-by-Side" in page
    assert "Curtain Slider" in page
    assert "chat · 390x844 · trainer-dark" in page
    assert "chat · 1440x900 · trainer-light" in page
    assert "http://localhost:8000/c/1" in page
    assert "probe-pass" in page
    assert "probe-fail" in page
    assert "—" in page


@pytest.mark.parametrize(
    ("probes_content", "expected_snippet"),
    [
        (json.dumps([{"metric": "gap", "ok": True}]), "<td>gap</td>"),
        (json.dumps({"url": "javascript:alert(1)", "theme": "dark"}), "<td>theme</td>"),
        (json.dumps(42), "No matched"),
        ("{not valid json", "Could not parse probes.json"),
    ],
)
def test_compare_page_handles_probe_shapes_and_empty_pairs(
    tmp_path: Path, probes_content: str, expected_snippet: str
) -> None:
    root = _make_workspace(tmp_path)
    parity = root / ".acceptance" / "77" / "parity"
    parity.mkdir(parents=True)
    (parity / "probes.json").write_text(probes_content)

    page = ds.render_compare_page(root, "77")
    assert page is not None
    assert expected_snippet in page
    assert "javascript:alert" not in page


# --- Pillow stitching -------------------------------------------------------------------------


def test_stitch_builds_side_by_side_with_mismatched_heights(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parity = tmp_path / "parity"
    _make_png(parity / "chat-mock-390x844-dark.png", (100, 120), (200, 40, 40))
    _make_png(parity / "chat-app-390x844-dark.png", (110, 80), (40, 200, 40))
    _make_png(parity / "orphan-mock-390x844-dark.png", (50, 50), (0, 0, 0))
    (parity / "notes.txt").write_text("ignored")
    (parity / "subdir").mkdir()

    assert ds.stitch_parity_dir(parity) == 0
    out_lines = capsys.readouterr().out.strip().splitlines()
    expected = parity / "chat-compare-390x844-dark.png"
    assert out_lines == [str(expected)]
    assert expected.is_file()

    with Image.open(expected) as stitched:
        assert stitched.size == (100 + 2 + 110, 32 + 120)
        # Left pane pixel (mock), divider pixel, right pane pixel (app), bottom padded pixel.
        assert stitched.getpixel((10, 40)) == (200, 40, 40)
        assert stitched.getpixel((100, 40)) == (90, 102, 120)
        assert stitched.getpixel((112, 40)) == (40, 200, 40)
        assert stitched.getpixel((112, 32 + 100)) == (18, 21, 26)

    # JSON output mode
    assert ds.stitch_parity_dir(parity, as_json=True) == 0
    assert json.loads(capsys.readouterr().out) == [str(expected)]


def test_stitch_handles_empty_and_missing_dirs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    assert ds.stitch_parity_dir(empty) == 0
    assert "no matched" in capsys.readouterr().out

    assert ds.stitch_parity_dir(empty, as_json=True) == 0
    assert json.loads(capsys.readouterr().out) == []

    missing = tmp_path / "missing"
    assert ds.find_parity_pairs(missing) == []
    assert ds.stitch_parity_dir(missing) == 1
    assert "not found" in capsys.readouterr().err


# --- Standalone Tailwind CSS builder ----------------------------------------------------------


def test_build_css_uses_cached_tools_and_writes_studio_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_workspace(tmp_path)
    css_src = root / "src" / "ai_trainer" / "web" / "static" / "css"
    (css_src / "theme.css").write_text("/* theme */")
    (css_src / "glass.css").write_text("/* glass */")

    build_dir = root / ".designs" / "_build"
    tools_dir = build_dir / "tools"
    tools_dir.mkdir(parents=True)
    tw_bin = tools_dir / "tailwindcss"
    tw_bin.write_text("#!/bin/sh\n")
    (build_dir / "daisyui.js").write_text("// daisyui")
    (build_dir / "daisyui-theme.js").write_text("// theme plugin")

    calls: list[list[str]] = []

    def fake_run(
        args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        (build_dir / "studio.css").write_text("body{color:white}")
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    assert ds.build_css(root, run=fake_run) == 0
    assert len(calls) == 1
    assert calls[0][0] == str(tw_bin)
    assert "--minify" in calls[0]

    input_text = (build_dir / "studio-input.css").read_text()
    assert '@import "tailwindcss" source(none);' in input_text
    assert '@source "../../docs/design/mocks";' in input_text
    assert '@source "../../src/ai_trainer/web/templates";' in input_text
    assert '@import "./theme.css";' in input_text
    assert '@import "./glass.css";' in input_text
    assert "@custom-variant dark" in input_text
    assert (build_dir / "theme.css").read_text() == "/* theme */"
    assert (build_dir / "glass.css").read_text() == "/* glass */"
    assert "compiled" in capsys.readouterr().out


def test_build_css_fetches_tools_when_uncached(tmp_path: Path) -> None:
    root = _make_workspace(tmp_path)
    css_src = root / "src" / "ai_trainer" / "web" / "static" / "css"
    (css_src / "theme.css").write_text("/* theme */")
    (css_src / "glass.css").write_text("/* glass */")
    (root / "scripts" / "css_versions.sh").write_text("TAILWIND_VERSION=4.3.3\n")
    (root / "scripts" / "css_tools.sh").write_text("fetch_css_tools() { :; }\n")

    calls: list[list[str]] = []

    def fake_run(
        args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        if args[0] == "bash":
            build_dir = root / ".designs" / "_build"
            (build_dir / "tools" / "tailwindcss").write_text("#!/bin/sh\n")
            (build_dir / "daisyui.js").write_text("//")
            (build_dir / "daisyui-theme.js").write_text("//")
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    assert ds.build_css(root, run=fake_run) == 0
    assert calls[0][0] == "bash"
    assert calls[1][0].endswith("tailwindcss")


def test_build_css_error_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _make_workspace(tmp_path)

    # 1. Missing theme.css / glass.css
    assert ds.build_css(root) == 1
    assert "missing theme.css" in capsys.readouterr().err

    css_src = root / "src" / "ai_trainer" / "web" / "static" / "css"
    (css_src / "theme.css").write_text("/* t */")
    (css_src / "glass.css").write_text("/* g */")

    # 2. Missing scripts/css_tools.sh
    assert ds.build_css(root) == 1
    assert "css_tools.sh is missing" in capsys.readouterr().err

    (root / "scripts" / "css_versions.sh").write_text("")
    (root / "scripts" / "css_tools.sh").write_text("")

    # 3. Fetch command returns non-zero
    def fail_fetch(
        args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 1, stdout="", stderr="network down")

    assert ds.build_css(root, run=fail_fetch) == 1
    assert "network down" in capsys.readouterr().err

    # 4. Fetch exits 0 but binary is missing
    def noop_fetch(
        args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    assert ds.build_css(root, run=noop_fetch) == 1
    assert "Tailwind CLI not found" in capsys.readouterr().err

    # 5. Compile command fails
    build_dir = root / ".designs" / "_build"
    (build_dir / "tools" / "tailwindcss").write_text("#!/bin/sh\n")
    (build_dir / "daisyui.js").write_text("//")
    (build_dir / "daisyui-theme.js").write_text("//")

    def fail_compile(
        args: Sequence[str], *, cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 1, stdout="", stderr="syntax error")

    assert ds.build_css(root, run=fail_compile) == 1
    assert "syntax error" in capsys.readouterr().err


def test_run_subprocess_handles_success_and_missing_binary(tmp_path: Path) -> None:
    ok = ds._run_subprocess(["sh", "-c", "echo hi"], cwd=tmp_path)
    assert ok.returncode == 0
    assert ok.stdout.strip() == "hi"

    missing = ds._run_subprocess(["definitely-not-a-real-binary-xyz"])
    assert missing.returncode == 127
    assert "command not found" in missing.stderr


# --- Serve lifecycle & CLI dispatch -----------------------------------------------------------


def test_serve_warns_on_css_failure_and_exits_cleanly_on_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _make_workspace(tmp_path)
    closed = False

    class FakeServer:
        server_address = ("127.0.0.1", 8010)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(ds, "build_css", lambda _root: 1)
    monkeypatch.setattr(ds, "create_server", lambda *a, **kw: FakeServer())

    assert ds.serve(root=root, host="127.0.0.1", port=8010, build_css_first=True) == 0
    assert closed is True
    captured = capsys.readouterr()
    assert "fallback stylesheet" in captured.err
    assert "http://127.0.0.1:8010/" in captured.out


def test_main_dispatches_all_subcommands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_serve(**kwargs: Any) -> int:
        seen["serve"] = kwargs
        return 0

    def fake_build(root: Path) -> int:
        seen["build"] = root
        return 0

    def fake_stitch(parity_dir: Path, *, as_json: bool = False) -> int:
        seen["stitch"] = (parity_dir, as_json)
        return 0

    monkeypatch.setattr(ds, "serve", fake_serve)
    monkeypatch.setattr(ds, "build_css", fake_build)
    monkeypatch.setattr(ds, "stitch_parity_dir", fake_stitch)

    assert ds.main(["serve", "--port", "9090", "--root", str(tmp_path), "--no-build-css"]) == 0
    assert seen["serve"] == {
        "root": tmp_path,
        "host": "127.0.0.1",
        "port": 9090,
        "build_css_first": False,
    }

    assert ds.main(["build-css"]) == 0
    assert seen["build"] == ds.default_root()

    parity = tmp_path / "p"
    assert ds.main(["stitch", str(parity), "--json"]) == 0
    assert seen["stitch"] == (parity, True)


@pytest.fixture
def codex_parity_workspace(tmp_path: Path) -> Path:
    root = _make_workspace(tmp_path)
    (root / "docs/design/README.md").write_text(
        "| Native | [Native](mocks/native.html) |\n"
        "| Archive | [Archive](https://claude.ai/design/p/d1ddc556-11d3-4434-8e02-9fee28f2efbb"
        "?file=Archive.dc.html) |\n"
    )
    fixture = """<html data-theme="trainer-dark"><style>
    body { margin: 0; background: rgb(20,40,60) }
    html[data-theme=trainer-light] body { background: white }
    button { width: 44px; height: 44px }</style>
    <button>Ready</button><svg width="20" height="20"><path d="M0 0 L10 10"/></svg>
    <script>document.documentElement.dataset.theme = localStorage.getItem('theme');
    </script></html>"""
    (root / "docs/design/mocks/native.html").write_text(fixture)
    (root / ".designs/claude-archive/design-system/Archive.dc.html").write_text(fixture)
    (root / "docs/design/mocks/app.html").write_text(fixture.replace("20,40,60", "60,40,20"))
    return root


@pytest.fixture
def codex_parity_server(codex_parity_workspace: Path) -> Iterator[str]:
    with ds.create_server(codex_parity_workspace, port=0, quiet=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(scope="session")
def codex_parity_chromium() -> None:
    with sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip(
                "Install Chromium with uv run playwright install chromium for parity capture"
            )


@pytest.mark.parametrize("screen", ["Native", "Archive"])
@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_capture_four_pairs(
    codex_parity_workspace: Path, codex_parity_server: str, screen: str
) -> None:
    root = codex_parity_workspace
    assert (
        ds.capture_parity(
            root,
            "768",
            screen,
            codex_parity_server + "/mocks/app.html",
            studio_url=codex_parity_server,
        )
        == 0
    )
    pairs = ds.find_parity_pairs(root / ".acceptance/768/parity")
    assert len(pairs) == 4
    for pair in pairs:
        width, height = map(int, pair.viewport.split("x"))
        with Image.open(pair.mock_path) as mock, Image.open(pair.app_path) as app:
            assert mock.size == app.size == (width, height)
            with Image.open(pair.mock_path.parent / pair.compare_filename) as composite:
                assert composite.size == (width * 2 + 2, height + 32)
                assert composite.getpixel((width - 1, height)) == mock.getpixel(
                    (width - 1, height - 32)
                )
                assert composite.getpixel((width * 2 + 1, height)) == app.getpixel(
                    (width - 1, height - 32)
                )


@pytest.mark.parametrize(
    ("screen", "source", "name", "status"),
    [
        ("Native", "native", "docs/design/mocks/native.html", 1),
        ("Native", "app", "docs/design/mocks/app.html", 1),
        ("Archive", "archive", ".designs/claude-archive/design-system/Archive.dc.html", 0),
    ],
)
@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_probe_failures(
    codex_parity_workspace: Path,
    codex_parity_server: str,
    screen: str,
    source: str,
    name: str,
    status: int,
) -> None:
    root = codex_parity_workspace
    path = root / name
    path.write_text(
        path.read_text().replace(
            "</html>",
            '<img src="https://invalid.example/icon.png">'
            '<script>console.error("fixture")</script></html>',
        )
    )
    assert (
        ds.capture_parity(
            root,
            "768",
            screen,
            codex_parity_server + "/mocks/app.html",
            studio_url=codex_parity_server,
        )
        == status
    )
    rows = json.loads((root / ".acceptance/768/parity/probes.json").read_text())["probes"]
    assert {row["source"] for row in rows if row["external"]} == {source}
    assert {row["source"] for row in rows if row["console"]} == {source}
    assert all(
        "geometry" in row and "icons" in row and "style" in row and "touch" in row for row in rows
    )


def test_codex_parity_missing_export(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    root = codex_parity_workspace
    (root / ".designs/claude-archive/design-system/Archive.dc.html").unlink()
    design_map = (root / "docs/design/README.md").read_bytes()
    assert (
        ds.capture_parity(
            root,
            "768",
            "Archive",
            codex_parity_server + "/mocks/app.html",
            studio_url=codex_parity_server,
        )
        == 1
    )
    assert not (root / ".acceptance/768/parity").exists()
    assert (root / "docs/design/README.md").read_bytes() == design_map


@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_changed_region(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    root = codex_parity_workspace
    assert (
        ds.capture_parity(
            root,
            "768",
            "Native",
            codex_parity_server + "/mocks/app.html",
            studio_url=codex_parity_server,
            region=(60, 60, 100, 100),
        )
        == 0
    )
    pairs = ds.find_parity_pairs(root / ".acceptance/768/parity")
    assert len(pairs) == 8
    for pair in pairs:
        if pair.prefix.endswith("-region"):
            with Image.open(pair.mock_path) as mock, Image.open(pair.app_path) as app:
                assert mock.size == app.size == (100, 100)
    compare = ds.render_compare_page(root, "768")
    assert compare is not None
    assert "-region" in compare
    assert "Curtain Slider" in compare
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        page = browser.new_page()
        page.goto(codex_parity_server + "/compare/768")
        page.get_by_role("button", name="Curtain Slider").click()
        full = page.get_by_role("tab", name="native · 390x844 · trainer-dark", exact=True)
        region_tab = page.get_by_role(
            "tab", name="native-region · 390x844 · trainer-dark", exact=True
        )
        full.click()
        mock_image = page.locator("#img-mock-curtain")
        app_image = page.locator("#img-app-curtain")
        assert mock_image.evaluate("(img) => img.decode().then(() => img.naturalWidth)") == 390
        region_tab.click()
        assert mock_image.evaluate("(img) => img.decode().then(() => img.naturalWidth)") == 100
        assert app_image.evaluate("(img) => img.decode().then(() => img.naturalWidth)") == 100
        slider = page.locator("#curtain-range")
        slider.fill("100")
        stage = page.locator("#curtain-stage")
        assert stage.evaluate("(el) => el.style.getPropertyValue('--split')") == "100%"
        screenshot = root / "curtain.png"
        stage.screenshot(path=screenshot)
        with Image.open(screenshot) as image:
            assert image.getpixel((50, 50)) == (20, 40, 60)
        slider.fill("0")
        stage.screenshot(path=screenshot)
        with Image.open(screenshot) as image:
            assert image.getpixel((50, 50)) == (60, 40, 20)
        full.click()
        assert mock_image.evaluate("(img) => img.decode().then(() => img.naturalWidth)") == 390


@pytest.mark.parametrize(
    "line", ["| No link | undecided |", "| No link | [x](https://bad.example/x) |"]
)
def test_codex_parity_invalid_design(codex_parity_workspace: Path, line: str) -> None:
    root = codex_parity_workspace
    with (root / "docs/design/README.md").open("a") as design_map:
        design_map.write(line)
    with pytest.raises(ValueError, match="no approved reference"):
        ds.resolve_design(root, "No link")


@pytest.mark.parametrize(("issue", "region"), [("../bad", None), ("768", (380, 0, 100, 100))])
def test_codex_parity_invalid_capture(
    codex_parity_workspace: Path, issue: str, region: tuple[int, int, int, int] | None
) -> None:
    assert (
        ds.capture_parity(
            codex_parity_workspace,
            issue,
            "Native",
            "http://127.0.0.1:1",
            studio_url="http://127.0.0.1:1",
            region=region,
        )
        == 1
    )


@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_frame_and_navigation_failure(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    root = codex_parity_workspace
    reference = root / ".designs/claude-archive/design-system/Archive.dc.html"
    reference.write_text("""<style>body{margin:0} section{height:100vh;width:100vw}</style>
    <section id="phone-dark" data-theme="trainer-dark"></section>
    <section id="phone-light" data-theme="trainer-light"></section>
    <section id="desktop-dark" data-theme="trainer-dark"></section>
    <section id="desktop-light" data-theme="trainer-light"></section>""")
    # App connection refused while the mock frames are still captures.
    assert (
        ds.main(
            [
                "capture",
                "768",
                "Archive",
                "http://127.0.0.1:1",
                "--root",
                str(root),
                "--studio-url",
                codex_parity_server,
                "--frame",
                "#{device}-{theme}",
            ]
        )
        == 1
    )
    rows = json.loads((root / ".acceptance/768/parity/probes.json").read_text())["probes"]
    assert all(row["ready"] for row in rows if row["source"] == "archive")
    assert all(not row["ready"] for row in rows if row["source"] == "app")
    assert all(row["network"] for row in rows if row["source"] == "app")
    assert len(list((root / ".acceptance/768/parity").glob("*-mock-*.png"))) == 4


@pytest.fixture
def codex_split_archive(codex_parity_workspace: Path) -> Path:
    root = codex_parity_workspace
    with (root / "docs/design/README.md").open("a") as design_map:
        design_map.write(
            "| Chat | [Chat](https://claude.ai/design/p/"
            "a68b0219-f02b-4a26-8f38-99410521ad2d?file=Chat.dc.html), "
            "[Chat desktop](https://claude.ai/design/p/"
            "a68b0219-f02b-4a26-8f38-99410521ad2d?file=Chat+desktop.dc.html) |\n"
        )
    archive = root / ".designs/claude-archive/screens"
    fixture = (root / "docs/design/mocks/native.html").read_text()
    (archive / "Chat.dc.html").write_text(fixture)
    (archive / "Chat desktop.dc.html").write_text(fixture.replace("20,40,60", "80,90,100"))
    return root


def test_codex_parity_missing_desktop(codex_split_archive: Path, codex_parity_server: str) -> None:
    root = codex_split_archive
    (root / ".designs/claude-archive/screens/Chat desktop.dc.html").unlink()
    assert (
        ds.capture_parity(
            root,
            "768",
            "Chat",
            codex_parity_server + "/mocks/app.html",
            studio_url=codex_parity_server,
        )
        == 1
    )
    assert not (root / ".acceptance/768/parity").exists()


@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_split_references_and_probe_history(
    codex_split_archive: Path, codex_parity_server: str
) -> None:
    root = codex_split_archive
    for screen in ("Native", "Chat", "Native"):
        assert (
            ds.capture_parity(
                root,
                "768",
                screen,
                codex_parity_server + "/mocks/app.html",
                studio_url=codex_parity_server,
            )
            == 0
        )
    pairs = ds.find_parity_pairs(root / ".acceptance/768/parity")
    assert len(pairs) == 8
    for pair in pairs:
        if pair.prefix == "chat" and pair.theme == "trainer-dark":
            with Image.open(pair.mock_path) as mock:
                expected = (20, 40, 60) if pair.viewport == "390x844" else (80, 90, 100)
                assert mock.getpixel((100, 100)) == expected
    rows = json.loads((root / ".acceptance/768/parity/probes.json").read_text())["probes"]
    assert len(rows) == 16
    assert {row["screen"] for row in rows} == {"Native", "Chat"}


@pytest.mark.usefixtures("codex_parity_chromium")
def test_codex_parity_gallery_and_capture_exception(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    root = codex_parity_workspace
    reference = root / "docs/design/mocks/native.html"
    reference.write_text(
        reference.read_text().replace(
            "</html>", '<div data-screen-label="A">A</div><div data-screen-label="B">B</div></html>'
        )
    )
    app_url = codex_parity_server + "/mocks/app.html"
    assert ds.capture_parity(root, "768", "Native", app_url, studio_url=codex_parity_server) == 1
    probes = root / ".acceptance/768/parity/probes.json"
    rows = json.loads(probes.read_text())["probes"]
    assert all(
        row.get("error") == "frame selector required" for row in rows if row["source"] == "native"
    )
    reference.write_text(
        reference.read_text().replace(
            "</html>",
            '<img src="https://invalid.example/icon.png"><script>console.error("fixture")</script></html>',
        )
    )
    assert (
        ds.capture_parity(
            root, "768", "Native", app_url, studio_url=codex_parity_server, frame="[["
        )
        == 1
    )
    rows = json.loads(probes.read_text())["probes"]
    assert all(
        not row["ready"] and row["console"] and row["network"]
        for row in rows
        if row["source"] == "native"
    )
    assert all(
        row["ready"] and not row["console"] and not row["network"]
        for row in rows
        if row["source"] == "app"
    )


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://unpkg.com/react@18.3.1/umd/react.production.min.js", True),
        ("https://cdn.jsdelivr.net/npm/lucide-static@1.47.0/icons/history.svg", True),
        ("https://cdn.jsdelivr.net/npm/lucide-static@1.48.0/icons/history.svg", False),
        ("https://cdn.jsdelivr.net/npm/daisyui@5.7.43/extra.js", False),
        ("http://unpkg.com/react@18.3.1/umd/react.production.min.js", False),
        ("https://unpkg.com.invalid.example/react@18.3.1/umd/react.production.min.js", False),
    ],
)
def test_archive_loads_only_its_pinned_dependencies(url: str, allowed: bool) -> None:
    assert ds._archive_dependency(url) is allowed


@pytest.mark.usefixtures("codex_parity_chromium")
def test_capture_waits_for_archive_icons_and_blocks_other_hosts(
    codex_parity_workspace: Path, codex_parity_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned = "https://cdn.jsdelivr.net/npm/lucide-static@1.47.0/icons/history.svg"
    original = Route.continue_
    loaded = []

    def serve(route: Route, **kwargs: object) -> None:
        if route.request.url == pinned:
            loaded.append(pinned)
            route.fulfill(body="<svg></svg>", headers={"Access-Control-Allow-Origin": "*"})
        else:
            original(route)

    monkeypatch.setattr(Route, "continue_", serve)
    page = """<html data-theme="trainer-dark"><body><lucide-icon
      style="display:block;width:10px;height:10px"></lucide-icon>
    <script>fetch("PINNED").then(r => r.text()).then(async svg => {
      await new Promise(done => setTimeout(done, 900));
      document.querySelector("lucide-icon").attachShadow({mode: "open"}).innerHTML = svg;
      document.title = "drawn";
    });</script></body></html>""".replace("PINNED", pinned)
    (codex_parity_workspace / "docs/design/mocks/icons.html").write_text(page)
    shots = []

    def shoot(self: Page, **kwargs: object) -> bytes:
        shots.append(self.title())
        return screenshot(self, **kwargs)  # type: ignore[arg-type]

    screenshot = Page.screenshot
    monkeypatch.setattr(Page, "screenshot", shoot)
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for source in ("archive", "native"):
            row = ds._capture_page(
                browser,
                f"{codex_parity_server}/mocks/icons.html",
                source=source,
                size=(390, 844),
                theme="trainer-dark",
                selector=None,
                path=codex_parity_workspace / f"{source}.png",
            )
            assert row["external"] == ["cdn.jsdelivr.net"]
            assert row["blocked"] == ([] if source == "archive" else ["cdn.jsdelivr.net"])
    assert loaded == [pinned]
    assert shots == ["drawn", ""]


@pytest.mark.usefixtures("codex_parity_chromium")
def test_capture_checks_the_expected_status_and_url(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    url = f"{codex_parity_server}/mocks/missing.html"
    signed_in: list[Page] = []

    def capture(status: int | None) -> dict[str, object]:
        return ds._capture_page(
            browser,
            url,
            source="app",
            size=(390, 844),
            theme="trainer-dark",
            selector=None,
            path=codex_parity_workspace / "app.png",
            sign_in=signed_in.append,
            status=status,
        )

    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        expected, wrong, unset = capture(404), capture(200), capture(None)
    assert len(signed_in) == 3
    assert (expected["console"], expected["network"]) == (0, 0)
    assert expected.get("error") is None
    assert wrong["error"] == "unexpected page"
    assert wrong["network"] == unset["network"] == 1


@pytest.mark.usefixtures("codex_parity_chromium")
@pytest.mark.parametrize("status", [None, 200])
def test_capture_counts_the_page_own_console_errors(
    codex_parity_workspace: Path, codex_parity_server: str, status: int | None
) -> None:
    page = codex_parity_workspace / "docs/design/mocks/noisy.html"
    page.write_text('<html data-theme="trainer-dark"><script>console.error("x")</script></html>')
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        row = ds._capture_page(
            browser,
            f"{codex_parity_server}/mocks/noisy.html",
            source="app",
            size=(390, 844),
            theme="trainer-dark",
            selector=None,
            path=codex_parity_workspace / "app.png",
            status=status,
        )
    assert row["console"] == 1


@pytest.mark.usefixtures("codex_parity_chromium")
def test_real_exports_log_placeholders_and_sit_between_pixels(
    codex_parity_workspace: Path, codex_parity_server: str
) -> None:
    """History v4 parses `{{ m.pts }}` before its script fills it, at a fractional offset."""
    (codex_parity_workspace / "docs/design/mocks/export.html").write_text(
        '<html data-theme="trainer-dark"><body style="margin:0"><div style="height:31.17px"></div>'
        '<div data-screen-label="Open" style="width:390px;height:844px;background:#123"></div>'
        '<svg><polyline points="{{ m.pts }}"></polyline></svg></body></html>'
    )
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        archive, native = (
            ds._capture_page(
                browser,
                f"{codex_parity_server}/mocks/export.html",
                source=source,
                size=(390, 844),
                theme="trainer-dark",
                selector='[data-screen-label="Open"]',
                path=codex_parity_workspace / f"{source}.png",
            )
            for source in ("archive", "native")
        )
    assert (archive["ready"], archive["console"]) == (True, 0)
    # A committed native mock has no such script, so its error stays an error.
    assert (native["ready"], native["console"]) == (True, 1)
