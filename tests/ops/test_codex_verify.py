"""Codex verification evidence stays local to a ticket and exact checkout inputs."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts import codex_verify as verify


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.chdir(tmp_path)
    for args in (
        ["init", "-q"],
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
            "--allow-empty",
        ],
    ):
        subprocess.run(["git", *args], check=True)
    Path(".gitignore").write_text(".acceptance/\n.env\n")
    Path("tests/unit").mkdir(parents=True)
    Path("tests/unit/test_demo.py").write_text("def test_demo():\n    assert True\n")
    calls: list[list[str]] = []

    def execute(command: list[str], log: Path) -> int:
        calls.append(command)
        log.write_text("x" * 10000 + "\n1 passed in 1.0s\n")
        return 0

    monkeypatch.setattr(verify, "execute", execute)
    return calls


NODE = "tests/unit/test_demo.py::test_demo"
LOGS = Path(".acceptance/42/verification")


def test_reuse_only_identical_intermediate_success(checkout: list[list[str]]) -> None:
    args = ["42", "check", NODE]
    for _ in range(2):
        assert verify.main(args) == 0
    assert len(checkout) == 1
    Path("input.py").write_text("new")
    assert verify.main(args) == 0
    Path("input.py").write_text("changed")
    assert verify.main(args) == 0
    assert verify.main(["42", "check", "tests/unit"]) == 0
    assert verify.main(["43", "check", NODE]) == 0
    assert len(checkout) == 5


@pytest.mark.parametrize("stage", ["red", "green"])
def test_tdd_always_runs_and_records_test_size(
    checkout: list[list[str]], stage: str, capsys: pytest.CaptureFixture[str]
) -> None:
    for _ in range(2):
        assert verify.main(["42", stage, "AC1", NODE]) == 0
    assert len(checkout) == 2
    output = capsys.readouterr().out
    assert "1 passed" in output
    assert len(output) < 500
    assert len(list(LOGS.glob("*.log"))) == 2
    records = [json.loads(p.read_text()) for p in LOGS.glob("*.json")]
    assert len(records) == 2
    assert all(r["clean"] is False for r in records)
    assert all(r["ac"] == "AC1" and r["test_source_chars"] > 0 for r in records)


@pytest.mark.parametrize("stage", ["fresh", "final"])
def test_gates_never_reuse(checkout: list[list[str]], stage: str) -> None:
    command = ["make", "check"] if stage == "final" else ["uv", "run", "pytest", "--cov"]
    for _ in range(2):
        assert verify.main(["42", stage, *([] if stage == "final" else command)]) == 0
    assert checkout == [command, command]


def test_failure_retains_full_log_and_status(
    checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failure(command: list[str], log: Path) -> int:
        checkout.append(command)
        log.write_text("noise\n" * 3000 + "FAILED test_demo\n")
        return 7

    monkeypatch.setattr(verify, "execute", failure)
    for _ in range(2):
        assert verify.main(["42", "check", NODE]) == 7
    assert len(checkout) == 2
    assert next(LOGS.glob("*.log")).stat().st_size > 16000
    output = capsys.readouterr().out
    assert "FAILED test_demo" in output
    assert len(output) < 4000


def test_configuration_and_missing_logs_invalidate_reuse(checkout: list[list[str]]) -> None:
    args = ["42", "check", NODE]
    assert verify.main(args) == 0
    next(LOGS.glob("*.log")).unlink()
    assert verify.main(args) == 0
    Path(".env").write_text("EXAMPLE=1")
    assert verify.main(args) == 0
    assert len(checkout) == 3


def test_integration_is_always_fresh(checkout: list[list[str]]) -> None:
    for _ in range(2):
        assert verify.main(["42", "check", "tests/integration/test_demo.py"]) == 0
    assert len(checkout) == 2


@pytest.mark.parametrize(
    "arguments",
    [["final", "-n"], ["fresh"], ["red", "AC1"], ["check", "tests/../secret"]],
)
def test_reject_invalid_invocations(checkout: list[list[str]], arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        verify.main(["42", *arguments])
    assert not checkout


def test_wrong_directory(checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir("tests")
    with pytest.raises(SystemExit):
        verify.main(["42", "final"])
    assert not checkout


def test_source_measurement_handles_parametrized_methods(tmp_path: Path) -> None:
    path = tmp_path / "test_demo.py"
    assert verify.source_chars(f"{path}::missing") is None
    method = "    @cases\n    async def test_method(self):\n        pass\n"
    path.write_text("class TestDemo:\n" + method)
    assert verify.source_chars(f"{path}::missing") is None
    assert verify.source_chars(f"{path}::TestDemo::test_method[x]") == len(method)


def test_real_process_keeps_both_streams_and_exit_code(tmp_path: Path) -> None:
    log = tmp_path / "check.log"
    assert verify.execute(["sh", "-c", "echo out; echo err >&2; exit 4"], log) == 4
    assert log.read_text() == "out\nerr\n"


def test_green_seeds_only_optional_check_and_fresh_failure_invalidates_it(
    checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert verify.main(["42", "green", "AC1", NODE]) == 0
    assert verify.main(["42", "check", NODE]) == 0
    assert len(checkout) == 1

    def fail(command: list[str], log: Path) -> int:
        log.write_text("failed")
        return 1

    assert verify.main(["42", "check", "tests/unit/test_demo.py"]) == 0
    monkeypatch.setattr(verify, "execute", fail)
    assert verify.main(["42", "green", "AC1", NODE]) == 1
    assert not list(LOGS.glob("*.pass"))
    assert verify.main(["42", "check", NODE]) == 1


def test_codex_agents_route_automatic_checks() -> None:
    skills = Path(__file__).resolve().parents[2] / ".agents/skills"
    assert "scripts.codex_verify" in (skills / "README.md").read_text()
    assert "parametrize" in (skills / "run-tdd/SKILL.md").read_text()
    assert (
        "scripts.codex_verify <n> final"
        in (skills / "apply-ticket/references/codex-lifecycle.md").read_text()
    )


def test_static_batch_reuses_only_verified_success(checkout: list[list[str]]) -> None:
    for _ in range(2):
        assert verify.main(["42", "static"]) == 0
    assert [c[2] for c in checkout] == ["ruff", "ruff", "mypy"]
    next(LOGS.glob("*.json")).write_text("{}")
    assert verify.main(["42", "static"]) == 0
    assert len(checkout) == 4
    active = next(LOGS.glob("*.pass")).read_text()
    (LOGS / f"{active}.log").write_text("replaced")
    assert verify.main(["42", "static"]) == 0
    assert len(checkout) == 5
    Path("changed.py").write_text("changed")
    assert verify.main(["42", "static"]) == 0
    assert len(checkout) == 8
    with pytest.raises(SystemExit):
        verify.main(["42", "static", "--fix"])


def test_batch_stops_at_failure(checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    def failure(command: list[str], log: Path) -> int:
        checkout.append(command)
        log.write_text("failed")
        return 2

    monkeypatch.setattr(verify, "execute", failure)
    assert verify.main(["42", "static"]) == 2
    assert len(checkout) == 1


def test_uv_cache_stays_in_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UV_CACHE_DIR", "/outside")
    log = tmp_path / "output"
    for root in (tmp_path, tmp_path / ".worktrees/ticket"):
        root.mkdir(exist_ok=True, parents=True)
        monkeypatch.chdir(root)
        assert verify.execute(["sh", "-c", "echo $UV_CACHE_DIR"], log) == 0
        assert Path(log.read_text().strip()) == tmp_path / ".acceptance/uv-cache"
        log.unlink()


def test_invalid_marker_cannot_skip_a_check(checkout: list[list[str]]) -> None:
    args = ["42", "check", NODE]
    assert verify.main(args) == 0
    next(LOGS.glob("*.pass")).write_text("../outside")
    assert verify.main(args) == 0
    assert len(checkout) == 2


def test_tool_invocation_is_not_a_test_input(
    checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ["42", "check", NODE]
    for invocation in ("first", "second"):
        monkeypatch.setenv("CODEX_TOOL_CALL_ID", invocation)
        assert verify.main(args) == 0
    assert len(checkout) == 1
    monkeypatch.setenv("PYTEST_ADDOPTS", "-v")
    assert verify.main(args) == 0
    assert len(checkout) == 2


@pytest.mark.parametrize(
    ("message", "status"), [("service unavailable", 69), ("permission denied", 126)]
)
def test_no_fallback(
    checkout: list[list[str]], monkeypatch: pytest.MonkeyPatch, message: str, status: int
) -> None:
    def failure(command: list[str], log: Path) -> int:
        checkout.append(command)
        log.write_text(message)
        return status

    monkeypatch.setattr(verify, "execute", failure)
    for _ in range(2):
        assert verify.main(["42", "final"]) == status
    assert checkout == [["make", "check"]] * 2
    assert [log.read_text() for log in LOGS.glob("*.log")] == [message] * 2
    assert not list(LOGS.glob("*.pass"))


def test_codex_preflight(checkout: list[list[str]], capsys: pytest.CaptureFixture[str]) -> None:
    LOGS.parent.mkdir(parents=True)
    (LOGS.parent / "state.md").write_text("private checkpoint")
    for n in range(25):
        Path(f"change{n:02}.py").touch()
    assert verify.main(["42", "resume"]) == 0
    summary = capsys.readouterr().out
    assert "state.md sha256=" in summary
    assert "private checkpoint" not in summary
    assert "change00.py" in summary
    assert "change24.py" not in summary
    assert verify.git("rev-parse", "HEAD").decode().strip() in summary
    assert not checkout
    for _ in range(2):
        assert verify.main(["42", "preflight"]) == 0
    assert (
        checkout
        == [
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "db",
                "pg_isready",
                "-U",
                "ai_trainer",
                "-d",
                "ai_trainer",
            ]
        ]
        * 2
    )
    assert len(list(LOGS.glob("*.json"))) == 2
