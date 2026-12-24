"""No test module migrates or creates a database outside the server-wide lock (#924).

The samples are kept in a dict, not passed to calls here, so the guard does not read them as
this module's own operations."""

from pathlib import Path

import pytest

from tests.server_lock_guard import EXCEPTIONS, guard_problems

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE = "tests/integration/test_sample.py"
LOCKED = "tests/migrations/test_sample.py"

SAMPLES = {
    "upgrade": 'from alembic import command\ncommand.upgrade(config, "head")\n',
    "downgrade": 'from alembic import command\ncommand.downgrade(config, "base")\n',
    "create database": 'conn.execute(sql.SQL("CREATE DATABASE {}").format(name))\n',
    "imported by name": 'from alembic.command import upgrade as up\nup(config, "head")\n',
    "module path": 'import alembic.command\nalembic.command.downgrade(config, "base")\n',
    "subprocess": 'subprocess.run([python, "-m", "alembic", "-c", str(ini), "upgrade", "head"])\n',
    "shell": 'subprocess.run("alembic downgrade base", shell=True)\n',
    "f-string": 'conn.exec_driver_sql(f"create database {name}")\n',
    "module alias": 'import alembic.command as ac\nac.upgrade(config, "head")\n',
    "handed to a thread": (
        'from alembic import command\nawait asyncio.to_thread(command.upgrade, config, "head")\n'
    ),
}
HARMLESS = (
    'command.upgrade_notes()\nassert "alembic upgrade" in planned\n'
    'shutil.copy(root / "alembic.ini", tmp_path)\ntext.replace("def upgrade()", "")\n'
    'log("CREATE DATABASE")\n'
)


def _write(root: Path, path: str, source: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source)


@pytest.mark.parametrize("sample", list(SAMPLES))
def test_the_guard_reports_an_unlocked_sample(tmp_path: Path, sample: str) -> None:
    _write(tmp_path, SAMPLE, SAMPLES[sample])

    problems = guard_problems(tmp_path, {})

    assert len(problems) == 1, problems
    assert problems[0].startswith(f"{SAMPLE}:")


def test_the_guard_passes_locked_excepted_and_harmless_modules(tmp_path: Path) -> None:
    _write(tmp_path, LOCKED, SAMPLES["upgrade"])
    _write(tmp_path, SAMPLE, SAMPLES["upgrade"])
    _write(tmp_path, "tests/unit/test_harmless.py", HARMLESS)

    assert guard_problems(tmp_path, {SAMPLE: "its own server"}) == []


@pytest.mark.parametrize("path", [SAMPLE, LOCKED, "tests/integration/test_gone.py"])
def test_the_guard_reports_a_stale_exception(tmp_path: Path, path: str) -> None:
    _write(tmp_path, SAMPLE, HARMLESS)
    _write(tmp_path, LOCKED, SAMPLES["upgrade"])

    problems = guard_problems(tmp_path, {path: "why"})

    assert len(problems) == 1, problems
    assert problems[0].startswith(f"{path}:")


def test_the_current_suite_has_no_unlocked_module() -> None:
    assert guard_problems(REPO_ROOT, EXCEPTIONS) == []
