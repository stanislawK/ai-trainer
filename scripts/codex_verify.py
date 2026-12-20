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
    digest.update(json.dumps(sorted(os.environ.items())).encode())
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


def execute(command: list[str], log: Path) -> int:
    with log.open("xb") as stream:
        return subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT).returncode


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


def run(directory: Path, command: list[str], *, stage: str, ac: str | None) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    head = git("rev-parse", "HEAD").decode().strip()
    key = fingerprint(command) if stage in ("green", "check") else None
    marker = directory / f"{key}.pass"
    if stage == "check" and marker.is_file():
        prior = marker.read_text()
        if re.fullmatch("[a-f0-9]{32}", prior) and (directory / f"{prior}.log").is_file():
            report(directory / f"{prior}.log", 0, reused=True)
            return 0
    if key:
        marker.unlink(missing_ok=True)
    log = directory / f"{uuid4().hex}.log"
    code = execute(command, log)
    evidence = {
        "stage": stage,
        "head": head,
        "command": command,
        "exit": code,
        "ac": ac,
        "test_source_chars": source_chars(command[-1]) if ac else None,
        "fingerprint": key,
    }
    log.with_suffix(".json").write_text(json.dumps(evidence) + "\n")
    if code:
        for record in directory.glob("*.pass"):
            record.unlink(missing_ok=True)
    elif key and key == fingerprint(command):
        marker.write_text(log.stem)
    report(log, code)
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue", type=int)
    parser.add_argument("stage", choices=("red", "green", "check", "fresh", "final"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if git("rev-parse", "--show-prefix").strip():
        parser.error("run from the ticket checkout root")
    stage = args.stage
    targets = args.args
    ac = None
    if stage == "final":
        if targets:
            parser.error("final always runs make check without overrides")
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
        if not targets or any(not t.startswith("tests/") or ".." in Path(t).parts for t in targets):
            parser.error("supply explicit test targets under tests/")
        if any(not t.startswith(("tests/unit/", "tests/ops/")) for t in targets):
            stage = "fresh" if stage == "check" else stage
        command = ["uv", "run", "pytest", "-q", "--tb=short", "-n", "0", "-x", *targets]
    return run(Path(".acceptance") / str(args.issue) / "verification", command, stage=stage, ac=ac)


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover -- direct CLI entry only
