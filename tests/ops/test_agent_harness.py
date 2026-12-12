"""The agent instructions stay true to the repo and to each other (ADR-0035).

Two harnesses read this repo: Claude Code (`CLAUDE.md`, `.claude/`) and Antigravity (`AGENTS.md`,
`.agents/`). They are kept in step by hand, so these tests fail when a cited path stops existing,
when the two copies of a shared rule drift apart, or when an Antigravity file passes the size at
which Antigravity cuts it off. They check that a path exists, never that the prose around it is
true.
"""

import difflib
import re
from pathlib import Path

import pytest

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

    assert agents - claude == ANTIGRAVITY_ONLY_SKILLS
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
