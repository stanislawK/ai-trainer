"""What a seed scenario is, and how one run combines several (ADR-0013, #881).

Every module in `scripts/seed/scenarios/` lists its own in `SCENARIOS`; nothing registers them
elsewhere, so two tickets adding one never touch the same file."""

import pkgutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import import_module
from typing import Literal

from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.plans import PlanProposal
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import UserStatus
from ai_trainer.domain.venues import VenueArrival, VenueDetails
from scripts.seed import scenarios
from scripts.seed.guard import SeedError

DEFAULT_ACCOUNT = "athlete"

# A run takes one `account`, adds every `training` scenario it names to that account, and runs any
# `shared` scenarios alongside it.
type Kind = Literal["account", "training", "shared"]


@dataclass(frozen=True)
class Account:
    """The user a run rebuilds. Only a `seed-` sub with an `@example.com` email is ever deleted."""

    sub: str
    email: str
    status: UserStatus = UserStatus.ACTIVE
    onboarded: bool = True
    timezone: str = "Europe/Warsaw"
    # Printed after the run, for what the command can't do itself.
    hint: str | None = None


@dataclass(frozen=True)
class SeedSession:
    """One logged workout: what the athlete typed, when, and the draft it became."""

    sport_id: str
    text: str
    logged_at: datetime
    draft: SessionDraft
    gym: str | None = None


@dataclass(frozen=True)
class SeedDraft:
    """A log left pending. With `asks_about`, an earlier session of the same day saved first, its
    card asks whether this log belongs to it (B16). With `asks_gym`, names of the athlete's gyms,
    its card asks which of them it was at (B29). With `asks_exercise`, a name typed in the log, its
    card asks which exercise that is (B37). A card asks one question at a time."""

    session: SeedSession
    asks_about: SeedSession | None = None
    asks_gym: tuple[str, ...] = ()
    asks_exercise: str | None = None


@dataclass(frozen=True)
class SeedTurn:
    """One message and the reply to it."""

    asked_at: datetime
    question: str
    answer: str


@dataclass(frozen=True)
class SeedArrival:
    """A message that only says the athlete is at a gym, as the sport's plugin reads it."""

    sport_id: str
    text: str
    sent_at: datetime
    read: VenueArrival


@dataclass(frozen=True)
class SeedChat:
    """A conversation with no session. With `arrives`, it goes on with that message, and the open
    question whether to use the gym it names (ADR-0015, #1026)."""

    turns: tuple[SeedTurn, ...] = ()
    arrives: SeedArrival | None = None


@dataclass(frozen=True)
class SeedPlan:
    """A plan the athlete confirmed at the moment of the run (ADR-0043)."""

    sport_id: str
    proposal: PlanProposal


@dataclass(frozen=True)
class SeedExercise:
    """A gym exercise of the athlete's own, as they would have made it on the exercise card."""

    name: str
    measure: ExerciseMeasure


@dataclass(frozen=True)
class SeedData:
    account: Account | None = None
    sport_profiles: Mapping[str, SportProfile] = field(default_factory=dict)
    goals: tuple[Goal, ...] = ()
    profile: AthleteProfile | None = None
    # Another name the athlete types, to the exercise it means (B37).
    aliases: Mapping[str, SeedExercise] = field(default_factory=dict)
    sessions: tuple[SeedSession, ...] = ()
    drafts: tuple[SeedDraft, ...] = ()
    chats: tuple[SeedChat, ...] = ()
    # At most one per sport, as only one may be active.
    plans: tuple[SeedPlan, ...] = ()
    gyms: tuple[VenueDetails, ...] = ()
    knowledge: bool = False
    catalogue: bool = False
    venues: bool = False


@dataclass(frozen=True)
class Scenario:
    """`build` is pure: the same `anchor`, the moment of the run, gives the same data."""

    name: str
    summary: str
    kind: Kind
    build: Callable[[datetime], SeedData]
    accepts_training: bool = True


def by_name(found: Sequence[Scenario]) -> dict[str, Scenario]:
    known: dict[str, Scenario] = {}
    for scenario in sorted(found, key=lambda s: s.name):
        if scenario.name in known:
            raise SeedError(f"Two scenarios are named {scenario.name}.")
        known[scenario.name] = scenario
    return known


def discover() -> dict[str, Scenario]:
    """Every scenario in the `scenarios` package, by name."""
    return by_name(
        [
            scenario
            for module in pkgutil.iter_modules(scenarios.__path__, f"{scenarios.__name__}.")
            for scenario in import_module(module.name).SCENARIOS
        ]
    )


def select(names: Sequence[str], known: Mapping[str, Scenario]) -> list[Scenario]:
    """The named scenarios with exactly one account, the default one when none is named."""
    wanted = list(dict.fromkeys(names))
    if unknown := [name for name in wanted if name not in known]:
        raise SeedError(f"Unknown scenario: {', '.join(unknown)}. Run `make seed-list`.")
    chosen = [known[name] for name in wanted]
    accounts = [scenario.name for scenario in chosen if scenario.kind == "account"]
    if len(accounts) > 1:
        raise SeedError(f"A run takes one account, not {', '.join(accounts)}.")
    return chosen if accounts else [known[DEFAULT_ACCOUNT], *chosen]


def combine(chosen: Sequence[Scenario], anchor: datetime) -> tuple[Account, SeedData]:
    """All the data of one run. The onboarding repository replaces a user's sports and goals as
    a whole, so they are collected first; the first profile given is the athlete's."""
    parts = [scenario.build(anchor) for scenario in chosen]
    [account] = [part.account for part in parts if part.account is not None]
    if any(scenario.kind == "training" for scenario in chosen) and not (
        account.status is UserStatus.ACTIVE and account.onboarded
    ):
        names = ", ".join(scenario.name for scenario in chosen if scenario.kind == "account")
        raise SeedError(f"Account '{names}' cannot be combined with training scenarios.")
    return account, SeedData(
        sport_profiles={sport: p for part in parts for sport, p in part.sport_profiles.items()},
        goals=tuple(goal for part in parts for goal in part.goals),
        profile=next((part.profile for part in parts if part.profile is not None), None),
        aliases={typed: exercise for part in parts for typed, exercise in part.aliases.items()},
        sessions=tuple(session for part in parts for session in part.sessions),
        drafts=tuple(draft for part in parts for draft in part.drafts),
        chats=tuple(chat for part in parts for chat in part.chats),
        plans=tuple(plan for part in parts for plan in part.plans),
        # An athlete's gym names are unique, and two scenarios may bring the same gym.
        gyms=tuple({gym.name.casefold(): gym for part in parts for gym in part.gyms}.values()),
        knowledge=any(part.knowledge for part in parts),
        catalogue=any(part.catalogue for part in parts),
        venues=any(part.venues for part in parts),
    )


def describe(known: Mapping[str, Scenario]) -> str:
    """What `make seed-list` prints."""

    def combines(scenario: Scenario, other: Scenario) -> bool:
        if other is scenario:
            return False
        if scenario.kind == "shared" or other.kind == "shared":
            return True
        if scenario.kind == "account":
            return scenario.accepts_training and other.kind == "training"
        return other.kind == "training" or other.accepts_training

    def block(scenario: Scenario) -> str:
        default = ", default" if scenario.name == DEFAULT_ACCOUNT else ""
        others = [other.name for other in known.values() if combines(scenario, other)]
        listed = ", ".join(others) if others else "none"
        return (
            f"{scenario.name} ({scenario.kind}{default})\n"
            f"  {scenario.summary}\n"
            f"  Combines with: {listed}"
        )

    return "\n\n".join(block(scenario) for scenario in known.values())
