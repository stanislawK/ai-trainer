"""Tests for scripts/prod/obs.py (ADR-0038, #797)."""

from __future__ import annotations

import base64
import ctypes
import http.server
import json
import sys
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest

from scripts.prod import obs

_REPO_ROOT = Path(__file__).resolve().parents[2]
_OVERVIEW_PATH = _REPO_ROOT / "deploy" / "grafana" / "dashboards" / "overview.json"
_ALERTS_PATH = _REPO_ROOT / "deploy" / "grafana" / "alerts.json"
_RUNBOOK_PATH = _REPO_ROOT / "deploy" / "RUNBOOK.md"

_FAKE_TOKEN = "glc_super_secret_test_token_123456"
_FAKE_BASIC_LOGS = base64.b64encode(f"1001:{_FAKE_TOKEN}".encode()).decode("ascii")
_RUNBOOK_MARKER = "deploy/RUNBOOK.md#1111-read-only-telemetry-token-agents-adr-0038"
_TRACE_ID = "0123456789abcdef0123456789abcdef"


@dataclass
class _RecordedRequest:
    method: str
    path: str
    query: dict[str, list[str]]
    authorization: str | None


@dataclass
class _FakeServerState:
    requests: list[_RecordedRequest] = field(default_factory=list)
    status_code: int = 200
    tempo_status_code: int = 200
    redirect_location: str | None = None
    raw_override: bytes | None = None
    loki_body: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [
                    {
                        "stream": {"service": "app"},
                        "values": [
                            [
                                "1700000000000000000",
                                json.dumps(
                                    {
                                        "level": "ERROR",
                                        "status": 500,
                                        "message": (
                                            f"boom contact user@example.com "
                                            f"{_FAKE_TOKEN} {_FAKE_BASIC_LOGS}"
                                        ),
                                        "request_id": "req-1234",
                                        "trace_id": _TRACE_ID,
                                        "user_id": "usr_secret_99",
                                        "email": "athlete@example.com",
                                        "ip": "203.0.113.7",
                                        "authorization": f"Bearer {_FAKE_TOKEN}",
                                    }
                                ),
                            ]
                        ],
                    }
                ],
            },
        }
    )
    loki_matrix_body: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {"job": "backup"},
                        "values": [[1700000000, "1"]],
                    }
                ],
            },
        }
    )
    prom_body: dict[str, Any] = field(
        default_factory=lambda: {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"metric": {}, "value": [1700000000, "0"]}],
            },
        }
    )
    tempo_body: dict[str, Any] = field(
        default_factory=lambda: {
            "batches": [
                {
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "name": "GET /health",
                                    "attributes": [
                                        {"key": "http.status_code", "value": {"intValue": "200"}},
                                        {"key": "user_id", "value": {"stringValue": "usr_42"}},
                                        {"key": "user.id", "value": {"stringValue": "usr_otel"}},
                                        {
                                            "key": "email",
                                            "value": {"stringValue": "a@example.com"},
                                        },
                                        {
                                            "key": "client_ip",
                                            "value": {"stringValue": "198.51.100.1"},
                                        },
                                        {
                                            "key": "client.address",
                                            "value": {"stringValue": "198.51.100.2"},
                                        },
                                    ],
                                }
                            ]
                        }
                    ]
                }
            ]
        }
    )
    error_body: str = ""


def _make_handler(state: _FakeServerState) -> type[http.server.BaseHTTPRequestHandler]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            state.requests.append(
                _RecordedRequest(
                    method="GET",
                    path=parsed.path,
                    query=parse_qs(parsed.query),
                    authorization=self.headers.get("Authorization"),
                )
            )
            if state.redirect_location is not None:
                self.send_response(302)
                self.send_header("Location", state.redirect_location)
                self.end_headers()
                return
            if state.status_code != 200:
                payload = state.error_body.encode("utf-8")
                self.send_response(state.status_code)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if parsed.path.startswith("/api/traces/") and state.tempo_status_code != 200:
                self.send_response(state.tempo_status_code)
                self.end_headers()
                return
            if state.raw_override is not None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(state.raw_override)))
                self.end_headers()
                self.wfile.write(state.raw_override)
                return

            if parsed.path.endswith("/loki/api/v1/query_range"):
                expr = parse_qs(parsed.query).get("query", [""])[0]
                if "absent_over_time" in expr or "count_over_time" in expr:
                    body_obj = state.loki_matrix_body
                else:
                    body_obj = state.loki_body
            elif parsed.path.startswith("/api/traces/"):
                body_obj = state.tempo_body
            else:
                body_obj = state.prom_body

            encoded = json.dumps(body_obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:
            return

    return _Handler


@pytest.fixture
def fake_server() -> Generator[tuple[str, _FakeServerState]]:
    state = _FakeServerState()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    port = server.server_port
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _write_config(
    tmp_path: Path,
    base_url: str,
    *,
    with_tempo: bool = True,
    metrics_prefix: str = "/api/prom",
) -> Path:
    lines = [
        f"GRAFANA_READ_LOGS_URL={base_url}",
        "GRAFANA_READ_LOGS_USER=1001",
        f"GRAFANA_READ_METRICS_URL={base_url}{metrics_prefix}",
        "GRAFANA_READ_METRICS_USER=2002",
    ]
    if with_tempo:
        lines.extend(
            [
                f"GRAFANA_READ_TEMPO_URL={base_url}",
                "GRAFANA_READ_TEMPO_USER=3003",
            ]
        )
    config_path = tmp_path / ".env.obs"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def _dashboard_exprs() -> set[str]:
    data = json.loads(_OVERVIEW_PATH.read_text(encoding="utf-8"))
    return {
        target["expr"]
        for panel in data["panels"]
        for target in panel.get("targets", [])
        if "expr" in target
    }


def _alert_exprs() -> list[tuple[str, str]]:
    data = json.loads(_ALERTS_PATH.read_text(encoding="utf-8"))
    out: list[tuple[str, str]] = []
    for rule in data["rules"]:
        for item in rule["data"]:
            uid = item.get("datasourceUid")
            if uid in {"__PROMETHEUS_UID__", "__LOKI_UID__"}:
                out.append((uid, item["model"]["expr"]))
    return out


def test_errors_sends_dashboard_app_errors_query(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "errors"])
    out = capsys.readouterr().out

    assert code == 0
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.path == "/loki/api/v1/query_range"
    expected_expr = '{service="app"} | json | level=~"ERROR|CRITICAL" or status >= 500'
    assert expected_expr in _dashboard_exprs()
    assert req.query["query"] == [expected_expr]
    assert req.query["limit"] == ["50"]
    assert "boom" in out


def test_jobs_sends_dashboard_job_outcomes_query(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "jobs"])

    assert code == 0
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.path == "/loki/api/v1/query_range"
    expected_expr = '{job=~"backup|purge|deploy"} |= "result="'
    assert expected_expr in _dashboard_exprs()
    assert req.query["query"] == [expected_expr]


def test_deploys_sends_deploy_job_outcomes_query(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "deploys"])

    assert code == 0
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.path == "/loki/api/v1/query_range"
    assert req.query["query"] == ['{job="deploy"} |= "result="']


def test_alerts_evaluates_committed_alert_rules_and_formats_multi_series(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.loki_matrix_body = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {"metric": {"job": "backup"}, "values": [[1700000000, "1"]]},
                {"metric": {"job": "deploy"}, "values": [[1700000000, "2"]]},
            ],
        },
    }
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "alerts"])
    out = capsys.readouterr().out

    assert code == 0
    expected_rules = _alert_exprs()
    assert len(state.requests) == len(expected_rules)

    for req, (uid, expr) in zip(state.requests, expected_rules, strict=True):
        if uid == "__LOKI_UID__":
            # ADR-0038:20 allowlists only /loki/api/v1/query_range (never /loki/api/v1/query)
            assert req.path == "/loki/api/v1/query_range"
            assert "start" in req.query
            assert "end" in req.query
            assert "step" in req.query
        else:
            assert req.path == "/api/prom/api/v1/query"
        assert req.query["query"] == [expr]
    assert "ai-trainer-site-down" in out
    assert "ai-trainer-job-failed" in out
    assert "job=backup: 1" in out
    assert "job=deploy: 2" in out


def test_request_queries_loki_and_optional_tempo(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url, with_tempo=True)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    # Uppercase 32-hex trace_id normalized to lowercase and queries both fields
    code = obs.main(["--config", str(cfg), "request", _TRACE_ID.upper()])
    out = capsys.readouterr().out

    assert code == 0
    assert [r.path for r in state.requests] == [
        "/loki/api/v1/query_range",
        f"/api/traces/{_TRACE_ID}",
    ]
    assert (
        state.requests[0].query["query"][0]
        == f'{{service="app"}} | json | trace_id="{_TRACE_ID}" or request_id="{_TRACE_ID}"'
    )
    assert '"http.status_code"' in out
    assert '"name": "[REDACTED]"' in out

    # 32-hex request_id where Tempo returns 404 still succeeds with Loki output
    state.requests.clear()
    state.tempo_status_code = 404
    code_404 = obs.main(["--config", str(cfg), "request", _TRACE_ID])
    out_404 = capsys.readouterr().out
    assert code_404 == 0
    assert [r.path for r in state.requests] == [
        "/loki/api/v1/query_range",
        f"/api/traces/{_TRACE_ID}",
    ]
    assert "boom" in out_404
    assert "tempo trace not found" in out_404

    # Non-hex request_id queries only Loki
    state.requests.clear()
    cfg_no_tempo = _write_config(tmp_path, base_url, with_tempo=False)
    code_req = obs.main(["--config", str(cfg_no_tempo), "request", "req-9988"])
    assert code_req == 0
    assert [r.path for r in state.requests] == ["/loki/api/v1/query_range"]
    assert 'request_id="req-9988"' in state.requests[0].query["query"][0]


@pytest.mark.parametrize("metric_name", sorted(obs.METRICS), ids=sorted(obs.METRICS))
def test_metric_sends_matching_dashboard_panel_query(
    metric_name: str,
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    template = obs.METRICS[metric_name]
    assert template in _dashboard_exprs()

    code = obs.main(["--config", str(cfg), "metric", metric_name])

    assert code == 0
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.path == "/api/prom/api/v1/query_range"
    assert req.query["query"] == [template.replace("$__rate_interval", "5m")]


def test_window_over_24h_without_wide_refused_before_request(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    missing_cfg = tmp_path / "does-not-exist.env"
    called_keychain = False

    def _fail_keychain(*args: object, **kwargs: object) -> str:
        nonlocal called_keychain
        called_keychain = True
        return _FAKE_TOKEN

    monkeypatch.setattr(obs, "read_keychain_token", _fail_keychain)

    code = obs.main(["--config", str(missing_cfg), "--since", "25h", "errors"])
    err = capsys.readouterr().err

    assert code != 0
    assert "--wide" in err
    assert not called_keychain
    assert state.requests == []
    assert base_url not in err


def test_window_over_24h_with_wide_allowed(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "--since", "2d", "--wide", "metric", "cpu"])

    assert code == 0
    assert len(state.requests) == 1
    assert "rate(node_cpu_seconds_total" in state.requests[0].query["query"][0]
    assert "[1h]" in state.requests[0].query["query"][0]


def test_token_never_leaks_in_output_or_errors(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    # 1. Success path with raw token and Base64 Basic auth in non-sensitive JSON message field
    assert obs.main(["--config", str(cfg), "errors"]) == 0
    cap = capsys.readouterr()
    assert _FAKE_TOKEN not in cap.out
    assert _FAKE_BASIC_LOGS not in cap.out
    assert _FAKE_TOKEN not in cap.err

    # 2. Invalid JSON body containing raw token and Base64 Basic credential
    state.raw_override = f"bad-json {_FAKE_TOKEN} {_FAKE_BASIC_LOGS}".encode()
    assert obs.main(["--config", str(cfg), "errors"]) == 1
    cap = capsys.readouterr()
    assert _FAKE_TOKEN not in cap.out
    assert _FAKE_TOKEN not in cap.err
    assert _FAKE_BASIC_LOGS not in cap.err
    assert "invalid JSON" in cap.err
    state.raw_override = None

    # 3. HTTP 500 error whose body echoes the token
    state.status_code = 500
    state.error_body = f"upstream leaked {_FAKE_TOKEN} {_FAKE_BASIC_LOGS}"
    assert obs.main(["--config", str(cfg), "errors"]) == 1
    cap = capsys.readouterr()
    assert _FAKE_TOKEN not in cap.out
    assert _FAKE_TOKEN not in cap.err
    assert _FAKE_BASIC_LOGS not in cap.err
    assert "HTTP 500" in cap.err

    # 4. Redirect blocked (302) so Authorization header is never followed
    state.status_code = 200
    state.redirect_location = f"{base_url}/other"
    assert obs.main(["--config", str(cfg), "errors"]) == 1
    cap = capsys.readouterr()
    assert _FAKE_TOKEN not in cap.out
    assert _FAKE_TOKEN not in cap.err
    assert "HTTP 302" in cap.err
    assert all(r.path != "/other" for r in state.requests)

    # 5. Connection / URLError containing token text
    def _boom_urlopen(request: Request, timeout: float) -> Any:
        raise URLError(f"boom {_FAKE_TOKEN} {_FAKE_BASIC_LOGS}")

    monkeypatch.setattr(obs, "urlopen", _boom_urlopen)
    assert obs.main(["--config", str(cfg), "errors"]) == 1
    cap = capsys.readouterr()
    assert _FAKE_TOKEN not in cap.out
    assert _FAKE_TOKEN not in cap.err
    assert _FAKE_BASIC_LOGS not in cap.err
    assert "URLError" in cap.err


def test_http_429_stops_without_retry(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    state.status_code = 429
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "alerts"])
    err = capsys.readouterr().err

    assert code == 1
    assert "429" in err
    assert len(state.requests) == 1


def test_oversized_response_rejected(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.raw_override = b"x" * (obs.MAX_RESPONSE_BYTES + 1)
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    code = obs.main(["--config", str(cfg), "errors"])
    err = capsys.readouterr().err

    assert code == 1
    assert "exceeded" in err


def test_missing_token_names_runbook_section(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)

    def _raise_missing(*args: object, **kwargs: object) -> str:
        raise obs.MissingTokenError(f"Missing token; see {_RUNBOOK_MARKER}")

    monkeypatch.setattr(obs, "read_keychain_token", _raise_missing)

    code = obs.main(["--config", str(cfg), "errors"])
    err = capsys.readouterr().err

    assert code == 1
    assert _RUNBOOK_MARKER in err
    assert state.requests == []


def test_missing_config_file_names_runbook_section(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "nope.env"

    code = obs.main(["--config", str(missing), "errors"])
    err = capsys.readouterr().err

    assert code == 1
    assert _RUNBOOK_MARKER in err


def test_all_requests_are_get_with_timeout_and_no_redirects(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, state = fake_server
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    seen_timeouts: list[float] = []
    seen_methods: list[str] = []
    real_urlopen = obs.urlopen

    def _spy(request: Request, timeout: float) -> Any:
        seen_timeouts.append(timeout)
        seen_methods.append(request.get_method())
        return real_urlopen(request, timeout=timeout)

    monkeypatch.setattr(obs, "urlopen", _spy)

    assert obs.main(["--config", str(cfg), "errors"]) == 0
    assert seen_methods == ["GET"]
    assert seen_timeouts == [obs.TIMEOUT_SECONDS]
    assert state.requests[0].authorization is not None
    assert state.requests[0].authorization.startswith("Basic ")

    handler = obs._NoRedirect()
    assert handler.redirect_request(Request(base_url), None, 302, "Found", {}, base_url) is None


def test_limit_defaults_to_50_and_caps_at_500_and_client_side(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.loki_body = {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [
                {
                    "stream": {"service": "app"},
                    "values": [[str(1700000000 + i), f"line-{i}"] for i in range(60)],
                }
            ],
        },
    }
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    assert obs.main(["--config", str(cfg), "errors"]) == 0
    out = capsys.readouterr().out
    assert state.requests[-1].query["limit"] == ["50"]
    assert len(out.strip().splitlines()) == 50

    assert obs.main(["--config", str(cfg), "--limit", "500", "errors"]) == 0
    capsys.readouterr()
    assert state.requests[-1].query["limit"] == ["500"]

    assert obs.main(["--config", str(cfg), "--limit", "501", "errors"]) == 1
    assert "1..500" in capsys.readouterr().err

    assert obs.main(["--config", str(cfg), "--limit", "0", "errors"]) == 1
    assert "1..500" in capsys.readouterr().err


def test_non_local_http_url_and_bad_urls_refused(tmp_path: Path) -> None:
    with pytest.raises(obs.ObsError, match="https"):
        obs.check_base_url("http://example.grafana.net")
    with pytest.raises(obs.ObsError, match="credentials, query, or fragment"):
        obs.check_base_url("https://user:pass@example.grafana.net")
    with pytest.raises(obs.ObsError, match="credentials, query, or fragment"):
        obs.check_base_url("https://example.grafana.net?foo=bar")
    with pytest.raises(obs.ObsError, match="credentials, query, or fragment"):
        obs.check_base_url("https://example.grafana.net#frag")

    obs.check_base_url("https://example.grafana.net")
    obs.check_base_url("http://127.0.0.1:3100")
    obs.check_base_url("http://localhost:3100")
    obs.check_base_url("http://[::1]:3100")

    cfg = tmp_path / ".env.obs"
    cfg.write_text(
        "GRAFANA_READ_LOGS_URL=https://logs.example.net\n"
        "GRAFANA_READ_LOGS_USER=\n"
        "GRAFANA_READ_METRICS_URL=https://metrics.example.net\n"
        "GRAFANA_READ_METRICS_USER=2002\n",
        encoding="utf-8",
    )
    with pytest.raises(obs.MissingConfigError, match="GRAFANA_READ_LOGS_USER"):
        obs.load_config(cfg)


@pytest.mark.parametrize(
    "bad_id",
    [
        pytest.param('abc" or "1"="1', id="quote-injection"),
        pytest.param("req} | json", id="brace-injection"),
        pytest.param("", id="empty"),
        pytest.param("a" * 65, id="too-long"),
    ],
)
def test_request_id_rejects_logql_injection(
    bad_id: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = obs.main(["request", bad_id])
    err = capsys.readouterr().err

    assert code == 1
    assert "Invalid request/trace ID" in err


def test_unknown_metric_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    code = obs.main(["metric", "not-a-real-metric"])
    err = capsys.readouterr().err

    assert code == 1
    assert "Unknown metric" in err


def test_redacts_user_id_and_sensitive_fields_from_logs_and_traces(
    fake_server: tuple[str, _FakeServerState],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base_url, state = fake_server
    state.loki_body["data"]["result"][0]["values"].extend(
        [
            ["1700000001", "contact józef.nowak@poczta.pl user_id=usr_txt ip=192.0.2.9"],
            ["1700000002", 'prefix: {"email": "a@b.pl", "full_name": "Jan"}'],
            ["1700000003", '[{"name": "Anna", "token": "tok123"}]'],
        ]
    )
    cfg = _write_config(tmp_path, base_url)
    monkeypatch.setattr(obs, "read_keychain_token", lambda *a, **kw: _FAKE_TOKEN)

    assert obs.main(["--config", str(cfg), "request", _TRACE_ID]) == 0
    out = capsys.readouterr().out

    for forbidden in (
        "usr_secret_99",
        "usr_42",
        "usr_otel",
        "usr_txt",
        "athlete@example.com",
        "user@example.com",
        "a@example.com",
        "józef.nowak@poczta.pl",
        "a@b.pl",
        "Jan",
        "Anna",
        "tok123",
        "203.0.113.7",
        "198.51.100.1",
        "198.51.100.2",
        "192.0.2.9",
        _FAKE_TOKEN,
        _FAKE_BASIC_LOGS,
    ):
        assert forbidden not in out
    assert "[REDACTED]" in out
    assert "[EMAIL]" in out


def test_keychain_reader_uses_security_framework_in_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()

    freed: list[int | None] = []
    seen_args: list[tuple[bytes, int, bytes, int]] = []
    last_addr: list[int] = []

    class _FakeSecurityLib:
        def __init__(self, status: int, secret: bytes) -> None:
            self._status = status
            self._secret = secret
            self.SecKeychainFindGenericPassword = self._find
            self.SecKeychainItemFreeContent = self._free

        def _find(
            self,
            keychain: object,
            service_len: ctypes.c_uint32,
            service: bytes,
            account_len: ctypes.c_uint32,
            account: bytes,
            pw_len_ptr: Any,
            pw_data_ptr: Any,
            item_ref: object,
        ) -> int:
            seen_args.append((service, service_len.value, account, account_len.value))
            if self._status != 0:
                return self._status
            buf = ctypes.create_string_buffer(self._secret, max(len(self._secret), 1))
            addr = ctypes.addressof(buf)
            last_addr.append(addr)
            pw_len_ptr._obj.value = len(self._secret)
            pw_data_ptr._obj.value = addr
            self._keepalive = buf
            return 0

        def _free(self, attr_list: object, data: ctypes.c_void_p) -> int:
            freed.append(data.value)
            return 0

    monkeypatch.setattr(sys, "platform", "darwin")

    # 1. Happy path verifies service/account bytes & lengths and freed address
    monkeypatch.setattr(ctypes, "CDLL", lambda path: _FakeSecurityLib(0, _FAKE_TOKEN.encode()))
    assert obs.read_keychain_token() == _FAKE_TOKEN
    assert seen_args[-1] == (
        obs.KEYCHAIN_SERVICE.encode("utf-8"),
        len(obs.KEYCHAIN_SERVICE),
        obs.KEYCHAIN_ACCOUNT.encode("utf-8"),
        len(obs.KEYCHAIN_ACCOUNT),
    )
    assert freed[-1] == last_addr[-1]

    # 2. Empty or whitespace-only password still frees buffer before raising MissingTokenError
    freed.clear()
    monkeypatch.setattr(ctypes, "CDLL", lambda path: _FakeSecurityLib(0, b""))
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()
    assert freed == [last_addr[-1]]

    freed.clear()
    monkeypatch.setattr(ctypes, "CDLL", lambda path: _FakeSecurityLib(0, b" \n\t "))
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()
    assert freed == [last_addr[-1]]

    # 2b. Surrounding whitespace is stripped from Keychain tokens
    monkeypatch.setattr(
        ctypes, "CDLL", lambda path: _FakeSecurityLib(0, f"  {_FAKE_TOKEN}\n".encode())
    )
    assert obs.read_keychain_token() == _FAKE_TOKEN

    # 3. Non-UTF-8 secret raises MissingTokenError naming runbook
    monkeypatch.setattr(ctypes, "CDLL", lambda path: _FakeSecurityLib(0, b"\xff\xfe"))
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()

    # 4. Not found status raises MissingTokenError naming runbook
    monkeypatch.setattr(ctypes, "CDLL", lambda path: _FakeSecurityLib(-25300, b""))
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()

    # 5. CDLL OSError raises MissingTokenError naming runbook
    def _fail_cdll(path: str) -> Any:
        raise OSError("missing framework")

    monkeypatch.setattr(ctypes, "CDLL", _fail_cdll)
    with pytest.raises(obs.MissingTokenError, match=_RUNBOOK_MARKER):
        obs.read_keychain_token()


def test_runbook_documents_token_and_config_steps() -> None:
    text = _RUNBOOK_PATH.read_text(encoding="utf-8")
    assert "### 11.11 Read-only telemetry token (agents, ADR-0038)" in text
    assert "ai-trainer-grafana-read" in text
    assert "security add-generic-password" in text
    assert ".env.obs" in text
    assert "logs:read" in text
    assert "metrics:read" in text
    assert "traces:read" in text
    assert "alerts:read" in text
    assert "honest-mistake guard" in text
    assert "http://localhost:3100" in text
    assert "http://localhost:9090" in text
    assert "README.md" in text


def test_edge_cases_for_parsing_config_redaction_and_responses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(obs.ObsError, match="Invalid --since"):
        obs.parse_duration("0h")

    incomplete = tmp_path / "incomplete.env"
    incomplete.write_text("# comment\n\nGRAFANA_READ_LOGS_URL=http://127.0.0.1:3100\n")
    with pytest.raises(obs.MissingConfigError, match=_RUNBOOK_MARKER):
        obs.load_config(incomplete)

    bad_encoding = tmp_path / "bad.env"
    bad_encoding.write_bytes(b"\xff\xfe")
    with pytest.raises(obs.MissingConfigError, match=_RUNBOOK_MARKER):
        obs.load_config(bad_encoding)

    assert obs._secret_values("") == ()
    assert obs._auth_header("http://127.0.0.1:3100", "", _FAKE_TOKEN, "U") is None
    assert (
        obs._auth_header("https://logs.example.net", "1001", _FAKE_TOKEN, "U")
        == f"Basic {_FAKE_BASIC_LOGS}"
    )
    with pytest.raises(obs.ObsError, match="must be set"):
        obs._auth_header("https://logs.example.net", "", _FAKE_TOKEN, "GRAFANA_READ_LOGS_USER")

    assert obs._redact_log_line("plain user@example.com", (_FAKE_TOKEN,)) == "plain [EMAIL]"
    assert obs._redact_log_line("{bad json user@example.com", (_FAKE_TOKEN,)) == "{bad json [EMAIL]"
    assert obs._try_redact_json_text("42", (_FAKE_TOKEN,)) is None
    assert obs._latest_sample_summary({"data": {"result": []}}, (_FAKE_TOKEN,)) == "no_data"
    assert (
        obs._latest_sample_summary({"data": {"result": [{"values": []}]}}, (_FAKE_TOKEN,))
        == "no_data"
    )

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def read(self, size: int = -1) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(obs, "urlopen", lambda req, timeout: _FakeResp(b"[]"))
    with pytest.raises(obs.ObsError, match="unexpected JSON shape"):
        obs._get_json("http://127.0.0.1:3100", auth_header=None, secrets=(), noun="Loki")


def test_r2_low_redaction_and_url_edge_cases() -> None:
    # Prefixed JSON array is redacted rather than falling back to unredacted raw string.
    prefixed_array = obs._redact_log_line('prefix: [{"user_id": "usr_123", "name": "Anna"}]', ())
    assert "usr_123" not in prefixed_array
    assert "Anna" not in prefixed_array
    assert "[REDACTED]" in prefixed_array

    # Unquoted Bearer/Basic authorization values are fully redacted.
    bearer_line = obs._redact_log_line("authorization=Bearer other-secret-token done", ())
    assert "other-secret-token" not in bearer_line
    assert "authorization=[REDACTED]" in bearer_line

    basic_line = obs._redact_log_line(
        "http.request.header.authorization=Basic b3RoZXI6c2VjcmV0 ok", ()
    )
    assert "b3RoZXI6c2VjcmV0" not in basic_line
    assert "http.request.header.authorization=[REDACTED]" in basic_line

    # Empty URL delimiters (?, #, @) are refused.
    for bad_url in (
        "https://@logs.example.net",
        "https://logs.example.net?",
        "https://logs.example.net#",
    ):
        with pytest.raises(obs.ObsError, match="credentials, query, or fragment"):
            obs.check_base_url(bad_url)


def test_common_flags_accepted_before_or_after_subcommand() -> None:
    parser = obs._build_parser()
    before = parser.parse_args(["--since", "2h", "--wide", "--limit", "10", "errors"])
    after = parser.parse_args(["errors", "--since", "2h", "--wide", "--limit", "10"])
    for parsed in (before, after):
        assert parsed.command == "errors"
        assert parsed.since == "2h"
        assert parsed.wide is True
        assert parsed.limit == 10
