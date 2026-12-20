"""Reserve one full-delivery Codex review round per gate before spawning reviewers."""

import argparse
import fcntl
import re
from collections.abc import Sequence
from pathlib import Path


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
        if text and not text.endswith("\n"):
            state.write("\n")
        state.write(f"{prefix}{number} {args.digest} {finding or '-'}\n")
    print(f"Reserved {args.step} round {number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover -- direct CLI entry only
