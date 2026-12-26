"""The agent instructions stay true to the repo and to each other (ADR-0035).

Three harnesses read this repo: Claude Code (`CLAUDE.md`, `.claude/`), and Codex and Antigravity
(`AGENTS.md`, `.agents/`). The checks catch broken references, provider leakage, rule drift and
Antigravity truncation limits. They validate the shared routing contract and role files.
"""

import difflib
import re
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path, PurePosixPath

import pytest

from scripts.codex_review_browser import build_parser, parse_options

ROOT = Path(__file__).resolve().parent.parent.parent
CLAUDE_MD = ROOT / "CLAUDE.md"
AGENTS_MD = ROOT / "AGENTS.md"
# Named one by one, so `scripts/ci_changes.py` can list each as a path that runs these tests.
CLAUDE_DIRS = (ROOT / ".claude/rules", ROOT / ".claude/skills", ROOT / ".claude/agents")
AGENTS_DIR = ROOT / ".agents"
CLAUDE_RULES_INDEX = ROOT / ".claude/RULES.md"
CLAUDE_RULES = ROOT / ".claude/rules"
CLAUDE_SKILLS = ROOT / ".claude/skills"
AGENTS_SKILLS = ROOT / ".agents/skills"
CLAUDE_AGENTS = ROOT / ".claude/agents"
AGENTS_AGENTS = ROOT / ".agents/plugins/ai-trainer-agents/agents"

# Skills that exist for one harness only, with the reason.
ANTIGRAVITY_ONLY_SKILLS = {
    "design-screen",  # Claude Code designs in Claude Design, which Antigravity cannot reach
}
CODEX_ONLY_SKILLS = {
    "audit-token-usage",  # Reads only OpenAI Codex session telemetry
}
# Claude Code loads a rule without a `paths:` list into every session, so each one here is a
# deliberate choice: it applies by topic, not by path.
CLAUDE_ALWAYS_ON_RULES = {"context7.md", "openrouter-mcp.md"}
# How many lines of each rule may differ between the harnesses once `.claude/` and `.agents/` read
# the same. A rule not named here must be identical. The differences are the places where the two
# tools really differ (the browser subagent, the Design Studio, where a server is configured), so
# raise a number only for another such place, never to let a one-sided edit through.
RULE_LINES_THAT_MAY_DIFFER = {
    "context7.md": 3,
    "docs.md": 2,
    "openrouter-mcp.md": 7,
    "operability.md": 4,
    "tests.md": 4,
    "web.md": 3,
}
# Antigravity truncates a rule file, `AGENTS.md` included, past this many bytes.
ANTIGRAVITY_RULE_BYTES = 24_000
# Claude Code names that mean nothing to Antigravity.
CLAUDE_ONLY_NAMES = ("AskUserQuestion", "EnterWorktree", "ExitWorktree", "$ARGUMENTS")
# The one Antigravity file that names them, to say they must not be used.
NAMES_CLAUDE_TOOLS = ROOT / ".agents/rules/antigravity.md"

# A cited path is checked only when it starts in one of these tracked directories.
_CHECKED_ROOTS = (
    "docs/",
    "src/",
    "scripts/",
    "tests/",
    "deploy/",
    "evals/",
    "migrations/",
    ".claude/",
    ".agents/",
    ".github/",
)
# Git-ignored, so absent from a fresh checkout.
_UNTRACKED = (".claude/settings.local.json", ".claude/worktrees")
# A path holding one of these is a pattern or a placeholder, not a path.
_PLACEHOLDER = re.compile(r"[<>*{}$…|]|NNNN")
_BACKTICKED = re.compile(r"`([^`\s]+)`")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_LINE_SUFFIX = re.compile(r":\d+(-\d+)?$")
# The fewest cited paths and links these files hold today, rounded down. A count below it means
# the scan stopped reading something, so re-derive both numbers when the files change a lot.
_MIN_CITED_PATHS = 200
_MIN_LINKS = 90


def _instruction_files() -> list[Path]:
    files = [CLAUDE_MD, AGENTS_MD, CLAUDE_RULES_INDEX]
    for directory in (*CLAUDE_DIRS, AGENTS_DIR):
        files += sorted(directory.rglob("*.md"))
    return files


def _cited_paths(text: str) -> list[str]:
    cited = []
    for token in _BACKTICKED.findall(text):
        path = _LINE_SUFFIX.sub("", token.rstrip(".,;:)"))
        if not path.startswith(_CHECKED_ROOTS) or _PLACEHOLDER.search(path):
            continue
        if path.startswith(_UNTRACKED):
            continue
        cited.append(path)
    return cited


def _relative_links(text: str) -> list[str]:
    return [
        link.split("#", 1)[0]
        for link in _LINK.findall(text)
        if not link.startswith(("http://", "https://", "mailto:", "#"))
        and not _PLACEHOLDER.search(link)
    ]


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    if not text.startswith("---\n"):
        return {}
    block = text.split("---\n", 2)[1]
    fields = {}
    for line in block.splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "-")):
            fields[key.strip()] = value.strip()
    return fields


def _body(path: Path) -> str:
    text = path.read_text()
    return text.split("---\n", 2)[2] if text.startswith("---\n") else text


def _skill_names(skills: Path) -> set[str]:
    return {path.parent.name for path in skills.glob("*/SKILL.md")}


def _section(path: Path, heading: str) -> str:
    """The text of one `## ` section, without its heading."""
    after = path.read_text().split(f"\n## {heading}\n", 1)[1]
    return after.split("\n## ", 1)[0].strip()


def _reply_format(path: Path) -> str:
    """The last fenced block of an agent file: the reply shape it must answer in."""
    return path.read_text().rsplit("```\n", 2)[1]


def _checklist_titles(path: Path) -> list[str]:
    return re.findall(r"^\d+\. \*\*(.+?)\*\*", path.read_text(), flags=re.MULTILINE)


def test_every_cited_path_exists() -> None:
    missing, checked = [], 0
    for file in _instruction_files():
        for path in _cited_paths(file.read_text()):
            checked += 1
            if not (ROOT / path).exists():
                missing.append(f"{file.relative_to(ROOT)} cites {path}")

    assert not missing, "\n".join(missing)
    assert checked >= _MIN_CITED_PATHS


def test_every_relative_link_resolves() -> None:
    broken, checked = [], 0
    for file in _instruction_files():
        for link in _relative_links(file.read_text()):
            checked += 1
            if not (file.parent / link).exists():
                broken.append(f"{file.relative_to(ROOT)} links to {link}")

    assert not broken, "\n".join(broken)
    assert checked >= _MIN_LINKS


def test_non_negotiables_are_the_same_in_both_harnesses() -> None:
    claude = _section(CLAUDE_MD, "Non-negotiables").replace(".claude/", "<harness>/")
    agents = _section(AGENTS_MD, "Non-negotiables").replace(".agents/", "<harness>/")

    assert claude == agents
    assert claude.count("\n- ") >= 15


def test_both_harnesses_have_the_same_skills() -> None:
    claude, agents = _skill_names(CLAUDE_SKILLS), _skill_names(AGENTS_SKILLS)

    assert agents - claude == ANTIGRAVITY_ONLY_SKILLS | CODEX_ONLY_SKILLS
    assert claude - agents == set()


@pytest.mark.parametrize("skills_dir", [CLAUDE_SKILLS, AGENTS_SKILLS], ids=["claude", "agents"])
def test_a_skill_is_named_after_its_folder_and_described(skills_dir: Path) -> None:
    skills = sorted(skills_dir.glob("*/SKILL.md"))

    assert skills
    for skill in skills:
        fields = _frontmatter(skill)
        assert fields.get("name") == skill.parent.name, skill
        assert fields.get("description"), skill


def test_plan_critic_checks_the_same_items_in_both_harnesses() -> None:
    claude = CLAUDE_AGENTS / "plan-critic.md"
    agents = AGENTS_AGENTS / "plan-critic.md"

    assert _checklist_titles(claude) == _checklist_titles(agents)
    assert len(_checklist_titles(claude)) == 5
    assert _reply_format(claude) == _reply_format(agents)


def test_ac_skeptic_reads_the_same_in_both_harnesses() -> None:
    claude = CLAUDE_AGENTS / "ac-skeptic.md"
    agents = AGENTS_AGENTS / "ac-skeptic.md"

    assert _body(claude) == _body(agents)


def test_antigravity_rule_files_stay_under_the_truncation_size() -> None:
    files = [AGENTS_MD, *sorted((AGENTS_DIR / "rules").glob("*.md"))]

    assert len(files) > 5
    sizes = {str(f.relative_to(ROOT)): f.stat().st_size for f in files}
    assert {name: size for name, size in sizes.items() if size >= ANTIGRAVITY_RULE_BYTES} == {}


def test_antigravity_files_use_no_claude_only_names() -> None:
    found = []
    files = [AGENTS_MD, *sorted(AGENTS_DIR.rglob("*.md"))]
    for file in files:
        if file == NAMES_CLAUDE_TOOLS:
            continue
        text = file.read_text()
        found += [f"{file.relative_to(ROOT)}: {name}" for name in CLAUDE_ONLY_NAMES if name in text]

    assert not found, "\n".join(found)
    assert len(files) > 20


def test_only_the_named_claude_rules_load_in_every_session() -> None:
    rules = sorted(CLAUDE_RULES.rglob("*.md"))
    always_on = {rule.name for rule in rules if "paths" not in _frontmatter(rule)}

    assert len(rules) > 5
    assert always_on == CLAUDE_ALWAYS_ON_RULES


def test_the_claude_rules_index_names_every_rule() -> None:
    index = CLAUDE_RULES_INDEX.read_text()
    rules = sorted(CLAUDE_RULES.glob("*.md"))

    assert [rule.name for rule in rules if f"rules/{rule.name}" not in index] == []


def _differing_lines(claude: Path, agents: Path) -> int:
    ours = _body(claude).replace(".claude/", "<harness>/").splitlines()
    theirs = _body(agents).replace(".agents/", "<harness>/").splitlines()
    diff = difflib.unified_diff(ours, theirs, lineterm="", n=0)
    return sum(1 for line in diff if line[:1] in "+-" and line[:3] not in ("+++", "---"))


def test_a_rule_reads_the_same_in_both_harnesses() -> None:
    rules = sorted(CLAUDE_RULES.glob("*.md"))
    drifted = {}
    for rule in rules:
        differing = _differing_lines(rule, AGENTS_DIR / "rules" / rule.name)
        if differing > RULE_LINES_THAT_MAY_DIFFER.get(rule.name, 0):
            drifted[rule.name] = differing

    assert len(rules) > 5
    assert drifted == {}


def test_the_combined_reviewer_carries_the_skeptics_verdict_rules() -> None:
    skeptic = (CLAUDE_AGENTS / "ac-skeptic.md").read_text()
    reviewer = (AGENTS_AGENTS / "code-reviewer.md").read_text()
    verdict_rules = [
        line
        for line in skeptic.splitlines()
        if line.startswith(("- **CHALLENGED**", "- **NEEDS RUN**", "- **HOLDS**"))
    ]

    assert len(verdict_rules) == 3
    assert [rule for rule in verdict_rules if rule not in reviewer] == []


def test_explain_skill_indexed_model_invocable_and_no_codex_copy() -> None:
    claude_skill = CLAUDE_SKILLS / "explain/SKILL.md"
    agents_skill = AGENTS_SKILLS / "explain/SKILL.md"

    assert claude_skill.exists(), claude_skill
    assert agents_skill.exists(), agents_skill
    assert not (ROOT / ".codex/skills").exists()

    claude_fm = _frontmatter(claude_skill)
    agents_fm = _frontmatter(agents_skill)
    assert claude_fm.get("name") == "explain"
    assert claude_fm.get("description")
    assert claude_fm.get("argument-hint")
    assert "disable-model-invocation" not in claude_fm
    assert set(agents_fm) == {"name", "description"}
    assert agents_fm["name"] == "explain"
    assert agents_fm["description"]

    for readme in (CLAUDE_SKILLS / "README.md", AGENTS_SKILLS / "README.md"):
        text = readme.read_text()
        assert "(explain/SKILL.md)" in text, readme
        assert "`/explain" in text, readme


def test_explain_skill_has_no_legacy_brand_and_uses_placeholder_links() -> None:
    claude_skill = CLAUDE_SKILLS / "explain/SKILL.md"
    agents_skill = AGENTS_SKILLS / "explain/SKILL.md"

    for path in (claude_skill, agents_skill):
        text = path.read_text()
        assert "zego" not in text.lower(), path
        assert re.search(r"\]\([^)]*<[^>]+>[^)]*\)", text), f"{path} missing placeholder link"

    for readme in (CLAUDE_SKILLS / "README.md", AGENTS_SKILLS / "README.md"):
        rows = [line for line in readme.read_text().splitlines() if "explain/SKILL.md" in line]
        assert rows, readme
        assert all("zego" not in row.lower() for row in rows), readme


def test_explain_skill_specifies_budgets_order_glosses_and_privacy() -> None:
    for path in (CLAUDE_SKILLS / "explain/SKILL.md", AGENTS_SKILLS / "explain/SKILL.md"):
        body = _body(path)
        for token in ("≤10", ">25", "≤4", "≤10 lines", "≤5", "≤6", "pre-send"):
            assert token in body, f"{path} missing {token!r}"

        reply_order = _section(path, "Reply order")
        order_tokens = ("Title", "Why", "Path", "Example", "How it works", "Closing lines")
        positions = [reply_order.lower().find(tok.lower()) for tok in order_tokens]
        assert all(pos >= 0 for pos in positions), f"{path} missing reply-order section"
        assert positions == sorted(positions), f"{path} reply-order sections out of order"

        lowered = body.lower()
        for guard in ("chat-only", "paid", ".env", "pii"):
            assert guard in lowered, f"{path} missing guardrail {guard!r}"


def test_explain_skill_agents_copy_omits_claude_only_names() -> None:
    text = (AGENTS_SKILLS / "explain/SKILL.md").read_text()
    forbidden = (*CLAUDE_ONLY_NAMES, "$1")
    found = [name for name in forbidden if name in text]
    assert not found, f"Claude-only names found: {found}"


def test_explain_skill_covers_required_edge_cases() -> None:
    for path in (CLAUDE_SKILLS / "explain/SKILL.md", AGENTS_SKILLS / "explain/SKILL.md"):
        text = _body(path)
        lowered = text.lower()
        assert "empty" in lowered, f"{path} missing empty-args edge case"
        assert "Left out" in text, f"{path} missing oversized-diff 'Left out' menu"
        assert "not recorded" in lowered or "unrecorded" in lowered, (
            f"{path} missing unrecorded-rationale edge case"
        )
        assert "gh" in text, f"{path} missing gh mention in unavailable-gh fallback"
        assert "git log" in text, f"{path} missing git log fallback"


def test_prod_status_skill_indexed_and_model_invocable() -> None:
    claude_skill = CLAUDE_SKILLS / "prod-status/SKILL.md"
    agents_skill = AGENTS_SKILLS / "prod-status/SKILL.md"

    assert claude_skill.exists(), claude_skill
    assert agents_skill.exists(), agents_skill

    for path in (claude_skill, agents_skill):
        fields = _frontmatter(path)
        assert fields.get("name") == "prod-status", path
        assert fields.get("description"), path
        assert fields.get("disable-model-invocation") != "true", path
        assert "only run when the user explicitly invokes" not in fields["description"].lower()

    for readme in (CLAUDE_SKILLS / "README.md", AGENTS_SKILLS / "README.md"):
        text = readme.read_text()
        assert "(prod-status/SKILL.md)" in text, readme
        assert "`/prod-status`" in text, readme


def test_prod_status_skill_runs_only_deploy_status_and_forbids_access() -> None:
    allowed_cmds = {
        "uv run python scripts/prod/deploy_status.py",
        "uv run python scripts/prod/obs.py alerts",
        "uv run python scripts/prod/obs.py errors --since 1h",
        "uv run python scripts/prod/api.py ops version",
        "uv run python scripts/prod/api.py ops llm-calls --since 24h",
    }
    code_block = re.compile(r"```(?:bash|sh|shell|zsh)?\n(.*?)```", re.DOTALL)
    forbidden_write_markers = (
        "--method POST",
        "--method PUT",
        "--method PATCH",
        "--method DELETE",
        "git push",
        "git tag",
        "gh pr ",
        "gh issue ",
        "gh release ",
        "gh workflow ",
        "gh auth login",
        "curl ",
        "docker ",
        "psql ",
    )

    for path in (CLAUDE_SKILLS / "prod-status/SKILL.md", AGENTS_SKILLS / "prod-status/SKILL.md"):
        body = _body(path)
        for cmd in allowed_cmds:
            assert cmd in body, f"{path} missing {cmd!r}"
        lowered = body.lower()
        assert "firing alert" in lowered, f"{path} missing firing alerts reporting"
        assert "error count" in lowered, f"{path} missing last-hour error count reporting"
        assert "1h" in lowered, f"{path} missing 1h window"
        assert "app_version" in lowered, f"{path} missing live version reporting"
        assert "schema_head" in lowered, f"{path} missing schema_head reporting"
        assert "model-call" in lowered or "llm-calls" in lowered, (
            f"{path} missing model-call summary reporting"
        )
        assert "ops:read" in lowered, f"{path} missing ops:read scope guidance"
        assert "/admin/tokens" in lowered, f"{path} missing /admin/tokens guidance"

        blocks = [m.group(1).strip() for m in code_block.finditer(body)]
        assert blocks, f"{path} should contain fenced command blocks"
        for block in blocks:
            for line in block.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    assert stripped in allowed_cmds, f"{path} runs unexpected command: {stripped!r}"

        for marker in forbidden_write_markers:
            assert marker.lower() not in lowered, f"{path} names forbidden command {marker!r}"

        for guidance in (
            "unknown target",
            "scripts/prod/",
            "429",
            "never print a token",
            "ssh",
            "scp",
            "deploy/deploy.sh",
            "forbidden",
        ):
            assert guidance in lowered, f"{path} missing guidance {guidance!r}"


def test_prod_status_skill_handles_signed_out_gh_without_retry() -> None:
    for path in (CLAUDE_SKILLS / "prod-status/SKILL.md", AGENTS_SKILLS / "prod-status/SKILL.md"):
        lowered = _body(path).lower()
        assert "signed out" in lowered, f"{path} missing signed-out gh case"
        assert "fix" in lowered, f"{path} missing fix-reporting instruction"
        assert "do not retry" in lowered, f"{path} missing no-retry instruction"


def test_prod_status_skill_agents_copy_omits_claude_only_names() -> None:
    text = (AGENTS_SKILLS / "prod-status/SKILL.md").read_text()
    forbidden = (*CLAUDE_ONLY_NAMES, "$1")
    found = [name for name in forbidden if name in text]
    assert not found, f"Claude-only names found: {found}"


@pytest.mark.parametrize("skills", [CLAUDE_SKILLS, AGENTS_SKILLS], ids=["claude", "agents"])
def test_field_export_skill_moves_inbox_files_only_after_the_owner_approves(skills: Path) -> None:
    path = skills / "field-export/SKILL.md"
    assert path.exists(), path
    assert "(field-export/SKILL.md)" in (skills / "README.md").read_text()
    body = _body(path)
    blocks = re.findall(r"```\w*\n(.*?)```", body, re.DOTALL)
    commands = [line for block in blocks for line in block.splitlines() if line.strip()]
    assert commands == ["uv run python scripts/prod/field_export.py --since 7d"]
    text = " ".join(body.split())
    # ADR-0038's #987 amendment: an agent may move and promote, but only approved text.
    approved = "the owner has approved its text in this session"
    assert f"Never move, copy, rename, stage or commit an inbox file before {approved}" in text
    assert "Never force an inbox file past the ignore rule" in text
    assert "never review, edit or promote one" in text
    assert f"unless {approved}" in text
    assert "Never open or quote an inbox file unless the owner asks" in text
    assert "before the owner has approved that text in this session" in text
    assert "do not retry" in text.lower()


def test_prod_logs_skill_indexed_and_model_invocable() -> None:
    claude_skill = CLAUDE_SKILLS / "prod-logs/SKILL.md"
    agents_skill = AGENTS_SKILLS / "prod-logs/SKILL.md"

    assert claude_skill.exists(), claude_skill
    assert agents_skill.exists(), agents_skill

    for path in (claude_skill, agents_skill):
        fields = _frontmatter(path)
        assert fields.get("name") == "prod-logs", path
        assert fields.get("description"), path
        assert fields.get("disable-model-invocation") != "true", path
        assert "only run when the user explicitly invokes" not in fields["description"].lower()

    for readme in (CLAUDE_SKILLS / "README.md", AGENTS_SKILLS / "README.md"):
        text = readme.read_text()
        assert "(prod-logs/SKILL.md)" in text, readme
        assert "`/prod-logs`" in text, readme


def test_prod_logs_skill_maps_subcommands_and_states_window() -> None:
    code_block = re.compile(r"```(?:bash|sh|shell|zsh)?\n(.*?)```", re.DOTALL)
    allowed_prefix = "uv run python scripts/prod/obs.py "
    required_subcommands = ("errors", "jobs", "deploys", "alerts", "request", "metric")

    for path in (CLAUDE_SKILLS / "prod-logs/SKILL.md", AGENTS_SKILLS / "prod-logs/SKILL.md"):
        body = _body(path)
        lowered = body.lower()

        for subcmd in required_subcommands:
            assert subcmd in body, f"{path} missing obs.py subcommand {subcmd!r}"

        assert "narrowest" in lowered, f"{path} missing narrowest-window rule"
        assert "state the window" in lowered or "include the window" in lowered, (
            f"{path} missing instruction to state the window in the answer"
        )
        assert "--wide" in body, f"{path} missing --wide flag rule"
        assert "ask" in lowered, f"{path} missing instruction to ask before using --wide"

        blocks = [m.group(1).strip() for m in code_block.finditer(body)]
        assert blocks, f"{path} should contain fenced obs.py command examples"
        for block in blocks:
            for line in block.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    assert stripped.startswith(allowed_prefix), (
                        f"{path} runs unexpected command: {stripped!r}"
                    )


def test_prod_logs_skill_handles_missing_token_and_forbids_access() -> None:
    forbidden_write_markers = (
        "--method POST",
        "--method PUT",
        "--method PATCH",
        "--method DELETE",
        "git push",
        "git tag",
        "gh pr ",
        "gh issue ",
        "gh release ",
        "gh workflow ",
        "gh auth login",
        "curl ",
        "docker ",
        "psql ",
    )

    for path in (CLAUDE_SKILLS / "prod-logs/SKILL.md", AGENTS_SKILLS / "prod-logs/SKILL.md"):
        lowered = _body(path).lower()

        assert "deploy/runbook.md" in lowered, f"{path} missing runbook reference"
        assert "11.11" in lowered, f"{path} missing runbook section 11.11 reference"
        assert "no token" in lowered or "missing" in lowered, f"{path} missing no-token case"
        assert "stop" in lowered, f"{path} missing stop instruction for missing token"
        assert "do not retry" in lowered, f"{path} missing no-retry instruction"

        for marker in forbidden_write_markers:
            assert marker.lower() not in lowered, f"{path} names forbidden command {marker!r}"

        for guidance in (
            "unknown target",
            "scripts/prod/",
            "429",
            "never print a token",
            "ssh",
            "scp",
            "deploy/deploy.sh",
            "forbidden",
        ):
            assert guidance in lowered, f"{path} missing guidance {guidance!r}"


def test_prod_logs_skill_agents_copy_omits_claude_only_names() -> None:
    text = (AGENTS_SKILLS / "prod-logs/SKILL.md").read_text()
    forbidden = (*CLAUDE_ONLY_NAMES, "$1")
    found = [name for name in forbidden if name in text]
    assert not found, f"Claude-only names found: {found}"


SKILL_INDEX = AGENTS_SKILLS / "README.md"
APPLY_TICKET_SKILL = AGENTS_SKILLS / "apply-ticket/SKILL.md"
PROVIDER_SECTIONS = {"codex": "Codex actions", "antigravity": "Antigravity actions"}
PROVIDER_MARKERS = {
    "codex": (
        "collaboration.spawn_agent",
        "request_user_input_async",
        "codex-maintenance.md",
        "codex-review.md",
    ),
    "antigravity": (
        "invoke_subagent",
        "ask_question",
        "update_steps",
        "update_focus",
        "write_file",
        "ArtifactMetadata",
        "RequestFeedback",
        "send_message",
        "swarm",
        "make antigravity-worktree",
        "cross-vendor-review.md",
        "harness-maintenance.md",
    ),
}


def _scoped_rules(paths: set[str], topics: set[str]) -> set[str]:
    selected = set(topics)
    for rule in (AGENTS_DIR / "rules").glob("*.md"):
        fields = _frontmatter(rule)
        if fields.get("trigger") != "glob":
            continue
        patterns = fields["globs"].strip('"').split(", ")
        if any(PurePosixPath(path).full_match(pattern) for path in paths for pattern in patterns):
            selected.add(rule.name)
    return selected


def test_explicit_rule_routing_selects_migration_and_test_rules() -> None:
    entry = AGENTS_MD.read_text()
    routing = _section(SKILL_INDEX, "Rule selection")
    assert "skill index" in entry.lower()
    for phrase in ("globs", "model_decision", "newly discovered", "before editing"):
        assert phrase in routing.lower()
    assert _scoped_rules({"migrations/versions/2026_add_table.py"}, set()) == {"migrations.md"}
    assert _scoped_rules(
        {"migrations/versions/2026_add_table.py", "tests/migrations/test_upgrade.py"}, set()
    ) == {"migrations.md", "tests.md"}
    assert _scoped_rules({"tests/migrations/test_upgrade.py"}, {"context7.md"}) == {
        "migrations.md",
        "tests.md",
        "context7.md",
    }


def _provider_route_errors(provider: str, section: str) -> list[str]:
    other = "antigravity" if provider == "codex" else "codex"
    errors = [link for link in _relative_links(section) if not (SKILL_INDEX.parent / link).exists()]
    errors += [marker for marker in PROVIDER_MARKERS[other] if marker in section]
    errors += [marker for marker in PROVIDER_MARKERS[provider] if marker not in section]
    return errors


def _provider_leaks(text: str) -> list[str]:
    return [marker for markers in PROVIDER_MARKERS.values() for marker in markers if marker in text]


def test_provider_routes_reject_missing_references_and_leaks() -> None:
    for provider, heading in PROVIDER_SECTIONS.items():
        section = _section(SKILL_INDEX, heading)
        assert _provider_route_errors(provider, section) == []
        assert "missing.md" in _provider_route_errors(provider, section + " [missing](missing.md)")
        other = "antigravity" if provider == "codex" else "codex"
        for marker in PROVIDER_MARKERS[other]:
            assert marker in _provider_route_errors(provider, section + " " + marker)
            assert marker in _provider_leaks("shared instructions " + marker)


@pytest.mark.parametrize("provider", PROVIDER_SECTIONS)
def test_provider_routing_smoke(provider: str) -> None:
    index = SKILL_INDEX.read_text()
    apply_ticket = APPLY_TICKET_SKILL.read_text()
    assert "Load only the matching provider section" in index
    assert "read only the matching provider section" in apply_ticket
    section = _section(SKILL_INDEX, PROVIDER_SECTIONS[provider])
    assert _provider_route_errors(provider, section) == []
    common = index
    for heading in PROVIDER_SECTIONS.values():
        common = common.replace(_section(SKILL_INDEX, heading), "")
    assert _provider_leaks(common + AGENTS_MD.read_text() + apply_ticket) == []
    assert "human" in common.lower()
    assert "draft" in common
    # Follow the provider's conditional action references, rather than the other provider's routes.
    references = {
        Path(link).name: SKILL_INDEX.parent / link
        for link in _relative_links(section)
        if "apply-ticket/references/" in link
    }
    expected = {"worktree-setup.md"}
    if provider == "codex":
        expected.update({"codex-maintenance.md", "codex-review.md", "codex-lifecycle.md"})
        maintenance = references["codex-maintenance.md"].read_text()
        assert "--provider codex" in maintenance
        assert _provider_leaks(maintenance) == []
    else:
        expected.update({"harness-maintenance.md", "cross-vendor-review.md"})
        maintenance = references["harness-maintenance.md"].read_text()
        assert "--provider antigravity" in maintenance
        review = references["cross-vendor-review.md"].read_text()
        assert 'swarm(action="models")' in review
    assert references.keys() == expected


def test_antigravity_triggers_and_registrations() -> None:
    for rule in (AGENTS_DIR / "rules").glob("*.md"):
        fields = _frontmatter(rule)
        if rule.name == "README.md":
            assert fields["trigger"] == "manual"
        elif rule.name in CLAUDE_ALWAYS_ON_RULES:
            assert fields["trigger"] == "model_decision"
            assert fields["description"]
        else:
            assert fields["trigger"] == "glob"
            assert all(
                pattern.startswith("**/") for pattern in fields["globs"].strip('"').split(", ")
            )
    assert {path.stem for path in AGENTS_AGENTS.glob("*.md")} == {
        "plan-critic",
        "ac-skeptic",
        "design-critic",
        "code-reviewer",
    }
    for agent in AGENTS_AGENTS.glob("*.md"):
        fields = _frontmatter(agent)
        assert fields["name"] == agent.stem
        assert fields["subagent"] == "true"
        assert fields["mainAgent"] == "false"
        assert fields["tools"]


def test_codex_roles_resolve_in_checkout_layouts(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    clean.mkdir()
    subprocess.run(["git", "init", "-q", str(clean)], check=True)
    roles = clean / ".codex/agents"
    shutil.copytree(ROOT / ".codex/agents", roles)
    subprocess.run(["git", "-C", str(clean), "add", "--force", ".codex/agents"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(clean),
            "-c",
            "user.name=Harness",
            "-c",
            "user.email=harness@example.test",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(clean), "worktree", "add", "--detach", "-q", str(linked)], check=True
    )
    assert (clean / ".git").is_dir()
    assert (linked / ".git").is_file()
    for checkout in (clean, linked):
        for role in ("plan-critic", "ac-skeptic", "code-reviewer", "design-critic"):
            definition = tomllib.loads((checkout / ".codex/agents" / f"{role}.toml").read_text())
            assert definition["name"] == role
            assert definition["description"]
            assert definition["developer_instructions"]


def test_planning_ticket_draft_gate() -> None:
    text = (AGENTS_SKILLS / "create-tickets/SKILL.md").read_text()
    for marker in (
        "[provider actions](../README.md#execution-gates)",
        "complete ticket drafts",
        "disjoint waves",
        "local fixture",
        "**Create** (only after Approve)",
    ):
        assert marker in text


@pytest.mark.parametrize("skill", ["create-tickets", "update-docs"])
def test_planning_gate_revision_and_cancel(skill: str) -> None:
    text = (AGENTS_SKILLS / skill / "SKILL.md").read_text()
    for marker in (
        "Approve / Request changes / Cancel",
        "revise the draft and present it again",
        "Cancel, stop with no GitHub writes",
        "explicit approval of the current draft",
        "local Markdown",
    ):
        assert marker in text


def test_planning_doc_conflict_gate() -> None:
    text = (AGENTS_SKILLS / "update-docs/SKILL.md").read_text()
    for marker in (
        "[provider actions](../README.md#execution-gates)",
        "dated proposal",
        "Accepted ADR or Approved PRD",
        "Never set Approved or Accepted",
        "no automatic publication",
    ):
        assert marker in text


def _codex_review_reference() -> str:
    path = AGENTS_SKILLS / "apply-ticket/references/codex-review.md"
    assert path.is_file(), "Codex review procedure is missing"
    return path.read_text()


def test_codex_review_routes_next_tier_or_fresh_peer() -> None:
    text = _codex_review_reference()
    assert "next stronger approved tier" in text
    assert "fresh peer at the top tier" in text
    assert "| low | standard | all | standard | stronger | combined |" in text
    assert "| low | top | all | standard | top | combined |" in text


def test_codex_low_risk_review_preserves_two_pass_gate() -> None:
    text = _codex_review_reference()
    assert "plan-critic" in text
    assert "one code-reviewer with both" in text
    assert "Pass 1" in text
    assert "Pass 2" in text
    definition = tomllib.loads((ROOT / ".codex/agents/code-reviewer.toml").read_text())
    rubric = definition["developer_instructions"]
    canonical = (AGENTS_AGENTS / "code-reviewer.md").read_text().split("---", 2)[2].strip()
    assert canonical in rubric
    assert "model" not in definition
    assert "model_reasoning_effort" not in definition


def test_codex_high_risk_review_preserves_parallel_gates() -> None:
    text = _codex_review_reference()
    assert "| high | standard | all | top | top | split |" in text
    assert "separate ac-skeptic in parallel" in text
    assert "human plan gate" in text
    assert "model:opus" in text
    assert "model:sonnet" in text


def test_codex_review_requires_verified_model_and_exception() -> None:
    text = _codex_review_reference()
    assert "| low | standard | stronger absent | stop | stop | exception |" in text
    assert "| high | standard | top absent | stop | stop | exception |" in text
    assert "| low | unknown | all | stop | stop | exception |" in text
    assert "| low | standard | unsupported effort | stop | stop | exception |" in text
    for requirement in (
        "explicit scoped owner exception",
        "Higher reasoning effort alone",
        "actual_model=unverified",
        "actual_effort=unverified",
        "requested_model",
        "requested_effort",
        "verdict",
        "recheck",
    ):
        assert requirement in text


def test_codex_review_provider_isolation() -> None:
    text = _codex_review_reference()
    assert _provider_leaks(text.replace("collaboration.spawn_agent", "")) == []
    codex = _section(SKILL_INDEX, "Codex actions")
    antigravity = _section(SKILL_INDEX, "Antigravity actions")
    assert "codex-review.md" in codex
    assert "codex-review.md" not in antigravity
    assert "cross-vendor-review.md" in antigravity
    assert "strictly read-only" in text
    assert 'fork_turns="none"' in text


def _lifecycle_rows() -> dict[str, tuple[set[str], str]]:
    path = AGENTS_SKILLS / "apply-ticket/references/codex-lifecycle.md"
    rows = (line.split("|")[1:-1] for line in path.read_text().splitlines() if line.startswith("|"))
    return {
        action.strip(): (set(required.strip().split(", ")), outcome.strip())
        for action, required, outcome in rows
        if action.strip() not in {"Action", "---"}
    }


def _run_lifecycle(
    actions: list[str], evidence: dict[str, str], named_acs: tuple[str, ...] = ()
) -> list[str]:
    rows = _lifecycle_rows()
    observed = []
    for action in actions:
        requirements, outcome = rows[action]
        if "every named AC red and green" in requirements:
            requirements = (requirements - {"every named AC red and green"}) | {
                f"{name} {phase}" for name in named_acs for phase in ("red", "green")
            }
            if not named_acs:
                break
        if any(evidence.get(item) != "PASS" for item in requirements):
            break
        evidence[outcome] = "PASS"
        observed.append(outcome)
    return observed


def _resume_lifecycle(saved: dict[str, str], current: dict[str, str]) -> set[str]:
    return {
        outcome
        for action, (inputs, outcome) in _lifecycle_rows().items()
        if action.startswith("invalidate ")
        and any(key not in saved or saved.get(key) != current.get(key) for key in inputs)
    }


def test_codex_lifecycle_plan_gate() -> None:
    evidence = {"current plan PASS": "PASS", "required owner approval": "PASS"}
    assert _run_lifecycle(["plan"], evidence.copy()) == ["plan approved"]
    for approval in ("FAIL", "STALE", "UNKNOWN"):
        changed = evidence | {"required owner approval": approval}
        assert _run_lifecycle(["plan", "start isolated"], changed) == []
        assert _run_lifecycle(["plan", "start fast-track"], changed) == []
    assert _run_lifecycle(["plan"], {"required owner approval": "PASS"}) == []


def test_codex_lifecycle_builder_gate() -> None:
    evidence = dict.fromkeys(
        (
            "current plan PASS",
            "required owner approval",
            "cited requirements",
            "state",
            "worktree",
            "manifest",
        ),
        "PASS",
    )
    tiny = dict.fromkeys(
        ("low risk", "non-UI", "at most 3 ACs", "at most 2 modules", "fast model or tiny edits"),
        "PASS",
    )
    assert _run_lifecycle(["plan", "start isolated"], evidence.copy()) == [
        "plan approved",
        "builder started",
    ]
    assert _run_lifecycle(["plan", "start fast-track"], evidence | tiny) == [
        "plan approved",
        "builder started",
    ]
    for key in tiny:
        assert _run_lifecycle(["plan", "start fast-track"], evidence | tiny | {key: "FAIL"}) == [
            "plan approved"
        ]
    for action in ("start isolated", "start fast-track"):
        assert _run_lifecycle([action], evidence | tiny) == []
        assert _run_lifecycle([action], evidence | tiny | {"plan approved": "STALE"}) == []
    assert _run_lifecycle(["plan", "start isolated", "finish build"], evidence.copy()) == [
        "plan approved",
        "builder started",
    ]
    named_acs = ("test_plan_gate", "test_build_gate")
    runs = {f"{name} {phase}": "PASS" for name in named_acs for phase in ("red", "green")}
    completed = {"coverage": "PASS", "builder provenance": "PASS"}
    actions = ["plan", "start isolated", "finish build"]
    assert _run_lifecycle(actions, evidence | completed | runs, named_acs) == [
        "plan approved",
        "builder started",
        "build complete",
    ]
    for key in runs | completed:
        remaining = evidence | completed | runs
        del remaining[key]
        assert _run_lifecycle(actions, remaining, named_acs) == ["plan approved", "builder started"]


def test_codex_lifecycle_resume_invalidation() -> None:
    saved = dict.fromkeys(
        (
            "plan digest",
            "requirements digest",
            "routing labels",
            "issue scope digest",
            "model tier",
            "approval",
            "manifest",
            "revision",
            "diff digest",
            "AC digest",
            "review routing",
        ),
        "old",
    )
    assert _resume_lifecycle(saved, saved.copy()) == set()
    assert _resume_lifecycle(saved | {"status": "todo"}, saved | {"status": "in-progress"}) == set()
    for key in (
        "plan digest",
        "requirements digest",
        "routing labels",
        "issue scope digest",
        "model tier",
        "approval",
        "manifest",
    ):
        assert _resume_lifecycle(saved, saved | {key: "new"}) == {
            "plan and downstream",
            "review checks acceptance",
        }
    for key in ("revision", "diff digest", "AC digest", "review routing"):
        assert _resume_lifecycle(saved, saved | {key: "new"}) == {"review checks acceptance"}
    assert _resume_lifecycle(saved, {}) == {"plan and downstream", "review checks acceptance"}


def test_codex_lifecycle_publication_gate() -> None:
    complete = dict.fromkeys(
        (
            "plan approved",
            "build complete",
            "current checks PASS",
            "current review PASS",
            "both provider smokes PASS",
            "rollout safeguards PASS",
            "draft only",
            "non-UI",
        ),
        "PASS",
    )
    actions = ["start issue", "push non-UI", "create draft", "review issue", "report next"]
    assert _run_lifecycle(actions, complete.copy()) == [
        "status:in-progress",
        "pushed",
        "draft created",
        "status:in-review",
        "next-ticket report",
    ]
    for key in (
        "current checks PASS",
        "current review PASS",
        "both provider smokes PASS",
        "rollout safeguards PASS",
        "draft only",
    ):
        assert _run_lifecycle(actions, complete | {key: "FAIL"}) == ["status:in-progress"]
    ui = complete | {"non-UI": "FAIL", "human acceptance": "PASS", "UI pilot complete": "PASS"}
    assert _run_lifecycle(["start issue", "push UI"], ui.copy()) == ["status:in-progress", "pushed"]
    for key in ("human acceptance", "UI pilot complete"):
        assert _run_lifecycle(["start issue", "push UI"], ui | {key: "STALE"}) == [
            "status:in-progress"
        ]
    assert _run_lifecycle(["review issue"], complete.copy()) == []


def test_codex_lifecycle_review_mode() -> None:
    complete = dict.fromkeys(
        (
            "merge only",
            "current checks PASS",
            "current review PASS",
            "both provider smokes PASS",
            "rollout safeguards PASS",
            "applicable acceptance",
            "draft preserved",
            "non-UI",
        ),
        "PASS",
    )
    assert _run_lifecycle(
        ["review non-UI", "review summary", "report review next"], complete.copy()
    ) == ["review pushed", "summary posted", "next-ticket report"]
    for key in complete:
        assert _run_lifecycle(["review non-UI"], complete | {key: "UNKNOWN"}) == []
    ui = complete | {"non-UI": "FAIL", "UI pilot complete": "PASS", "human acceptance": "PASS"}
    assert _run_lifecycle(["review UI"], ui.copy()) == ["review pushed"]
    assert _run_lifecycle(["review UI"], ui | {"UI pilot complete": "FAIL"}) == []
    assert (
        "codex-lifecycle.md"
        in (AGENTS_SKILLS / "apply-ticket/references/review-mode.md").read_text()
    )


PILOT_RECORD = AGENTS_SKILLS / "apply-ticket/references/codex-ui-pilot.md"
# What ADR-0035's *Pilot check* asks for. A row dropped from the record blocks delivery too.
PILOT_CHECKS = {
    "Fresh worktree opens populated History",
    "Expired session blocks approval and recovers",
    "Change request hands the slot over without leaks",
    "First worktree rejoins with fresh screenshots",
    "Cancellation keeps the queue order",
    "Killed controller is recovered in order",
    "External stack and shared database stay untouched",
    "Owner used each window without a terminal or sign-in",
}


def _pilot_rows(record: str, heading: str) -> dict[str, list[str]]:
    body = record.split(f"## {heading}\n", 1)[-1].split("\n## ", 1)[0]
    rows = [
        [cell.strip() for cell in line.split("|")[1:-1]]
        for line in body.splitlines()
        if line.startswith("|")
    ]
    return {name: cells for name, *cells in rows[2:]}


def _pilot_result(record: str) -> str:
    """The `UI pilot complete` evidence: PASS only for a complete record that says `enabled`."""
    summary = {name: cells[0] for name, cells in _pilot_rows(record, "Status").items()}
    checks = _pilot_rows(record, "Checks")
    blockers = _pilot_rows(record, "Compatibility blockers")
    complete = (
        summary.get("UI delivery") == "enabled"
        and re.fullmatch(r"[0-9a-f]{40}", summary.get("Revision", "")) is not None
        and re.fullmatch(r"\d{4}-\d\d-\d\d", summary.get("Run date", "")) is not None
        and re.fullmatch(r"yes, \d{4}-\d\d-\d\d", summary.get("Owner confirmation", "")) is not None
        and checks.keys() == PILOT_CHECKS
        and all(cells[0] == "PASS" for cells in checks.values())
        and bool(blockers)
        and all(cells[0] == "resolved" for cells in blockers.values())
    )
    return "PASS" if complete else "FAIL"


def _completed_pilot(record: str) -> str:
    """The committed record, filled in as a passed and confirmed pilot would be."""
    for name, value in {
        "UI delivery": "enabled",
        "Revision": "a" * 40,
        "Run date": "2026-12-24",
        "Owner confirmation": "yes, 2026-12-24",
        **dict.fromkeys(PILOT_CHECKS, "PASS"),
        **dict.fromkeys(_pilot_rows(record, "Compatibility blockers"), "resolved"),
    }.items():
        record = _with_pilot_value(record, name, value)
    return record


def _with_pilot_value(record: str, name: str, value: str) -> str:
    changed, count = re.subn(
        rf"^\| {re.escape(name)} \| [^|]+ \|", f"| {name} | {value} |", record, flags=re.M
    )
    assert count == 1, name
    return changed


def _pilot_allows_ui(record: str) -> bool:
    evidence = {
        item: "PASS" for action in ("push UI", "review UI") for item in _lifecycle_rows()[action][0]
    } | {"UI pilot complete": _pilot_result(record)}
    observed = [_run_lifecycle([action], evidence.copy()) for action in ("push UI", "review UI")]
    assert observed in ([["pushed"], ["review pushed"]], [[], []])
    return bool(observed[0])


def test_codex_ui_pilot_record_gates_delivery() -> None:
    assert PILOT_RECORD.is_file(), "the pilot record is missing"
    record = PILOT_RECORD.read_text()
    assert _pilot_rows(record, "Checks").keys() == PILOT_CHECKS
    # `enabled` may be written only over a complete record, so the two always agree.
    says_enabled = _pilot_rows(record, "Status")["UI delivery"][0] == "enabled"
    assert _pilot_allows_ui(record) == says_enabled

    completed = _completed_pilot(record)
    assert _pilot_allows_ui(completed)
    blocker = next(iter(_pilot_rows(record, "Compatibility blockers")))
    for name, value in (
        ("UI delivery", "disabled"),
        ("Revision", "none"),
        ("Run date", "none"),
        ("Owner confirmation", "none"),
        ("Owner confirmation", "no, 2026-12-24"),
        (blocker, "open"),
        *((check, result) for check in PILOT_CHECKS for result in ("FAIL", "NOT RUN")),
    ):
        assert not _pilot_allows_ui(_with_pilot_value(completed, name, value)), (name, value)
    dropped = re.sub(r"^\| Killed controller .*\n", "", completed, flags=re.M)
    assert not _pilot_allows_ui(dropped)


def test_codex_ui_pilot_is_read_from_its_record_by_codex_only() -> None:
    lifecycle = (PILOT_RECORD.parent / "codex-lifecycle.md").read_text()
    assert "`UI pilot complete` is PASS only when" in lifecycle
    assert "(codex-ui-pilot.md)" in lifecycle
    assert _provider_leaks(PILOT_RECORD.read_text()) == []
    others = [
        path
        for path in _instruction_files()
        if "codex-ui-pilot" in path.read_text() and path.name != "codex-lifecycle.md"
    ]
    assert others == []


def test_codex_automatic_review_limits() -> None:
    refs = AGENTS_SKILLS / "apply-ticket/references"
    policy = (refs / "codex-review.md").read_text()
    assert "## Automatic round limits" in policy
    for condition, action in (
        ("First or second round", "Launch"),
        ("Third round after a valid new HIGH in round two and its fix", "Verify"),
        ("Any other third round or any fourth round", "Escalate"),
    ):
        assert f"| {condition} | {action} |" in policy
    for name in ("codex-lifecycle.md", "review-mode.md"):
        assert "codex-review.md#automatic-round-limits" in (refs / name).read_text()
    assert "make codex-worktree issue=<n>" in (refs / "worktree-setup.md").read_text()


def test_codex_review_reservations_survive_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.codex_review_round.prepare", lambda *args: tmp_path)
    from scripts.codex_review_round import main

    state = tmp_path / "state.md"
    state.write_text("phase=B done")
    from tests.ops.test_codex_repair import record

    with pytest.raises(SystemExit):
        main([str(state), "delivery", "not a digest"])
    for step in ("plan", "delivery", "feedback"):
        assert main([str(state), step, "a"]) == 0
        if step != "plan":
            record(state, "combined", step)
        assert main([str(state), step, "b"]) == 0
        assert main([str(state), step, "c"]) == 1
        high = [str(state), step, "c", "--fixed-new-high", "finding-7"]
        if step == "plan":
            assert main(high) == 1
        else:
            assert main([str(state), step, "b", "--fixed-new-high", "finding-7"]) == 1
            assert main(high) == 1
            with state.open("a") as out:
                out.write(f"review-fixed {step} 2 b new HIGH finding-7 c\n")
            assert main(high) == 1
            record(state, "combined", step, 2)
            assert main(high) == 0
            assert main([str(state), step, "d", "--fixed-new-high", "finding-8"]) == 1
    assert state.read_text().startswith("phase=B done\n")
    assert state.read_text().count("review-round ") == 8
    with state.open("a") as out:
        out.write("review-round delivery invalid\n")
    assert main([str(state), "delivery", "e"]) == 1


DESIGN_SCREEN_SKILL = AGENTS_SKILLS / "design-screen/SKILL.md"


def test_codex_design_options_gate() -> None:
    text = DESIGN_SCREEN_SKILL.read_text()
    options = text.split("4. **HUMAN GATE", 1)[1].split("5. **Finalize mock", 1)[0]
    for requirement in (
        "Codex only",
        "inline",
        "stable IDs",
        "visible browser",
        "Combine or tweak",
        "re-run step 3",
        "explicit option selection",
    ):
        assert requirement in options
    assert "Antigravity only" in options


def test_codex_design_final_gate() -> None:
    text = DESIGN_SCREEN_SKILL.read_text()
    final = text.split("5. **Finalize mock", 1)[1].split("7. **Record & Ship", 1)[0]
    for requirement in (
        "owner's chosen option",
        "default, empty, loading",
        "error, edge cases",
        "long text",
        "Codex only",
        "representative sample content",
        "recompile Studio CSS",
        "inline",
        "visible browser",
        "Approve",
        "Request changes",
        "re-run step 5",
        "separate explicit approval",
    ):
        assert requirement in final


def test_codex_design_evidence_blocks_gate() -> None:
    text = DESIGN_SCREEN_SKILL.read_text()
    audit = text.split("3. **Self-audit", 1)[1].split("4. **HUMAN GATE", 1)[0]
    for requirement in (
        "Codex only",
        "every visible",
        "SVG",
        "computed styles",
        "make design-studio-css",
        "after every mock edit",
        "fallback stylesheet",
        "compilation fails",
        "390\u00d7844",
        "1440\u00d7900",
        "trainer-dark",
        "trainer-light",
        "44 px",
        "zero requests leaving",
        "zero console errors",
        "4xx/5xx",
        "critic PASS",
        "block the gate",
    ):
        assert requirement in audit
    definition = tomllib.loads((ROOT / ".codex/agents/design-critic.toml").read_text())
    canonical = _body(AGENTS_AGENTS / "design-critic.md").strip()
    checklist = canonical.split("Check exactly these eleven items", 1)[1]
    assert checklist in definition["developer_instructions"]
    assert "read-only file inspection" in definition["developer_instructions"]
    assert "Never edit files or run mutating commands" in definition["developer_instructions"]
    assert definition["sandbox_mode"] == "read-only"


def test_codex_design_mock_review_lifecycle() -> None:
    text = DESIGN_SCREEN_SKILL.read_text()
    for requirement in (
        "independent port",
        "make design-studio port=",
        "/health",
        "checkout root",
        "no application login",
        "live role inventory",
        "clean checkout",
        "linked worktree",
        "stop only",
        "chosen option ID",
    ):
        assert requirement in text
    assert "<slug>-options.html` committed as design history" in text


def test_codex_review_packets_are_complete_and_role_scoped(tmp_path: Path) -> None:
    from hashlib import sha256

    from scripts.codex_review_round import main

    state = tmp_path / "state.md"
    state.write_text("")
    plan = b"Plan including binding excerpts"
    digest = sha256(plan).hexdigest()
    (tmp_path / "plan.md").write_bytes(plan)
    assert main([str(state), "plan", digest]) == 1
    assert not state.read_text()
    (tmp_path / "issue.md").write_text(" ")
    assert main([str(state), "plan", digest]) == 1
    (tmp_path / "issue.md").write_text("original issue")
    assert main([str(state), "plan", "dead"]) == 1
    assert main([str(state), "plan", digest]) == 0
    packet = tmp_path / "review-plan-1"
    assert (packet / "plan.md").read_bytes() == plan
    assert (packet / "issue.md").read_text() == "original issue"
    assert not (packet / "state.md").exists()


def test_codex_delivery_packet_rejects_stale_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import codex_review_round as rounds

    monkeypatch.chdir(tmp_path)
    rounds.git("init", "-q")
    commit = (
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
    )
    rounds.git(*commit, "base", "--allow-empty")
    rounds.git("update-ref", "refs/remotes/origin/main", "HEAD")
    (tmp_path / "example").write_text("change")
    rounds.git("add", "example")
    rounds.git(*commit, "change")
    head = rounds.git("rev-parse", "HEAD").decode().strip()
    patch = rounds.git("diff", "origin/main...HEAD")
    state = tmp_path / "state.md"
    state.write_text("private decisions")
    (tmp_path / "acs.md").write_text("criteria")
    diff = tmp_path / "diff.patch"
    diff.write_text("stale")
    assert rounds.main([str(state), "delivery", head]) == 1
    diff.write_bytes(patch)
    assert rounds.main([str(state), "delivery", "dead"]) == 1
    assert rounds.main([str(state), "delivery", head]) == 0
    packet = tmp_path / "review-delivery-1"
    assert (packet / "diff.patch").read_bytes() == patch
    assert (packet / "acs.md").read_text() == "criteria"
    assert not (packet / "plan.md").exists()
    assert not (packet / "state.md").exists()


def test_codex_bounded_handoffs_preserve_independence() -> None:
    policy = _codex_review_reference()
    assert "issue.md" in policy
    assert "diff only" in policy
    assert 'fork_turns="none"' in policy
    for role in ("plan-critic", "ac-skeptic", "code-reviewer"):
        rules = tomllib.loads((ROOT / ".codex/agents" / f"{role}.toml").read_text())
        assert "review packet" in rules["developer_instructions"]
    routing = _section(SKILL_INDEX, "Codex actions")
    assert "timeout_ms=600000" in routing
    assert "followup_task" in routing
    assert ".venv/bin/python -m scripts.codex_verify" in routing


SPECIALIST_SKILLS = (
    "add-decision",
    "add-endpoint",
    "add-mcp-tool",
    "add-sport",
    "coverage",
    "tune-prompt",
    "research-knowledge",
    "stage-knowledge",
)
SPECIALIST_PROVIDER_ACTIONS = {
    "add-sport": "parallel drafting",
    "research-knowledge": "web search",
    "stage-knowledge": "scratch manifest write",
}
SPECIALIST_PROVIDER_ONLY_TOOLS = (
    "invoke_subagent",
    "run_workflow",
    "search_web",
    "write_file",
    "collaboration.spawn_agent",
    "request_user_input_async",
)


def _specialist_tool_mapping(section: str) -> dict[tuple[str, str], str]:
    """Parse `### Specialist tool mapping` rows: `(skill, action) -> mapping`."""
    if "\n### Specialist tool mapping\n" not in section:
        return {}
    block = section.split("\n### Specialist tool mapping\n", 1)[1].split("\n### ", 1)[0]
    mapping: dict[tuple[str, str], str] = {}
    for line in block.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 3 or cells[0] == "Skill" or cells[0].startswith("---"):
            continue
        mapping[(cells[0].strip("`"), cells[1])] = cells[2]
    return mapping


def _specialist_matrix(
    provider: str,
    skill_texts: dict[str, str] | None = None,
    mapping: dict[tuple[str, str], str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    section = _section(SKILL_INDEX, PROVIDER_SECTIONS[provider])
    resolved_mapping = _specialist_tool_mapping(section) if mapping is None else mapping
    paths: dict[str, str] = {}
    errors: list[str] = []
    for skill in SPECIALIST_SKILLS:
        text = (
            (AGENTS_SKILLS / skill / "SKILL.md").read_text()
            if skill_texts is None
            else skill_texts[skill]
        )
        leaked = [tool for tool in SPECIALIST_PROVIDER_ONLY_TOOLS if tool in text]
        if leaked:
            errors.append(f"{skill}: unmapped provider-only tool(s): {', '.join(leaked)}")
        if skill in SPECIALIST_PROVIDER_ACTIONS:
            action = SPECIALIST_PROVIDER_ACTIONS[skill]
            key = (skill, action)
            if key not in resolved_mapping:
                errors.append(f"{skill}: missing {provider} mapping for '{action}'")
            else:
                paths[skill] = resolved_mapping[key]
        else:
            paths[skill] = "shared workflow (no provider-only tool)"
    return paths, errors


def test_codex_specialist_matrix_maps_all_eight_skills() -> None:
    paths, errors = _specialist_matrix("codex")
    assert errors == []
    assert set(paths) == set(SPECIALIST_SKILLS)
    assert len(paths) == 8
    assert "collaboration.spawn_agent" in paths["add-sport"]
    assert "Codex web search" in paths["research-knowledge"]
    assert "temp directory outside the repository" in paths["stage-knowledge"]
    for skill in SPECIALIST_PROVIDER_ACTIONS:
        text = (AGENTS_SKILLS / skill / "SKILL.md").read_text()
        assert "../README.md#execution-gates" in text


def test_codex_specialist_matrix_fails_on_unmapped_provider_action() -> None:
    base_texts = {
        skill: (AGENTS_SKILLS / skill / "SKILL.md").read_text() for skill in SPECIALIST_SKILLS
    }
    leaked_texts = base_texts | {
        "add-decision": base_texts["add-decision"] + "\nUse `invoke_subagent`.\n"
    }
    _, leak_errors = _specialist_matrix("codex", skill_texts=leaked_texts)
    assert any("add-decision" in err and "invoke_subagent" in err for err in leak_errors)

    codex_section = _section(SKILL_INDEX, PROVIDER_SECTIONS["codex"])
    incomplete_mapping = _specialist_tool_mapping(codex_section)
    assert incomplete_mapping, "Codex specialist tool mapping table is missing"
    incomplete_mapping.pop(("research-knowledge", "web search"), None)
    _, missing_errors = _specialist_matrix(
        "codex", skill_texts=base_texts, mapping=incomplete_mapping
    )
    assert any("research-knowledge" in err and "web search" in err for err in missing_errors)


def test_codex_specialist_dry_runs_preserve_safeguards() -> None:
    tune = (AGENTS_SKILLS / "tune-prompt/SKILL.md").read_text()
    assert "explicitly invokes /tune-prompt" in tune
    assert "cost money" in tune.lower()
    assert "cost cents" in tune.lower()

    research = (AGENTS_SKILLS / "research-knowledge/SKILL.md").read_text()
    assert "Europe PMC" in research
    assert "No paid model call" in research
    assert "Never upload" in research
    assert "Write no file" in research

    stage = (AGENTS_SKILLS / "stage-knowledge/SKILL.md").read_text()
    assert "owner approved" in stage
    assert "`proposed`" in stage
    assert "Never read a file's bytes" in stage
    assert "No paid model call" in stage
    assert "out of git" in stage


def test_codex_specialist_antigravity_preserves_original_tools() -> None:
    paths, errors = _specialist_matrix("antigravity")
    assert errors == []
    assert "invoke_subagent" in paths["add-sport"]
    assert "run_workflow" in paths["add-sport"]
    assert "search_web" in paths["research-knowledge"]
    assert "write_file" in paths["stage-knowledge"]


def test_codex_bounded_reads() -> None:
    lifecycle = (AGENTS_DIR / "skills/apply-ticket/references/codex-lifecycle.md").read_text()
    for phrase in (
        "8,000 characters",
        "omitted ranges",
        "identical permissions",
        "Return to sandboxed reads",
        "three-attempt",
        "individual red and green",
    ):
        assert phrase in lifecycle


@pytest.mark.parametrize(
    ("pause", "action"),
    [
        ("failed AC", "resume the same available builder"),
        ("reserved pair", "wait for both verdicts"),
        ("owner question", "wait for an explicit answer"),
        ("live UI", "retain resources until release is authorized"),
        ("legacy state", "reconstruct from state and plan"),
        ("issue body", "repeat Phase A"),
        ("cited requirements", "repeat Phase A"),
        ("revision", "repeat affected checks"),
        ("status-only", "keep current evidence"),
    ],
)
def test_codex_pause_actions(pause: str, action: str) -> None:
    lifecycle = (AGENTS_DIR / "skills/apply-ticket/references/codex-lifecycle.md").read_text()
    required, _ = _lifecycle_rows()[pause]
    ready = dict.fromkeys(required, "PASS")
    assert _run_lifecycle([pause], ready.copy()) == [action]
    for missing in required:
        assert _run_lifecycle([pause], ready | {missing: "UNKNOWN"}) == []
    assert "Missing or contradictory proof blocks" in lifecycle


def test_review_gate_preserves_commit_and_publication_order() -> None:
    ticket = (AGENTS_SKILLS / "apply-ticket/SKILL.md").read_text()
    acceptance = (AGENTS_SKILLS / "apply-ticket/references/ui-acceptance.md").read_text()
    standalone = (AGENTS_SKILLS / "implement-design/SKILL.md").read_text()
    # A ticket's approval covers one revision: settle it, approve it, verify it, then publish.
    gate = ticket.index("11. **")
    rereview = ticket.index("12. **Re-review", gate)
    finish = ticket.index("13. **", rereview)
    step = ticket[gate:rereview]
    order = ["git rebase origin/main", "`make check`", "last commit", "start the handoff"]
    positions = [step.index(text) for text in order]
    assert positions == sorted(positions)
    assert "repeat step 11" in ticket[rereview:finish]
    verify = ticket.index("--verify-approval <path-to-approval.json>")
    assert finish < verify < ticket.index("git push -u origin", finish)
    # Standalone work is approved before its commit.
    assert standalone.index("approval.json") < standalone.index("**Do not commit**")
    # Later steps edit tracked files, which would void an approval given before them.
    codex = standalone.split("\n6. **", 1)[1].split("- **Codex:**", 1)[1].split("\n", 1)[0]
    settle = codex.index("finish steps 8 and 9 first")
    assert settle < codex.index("Complete the shared live handoff")
    assert "Codex commits and rebases first" in standalone
    for text in ("Evidence ready", "Approve", "Request changes", "release", "revision"):
        assert text in acceptance


BOTH_APPLY_TICKET_SKILLS = pytest.mark.parametrize(
    "skills", [CLAUDE_SKILLS, AGENTS_SKILLS], ids=["claude", "agents"]
)


def _ticket_step(skills: Path, number: int) -> str:
    """One numbered step of `apply-ticket`, up to the next step or section, on single spaces."""
    text = (skills / "apply-ticket/SKILL.md").read_text()
    step = re.search(rf"^{number}\. \*\*.*?(?=^\d+\. \*\*|^## |\Z)", text, re.M | re.S)
    assert step, f"no step {number}"
    return " ".join(step.group().split())


def _bullet(path: Path, title: str) -> str:
    """The top-level `- **<title>` bullet of a file with its nested lines, on single spaces."""
    bullet = re.search(rf"^- \*\*{title}.*?(?=^\S|\Z)", path.read_text(), re.M | re.S)
    assert bullet, f"no {title} bullet in {path}"
    return " ".join(bullet.group().split())


def _assert_in_order(text: str, *parts: str) -> None:
    """Each part appears after the one before it."""
    position = 0
    for part in parts:
        found = text.find(part, position)
        assert found >= 0, f"{part!r} is missing or out of order"
        position = found + len(part)


@BOTH_APPLY_TICKET_SKILLS
def test_apply_ticket_plans_a_real_run_and_runs_it_before_review(skills: Path) -> None:
    plan = _ticket_step(skills, 4)
    # The line is part of the plan before the plan is posted.
    _assert_in_order(
        plan,
        "`Real run: <command, expected result, paths it exercises>`",
        "`Real run: none — <reason>`",
        "gh issue comment",
    )
    required = plan.split("Required when", 1)[1].split("gh issue comment", 1)[0]
    for trigger in ("tooling", "browser", "Docker", "ports", "network", "non-test database"):
        assert trigger in required
    # A run that needs an owner-only permission keeps its own gate.
    for owner_only in ("production", "release", "paid model calls"):
        assert owner_only in required
    reviewer = "spawn **one** `ac-skeptic`" if skills == CLAUDE_SKILLS else "automated review:"
    _assert_in_order(
        _ticket_step(skills, 10),
        "**Real run first**",
        "committed code",
        "before any reviewer",
        "evidence",
        "diff.patch",
        reviewer,
    )


def test_claude_reviews_the_code_before_the_acceptance_gate() -> None:
    review, gate = _ticket_step(CLAUDE_SKILLS, 11), _ticket_step(CLAUDE_SKILLS, 12)
    assert "HUMAN GATE" not in review
    # The marker is the commit that already holds the review's fixes.
    _assert_in_order(review, "`/code-review medium`", "commit", "`reviewed=<commit>`", "`state.md`")
    _assert_in_order(gate, "**HUMAN GATE (acceptance)**", "**UI tickets only**", "ui-acceptance.md")
    description = _frontmatter(CLAUDE_SKILLS / "apply-ticket/SKILL.md")["description"]
    _assert_in_order(description, "automated review", "acceptance gate", "draft pull request")

    acceptance = CLAUDE_SKILLS / "apply-ticket/references/ui-acceptance.md"
    text = acceptance.read_text()
    assert re.findall(r"step (\d+)", text.split("\n- **", 1)[0]) == ["12", "12"]
    loop = _bullet(acceptance, "Loop")
    _assert_in_order(loop, "Fail, Blocked or Request changes", "commit", "re-verify every AC")
    _assert_in_order(
        loop, "re-verify every AC", "fresh evidence", "real run", "run this gate again"
    )
    assert "Don't repeat `ac-skeptic` or `/code-review`" in loop
    passed = _bullet(acceptance, "After Pass")
    _assert_in_order(
        passed,
        "code changed since `reviewed=`",
        "`/code-review medium` once more",
        "changed paths",
        "returns to this gate",
        "once per ticket",
        "not re-reviewed",
    )
    assert text.index("- **Loop") < text.index("- **After Pass")


@BOTH_APPLY_TICKET_SKILLS
def test_apply_ticket_states_evidence_reuse_and_fix_commits(skills: Path) -> None:
    verify, finish = _ticket_step(skills, 10), _ticket_step(skills, 13)
    _assert_in_order(
        verify,
        "output",
        "the commit it ran on",
        "Repeat it only when",
        "`git diff <that commit>..HEAD -- <its paths>`",
        "not empty",
    )
    assert "Commit each review fix before the next review starts" in verify
    # The rebase can change the run's paths, so the check comes after it and before publication.
    _assert_in_order(finish, "git rebase origin/main", "real run", "`make check`", "git push -u")
    _assert_in_order(finish, "after the last code change", "only exception", "real run", "step 10")
    reference = " ".join((skills / "apply-ticket/references/real-run.md").read_text().split())
    for rule in ("git diff <that commit>..HEAD -- <its paths>", "rebase", "shut", "failure path"):
        assert rule in reference


def test_claude_enters_a_ticket_worktree_wherever_it_lives() -> None:
    step = _ticket_step(CLAUDE_SKILLS, 2)
    _assert_in_order(
        step,
        "`make worktree-prune`",
        "`git worktree list --porcelain`",
        "`<area>/<n>-",
        "`.worktrees/ai-trainer-<n>`",
        "ask the owner once",
        "session is closed",
        "`EnterWorktree`",
        "Only when there is none",
        "`make worktree issue=<n>`",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_a_ticket_without_ui_or_real_run_gains_no_step(skills: Path) -> None:
    text = (skills / "apply-ticket/SKILL.md").read_text()
    numbers = [int(number) for number in re.findall(r"^(\d+)\. \*\*", text, re.M)]
    assert numbers == list(range(1, 14))
    # The run and its reference file both hang on the plan line.
    condition = "**Real run first**, only when the plan's `Real run:` line names a command"
    _assert_in_order(_ticket_step(skills, 10), condition, "references/real-run.md")
    assert text.count("references/real-run.md") == 1
    gate = 12 if skills == CLAUDE_SKILLS else 11
    _assert_in_order(
        _ticket_step(skills, gate), "UI tickets only", "Non-UI tickets", "skip this gate"
    )
    if skills == CLAUDE_SKILLS:
        # Only the gate reads the reviewed commit, so only a UI ticket records it.
        assert "For a UI ticket only, once the fixes are committed, append `reviewed=" in text
        assert text.count("`reviewed=") == 1
        # The second review hangs on the gate, and is described only in the file a UI ticket reads.
        assert "`/code-review medium` once more" not in text
        assert text.count("After Pass") == 1
        _assert_in_order(_ticket_step(skills, gate), "After Pass", "Non-UI tickets")


def test_claude_reports_a_worktree_prune_does_not_manage() -> None:
    cleanup = CLAUDE_SKILLS / "apply-ticket/references/worktree-cleanup.md"
    _assert_in_order(
        " ".join(cleanup.read_text().split()),
        "`make worktree-prune`",
        "without a ticket number",
        "prints no line",
        "the folder, `ai_trainer_wt<n>`, `ai_trainer_wt<n>_test` and the branch",
    )


def test_claude_finds_a_detached_ticket_worktree() -> None:
    # `git worktree list --porcelain` prints no branch line during a stopped rebase.
    _assert_in_order(
        _ticket_step(CLAUDE_SKILLS, 2),
        "`git worktree list --porcelain`",
        "or whose folder is named `ai-trainer-<n>`",
        "`detached`",
        "`git status`",
        "Only when there is none",
    )


def test_a_shared_stack_real_run_names_each_providers_procedure() -> None:
    reference = AGENTS_SKILLS / "apply-ticket/references/real-run.md"
    _assert_in_order(
        " ".join(reference.read_text().split()),
        "**Codex:**",
        "review-queue acquire",
        "docs/COMMANDS.md",
        "**Antigravity:**",
        "`make stack-owner`",
        "shut down cleanly",
        "release the reservation",
    )
    assert "## Reserve shared live review resources" in (ROOT / "docs/COMMANDS.md").read_text()


@BOTH_APPLY_TICKET_SKILLS
def test_review_mode_repeats_a_real_run_whose_paths_changed(skills: Path) -> None:
    review = " ".join((skills / "apply-ticket/references/review-mode.md").read_text().split())
    _assert_in_order(
        review,
        "merge origin/main",
        "repeat the plan's real run if its paths changed",
        "real-run.md",
        "**one** summary comment",
        "the real run's new commit and output, if it was repeated",
    )


def test_code_left_without_a_second_review_reaches_the_pr() -> None:
    passed = _bullet(CLAUDE_SKILLS / "apply-ticket/references/ui-acceptance.md", "After Pass")
    _assert_in_order(passed, "once per ticket", "`not-re-reviewed=<paths>`", "`state.md`")
    _assert_in_order(
        _ticket_step(CLAUDE_SKILLS, 13), "gh pr create", "`not-re-reviewed=`", "`Closes #<n>`"
    )


def test_claude_gate_opens_the_app_and_screenshots_before_asking() -> None:
    acceptance = CLAUDE_SKILLS / "apply-ticket/references/ui-acceptance.md"
    show = " ".join(_bullet(acceptance, "Show it").split())
    _assert_in_order(show, "before asking", "open=1`", "background task", "signed-in window")
    _assert_in_order(show, "Screenshots", "`open ", "parity/index.html`")
    text = acceptance.read_text()
    assert text.index("- **Screenshots") < text.index("- **Show it") < text.index("- **Ask")


def test_codex_handoff_documents_every_option_and_only_real_ones() -> None:
    acceptance = (AGENTS_SKILLS / "apply-ticket/references/ui-acceptance.md").read_text()
    handoff = acceptance.split("## Codex live handoff", 1)[1].split("\n## ", 1)[0]
    commands = (ROOT / "docs/COMMANDS.md").read_text()
    reference = commands.split("## Hand off a populated History review in Codex", 1)[1]
    reference = reference.split("\n## ", 1)[0]
    options = {option for action in build_parser()._actions for option in action.option_strings} - {
        "-h",
        "--help",
    }
    documented = {
        name: set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", text))
        for name, text in (("handoff", handoff), ("reference", reference))
    }
    assert documented["reference"] >= options
    # `--verify-approval` is a publication step, so the ticket skill owns it.
    assert documented["handoff"] >= options - {"--verify-approval"}
    for flags in documented.values():
        # `--no-up` belongs to Compose.
        assert flags - options <= {"--no-up"}


def test_codex_handoff_examples_are_accepted() -> None:
    """Each documented command passes the controller's own option checks."""
    commands = (ROOT / "docs/COMMANDS.md").read_text().replace("\\\n", " ")
    examples = re.findall(r"(?m)^uv run python -m scripts\.codex_review_browser (.+)$", commands)
    handoff = (AGENTS_SKILLS / "apply-ticket/references/ui-acceptance.md").read_text()
    examples += re.findall(r"(?m)^   \| [^|]+ \| `(--[^`]+)` \|$", handoff)
    examples = [example for example in examples if "--verify-approval" not in example]
    assert len(examples) >= 7
    for example in examples:
        args = build_parser().parse_args(shlex.split(example))
        parse_options(args).check_edges(args.also)


def test_antigravity_handoff_owns_its_sections() -> None:
    acceptance = (AGENTS_SKILLS / "apply-ticket/references/ui-acceptance.md").read_text()
    headings = re.findall(r"(?m)^(#{2,3}) (\w+)", acceptance)
    top = [title for level, title in headings if level == "##"]
    assert top[-2:] == ["Codex", "Antigravity"]
    nested = [title for level, title in headings if level == "###"]
    assert nested == ["Stack", "Click", "Parity", "Show", "Ask"]


PLAN_CRITICS = (
    CLAUDE_AGENTS / "plan-critic.md",
    ROOT / ".codex/agents/plan-critic.toml",
    AGENTS_AGENTS / "plan-critic.md",
)
COST_FIELDS = (
    "`Cost: size <S|M|L>;",
    "code <n> new lines;",
    "tests <n> new lines;",
    "live runs <n>, <length each>;",
    "paid runs <n> calls, $<max USD>;",
    "owner pauses <n>;",
    "agent <n> min`",
    "the size is the issue's `size:` label",
)
COST_BUDGET = (
    "Budget: S 300 new code lines, M 800; at most one live run over 2 minutes. Helpers under"
    " `tests/` count as code; `test_*.py`, `conftest.py` and generated files don't."
)


def _critic_item(path: Path, title: str) -> str:
    """One of the critic's checklist items, up to the next one, on single spaces."""
    item = re.search(rf"^\d\. \*\*{title}\.\*\*.*?(?=^\d\. )", path.read_text(), re.M | re.S)
    assert item, f"no {title} item in {path}"
    return " ".join(item.group().split())


def _critic_size_item(path: Path) -> str:
    return _critic_item(path, "Size")


def _adr_plan_step() -> str:
    """ADR-0035's *Plan step*, on single spaces."""
    adr = (ROOT / "docs/adr/0035-parallel-agent-delivery.md").read_text()
    return " ".join(adr.split("**Plan step.**", 1)[1].split("**Phases", 1)[0].split())


@BOTH_APPLY_TICKET_SKILLS
def test_apply_ticket_plans_state_every_cost_field_before_posting(skills: Path) -> None:
    _assert_in_order(
        _ticket_step(skills, 4),
        *COST_FIELDS,
        "`Smaller version:`",
        "what it leaves out, ACs included",
        "own `Cost:` line within budget",
        "gh issue comment",
    )
    # The critic can only compare the size with a label it is given.
    assert "`size:` label" in _ticket_step(skills, 5)


def test_the_cost_budget_is_the_same_in_every_critic_and_the_adr() -> None:
    places = {str(path.relative_to(ROOT)): _critic_size_item(path) for path in PLAN_CRITICS}
    places["ADR-0035"] = _adr_plan_step()
    for skills in (CLAUDE_SKILLS, AGENTS_SKILLS):
        places[str(skills.relative_to(ROOT))] = _ticket_step(skills, 4)

    assert {name: text.count(COST_BUDGET) for name, text in places.items()} == dict.fromkeys(
        places, 1
    )


@pytest.mark.parametrize("critic", PLAN_CRITICS, ids=["claude", "codex", "antigravity"])
def test_plan_critic_fails_a_plan_without_cost_or_smaller_version(critic: Path) -> None:
    _assert_in_order(
        _critic_size_item(critic),
        "has a `Cost:` line",
        "size is the issue's `size:` label",
        "over budget",
        "`Smaller version:` paragraph",
        "own `Cost:` line within budget",
        "Either one missing is an ordinary FAIL",
        "another size",
        "smaller version over budget",
    )
    text = critic.read_text()
    assert "the issue body, its `size:` label, and the path" in text
    # The critic fails only what it can point at, so a missing line has to count as evidence.
    assert "or name the required line that is missing" in text
    assert "\n4 Size: ok | FAIL — <why> | FAIL (budget) — <what is over>\n" in text


@BOTH_APPLY_TICKET_SKILLS
def test_an_over_budget_plan_goes_straight_to_the_human_gate_with_both_versions(
    skills: Path,
) -> None:
    _assert_in_order(
        _ticket_step(skills, 5),
        "only failure is `4 Size: FAIL (budget)`",
        "step 6 without a retry",
        "second FAIL",
    )
    _assert_in_order(
        _ticket_step(skills, 6),
        "over budget",
        "Approve / Split / Request changes / Cancel",
        "both versions with their `Cost:` lines",
        "Approve accepts the full plan",
        "Request changes asks for the smaller version",
        "unless the owner names other changes",
        "take the ACs it leaves out off the issue",
        "step 5",
        "back to this gate, even after a PASS",
    )
    if skills == AGENTS_SKILLS:
        lifecycle = (skills / "apply-ticket/references/codex-lifecycle.md").read_text()
        for heading in ("Gate contract and local dry run", "Phase A"):
            section = lifecycle.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
            assert "or a budget-only failure" in section, heading
        # Codex allows two critic rounds, so a smaller version may have none left.
        limits = (skills / "apply-ticket/references/codex-review.md").read_text()
        assert (
            "smaller version chosen after two plan rounds goes straight to the plan gate" in limits
        )


def test_the_cost_budget_adds_no_critic_item_or_maintenance_step() -> None:
    titles = ["AC → test.", "Docs hold.", "Data safety.", "Size.", "No silent decision."]
    for critic in PLAN_CRITICS:
        assert _checklist_titles(critic) == titles, critic
    # `lightweight` and `hybrid` tickets post no plan, so they state no cost.
    for reference in (
        CLAUDE_SKILLS / "apply-ticket/references/harness-maintenance.md",
        AGENTS_SKILLS / "apply-ticket/references/harness-maintenance.md",
        AGENTS_SKILLS / "apply-ticket/references/codex-maintenance.md",
    ):
        assert "Cost:" not in reference.read_text(), reference


CONCURRENCY_RULE = (
    "`Concurrency: lock order <order against account deletion>; failure <who learns of it>;"
    " shutdown <what it does to the write>` when the plan has a background write (one that can"
    " outlive the request or turn that started it, or that a worker or scheduled job makes) or a"
    " write to a table with a cascading foreign key. Otherwise `Concurrency: n/a — <reason>`."
)
MODULE_SIZE_RULE = (
    "`Module size: <module> <lines now> → <lines after>, <what moves where>` for each `src/`"
    " module the plan grows to 380 lines or more, within 20 of ADR-0003's limit of 400. A module"
    " exempt in `tests/unit/test_module_size.py` says `exempt` in place of a move. Otherwise"
    " `Module size: n/a — <reason>`."
)
CONTRADICTED_NA = "an `n/a` with no reason or one the plan's own steps contradict"
EACH_PLAN_CRITIC = pytest.mark.parametrize(
    "critic", PLAN_CRITICS, ids=["claude", "codex", "antigravity"]
)


def _code_risk_places() -> dict[str, str]:
    """Every text that must state a rule: the critic item that checks it, both skills, the ADR."""
    places = {}
    for critic in PLAN_CRITICS:
        name = str(critic.relative_to(ROOT))
        places[f"{name} item 3"] = _critic_item(critic, "Data safety")
        places[f"{name} item 4"] = _critic_size_item(critic)
    for skills in (CLAUDE_SKILLS, AGENTS_SKILLS):
        # Only what comes before the plan is posted counts as part of the plan.
        plan, posted, _ = _ticket_step(skills, 4).partition("gh issue comment")
        assert posted, skills
        places[str(skills.relative_to(ROOT))] = plan
    places["ADR-0035"] = _adr_plan_step()
    return places


def _missing_code_risk_rules(places: dict[str, str]) -> list[str]:
    """Each place that doesn't state a rule it owes exactly once, word for word."""
    return [
        f"{name}: {title}"
        for title, rule, other_item in (
            ("Concurrency", CONCURRENCY_RULE, " item 4"),
            ("Module size", MODULE_SIZE_RULE, " item 3"),
        )
        for name, text in places.items()
        if not name.endswith(other_item) and text.count(rule) != 1
    ]


@EACH_PLAN_CRITIC
def test_plan_critic_fails_a_background_write_without_a_concurrency_line(critic: Path) -> None:
    _assert_in_order(
        _critic_item(critic, "Data safety"),
        "`migrations/`",
        "Every plan has a `Concurrency:` line",
        "background write",
        "A missing line, a missing part",
        CONTRADICTED_NA,
        "is a FAIL",
    )
    # Every plan now has a line to check, so item 3 never answers `n/a`.
    assert "\n3 Data safety: ok | FAIL — <what's missing>\n" in critic.read_text()


@EACH_PLAN_CRITIC
def test_plan_critic_fails_a_module_near_the_limit_without_a_split(critic: Path) -> None:
    _assert_in_order(
        _critic_size_item(critic),
        "Every plan has a `Module size:` line",
        "380 lines or more",
        # The plan's own figures aren't evidence: a false `n/a` names no size to doubt.
        "Open each `src/` module the plan's steps edit and count its lines",
        "check the exemptions in that test file",
        "A missing line, such a module left out, one with neither a move nor `exempt`",
        CONTRADICTED_NA,
        "is an ordinary FAIL, never `FAIL (budget)`",
    )


@EACH_PLAN_CRITIC
def test_plan_critic_accepts_justified_na_risk_lines(critic: Path) -> None:
    for title, line in (("Data safety", "Concurrency"), ("Size", "Module size")):
        _assert_in_order(
            _critic_item(critic, title),
            f"Otherwise `{line}: n/a — <reason>`.",
            CONTRADICTED_NA,
            "any other `n/a` passes.",
        )


def test_the_code_risk_rules_are_the_same_in_every_critic_skill_and_the_adr() -> None:
    assert _missing_code_risk_rules(_code_risk_places()) == []


def test_a_missing_code_risk_rule_is_reported() -> None:
    places = _code_risk_places()
    removed = 0
    for title, rule in (("Concurrency", CONCURRENCY_RULE), ("Module size", MODULE_SIZE_RULE)):
        for name, text in places.items():
            if rule in text:
                removed += 1
                broken = places | {name: text.replace(rule, "")}
                assert _missing_code_risk_rules(broken) == [f"{name}: {title}"]
    # Per rule: three critics, two skills and the ADR.
    assert removed == 12


def _coverage_step_1(skills: Path) -> str:
    [step] = re.findall(r"^1\. .*$", (skills / "coverage/SKILL.md").read_text(), re.M)
    return str(step)


@BOTH_APPLY_TICKET_SKILLS
def test_coverage_lists_touched_modules_in_src_and_scripts(skills: Path) -> None:
    """Without `:(glob)`, git's `scripts/**/*.py` skips the files directly in `scripts/`."""
    [command] = re.findall(r"`(git diff [^`]*)`", _coverage_step_1(skills))
    paths = shlex.split(command.split(" -- ", 1)[1])
    assert paths == [":(glob)src/**/*.py", ":(glob)scripts/**/*.py"]


@BOTH_APPLY_TICKET_SKILLS
def test_coverage_excludes_test_helpers(skills: Path) -> None:
    assert "Helpers under `tests/` are excluded" in _coverage_step_1(skills)


@BOTH_APPLY_TICKET_SKILLS
def test_coverage_still_tests_destructive_helper_paths(skills: Path) -> None:
    exception = "A test helper that deletes data or stops processes gets tests for those paths only"
    assert exception in _coverage_step_1(skills)


def _long_run_section(skills: Path) -> str:
    """`real-run.md`'s rules for a run over 2 minutes, on single spaces."""
    text = (skills / "apply-ticket/references/real-run.md").read_text()
    _, heading, section = text.partition("\n## Long run\n")
    assert heading, "real-run.md has no `Long run` section"
    return " ".join(section.split())


def _long_run_rule(skills: Path, title: str) -> str:
    """One bullet of the `Long run` section."""
    assert f"- **{title}" in _long_run_section(skills), f"no {title} rule for a long run"
    return _bullet(skills / "apply-ticket/references/real-run.md", title)


@BOTH_APPLY_TICKET_SKILLS
def test_a_long_real_run_is_smoked_before_review_and_run_in_full_after_the_rebase(
    skills: Path,
) -> None:
    _assert_in_order(
        _ticket_step(skills, 4),
        "`Real run: <command, expected result, paths it exercises>`",
        "over 2 minutes",
        "`; smoke: <command of 2 minutes or less, expected result>`",
        "gh issue comment",
    )
    _assert_in_order(
        _ticket_step(skills, 10),
        "**Real run first**",
        "over 2 minutes",
        "only its smoke command runs here",
        "full run waits for step 13",
        "diff.patch",
    )
    _assert_in_order(
        _ticket_step(skills, 13),
        "git rebase origin/main",
        "a long run's one full run",
        "`make check`",
        "git push -u",
    )
    _assert_in_order(
        _long_run_section(skills),
        "smoke run, reviews, rebase, one full run, `make check`",
        "**Smoke run",
        "**Full run",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_a_short_real_run_keeps_its_order_and_repeat_rule(skills: Path) -> None:
    # The planned length decides, so the order is known before the build starts.
    _assert_in_order(
        _long_run_section(skills),
        "only when the plan's `Cost:` line puts the run over 2 minutes",
        "A run of 2 minutes or less follows the rules above",
    )
    text = " ".join((skills / "apply-ticket/references/real-run.md").read_text().split())
    _assert_in_order(
        text,
        "It comes before any review",
        "No review starts until it gives the expected result",
        "Only when `git diff <that commit>..HEAD -- <its paths>` is not empty",
        "after the review fixes, after a failed acceptance round and after the rebase in step 13",
        "## Long run",
    )
    assert "repeat the real run if the rebase changed its paths" in _ticket_step(skills, 13)


@BOTH_APPLY_TICKET_SKILLS
def test_a_long_run_without_a_smoke_command_gets_one_first(skills: Path) -> None:
    _assert_in_order(
        _long_run_rule(skills, "Smoke run"),
        "names no `smoke:` command",
        "add one to the plan",
        "before the reviews",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_an_ac_that_needs_the_full_run_waits_for_it(skills: Path) -> None:
    _assert_in_order(
        _long_run_rule(skills, "Full run"),
        "An AC that only this run can prove",
        "`NEEDS RUN`",
        "stays open until then",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_review_mode_names_a_full_run_fix_that_was_not_reviewed(skills: Path) -> None:
    review = " ".join((skills / "apply-ticket/references/review-mode.md").read_text().split())
    _assert_in_order(
        review,
        "**one** summary comment",
        "failed full run",
        "not re-reviewed",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_an_attended_run_replaces_the_full_run(skills: Path) -> None:
    _assert_in_order(
        _long_run_rule(skills, "Attended run"),
        "the owner takes part in",
        "replaces the full run",
        "Don't also do an unattended one",
    )


@BOTH_APPLY_TICKET_SKILLS
def test_a_failed_full_run_is_fixed_repeated_and_named_in_the_pr(skills: Path) -> None:
    _assert_in_order(
        _long_run_rule(skills, "The full run fails"),
        "Commit the fix",
        "repeat the full run",
        "append `not-re-reviewed=<paths>` to `state.md`",
        "name the fix in the PR as not re-reviewed",
        "changes what a person sees",
        "acceptance gate",
        "follows its review rules",
    )
    _assert_in_order(
        _ticket_step(skills, 13), "gh pr create", "failed full run", "not re-reviewed", "Closes #"
    )
    if skills == AGENTS_SKILLS:
        # Codex otherwise blocks a push whose revision is newer than its review.
        lifecycle = (skills / "apply-ticket/references/codex-lifecycle.md").read_text()
        phase = lifecycle.split("\n## Phase C\n", 1)[1].split("\n## ", 1)[0]
        _assert_in_order(
            phase,
            "No push with missing or failed applicable checks or review",
            "only exception",
            "failed full run",
            "not re-reviewed",
        )


@BOTH_APPLY_TICKET_SKILLS
def test_pr_evidence_comes_from_the_full_run_never_the_smoke_run(skills: Path) -> None:
    _assert_in_order(
        _long_run_rule(skills, "PR evidence"), "the full run", "never", "the smoke run"
    )
    _assert_in_order(
        _ticket_step(skills, 13),
        "gh pr create",
        "the real run's command, commit and output",
        "the full run, never the smoke run",
        "Closes #",
    )


def test_adr_0035_states_the_long_run_order() -> None:
    _assert_in_order(_adr_plan_step(), "`Real run:` line", "over 2 minutes", "smoke command")
    adr = " ".join((ROOT / "docs/adr/0035-parallel-agent-delivery.md").read_text().split())
    review = adr.split("**Review step.**", 1)[1].split("**Parallel lanes.**", 1)[0]
    _assert_in_order(review, "Rebase on `origin/main`", "full run", "full checks", "draft")
    _assert_in_order(review, "- **Real run.**", "over 2 minutes", "smoke run", "full run")
    _assert_in_order(adr, "(#890)", "(#892)", "smoke run, reviews, rebase, one full run")


@BOTH_APPLY_TICKET_SKILLS
def test_apply_ticket_runs_check_quick_after_review_fixes(skills: Path) -> None:
    command = "make check-quick"
    _assert_in_order(_ticket_step(skills, 10), "review fix", command)
    _assert_in_order(_ticket_step(skills, 13), f"`{command}`", "`make check`")
    review_mode = (skills / "apply-ticket/references/review-mode.md").read_text()
    # Split at step 4, so its mention can't stand in for a missing one in step 3.
    fixing, _, syncing = review_mode.partition("\n4. ")
    _assert_in_order(fixing, "\n3. ", " check-quick`", "after each review fix")
    # The Antigravity copy passes `-C <worktree>`, so only the target names are matched.
    _assert_in_order(syncing, " check-quick`", " check`")
    codex = "codex_verify <n> fresh make check-quick"
    lifecycle = AGENTS_SKILLS / "apply-ticket/references/codex-lifecycle.md"
    assert codex in _section(lifecycle, "Phase C")
    assert codex in SKILL_INDEX.read_text()


@pytest.mark.parametrize(
    "path",
    [
        CLAUDE_SKILLS / "run-tdd/SKILL.md",
        AGENTS_SKILLS / "run-tdd/SKILL.md",
        CLAUDE_RULES / "tests.md",
        AGENTS_DIR / "rules/tests.md",
    ],
    ids=["claude-run-tdd", "agents-run-tdd", "claude-rule", "agents-rule"],
)
def test_run_tdd_and_test_rules_point_at_the_change_classifier(path: Path) -> None:
    """The sentence that says when to run the ops tests, not the whole file: CI's jobs name the
    script too."""
    sentences = re.split(r"(?<=\.)\s", path.read_text())
    [when] = [text for text in sentences if re.search(r"run `make test-ops`", text)]
    assert "scripts/ci_changes.py" in when
