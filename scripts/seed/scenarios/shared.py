"""Offline shared reference data scenarios (ADR-0013, #886)."""

from scripts.seed.scenario import Scenario, SeedData

SCENARIOS = (
    Scenario(
        "knowledge",
        "Three offline knowledge sources (proposed, rejected, ingested) with fake embeddings.",
        "shared",
        lambda _: SeedData(knowledge=True),
    ),
    Scenario(
        "catalogue",
        "Six offline gym catalogue exercises; skipped when a real catalogue is present.",
        "shared",
        lambda _: SeedData(catalogue=True),
    ),
)
