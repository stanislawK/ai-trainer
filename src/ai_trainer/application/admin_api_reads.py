"""Fail-closed audit recorder for admin token GET reads (ADR-0038, #801)."""

from collections.abc import Mapping
from uuid import UUID, uuid4

from ai_trainer.application.ports.admin_api_reads import AdminApiReadsRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.admin_api_reads import AdminApiReadOutcome, NewAdminApiRead


class AdminApiReadRecorder:
    """Records every admin token GET read in `admin_api_reads`. Never swallows storage errors: if
    the audit write fails, the caller fails and returns no data."""

    def __init__(self, *, reads: AdminApiReadsRepositoryPort, clock: ClockPort) -> None:
        self._reads = reads
        self._clock = clock

    async def record(
        self,
        *,
        token_id: UUID,
        user_id: UUID,
        route: str,
        parameters: Mapping[str, str | list[str]],
        row_count: int | None,
        outcome: AdminApiReadOutcome,
    ) -> None:
        copied_params: dict[str, str | list[str]] = {
            key: list(value) if isinstance(value, list) else value
            for key, value in parameters.items()
        }
        await self._reads.record(
            NewAdminApiRead(
                id=uuid4(),
                token_id=token_id,
                user_id=user_id,
                route=route,
                parameters=copied_params,
                row_count=row_count,
                outcome=outcome,
                created_at=self._clock.now(),
            )
        )
