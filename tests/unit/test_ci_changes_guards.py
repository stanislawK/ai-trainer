"""Guards for the path rules in `scripts/ci_changes.py` (ADR-0013, #877): a doc a test reads runs
that test's job, and a script an e2e spec uses runs `e2e`.

They live here, not in tests/ops, because the `test` job runs on every change to a test. A pull
request that only adds a doc read or a script use leaves `ops` off and would skip them there."""

import ast
import re
import sys
from collections.abc import Iterable
from pathlib import Path

import pytest

from scripts import ci_changes as cc
from tests.ci_changes_support import ROOT, without

_ROOT_NAME = re.compile(r"_?(?:REPO_)?ROOT|_?REPO")
_SCRIPT_PATH = re.compile(r"\bscripts/[\w./-]+\.(?:py|sh)\b")
_SCRIPT_MODULE = re.compile(r"\bscripts(?:\.\w+)+")
E2E_TESTS = ROOT / "tests/e2e"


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
            case ast.Call(
                func=ast.Name(id="Path" | "open"), args=[ast.Constant(value=str(literal)), *_]
            ):
                return ROOT / literal  # tests run from the repository root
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
            case ast.Call(func=ast.Attribute(value=value, attr="joinpath"), args=args):
                path = self._resolve(value)
                parts = [a.value for a in args if isinstance(a, ast.Constant)]
                return path and path.joinpath(*map(str, parts))
            case ast.BinOp(left=left, op=ast.Div(), right=right):
                path = self._resolve(left)
                if path and isinstance(right, ast.Constant) and isinstance(right.value, str):
                    return path / right.value
                return path  # `ROOT / "docs" / name` still reads something under `docs`
            case _:
                return None

    def _collect(self, node: ast.AST) -> None:
        """Keep the outermost path only: `ROOT / "docs"` is part of `ROOT / "docs" / "prd"`."""
        path = self._resolve(node) if isinstance(node, ast.BinOp | ast.Call) else None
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


def _docs_the_e2e_specs_read() -> set[str]:
    return {
        doc
        for module in E2E_TESTS.rglob("*.py")
        for doc in _docs_read_by(module.read_text(), module)
    }


def test_every_doc_the_other_tests_read_runs_test() -> None:
    """A test that starts reading a doc fails here until a change to that doc runs `test`."""
    docs = _docs_the_other_tests_read()
    assert {"docs/adr/0013-testing-and-quality.md", "docs/prd"} <= docs
    assert without("test", docs) == []


def test_docs_guard_reports_a_skipped_doc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both path forms are seen: the ADR is one string, the PRD directory is joined from two."""
    monkeypatch.setattr(cc, "_NOT_SKIPPABLE", ("docs/api/openapi.json", "docs/COMMANDS.md"))
    assert without("test", _docs_the_other_tests_read()) == [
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
        ('Path("docs/adr/README.md").read_text()', "docs/adr/README.md"),
        ('Path("docs") / "adr"', "docs/adr"),
        ('ROOT.joinpath("docs", "adr").glob("*.md")', "docs/adr"),
        ('open("docs/adr/README.md")', "docs/adr/README.md"),
    ],
)
def test_docs_guard_sees_each_way_to_build_a_path(source: str, expected: str) -> None:
    docs = _docs_read_by(source, ROOT / "tests/unit/test_x.py")
    assert docs == {expected}
    assert without("test", docs) == [expected]


def test_every_doc_the_e2e_specs_read_runs_e2e() -> None:
    """No spec reads one today; one that starts to fails here until that doc runs `e2e`."""
    assert without("e2e", _docs_the_e2e_specs_read()) == []


def test_docs_guard_covers_the_e2e_specs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "test_x.py").write_text('(ROOT / "docs" / "prd").glob("*.md")')
    monkeypatch.setattr(sys.modules[__name__], "E2E_TESTS", tmp_path)
    assert without("e2e", _docs_the_e2e_specs_read()) == ["docs/prd"]


def test_docs_guard_ignores_a_temporary_directory() -> None:
    assert _docs_read_by('tmp_path / "docs" / "a.md"', ROOT / "tests/unit/test_x.py") == set()


def _module_files(dotted: Iterable[str]) -> set[str]:
    files = {f"{name.replace('.', '/')}.py" for name in dotted if name.startswith("scripts.")}
    return {path for path in files if (ROOT / path).is_file()}


def _scripts_imported_by(source: str) -> set[str]:
    dotted: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            dotted.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            # The imported name is a module (`from scripts import a`) or something inside one.
            dotted.add(node.module)
            dotted.update(f"{node.module}.{alias.name}" for alias in node.names)
    return _module_files(dotted)


def _scripts_named_in(source: str) -> set[str]:
    """Scripts a string names, as a path or for `python -m`. A docstring runs nothing."""
    tree = ast.parse(source)
    prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            found.update(p for p in _SCRIPT_PATH.findall(node.value) if (ROOT / p).is_file())
            found |= _module_files(_SCRIPT_MODULE.findall(node.value))
    return found


def _scripts_used_by(source: str, module: Path) -> set[str]:
    """The scripts a spec imports or names, and those they use in turn. What a shell script runs
    isn't followed."""

    def direct(text: str, path: Path) -> set[str]:
        built = {p for p in _RepoPaths(text, path).found if p.startswith("scripts/")}
        return _scripts_imported_by(text) | _scripts_named_in(text) | built

    pending = direct(source, module)
    used: set[str] = set()
    while pending:
        script = pending.pop()
        used.add(script)
        if script.endswith(".py"):
            pending |= direct((ROOT / script).read_text(), ROOT / script) - used
    return used


def _scripts_the_e2e_specs_use() -> set[str]:
    return {
        script
        for module in E2E_TESTS.rglob("*.py")
        for script in _scripts_used_by(module.read_text(), module)
    }


def test_every_script_the_e2e_specs_use_runs_e2e() -> None:
    """A spec that starts using a script fails here until a change to that script runs `e2e`."""
    scripts = _scripts_the_e2e_specs_use()
    assert {"scripts/dev_session.py", "scripts/worktree.py"} <= scripts
    assert without("e2e", scripts) == []
    assert without("ops", scripts) == []


def test_e2e_guard_reports_a_script_left_off(monkeypatch: pytest.MonkeyPatch) -> None:
    left_off = "scripts/dev_session.py"
    monkeypatch.setattr(cc, "_E2E", tuple(path for path in cc._E2E if path != left_off))
    assert without("e2e", _scripts_the_e2e_specs_use()) == [left_off]


@pytest.mark.parametrize(
    "source",
    [
        "from scripts import seed_acceptance_history",
        "from scripts.seed_acceptance_history import main",
        "import scripts.seed_acceptance_history",
        'REPO_ROOT / "scripts" / "seed_acceptance_history.py"',
        'run(["python", "scripts/seed_acceptance_history.py"])',
        'run("uv run python scripts/seed_acceptance_history.py --help")',
        'run(["python", "-m", "scripts.seed_acceptance_history"])',
        'run(f"python -m scripts.seed_acceptance_history {flag}")',
    ],
)
def test_e2e_guard_follows_each_way_to_use_a_script(source: str) -> None:
    assert _scripts_used_by(source, ROOT / "tests/e2e/test_x.py") == {
        "scripts/seed_acceptance_history.py",
        "scripts/dev_session.py",
        "scripts/seed/guard.py",
        "scripts/worktree.py",
    }


def test_e2e_guard_ignores_a_script_only_named_in_a_docstring() -> None:
    source = '"""Seeds like `scripts/dev_session.py`."""'
    assert _scripts_used_by(source, ROOT / "tests/e2e/test_x.py") == set()


def test_e2e_guard_follows_a_script_another_script_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/a.py").write_text('run(["python", "scripts/b.py"])')
    (tmp_path / "scripts/b.py").write_text('run([ROOT / "scripts" / "c.sh"])')
    (tmp_path / "scripts/c.sh").write_text("true")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _scripts_used_by("from scripts import a", tmp_path / "tests/e2e/test_x.py") == {
        "scripts/a.py",
        "scripts/b.py",
        "scripts/c.sh",
    }
