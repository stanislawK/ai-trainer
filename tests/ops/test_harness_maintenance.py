"""Three-tier harness classification and exact PR-body marker checks."""

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.harness_maintenance import classify_path, classify_paths, main, parse_declaration

AGENT_SKILL = ".agents/skills/design-screen/SKILL.md"
CLAUDE_SKILL = ".claude/skills/explain/SKILL.md"
AGY_DESIGN_CRITIC = ".agents/plugins/ai-trainer-agents/agents/design-critic.md"
CODEX_DESIGN_CRITIC = ".codex/agents/design-critic.toml"


@pytest.mark.parametrize(
    "path",
    [
        AGENT_SKILL,
        ".agents/skills/README.md",
        ".agents/skills/explain/references/examples.md",
        ".agents/skills/apply-ticket/references/area-branches.md",
        ".agents/rules/README.md",
        ".agents/rules/web.md",
        "tests/ops/test_agent_harness.py",
    ],
)
@pytest.mark.parametrize("provider", ["codex", "antigravity", "claude"])
def test_lightweight_shared(provider: str, path: str) -> None:
    tier, _ = classify_path(path, provider=provider)
    assert tier == "lightweight"


@pytest.mark.parametrize("doc", ["docs/COMMANDS.md", "docs/design/README.md"])
@pytest.mark.parametrize("provider", ["codex", "antigravity", "claude"])
def test_reference_docs_require_pairing(provider: str, doc: str) -> None:
    # Standalone reference docs escalate to hybrid.
    tier, _, _ = classify_paths({doc}, provider=provider)
    assert tier == "hybrid"
    # Paired with a skill or rule file, they qualify for lightweight.
    tier, _, _ = classify_paths({doc, AGENT_SKILL}, provider=provider)
    assert tier == "lightweight"
    # For Codex, pairing with a .claude/ file does NOT qualify as lightweight.
    tier, _, _ = classify_paths({doc, CLAUDE_SKILL}, provider=provider)
    assert tier == ("full" if provider == "codex" else "lightweight")


@pytest.mark.parametrize(
    "path",
    [
        CLAUDE_SKILL,
        ".claude/skills/README.md",
        ".claude/skills/explain/references/examples.md",
        ".claude/skills/apply-ticket/references/area-branches.md",
        ".claude/rules/web.md",
    ],
)
def test_lightweight_paired_claude_paths(path: str) -> None:
    assert classify_path(path, provider="antigravity")[0] == "lightweight"
    assert classify_path(path, provider="claude")[0] == "lightweight"
    assert classify_path(path, provider="codex")[0] == "full"


def test_provider_specific_design_critic() -> None:
    assert classify_path(AGY_DESIGN_CRITIC, provider="antigravity")[0] == "lightweight"
    assert classify_path(AGY_DESIGN_CRITIC, provider="claude")[0] == "full"
    assert classify_path(AGY_DESIGN_CRITIC, provider="codex")[0] == "full"
    assert classify_path(CODEX_DESIGN_CRITIC, provider="codex")[0] == "lightweight"
    assert classify_path(CODEX_DESIGN_CRITIC, provider="antigravity")[0] == "full"
    assert classify_path(CODEX_DESIGN_CRITIC, provider="claude")[0] == "full"


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/RULES.md",
        ".agents/skills/apply-ticket/SKILL.md",
        ".agents/skills/apply-ticket/references/codex-maintenance.md",
        ".agents/skills/apply-ticket/references/harness-maintenance.md",
        ".claude/skills/apply-ticket/SKILL.md",
        ".claude/skills/apply-ticket/references/harness-maintenance.md",
        "docs/adr/README.md",
        "scripts/codex_maintenance.py",
        "scripts/harness_maintenance.py",
        "tests/ops/test_codex_maintenance.py",
        "tests/ops/test_harness_maintenance.py",
    ],
)
@pytest.mark.parametrize("provider", ["codex", "antigravity", "claude"])
def test_hybrid_paths(provider: str, path: str) -> None:
    assert classify_path(path, provider=provider)[0] == "hybrid"


@pytest.mark.parametrize(
    "path",
    [
        ".codex/hooks.json",
        ".codex/config.toml",
        ".codex/agents/plan-critic.toml",
        ".agents/plugins/ai-trainer-agents/agents/plan-critic.md",
        ".agents/plugins/ai-trainer-agents/agents/ac-skeptic.md",
        ".agents/plugins/ai-trainer-agents/agents/code-reviewer.md",
        ".claude/agents/plan-critic.md",
        ".claude/agents/ac-skeptic.md",
        ".agents/skills/../other/SKILL.md",
        ".claude/skills/explain/references/../../secret.md",
        "product.py",
        "docs/adr/0035-parallel-agent-delivery.md",
        ".github/workflows/ci.yml",
        ".agents/skills/design-screen/SKILL.md\nother",
    ],
)
@pytest.mark.parametrize("provider", ["codex", "antigravity", "claude"])
def test_full_paths(provider: str, path: str) -> None:
    assert classify_path(path, provider=provider)[0] == "full"


def test_unknown_provider_and_empty_scope() -> None:
    with pytest.raises(ValueError, match="unsupported provider"):
        classify_path(AGENT_SKILL, provider="other")
    with pytest.raises(ValueError, match="empty scope"):
        classify_paths(set(), provider="antigravity")


def test_highest_tier_wins() -> None:
    tier, entries, reason = classify_paths(
        {AGENT_SKILL, "AGENTS.md", "tests/ops/test_agent_harness.py"},
        provider="antigravity",
    )
    assert tier == "hybrid"
    assert ("hybrid", "AGENTS.md") in entries
    assert "Root instruction" in reason

    tier, _, _ = classify_paths({AGENT_SKILL, "AGENTS.md", "product.py"}, provider="antigravity")
    assert tier == "full"


def test_parse_declaration_valid_and_ignored() -> None:
    body = (
        "Summary mentioning `Harness-Provider: codex` and Harness-Delivery: lightweight in prose.\n"
        "```md\n"
        "Harness-Provider: codex\n"
        "Harness-Delivery: lightweight\n"
        "```\n"
        "~~~\n"
        "Harness-Provider: claude\n"
        "Harness-Delivery: hybrid\n"
        "~~~\n"
        "Harness-Provider: antigravity\r\n"
        "Harness-Delivery: hybrid\r\n"
    )
    assert parse_declaration(body) == ("antigravity", "hybrid")
    assert parse_declaration("Ordinary PR body without markers.") is None


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("Harness-Provider: codex\n", "both Harness-Provider and Harness-Delivery"),
        ("Harness-Delivery: hybrid\n", "both Harness-Provider and Harness-Delivery"),
        (
            "Harness-Provider: codex\nHarness-Provider: claude\nHarness-Delivery: hybrid\n",
            "duplicate declaration",
        ),
        (
            "Harness-Provider: codex extra\nHarness-Delivery: hybrid\n",
            "malformed declaration line",
        ),
        (
            "Harness-Provider: unknown\nHarness-Delivery: hybrid\n",
            "unsupported Harness-Provider",
        ),
        (
            "Harness-Provider: codex\nHarness-Delivery: full\n",
            "unsupported Harness-Delivery",
        ),
    ],
)
def test_parse_declaration_errors(body: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_declaration(body)


def test_git_scope_and_cli_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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

    # Missing provider or empty scope fails closed.
    assert main(["--classify"]) == 1
    assert main(["--provider", "antigravity"]) == 1

    # Classify returns 0 and prints per-path breakdown.
    classify_args = ["--provider", "antigravity", "--classify", "--plan", AGENT_SKILL, "AGENTS.md"]
    assert main(classify_args) == 0
    out = capsys.readouterr().out
    assert "Recommended tier: hybrid" in out
    assert f"lightweight {AGENT_SKILL}" in out
    assert "hybrid AGENTS.md" in out

    # --classify with --max-tier enforces the cap instead of always exiting 0.
    assert main([*classify_args, "--max-tier", "lightweight"]) == 1
    assert main([*classify_args, "--max-tier", "hybrid"]) == 0

    # Enforcement caps at lightweight by default, or hybrid when requested.
    assert main(["--provider", "antigravity", "--plan", AGENT_SKILL, "AGENTS.md"]) == 1
    assert (
        main(
            [
                "--provider",
                "antigravity",
                "--max-tier",
                "hybrid",
                "--plan",
                AGENT_SKILL,
                "AGENTS.md",
            ]
        )
        == 0
    )

    # --check-pr-body skips when no declaration is present.
    monkeypatch.delenv("PR_BODY", raising=False)
    assert main(["--check-pr-body"]) == 0

    # Symlink, subdirectory, and unsupported untracked names fail closed.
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
    git("commit", "-qm", "skill")

    # PR body declaration passes when tier matches or exceeds classified tier.
    monkeypatch.setenv("PR_BODY", "Harness-Provider: claude\nHarness-Delivery: lightweight\n")
    assert main(["--check-pr-body"]) == 0

    # __main__ entry point.
    command = Path(__file__).resolve().parents[2] / "scripts/harness_maintenance.py"
    with monkeypatch.context() as cli:
        cli.setattr(sys, "argv", [str(command), "--provider", "claude"])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(command), run_name="__main__")
        assert result.value.code == 0

    # Adding AGENTS.md escalates to hybrid: lightweight fails, hybrid passes.
    agents = Path("AGENTS.md")
    agents.write_text("instructions")
    git("add", ".")
    git("commit", "-qm", "agents")
    assert main(["--check-pr-body"]) == 1
    monkeypatch.setenv("PR_BODY", "Harness-Provider: claude\nHarness-Delivery: hybrid\n")
    assert main(["--check-pr-body"]) == 0

    # Mixing product code escalates to full: hybrid fails.
    source.write_text("dirty")
    assert main(["--check-pr-body"]) == 1
    git("add", ".")
    source.write_text("original")
    assert main(["--provider", "claude"]) == 1
    git("add", ".")

    # Renaming product.py onto a skill path fails closed.
    skill.unlink()
    skill.symlink_to(source.absolute())
    assert main(["--provider", "claude"]) == 1
    skill.unlink()
    git("mv", "product.py", CLAUDE_SKILL)
    git("commit", "-qm", "rename")
    assert main(["--provider", "claude"]) == 1
    assert main(["--provider", "claude", "--base", "missing"]) == 1


@pytest.mark.parametrize("provider", ["codex", "antigravity", "claude"])
@pytest.mark.parametrize("planned", [AGENT_SKILL, "scripts/harness_maintenance.py"])
def test_linked_worktree_design_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, planned: str
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-config"))
    ignore_rules = (Path(__file__).resolve().parents[2] / ".gitignore").read_text()
    root = tmp_path / "main checkout"
    checkout = tmp_path / "linked checkout"
    root.mkdir()
    monkeypatch.chdir(root)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], check=True)

    def commit(message: str) -> None:
        identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
        git(*identity, "-c", "commit.gpgsign=false", "commit", "-qm", message)

    git("init", "-q")
    Path(".gitignore").write_text(ignore_rules)
    git("add", ".gitignore")
    commit("base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("worktree", "add", "--detach", str(checkout))
    archive = root / ".designs"
    archive.mkdir()
    (archive / "mock.html").touch()
    monkeypatch.chdir(checkout)
    link = Path(".designs")
    link.symlink_to(archive)
    tier = "lightweight" if planned == AGENT_SKILL else "hybrid"
    args = ["--provider", provider, "--max-tier", tier, "--plan", planned]
    assert main(args) == 0
    assert main(["--provider", provider, "--max-tier", tier]) == 1  # empty scope

    # The name is ignored whatever it points to, including a dangling link.
    link.unlink()
    link.symlink_to(tmp_path)
    assert main(args) == 0
    link.unlink()
    link.symlink_to(tmp_path / "missing")
    assert main(args) == 0
    link.unlink()
    link.symlink_to(archive)
    (archive / "mock.html").unlink()
    archive.rmdir()
    assert main(args) == 0
    archive.mkdir()

    # Arbitrary symlinks and tracked archive links still fail closed.
    stray = Path("other-link")
    stray.symlink_to(archive)
    assert main(args) == 1
    stray.unlink()
    git("add", "-f", ".designs")
    assert main(args) == 1
    commit("link")
    assert main(args) == 1
