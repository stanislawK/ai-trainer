"""Dependabot holds back only what an ADR or a pin check locks (#484, #501)."""

from pathlib import Path
from typing import Any

import yaml

DEPENDABOT = Path(__file__).resolve().parent.parent.parent / ".github" / "dependabot.yml"


def _ignores(ecosystem: str) -> dict[str, dict[str, Any]]:
    config = yaml.safe_load(DEPENDABOT.read_text())
    (update,) = [u for u in config["updates"] if u["package-ecosystem"] == ecosystem]
    return {rule["dependency-name"]: rule for rule in update.get("ignore", [])}


def test_uv_does_not_hold_sqlalchemy() -> None:
    assert set(_ignores("uv")) == {"uv-build"}


def test_docker_ignores_python_minor_and_major_bumps() -> None:
    ignores = _ignores("docker")

    assert set(ignores["python"]["update-types"]) == {
        "version-update:semver-minor",
        "version-update:semver-major",
    }


def test_the_python_ignore_cites_adr_0002() -> None:
    text = DEPENDABOT.read_text()

    assert (
        "ADR-0002"
        in text.split("dependency-name: python")[0].rsplit("package-ecosystem: docker", 1)[1]
    )
