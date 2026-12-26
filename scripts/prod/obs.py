"""Query production telemetry with a read-only Grafana Cloud token (ADR-0038, #797).

Stdlib only. Uses a separate read-only Cloud Access Policy token stored in the
macOS Keychain (never Alloy's ingestion credential) and a git-ignored `.env.obs`
config file. See `deploy/RUNBOOK.md#1111-read-only-telemetry-token-agents-adr-0038`.

Subcommands:
    errors          Recent app ERROR/CRITICAL and 5xx access lines (Loki query_range)
    jobs            Scheduled backup/purge/deploy outcome lines (Loki query_range)
    deploys         Deploy outcome lines (Loki query_range)
    alerts          Evaluate committed rules from deploy/grafana/alerts.json
    request <id>    Loki lines for a request_id/trace_id, plus Tempo trace if configured
    metric <name>   Allowlisted dashboard panel query from overview.json
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

KEYCHAIN_SERVICE = "ai-trainer-grafana-read"
KEYCHAIN_ACCOUNT = "obs"
DEFAULT_CONFIG_PATH = Path(".env.obs")
RUNBOOK_SECTION = "deploy/RUNBOOK.md#1111-read-only-telemetry-token-agents-adr-0038"
DEFAULT_SINCE = "1h"
MAX_WINDOW_SECONDS = 86400
DEFAULT_LIMIT = 50
MAX_LIMIT = 500
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
TIMEOUT_SECONDS = 10

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ALERTS_PATH = _REPO_ROOT / "deploy" / "grafana" / "alerts.json"
_SECURITY_FRAMEWORK_PATH = "/System/Library/Frameworks/Security.framework/Security"

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_DURATION_PATTERN = re.compile(r"^([1-9][0-9]*)([smhd])$")
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TRACE_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")
_EMAIL_PATTERN = re.compile(r"[\w.%+-]+(?:@|%40)(?:[^\W_]|-|\.)+\.[^\W\d_]{2,}")

SENSITIVE_KEYS = frozenset(
    {
        "user_id",
        "user.id",
        "enduser.id",
        "email",
        "name",
        "full_name",
        "ip",
        "client_ip",
        "client.address",
        "net.peer.ip",
        "http.client_ip",
        "remote_addr",
        "remote_ip",
        "x-forwarded-for",
        "cf-connecting-ip",
        "authorization",
        "http.request.header.authorization",
        "token",
        "cookie",
        "http.request.header.cookie",
        "set-cookie",
        "http.response.header.set-cookie",
        "password",
        "secret",
    }
)

_SENSITIVE_KEY_ALTERNATION = "|".join(
    re.escape(k) for k in sorted(SENSITIVE_KEYS, key=len, reverse=True)
)
_LOGFMT_SENSITIVE_PATTERN = re.compile(
    rf"(?i)(?<![\w.-])({_SENSITIVE_KEY_ALTERNATION})="
    r'("[^"]*"|\'[^\']*\'|(?:(?:Bearer|Basic)\s+)?[^\s,;]+)'
)

ERRORS_QUERY = '{service="app"} | json | level=~"ERROR|CRITICAL" or status >= 500'
JOBS_QUERY = '{job=~"backup|purge|deploy"} |= "result="'
DEPLOYS_QUERY = '{job="deploy"} |= "result="'

METRICS: dict[str, str] = {
    "5xx-rate": (
        '(sum(rate(http_server_request_duration_seconds_count{job="ai-trainer", '
        'http_response_status_class="5xx"}[$__rate_interval])) or vector(0)) / '
        'sum(rate(http_server_request_duration_seconds_count{job="ai-trainer"}[$__rate_interval]))'
    ),
    "request-duration-p50": (
        "histogram_quantile(0.5, sum by (le) "
        '(rate(http_server_request_duration_seconds_bucket{job="ai-trainer"}[$__rate_interval])))'
    ),
    "request-duration-p95": (
        "histogram_quantile(0.95, sum by (le) "
        '(rate(http_server_request_duration_seconds_bucket{job="ai-trainer"}[$__rate_interval])))'
    ),
    "log-turn-p50": (
        "histogram_quantile(0.5, sum by (le) "
        '(rate(ai_trainer_log_turn_duration_seconds_bucket{job="ai-trainer"}[$__rate_interval])))'
    ),
    "log-turn-p95": (
        "histogram_quantile(0.95, sum by (le) "
        '(rate(ai_trainer_log_turn_duration_seconds_bucket{job="ai-trainer"}[$__rate_interval])))'
    ),
    "model-calls-per-day": (
        "sum by (template_id) ("
        '(increase(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"}[1d]) '
        'and ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"} offset 1d) '
        'or last_over_time(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"}[1d]))'
    ),
    "model-errors-per-day": (
        "sum by (template_id) ("
        '(increase(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer", '
        'outcome=~"error|timeout"}[1d]) '
        'and ai_trainer_llm_call_duration_seconds_count{job="ai-trainer", '
        'outcome=~"error|timeout"} offset 1d) '
        'or last_over_time(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer", '
        'outcome=~"error|timeout"}[1d])) '
        "or sum by (template_id) ("
        '(increase(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"}[1d]) '
        'and ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"} offset 1d) '
        'or last_over_time(ai_trainer_llm_call_duration_seconds_count{job="ai-trainer"}[1d])) * 0'
    ),
    "model-cost-per-day": (
        "sum by (template_id) ("
        '(increase(ai_trainer_llm_call_cost_USD_total{job="ai-trainer"}[1d]) '
        'and ai_trainer_llm_call_cost_USD_total{job="ai-trainer"} offset 1d) '
        'or last_over_time(ai_trainer_llm_call_cost_USD_total{job="ai-trainer"}[1d]))'
    ),
    "rate-limit-refusals": (
        "sum by (limit_kind) ("
        '(increase(ai_trainer_rate_limit_refusals_total{job="ai-trainer"}[1d]) '
        'and ai_trainer_rate_limit_refusals_total{job="ai-trainer"} offset 1d) '
        'or last_over_time(ai_trainer_rate_limit_refusals_total{job="ai-trainer"}[1d])) '
        'or on () label_replace(vector(0), "limit_kind", "none", "", "")'
    ),
    "cpu": (
        '1 - avg(rate(node_cpu_seconds_total{instance="ai-trainer-prod", '
        'mode="idle"}[$__rate_interval]))'
    ),
    "memory": (
        '1 - node_memory_MemAvailable_bytes{instance="ai-trainer-prod"} / '
        'node_memory_MemTotal_bytes{instance="ai-trainer-prod"}'
    ),
    "disk": (
        '1 - node_filesystem_avail_bytes{instance="ai-trainer-prod", mountpoint="/"} / '
        'node_filesystem_size_bytes{instance="ai-trainer-prod", mountpoint="/"}'
    ),
    "pg-connections": (
        'sum(pg_stat_database_numbackends{instance="ai-trainer-prod", datname="ai_trainer"})'
    ),
    "pg-max-connections": ('max(pg_settings_max_connections{instance="ai-trainer-prod"})'),
}


class ObsError(Exception):
    """Base error whose message is safe to display without secret material."""


class MissingConfigError(ObsError):
    """Raised when the `.env.obs` config file is missing or incomplete."""


class MissingTokenError(ObsError):
    """Raised when the read-only Grafana token cannot be loaded from Keychain."""


class RateLimitedError(ObsError):
    """Raised immediately on HTTP 429 with zero retries."""


class NotFoundError(ObsError):
    """Raised on HTTP 404 (used for optional Tempo trace lookups)."""


@dataclass(frozen=True)
class ObsConfig:
    logs_url: str
    logs_user: str
    metrics_url: str
    metrics_user: str
    tempo_url: str = ""
    tempo_user: str = ""


@dataclass(frozen=True)
class QueryContext:
    config: ObsConfig
    token: str
    since_seconds: int
    limit: int
    secrets: tuple[str, ...] = ()


class _NoRedirect(HTTPRedirectHandler):
    """Never follow redirects so Authorization headers cannot leave the target host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> Request | None:  # noqa: ANN401 -- stdlib signature
        return None


_OPENER = build_opener(_NoRedirect)


def urlopen(request: Request, timeout: float) -> Any:  # noqa: ANN401 -- stdlib response object
    return _OPENER.open(request, timeout=timeout)


def _secret_values(token: str, config: ObsConfig | None = None) -> tuple[str, ...]:
    if not token:
        return ()
    values = [token]
    if config is not None:
        seen_users: set[str] = set()
        for user in (config.logs_user, config.metrics_user, config.tempo_user):
            if user and user not in seen_users:
                seen_users.add(user)
                values.append(base64.b64encode(f"{user}:{token}".encode()).decode("ascii"))
    return tuple(values)


def parse_duration(value: str) -> int:
    match = _DURATION_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ObsError(f"Invalid --since duration {value!r}; expected Ns, Nm, Nh, or Nd.")
    amount = int(match.group(1))
    unit = match.group(2)
    return amount * _DURATION_UNITS[unit]


def check_window(since_seconds: int, *, wide: bool) -> None:
    if since_seconds > MAX_WINDOW_SECONDS and not wide:
        raise ObsError(
            "Query window exceeds 24h; pass --wide to allow wider windows (no request sent)."
        )


def check_limit(limit: int) -> int:
    if limit < 1 or limit > MAX_LIMIT:
        raise ObsError(f"--limit must be in range 1..{MAX_LIMIT}.")
    return limit


def check_request_id(request_id: str) -> str:
    if not _REQUEST_ID_PATTERN.fullmatch(request_id):
        raise ObsError(
            "Invalid request/trace ID; expected 1..64 characters matching [A-Za-z0-9._-]."
        )
    return request_id


def check_metric_name(name: str) -> str:
    if name not in METRICS:
        known = ", ".join(sorted(METRICS))
        raise ObsError(f"Unknown metric {name!r}; allowed: {known}.")
    return name


def check_base_url(url: str) -> None:
    parts = urlsplit(url)
    if "@" in parts.netloc or "?" in url or "#" in url:
        raise ObsError("Telemetry URL must not contain credentials, query, or fragment.")
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return
    raise ObsError("Telemetry URL must be https (http is allowed only for localhost).")


def _validate_config_endpoint(url: str, user: str, user_env_name: str) -> None:
    check_base_url(url)
    if urlsplit(url).scheme == "https" and not user:
        raise MissingConfigError(
            f"{user_env_name} must be set for remote https telemetry endpoints; "
            f"see {RUNBOOK_SECTION}."
        )


def load_config(path: Path) -> ObsConfig:
    if not path.is_file():
        raise MissingConfigError(f"Missing config file {path}; see {RUNBOOK_SECTION}.")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise MissingConfigError(
            f"Could not read config file {path} ({type(error).__name__}); see {RUNBOOK_SECTION}."
        ) from None

    values: dict[str, str] = {}
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip('"').strip("'")

    logs_url = values.get("GRAFANA_READ_LOGS_URL", "")
    metrics_url = values.get("GRAFANA_READ_METRICS_URL", "")
    if not logs_url or not metrics_url:
        raise MissingConfigError(
            f"Config {path} must define GRAFANA_READ_LOGS_URL and GRAFANA_READ_METRICS_URL; "
            f"see {RUNBOOK_SECTION}."
        )
    logs_user = values.get("GRAFANA_READ_LOGS_USER", "")
    metrics_user = values.get("GRAFANA_READ_METRICS_USER", "")
    tempo_url = values.get("GRAFANA_READ_TEMPO_URL", "")
    tempo_user = values.get("GRAFANA_READ_TEMPO_USER", "")

    _validate_config_endpoint(logs_url, logs_user, "GRAFANA_READ_LOGS_USER")
    _validate_config_endpoint(metrics_url, metrics_user, "GRAFANA_READ_METRICS_USER")
    if tempo_url:
        _validate_config_endpoint(tempo_url, tempo_user, "GRAFANA_READ_TEMPO_USER")

    return ObsConfig(
        logs_url=logs_url.rstrip("/"),
        logs_user=logs_user,
        metrics_url=metrics_url.rstrip("/"),
        metrics_user=metrics_user,
        tempo_url=tempo_url.rstrip("/"),
        tempo_user=tempo_user,
    )


def _configure_security_lib(lib: Any) -> tuple[Any, Any]:  # noqa: ANN401 -- ctypes CDLL or test stub
    find_fn = lib.SecKeychainFindGenericPassword
    free_fn = lib.SecKeychainItemFreeContent
    if hasattr(find_fn, "argtypes"):  # pragma: no cover -- only true on real macOS lib
        find_fn.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
        ]
        find_fn.restype = ctypes.c_int32
        free_fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        free_fn.restype = ctypes.c_int32
    return find_fn, free_fn


def _current_platform() -> str:
    return sys.platform


@contextmanager
def _keychain_lock() -> Iterator[None]:
    """Serialize macOS Keychain lookups so authorization prompts never stack."""
    lock_path = Path(tempfile.gettempdir()) / f"ai-trainer-keychain-{os.getuid()}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def read_keychain_token(
    service: str = KEYCHAIN_SERVICE,
    account: str = KEYCHAIN_ACCOUNT,
) -> str:
    if _current_platform() != "darwin":
        raise MissingTokenError(
            f"Keychain lookup is only supported on macOS; see {RUNBOOK_SECTION}."
        )
    try:
        lib = ctypes.CDLL(_SECURITY_FRAMEWORK_PATH)
    except OSError as error:
        raise MissingTokenError(
            f"Failed to load Security.framework ({type(error).__name__}); see {RUNBOOK_SECTION}."
        ) from None
    find_fn, free_fn = _configure_security_lib(lib)

    service_bytes = service.encode("utf-8")
    account_bytes = account.encode("utf-8")
    pw_len = ctypes.c_uint32(0)
    pw_data = ctypes.c_void_p(None)

    with _keychain_lock():
        status = find_fn(
            None,
            ctypes.c_uint32(len(service_bytes)),
            service_bytes,
            ctypes.c_uint32(len(account_bytes)),
            account_bytes,
            ctypes.byref(pw_len),
            ctypes.byref(pw_data),
            None,
        )
    if status != 0:
        raise MissingTokenError(
            f"Missing Keychain token for service {service!r}; see {RUNBOOK_SECTION}."
        )
    try:
        if not pw_data.value or pw_len.value == 0:
            raise MissingTokenError(
                f"Empty Keychain token for service {service!r}; see {RUNBOOK_SECTION}."
            )
        raw = ctypes.string_at(pw_data.value, pw_len.value)
    finally:
        if pw_data.value:
            free_fn(None, pw_data)
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise MissingTokenError(
            f"Keychain token is not valid UTF-8 ({type(error).__name__}); see {RUNBOOK_SECTION}."
        ) from None
    if not token:
        raise MissingTokenError(
            f"Empty Keychain token for service {service!r}; see {RUNBOOK_SECTION}."
        )
    return token


def _auth_header(base_url: str, user: str, token: str, user_env_name: str) -> str | None:
    parts = urlsplit(base_url)
    if not user:
        if parts.scheme == "https":
            raise ObsError(f"{user_env_name} must be set for remote https telemetry endpoints.")
        return None
    credentials = f"{user}:{token}".encode()
    encoded = base64.b64encode(credentials).decode("ascii")
    return f"Basic {encoded}"


def _scrub_secrets(text: str, secrets: Sequence[str]) -> str:
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    return result


def _redact_string(value: str, secrets: Sequence[str]) -> str:
    scrubbed = _scrub_secrets(value, secrets)
    masked = _EMAIL_PATTERN.sub("[EMAIL]", scrubbed)
    return _LOGFMT_SENSITIVE_PATTERN.sub(r"\1=[REDACTED]", masked)


def _redact_attribute_entry(entry: dict[str, Any], secrets: Sequence[str]) -> dict[str, Any]:
    key = entry.get("key")
    if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
        return {"key": key, "value": {"stringValue": "[REDACTED]"}}
    return {k: redact_value(v, secrets) for k, v in entry.items()}


def redact_value(value: Any, secrets: Sequence[str]) -> Any:  # noqa: ANN401 -- arbitrary JSON payload
    if isinstance(value, str):
        return _redact_string(value, secrets)
    if isinstance(value, list):
        return [
            _redact_attribute_entry(item, secrets)
            if isinstance(item, dict) and "key" in item and "value" in item
            else redact_value(item, secrets)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if k.lower() in SENSITIVE_KEYS else redact_value(v, secrets)
            for k, v in value.items()
        }
    return value


def _try_redact_json_text(text: str, secrets: Sequence[str]) -> str | None:
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, (dict, list)):
        return json.dumps(redact_value(parsed, secrets), sort_keys=True)
    return None


def _redact_log_line(line: str, secrets: Sequence[str]) -> str:
    stripped = line.strip()
    if stripped.startswith(("{", "[")):
        redacted = _try_redact_json_text(stripped, secrets)
        if redacted is not None:
            return redacted
    for idx, ch in enumerate(stripped):
        if idx > 0 and ch in "{[":
            redacted = _try_redact_json_text(stripped[idx:], secrets)
            if redacted is not None:
                prefix = _redact_string(stripped[:idx], secrets)
                return f"{prefix}{redacted}"
    return _redact_string(line, secrets)


def _get_json(
    url: str,
    *,
    auth_header: str | None,
    secrets: Sequence[str],
    noun: str,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if auth_header is not None:
        headers["Authorization"] = auth_header
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw: bytes = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        if code == 429:
            raise RateLimitedError("Rate limited (HTTP 429); stopping with no retry.") from None
        if code == 404:
            raise NotFoundError(f"{noun} answered HTTP 404.") from None
        raise ObsError(f"{noun} answered HTTP {code}.") from None
    except (URLError, OSError, ValueError, HTTPException) as error:
        raise ObsError(f"{noun} request failed ({type(error).__name__}).") from None

    if len(raw) > MAX_RESPONSE_BYTES:
        raise ObsError(f"{noun} response exceeded {MAX_RESPONSE_BYTES} bytes.")
    try:
        payload: object = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ObsError(_scrub_secrets(f"{noun} returned invalid JSON.", secrets)) from None
    if not isinstance(payload, dict):
        raise ObsError(f"{noun} returned unexpected JSON shape.")
    return payload


def _loki_query_range(ctx: QueryContext, expr: str) -> dict[str, Any]:
    now_ns = int(time.time() * 1_000_000_000)
    start_ns = now_ns - ctx.since_seconds * 1_000_000_000
    params = urlencode(
        {
            "query": expr,
            "start": str(start_ns),
            "end": str(now_ns),
            "limit": str(ctx.limit),
            "direction": "backward",
        }
    )
    url = f"{ctx.config.logs_url}/loki/api/v1/query_range?{params}"
    auth = _auth_header(
        ctx.config.logs_url,
        ctx.config.logs_user,
        ctx.token,
        "GRAFANA_READ_LOGS_USER",
    )
    return _get_json(url, auth_header=auth, secrets=ctx.secrets, noun="Loki")


def _loki_instant_via_range(ctx: QueryContext, expr: str) -> dict[str, Any]:
    # ADR-0038:20 allowlists only GET /loki/api/v1/query_range (never /loki/api/v1/query).
    now_ns = int(time.time() * 1_000_000_000)
    start_ns = now_ns - 60 * 1_000_000_000
    params = urlencode(
        {
            "query": expr,
            "start": str(start_ns),
            "end": str(now_ns),
            "step": "60s",
            "limit": "1",
        }
    )
    url = f"{ctx.config.logs_url}/loki/api/v1/query_range?{params}"
    auth = _auth_header(
        ctx.config.logs_url,
        ctx.config.logs_user,
        ctx.token,
        "GRAFANA_READ_LOGS_USER",
    )
    return _get_json(url, auth_header=auth, secrets=ctx.secrets, noun="Loki")


def _prom_query(ctx: QueryContext, expr: str) -> dict[str, Any]:
    now_s = int(time.time())
    params = urlencode({"query": expr, "time": str(now_s)})
    url = f"{ctx.config.metrics_url}/api/v1/query?{params}"
    auth = _auth_header(
        ctx.config.metrics_url,
        ctx.config.metrics_user,
        ctx.token,
        "GRAFANA_READ_METRICS_USER",
    )
    return _get_json(url, auth_header=auth, secrets=ctx.secrets, noun="Metrics")


def _prom_query_range(ctx: QueryContext, expr: str) -> dict[str, Any]:
    now_s = int(time.time())
    start_s = now_s - ctx.since_seconds
    step = "60s" if ctx.since_seconds <= MAX_WINDOW_SECONDS else "3600s"
    params = urlencode(
        {
            "query": expr,
            "start": str(start_s),
            "end": str(now_s),
            "step": step,
        }
    )
    url = f"{ctx.config.metrics_url}/api/v1/query_range?{params}"
    auth = _auth_header(
        ctx.config.metrics_url,
        ctx.config.metrics_user,
        ctx.token,
        "GRAFANA_READ_METRICS_USER",
    )
    return _get_json(url, auth_header=auth, secrets=ctx.secrets, noun="Metrics")


def _tempo_get_trace(ctx: QueryContext, trace_id: str) -> dict[str, Any]:
    url = f"{ctx.config.tempo_url}/api/traces/{trace_id}"
    auth = _auth_header(
        ctx.config.tempo_url,
        ctx.config.tempo_user,
        ctx.token,
        "GRAFANA_READ_TEMPO_USER",
    )
    return _get_json(url, auth_header=auth, secrets=ctx.secrets, noun="Tempo")


def _format_loki_streams(payload: dict[str, Any], secrets: Sequence[str], *, limit: int) -> str:
    data = payload.get("data", {})
    streams = data.get("result", []) if isinstance(data, dict) else []
    lines: list[str] = []
    for stream in streams:
        values = stream.get("values", []) if isinstance(stream, dict) else []
        for entry in values:
            if len(lines) >= limit:
                return "\n".join(lines)
            if isinstance(entry, list) and len(entry) >= 2:
                ts, msg = str(entry[0]), str(entry[1])
                lines.append(f"{ts} {_redact_log_line(msg, secrets)}")
    return "\n".join(lines) if lines else "(no matching log lines)"


def _format_series_sample(series: dict[str, Any], secrets: Sequence[str]) -> str | None:
    sample: object = None
    if "value" in series:
        sample = series["value"]
    else:
        values = series.get("values", [])
        if values:
            sample = values[-1]
    if not isinstance(sample, list) or len(sample) < 2:
        return None
    val_text = _redact_string(str(sample[1]), secrets)
    metric = series.get("metric", {})
    if isinstance(metric, dict) and metric:
        labels = ",".join(
            f"{k}={_redact_string(str(v), secrets)}" for k, v in sorted(metric.items())
        )
        return f"{labels}: {val_text}"
    return val_text


def _latest_sample_summary(payload: dict[str, Any], secrets: Sequence[str]) -> str:
    data = payload.get("data", {})
    result = data.get("result", []) if isinstance(data, dict) else []
    parts = [
        formatted
        for series in result
        if isinstance(series, dict)
        and (formatted := _format_series_sample(series, secrets)) is not None
    ]
    return ", ".join(parts) if parts else "no_data"


def _cmd_alerts(ctx: QueryContext) -> str:
    alerts_data = json.loads(_ALERTS_PATH.read_text(encoding="utf-8"))
    lines: list[str] = []
    for rule in alerts_data["rules"]:
        uid = rule["uid"]
        title = rule["title"]
        for item in rule["data"]:
            ds_uid = item.get("datasourceUid")
            if ds_uid not in {"__PROMETHEUS_UID__", "__LOKI_UID__"}:
                continue
            expr = item["model"]["expr"]
            if ds_uid == "__LOKI_UID__":
                payload = _loki_instant_via_range(ctx, expr)
            else:
                payload = _prom_query(ctx, expr)
            summary = _latest_sample_summary(payload, ctx.secrets)
            lines.append(f"{uid} ({title}): {summary}")
    return "\n".join(lines)


def _cmd_request(ctx: QueryContext, req_id: str) -> str:
    is_hex32 = _TRACE_ID_PATTERN.fullmatch(req_id) is not None
    if is_hex32:
        normalized = req_id.lower()
        expr = f'{{service="app"}} | json | trace_id="{normalized}" or request_id="{normalized}"'
    else:
        normalized = req_id
        expr = f'{{service="app"}} | json | request_id="{normalized}"'

    logs_payload = _loki_query_range(ctx, expr)
    parts = [_format_loki_streams(logs_payload, ctx.secrets, limit=ctx.limit)]
    if is_hex32 and ctx.config.tempo_url:
        try:
            trace_payload = _tempo_get_trace(ctx, normalized)
        except NotFoundError:
            parts.append("(tempo trace not found)")
        else:
            redacted_trace = redact_value(trace_payload, ctx.secrets)
            parts.append(json.dumps(redacted_trace, indent=2, sort_keys=True))
    return "\n".join(parts)


def _cmd_metric(ctx: QueryContext, metric_name: str) -> str:
    rate_interval = "5m" if ctx.since_seconds <= MAX_WINDOW_SECONDS else "1h"
    expr = METRICS[metric_name].replace("$__rate_interval", rate_interval)
    payload = _prom_query_range(ctx, expr)
    return json.dumps(redact_value(payload, ctx.secrets), indent=2, sort_keys=True)


def _dispatch(args: argparse.Namespace, ctx: QueryContext) -> str:
    cmd = args.command
    if cmd == "errors":
        return _format_loki_streams(
            _loki_query_range(ctx, ERRORS_QUERY), ctx.secrets, limit=ctx.limit
        )
    if cmd == "jobs":
        return _format_loki_streams(
            _loki_query_range(ctx, JOBS_QUERY), ctx.secrets, limit=ctx.limit
        )
    if cmd == "deploys":
        return _format_loki_streams(
            _loki_query_range(ctx, DEPLOYS_QUERY), ctx.secrets, limit=ctx.limit
        )
    if cmd == "alerts":
        return _cmd_alerts(ctx)
    if cmd == "request":
        return _cmd_request(ctx, args.id)
    return _cmd_metric(ctx, args.name)


def _add_common_flags(target: argparse.ArgumentParser, *, use_suppress: bool) -> None:
    def _default(value: object) -> object:
        return argparse.SUPPRESS if use_suppress else value

    target.add_argument(
        "--config",
        type=Path,
        default=_default(DEFAULT_CONFIG_PATH),
        help="Path to .env.obs config file (default: .env.obs).",
    )
    target.add_argument(
        "--since",
        default=_default(DEFAULT_SINCE),
        help="Lookback window (Ns, Nm, Nh, Nd; default: 1h).",
    )
    target.add_argument(
        "--wide",
        action="store_true",
        default=_default(False),
        help="Allow lookback windows wider than 24h.",
    )
    target.add_argument(
        "--limit",
        type=int,
        default=_default(DEFAULT_LIMIT),
        help=f"Maximum log lines returned (1..{MAX_LIMIT}; default: {DEFAULT_LIMIT}).",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Query production telemetry with a read-only token (ADR-0038)."
    )
    _add_common_flags(parser, use_suppress=False)
    common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(common, use_suppress=True)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "errors", parents=[common], help="Recent app ERROR/CRITICAL and 5xx lines."
    )
    subparsers.add_parser(
        "jobs", parents=[common], help="Scheduled backup/purge/deploy outcome lines."
    )
    subparsers.add_parser("deploys", parents=[common], help="Deploy outcome lines.")
    subparsers.add_parser("alerts", parents=[common], help="Evaluate committed alert rules.")
    req_parser = subparsers.add_parser(
        "request", parents=[common], help="Inspect one request_id or trace_id."
    )
    req_parser.add_argument("id", help="Request ID or 32-hex trace ID.")
    metric_parser = subparsers.add_parser(
        "metric", parents=[common], help="Query one allowlisted dashboard metric."
    )
    metric_parser.add_argument("name", help="Allowlisted metric name.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    config: ObsConfig | None = None
    secrets: tuple[str, ...] = ()
    try:
        since_seconds = parse_duration(args.since)
        check_window(since_seconds, wide=args.wide)
        limit = check_limit(args.limit)
        if args.command == "request":
            check_request_id(args.id)
        elif args.command == "metric":
            check_metric_name(args.name)
        config = load_config(args.config)
        token = read_keychain_token()
        secrets = _secret_values(token, config)
        ctx = QueryContext(
            config=config,
            token=token,
            since_seconds=since_seconds,
            limit=limit,
            secrets=secrets,
        )
        output = _dispatch(args, ctx)
    except ObsError as exc:
        print(_scrub_secrets(str(exc), secrets), file=sys.stderr)
        return 1
    print(_scrub_secrets(output, secrets))
    return 0


if __name__ == "__main__":  # pragma: no cover -- CLI entry point, not imported
    raise SystemExit(main())
