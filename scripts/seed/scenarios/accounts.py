"""The users a run can rebuild (ADR-0013, #881)."""

from scripts.seed.scenario import Account, Scenario, SeedData

_ATHLETE = Account(sub="seed-athlete", email="seed-athlete@example.com")
_ADMIN = Account(
    sub="seed-admin",
    email="seed-admin@example.com",
    hint="Add seed-admin@example.com to ADMIN_EMAILS in .env and restart the app for admin rights.",
)

SCENARIOS = (
    Scenario(
        "athlete",
        "An active, onboarded athlete with no training: seed-athlete@example.com.",
        "account",
        lambda _: SeedData(account=_ATHLETE),
    ),
    Scenario(
        "admin",
        "The same as seed-admin@example.com, an admin once ADMIN_EMAILS lists it.",
        "account",
        lambda _: SeedData(account=_ADMIN),
    ),
)
