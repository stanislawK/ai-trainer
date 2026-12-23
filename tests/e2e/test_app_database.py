"""The specs read and seed the database the running app serves, not the suite's `<db>_test`
(ADR-0013, #878). No browser: `tests/integration/test_test_database.py` runs this one beside an
integration test, in both orders."""

import os

from ai_trainer.settings import Settings
from tests.database import APP_DATABASE_URL
from tests.e2e.conftest import BASE_URL


def test_specs_use_the_apps_database() -> None:
    settings = Settings()
    assert str(settings.database_url) == os.environ[APP_DATABASE_URL]
    assert settings.public_base_url == BASE_URL
