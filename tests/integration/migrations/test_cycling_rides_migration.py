"""Migration `dc96ecfcb196` (ADR-0032, ADR-0040, ADR-0024, ticket #851): `cycling_rides` table,
created expand-only, with composite user-scoped FKs, CHECK constraints, partial unique external
activity index, and clean upgrade/downgrade roundtrip."""

from typing import Any

import psycopg
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_REVISION = "dc96ecfcb196"
_PREVIOUS_REVISION = "4a493e72c1a4"
_TABLE = "cycling_rides"


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


def _tables() -> set[str]:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {row[0] for row in cur.fetchall()}


def _constraints(kind: str) -> dict[str, str]:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE contype = %s AND conrelid::regclass::text = %s",
            (kind, _TABLE),
        )
        return dict(cur.fetchall())


def _indexes() -> dict[str, str]:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = %s",
            (_TABLE,),
        )
        return dict(cur.fetchall())


def test_cycling_rides_schema_constraints_and_roundtrip() -> None:
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _REVISION)
        at_revision = _tables()
        assert _TABLE in at_revision
        command.downgrade(cfg, _PREVIOUS_REVISION)
        assert at_revision - _tables() == {_TABLE}
        command.upgrade(cfg, _REVISION)
        assert _tables() == at_revision
    finally:
        command.upgrade(cfg, "head")

    fkeys = _constraints("f")
    assert fkeys["cycling_rides_user_id_fkey"] == (
        "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE"
    )
    assert fkeys["cycling_rides_training_session_id_user_id_fkey"] == (
        "FOREIGN KEY (training_session_id, user_id) REFERENCES training_sessions(id, user_id)"
        " ON DELETE CASCADE"
    )
    assert fkeys["cycling_rides_source_id_user_id_fkey"] == (
        "FOREIGN KEY (source_id, user_id) REFERENCES training_session_sources(id, user_id)"
        " ON DELETE CASCADE"
    )

    checks = _constraints("c")
    expected_checks = {
        "cycling_rides_position_positive",
        "cycling_rides_distance_km_nonneg",
        "cycling_rides_moving_time_min_range",
        "cycling_rides_elevation_m_nonneg",
        "cycling_rides_avg_watts_nonneg",
        "cycling_rides_weighted_watts_nonneg",
        "cycling_rides_avg_hr_range",
        "cycling_rides_training_load_nonneg",
        "cycling_rides_intensity_nonneg",
        "cycling_rides_zones_array",
        "cycling_rides_external_source_pair",
        "cycling_rides_external_provider_nonblank",
        "cycling_rides_external_activity_id_nonblank",
    }
    assert expected_checks <= set(checks)

    indexes = _indexes()
    assert (
        "USING btree (user_id, training_session_id)"
        in (indexes["ix_cycling_rides_user_id_training_session_id"])
    )
    assert "WHERE (source_id IS NOT NULL)" in indexes["ix_cycling_rides_user_id_source_id"]
    unique_external = indexes["uq_cycling_rides_user_external"]
    assert "CREATE UNIQUE INDEX" in unique_external
    assert "(user_id, external_provider, external_activity_id)" in unique_external
    assert "external_provider IS NOT NULL" in unique_external
    assert "external_activity_id IS NOT NULL" in unique_external
