"""The locked versions the code relies on (#1073, ADR-0002)."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FLOORS = {
    "pydantic": (2, 14, 4),
    "fastapi": (0, 170, 8),
    "fastmcp": (4, 2, 12),
    "pydantic-ai-slim": (2, 85, 0),
    "pydantic-evals": (2, 85, 0),
    "pydantic-settings": (2, 16, 4),
}


def test_the_lock_resolves_the_pydantic_2_14_family() -> None:
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    locked = {
        package["name"]: tuple(int(part) for part in package["version"].split("."))
        for package in packages
        if package["name"] in FLOORS
    }

    assert locked.keys() == FLOORS.keys()
    behind = {name: version for name, version in locked.items() if version < FLOORS[name]}
    assert behind == {}
