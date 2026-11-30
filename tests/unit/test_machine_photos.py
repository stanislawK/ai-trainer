"""The machine photo use case (ADR-0037 *Photo route* and *Limits*, #678): the conversation must
be the athlete's own, gym must be among the athlete's sports, and `machine_photo_daily_limit`
counts accepted photos per local day in the athlete's timezone, in the process. Only a photo
that re-encodes counts, and the limit is checked before the body is read."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.chat import ConversationNotFoundError
from ai_trainer.application.machine_photos import (
    AcceptedPhoto,
    MachinePhotoDailyLimit,
    MachinePhotos,
)
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.domain.machine_photos import (
    DailyPhotoLimitError,
    NotAGymAthleteError,
    UnsupportedPhotoError,
)
from tests.chat_support import InMemoryConversationRepository, InMemoryProfile

WARSAW = "Europe/Warsaw"


@dataclass
class MovableClock:
    current: datetime = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current


@dataclass
class FakeReencoder:
    """Implements `PhotoReencoderPort`; `refuse` makes it raise as a text file would."""

    calls: list[int] = field(default_factory=list)
    refuse: bool = False

    async def reencode(self, data: bytes) -> ImageInput:
        self.calls.append(len(data))
        if self.refuse:
            raise UnsupportedPhotoError
        return ImageInput(data=b"jpeg:" + data, media_type="image/jpeg")


def _take_all(limit: MachinePhotoDailyLimit, user_id: UUID, n: int) -> None:
    for _ in range(n):
        limit.take(user_id, WARSAW)


def test_thirty_first_photo_in_a_local_day_is_refused() -> None:
    # 23:30 UTC on 30 November is 00:30 on 1 December in Warsaw.
    clock = MovableClock(datetime(2026, 11, 30, 23, 30, tzinfo=UTC))
    limit = MachinePhotoDailyLimit(limit=30, clock=clock)
    athlete = uuid4()

    _take_all(limit, athlete, 30)

    assert limit.remaining(athlete, WARSAW) == 0
    with pytest.raises(DailyPhotoLimitError):
        limit.take(athlete, WARSAW)
    # Another athlete has their own count.
    assert limit.remaining(uuid4(), WARSAW) == 30

    # A new UTC day is not a new day in Warsaw: 22:30 UTC on 1 December is 23:30 there, the
    # same local day.
    clock.current = datetime(2026, 12, 1, 22, 30, tzinfo=UTC)
    assert limit.remaining(athlete, WARSAW) == 0

    # Local midnight in Warsaw (23:00 UTC in winter) starts a new day.
    clock.current = datetime(2026, 12, 1, 23, 0, tzinfo=UTC)
    assert limit.remaining(athlete, WARSAW) == 30


def test_a_past_day_is_forgotten() -> None:
    clock = MovableClock()
    limit = MachinePhotoDailyLimit(limit=3, clock=clock)
    athlete = uuid4()
    _take_all(limit, athlete, 2)

    clock.current = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    other = uuid4()
    limit.take(other, "UTC")

    assert limit.tracked() == 1
    assert limit.remaining(athlete, WARSAW) == 3


def _photos(
    *,
    sports: list[str],
    limit: int = 30,
    reencoder: FakeReencoder | None = None,
) -> tuple[MachinePhotos, InMemoryConversationRepository, UUID]:
    athlete = uuid4()
    conversations = InMemoryConversationRepository()
    photos = MachinePhotos(
        conversations=conversations,
        profile=InMemoryProfile(sports={athlete: sports}),
        limit=MachinePhotoDailyLimit(limit=limit, clock=MovableClock()),
        reencoder=reencoder or FakeReencoder(),
        max_bytes=1_500_000,
    )
    return photos, conversations, athlete


async def _conversation(conversations: InMemoryConversationRepository, user_id: UUID) -> UUID:
    conversation = await conversations.create(
        user_id, "Leg day", datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
    )
    return conversation.id


async def test_a_gym_athlete_photo_is_accepted_and_counted() -> None:
    reencoder = FakeReencoder()
    photos, conversations, athlete = _photos(sports=["climbing", "gym"], reencoder=reencoder)
    conversation_id = await _conversation(conversations, athlete)

    await photos.check(athlete, WARSAW, conversation_id)
    accepted = await photos.accept(athlete, WARSAW, photo=b"raw", text="3x10 at 40")

    assert accepted == AcceptedPhoto(
        image=ImageInput(data=b"jpeg:raw", media_type="image/jpeg"), text="3x10 at 40"
    )
    assert reencoder.calls == [3]
    assert photos.limit.remaining(athlete, WARSAW) == 29


async def test_non_gym_athlete_is_refused() -> None:
    photos, conversations, athlete = _photos(sports=["climbing"])
    conversation_id = await _conversation(conversations, athlete)

    with pytest.raises(NotAGymAthleteError):
        await photos.check(athlete, WARSAW, conversation_id)


async def test_another_athletes_conversation_is_not_found() -> None:
    photos, conversations, athlete = _photos(sports=["gym"])
    someone_elses = await _conversation(conversations, uuid4())

    with pytest.raises(ConversationNotFoundError):
        await photos.check(athlete, WARSAW, someone_elses)


async def test_the_limit_is_checked_before_the_body_is_read() -> None:
    reencoder = FakeReencoder()
    photos, conversations, athlete = _photos(sports=["gym"], limit=1, reencoder=reencoder)
    conversation_id = await _conversation(conversations, athlete)
    await photos.check(athlete, WARSAW, conversation_id)
    await photos.accept(athlete, WARSAW, photo=b"one", text=None)

    with pytest.raises(DailyPhotoLimitError):
        await photos.check(athlete, WARSAW, conversation_id)
    assert reencoder.calls == [3]


@dataclass
class GatedReencoder:
    """Implements `PhotoReencoderPort`; every re-encode waits for `gate`, as one running in a
    worker thread lets other requests run meanwhile."""

    gate: asyncio.Event = field(default_factory=asyncio.Event)
    started: int = 0

    async def reencode(self, data: bytes) -> ImageInput:
        self.started += 1
        await self.gate.wait()
        return ImageInput(data=data, media_type="image/jpeg")


async def test_two_photos_at_the_last_slot_do_not_both_count() -> None:
    reencoder = GatedReencoder()
    athlete = uuid4()
    conversations = InMemoryConversationRepository()
    photos = MachinePhotos(
        conversations=conversations,
        profile=InMemoryProfile(sports={athlete: ["gym"]}),
        limit=MachinePhotoDailyLimit(limit=30, clock=MovableClock()),
        reencoder=reencoder,
        max_bytes=1_500_000,
    )
    conversation_id = await _conversation(conversations, athlete)
    _take_all(photos.limit, athlete, 29)

    # Both pass the check before either has re-encoded.
    await photos.check(athlete, WARSAW, conversation_id)
    await photos.check(athlete, WARSAW, conversation_id)
    first = asyncio.create_task(photos.accept(athlete, WARSAW, photo=b"a", text=None))
    second = asyncio.create_task(photos.accept(athlete, WARSAW, photo=b"b", text=None))
    while reencoder.started < 2:
        await asyncio.sleep(0)
    reencoder.gate.set()
    results = await asyncio.gather(first, second, return_exceptions=True)

    assert sum(isinstance(r, AcceptedPhoto) for r in results) == 1
    assert sum(isinstance(r, DailyPhotoLimitError) for r in results) == 1
    assert photos.limit.remaining(athlete, WARSAW) == 0


async def test_a_refused_photo_does_not_count() -> None:
    photos, conversations, athlete = _photos(sports=["gym"], reencoder=FakeReencoder(refuse=True))
    conversation_id = await _conversation(conversations, athlete)
    await photos.check(athlete, WARSAW, conversation_id)

    with pytest.raises(UnsupportedPhotoError):
        await photos.accept(athlete, WARSAW, photo=b"text", text=None)

    assert photos.limit.remaining(athlete, WARSAW) == 30
