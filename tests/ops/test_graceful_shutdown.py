"""Opt-in local Docker smoke for #820. Run both cases as described in README."""

import asyncio
import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx2
import pytest
import yaml
from fastapi import FastAPI
from pydantic_ai import models

from ai_trainer import main
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.ports.conversation import ReplyContext, Routing
from ai_trainer.domain.conversation import Intent
from tests.chat_support import ScriptedConversation, ScriptedFastRouter, ScriptedSafetyScreen

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    os.environ.get("SHUTDOWN_SMOKE") != "1", reason="opt-in local container smoke"
)


class _SlowRouter(ScriptedConversation):
    async def route(self, context: ReplyContext) -> Routing:
        # The host only stops the container after seeing this request enter the model port.
        print("shutdown-smoke: routing", flush=True)
        if os.environ["SHUTDOWN_CASE"] == "unending":
            await asyncio.Event().wait()
        return await super().route(context)


def smoke_app() -> FastAPI:
    """The production composition root with deterministic conversation and decision ports."""
    models.ALLOW_MODEL_REQUESTS = False
    conversation = _SlowRouter(
        intents=[[Intent(kind="log_session", sport="climbing")]], route_delay=18
    )
    with (
        patch.object(main, "build_llm_conversation", return_value=conversation),
        patch.object(main, "JevFastRouter", return_value=ScriptedFastRouter()),
        patch.object(main, "JevSafetyScreen", return_value=ScriptedSafetyScreen()),
    ):
        return main.app_factory()


type Compose = Callable[..., str]


@pytest.fixture
def stack(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Compose]:
    # Pin every command to a local socket even if the user's CLI normally talks to another host.
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True
    ).strip()
    assert endpoint.startswith("unix://"), "select a local Docker context"
    docker = ["docker", "--host", endpoint]
    image = subprocess.check_output([*docker, "build", "-q", str(ROOT)], text=True).strip()
    cmd = json.loads(subprocess.check_output([*docker, "image", "inspect", image]))[0]["Config"][
        "Cmd"
    ]
    cmd[cmd.index("ai_trainer.main:app_factory")] = "tests.ops.test_graceful_shutdown:smoke_app"
    services = yaml.safe_load((ROOT / "compose.prod.yaml").read_text())["services"]
    db = services["db"]
    app = {
        "image": image,
        "command": cmd,
        "ports": ["127.0.0.1::8000"],
        "volumes": [
            f"{ROOT}/tests:/app/tests:ro",
            f"{ROOT}/scripts/dev_session.py:/app/seed.py:ro",
        ],
        "environment": {
            "PYTHONPATH": "/app",
            "PUBLIC_BASE_URL": "http://127.0.0.1",
            "DATABASE_URL": "postgresql+psycopg://smoke:smoke@db/smoke",
            "SESSION_COOKIE_SECURE": "false",
            "GOOGLE_CLIENT_ID": "smoke",
            "GOOGLE_CLIENT_SECRET": "smoke",
            "CSRF_SECRET_KEY": "smoke",
            "SESSION_SECRET_KEY": "smoke",
            "OPENROUTER_API_KEY": "unused",
            "ROUTER_MODEL": "test/router",
            "CHITCHAT_MODEL": "test/chitchat",
            "EXTRACT_MODEL": "test/extract",
            "EVAL_JUDGE_MODEL": "test/model",
            "EXERCISE_SEARCH_ENABLED": "false",
            "SHUTDOWN_CASE": request.param,
        },
    }
    if "stop_grace_period" in services["app"]:
        app["stop_grace_period"] = services["app"]["stop_grace_period"]
    database = {
        "image": db["image"],
        "environment": {"POSTGRES_USER": "smoke", "POSTGRES_PASSWORD": "smoke"},
        "shm_size": db["shm_size"],
        "healthcheck": {
            "test": ["CMD", "pg_isready", "-U", "smoke", "-h", "127.0.0.1"],
            "interval": "1s",
            "retries": 60,
        },
    }
    config = tmp_path / "compose.yaml"
    config.write_text(yaml.safe_dump({"services": {"app": app, "db": database}}))
    name = f"shutdown-smoke-{uuid4().hex}"

    def compose(*args: str) -> str:
        return subprocess.check_output(
            [*docker, "compose", "-p", name, "-f", str(config), *args], text=True, timeout=180
        ).strip()

    try:
        compose("up", "-d", "--wait", "db")
        compose("run", "--rm", "app", "alembic", "upgrade", "head")
        compose("up", "-d", "--wait", "app")
        yield compose
    except subprocess.CalledProcessError:
        print(compose("logs", "--no-color"))
        raise
    finally:
        compose("down", "-v")


def _origin(stack: Compose) -> str:
    return "http://" + stack("port", "app", "8000")


def _stop_during_reply(stack: Compose) -> tuple[dict[str, str], str]:
    cookie = json.loads(stack("exec", "-T", "app", "python", "seed.py"))
    cookies = {cookie["name"]: cookie["value"]}
    headers = {
        "HX-Request": "true",
        "X-CSRF-Token": generate_csrf_token(UUID(cookie["value"]), b"smoke"),
    }
    with httpx2.Client(base_url=_origin(stack), cookies=cookies, headers=headers) as client:
        sent = client.post("/messages", data={"message": "I climbed three 6A boulders"})
        sent.raise_for_status()
        [reply] = re.findall(r'hx-sse:connect="(/messages/[0-9a-f-]+/reply)"', sent.text)
        with client.stream("GET", reply) as stream:
            stream.raise_for_status()
            deadline = time.monotonic() + 10
            while "shutdown-smoke: routing" not in stack("logs", "app"):
                assert time.monotonic() < deadline, "reply did not reach the model port"
                time.sleep(0.1)
            started = time.monotonic()
            stack("stop", "app")
            elapsed = time.monotonic() - started
    logs = stack("logs", "app")
    state = json.loads(stack("ps", "--all", "--format", "json", "app"))
    print(logs)
    print(f"Stopped in {elapsed:.1f}s, exit={state['ExitCode']}")
    assert state["ExitCode"] in (0, 143), logs
    assert "Application shutdown complete" in logs
    return cookies, logs


@pytest.mark.parametrize("stack", ["finite"], indirect=True)
def test_in_flight_chat_reply_survives_container_stop(stack: Compose) -> None:
    cookies, logs = _stop_during_reply(stack)
    assert "timeout graceful shutdown exceeded" not in logs
    stack("up", "-d", "--wait", "app")
    with httpx2.Client(base_url=_origin(stack), cookies=cookies) as client:
        page = client.get("/", follow_redirects=True)
        page.raise_for_status()
        assert 'aria-label="Draft session"' in page.text
        assert "3 \u00d7 6A" in page.text


@pytest.mark.parametrize("stack", ["unending"], indirect=True)
def test_unending_stream_is_cancelled_before_container_kill(stack: Compose) -> None:
    _, logs = _stop_during_reply(stack)
    assert "timeout graceful shutdown exceeded" in logs
