"""Unit tests for admin API read audit domain, recorder, retention boundary, and settings (#801)."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.retention import purge_expired_admin_api_reads
from ai_trainer.domain.admin_api_reads import (
    ADMIN_API_READ_RETENTION_DAYS,
    AdminApiRead,
    AdminApiReadOutcome,
    NewAdminApiRead,
)
from ai_trainer.settings import Settings
from ai_trainer.web.api.auth import (
    extract_read_parameters,
    read_route_path,
    sanitize_int_range,
    sanitize_uuid,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _Clock:
    def __init__(self, at: datetime = NOW) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at


class _MemoryAdminApiReadsRepository:
    def __init__(self, *, fail_on_record: Exception | None = None) -> None:
        self.rows: list[AdminApiRead] = []
        self._fail_on_record = fail_on_record

    async def record(self, read: NewAdminApiRead) -> None:
        if self._fail_on_record is not None:
            raise self._fail_on_record
        self.rows.append(
            AdminApiRead(
                id=read.id,
                token_id=read.token_id,
                user_id=read.user_id,
                route=read.route,
                parameters=dict(read.parameters),
                row_count=read.row_count,
                outcome=read.outcome,
                created_at=read.created_at,
            )
        )

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminApiRead]:
        return [row for row in self.rows if row.user_id == user_id]

    async def list_recent_for_user(
        self, user_id: UUID, *, limit_per_token: int
    ) -> Sequence[AdminApiRead]:
        return [] if limit_per_token <= 0 else await self.list_for_user(user_id)

    async def purge_before(self, cutoff: datetime) -> int:
        kept = [row for row in self.rows if row.created_at >= cutoff]
        removed = len(self.rows) - len(kept)
        self.rows = kept
        return removed


def test_domain_constants_and_valid_read_models() -> None:
    assert ADMIN_API_READ_RETENTION_DAYS == 90
    assert AdminApiReadOutcome.OK.value == "ok"
    assert AdminApiReadOutcome.REFUSED.value == "refused"

    read = NewAdminApiRead(
        id=uuid4(),
        token_id=uuid4(),
        user_id=uuid4(),
        route="  /api/admin/knowledge/sources  ",
        parameters={"limit": "20", "tag": ["a", "b"]},
        row_count=0,
        outcome=AdminApiReadOutcome.OK,
        created_at=NOW,
    )
    assert read.route == "/api/admin/knowledge/sources"
    assert read.row_count == 0

    refused = AdminApiRead(
        id=read.id,
        token_id=read.token_id,
        user_id=read.user_id,
        route="/api/admin/knowledge/sources",
        parameters={},
        row_count=None,
        outcome=AdminApiReadOutcome.REFUSED,
        created_at=NOW,
    )
    assert refused.row_count is None
    with pytest.raises(ValidationError):
        refused.route = "/other"  # type: ignore[misc]


@pytest.mark.parametrize("bad_route", ["", "   ", "\t\n"], ids=["empty", "spaces", "whitespace"])
def test_blank_route_is_rejected(bad_route: str) -> None:
    with pytest.raises(ValidationError):
        NewAdminApiRead(
            id=uuid4(),
            token_id=uuid4(),
            user_id=uuid4(),
            route=bad_route,
            parameters={},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW,
        )


def test_negative_row_count_is_rejected() -> None:
    with pytest.raises(ValidationError):
        NewAdminApiRead(
            id=uuid4(),
            token_id=uuid4(),
            user_id=uuid4(),
            route="/api/admin/knowledge/sources",
            parameters={},
            row_count=-1,
            outcome=AdminApiReadOutcome.OK,
            created_at=NOW,
        )


async def test_recorder_writes_row_with_clock_timestamp() -> None:
    repo = _MemoryAdminApiReadsRepository()
    clock = _Clock(NOW)
    recorder = AdminApiReadRecorder(reads=repo, clock=clock)
    token_id = uuid4()
    user_id = uuid4()

    await recorder.record(
        token_id=token_id,
        user_id=user_id,
        route="/api/admin/knowledge/sources",
        parameters={"limit": "10"},
        row_count=3,
        outcome=AdminApiReadOutcome.OK,
    )

    assert len(repo.rows) == 1
    row = repo.rows[0]
    assert row.token_id == token_id
    assert row.user_id == user_id
    assert row.route == "/api/admin/knowledge/sources"
    assert row.parameters == {"limit": "10"}
    assert row.row_count == 3
    assert row.outcome is AdminApiReadOutcome.OK
    assert row.created_at == NOW


async def test_recorder_propagates_storage_failure_fail_closed() -> None:
    repo = _MemoryAdminApiReadsRepository(fail_on_record=RuntimeError("db down"))
    recorder = AdminApiReadRecorder(reads=repo, clock=_Clock(NOW))

    with pytest.raises(RuntimeError, match="db down"):
        await recorder.record(
            token_id=uuid4(),
            user_id=uuid4(),
            route="/api/admin/knowledge/sources",
            parameters={},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
        )


async def test_purge_expired_admin_api_reads_boundary() -> None:
    repo = _MemoryAdminApiReadsRepository()
    clock = _Clock(NOW)
    user_id = uuid4()
    token_id = uuid4()

    old_91 = NewAdminApiRead(
        id=uuid4(),
        token_id=token_id,
        user_id=user_id,
        route="/api/admin/knowledge/sources",
        parameters={},
        row_count=1,
        outcome=AdminApiReadOutcome.OK,
        created_at=NOW - timedelta(days=91),
    )
    exact_90 = NewAdminApiRead(
        id=uuid4(),
        token_id=token_id,
        user_id=user_id,
        route="/api/admin/knowledge/sources",
        parameters={},
        row_count=2,
        outcome=AdminApiReadOutcome.OK,
        created_at=NOW - timedelta(days=90),
    )
    fresh_89 = NewAdminApiRead(
        id=uuid4(),
        token_id=token_id,
        user_id=user_id,
        route="/api/admin/knowledge/sources",
        parameters={},
        row_count=3,
        outcome=AdminApiReadOutcome.OK,
        created_at=NOW - timedelta(days=89),
    )
    for item in (old_91, exact_90, fresh_89):
        await repo.record(item)

    removed = await purge_expired_admin_api_reads(
        clock=clock,
        reads=repo,
        retention_days=ADMIN_API_READ_RETENTION_DAYS,
    )

    assert removed == 1
    assert [row.id for row in repo.rows] == [exact_90.id, fresh_89.id]


def test_settings_admin_api_read_retention_days_default_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings.model_fields["admin_api_read_retention_days"].default == 90
    monkeypatch.setenv("ADMIN_API_READ_RETENTION_DAYS", "0")
    with pytest.raises(ValidationError):
        Settings()


def _make_request(
    *,
    path: str = "/api/admin/knowledge/sources",
    query_string: bytes = b"",
    path_params: dict[str, object] | None = None,
    route_path: str | None = "/api/admin/knowledge/sources",
) -> Request:
    scope: dict[str, object] = {
        "type": "http",
        "method": "GET",
        "path": path,
        "query_string": query_string,
        "headers": [(b"authorization", b"Bearer atk_secret")],
        "path_params": path_params or {},
    }
    if route_path is not None:
        scope["route"] = SimpleNamespace(path=route_path)
    return Request(scope)


def test_read_route_path_prefers_route_template_and_falls_back_to_url_path() -> None:
    with_template = _make_request(
        path="/api/admin/items/123",
        route_path="/api/admin/items/{item_id}",
    )
    without_route = _make_request(path="/api/admin/fallback", route_path=None)
    blank_route = _make_request(path="/api/admin/fallback", route_path="   ")

    assert read_route_path(with_template) == "/api/admin/items/{item_id}"
    assert read_route_path(without_route) == "/api/admin/fallback"
    assert read_route_path(blank_route) == "/api/admin/fallback"


def test_extract_read_parameters_sanitizes_and_prevents_path_query_collision() -> None:
    valid_uuid = str(uuid4())
    request = _make_request(
        path="/api/admin/items/42",
        query_string=(
            f"item_id=99&after={valid_uuid}&limit=10&limit=not-an-int&limit=25"
            "&email=secret@example.com&api_key=k"
        ).encode(),
        path_params={"item_id": 42, "hidden": "nope", "bad_path": "not-an-int"},
    )

    extracted = extract_read_parameters(
        request,
        allowed_query_params={
            "after": sanitize_uuid,
            "limit": sanitize_int_range(minimum=1, maximum=500),
            "item_id": sanitize_int_range(minimum=1, maximum=500),
        },
        allowed_path_params={
            "item_id": sanitize_int_range(minimum=1, maximum=500),
            "bad_path": sanitize_int_range(minimum=1, maximum=500),
        },
    )

    assert extracted == {"item_id": "42", "after": valid_uuid, "limit": "25"}
    assert extract_read_parameters(request) == {}

    trailing_invalid = _make_request(
        path="/api/admin/knowledge/sources",
        query_string=b"limit=10&limit=999",
    )
    assert (
        extract_read_parameters(
            trailing_invalid,
            allowed_query_params={"limit": sanitize_int_range(minimum=1, maximum=500)},
        )
        == {}
    )


def test_sanitizers_drop_invalid_and_out_of_range_values() -> None:
    int_sanitizer = sanitize_int_range(minimum=1, maximum=500)
    assert sanitize_uuid("athlete@example.com") is None
    assert int_sanitizer("my-secret") is None
    assert int_sanitizer("0") is None
    assert int_sanitizer("501") is None
    assert int_sanitizer("500") == "500"
