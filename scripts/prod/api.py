"""Read-only client for the production ops summary API (ADR-0038, #804).

Stdlib only. Reads a separate `ops:read` bearer token from the macOS Keychain
(`service="ai-trainer-ops-read"`, `account="ops"`) and calls `GET` routes under
`/api/admin/ops`. Never retries failed requests and never prints the token.

Subcommands:
    ops version
    ops llm-calls [--since <iso|duration>] [--until <iso>]
    ops feedback [--since <iso|duration>] [--until <iso>]

Exit codes: 0 done, 1 failed, 2 usage error, 3 missing/unreadable Keychain token.
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

KEYCHAIN_SERVICE = "ai-trainer-ops-read"
KEYCHAIN_ACCOUNT = "ops"
OPS_API_PREFIX = "/api/admin/ops"
TOKENS_PAGE = "/admin/tokens"
OPS_READ_SCOPE = "ops:read"
USER_AGENT = "ai-trainer-cli/1.0"
TIMEOUT_SECONDS = 10
EXIT_FAILED = 1
EXIT_NO_TOKEN = 3

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SECURITY_FRAMEWORK_PATH = "/System/Library/Frameworks/Security.framework/Security"
_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_DURATION_PATTERN = re.compile(r"^([1-9][0-9]*)([smhd])$")

HTTP_HINTS = {
    401: f" (token refused or expired; create a new token at {TOKENS_PAGE})",
    403: f" (requires the {{scope!r}} scope; create or check a token at {TOKENS_PAGE})",
    429: " (rate limited; stop and try again later)",
}


class ApiClientError(Exception):
    """A failure whose message is safe to print."""


class MissingTokenError(ApiClientError):
    """Raised when the macOS Keychain token is unavailable or invalid."""


class _NoRedirect(HTTPRedirectHandler):
    """Never follow redirects so the `Authorization` header cannot leave the target host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> Request | None:  # noqa: ANN401 -- stdlib signature
        return None


_OPENER = build_opener(_NoRedirect)


def urlopen(request: Request, timeout: float) -> Any:  # noqa: ANN401 -- stdlib response object
    return _OPENER.open(request, timeout=timeout)


def _current_platform() -> str:
    return sys.platform


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _scrub_token(message: str, token: str) -> str:
    if not token:
        return message
    return message.replace(token, "[REDACTED]")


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
    *,
    scope: str = OPS_READ_SCOPE,
) -> str:
    """Read the bearer token for `scope` from the macOS Keychain."""
    if _current_platform() != "darwin":
        raise MissingTokenError(
            f"Keychain lookup is only supported on macOS; create an {scope!r} token "
            f"at {TOKENS_PAGE} and store it in Keychain under service {service!r} / "
            f"account {account!r}."
        )
    try:
        lib = ctypes.CDLL(_SECURITY_FRAMEWORK_PATH)
    except OSError as error:
        raise MissingTokenError(
            f"Failed to load Security.framework ({type(error).__name__}); create an "
            f"{scope!r} token at {TOKENS_PAGE}."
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
            f"Missing Keychain token for service {service!r} / account {account!r}; "
            f"create an {scope!r} token at {TOKENS_PAGE}."
        )
    try:
        if not pw_data.value or pw_len.value == 0:
            raise MissingTokenError(
                f"Empty Keychain token for service {service!r} / account {account!r}; "
                f"create an {scope!r} token at {TOKENS_PAGE}."
            )
        raw = ctypes.string_at(pw_data.value, pw_len.value)
    finally:
        if pw_data.value:
            free_fn(None, pw_data)
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise MissingTokenError(
            f"Keychain token is not valid UTF-8 ({type(error).__name__}); "
            f"create an {scope!r} token at {TOKENS_PAGE}."
        ) from None
    if not token:
        raise MissingTokenError(
            f"Empty Keychain token for service {service!r} / account {account!r}; "
            f"create an {scope!r} token at {TOKENS_PAGE}."
        )
    return token


def check_base_url(base_url: str) -> None:
    """Require `https://` except `http://` on loopback hosts."""
    parts = urlsplit(base_url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return
    raise ApiClientError("OPS_API_URL must be an https URL (http only for localhost)")


def _parse_window_value(value: str, *, flag: str, allow_duration: bool) -> str:
    if allow_duration:
        match = _DURATION_PATTERN.match(value)
        if match is not None:
            amount = int(match.group(1))
            seconds = amount * _DURATION_UNITS[match.group(2)]
            return (_utc_now() - timedelta(seconds=seconds)).isoformat()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        expected = "an ISO-8601 timestamp or duration (e.g. 24h)" if allow_duration else "ISO-8601"
        raise ApiClientError(f"--{flag} must be {expected}") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ApiClientError(f"--{flag} must include a timezone offset")
    return parsed.astimezone(UTC).isoformat()


def _build_request(
    base_url: str,
    path: str,
    token: str,
    *,
    since: str | None = None,
    until: str | None = None,
) -> Request:
    params: dict[str, str] = {}
    if since is not None:
        params["since"] = _parse_window_value(since, flag="since", allow_duration=True)
    if until is not None:
        params["until"] = _parse_window_value(until, flag="until", allow_duration=False)
    query = f"?{urlencode(params)}" if params else ""
    url = f"{base_url.rstrip('/')}{OPS_API_PREFIX}{path}{query}"
    return Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
    )


def fetch_ops_json(
    request: Request,
    *,
    token: str,
    scope: str = OPS_READ_SCOPE,
    api_name: str = "ops API",
    timeout: float = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Perform a single GET request and return its JSON object body without leaking `token`.
    Errors name `api_name`, and a 403 the `scope` the token needs."""
    try:
        with urlopen(request, timeout=timeout) as response:
            body: bytes = response.read()
    except HTTPError as error:
        code = error.code
        error.close()
        hint = HTTP_HINTS.get(code, "").format(scope=scope)
        raise ApiClientError(
            _scrub_token(f"{api_name} answered HTTP {code}{hint}", token)
        ) from None
    except (URLError, OSError, ValueError, HTTPException) as error:
        raise ApiClientError(
            _scrub_token(f"{api_name} was unreachable ({type(error).__name__})", token)
        ) from None
    try:
        payload = json.loads(body)
    except ValueError:
        raise ApiClientError(f"{api_name} did not answer with JSON") from None
    if not isinstance(payload, dict):
        raise ApiClientError(f"{api_name} answered with an unexpected shape")
    return payload


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only client for the ops summary API.")
    parser.add_argument(
        "--url",
        default=None,
        help="Base URL for the app (defaults to OPS_API_URL).",
    )
    groups = parser.add_subparsers(dest="group", required=True)
    ops_parser = groups.add_parser("ops", help="Read ops summary endpoints.")
    ops_cmds = ops_parser.add_subparsers(dest="command", required=True)

    ops_cmds.add_parser("version", help="Print running app_version and schema_head.")

    for name, help_text in (
        ("llm-calls", "Print aggregate LLM call metrics for a time window."),
        ("feedback", "Print aggregate feedback event counts for a time window."),
    ):
        sub = ops_cmds.add_parser(name, help=help_text)
        sub.add_argument(
            "--since",
            default=None,
            help="Window start (timezone-aware ISO-8601 or duration like 24h).",
        )
        sub.add_argument(
            "--until",
            default=None,
            help="Window end (timezone-aware ISO-8601).",
        )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    base_url = (args.url if args.url is not None else os.environ.get("OPS_API_URL", "")).strip()
    if not base_url:
        print("OPS_API_URL is not set (or pass --url)", file=sys.stderr)
        return EXIT_FAILED

    try:
        check_base_url(base_url)
    except ApiClientError as error:
        print(f"ops_api: {error}", file=sys.stderr)
        return EXIT_FAILED

    try:
        token = read_keychain_token().strip()
    except MissingTokenError as error:
        print(f"ops_api: {error}", file=sys.stderr)
        return EXIT_NO_TOKEN

    since: str | None = getattr(args, "since", None)
    until: str | None = getattr(args, "until", None)
    path = f"/{args.command}"

    try:
        request = _build_request(base_url, path, token, since=since, until=until)
        payload = fetch_ops_json(request, token=token)
    except ApiClientError as error:
        print(f"ops_api: {_scrub_token(str(error), token)}", file=sys.stderr)
        return EXIT_FAILED

    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover -- CLI entry point, not imported
    raise SystemExit(main())
