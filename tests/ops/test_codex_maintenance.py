"""Codex-only lightweight delivery must fail closed on mixed scope."""

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.codex_maintenance import eligible, main

SKILL = ".agents/skills/design-screen/SKILL.md"


@pytest.mark.parametrize("path", [SKILL, ".agents/rules/web.md", "tests/ops/test_agent_harness.py"])
def test_allowed(path: str) -> None:
    assert eligible(path)


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        ".codex/hooks.json",
        ".codex/config.toml",
        ".claude/rules/web.md",
        ".agents/skills/apply-ticket/SKILL.md",
        ".agents/skills/../other/SKILL.md",
        ".agents/skills/design-screen/references/../../secret.md",
        "scripts/codex_maintenance.py",
        "product.py",
        "docs/adr/README.md",
        "tests/ops/test_codex_guard.py",
        ".agents/skills/design-screen/SKILL.md\nother",
        ".codex/agents/plan-critic.toml",
    ],
)
def test_exclusions(path: str) -> None:
    assert not eligible(path)


def test_git_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], check=True)

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    git("config", "commit.gpgsign", "false")
    source = Path("product.py")
    source.write_text("original")
    git("add", ".")
    git("commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert main([]) == 1
    assert main(["--plan", SKILL]) == 0
    assert main(["--plan", SKILL, "product.py"]) == 1
    skill = Path(SKILL)
    skill.parent.mkdir(parents=True)
    skill.symlink_to("missing")
    assert main([]) == 1
    skill.unlink()
    with monkeypatch.context() as nested:
        nested.chdir(skill.parent)
        assert main(["--plan", SKILL]) == 1
    skill.write_text("text")
    assert main([]) == 0
    stray = Path("bad\nname")
    stray.touch()
    assert main([]) == 1
    stray.unlink()
    git("add", ".")
    assert main([]) == 0
    git("commit", "-qm", "skill")
    assert main([]) == 0
    command = Path(__file__).resolve().parents[2] / "scripts/codex_maintenance.py"
    with monkeypatch.context() as cli:
        cli.setattr(sys, "argv", [str(command)])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(command), run_name="__main__")
        assert result.value.code == 0
    source.write_text("dirty")
    assert main([]) == 1
    git("add", ".")
    source.write_text("original")
    assert main([]) == 1
    git("add", ".")
    skill.unlink()
    skill.symlink_to(source.absolute())
    assert main([]) == 1
    skill.unlink()
    git("mv", "product.py", SKILL)
    git("commit", "-qm", "rename")
    assert main([]) == 1
    assert main(["--base", "missing"]) == 1
