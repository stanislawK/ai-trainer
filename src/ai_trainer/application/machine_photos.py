"""A machine photo, up to the moment it is ready for a model (ADR-0037 *Photo route* and
*Limits*, #678). Saving the turn and reading the machine come later (#686, #680), so nothing here
is stored: the photo lives for one request.

`check` runs before the route reads the body: the conversation must be the athlete's own, gym
must be among their sports, and their local day must have a photo left. `accept` re-encodes the
photo and only then counts it, so a 413, 415 or 422 never uses one up.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.chat import open_conversation
from ai_trainer.application.ports.chat import ConversationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.application.ports.photo_reencoder import PhotoReencoderPort
from ai_trainer.domain.machine_photos import DailyPhotoLimitError, NotAGymAthleteError
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID


class AthleteSportsPort(Protocol):
    async def list_sports(self, user_id: UUID) -> Sequence[str]: ...


class MachinePhotoDailyLimit:
    """`machine_photo_daily_limit` photos per athlete per local day, counted in the process like
    ADR-0029's windows: a restart clears it, and nothing is written to the database (ADR-0037
    *Limits*). The day is the athlete's own, from the `Clock` in their timezone. A count from a
    day that has ended everywhere is dropped on the next call, so memory holds about one day's
    athletes."""

    def __init__(self, *, limit: int, clock: ClockPort) -> None:
        self._limit = limit
        self._clock = clock
        self._counts: dict[UUID, tuple[date, int]] = {}

    def _today(self, timezone: str) -> date:
        now = self._clock.now()
        # No time zone's today is earlier than yesterday in UTC, so an older count is over.
        oldest = now.date() - timedelta(days=1)
        self._counts = {key: value for key, value in self._counts.items() if value[0] >= oldest}
        return now.astimezone(ZoneInfo(timezone)).date()

    def _used(self, user_id: UUID, today: date) -> int:
        day, used = self._counts.get(user_id, (today, 0))
        return used if day == today else 0

    def remaining(self, user_id: UUID, timezone: str) -> int:
        today = self._today(timezone)
        return max(self._limit - self._used(user_id, today), 0)

    def take(self, user_id: UUID, timezone: str) -> None:
        """Counts one photo, or raises `DailyPhotoLimitError` when the day has none left. It
        does not await, so no other request runs between its check and its count."""
        today = self._today(timezone)
        used = self._used(user_id, today)
        if used >= self._limit:
            raise DailyPhotoLimitError
        self._counts[user_id] = (today, used + 1)

    def tracked(self) -> int:
        """How many athletes have a count held: what the sweep keeps small."""
        return len(self._counts)


@dataclass(frozen=True, slots=True)
class AcceptedPhoto:
    """The re-encoded photo and the text sent with it, for this request only."""

    image: ImageInput
    text: str | None


@dataclass(frozen=True, slots=True)
class MachinePhotos:
    conversations: ConversationRepositoryPort
    profile: AthleteSportsPort
    limit: MachinePhotoDailyLimit
    reencoder: PhotoReencoderPort
    # `machine_photo_max_bytes`: the largest photo the route reads (ADR-0037).
    max_bytes: int

    async def check(self, user_id: UUID, timezone: str, conversation_id: UUID | None) -> None:
        """Raises `ConversationNotFoundError`, `NotAGymAthleteError` or
        `DailyPhotoLimitError`, in that order, before the body is read."""
        if conversation_id is not None:
            await open_conversation(user_id, conversation_id, conversations=self.conversations)
        if GYM_SPORT_ID not in await self.profile.list_sports(user_id):
            raise NotAGymAthleteError
        if self.limit.remaining(user_id, timezone) == 0:
            raise DailyPhotoLimitError

    async def accept(
        self, user_id: UUID, timezone: str, *, photo: bytes, text: str | None
    ) -> AcceptedPhoto:
        """Re-encodes the photo, raising the re-encoder's errors, and only then counts it.
        Other photos run while the re-encode is awaited, so `check` may be out of date by now:
        `take` checks again and raises `DailyPhotoLimitError` when another photo took the last
        one first."""
        image = await self.reencoder.reencode(photo)
        self.limit.take(user_id, timezone)
        return AcceptedPhoto(image=image, text=text)


DEFAULT_PENDING_PHOTO_TTL = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class CachedMachineReading:
    """Text-only cached reading kept briefly for retry after a downstream failure (ADR-0037)."""

    reading: MachineReading
    user_text: str | None


@dataclass(frozen=True, slots=True)
class _Expiring[T]:
    value: T
    expires_at: datetime


class PendingPhotoStore:
    """In-memory, user-scoped POST → SSE handoff for accepted photos and text-only retry
    readings, swept by `ClockPort` on a 60 s TTL (ADR-0037)."""

    def __init__(self, *, clock: ClockPort, ttl: timedelta = DEFAULT_PENDING_PHOTO_TTL) -> None:
        self._clock = clock
        self._ttl = ttl
        self._photos: dict[tuple[UUID, UUID], _Expiring[AcceptedPhoto]] = {}
        self._readings: dict[tuple[UUID, UUID], _Expiring[CachedMachineReading]] = {}

    def _sweep(self, now: datetime) -> None:
        self._photos = {k: v for k, v in self._photos.items() if v.expires_at > now}
        self._readings = {k: v for k, v in self._readings.items() if v.expires_at > now}

    def put_photo(self, user_id: UUID, message_id: UUID, accepted: AcceptedPhoto) -> None:
        now = self._clock.now()
        self._sweep(now)
        key = (user_id, message_id)
        self._readings.pop(key, None)
        self._photos[key] = _Expiring(value=accepted, expires_at=now + self._ttl)

    def pop_photo(self, user_id: UUID, message_id: UUID) -> AcceptedPhoto | None:
        now = self._clock.now()
        self._sweep(now)
        entry = self._photos.pop((user_id, message_id), None)
        return None if entry is None else entry.value

    def put_reading(
        self,
        user_id: UUID,
        message_id: UUID,
        reading: MachineReading,
        user_text: str | None,
    ) -> None:
        now = self._clock.now()
        self._sweep(now)
        self._readings[(user_id, message_id)] = _Expiring(
            value=CachedMachineReading(reading=reading, user_text=user_text),
            expires_at=now + self._ttl,
        )

    def pop_reading(self, user_id: UUID, message_id: UUID) -> CachedMachineReading | None:
        now = self._clock.now()
        self._sweep(now)
        entry = self._readings.pop((user_id, message_id), None)
        return None if entry is None else entry.value
