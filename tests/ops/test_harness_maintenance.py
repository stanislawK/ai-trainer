"""Antigravity and Claude lightweight delivery must fail closed on mixed scope."""

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.harness_maintenance import eligible, main

AGENT_SKILL = ".agents/skills/design-screen/SKILL.md"
CLAUDE_SKILL = ".claude/skills/explain/SKILL.md"
DESIGN_CRITIC = ".agents/plugins/ai-trainer-agents/agents/design-critic.md"


@pytest.mark.parametrize(
    "path",
    [
        AGENT_SKILL,
        ".agents/skills/README.md",
        ".agents/skills/explain/references/examples.md",
        ".agents/rules/web.md",
        CLAUDE_SKILL,
        ".claude/skills/README.md",
        ".claude/skills/explain/references/examples.md",
        ".claude/rules/web.md",
        "tests/ops/test_agent_harness.py",
    ],
)
@pytest.mark.parametrize("provider", ["antigravity", "claude"])
def test_shared_allowed(provider: str, path: str) -> None:
    assert eligible(path, provider=provider)


def test_provider_specific_allowed() -> None:
    assert eligible(DESIGN_CRITIC, provider="antigravity")
    assert not eligible(DESIGN_CRITIC, provider="claude")


def test_unknown_provider_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported provider"):
        eligible(AGENT_SKILL, provider="codex")


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/RULES.md",
        ".codex/hooks.json",
        ".codex/config.toml",
        ".codex/agents/design-critic.toml",
        ".codex/agents/plan-critic.toml",
        ".agents/skills/apply-ticket/SKILL.md",
        ".agents/skills/apply-ticket/references/harness-maintenance.md",
        ".claude/skills/apply-ticket/SKILL.md",
        ".claude/skills/apply-ticket/references/harness-maintenance.md",
        ".agents/plugins/ai-trainer-agents/agents/plan-critic.md",
        ".agents/plugins/ai-trainer-agents/agents/ac-skeptic.md",
        ".agents/plugins/ai-trainer-agents/agents/code-reviewer.md",
        ".claude/agents/plan-critic.md",
        ".claude/agents/ac-skeptic.md",
        ".agents/skills/../other/SKILL.md",
        ".claude/skills/explain/references/../../secret.md",
        "scripts/harness_maintenance.py",
        "scripts/codex_maintenance.py",
        "product.py",
        "docs/adr/README.md",
        "tests/ops/test_harness_maintenance.py",
        ".github/workflows/ci.yml",
        ".agents/skills/design-screen/SKILL.md\nother",
    ],
)
@pytest.mark.parametrize("provider", ["antigravity", "claude"])
def test_exclusions(provider: str, path: str) -> None:
    assert not eligible(path, provider=provider)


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

    assert main(["--provider", "antigravity"]) == 1
    assert main(["--provider", "antigravity", "--plan", AGENT_SKILL, CLAUDE_SKILL]) == 0
    assert main(["--provider", "antigravity", "--plan", DESIGN_CRITIC]) == 0
    assert main(["--provider", "claude", "--plan", DESIGN_CRITIC]) == 1
    assert main(["--provider", "claude", "--plan", CLAUDE_SKILL, "product.py"]) == 1

    skill = Path(CLAUDE_SKILL)
    skill.parent.mkdir(parents=True)
    skill.symlink_to("missing")
    assert main(["--provider", "claude"]) == 1
    skill.unlink()

    with monkeypatch.context() as nested:
        nested.chdir(skill.parent)
        assert main(["--provider", "claude", "--plan", CLAUDE_SKILL]) == 1

    skill.write_text("text")
    assert main(["--provider", "claude"]) == 0

    stray = Path("bad\nname")
    stray.touch()
    assert main(["--provider", "claude"]) == 1
    stray.unlink()

    git("add", ".")
    assert main(["--provider", "claude"]) == 0
    git("commit", "-qm", "skill")
    assert main(["--provider", "claude"]) == 0

    command = Path(__file__).resolve().parents[2] / "scripts/harness_maintenance.py"
    with monkeypatch.context() as cli:
        cli.setattr(sys, "argv", [str(command), "--provider", "claude"])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(command), run_name="__main__")
        assert result.value.code == 0

    source.write_text("dirty")
    assert main(["--provider", "claude"]) == 1
    git("add", ".")
    source.write_text("original")
    assert main(["--provider", "claude"]) == 1
    git("add", ".")
    skill.unlink()
    skill.symlink_to(source.absolute())
    assert main(["--provider", "claude"]) == 1
    skill.unlink()
    git("mv", "product.py", CLAUDE_SKILL)
    git("commit", "-qm", "rename")
    assert main(["--provider", "claude"]) == 1
    assert main(["--provider", "claude", "--base", "missing"]) == 1
