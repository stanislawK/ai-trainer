"""Integration tests for recording admin token GET reads (ADR-0038, #801)."""

import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import cli
from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.pmc import PmcCloudMetadata
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import AdminTokens, TokenAuthenticator
from ai_trainer.application.knowledge_file_staging import FileStaging
from ai_trainer.application.knowledge_sources import KnowledgeSources
from ai_trainer.application.knowledge_staging import KnowledgeStaging
from ai_trainer.application.ports.admin_api_reads import AdminApiReadsRepositoryPort
from ai_trainer.domain.admin_api_reads import (
    ADMIN_API_READ_RETENTION_DAYS,
    AdminApiRead,
    AdminApiReadOutcome,
    NewAdminApiRead,
)
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.knowledge import (
    EvidenceTier,
    KnowledgeFileType,
    LicenseId,
    LicenseSource,
    NewKnowledgeSource,
    SourceLanguage,
    SourceStatus,
    SourceType,
    content_hash,
)
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.api import build_api_router
from tests.pmc_support import BUCKET, FakeBucket

SOURCES = "/api/admin/knowledge/sources"
STAGE_PMC = "/api/admin/knowledge/stage/pmc"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class _FailingReadsRepository:
    async def record(self, read: NewAdminApiRead) -> None:
        raise RuntimeError("audit write failed")

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminApiRead]:
        return []

    async def list_recent_for_user(
        self, user_id: UUID, *, limit_per_token: int
    ) -> Sequence[AdminApiRead]:
        return []

    async def purge_before(self, cutoff: datetime) -> int:
        return 0


@dataclass
class _Api:
    client: TestClient
    factory: Callable[[], AsyncSession]
    clock: _Clock
    admin: User
    issuer: AdminTokens
    reads: SqlAlchemyAdminApiReadsRepository
    admin_emails: list[str]


async def _user(factory: Callable[[], AsyncSession], *, prefix: str = "audit") -> User:
    sub = f"{prefix}-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name=sub,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )


async def _api(
    factory: Callable[[], AsyncSession],
    *,
    reads_repo: AdminApiReadsRepositoryPort | None = None,
    raise_server_exceptions: bool = True,
) -> _Api:
    users = SqlAlchemyUsersRepository(factory)
    tokens = SqlAlchemyAdminTokensRepository(factory)
    sources = SqlAlchemyKnowledgeSourcesRepository(factory)
    sql_reads = SqlAlchemyAdminApiReadsRepository(factory)
    clock = _Clock()
    admin = await _user(factory)
    admin_emails = [admin.email]
    app = FastAPI()
    app.include_router(
        build_api_router(
            authenticator=TokenAuthenticator(
                tokens=tokens, users=users, clock=clock, admin_emails=admin_emails
            ),
            knowledge=KnowledgeSources(
                sources=sources,
                storage=None,
                clock=clock,
                max_upload_bytes=1024,
                sports=["gym"],
            ),
            staging=KnowledgeStaging(
                sources=sources,
                pmc=PmcCloudMetadata(
                    bucket_url=BUCKET,
                    timeout_seconds=1.0,
                    transport=FakeBucket().transport(),
                ),
                clock=clock,
                sports=["gym"],
                concurrency=1,
            ),
            files=FileStaging(
                sources=sources,
                storage=None,
                clock=clock,
                max_upload_bytes=1024,
                sports=["gym"],
            ),
            read_audit=AdminApiReadRecorder(reads=reads_repo or sql_reads, clock=clock),
        )
    )
    return _Api(
        client=TestClient(app, raise_server_exceptions=raise_server_exceptions),
        factory=factory,
        clock=clock,
        admin=admin,
        issuer=AdminTokens(tokens=tokens, clock=clock),
        reads=sql_reads,
        admin_emails=admin_emails,
    )


async def _add_source(api: _Api, *, title: str = "Deload protocol") -> NewKnowledgeSource:
    source_id = uuid4()
    source = NewKnowledgeSource(
        id=source_id,
        title=title,
        author="M. Kowalska",
        source_type=SourceType.RESEARCH_PAPER,
        evidence_tier=EvidenceTier.PEER_REVIEWED,
        language=SourceLanguage.EN,
        sports=("gym",),
        topics=("deload",),
        license_note=None,
        license_id=LicenseId.CC_BY_SA,
        license_source=LicenseSource.PMC,
        license_url="https://creativecommons.org/licenses/by-sa/4.0/",
        source_url=f"https://pmc.ncbi.nlm.nih.gov/articles/PMC{source_id.int % 10_000_000}/",
        pmcid=None,
        doi=None,
        pmid=None,
        content_hash=content_hash(f"audit-{source_id}".encode()),
        file_type=KnowledgeFileType.JATS,
        file_name=None,
        size_bytes=None,
        storage_key=None,
        status=SourceStatus.PROPOSED,
        uploaded_by_user_id=api.admin.id,
        uploaded_at=NOW,
    )
    await SqlAlchemyKnowledgeSourcesRepository(api.factory).add(source)
    return source


async def test_knowledge_list_read_writes_one_audit_row_with_row_count(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 1: A knowledge list read writes exactly one row with its row count, allow-listed params
    only, and no response body or unexpected query PII."""
    api = await _api(db_session_factory)
    await _add_source(api, title="Sensitive Title A")
    await _add_source(api, title="Sensitive Title B")
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    after_id = UUID(int=0)

    response = api.client.get(
        f"{SOURCES}?after={after_id}&limit=10&email=athlete@example.com&api_key=secret-value",
        headers={"Authorization": f"Bearer {issued.secret}"},
    )

    assert response.status_code == 200, response.text
    returned_count = len(response.json()["sources"])
    assert returned_count >= 2

    rows = await api.reads.list_for_user(api.admin.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.token_id == issued.token.id
    assert row.user_id == api.admin.id
    assert row.route == SOURCES
    assert row.parameters == {"after": str(after_id), "limit": "10"}
    assert "email" not in row.parameters
    assert "api_key" not in row.parameters
    assert row.row_count == returned_count
    assert row.outcome is AdminApiReadOutcome.OK
    assert row.created_at == NOW


async def test_knowledge_list_refused_for_missing_scope_writes_refused_audit_row(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 2: A read refused for a missing scope writes one row with outcome `refused` and
    `row_count=None`."""
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.OPS_READ])

    response = api.client.get(
        f"{SOURCES}?limit=5&email=athlete@example.com",
        headers={"Authorization": f"Bearer {issued.secret}"},
    )

    assert response.status_code == 403, response.text
    rows = await api.reads.list_for_user(api.admin.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.token_id == issued.token.id
    assert row.user_id == api.admin.id
    assert row.route == SOURCES
    assert row.parameters == {"limit": "5"}
    assert row.row_count is None
    assert row.outcome is AdminApiReadOutcome.REFUSED
    assert row.created_at == NOW


@pytest.mark.parametrize("reason", ["not_admin", "disabled", "revoked", "expired"])
async def test_refused_get_for_non_admin_revoked_or_expired_writes_refused_row(
    db_session_factory: Callable[[], AsyncSession],
    reason: str,
) -> None:
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=1, scopes=[TokenScope.KNOWLEDGE])

    if reason == "not_admin":
        api.admin_emails.clear()
        expected_status = 403
    elif reason == "disabled":
        async with api.factory() as session:
            await session.execute(
                text("UPDATE users SET status = 'disabled' WHERE id = :id"),
                {"id": api.admin.id},
            )
            await session.commit()
        expected_status = 403
    elif reason == "revoked":
        await api.issuer.revoke(api.admin.id, issued.token.id)
        expected_status = 401
    else:
        api.clock.at = NOW + timedelta(days=1)
        expected_status = 401

    response = api.client.get(SOURCES, headers={"Authorization": f"Bearer {issued.secret}"})

    assert response.status_code == expected_status
    rows = await api.reads.list_for_user(api.admin.id)
    assert len(rows) == 1
    assert rows[0].outcome is AdminApiReadOutcome.REFUSED
    assert rows[0].row_count is None
    assert rows[0].token_id == issued.token.id


async def test_unknown_tokens_and_post_routes_write_no_audit_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    issued_ops = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.OPS_READ])

    assert api.client.get(SOURCES).status_code == 401
    assert (
        api.client.get(SOURCES, headers={"Authorization": "Bearer not-a-token"}).status_code == 401
    )
    assert (
        api.client.get(SOURCES, headers={"Authorization": "Bearer atk_" + "Q" * 43}).status_code
        == 401
    )
    # POST refused for missing scope must not write an admin_api_reads row.
    post_resp = api.client.post(
        STAGE_PMC,
        headers={"Authorization": f"Bearer {issued_ops.secret}"},
        json={
            "articles": [
                {
                    "pmcid": "PMC1234567",
                    "evidence_tier": "peer_reviewed",
                    "sports": ["gym"],
                }
            ]
        },
    )
    assert post_resp.status_code == 403
    assert await api.reads.list_for_user(api.admin.id) == []


async def test_deleting_token_owner_account_cascades_admin_api_reads(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 3 + tenancy: deleting the token owner removes their rows while another admin's rows stay
    and are isolated by `list_for_user`."""
    api = await _api(db_session_factory)
    other = await _user(db_session_factory, prefix="audit-other")
    api.admin_emails.append(other.email)

    leaving_token = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    staying_token = await api.issuer.issue(other.id, days=7, scopes=[TokenScope.KNOWLEDGE])

    assert (
        api.client.get(
            SOURCES, headers={"Authorization": f"Bearer {leaving_token.secret}"}
        ).status_code
        == 200
    )
    assert (
        api.client.get(
            SOURCES, headers={"Authorization": f"Bearer {staying_token.secret}"}
        ).status_code
        == 200
    )

    leaving_rows = await api.reads.list_for_user(api.admin.id)
    staying_rows = await api.reads.list_for_user(other.id)
    assert [row.user_id for row in leaving_rows] == [api.admin.id]
    assert [row.user_id for row in staying_rows] == [other.id]

    await SqlAlchemyUsersRepository(db_session_factory).delete(api.admin.id)

    assert await api.reads.list_for_user(api.admin.id) == []
    assert len(await api.reads.list_for_user(other.id)) == 1


async def test_purge_removes_91_day_old_read_and_keeps_89_day_old_read(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 4: The purge removes a row 91 days old and keeps one 89 days old."""
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    old_91_id = uuid4()
    fresh_89_id = uuid4()

    await api.reads.record(
        NewAdminApiRead(
            id=old_91_id,
            token_id=issued.token.id,
            user_id=api.admin.id,
            route=SOURCES,
            parameters={"limit": "10"},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW - timedelta(days=91),
        )
    )
    await api.reads.record(
        NewAdminApiRead(
            id=fresh_89_id,
            token_id=issued.token.id,
            user_id=api.admin.id,
            route=SOURCES,
            parameters={"limit": "10"},
            row_count=2,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW - timedelta(days=89),
        )
    )

    output = io.StringIO()
    await cli.purge_conversations(
        clock=api.clock,
        conversations=SqlAlchemyConversationRepository(
            db_session_factory, clock=api.clock, retention_days=14
        ),
        retention_days=14,
        admin_api_reads=api.reads,
        admin_api_read_retention_days=ADMIN_API_READ_RETENTION_DAYS,
        output=output,
    )

    assert output.getvalue().startswith("purge: result=ok deleted=")
    remaining = await api.reads.list_for_user(api.admin.id)
    assert [row.id for row in remaining] == [fresh_89_id]


async def test_knowledge_list_fails_and_returns_no_data_when_audit_write_fails(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 5: If the audit write fails, the request fails and returns no data."""
    api = await _api(
        db_session_factory,
        reads_repo=_FailingReadsRepository(),
        raise_server_exceptions=False,
    )
    await _add_source(api, title="Secret Deload Protocol")
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])

    response = api.client.get(SOURCES, headers={"Authorization": f"Bearer {issued.secret}"})

    assert response.status_code == 500
    assert "Secret Deload Protocol" not in response.text
    assert '"sources"' not in response.text


async def test_refused_get_drops_invalid_and_pii_values_under_allowlisted_param_names(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.OPS_READ])

    response = api.client.get(
        f"{SOURCES}?after=athlete@example.com&limit=my-secret&limit=9999",
        headers={"Authorization": f"Bearer {issued.secret}"},
    )

    assert response.status_code == 403
    rows = await api.reads.list_for_user(api.admin.id)
    assert len(rows) == 1
    assert rows[0].outcome is AdminApiReadOutcome.REFUSED
    assert rows[0].parameters == {}


async def test_authenticated_get_422_writes_refused_audit_row_without_invalid_values(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])

    response = api.client.get(
        f"{SOURCES}?after=not-a-uuid&limit=999",
        headers={"Authorization": f"Bearer {issued.secret}"},
    )

    assert response.status_code == 422
    rows = await api.reads.list_for_user(api.admin.id)
    assert len(rows) == 1
    assert rows[0].token_id == issued.token.id
    assert rows[0].user_id == api.admin.id
    assert rows[0].route == SOURCES
    assert rows[0].outcome is AdminApiReadOutcome.REFUSED
    assert rows[0].row_count is None
    assert rows[0].parameters == {}


async def test_list_recent_for_user_caps_per_token_orders_ties_by_id_asc_and_scopes_user(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    other = await _user(db_session_factory, prefix="audit-other")
    token_a = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    token_b = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.OPS_READ])
    other_token = await api.issuer.issue(other.id, days=7, scopes=[TokenScope.KNOWLEDGE])

    tie_low = UUID("00000000-0000-0000-0000-000000000001")
    tie_high = UUID("00000000-0000-0000-0000-000000000002")
    older = UUID("00000000-0000-0000-0000-000000000003")
    for read in (
        NewAdminApiRead(
            id=tie_high,
            token_id=token_a.token.id,
            user_id=api.admin.id,
            route=SOURCES,
            parameters={},
            row_count=2,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW,
        ),
        NewAdminApiRead(
            id=tie_low,
            token_id=token_a.token.id,
            user_id=api.admin.id,
            route=SOURCES,
            parameters={},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW,
        ),
        NewAdminApiRead(
            id=older,
            token_id=token_a.token.id,
            user_id=api.admin.id,
            route=SOURCES,
            parameters={},
            row_count=0,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW - timedelta(minutes=5),
        ),
        NewAdminApiRead(
            id=uuid4(),
            token_id=token_b.token.id,
            user_id=api.admin.id,
            route="/ops/diagnostics/summary",
            parameters={},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW - timedelta(minutes=1),
        ),
        NewAdminApiRead(
            id=uuid4(),
            token_id=other_token.token.id,
            user_id=other.id,
            route=SOURCES,
            parameters={},
            row_count=9,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW,
        ),
    ):
        await api.reads.record(read)

    assert await api.reads.list_recent_for_user(api.admin.id, limit_per_token=0) == []
    recent = await api.reads.list_recent_for_user(api.admin.id, limit_per_token=2)

    assert [row.id for row in recent if row.token_id == token_a.token.id] == [tie_low, tie_high]
    assert [row.token_id for row in recent].count(token_b.token.id) == 1
    assert all(row.user_id == api.admin.id for row in recent)
