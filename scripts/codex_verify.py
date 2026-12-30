"""Run Codex ticket checks from the checkout root, keeping evidence out of chat."""

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def fingerprint(command: list[str]) -> str:
    """Include dirty tracked files, staged state, untracked sources and runner configuration."""
    digest = hashlib.sha256(json.dumps(command).encode())
    digest.update(git("rev-parse", "HEAD"))
    digest.update(git("diff", "--binary", "--no-ext-diff", "HEAD"))
    digest.update(git("diff", "--cached", "--binary", "--no-ext-diff"))
    # Per-call tracing changes even between two identical commands in the same agent.
    env = os.environ.copy()
    env.pop("CODEX_TOOL_CALL_ID", None)
    digest.update(json.dumps(sorted(env.items())).encode())
    for name in git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0")[:-1]:
        path = Path(os.fsdecode(name))
        digest.update(name + b"\0")
        info = path.lstat()
        digest.update(str((info.st_mode, info.st_mtime_ns)).encode())
        if path.is_file() and not path.is_symlink():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    for file in (Path(".env"), Path(".venv/pyvenv.cfg")):
        if file.is_file():
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def source_chars(node: str) -> int | None:
    """Size of the named test including decorators, shared across parameter cases."""
    path, *parts = node.split("[", 1)[0].split("::")
    try:
        text = Path(path).read_text()
        tree = ast.parse(text)
    except OSError, SyntaxError, UnicodeError:
        return None
    body = tree.body
    for index, part in enumerate(parts):
        for item in body:
            if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and (
                item.name == part
            ):
                if index == len(parts) - 1:
                    start = min([item.lineno, *(d.lineno for d in item.decorator_list)])
                    return len("".join(text.splitlines(keepends=True)[start - 1 : item.end_lineno]))
                body = item.body
                break
        else:
            break
    return None


def uv_cache() -> Path:
    root = Path.cwd()
    if root.parent.name == ".worktrees":
        root = root.parent.parent
    return root / ".acceptance/uv-cache"


def execute(command: list[str], log: Path) -> int:
    with log.open("xb") as stream:
        return subprocess.run(
            command,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env={**os.environ, "UV_CACHE_DIR": str(uv_cache())},
        ).returncode


def report(log: Path, code: int, *, reused: bool = False) -> None:
    label = "reused PASS" if reused else f"exit={code}"
    print(f"{label} log={log}")
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 8192))
        tail = stream.read().decode(errors="replace").strip()
    if code:
        print(tail[-1400:])
    else:
        summaries = re.findall(r"^.*(?:\d+ passed|coverage of|TOTAL\s+\d+).*$", tail, re.M)
        print("\n".join(summaries[-3:])[-280:])


def verified_log(directory: Path, prior: str, key: str, command: list[str]) -> Path | None:
    if not re.fullmatch("[a-f0-9]{32}", prior):
        return None
    log = directory / f"{prior}.log"
    try:
        record = json.loads(log.with_suffix(".json").read_text())
        if (
            isinstance(record, dict)
            and record.get("exit") == 0
            and record.get("fingerprint") == key
            and record.get("command") == command
            and record.get("log_sha256") == hashlib.sha256(log.read_bytes()).hexdigest()
        ):
            return log
    except ValueError, OSError:
        pass
    return None


def run(directory: Path, command: list[str], *, stage: str, ac: str | None) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    head = git("rev-parse", "HEAD").decode().strip()
    key = fingerprint(command) if stage in ("green", "check", "static") else None
    marker = directory / f"{key}.pass"
    if key and stage != "green" and marker.is_file():
        prior = verified_log(directory, marker.read_text(), key, command)
        if prior:
            report(prior, 0, reused=True)
            return 0
    if key:
        marker.unlink(missing_ok=True)
    clean = not git("status", "--porcelain") if ac else None
    log = directory / f"{uuid4().hex}.log"
    code = execute(command, log)
    evidence = {
        "stage": stage,
        "clean": clean,
        "head": head,
        "command": command,
        "exit": code,
        "ac": ac,
        "test_source_chars": source_chars(command[-1]) if ac else None,
        "fingerprint": key,
        "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
    }
    log.with_suffix(".json").write_text(json.dumps(evidence) + "\n")
    if code:
        for record in directory.glob("*.pass"):
            record.unlink(missing_ok=True)
    elif key and key == fingerprint(command):
        marker.write_text(log.stem)
    report(log, code)
    return code


def static_checks(directory: Path) -> int:
    for args in (["ruff", "check", "."], ["ruff", "format", "--check", "."], ["mypy"]):
        code = run(directory, ["uv", "run", *args], stage="static", ac=None)
        if code:
            return code
    return 0


def require_targets(parser: argparse.ArgumentParser, targets: list[str]) -> None:
    if not targets or any(not t.startswith("tests/") or ".." in Path(t).parts for t in targets):
        parser.error("supply explicit test targets under tests/")


def checkout_summary(directory: Path, stage: str) -> int:
    """Bound the resume read even when the worktree contains large generated files."""
    head = git("rev-parse", "HEAD").decode().strip()
    branch = git("branch", "--show-current").decode().strip()
    paths = git("status", "--short", "--untracked-files=all").decode(errors="replace").splitlines()
    print(f"{branch} HEAD={head} dirty_paths={len(paths)}")
    for name in ("issue.md", "plan.md", "acs.md", "state.md"):
        record = directory.parent / name
        if record.is_file():
            print(f"{name} sha256={hashlib.sha256(record.read_bytes()).hexdigest()}")
    for path in paths[:10]:
        print(path[:140])
    if stage == "resume":
        return 0
    probe = [
        "docker",
        "compose",
        "exec",
        "-T",
        "db",
        "pg_isready",
        "-U",
        "ai_trainer",
        "-d",
        "ai_trainer",
    ]
    return run(directory, probe, stage=stage, ac=None)


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue", type=int)
    parser.add_argument(
        "stage",
        choices=("resume", "preflight", "red", "green", "check", "fresh", "static", "final"),
    )
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if git("rev-parse", "--show-prefix").strip():
        parser.error("run from the ticket checkout root")
    return parser, args


def main(argv: list[str] | None = None) -> int:
    parser, args = parse_args(argv)
    stage = args.stage
    targets = args.args
    ac = None
    directory = Path(".acceptance") / str(args.issue) / "verification"
    if stage in ("static", "final", "resume", "preflight"):
        if targets:
            parser.error(f"{stage} does not accept overrides")
        if stage in ("resume", "preflight"):
            return checkout_summary(directory, stage)
        if stage == "static":
            return static_checks(directory)
        command = ["make", "check"]
    elif stage == "fresh":
        if not targets:
            parser.error("fresh needs a command")
        command = targets
    else:
        if stage in ("red", "green"):
            if len(targets) != 2 or "::" not in targets[1]:
                parser.error("supply AC ID and one pytest node ID")
            ac, targets = targets[0], targets[1:]
        require_targets(parser, targets)
        if any(not t.startswith(("tests/unit/", "tests/ops/")) for t in targets):
            stage = "fresh" if stage == "check" else stage
        command = ["uv", "run", "pytest", "-q", "--tb=short", "-n", "0", "-x", *targets]
    return run(directory, command, stage=stage, ac=ac)


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover -- direct CLI entry only
