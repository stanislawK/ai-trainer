"""`tests/conftest.py` pins the settings a developer's `.env` or shell may override (#924).

The import runs in a process of its own, so this run's environment is left alone."""

import os
import subprocess
import sys
from pathlib import Path

from ai_trainer.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERRIDES = {
    "DECISION_MODEL": "typesafe/jev-9.99",
    "ANSWER_MODEL": "test/overridden-answer-model",
}
_PRINT_THE_MODELS = """
import tests.conftest
from ai_trainer.settings import Settings

settings = Settings()
print(settings.decision_model, settings.answer_model)
"""


def test_the_model_settings_ignore_env_file_and_process_overrides(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "".join(f"{name}={value}\n" for name, value in OVERRIDES.items())
    )
    env = {
        **os.environ,
        **OVERRIDES,
        "PYTHONPATH": str(REPO_ROOT),
        "DATABASE_URL": "postgresql+psycopg://u:p@localhost:5432/db",
        "OPENROUTER_API_KEY": "test-key",
        "EVAL_JUDGE_MODEL": "test/judge-model",
    }

    run = subprocess.run(
        [sys.executable, "-c", _PRINT_THE_MODELS],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert run.returncode == 0, run.stderr
    assert run.stdout.split() == [
        Settings.model_fields["decision_model"].default,
        Settings.model_fields["answer_model"].default,
    ]
