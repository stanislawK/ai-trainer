"""The users a run can rebuild (ADR-0013, #881, #882)."""

from ai_trainer.domain.users import UserStatus
from scripts.seed.scenario import Account, Scenario, SeedData

_ATHLETE = Account(sub="seed-athlete", email="seed-athlete@example.com")
_ADMIN = Account(
    sub="seed-admin",
    email="seed-admin@example.com",
    hint="Add seed-admin@example.com to ADMIN_EMAILS in .env and restart the app for admin rights.",
)
_FRESH = Account(
    sub="seed-fresh",
    email="seed-fresh@example.com",
    status=UserStatus.ACTIVE,
    onboarded=False,
)
_PENDING = Account(
    sub="seed-pending",
    email="seed-pending@example.com",
    status=UserStatus.PENDING,
    onboarded=False,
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
    Scenario(
        "fresh",
        "An active, un-onboarded athlete: seed-fresh@example.com (lands on onboarding).",
        "account",
        lambda _: SeedData(account=_FRESH),
        accepts_training=False,
    ),
    Scenario(
        "pending",
        "A pending, un-onboarded account: seed-pending@example.com (lands on waiting page).",
        "account",
        lambda _: SeedData(account=_PENDING),
        accepts_training=False,
    ),
)
