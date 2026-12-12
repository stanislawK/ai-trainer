"""The lock takes OpenTelemetry 1.46.1 with the FastAPI that speaks its logs API (#730)."""

import subprocess
import tomllib
from pathlib import Path

LOCK = Path(__file__).resolve().parent.parent.parent / "uv.lock"

OTEL_PACKAGES = (
    "opentelemetry-api",
    "opentelemetry-sdk",
    "opentelemetry-exporter-otlp-proto-http",
)
INSTRUMENTATION_PACKAGES = (
    "opentelemetry-instrumentation-fastapi",
    "opentelemetry-instrumentation-httpx",
    "opentelemetry-instrumentation-sqlalchemy",
)
FASTAPI_FLOOR = (0, 165, 2)


def _locked_versions() -> dict[str, str]:
    packages = tomllib.loads(LOCK.read_text())["package"]
    return {package["name"]: package["version"] for package in packages}


def test_the_lock_pins_otel_1_46_1_and_fastapi_0_165() -> None:
    locked = _locked_versions()

    assert {name: locked[name] for name in OTEL_PACKAGES} == dict.fromkeys(OTEL_PACKAGES, "1.46.1")
    assert {name: locked[name] for name in INSTRUMENTATION_PACKAGES} == dict.fromkeys(
        INSTRUMENTATION_PACKAGES, "0.67b1"
    )
    assert tuple(int(part) for part in locked["fastapi"].split(".")) >= FASTAPI_FLOOR


def test_a_second_uv_lock_changes_nothing() -> None:
    before = LOCK.read_bytes()

    checked = subprocess.run(
        ["uv", "lock", "--check"],
        cwd=LOCK.parent,
        capture_output=True,
        text=True,
        check=False,
    )

    assert checked.returncode == 0, checked.stderr
    assert LOCK.read_bytes() == before
