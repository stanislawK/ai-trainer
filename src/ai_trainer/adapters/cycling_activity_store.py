"""The cycling plugin's `ActivityStore` (ADR-0032, ADR-0040, ticket #851): confirmed cycling
rides go into `cycling_rides` while dual-writing `training_sessions.payload` (ADR-0024) so
existing history and edit views stay compatible across releases. Every statement filters by
`user_id` (ADR-0022 invariant 6)."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import CyclingRideOrm, TrainingSessionOrm
from ai_trainer.application.ports.activities import (
    EditedActivities,
    ExerciseDigest,
    LoggedActivities,
)
from ai_trainer.domain.clarification import Clarification
from ai_trainer.domain.history import SessionChangedError
from ai_trainer.domain.sports.base import extend_payload, withdraw_payload
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride


def _to_decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _ride_values(ride: Ride) -> dict[str, object]:
    """Maps a validated `Ride` to `CyclingRideOrm` columns; missing measures stay NULL."""
    return {
        "distance_km": None if ride.distance is None else _to_decimal(ride.distance.km),
        "distance_original": None if ride.distance is None else ride.distance.original,
        "moving_time_min": ride.moving_time_min,
        "elevation_m": None if ride.elevation is None else ride.elevation.m,
        "elevation_original": None if ride.elevation is None else ride.elevation.original,
        "avg_watts": ride.avg_watts,
        "weighted_watts": ride.weighted_watts,
        "avg_hr": ride.avg_hr,
        "training_load": _to_decimal(ride.training_load),
        "intensity": _to_decimal(ride.intensity),
        "zones": [zone.model_dump(mode="json") for zone in ride.zones],
        "external_provider": ride.external_provider,
        "external_activity_id": ride.external_activity_id,
    }


def _apply_ride(row: CyclingRideOrm, ride: Ride) -> None:
    row.distance_km = None if ride.distance is None else _to_decimal(ride.distance.km)
    row.distance_original = None if ride.distance is None else ride.distance.original
    row.moving_time_min = ride.moving_time_min
    row.elevation_m = None if ride.elevation is None else ride.elevation.m
    row.elevation_original = None if ride.elevation is None else ride.elevation.original
    row.avg_watts = ride.avg_watts
    row.weighted_watts = ride.weighted_watts
    row.avg_hr = ride.avg_hr
    row.training_load = _to_decimal(ride.training_load)
    row.intensity = _to_decimal(ride.intensity)
    row.zones = [zone.model_dump(mode="json") for zone in ride.zones]
    row.external_provider = ride.external_provider
    row.external_activity_id = ride.external_activity_id


class SqlAlchemyCyclingActivityStore:
    """Implements `ActivityStorePort[AsyncSession]` over `cycling_rides` with dual-write to
    `training_sessions.payload` (ADR-0024, ADR-0032)."""

    async def add(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Appends the log's rides after the session's own; the caller holds the session's row
        lock so two additions cannot take the same position."""
        last = (
            await tx.scalar(
                select(func.coalesce(func.max(CyclingRideOrm.position), 0)).where(
                    CyclingRideOrm.user_id == user_id,
                    CyclingRideOrm.training_session_id == log.session_id,
                )
            )
        ) or 0
        payload = CyclingPayload.model_validate(log.addition)
        rows = [
            {
                "id": uuid4(),
                "user_id": user_id,
                "training_session_id": log.session_id,
                "source_id": log.source_id,
                "position": position,
                **_ride_values(ride),
            }
            for position, ride in enumerate(payload.activities, start=last + 1)
        ]
        await tx.execute(insert(CyclingRideOrm), rows)
        if log.session_payload is None:
            return dict(log.addition)
        return extend_payload(CyclingPayload, log.session_payload, log.addition).model_dump(
            mode="json"
        )

    async def withdraw(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Deletes the log's own rides from `cycling_rides` and removes them from the dual-written
        session payload."""
        await tx.execute(
            delete(CyclingRideOrm).where(
                CyclingRideOrm.user_id == user_id,
                CyclingRideOrm.training_session_id == log.session_id,
                CyclingRideOrm.source_id == log.source_id,
            )
        )
        assert log.session_payload is not None  # a session that keeps other logs has one
        return withdraw_payload(CyclingPayload, log.session_payload, log.addition).model_dump(
            mode="json"
        )

    async def replace(
        self, tx: AsyncSession, user_id: UUID, edit: EditedActivities
    ) -> dict[str, JsonValue]:
        """Updates each ride row in position order, or inserts rows when editing a legacy
        pre-table cycling session; raises `SessionChangedError` if the row count diverges."""
        existing = (
            await tx.scalars(
                select(CyclingRideOrm)
                .where(
                    CyclingRideOrm.user_id == user_id,
                    CyclingRideOrm.training_session_id == edit.session_id,
                )
                .order_by(CyclingRideOrm.position)
            )
        ).all()
        payload = CyclingPayload.model_validate(edit.payload)
        if not existing:
            rows = [
                {
                    "id": uuid4(),
                    "user_id": user_id,
                    "training_session_id": edit.session_id,
                    "source_id": None,
                    "position": position,
                    **_ride_values(ride),
                }
                for position, ride in enumerate(payload.activities, start=1)
            ]
            await tx.execute(insert(CyclingRideOrm), rows)
        elif len(existing) != len(payload.activities):
            raise SessionChangedError(edit.session_id)
        else:
            for row, ride in zip(existing, payload.activities, strict=True):
                _apply_ride(row, ride)
        return dict(edit.payload)

    async def ask(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> Clarification | None:
        return None

    async def digests(
        self, tx: AsyncSession, user_id: UUID, session_ids: Sequence[UUID]
    ) -> Mapping[UUID, ExerciseDigest]:
        return {}

    async def recent(
        self, tx: AsyncSession, user_id: UUID, session_ids: Sequence[UUID]
    ) -> list[Mapping[str, JsonValue]]:
        rows = await tx.execute(
            select(TrainingSessionOrm.id, TrainingSessionOrm.payload).where(
                TrainingSessionOrm.user_id == user_id,
                TrainingSessionOrm.id.in_(session_ids),
            )
        )
        payloads: dict[UUID, Mapping[str, JsonValue]] = dict(rows.tuples().all())
        return [payloads[session_id] for session_id in session_ids if session_id in payloads]
