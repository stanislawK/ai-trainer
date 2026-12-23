"""Integration tests for content-free ops summary API routes (ADR-0038, #803)."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import Mount, Route

from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.ops_summary_repository import SqlAlchemyOpsSummaryRepository
from ai_trainer.adapters.orm import ChatMessageOrm, ConversationOrm, FeedbackEventOrm, LlmCallOrm
from ai_trainer.adapters.pmc import PmcCloudMetadata
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import AdminTokens, TokenAuthenticator
from ai_trainer.application.knowledge_file_staging import FileStaging
from ai_trainer.application.knowledge_sources import KnowledgeSources
from ai_trainer.application.knowledge_staging import KnowledgeStaging
from ai_trainer.application.ops import OpsSummaries
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.ops import OPS_MAX_LLM_CALL_GROUPS
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.main import create_app
from ai_trainer.settings import Settings
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.api import build_api_router
from ai_trainer.web.csrf import CsrfMiddleware
from ai_trainer.web.rate_limit import RateLimitMiddleware
from ai_trainer.web.templating import build_templates
from tests.pmc_support import BUCKET, FakeBucket

SECRET = b"ops-integration-test-secret"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
OPS_VERSION = "/api/admin/ops/version"
OPS_LLM_CALLS = "/api/admin/ops/llm-calls"
OPS_FEEDBACK = "/api/admin/ops/feedback"


class _Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


@dataclass
class _Api:
    app: FastAPI
    client: TestClient
    factory: Callable[[], AsyncSession]
    clock: _Clock
    admin: User
    issuer: AdminTokens
    admin_emails: list[str]

    async def token(
        self,
        user: User | None = None,
        *,
        scope: TokenScope = TokenScope.OPS_READ,
        days: int = 30,
    ) -> str:
        return (await self.issuer.issue((user or self.admin).id, days=days, scopes=[scope])).secret


async def _user(
    factory: Callable[[], AsyncSession],
    *,
    email: str | None = None,
    name: str | None = None,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    sub = f"ops-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=email or f"{sub}@example.com",
            name=name or sub,
            locale="en",
            status=status,
        )
    )


async def _api(
    factory: Callable[[], AsyncSession],
    *,
    per_minute: int = 120,
    failures: int = 10,
) -> _Api:
    users = SqlAlchemyUsersRepository(factory)
    sessions = SqlAlchemySessionsRepository(factory)
    tokens = SqlAlchemyAdminTokensRepository(factory)
    sources = SqlAlchemyKnowledgeSourcesRepository(factory)
    reads = SqlAlchemyAdminApiReadsRepository(factory)
    clock = _Clock()
    admin = await _user(factory)
    admin_emails = [admin.email]
    templates = build_templates()
    read_audit = AdminApiReadRecorder(reads=reads, clock=clock)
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
            read_audit=read_audit,
            ops=OpsSummaries(
                ops=SqlAlchemyOpsSummaryRepository(factory),
                clock=clock,
                app_version="test-version",
            ),
        )
    )
    app.add_middleware(CsrfMiddleware, secret_key=SECRET, templates=templates)
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=clock,
        templates=templates,
        admin_emails=admin_emails,
    )
    app.add_middleware(
        RateLimitMiddleware,
        clock=clock,
        templates=templates,
        auth_per_minute=10,
        session_per_minute=120,
        token_per_minute=per_minute,
        token_failures_per_address_per_minute=failures,
    )
    return _Api(
        app=app,
        client=TestClient(app),
        factory=factory,
        clock=clock,
        admin=admin,
        issuer=AdminTokens(tokens=tokens, clock=clock),
        admin_emails=admin_emails,
    )


async def _audit_rows(factory: Callable[[], AsyncSession]) -> list[tuple[str, str, int | None]]:
    async with factory() as session:
        result = await session.execute(
            text("SELECT route, outcome, row_count FROM admin_api_reads ORDER BY created_at, id")
        )
        return [(row[0], row[1], row[2]) for row in result.all()]


async def test_ops_read_token_without_session_succeeds(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    ops_token = await api.token(scope=TokenScope.OPS_READ)
    headers = {"Authorization": f"Bearer {ops_token}"}

    version_resp = api.client.get(OPS_VERSION, headers=headers)
    assert version_resp.status_code == 200
    assert version_resp.json()["app_version"] == "test-version"
    assert isinstance(version_resp.json()["schema_head"], str)

    llm_resp = api.client.get(OPS_LLM_CALLS, headers=headers)
    assert llm_resp.status_code == 200
    assert llm_resp.json()["groups"] == []
    assert llm_resp.json()["truncated"] is False

    fb_resp = api.client.get(OPS_FEEDBACK, headers=headers)
    assert fb_resp.status_code == 200
    assert fb_resp.json()["counts"] == []
    assert fb_resp.json()["truncated"] is False

    rows = await _audit_rows(db_session_factory)
    assert sorted(rows) == sorted(
        [
            (OPS_VERSION, "ok", 1),
            (OPS_LLM_CALLS, "ok", 0),
            (OPS_FEEDBACK, "ok", 0),
        ]
    )

    # Wrong scopes are denied with 403.
    knowledge_token = await api.token(scope=TokenScope.KNOWLEDGE)
    field_token = await api.token(scope=TokenScope.FIELD_READ)
    assert (
        api.client.get(
            OPS_VERSION, headers={"Authorization": f"Bearer {knowledge_token}"}
        ).status_code
        == 403
    )
    assert (
        api.client.get(OPS_VERSION, headers={"Authorization": f"Bearer {field_token}"}).status_code
        == 403
    )

    # Missing token is 401.
    assert api.client.get(OPS_VERSION).status_code == 401

    # Query-string token is refused with 400.
    assert api.client.get(f"{OPS_VERSION}?token={ops_token}").status_code == 400

    # Non-admin token is denied with 403.
    non_admin = await _user(db_session_factory)
    non_admin_token = await api.token(user=non_admin, scope=TokenScope.OPS_READ)
    assert (
        api.client.get(
            OPS_VERSION, headers={"Authorization": f"Bearer {non_admin_token}"}
        ).status_code
        == 403
    )

    # Revoked and expired tokens are 401.
    issued_revoked = await api.issuer.issue(api.admin.id, days=5, scopes=[TokenScope.OPS_READ])
    await api.issuer.revoke(api.admin.id, issued_revoked.token.id)
    assert (
        api.client.get(
            OPS_VERSION, headers={"Authorization": f"Bearer {issued_revoked.secret}"}
        ).status_code
        == 401
    )

    expired_token = await api.token(scope=TokenScope.OPS_READ, days=1)
    api.clock.at = NOW + timedelta(days=2)
    assert (
        api.client.get(
            OPS_VERSION, headers={"Authorization": f"Bearer {expired_token}"}
        ).status_code
        == 401
    )


async def test_ops_responses_contain_no_user_identifiers_or_content(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    athlete = await _user(
        db_session_factory,
        email="secret-athlete@example.com",
        name="Secret Athlete Name",
    )
    secret_title = "SECRET-CONVERSATION-TITLE-803"
    secret_message = "SECRET-MESSAGE-SENTINEL-803"
    conversation_id = uuid4()
    async with db_session_factory() as session:
        session.add(
            ConversationOrm(
                id=conversation_id,
                user_id=athlete.id,
                title=secret_title,
                last_message_at=NOW - timedelta(hours=1),
            )
        )
        await session.flush()
        session.add(
            ChatMessageOrm(
                user_id=athlete.id,
                conversation_id=conversation_id,
                role="user",
                text=secret_message,
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            LlmCallOrm(
                user_id=athlete.id,
                template_id="gym.answer",
                template_version=1,
                model="test/model",
                input_tokens=100,
                output_tokens=50,
                cost=Decimal("0.002500"),
                latency_ms=120,
                outcome="success",
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            LlmCallOrm(
                user_id=athlete.id,
                template_id="gym.answer",
                template_version=1,
                model="test/model",
                input_tokens=50,
                output_tokens=20,
                cost=None,
                latency_ms=200,
                outcome="success",
                created_at=NOW - timedelta(minutes=30),
            )
        )
        session.add(
            FeedbackEventOrm(
                user_id=athlete.id,
                kind="draft_edited",
                template_id="gym.extract",
                template_version=1,
                fields=["sets"],
                created_at=NOW - timedelta(hours=2),
            )
        )
        await session.commit()

    ops_token = await api.token(scope=TokenScope.OPS_READ)
    headers = {"Authorization": f"Bearer {ops_token}"}
    forbidden = [
        str(athlete.id),
        str(api.admin.id),
        str(conversation_id),
        "secret-athlete@example.com",
        "Secret Athlete Name",
        secret_title,
        secret_message,
        api.admin.email,
        "user_id",
    ]
    if api.admin.name is not None:
        forbidden.append(api.admin.name)

    for path in (OPS_VERSION, OPS_LLM_CALLS, OPS_FEEDBACK):
        response = api.client.get(path, headers=headers)
        assert response.status_code == 200
        body = response.text
        for token in forbidden:
            assert token not in body

    llm_data = api.client.get(OPS_LLM_CALLS, headers=headers).json()
    assert len(llm_data["groups"]) == 1
    group = llm_data["groups"][0]
    assert group["template_id"] == "gym.answer"
    assert group["count"] == 2
    assert group["null_cost_count"] == 1
    assert Decimal(group["total_cost"]) == Decimal("0.002500")
    assert group["max_latency_ms"] == 200

    fb_data = api.client.get(OPS_FEEDBACK, headers=headers).json()
    assert fb_data["counts"] == [{"kind": "draft_edited", "count": 1}]


async def test_ops_window_over_31_days_returns_422(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    ops_token = await api.token(scope=TokenScope.OPS_READ)
    headers = {"Authorization": f"Bearer {ops_token}"}
    since = (NOW - timedelta(days=32)).isoformat()
    until = NOW.isoformat()

    for path in (OPS_LLM_CALLS, OPS_FEEDBACK):
        response = api.client.get(path, params={"since": since, "until": until}, headers=headers)
        assert response.status_code == 422

    # Invalid/non-datetime and naive query values are also 422 and still audited as refused.
    bad = api.client.get(OPS_LLM_CALLS, params={"since": "not-a-date"}, headers=headers)
    assert bad.status_code == 422
    naive = api.client.get(OPS_LLM_CALLS, params={"since": "2026-12-23T12:00:00"}, headers=headers)
    assert naive.status_code == 422

    rows = await _audit_rows(db_session_factory)
    assert sorted(rows) == sorted(
        [
            (OPS_LLM_CALLS, "refused", None),
            (OPS_FEEDBACK, "refused", None),
            (OPS_LLM_CALLS, "refused", None),
            (OPS_LLM_CALLS, "refused", None),
        ]
    )


def _iter_routes(routes: list[object], prefix: str = "") -> list[tuple[str, set[str] | None]]:
    found: list[tuple[str, set[str] | None]] = []
    for route in routes:
        if isinstance(route, APIRoute | Route):
            methods = None if route.methods is None else set(route.methods)
            found.append((f"{prefix}{route.path}", methods))
            continue
        if isinstance(route, Mount):
            full_prefix = f"{prefix}{route.path}"
            found.append((full_prefix, None))
            found.extend(_iter_routes(list(route.routes), prefix=full_prefix))
            continue
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            found.extend(_iter_routes(list(original_router.routes), prefix=prefix))
    return found


def test_all_ops_api_routes_are_get_only() -> None:
    app = create_app(Settings())
    ops_routes = [
        (path, methods)
        for path, methods in _iter_routes(list(app.routes))
        if path.startswith("/api/admin/ops")
    ]
    assert {path for path, _ in ops_routes} == {OPS_VERSION, OPS_LLM_CALLS, OPS_FEEDBACK}
    for path, methods in ops_routes:
        assert methods is not None, f"Non-method route/mount found under /api/admin/ops: {path}"
        assert methods == {"GET"}, f"Route {path} allows non-GET methods: {sorted(methods)}"
    schema_paths = {
        path: methods
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/admin/ops")
    }
    assert set(schema_paths) == {OPS_VERSION, OPS_LLM_CALLS, OPS_FEEDBACK}
    for methods in schema_paths.values():
        assert set(methods) == {"get"}


async def test_ops_llm_calls_respects_group_cap(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    api = await _api(db_session_factory)
    athlete = await _user(db_session_factory)
    async with db_session_factory() as session:
        session.add_all(
            [
                LlmCallOrm(
                    user_id=athlete.id,
                    template_id=f"tpl.{i:03d}",
                    template_version=1,
                    model="test/model",
                    input_tokens=1,
                    output_tokens=1,
                    cost=Decimal("0.000001"),
                    latency_ms=10,
                    outcome="success",
                    created_at=NOW - timedelta(minutes=1),
                )
                for i in range(OPS_MAX_LLM_CALL_GROUPS + 5)
            ]
        )
        await session.commit()

    ops_token = await api.token(scope=TokenScope.OPS_READ)
    response = api.client.get(OPS_LLM_CALLS, headers={"Authorization": f"Bearer {ops_token}"})

    assert response.status_code == 200
    body = response.json()
    assert len(body["groups"]) == OPS_MAX_LLM_CALL_GROUPS
    assert body["truncated"] is True
