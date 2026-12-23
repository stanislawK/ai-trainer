import pytest

from ai_trainer.settings import Settings
from tests import database


@pytest.fixture(scope="session", autouse=True)
def _suite_database() -> None:
    """Session scope runs before the module-scoped server-wide lock, so a rebuild, which takes
    that lock on a connection of its own, never waits for this same process."""
    database.ensure(str(Settings().database_url))
