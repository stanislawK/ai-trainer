"""Scoped admin tokens on real PostgreSQL and the knowledge API (ADR-0038, #800)."""

import asyncio
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.pmc import PmcCloudMetadata
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import AdminTokens, TokenAuthenticator
from ai_trainer.application.knowledge_file_staging import FileStaging
from ai_trainer.application.knowledge_sources import KnowledgeSources
from ai_trainer.application.knowledge_staging import KnowledgeStaging
from ai_trainer.domain.admin_tokens import (
    DISPLAY_PREFIX_LENGTH,
    TOKEN_PREFIX,
    TokenScope,
    token_hash,
)
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.settings import Settings
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.api import build_api_router
from ai_trainer.web.csrf import CsrfMiddleware
from ai_trainer.web.rate_limit import RateLimitMiddleware
from ai_trainer.web.templating import build_templates
from tests.pmc_support import BUCKET, FakeBucket

SECRET = b"scope-integration-test-secret"
SOURCES = "/api/admin/knowledge/sources"
STAGE_PMC = "/api/admin/knowledge/stage/pmc"
PRE_MIGRATION_REV = "dc96ecfcb196"
NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


@dataclass
class _Api:
    client: TestClient
    factory: Callable[[], AsyncSession]
    clock: _Clock
    admin: User
    issuer: AdminTokens
    admin_emails: list[str]


async def _api(factory: Callable[[], AsyncSession]) -> _Api:
    users = SqlAlchemyUsersRepository(factory)
    sessions = SqlAlchemySessionsRepository(factory)
    tokens = SqlAlchemyAdminTokensRepository(factory)
    sources = SqlAlchemyKnowledgeSourcesRepository(factory)
    clock = _Clock()
    sub = f"scope-api-{uuid4()}"
    admin = await users.create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name=sub,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    admin_emails = [admin.email]
    templates = build_templates()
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
            read_audit=AdminApiReadRecorder(
                reads=SqlAlchemyAdminApiReadsRepository(factory), clock=clock
            ),
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=clock,
        templates=templates,
        admin_emails=admin_emails,
    )
    app.add_middleware(CsrfMiddleware, secret_key=SECRET, templates=templates)
    app.add_middleware(
        RateLimitMiddleware,
        clock=clock,
        templates=templates,
        auth_per_minute=10,
        session_per_minute=120,
        token_per_minute=120,
        token_failures_per_address_per_minute=10,
    )
    return _Api(
        client=TestClient(app),
        factory=factory,
        clock=clock,
        admin=admin,
        issuer=AdminTokens(tokens=tokens, clock=clock),
        admin_emails=admin_emails,
    )


async def _last_used(api: _Api, token_id: object) -> datetime | None:
    async with api.factory() as session:
        value = await session.scalar(
            text("SELECT last_used_at FROM admin_tokens WHERE id = :id"), {"id": token_id}
        )
        assert value is None or isinstance(value, datetime)
        return value


@contextmanager
def _throwaway_database(suffix: str) -> Iterator[str]:
    shared_url = str(Settings().database_url)
    db_name = f"{make_url(shared_url).database}_{suffix}_{os.getpid()}"
    shared_dsn = to_psycopg_dsn(shared_url)
    with psycopg.connect(shared_dsn, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
        )
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
    url = make_url(shared_url).set(database=db_name).render_as_string(hide_password=False)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    try:
        yield url
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        with psycopg.connect(shared_dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
            )


def test_pre_migration_token_passes_knowledge_routes() -> None:
    """AC 1: A token minted before the migration still passes on the knowledge routes afterwards."""
    user_id = uuid4()
    token_id = uuid4()
    secret = TOKEN_PREFIX + "P" * 43
    admin_email = f"pre-mig-{user_id}@example.com"
    config = Config("alembic.ini")

    with _throwaway_database("pre_mig_token") as url:
        command.upgrade(config, PRE_MIGRATION_REV)
        with psycopg.connect(to_psycopg_dsn(url)) as conn:
            conn.execute(
                """
                INSERT INTO users (id, sub, email, name, locale, status, created_at)
                VALUES (%s, %s, %s, %s, 'en', 'active', %s)
                """,
                (user_id, f"sub-{user_id}", admin_email, "Pre Migration Admin", NOW),
            )
            conn.execute(
                """
                INSERT INTO admin_tokens
                    (id, user_id, token_hash, display_prefix, created_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    token_id,
                    user_id,
                    token_hash(secret),
                    secret[:DISPLAY_PREFIX_LENGTH],
                    NOW,
                    NOW + timedelta(days=14),
                ),
            )
            conn.commit()

        command.upgrade(config, "head")

        with psycopg.connect(to_psycopg_dsn(url)) as conn:
            row = conn.execute(
                "SELECT scopes FROM admin_tokens WHERE id = %s", (token_id,)
            ).fetchone()
        assert row == (["knowledge"],)

        engine = create_async_engine(url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            clock = _Clock(NOW + timedelta(minutes=5))
            sources = SqlAlchemyKnowledgeSourcesRepository(factory)
            app = FastAPI()
            app.include_router(
                build_api_router(
                    authenticator=TokenAuthenticator(
                        tokens=SqlAlchemyAdminTokensRepository(factory),
                        users=SqlAlchemyUsersRepository(factory),
                        clock=clock,
                        admin_emails=[admin_email],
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
                    read_audit=AdminApiReadRecorder(
                        reads=SqlAlchemyAdminApiReadsRepository(factory), clock=clock
                    ),
                )
            )
            with TestClient(app) as client:
                response = client.get(SOURCES, headers={"Authorization": f"Bearer {secret}"})
            assert response.status_code == 200, response.text
        finally:
            asyncio.run(engine.dispose())


@pytest.mark.parametrize(
    "scope", [TokenScope.OPS_READ, TokenScope.FIELD_READ], ids=["ops-read", "field-read"]
)
async def test_token_without_knowledge_scope_gets_403_without_listing_scopes(
    db_session_factory: Callable[[], AsyncSession],
    scope: TokenScope,
) -> None:
    """AC 2: A token without `knowledge` gets 403 on knowledge routes, with no scopes listed."""
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=7, scopes=[scope])
    headers = {"Authorization": f"Bearer {issued.secret}"}

    get_resp = api.client.get(SOURCES, headers=headers)
    post_resp = api.client.post(
        STAGE_PMC,
        headers=headers,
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

    for response in (get_resp, post_resp):
        assert response.status_code == 403, response.text
        assert response.json() == {"detail": "This token is not allowed on this route."}
        body_lower = response.text.lower()
        for forbidden in ("knowledge", "ops:read", "field:read", "scope"):
            assert forbidden not in body_lower
    assert await _last_used(api, issued.token.id) is None


@pytest.mark.parametrize(
    ("case", "scope", "expected_status", "expected_detail"),
    [
        ("expired", TokenScope.KNOWLEDGE, 401, "Not authenticated."),
        ("expired", TokenScope.OPS_READ, 401, "Not authenticated."),
        ("revoked", TokenScope.KNOWLEDGE, 401, "Not authenticated."),
        ("revoked", TokenScope.OPS_READ, 401, "Not authenticated."),
        ("disabled", TokenScope.OPS_READ, 403, "This token's account can't use the API."),
        ("not_admin", TokenScope.OPS_READ, 403, "This token's account can't use the API."),
    ],
    ids=[
        "expired-knowledge",
        "expired-ops",
        "revoked-knowledge",
        "revoked-ops",
        "disabled-owner",
        "not-admin-owner",
    ],
)
async def test_expired_revoked_and_non_admin_tokens_refused_as_today(
    db_session_factory: Callable[[], AsyncSession],
    case: str,
    scope: TokenScope,
    expected_status: int,
    expected_detail: str,
) -> None:
    """AC 3: Expired, revoked, inactive, or non-admin tokens are refused as today (before scope)."""
    api = await _api(db_session_factory)
    issued = await api.issuer.issue(api.admin.id, days=1, scopes=[scope])

    if case == "expired":
        api.clock.at = NOW + timedelta(days=1)
    elif case == "revoked":
        await api.issuer.revoke(api.admin.id, issued.token.id)
    elif case == "disabled":
        async with api.factory() as session:
            await session.execute(
                text("UPDATE users SET status = 'disabled' WHERE id = :id"), {"id": api.admin.id}
            )
            await session.commit()
    elif case == "not_admin":
        api.admin_emails.clear()

    response = api.client.get(SOURCES, headers={"Authorization": f"Bearer {issued.secret}"})

    assert response.status_code == expected_status, response.text
    assert response.json() == {"detail": expected_detail}
    if expected_status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"
    assert await _last_used(api, issued.token.id) is None


async def test_captured_logs_contain_no_token_value(
    db_session_factory: Callable[[], AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC 5: Captured logs contain no token value across 200, 403 scope-denied, 401, and 403."""
    api = await _api(db_session_factory)
    ok_token = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    wrong_scope = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.OPS_READ])
    revoked_token = await api.issuer.issue(api.admin.id, days=7, scopes=[TokenScope.KNOWLEDGE])
    await api.issuer.revoke(api.admin.id, revoked_token.token.id)
    expiring_token = await api.issuer.issue(api.admin.id, days=1, scopes=[TokenScope.KNOWLEDGE])
    secrets_used = [
        ok_token.secret,
        wrong_scope.secret,
        revoked_token.secret,
        expiring_token.secret,
    ]

    with caplog.at_level(logging.DEBUG):
        assert (
            api.client.get(
                SOURCES, headers={"Authorization": f"Bearer {ok_token.secret}"}
            ).status_code
            == 200
        )
        assert (
            api.client.get(
                SOURCES, headers={"Authorization": f"Bearer {wrong_scope.secret}"}
            ).status_code
            == 403
        )
        assert (
            api.client.get(
                SOURCES, headers={"Authorization": f"Bearer {revoked_token.secret}"}
            ).status_code
            == 401
        )
        api.clock.at = NOW + timedelta(days=1)
        assert (
            api.client.get(
                SOURCES, headers={"Authorization": f"Bearer {expiring_token.secret}"}
            ).status_code
            == 401
        )
        api.clock.at = NOW
        api.admin_emails.clear()
        assert (
            api.client.get(
                SOURCES, headers={"Authorization": f"Bearer {ok_token.secret}"}
            ).status_code
            == 403
        )

    combined = "\n".join([caplog.text, *(record.getMessage() for record in caplog.records)])
    for secret in secrets_used:
        assert secret not in combined
        assert secret[len(TOKEN_PREFIX) :] not in combined
