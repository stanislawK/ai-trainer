"""Offline gym catalogue sample stays valid and decoupled from overrides/tests (#886)."""

import ast
from pathlib import Path

import yaml

from ai_trainer.domain.sports.gym.catalogue import (
    DATASET_SOURCE,
    CatalogueOverrides,
    DatasetPin,
    build_catalogue,
)
from ai_trainer.settings import Settings


async def test_sample_rows_are_valid_and_not_overridden() -> None:
    from scripts.seed import catalogue_sample

    settings = Settings()
    pin = DatasetPin(
        commit=settings.exercise_dataset_commit,
        fetched_on=settings.exercise_dataset_fetched_on,
    )
    built = build_catalogue(
        catalogue_sample.SAMPLE_ROWS,
        overrides=CatalogueOverrides(),
        extras=(),
        pin=pin,
    )
    assert len(built.exercises) == 6
    assert built.skipped == 0
    assert {e.source for e in built.exercises} == {DATASET_SOURCE}
    assert {(e.source, e.source_ref) for e in built.exercises} == catalogue_sample.SAMPLE_KEYS

    loaded = await catalogue_sample.OfflineCatalogueSampleSource().load()
    assert loaded.exercises == built.exercises
    assert loaded.skipped == 0

    overrides = yaml.safe_load(Path("data/catalogue/overrides.yaml").read_text())
    sample_ids = {row.id for row in catalogue_sample.SAMPLE_ROWS}
    assert sample_ids.isdisjoint(set(overrides.get("skip", ())))
    assert sample_ids.isdisjoint(set(overrides.get("rename", {}).keys()))

    tree = ast.parse(Path(catalogue_sample.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("tests") for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("tests")
