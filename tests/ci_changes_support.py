"""Judge paths by what `scripts/ci_changes.py` decides for them (ADR-0013), for the guards in
`tests/ops/test_ci_changes.py` and `tests/unit/test_ci_changes_guards.py`."""

from collections.abc import Iterable
from pathlib import Path

from scripts import ci_changes as cc

ROOT = Path(__file__).resolve().parents[1]


def without(job: str, paths: Iterable[str]) -> list[str]:
    """The paths for which `flags()` leaves `job` off.

    A directory is judged by a file inside it, a file only by its own path: `README.md/x` matches
    no rule, so it would run every job and hide that `README.md` is skipped."""
    return [
        path
        for path in sorted(paths)
        if not cc.flags([f"{path}/x" if (ROOT / path).is_dir() else path])[job]
    ]
