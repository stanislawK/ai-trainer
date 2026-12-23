"""`scripts/ci_changes.py` maps a pull request's changed paths to the CI jobs it needs (ticket #357,
ADR-0013 "Parallel, path-aware CI"): docs skip everything, `ops` and `e2e` run on their lists, and
a path no rule names runs every job."""

import ast
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

import pytest

from scripts import ci_changes as cc

ALL = {"static": True, "test": True, "ops": True, "e2e": True}
NONE = {"static": False, "test": False, "ops": False, "e2e": False}
STATIC_TEST = {"static": True, "test": True, "ops": False, "e2e": False}


def test_docs_only_skips_every_job() -> None:
    paths = [
        "docs/adr/0023-production-deployment-and-release.md",
        "docs/adr/README.md",
        "docs/research/README.md",
        "README.md",
    ]
    assert cc.flags(paths) == NONE


@pytest.mark.parametrize(
    "path",
    [
        "docs/adr/0013-testing-and-quality.md",
        "docs/prd/0015-ai-training-companion.md",
        "docs/prd/README.md",
    ],
)
def test_docs_the_unit_tests_read_run_test(path: str) -> None:
    """test_ci_workflow.py reads the ADR and test_eval_smoke.py the PRDs (#877)."""
    assert cc.flags([path]) == STATIC_TEST


@pytest.mark.parametrize(
    "path",
    [
        "CLAUDE.md",
        "AGENTS.md",
        ".claude/RULES.md",
        ".claude/rules/tests.md",
        ".claude/skills/apply-ticket/SKILL.md",
        ".claude/agents/plan-critic.md",
        ".agents/rules/tests.md",
        ".agents/skills/apply-ticket/references/review-mode.md",
        ".agents/hooks/guard_release.py",
        ".claude/hooks/guard_release.py",
        ".codex/hooks.json",
    ],
)
def test_agent_instructions_run_ops_and_skip_e2e(path: str) -> None:
    """Ops harness tests read them, so a change to one runs ops."""
    assert cc.flags([path]) == {"static": True, "test": True, "ops": True, "e2e": False}


def test_commands_doc_runs_ops_and_skips_e2e() -> None:
    """tests/ops/test_agent_harness.py reads it, so `docs/**` doesn't skip it (#871)."""
    flags = cc.flags(["docs/COMMANDS.md"])
    assert flags == {"static": True, "test": True, "ops": True, "e2e": False}


def test_prompt_template_runs_static_test_and_e2e() -> None:
    flags = cc.flags(["src/ai_trainer/llm/prompts/chitchat/system.md"])
    assert flags == {"static": True, "test": True, "ops": False, "e2e": True}


def test_deploy_runs_ops() -> None:
    flags = cc.flags(["deploy/deploy.sh"])
    assert flags == {"static": True, "test": True, "ops": True, "e2e": False}


def test_claude_hooks_run_test() -> None:
    assert cc.flags([".claude/hooks/other.py"]) == STATIC_TEST


@pytest.mark.parametrize("path", ["alembic.ini", ".python-version", ".github/CODEOWNERS", "x.txt"])
def test_unknown_path_runs_every_job(path: str) -> None:
    assert cc.flags([path]) == ALL


def test_unknown_path_among_docs_still_runs_every_job() -> None:
    assert cc.flags(["docs/adr/README.md", "alembic.ini"]) == ALL


def test_src_only_skips_only_ops() -> None:
    flags = cc.flags(["src/ai_trainer/web/app.py", "src/ai_trainer/domain/clock.py"])
    assert flags == {"static": True, "test": True, "ops": False, "e2e": True}


def test_openapi_snapshot_alone_runs_static() -> None:
    assert cc.flags(["docs/api/openapi.json"]) == STATIC_TEST


@pytest.mark.parametrize(
    "path",
    [
        "tests/unit/test_clock.py",
        "tests/integration/conftest.py",
        "tests/migrations/test_x.py",
        "tests/fixtures/x.json",
        "evals/field/chat.json",
        "migrations/versions/abc_x.py",
    ],
)
def test_known_static_and_test_paths_skip_ops(path: str) -> None:
    flags = cc.flags([path])
    assert flags["static"]
    assert flags["test"]
    assert not flags["ops"]


@pytest.mark.parametrize(
    "path",
    [
        "deploy/alloy/config.alloy",
        "scripts/worktree.py",
        "compose.yaml",
        "compose.prod.yaml",
        "Dockerfile",
        "Makefile",
        "tests/ops/test_deploy_script.py",
        "tests/conftest.py",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/ci.yml",
    ],
)
def test_ops_list_runs_ops(path: str) -> None:
    flags = cc.flags([path])
    assert flags["ops"]
    assert flags["static"]
    assert flags["test"]


@pytest.mark.parametrize(
    "path",
    [
        "src/ai_trainer/app.py",
        "migrations/versions/abc_x.py",
        "tests/e2e/test_theme.py",
        "tests/conftest.py",
        "Dockerfile",
        "compose.yaml",
        ".env.example",
        "Makefile",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/release.yml",
    ],
)
def test_e2e_list_runs_e2e(path: str) -> None:
    assert cc.flags([path])["e2e"]


@pytest.mark.parametrize("path", ["compose.prod.yaml", "deploy/deploy.sh", "scripts/x.py"])
def test_ops_only_paths_skip_e2e(path: str) -> None:
    assert not cc.flags([path])["e2e"]


def test_docs_outside_the_skip_list_are_not_skipped() -> None:
    """Only `docs/**` is skippable, not any `*.md`: a nested README under `src/` runs."""
    assert cc.flags(["src/ai_trainer/README.md"])["test"]
    assert cc.flags([".claude/unknown.json"]) == ALL


def test_empty_diff_runs_every_job() -> None:
    assert cc.flags([]) == ALL


def test_output_lines_are_github_outputs() -> None:
    assert cc.output_lines(STATIC_TEST) == ["static=true", "test=true", "ops=false", "e2e=false"]


def test_all_flag_runs_every_job(capsys: pytest.CaptureFixture[str]) -> None:
    """A push to `main` passes `--all`: every job runs whatever changed."""
    assert cc.main(["--all"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "static=true",
        "test=true",
        "ops=true",
        "e2e=true",
    ]


def test_base_or_all_is_required() -> None:
    with pytest.raises(SystemExit):
        cc.main([])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ci@example.com")
    _git(tmp_path, "config", "user.name", "ci")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n" * 20)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a.md").write_text("a\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    return tmp_path


def test_main_prints_github_outputs_from_a_real_diff(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / "docs/a.md").write_text("b\n")
    _git(repo, "commit", "-q", "-am", "docs")

    assert cc.main(["--base", "main", "--root", str(repo)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "static=false",
        "test=false",
        "ops=false",
        "e2e=false",
    ]


def test_diff_is_against_the_merge_base(repo: Path) -> None:
    """A commit on the base after the branch left it never counts as this branch's change."""
    (repo / "docs/a.md").write_text("b\n")
    _git(repo, "commit", "-q", "-am", "docs")
    _git(repo, "checkout", "-q", "main")
    (repo / "deploy").mkdir()
    (repo / "deploy/x.sh").write_text("true\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "on main")
    _git(repo, "checkout", "-q", "feature")

    assert cc.changed_paths("main", repo) == ["docs/a.md"]


def test_rename_out_of_src_into_docs_still_runs(repo: Path) -> None:
    """`--no-renames` lists both sides, so moving code into `docs/` can't hide the `src/` path."""
    _git(repo, "mv", "src/app.py", "docs/app.py")
    _git(repo, "commit", "-q", "-m", "move")

    paths = cc.changed_paths("main", repo)

    assert sorted(paths) == ["docs/app.py", "src/app.py"]
    assert cc.flags(paths)["e2e"]


@pytest.mark.parametrize(
    "path",
    [
        # tests/ops imports these and reads cli.py and .env.example (#357 code review).
        "src/ai_trainer/settings.py",
        "src/ai_trainer/adapters/metrics.py",
        "src/ai_trainer/adapters/log_records.py",
        "src/ai_trainer/domain/llm_calls.py",
        "src/ai_trainer/application/csrf.py",
        "src/ai_trainer/application/ports/conversation.py",
        "src/ai_trainer/domain/conversation.py",
        "src/ai_trainer/cli.py",
        ".env.example",
    ],
)
def test_src_files_the_ops_tests_read_run_ops(path: str) -> None:
    assert cc.flags([path])["ops"]


@pytest.mark.parametrize(
    "path", ["scripts/build_css.sh", "scripts/css_versions.sh", "scripts/css_tools.sh"]
)
def test_css_scripts_the_image_builds_with_run_e2e(path: str) -> None:
    assert cc.flags([path])["e2e"]


ROOT = Path(__file__).resolve().parents[2]
_IMPORT = re.compile(r"^\s*from ai_trainer((?:\.\w+)+) import", re.MULTILINE)
_ROOT_READ = re.compile(r"ROOT / \"([^\"]+)\"")
_SRC_LITERAL = re.compile(r"\"(src/[^\"]+)\"")


def _covered(path: str, patterns: tuple[str, ...]) -> bool:
    """A file, or a directory any of whose files the patterns match."""
    return cc._matches(path, patterns) or cc._matches(f"{path}/x", patterns)


def _ops_test_dependencies() -> set[str]:
    found: set[str] = set()
    for module in (ROOT / "tests/ops").glob("*.py"):
        if module.name == "test_ci_changes.py":  # names paths as test data, not as reads
            continue
        text = module.read_text()
        for dotted in _IMPORT.findall(text):
            base = "src/ai_trainer" + dotted.replace(".", "/")
            found.add(f"{base}.py" if (ROOT / f"{base}.py").exists() else base)
        found.update(_ROOT_READ.findall(text))
        found.update(_SRC_LITERAL.findall(text))
    return found


def _without(job: str, paths: Iterable[str]) -> list[str]:
    """The paths for which `flags()` leaves `job` off.

    A directory is judged by a file inside it, a file only by its own path: `README.md/x` matches
    no rule, so it would run every job and hide that `README.md` is skipped."""
    return [
        path
        for path in sorted(paths)
        if not cc.flags([f"{path}/x" if (ROOT / path).is_dir() else path])[job]
    ]


def test_every_file_the_ops_tests_read_or_import_runs_ops() -> None:
    """A new `from ai_trainer…` import or `ROOT / "…"` read in tests/ops fails here until a change
    to it runs `ops`, so a pull request touching it can't skip the tests that check it."""
    dependencies = _ops_test_dependencies()
    assert {"src/ai_trainer/cli.py", "docs/COMMANDS.md"} <= dependencies
    assert _without("ops", dependencies) == []


def test_ops_guard_reports_a_skipped_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Being on `_OPS` is not enough: the skip rule runs first (#871)."""
    monkeypatch.setattr(cc, "_NOT_SKIPPABLE", ("docs/api/openapi.json",))
    assert "docs/COMMANDS.md" in cc._OPS
    assert _without("ops", _ops_test_dependencies()) == ["docs/COMMANDS.md"]
    assert _without("ops", {"README.md", "deploy"}) == ["README.md"]


def _dockerfile_copy_sources() -> set[str]:
    sources: set[str] = set()
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        words = line.split()
        if not words or words[0] != "COPY" or any(w.startswith("--from") for w in words):
            continue
        sources.update(w for w in words[1:-1] if not w.startswith("--") and w != ".")
    return sources


def test_every_file_the_dockerfile_copies_runs_e2e() -> None:
    """The image the e2e job builds starts from these files, so changing one runs `e2e`."""
    sources = _dockerfile_copy_sources()
    assert "scripts/build_css.sh" in sources
    assert [path for path in sorted(sources) if not _covered(path, cc._E2E)] == []


_ROOT_NAME = re.compile(r"_?(?:REPO_)?ROOT|_?REPO")
_SCRIPT_LITERAL = re.compile(r"scripts/[\w./-]+\.(?:py|sh)")


class _RepoPaths:
    """The repository paths a module builds from its own location or from a root constant."""

    def __init__(self, source: str, module: Path) -> None:
        self._module = module
        self._names: dict[str, Path] = {}
        self.found: set[str] = set()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and (path := self._resolve(node.value)):
                self._names.update({t.id: path for t in node.targets if isinstance(t, ast.Name)})
        self._collect(tree)

    def _resolve(self, node: ast.AST) -> Path | None:
        match node:
            case ast.Name(id=name):
                # A root constant imported from another module has no assignment here.
                return self._names.get(name) or (ROOT if _ROOT_NAME.fullmatch(name) else None)
            case ast.Call(func=ast.Name(id="Path"), args=[ast.Name(id="__file__")]):
                return self._module
            case ast.Call(func=ast.Attribute(value=value, attr="resolve")):
                return self._resolve(value)
            case ast.Attribute(value=value, attr="parent"):
                path = self._resolve(value)
                return path and path.parent
            case ast.Subscript(
                value=ast.Attribute(value=value, attr="parents"), slice=ast.Constant(value=int(up))
            ):
                path = self._resolve(value)
                return path and path.parents[up]
            case ast.BinOp(left=left, op=ast.Div(), right=right):
                path = self._resolve(left)
                if path and isinstance(right, ast.Constant) and isinstance(right.value, str):
                    return path / right.value
                return path  # `ROOT / "docs" / name` still reads something under `docs`
            case _:
                return None

    def _collect(self, node: ast.AST) -> None:
        """Keep the outermost path only: `ROOT / "docs"` is part of `ROOT / "docs" / "prd"`."""
        path = self._resolve(node) if isinstance(node, ast.BinOp) else None
        if path is None:
            for child in ast.iter_child_nodes(node):
                self._collect(child)
        elif path.is_relative_to(ROOT):
            self.found.add(path.relative_to(ROOT).as_posix())


def _docs_read_by(source: str, module: Path) -> set[str]:
    return {
        path
        for path in _RepoPaths(source, module).found
        if path in {"docs", "README.md"} or path.startswith("docs/")
    }


def _docs_the_other_tests_read() -> set[str]:
    """What the `test` job's modules read: not tests/ops and not tests/e2e."""
    found: set[str] = set()
    for module in (ROOT / "tests").rglob("*.py"):
        if module.relative_to(ROOT / "tests").parts[0] not in {"ops", "e2e"}:
            found |= _docs_read_by(module.read_text(), module)
    return found


def test_every_doc_the_other_tests_read_runs_test() -> None:
    """A test that starts reading a doc fails here until a change to that doc runs `test`."""
    docs = _docs_the_other_tests_read()
    assert {"docs/adr/0013-testing-and-quality.md", "docs/prd"} <= docs
    assert _without("test", docs) == []


def test_docs_guard_reports_a_skipped_doc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both path forms are seen: the ADR is one string, the PRD directory is joined from two."""
    monkeypatch.setattr(cc, "_NOT_SKIPPABLE", ("docs/api/openapi.json", "docs/COMMANDS.md"))
    assert _without("test", _docs_the_other_tests_read()) == [
        "docs/adr/0013-testing-and-quality.md",
        "docs/prd",
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('(ROOT / "docs/adr/README.md").read_text()', "docs/adr/README.md"),
        ('(ROOT / "docs" / "adr").glob("*.md")', "docs/adr"),
        ('ROOT / "docs" / "adr" / name', "docs/adr"),
        ('ROOT / "README.md"', "README.md"),
        ('Path(__file__).resolve().parents[2] / "docs" / "adr"', "docs/adr"),
        ('TESTS = Path(__file__).parent.parent\nTESTS.parent / "docs" / "adr"', "docs/adr"),
    ],
)
def test_docs_guard_sees_each_way_to_build_a_path(source: str, expected: str) -> None:
    docs = _docs_read_by(source, ROOT / "tests/unit/test_x.py")
    assert docs == {expected}
    assert _without("test", docs) == [expected]


def test_docs_guard_ignores_a_temporary_directory() -> None:
    assert _docs_read_by('tmp_path / "docs" / "a.md"', ROOT / "tests/unit/test_x.py") == set()


def _scripts_imported_by(source: str) -> set[str]:
    dotted: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            dotted.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            # The imported name is a module (`from scripts import a`) or something inside one.
            dotted.add(node.module)
            dotted.update(f"{node.module}.{alias.name}" for alias in node.names)
    files = {f"{name.replace('.', '/')}.py" for name in dotted if name.startswith("scripts.")}
    return {path for path in files if (ROOT / path).is_file()}


def _scripts_used_by(source: str, module: Path) -> set[str]:
    """The scripts a spec imports or names as a path, and those they import in turn."""
    literals = {
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SCRIPT_LITERAL.fullmatch(node.value)
    }
    built = {path for path in _RepoPaths(source, module).found if path.startswith("scripts/")}
    pending = _scripts_imported_by(source) | literals | built
    used: set[str] = set()
    while pending:
        script = pending.pop()
        used.add(script)
        if script.endswith(".py"):
            pending |= _scripts_imported_by((ROOT / script).read_text()) - used
    return used


def _scripts_the_e2e_specs_use() -> set[str]:
    return {
        script
        for module in (ROOT / "tests/e2e").rglob("*.py")
        for script in _scripts_used_by(module.read_text(), module)
    }


def test_every_script_the_e2e_specs_use_runs_e2e() -> None:
    """A spec that starts using a script fails here until a change to that script runs `e2e`."""
    scripts = _scripts_the_e2e_specs_use()
    assert {"scripts/dev_session.py", "scripts/worktree.py"} <= scripts
    assert _without("e2e", scripts) == []
    assert _without("ops", scripts) == []


def test_e2e_guard_reports_a_script_left_off(monkeypatch: pytest.MonkeyPatch) -> None:
    left_off = "scripts/dev_session.py"
    monkeypatch.setattr(cc, "_E2E", tuple(path for path in cc._E2E if path != left_off))
    assert _without("e2e", _scripts_the_e2e_specs_use()) == [left_off]


@pytest.mark.parametrize(
    "source",
    [
        "from scripts import seed_acceptance_history",
        "from scripts.seed_acceptance_history import main",
        "import scripts.seed_acceptance_history",
        'REPO_ROOT / "scripts" / "seed_acceptance_history.py"',
        'run(["python", "scripts/seed_acceptance_history.py"])',
    ],
)
def test_e2e_guard_follows_each_way_to_use_a_script(source: str) -> None:
    assert _scripts_used_by(source, ROOT / "tests/e2e/test_x.py") == {
        "scripts/seed_acceptance_history.py",
        "scripts/dev_session.py",
        "scripts/worktree.py",
    }
