"""The cycling plugin's `ActivityStore` (ADR-0032, ADR-0040, ticket #851): confirmed cycling
rides go into `cycling_rides` while dual-writing `training_sessions.payload` (ADR-0024) so
existing history and edit views stay compatible across releases. Every statement filters by
`user_id` (ADR-0022 invariant 6)."""

import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import CyclingRideOrm, TrainingSessionOrm
from ai_trainer.application.ports.activities import (
    EditedActivities,
    LoggedActivities,
    RideDigest,
    RideDigestFigures,
    SessionDigest,
)
from ai_trainer.domain.clarification import Clarification
from ai_trainer.domain.history import SessionChangedError
from ai_trainer.domain.sports.base import extend_payload, withdraw_payload
from ai_trainer.domain.sports.cycling.digest import summarize_rides
from ai_trainer.domain.sports.cycling.payload import (
    CyclingPayload,
    Ride,
    upcast_cycling_payload,
)

logger = logging.getLogger(__name__)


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


def _row_dicts(
    rides: Sequence[Ride],
    *,
    user_id: UUID,
    session_id: UUID,
    source_id: UUID | None,
    start_position: int,
) -> list[dict[str, object]]:
    return [
        {
            "id": uuid4(),
            "user_id": user_id,
            "training_session_id": session_id,
            "source_id": source_id,
            "position": position,
            **_ride_values(ride),
        }
        for position, ride in enumerate(rides, start=start_position)
    ]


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


def _removed_positions(
    current: Sequence[Ride], addition: Sequence[Ride], *, eligible: set[int]
) -> set[int]:
    """1-based positions of `addition` rides matched from the end of `current` restricted to
    `eligible` (`source_id IS NULL`) rows, so undoing a legacy log never targets a post-deploy
    log's identical ride."""
    available = [(pos, ride) for pos, ride in enumerate(current, start=1) if pos in eligible]
    removed: set[int] = set()
    for target in reversed(addition):
        for idx in range(len(available) - 1, -1, -1):
            pos, candidate = available[idx]
            if candidate == target:
                removed.add(pos)
                del available[idx]
                break
    return removed


async def _renumber_positions(tx: AsyncSession, user_id: UUID, session_id: UUID) -> None:
    """Packs remaining ride positions to 1..N in ascending order so positions stay aligned with
    `training_sessions.payload['activities']`."""
    remaining = (
        await tx.scalars(
            select(CyclingRideOrm)
            .where(
                CyclingRideOrm.user_id == user_id,
                CyclingRideOrm.training_session_id == session_id,
            )
            .order_by(CyclingRideOrm.position)
        )
    ).all()
    for new_pos, row in enumerate(remaining, start=1):
        if row.position != new_pos:
            row.position = new_pos
            await tx.flush()


class SqlAlchemyCyclingActivityStore:
    """Implements `ActivityStorePort[AsyncSession]` over `cycling_rides` with dual-write to
    `training_sessions.payload` (ADR-0024, ADR-0032)."""

    async def add(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Appends the log's rides after the session's own; the caller holds the session's row
        lock so two additions cannot take the same position. When extending a pre-table legacy
        session that has no `cycling_rides` rows yet, backfills its existing payload rides with
        `source_id=None` first so `cycling_rides` and `training_sessions.payload` stay in sync."""
        last = (
            await tx.scalar(
                select(func.coalesce(func.max(CyclingRideOrm.position), 0)).where(
                    CyclingRideOrm.user_id == user_id,
                    CyclingRideOrm.training_session_id == log.session_id,
                )
            )
        ) or 0
        rows: list[dict[str, object]] = []
        if log.session_payload is not None and last == 0:
            legacy = CyclingPayload.model_validate(log.session_payload)
            rows.extend(
                _row_dicts(
                    legacy.activities,
                    user_id=user_id,
                    session_id=log.session_id,
                    source_id=None,
                    start_position=1,
                )
            )
            last = len(legacy.activities)
        payload = CyclingPayload.model_validate(log.addition)
        rows.extend(
            _row_dicts(
                payload.activities,
                user_id=user_id,
                session_id=log.session_id,
                source_id=log.source_id,
                start_position=last + 1,
            )
        )
        await tx.execute(insert(CyclingRideOrm), rows)
        if log.session_payload is None:
            return dict(log.addition)
        return extend_payload(CyclingPayload, log.session_payload, log.addition).model_dump(
            mode="json"
        )

    async def withdraw(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Deletes the log's own rides from `cycling_rides`, packs remaining positions to 1..N,
        and removes those exact rides from the dual-written session payload (even if edited
        between confirm and undo)."""
        assert log.session_payload is not None  # a session that keeps other logs has one
        deleted = set(
            (
                await tx.scalars(
                    delete(CyclingRideOrm)
                    .where(
                        CyclingRideOrm.user_id == user_id,
                        CyclingRideOrm.training_session_id == log.session_id,
                        CyclingRideOrm.source_id == log.source_id,
                    )
                    .returning(CyclingRideOrm.position)
                )
            ).all()
        )
        if deleted:
            current = CyclingPayload.model_validate(log.session_payload)
            kept = [
                ride for pos, ride in enumerate(current.activities, start=1) if pos not in deleted
            ]
            await _renumber_positions(tx, user_id, log.session_id)
            return CyclingPayload(activities=kept).model_dump(mode="json")

        # Legacy pre-table log (`source_id IS NULL` rows or none): restrict matching to
        # `source_id IS NULL` rows so an identical post-deploy ride is never targeted.
        existing = (
            await tx.execute(
                select(CyclingRideOrm.position, CyclingRideOrm.source_id)
                .where(
                    CyclingRideOrm.user_id == user_id,
                    CyclingRideOrm.training_session_id == log.session_id,
                )
                .order_by(CyclingRideOrm.position)
            )
        ).all()
        if not existing:
            return withdraw_payload(CyclingPayload, log.session_payload, log.addition).model_dump(
                mode="json"
            )
        current = CyclingPayload.model_validate(log.session_payload)
        addition = CyclingPayload.model_validate(log.addition)
        eligible = {pos for pos, src in existing if src is None}
        removed = _removed_positions(current.activities, addition.activities, eligible=eligible)
        if removed:
            await tx.execute(
                delete(CyclingRideOrm).where(
                    CyclingRideOrm.user_id == user_id,
                    CyclingRideOrm.training_session_id == log.session_id,
                    CyclingRideOrm.source_id.is_(None),
                    CyclingRideOrm.position.in_(removed),
                )
            )
            await _renumber_positions(tx, user_id, log.session_id)
        kept = [ride for pos, ride in enumerate(current.activities, start=1) if pos not in removed]
        return CyclingPayload(activities=kept).model_dump(mode="json")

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
            rows = _row_dicts(
                payload.activities,
                user_id=user_id,
                session_id=edit.session_id,
                source_id=None,
                start_position=1,
            )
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
    ) -> Mapping[UUID, SessionDigest]:
        """Reads rides from `training_sessions.payload` (so pre-table sessions work too,
        ticket #941), upcasts via `upcast_cycling_payload`, and omits any unreadable row
        with a content-free warning (ADR-0030)."""
        if not session_ids:
            return {}
        rows = (
            await tx.execute(
                select(
                    TrainingSessionOrm.id,
                    TrainingSessionOrm.payload,
                    TrainingSessionOrm.payload_version,
                ).where(
                    TrainingSessionOrm.user_id == user_id,
                    TrainingSessionOrm.id.in_(session_ids),
                )
            )
        ).all()
        found: dict[UUID, SessionDigest] = {}
        for session_id, payload, version in rows:
            try:
                parsed = upcast_cycling_payload(payload, version=version)
            except ValueError:
                # The error itself quotes the athlete's values, so it is left out (ADR-0030).
                logger.warning(
                    "cycling session %s (payload v%s) no longer reads; omitting rides",
                    session_id,
                    version,
                )
                continue
            summary = summarize_rides(parsed.activities)
            found[session_id] = RideDigest(
                lines=summary.lines,
                truncated=summary.truncated,
                figures=RideDigestFigures(
                    rides=summary.rides,
                    distance_km=summary.distance_km,
                    distance_rides=summary.distance_rides,
                    moving_time_min=summary.moving_time_min,
                    moving_time_rides=summary.moving_time_rides,
                    elevation_m=summary.elevation_m,
                    elevation_rides=summary.elevation_rides,
                ),
            )
        return found

    async def recent(
        self, tx: AsyncSession, user_id: UUID, session_ids: Sequence[UUID]
    ) -> list[Mapping[str, JsonValue]]:
        rows = await tx.execute(
            select(TrainingSessionOrm.id, TrainingSessionOrm.payload).where(
                TrainingSessionOrm.user_id == user_id,
                TrainingSessionOrm.id.in_(session_ids),
            )
        )
        payloads: dict[UUID, Mapping[str, JsonValue]] = dict(rows.all())
        return [payloads[session_id] for session_id in session_ids if session_id in payloads]
