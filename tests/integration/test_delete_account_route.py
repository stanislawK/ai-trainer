"""Integration tests for self-service account deletion (G7, ADR-0004, ADR-0005, ticket #17)
through the real middleware stack and PostgreSQL: the deleted user is signed out immediately,
no row in any user-owned table survives, and another user's data is untouched."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.llm_calls_repository import SqlAlchemyLlmCallsRepository
from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    ConversationOrm,
    SessionOrm,
    UserStatusChangeOrm,
)
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation
from ai_trainer.domain.llm_calls import LlmCallOutcome, NewLlmCall
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.settings import build_settings_router
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import FixedClock
from tests.integration.test_gym_activity_store import _gym
from tests.integration.test_session_continuity_repository import _START, _athlete
from tests.unit.test_external_connections import FakeConnections
from tests.unit.test_settings_route import FakeSports, NoGyms, NoPlans

FROZEN_NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
SECRET = b"integration-test-secret"

_CSRF_TOKEN_IN_HTML = re.compile(r'hx-headers:inherited=\'\{"X-CSRF-Token": "([0-9a-f]+)"\}\'')


class FakeClock:
    def now(self) -> datetime:
        return FROZEN_NOW


def _client(
    *, users: SqlAlchemyUsersRepository, sessions: SqlAlchemySessionsRepository
) -> TestClient:
    app = FastAPI()
    templates = build_templates()
    app.include_router(
        build_settings_router(
            templates,
            users=users,
            profile=FakeSports(),
            connections=FakeConnections(),
            sync_window_days=14,
            gyms=MyGyms(NoGyms(), FakeClock()),
            plans=NoPlans(),
            sports=default_sport_registry(),
            clock=FakeClock(),
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=FakeClock(),
        templates=templates,
        admin_emails=[],
    )
    app.add_middleware(CsrfMiddleware, secret_key=SECRET, templates=templates)
    return TestClient(app)


async def _create_active_user(users: SqlAlchemyUsersRepository, *, sub: str) -> User:
    return await users.create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=sub, locale="en", status=UserStatus.ACTIVE
        )
    )


async def _create_session(sessions: SqlAlchemySessionsRepository, user: User) -> UUID:
    session = await sessions.create(
        NewSession(user_id=user.id, expires_at=FROZEN_NOW + timedelta(days=1))
    )
    return session.id


def _csrf_token(client: TestClient) -> str:
    """The token lives in `layouts/base.html`'s `<html>` tag, so a full-page GET is required --
    an `HX-Request` partial doesn't render it."""
    page = client.get("/settings")
    match = _CSRF_TOKEN_IN_HTML.search(page.text)
    assert match is not None, page.text
    return match.group(1)


async def test_confirming_deletion_ends_session_and_next_request_is_unauthenticated(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    user = await _create_active_user(users, sub="delete-me-1")
    session_id = await _create_session(sessions, user)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(session_id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/"
    assert await users.get(user.id) is None
    assert await sessions.get(session_id) is None

    # A fresh request carrying the very same (now-dead) session cookie is unauthenticated,
    # not merely logged out client-side.
    other_client = _client(users=users, sessions=sessions)
    other_client.cookies.set(SESSION_COOKIE_NAME, str(session_id))
    assert other_client.get("/settings").status_code == 401


_INSERT_STATUS_CHANGE = text(
    "INSERT INTO user_status_changes "
    "(id, actor_user_id, target_user_id, old_status, new_status) "
    "VALUES (:id, :actor_user_id, :target_user_id, 'pending', 'active')"
)


_TRAINING_TABLES = (
    "training_sessions",
    "training_session_sources",
    "session_drafts",
    "clarifications",
)
_INSERT_TRAINING_SESSION = text(
    "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, payload,"
    " payload_version, created_at, updated_at) VALUES (:id, :user_id, 'climbing', '2026-10-02',"
    " 'UTC', '{}', 1, now(), now())"
)
_INSERT_TRAINING_SOURCE = text(
    "INSERT INTO training_session_sources (id, user_id, session_id, raw_text, source, logged_at)"
    " VALUES (:id, :user_id, :session_id, 'I climbed', 'chat', now())"
)
_INSERT_CLARIFICATION = text(
    "INSERT INTO clarifications (id, user_id, conversation_id, message_id, draft_id, purpose,"
    " clarification, status, created_at) VALUES (:id, :user_id, :conversation_id, :message_id,"
    " :draft_id, 'sport', '{}', 'open', now())"
)
_GYM_TABLES = ("gym_exercise_entries", "gym_sets", "athlete_bands", "athlete_machines")
_INSERT_CUSTOM_EXERCISE = text(
    "INSERT INTO exercises (id, sport_id, owner_user_id, source, name, default_measure)"
    " VALUES (:id, 'gym', :user_id, 'custom', 'My squat', 'reps')"
)


async def test_no_user_owned_row_references_the_deleted_user_id(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    llm_calls = SqlAlchemyLlmCallsRepository(db_session_factory)
    chat = SqlAlchemyChatRepository(db_session_factory)
    conversations = SqlAlchemyConversationRepository(
        db_session_factory, clock=FixedClock(), retention_days=14
    )
    admin = await _create_active_user(users, sub="delete-me-audit-actor")
    target = await _create_active_user(users, sub="delete-me-audit-target")
    session_id = await _create_session(sessions, admin)
    # `admin` appears as both the actor and the target of an audit row (inserted directly so
    # the live status column isn't disturbed by going through the status-change service), and
    # has an `llm_calls` row of their own -- every user-owned table gets a reference.
    async with db_session_factory() as db:
        await db.execute(
            _INSERT_STATUS_CHANGE,
            {"id": uuid4(), "actor_user_id": admin.id, "target_user_id": target.id},
        )
        await db.execute(
            _INSERT_STATUS_CHANGE,
            {"id": uuid4(), "actor_user_id": target.id, "target_user_id": admin.id},
        )
        await db.commit()
    await llm_calls.record(
        NewLlmCall(
            user_id=admin.id,
            template_id="greeter",
            template_version=1,
            model="openai/gpt-5-mini",
            input_tokens=10,
            output_tokens=5,
            cost=None,
            latency_ms=42,
            outcome=LlmCallOutcome.SUCCESS,
        )
    )
    sent_at = datetime(2026, 10, 2, tzinfo=UTC)

    async def talk(title: str) -> tuple[Conversation, ChatMessage]:
        conversation = await conversations.create(admin.id, title, sent_at)
        message = await chat.add(
            admin.id, conversation.id, ChatRole.USER, "gone with the account", sent_at
        )
        return conversation, message

    await talk("first")
    gone, log = await talk("second")
    # A row in each training-session table (ADR-0022): a saved session with its source, and a
    # pending draft with an open question in the last conversation.
    draft = await SqlAlchemySessionDraftRepository(db_session_factory, stores=STORES).add(
        admin.id,
        gone.id,
        log.id,
        "climbing",
        SessionDraft(
            occurred_on=sent_at.date(),
            date_source="assumed_today",
            timezone="UTC",
            payload={"sport": "climbing", "activities": []},
        ),
        payload_version=1,
        created_at=sent_at,
    )
    session_row_id = uuid4()
    async with db_session_factory() as db:
        await db.execute(_INSERT_TRAINING_SESSION, {"id": session_row_id, "user_id": admin.id})
        await db.execute(
            _INSERT_TRAINING_SOURCE,
            {"id": uuid4(), "user_id": admin.id, "session_id": session_row_id},
        )
        await db.execute(
            _INSERT_CLARIFICATION,
            {
                "id": uuid4(),
                "user_id": admin.id,
                "conversation_id": gone.id,
                "message_id": log.id,
                "draft_id": draft.id,
            },
        )
        await db.commit()
    kept = await conversations.create(target.id, "kept", sent_at)
    await chat.add(target.id, kept.id, ChatRole.USER, "stays", sent_at)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(session_id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    async with db_session_factory() as db:
        session_rows = (
            await db.scalars(select(SessionOrm).where(SessionOrm.user_id == admin.id))
        ).all()
        status_change_rows = (
            await db.scalars(
                select(UserStatusChangeOrm).where(
                    (UserStatusChangeOrm.actor_user_id == admin.id)
                    | (UserStatusChangeOrm.target_user_id == admin.id)
                )
            )
        ).all()
        conversation_rows = (
            await db.scalars(select(ConversationOrm).where(ConversationOrm.user_id == admin.id))
        ).all()
        message_rows = (
            await db.scalars(select(ChatMessageOrm).where(ChatMessageOrm.user_id == admin.id))
        ).all()
        training_counts = [
            await db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"), {"id": admin.id}
            )
            for table in _TRAINING_TABLES
        ]
    assert session_rows == []
    assert status_change_rows == []
    assert await llm_calls.list_for_user(admin.id) == []
    assert conversation_rows == []
    assert message_rows == []
    assert training_counts == [0, 0, 0, 0]
    assert await conversations.get(target.id, kept.id) is not None
    assert [m.text for m in await chat.list_recent(target.id, kept.id, 50)] == ["stays"]


async def _routing_decision(factory: Callable[[], AsyncSession], user_id: UUID) -> None:
    """One stored routing decision of the user's own message (ADR-0039)."""
    ids = {"user": user_id, "conversation": uuid4(), "message": uuid4()}
    async with factory() as db:
        for statement in (
            "INSERT INTO conversations (id, user_id, last_message_at)"
            " VALUES (:conversation, :user, now())",
            "INSERT INTO chat_messages (id, user_id, conversation_id, role, text)"
            " VALUES (:message, :user, :conversation, 'user', 'hi')",
            "INSERT INTO routing_decision_accounts (user_id) VALUES (:user)",
            "INSERT INTO routing_decisions (user_id, conversation_id, message_id, sequence, stage,"
            " stage_outcome) VALUES (:user, :conversation, :message, 1, 'tool', 'skipped')",
        ):
            await db.execute(text(statement), ids)
        await db.commit()


async def _routing_decision_counts(
    factory: Callable[[], AsyncSession], user_id: UUID
) -> list[int | None]:
    async with factory() as db:
        return [
            await db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"), {"id": user_id}
            )
            for table in ("routing_decisions", "routing_decision_accounts")
        ]


async def test_account_deletion_removes_routing_decisions(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _create_active_user(users, sub="delete-me-decisions")
    await _routing_decision(db_session_factory, leaving.id)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(await _create_session(sessions, leaving)))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    assert await _routing_decision_counts(db_session_factory, leaving.id) == [0, 0]


async def test_deleting_one_user_leaves_another_users_rows_intact(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    victim = await _create_active_user(users, sub="delete-me-tenancy-victim")
    other = await _create_active_user(users, sub="delete-me-tenancy-other")
    victim_session_id = await _create_session(sessions, victim)
    other_session_id = await _create_session(sessions, other)
    for user in (victim, other):
        await _routing_decision(db_session_factory, user.id)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(victim_session_id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    assert await users.get(other.id) is not None
    assert await sessions.get(other_session_id) is not None
    assert await _routing_decision_counts(db_session_factory, victim.id) == [0, 0]
    assert await _routing_decision_counts(db_session_factory, other.id) == [1, 1]


async def test_account_deletion_empties_the_gym_tables(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Entries, sets, bands and machines go with the account (G7, ADR-0032 invariant 2), also an
    entry linked to the athlete's own custom exercise, whose key has no ON DELETE action (#376's
    plan gate); another athlete's gym rows stay."""
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _athlete(db_session_factory, "delete-me-gym")
    staying = await _athlete(db_session_factory, "delete-me-gym-other")
    lifts = _gym({"name": "Squat", "sets": 3, "reps": 5})
    gone = await leaving.confirmed(await leaving.draft("squat 3x5", _START, lifts, sport_id="gym"))
    await staying.confirmed(await staying.draft("squat 3x5", _START, lifts, sport_id="gym"))
    custom = uuid4()
    async with db_session_factory() as db:
        await db.execute(_INSERT_CUSTOM_EXERCISE, {"id": custom, "user_id": leaving.user_id})
        await db.execute(
            text("UPDATE gym_exercise_entries SET exercise_id = :custom WHERE session_id = :id"),
            {"custom": custom, "id": gone.session_id},
        )
        await db.execute(
            text("INSERT INTO athlete_bands (id, user_id, label) VALUES (:id, :user_id, 'red')"),
            {"id": uuid4(), "user_id": leaving.user_id},
        )
        # The athlete's machine, linked from their entry, goes too (PRD 0014 B49, #676).
        machine = uuid4()
        await db.execute(
            text(
                "INSERT INTO athlete_machines (id, user_id, label, kind)"
                " VALUES (:id, :user_id, 'Leg press', 'leg press')"
            ),
            {"id": machine, "user_id": leaving.user_id},
        )
        await db.execute(
            text(
                "UPDATE gym_exercise_entries SET athlete_machine_id = :machine"
                " WHERE session_id = :id"
            ),
            {"machine": machine, "id": gone.session_id},
        )
        await db.commit()
    web_session = await sessions.create(
        NewSession(user_id=leaving.user_id, expires_at=FROZEN_NOW + timedelta(days=1))
    )
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(web_session.id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    assert await _gym_counts(db_session_factory, leaving.user_id) == [0, 0, 0, 0]
    assert await _gym_counts(db_session_factory, staying.user_id) == [1, 3, 0, 0]


async def _gym_counts(factory: Callable[[], AsyncSession], user_id: UUID) -> list[int]:
    async with factory() as db:
        return [
            await db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"), {"id": user_id}
            )
            or 0
            for table in _GYM_TABLES
        ]


async def test_account_deletion_removes_the_admin_tokens(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A staging token goes with its admin's account (G7, ADR-0036); another admin's stays."""
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _create_active_user(users, sub="delete-me-token")
    staying = await _create_active_user(users, sub="delete-me-token-other")
    async with db_session_factory() as db:
        for user in (leaving, staying):
            await db.execute(
                _INSERT_ADMIN_TOKEN,
                {"id": uuid4(), "user_id": user.id, "hash": uuid4().hex * 2, "at": FROZEN_NOW},
            )
        await db.commit()
    web_session_id = await _create_session(sessions, leaving)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(web_session_id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    async with db_session_factory() as db:
        counts = [
            await db.scalar(
                text("SELECT count(*) FROM admin_tokens WHERE user_id = :id"), {"id": user.id}
            )
            for user in (leaving, staying)
        ]
    assert counts == [0, 1]


_INSERT_ADMIN_TOKEN = text(
    "INSERT INTO admin_tokens (id, user_id, token_hash, display_prefix, created_at, expires_at)"
    " VALUES (:id, :user_id, :hash, 'akt_', :at, :at + interval '30 days')"
)
_INSERT_ADMIN_API_READ = text(
    "INSERT INTO admin_api_reads"
    " (id, token_id, user_id, route, parameters, row_count, outcome, created_at)"
    " VALUES (:id, :token_id, :user_id, '/api/admin/knowledge/sources', '{}'::jsonb, 1, 'ok', :at)"
)


async def test_account_deletion_removes_admin_api_reads(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Admin API read audit rows go with their owner's account (G7, ADR-0038, #801); another
    admin's rows stay."""
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _create_active_user(users, sub="delete-me-api-reads")
    staying = await _create_active_user(users, sub="delete-me-api-reads-other")
    async with db_session_factory() as db:
        for user in (leaving, staying):
            token_id = uuid4()
            await db.execute(
                _INSERT_ADMIN_TOKEN,
                {"id": token_id, "user_id": user.id, "hash": uuid4().hex * 2, "at": FROZEN_NOW},
            )
            await db.execute(
                _INSERT_ADMIN_API_READ,
                {"id": uuid4(), "token_id": token_id, "user_id": user.id, "at": FROZEN_NOW},
            )
        await db.commit()
    web_session_id = await _create_session(sessions, leaving)
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(web_session_id))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    async with db_session_factory() as db:
        counts = [
            await db.scalar(
                text("SELECT count(*) FROM admin_api_reads WHERE user_id = :id"), {"id": user.id}
            )
            for user in (leaving, staying)
        ]
    assert counts == [0, 1]


async def test_account_deletion_removes_the_athletes_gyms(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Climbing gyms go with their athlete's account (G7, ADR-0027, #967); another's stay."""
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _create_active_user(users, sub="delete-me-venues")
    staying = await _create_active_user(users, sub="delete-me-venues-other")
    async with db_session_factory() as db:
        for user in (leaving, staying):
            await db.execute(
                text(
                    "INSERT INTO athlete_venues (id, user_id, name, disciplines, created_at,"
                    " updated_at) VALUES (:id, :user_id, 'Murall', '{boulder}', :at, :at)"
                ),
                {"id": uuid4(), "user_id": user.id, "at": FROZEN_NOW},
            )
        await db.commit()
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(await _create_session(sessions, leaving)))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    async with db_session_factory() as db:
        counts = [
            await db.scalar(
                text("SELECT count(*) FROM athlete_venues WHERE user_id = :id"), {"id": user.id}
            )
            for user in (leaving, staying)
        ]
    assert counts == [0, 1]


_PLAN_COLUMNS = (
    "INSERT INTO training_plans (id, user_id, sport_id, status, version, parent_plan_id, title,"
    " goal_text, weeks_count, start_date, assumptions_json, why_summary, evidence_notes,"
    " created_at, updated_at)"
)
_INSERT_PLAN = (
    f"{_PLAN_COLUMNS} VALUES (:old, :user_id, 'gym', 'archived', 1, NULL, 'Start', 'Stronger', 8,"
    " '2026-12-28', '[]', 'Why', '', now(), now())",
    f"{_PLAN_COLUMNS} VALUES (:plan, :user_id, 'gym', 'active', 2, :old, 'Start', 'Stronger', 8,"
    " '2026-12-28', '[]', 'Why', '', now(), now())",
    "INSERT INTO plan_phases (id, user_id, plan_id, position, name, start_week, end_week,"
    " focus_summary) VALUES (:phase, :user_id, :plan, 1, 'Learn', 1, 8, 'Technique')",
    "INSERT INTO plan_sessions (id, user_id, plan_id, phase_id, week_number, scheduled_date,"
    " sport_id, title, duration_min, effort_label, why_line, workout_json, citations_json, status)"
    " VALUES (:session, :user_id, :plan, :phase, 1, '2026-12-28', 'gym', 'Full body', 45, 'Easy',"
    " 'Why', '{}', '[]', 'planned')",
    "INSERT INTO plan_drafts (id, user_id, sport_id, kind, base_plan_id, base_plan_version,"
    " payload_json, diff_summary_json, status, created_at) VALUES (:draft, :user_id, 'gym',"
    " 'adjust', :plan, 2, '{}', '[]', 'pending', now())",
    "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, payload,"
    " payload_version, plan_session_id, created_at, updated_at) VALUES (:log, :user_id, 'gym',"
    " '2026-12-28', 'UTC', '{}', 1, :session, now(), now())",
)
_PLAN_TABLES = ("training_plans", "plan_phases", "plan_sessions", "plan_drafts")


async def _plan_counts(factory: Callable[[], AsyncSession], user_id: UUID) -> list[int]:
    async with factory() as db:
        return [
            await db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"), {"id": user_id}
            )
            or 0
            for table in _PLAN_TABLES
        ]


async def test_account_deletion_empties_the_plan_tables(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A plan, its history and a pending draft go with their athlete (G7, ADR-0043, #1077), a
    log linked to a planned session included; another athlete's stay."""
    users = SqlAlchemyUsersRepository(db_session_factory)
    sessions = SqlAlchemySessionsRepository(db_session_factory)
    leaving = await _create_active_user(users, sub="delete-me-plans")
    staying = await _create_active_user(users, sub="delete-me-plans-other")
    async with db_session_factory() as db:
        for user in (leaving, staying):
            ids = {
                "user_id": user.id,
                "old": uuid4(),
                "plan": uuid4(),
                "phase": uuid4(),
                "session": uuid4(),
                "draft": uuid4(),
                "log": uuid4(),
            }
            for statement in _INSERT_PLAN:
                await db.execute(text(statement), ids)
        await db.commit()
    assert await _plan_counts(db_session_factory, leaving.id) == [2, 1, 1, 1]
    client = _client(users=users, sessions=sessions)
    client.cookies.set(SESSION_COOKIE_NAME, str(await _create_session(sessions, leaving)))
    token = _csrf_token(client)

    response = client.post(
        "/settings/delete-account", headers={CSRF_HEADER_NAME: token, "HX-Request": "true"}
    )

    assert response.status_code == 200
    assert await _plan_counts(db_session_factory, leaving.id) == [0, 0, 0, 0]
    assert await _plan_counts(db_session_factory, staying.id) == [2, 1, 1, 1]
