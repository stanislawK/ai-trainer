"""`athlete_venues` on PostgreSQL (ADR-0027, #967): every method is scoped to one athlete, and only
a taken name reads as a duplicate."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AthleteVenueOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.domain.venues import (
    Discipline,
    DuplicateVenueNameError,
    NumbersGrading,
    StandardGrading,
    StepEquivalent,
    VenueDetails,
    VenueNotFoundError,
)

type Factory = Callable[[], AsyncSession]

WHEN = datetime(2026, 12, 26, 22, 30, tzinfo=UTC)
LATER = WHEN + timedelta(days=1)
MURALL = VenueDetails(
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(
        min=1, max=9, equivalents={"6": StepEquivalent(original="6B", scale="font")}
    ),
    route_grading=StandardGrading(scale="french"),
)


async def _user(factory: Factory, sub: str) -> UUID:
    created = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )
    return created.id


@pytest.fixture
def repository(db_session_factory: Factory) -> SqlAlchemyVenueRepository:
    return SqlAlchemyVenueRepository(db_session_factory)


async def test_each_athlete_lists_edits_and_removes_only_their_own(
    db_session_factory: Factory, repository: SqlAlchemyVenueRepository
) -> None:
    ada, ben = await _user(db_session_factory, "ven-a"), await _user(db_session_factory, "ven-b")
    murall = await repository.add(ada, MURALL, when=WHEN)
    avatar = await repository.add(ada, VenueDetails(name="avatar"), when=WHEN)
    # The same name is free for someone else.
    bens = await repository.add(ben, VenueDetails(name="MURALL"), when=WHEN)

    assert await repository.list(ada) == [avatar, murall]
    assert murall.model_dump(exclude={"id"}) == MURALL.model_dump()
    with pytest.raises(VenueNotFoundError):
        await repository.edit(ben, murall.id, VenueDetails(name="Mine"), when=LATER)
    with pytest.raises(VenueNotFoundError):
        await repository.remove(ben, murall.id)
    await repository.remove(ada, avatar.id)
    assert await repository.list(ada) == [murall]
    assert await repository.list(ben) == [bens]


async def test_an_edit_replaces_the_details_and_moves_only_updated_at(
    db_session_factory: Factory, repository: SqlAlchemyVenueRepository
) -> None:
    ada = await _user(db_session_factory, "ven-edit")
    murall = await repository.add(ada, MURALL, when=WHEN)
    shorter = VenueDetails(
        name="Murall 2",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=5, max=8),
    )

    edited = await repository.edit(ada, murall.id, shorter, when=LATER)

    assert edited.boulder_grading == NumbersGrading(
        min=5, max=8, equivalents={"6": StepEquivalent(original="6B", scale="font")}
    )
    assert (edited.id, edited.name, edited.route_grading) == (murall.id, "Murall 2", None)
    async with db_session_factory() as session:
        row = await session.scalar(select(AthleteVenueOrm).where(AthleteVenueOrm.id == murall.id))
    assert row is not None
    assert (row.created_at, row.updated_at) == (WHEN, LATER)


async def test_an_unset_grading_is_a_sql_null(
    db_session_factory: Factory, repository: SqlAlchemyVenueRepository
) -> None:
    ada = await _user(db_session_factory, "ven-null")
    await repository.add(ada, VenueDetails(name="Skarpa"), when=WHEN)

    async with db_session_factory() as session:
        unset = await session.scalars(
            select(AthleteVenueOrm.name).where(
                AthleteVenueOrm.user_id == ada,
                AthleteVenueOrm.boulder_grading.is_(None),
                AthleteVenueOrm.route_grading.is_(None),
            )
        )
        assert unset.all() == ["Skarpa"]


async def test_a_taken_name_is_a_duplicate_on_add_and_edit(
    db_session_factory: Factory, repository: SqlAlchemyVenueRepository
) -> None:
    ada = await _user(db_session_factory, "ven-dup")
    murall = await repository.add(ada, MURALL, when=WHEN)
    avatar = await repository.add(ada, VenueDetails(name="Avatar"), when=WHEN)

    with pytest.raises(DuplicateVenueNameError):
        await repository.add(ada, VenueDetails(name="mURALL"), when=LATER)
    with pytest.raises(DuplicateVenueNameError):
        await repository.edit(ada, avatar.id, VenueDetails(name="murall"), when=LATER)

    assert await repository.list(ada) == [avatar, murall]


async def test_another_broken_constraint_is_not_a_duplicate(
    repository: SqlAlchemyVenueRepository,
) -> None:
    with pytest.raises(IntegrityError, match="athlete_venues_user_id_fkey"):
        await repository.add(uuid4(), MURALL, when=WHEN)


async def test_an_edit_with_keep_equivalents_false_clears_removed_mappings(
    db_session_factory: Factory, repository: SqlAlchemyVenueRepository
) -> None:
    ada = await _user(db_session_factory, "ven-clear-eq")
    murall = await repository.add(ada, MURALL, when=WHEN)
    cleared = VenueDetails(
        name="Murall",
        disciplines=(Discipline.BOULDER, Discipline.LEAD),
        boulder_grading=NumbersGrading(min=1, max=9),
        route_grading=StandardGrading(scale="french"),
    )

    edited = await repository.edit(ada, murall.id, cleared, when=LATER, keep_equivalents=False)

    assert edited.boulder_grading == NumbersGrading(min=1, max=9, equivalents={})
