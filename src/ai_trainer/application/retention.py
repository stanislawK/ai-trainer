"""Retention sweeps (PRD-0004 B26, ADR-0021, ADR-0038)."""

from datetime import timedelta

from ai_trainer.application.ports.admin_api_reads import AdminApiReadsRepositoryPort
from ai_trainer.application.ports.chat import ConversationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort


async def purge_expired_conversations(
    *, clock: ClockPort, conversations: ConversationRepositoryPort, retention_days: int
) -> int:
    """Hard-deletes every conversation last active more than `retention_days` ago, across
    users, and returns how many went. One exactly `retention_days` old stays, as it does on
    read. A second run finds nothing."""
    return await conversations.purge_before(clock.now() - timedelta(days=retention_days))


async def purge_expired_admin_api_reads(
    *, clock: ClockPort, reads: AdminApiReadsRepositoryPort, retention_days: int
) -> int:
    """Hard-deletes every `admin_api_reads` row older than `retention_days` across users, and
    returns how many went. One exactly `retention_days` old stays. A second run finds nothing."""
    return await reads.purge_before(clock.now() - timedelta(days=retention_days))
