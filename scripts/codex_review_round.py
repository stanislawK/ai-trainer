"""Reserve one full-delivery Codex review round per gate before spawning reviewers."""

import argparse
import fcntl
import hashlib
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from scripts import codex_repair


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def prepare(root: Path, step: str, number: int, digest: str) -> Path:
    """Snapshot only current inputs. Never carry earlier conclusions into a fresh review."""
    names = ("issue.md", "plan.md") if step == "plan" else ("acs.md", "diff.patch")
    inputs = {name: (root / name).read_bytes() for name in names}
    if not all(data.strip() for data in inputs.values()):
        raise ValueError("empty review input")
    if step == "plan":
        if hashlib.sha256(inputs["plan.md"]).hexdigest() != digest:
            raise ValueError("stale plan")
    elif (
        git("rev-parse", "HEAD").decode().strip() != digest
        or git("diff", "origin/main...HEAD") != inputs["diff.patch"]
    ):
        raise ValueError("stale revision or diff")
    packet = root / f"review-{step}-{number}"
    packet.mkdir()
    for name, data in inputs.items():
        (packet / name).write_bytes(data)
    return packet


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("step", choices=("plan", "delivery", "feedback"))
    parser.add_argument("digest", help="Digest of the plan or revision under review")
    parser.add_argument("--fixed-new-high", help="Round-two HIGH finding ID verified by the parent")
    args = parser.parse_args(argv)
    finding = args.fixed_new_high
    if not re.fullmatch(r"[a-f0-9]+", args.digest) or (
        finding is not None and not re.fullmatch(r"[\w.-]+", finding)
    ):
        parser.error("Expected a hexadecimal digest and a single finding ID")
    prefix = f"review-round {args.step} "
    with args.state.open("r+") as state:
        fcntl.flock(state, fcntl.LOCK_EX)
        text = state.read()
        previous = [line.split() for line in text.splitlines() if line.startswith(prefix)]
        if any(len(row) != 5 or row[2] != str(i) for i, row in enumerate(previous, 1)):
            print("Escalate inconsistent review history to the owner")
            return 1
        number = len(previous) + 1
        exception = (
            number == 3
            and args.step != "plan"
            and finding
            and args.digest != previous[-1][3]
            and f"review-fixed {args.step} 2 {previous[-1][3]} new HIGH {finding} {args.digest}"
            in text.splitlines()
        )
        if (number > 2 or finding) and not exception:
            print("Review blocked. Escalate to the owner before continuing.")
            return 1
        try:
            if previous and args.step != "plan":
                codex_repair.validate(
                    args.state.parent, text.splitlines(), previous[-1], args.digest, finding
                )
            packet = prepare(args.state.parent, args.step, number, args.digest)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f"Review inputs unavailable, no round reserved: {error}")
            return 1
        if text and not text.endswith("\n"):
            state.write("\n")
        state.write(f"{prefix}{number} {args.digest} {finding or '-'}\n")
    print(f"Reserved {args.step} round {number} inputs={packet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover -- direct CLI entry only
