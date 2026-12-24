"""Migrations for `routing_decisions` (ADR-0039, ADR-0024, #812): the unique key on
`chat_messages` its foreign key needs, both tables with their indexes, and a clean downgrade.
What the constraints refuse is in `tests/integration/test_routing_decisions.py`."""

import psycopg
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_PREVIOUS_REVISION = "c8e4a1b0d725"
_KEY = "ix_chat_messages_id_conversation_id_user_id"
_TABLES = {"routing_decision_accounts", "routing_decisions"}


def _public_names(query: str) -> set[str]:
    with psycopg.connect(to_psycopg_dsn(str(Settings().database_url))) as conn:
        return {row[0] for row in conn.execute(query.encode())}


def _indexes() -> set[str]:
    return _public_names("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")


def _tables() -> set[str]:
    return _public_names("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")


def test_the_indexes_exist_and_are_valid() -> None:
    assert {_KEY, "ix_routing_decisions_user_id"} <= _indexes()
    assert _KEY not in _public_names(
        "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
        " WHERE NOT i.indisvalid"
    )


def test_downgrade_reverses_both_revisions_cleanly() -> None:
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _PREVIOUS_REVISION)
        assert not _TABLES & _tables()
        assert _KEY not in _indexes()
        command.upgrade(cfg, "head")
        assert _tables() >= _TABLES
    finally:
        command.upgrade(cfg, "head")
