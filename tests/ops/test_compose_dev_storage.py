"""The local S3 service `make start` runs, so development needs no R2 account (ADR-0033, #420)."""

import os
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).parents[2]


def _env_example() -> dict[str, str]:
    lines = (ROOT / ".env.example").read_text().splitlines()
    pairs = [line.split("=", 1) for line in lines if line and not line.startswith("#")]
    return {key: value for key, value in pairs}


def _compose() -> dict[str, Any]:
    compose: dict[str, Any] = yaml.safe_load((ROOT / "compose.dev.yaml").read_text())
    return compose


def _storage_command() -> str:
    return " ".join(_compose()["services"]["storage"]["entrypoint"])


def test_local_storage_matches_env_example() -> None:
    env = _env_example()
    app = _compose()["services"]["app"]["environment"]
    command = _storage_command()

    assert env["OBJECT_STORAGE_ENDPOINT"] == "http://localhost:7070"
    assert app["OBJECT_STORAGE_ENDPOINT"] == "http://storage:7070"
    for key in (
        "OBJECT_STORAGE_REGION",
        "OBJECT_STORAGE_ACCESS_KEY_ID",
        "OBJECT_STORAGE_SECRET_ACCESS_KEY",
        "OBJECT_STORAGE_UPLOADS_BUCKET",
        "OBJECT_STORAGE_MEDIA_BUCKET",
    ):
        assert app[key] == env[key], key
    assert f"--access {env['OBJECT_STORAGE_ACCESS_KEY_ID']}" in command
    assert f"--secret {env['OBJECT_STORAGE_SECRET_ACCESS_KEY']}" in command
    assert f"--region {env['OBJECT_STORAGE_REGION']}" in command
    assert f"/data/{env['OBJECT_STORAGE_UPLOADS_BUCKET']}" in command
    assert f"/data/{env['OBJECT_STORAGE_MEDIA_BUCKET']}" in command


def test_local_storage_is_pinned_and_published_only_on_this_machine() -> None:
    storage = _compose()["services"]["storage"]

    assert "@sha256:" in storage["image"]
    assert storage["ports"] == ["127.0.0.1:7070:7070"]


def test_make_down_also_stops_the_dev_only_storage_service() -> None:
    makefile = (ROOT / "Makefile").read_text()

    assert "\tdocker compose down --remove-orphans\n" in makefile


def test_the_app_waits_for_local_storage_only_in_the_dev_overlay() -> None:
    assert "storage" in _compose()["services"]["app"]["depends_on"]
    base = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert "storage" not in base["services"]
    prod = yaml.safe_load((ROOT / "compose.prod.yaml").read_text())
    assert "storage" not in prod["services"]


def _init_command() -> str:
    return " ".join(_compose()["services"]["storage-init"]["entrypoint"])


def test_only_the_media_bucket_is_public() -> None:
    env = _env_example()
    init = _init_command()

    assert "put-bucket-acl" in init
    assert f"--bucket {env['OBJECT_STORAGE_MEDIA_BUCKET']} --acl public-read" in init
    assert init.count("--acl") == 1
    assert env["OBJECT_STORAGE_UPLOADS_BUCKET"] not in init
    assert "public-read-write" not in init


def test_the_media_public_url_is_the_loopback_path_style_url_in_env_example_and_compose() -> None:
    env = _env_example()
    services = _compose()["services"]

    assert env["MEDIA_PUBLIC_BASE_URL"] == (
        f"{env['OBJECT_STORAGE_ENDPOINT']}/{env['OBJECT_STORAGE_MEDIA_BUCKET']}"
    )
    for name in ("app", "ingest"):
        assert (
            services[name]["environment"]["MEDIA_PUBLIC_BASE_URL"] == (env["MEDIA_PUBLIC_BASE_URL"])
        ), name


def test_the_init_step_is_pinned_and_the_app_waits_for_it() -> None:
    services = _compose()["services"]
    init = services["storage-init"]

    assert "@sha256:" in init["image"]
    assert init["depends_on"]["storage"]["condition"] == "service_started"
    assert services["app"]["depends_on"]["storage-init"]["condition"] == (
        "service_completed_successfully"
    )


def test_review_marker_labels_only_the_dev_review_services() -> None:
    overlay = _compose()["services"]
    expected = {"app", "ingest", "migrate", "storage", "storage-init"}
    marker = "ai-trainer.codex-review"
    assert {
        name
        for name, service in overlay.items()
        if service.get("labels", {}).get(marker) == "${AI_TRAINER_REVIEW_ID:-}"
    } == expected
    assert "db" not in overlay
    assert marker not in (ROOT / "compose.yaml").read_text()


def test_review_does_not_replace_a_competing_stack_during_build(tmp_path: Path) -> None:
    # Exercise the actual make recipe. The fake Docker sees an unmarked app
    # immediately after the build and records any attempted startup mutation.
    docker = tmp_path / "docker"
    calls = tmp_path / "calls"
    docker.write_text(f"""#!/bin/sh
echo "$*" >> "$CALLS"
if [ "$1" = ps ]; then
    echo '["{"a" * 64}","ai-trainer-app-1","running","ai-trainer","app","False","","/elsewhere"]'
fi
""")
    docker.chmod(0o755)
    result = subprocess.run(
        ["make", "start"],
        cwd=ROOT,
        capture_output=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "COMPOSE_PROJECT_NAME": "ai-trainer",
            "AI_TRAINER_REVIEW_ID": "a" * 32,
        },
    )
    commands = calls.read_text().splitlines()
    assert commands[0].endswith(" build")
    assert result.returncode != 0
    assert len(commands) == 2
    assert commands[1].startswith("ps ")


def test_review_recipe_cannot_recreate_services_or_implicitly_start_watch() -> None:
    env = os.environ.copy()
    env.pop("AI_TRAINER_REVIEW_ID", None)
    ordinary = subprocess.check_output(["make", "-n", "start"], cwd=ROOT, env=env, text=True)
    assert " run --rm migrate" in ordinary
    assert ordinary.rstrip().endswith(" watch")
    env["AI_TRAINER_REVIEW_ID"] = "b" * 32
    recipe = subprocess.check_output(["make", "-n", "start"], cwd=ROOT, env=env, text=True)
    assert " run --rm migrate" not in recipe
    assert "docker compose" in recipe
    steps = [
        " build",
        'check_start("empty")',
        " up --no-recreate --no-build --no-start",
        'check_start("created")',
        " up --no-recreate --no-build --detach",
        'check_start("running")',
        " watch --no-up",
    ]
    assert [recipe.index(step) for step in steps] == sorted(recipe.index(step) for step in steps)
