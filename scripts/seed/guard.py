"""Which databases a local seeder may write to (ADR-0013, #881).

`_local_ticket` is the review controller's check, through `scripts/seed_acceptance_history.py`:
a numbered ticket worktree in one of its two usual folders. `local_checkout` is the seed
command's: the main checkout and any ticket worktree, and only with `compose.yaml`'s credentials.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy.engine import URL, make_url

from ai_trainer.settings import Settings
from scripts.worktree import CommandError, current_checkout, main_checkout, subprocess_run


class SeedError(Exception):
    """Safe to display, even if a database exception would expose connection details."""


class SeedSettings(Settings):
    # libpq can override the address even with an explicit hostname in DATABASE_URL.
    pghostaddr: str | None = None
    pgservice: str | None = None
    pgport: str | None = None


def _in_env_file(here: Path, url: URL) -> bool:
    # worktree_env generates exactly this unquoted key in the selected checkout's .env.
    # Compare against the file, independently of environment overrides to Settings.
    configured = [
        line.removeprefix("DATABASE_URL=")
        for line in (here / ".env").read_text().splitlines()
        if line.startswith("DATABASE_URL=")
    ]
    return len(configured) == 1 and make_url(configured[0]) == url


def _matches_checkout(ticket: str, url: URL) -> bool:
    root = main_checkout(subprocess_run)
    here = current_checkout(subprocess_run)
    name = f"{root.name}-{ticket}"
    branch = subprocess_run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"]).strip()
    if here not in (root.parent / name, root / ".worktrees" / name) or not re.fullmatch(
        rf"[^/]+/{ticket}-.+", branch
    ):
        return False
    return _in_env_file(here, url)


def _is_local(settings: SeedSettings, url: URL) -> bool:
    local = {"localhost", "127.0.0.1", "::1"}
    return (
        url.drivername == "postgresql+psycopg"
        and url.host in local
        and url.port in (None, 5432)  # compose.yaml publishes Postgres on 5432
        and not url.query
        and settings.pghostaddr is None
        and settings.pgservice is None
        and settings.pgport is None
        and urlsplit(settings.public_base_url).hostname in local
    )


def _local_ticket(settings: SeedSettings) -> bool:
    url = make_url(str(settings.database_url))
    ticket = re.fullmatch(r"ai_trainer_wt([1-9][0-9]*)", url.database or "")
    return ticket is not None and _is_local(settings, url) and _matches_checkout(ticket[1], url)


def _own_database(here: Path) -> str | None:
    """The database of the checkout `here`: by branch number in a linked worktree, whatever its
    folder is called. The main checkout needs no branch, as CI's is detached."""
    if here == main_checkout(subprocess_run):
        return "ai_trainer"
    try:
        branch = subprocess_run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"]).strip()
    except CommandError:  # a detached HEAD names no ticket
        return None
    ticket = re.fullmatch(r"[^/]+/([1-9][0-9]*)-.+", branch)
    return f"ai_trainer_wt{ticket[1]}" if ticket else None


def local_checkout(settings: SeedSettings, *, allow_main: bool = True) -> bool:
    """Whether `DATABASE_URL` is this checkout's own local development database."""
    url = make_url(str(settings.database_url))
    if (
        not _is_local(settings, url)
        # compose.yaml's credentials are the check to rely on: `development` is only the
        # setting's default, so an unset value passes.
        or (url.username, url.password) != ("ai_trainer", "ai_trainer")
        or settings.deployment_environment != "development"
    ):
        return False
    here = current_checkout(subprocess_run)
    if not allow_main and here == main_checkout(subprocess_run):
        return False
    own = _own_database(here)
    # With no name in the URL, libpq would use the user's: `ai_trainer`, the main database.
    return own is not None and url.database == own and _in_env_file(here, url)
