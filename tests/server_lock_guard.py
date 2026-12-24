"""Finds test modules that run an Alembic upgrade or downgrade, or `CREATE DATABASE`, outside the
server-wide lock (`tests/server_lock.py`, #924).

It reads each module's own source, so it does not see a module that migrates through a helper,
runs `createdb` or `psql`, or keeps the `CREATE DATABASE` statement in a variable. It errs the
other way on a call whose string merely says `alembic upgrade`: name such a module in
`EXCEPTIONS`."""

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path

from tests.server_lock import SERVER_WIDE_MODULES

# Modules that may do so without being listed in `SERVER_WIDE_MODULES`, each with why.
EXCEPTIONS: dict[str, str] = {
    "tests/database.py": "takes the lock itself (#878)",
    "tests/ops/test_graceful_shutdown.py": "migrates its own throwaway compose Postgres",
}

_MIGRATIONS = ("upgrade", "downgrade")
_ALEMBIC_CALLS = tuple(f"alembic.command.{name}" for name in _MIGRATIONS)
_SQL_CALLS = ("SQL", "text", "execute", "exec_driver_sql")


def guard_problems(root: Path, exceptions: Mapping[str, str]) -> list[str]:
    """What is wrong under `root`'s `tests/`: unlocked modules and exceptions no longer needed."""
    problems: list[str] = []
    used: set[str] = set()
    for module in sorted((root / "tests").rglob("*.py")):
        path = module.relative_to(root).as_posix()
        if path.startswith(SERVER_WIDE_MODULES):
            continue
        found = _operations(module.read_text(encoding="utf-8"))
        if not found:
            continue
        if path in exceptions:
            used.add(path)
        else:
            problems += [
                f"{path}:{line} {what} outside the server-wide lock" for line, what in found
            ]
    problems += [f"{path}: stale exception, remove it" for path in exceptions if path not in used]
    return problems


def _operations(source: str) -> list[tuple[int, str]]:
    """The line and kind of each migration or database creation the module runs."""
    tree = ast.parse(source)
    imported = _imported_names(tree)
    found: set[tuple[int, str]] = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = _dotted_name(call.func)
        words = [word for argument in _arguments(call) for word in _strings(argument)]
        # The command may be called, or handed to `asyncio.to_thread` and the like.
        named = [name, *(_dotted_name(argument) for argument in _arguments(call))]
        if any(_resolve(n, imported) in _ALEMBIC_CALLS for n in named) or _runs_alembic(words):
            found.add((call.lineno, "runs an Alembic migration"))
        sql_call = name.rpartition(".")[2] in _SQL_CALLS
        if sql_call and "CREATE DATABASE" in " ".join(words).upper():
            found.add((call.lineno, "creates a database"))
    return sorted(found)


def _imported_names(tree: ast.Module) -> dict[str, str]:
    """Each name a `from` import or an `import ... as` binds, with the dotted name it stands for."""
    imported: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported |= {a.asname or a.name: f"{node.module}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Import):
            imported |= {a.asname: a.name for a in node.names if a.asname}
    return imported


def _resolve(name: str, imported: Mapping[str, str]) -> str:
    head, dot, rest = name.partition(".")
    return imported.get(head, head) + dot + rest


def _dotted_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return f"{_dotted_name(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _arguments(call: ast.Call) -> list[ast.expr]:
    return [*call.args, *(keyword.value for keyword in call.keywords)]


def _strings(node: ast.AST) -> Iterator[str]:
    """The string constants under `node`, in source order."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    for child in ast.iter_child_nodes(node):
        yield from _strings(child)


def _runs_alembic(arguments: list[str]) -> bool:
    """Whether a command line among `arguments` runs `alembic ... upgrade` or `downgrade`."""
    words = " ".join(arguments).split()
    if "alembic" not in words:
        return False
    return any(word in _MIGRATIONS for word in words[words.index("alembic") + 1 :])
