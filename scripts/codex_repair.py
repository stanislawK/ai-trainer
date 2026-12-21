"""Structural checks only. The coordinator verifies the substance against original verdicts."""

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["code-reviewer", "ac-skeptic"]


class Record(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        str_strip_whitespace=True,
        str_min_length=1,
        hide_input_in_errors=True,
    )


class Finding(Record):
    id: str
    role: Role
    severity: Literal["HIGH", "MEDIUM", "LOW", "ungraded"]
    ac: str
    kind: Literal["code", "challenge", "owner", "disputed"]
    new: bool
    recurring: bool
    executable: bool = True


class Inventory(Record):
    version: Literal[1]
    mode: Literal["combined", "parallel"]
    verdicts: dict[Role, Literal["PASS", "FAIL"]]
    findings: list[Finding]

    def check(self) -> None:
        roles = {"code-reviewer"}
        if self.mode == "parallel":
            roles.add("ac-skeptic")
        failed = {role for role, result in self.verdicts.items() if result == "FAIL"}
        if roles != self.verdicts.keys() or failed != {item.role for item in self.findings}:
            raise ValueError("Incomplete or inconsistent reviewer verdicts")


class Run(Record):
    stage: Literal["red", "green"]
    head: str
    command: list[str]
    exit: int
    ac: str
    clean: bool
    test_source_chars: int | None = None
    fingerprint: str | None
    log_sha256: str

    def verify(self, stage: str, ac: str, revision: str) -> None:
        prefix = ["uv", "run", "pytest", "-q", "--tb=short", "-n", "0", "-x"]
        if (
            self.stage != stage
            or self.ac != ac
            or self.head != revision
            or self.exit != int(stage == "red")
            or self.command[:-1] != prefix
            or not self.command[-1].startswith("tests/")
            or "::" not in self.command[-1]
            or ".." in Path(self.command[-1]).parts
        ):
            raise ValueError("Wrong revision, stage, AC, command or exit")
        if stage == "green" and (
            not self.clean or not re.fullmatch("[a-f0-9]{64}", self.fingerprint or "")
        ):
            raise ValueError("Expected clean green proof on fixed commit")


class Proof(Record):
    path: str
    sha256: str

    def check(self, root: Path) -> bytes:
        path = (root / self.path).resolve()
        if (
            Path(self.path).is_absolute()
            or not path.is_relative_to(root.resolve())
            or not path.is_file()
        ):
            raise ValueError("Expected local proof")
        data = path.read_bytes()
        if not data.strip() or sha256(data).hexdigest() != self.sha256:
            raise ValueError("Empty or stale evidence")
        return data

    def test_command(self, root: Path, stage: str, ac: str, revision: str) -> list[str]:
        report = Run.model_validate(json.loads(self.check(root), object_pairs_hook=unique))
        report.verify(stage, ac, revision)
        Proof(path=str(Path(self.path).with_suffix(".log")), sha256=report.log_sha256).check(root)
        return report.command


class Response(Record):
    id: str
    fix: str
    proof: Proof
    red: Proof | None = None
    green: Proof | None = None
    rationale: str | None = None
    rule: str | None = None
    entry_points: str | None = None
    adjacent: str | None = None
    counterexample: str | None = None
    risk: str | None = None
    decision: str | None = None

    def check(
        self, item: Finding, root: Path, history: list[str], revisions: tuple[str, str]
    ) -> None:
        self.proof.check(root)
        if item.kind in ("owner", "disputed"):
            if not self.decision or f"decision: {self.decision}" not in history:
                raise ValueError("Unresolved owner evidence or dispute")
            return
        if (item.severity == "HIGH" or item.recurring or item.kind == "challenge") and not all(
            (self.rule, self.entry_points, self.adjacent, self.counterexample, self.risk)
        ):
            raise ValueError("Incomplete failure path")
        if not item.executable and self.rationale and not (self.red or self.green):
            return
        if not self.red or not self.green or self.red.sha256 == self.green.sha256:
            raise ValueError("Expected distinct red and green evidence")
        if self.red.test_command(root, "red", item.ac, revisions[0]) != self.green.test_command(
            root, "green", item.ac, revisions[1]
        ):
            raise ValueError("Different red and green commands")


class Repair(Record):
    version: Literal[1]
    fixed: str
    responses: list[Response]
    reason: str | None = None


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate record field")
    return result


def validate(
    root: Path, history: list[str], previous: list[str], fixed: str, high: str | None
) -> None:
    """Called under the reservation lock before any packet is created."""
    _, step, number, reviewed, _ = previous
    key = f"{step}-{number}-{reviewed}"
    prefix = f"review-inventory {step} {number} "
    anchors = [line for line in history if line.startswith(prefix)]
    data = (root / f"findings-{key}.json").read_bytes()
    if anchors != [f"{prefix}{reviewed} {sha256(data).hexdigest()}"]:
        raise ValueError("Missing or conflicting inventory anchor")
    inventory = Inventory.model_validate(json.loads(data, object_pairs_hook=unique))
    inventory.check()
    repair = Repair.model_validate(
        json.loads((root / f"repair-{key}.json").read_bytes(), object_pairs_hook=unique)
    )
    if repair.fixed != fixed or (fixed == reviewed and inventory.findings):
        raise ValueError("Repair requires the changed revision")
    findings = {item.id: item for item in inventory.findings}
    responses = {answer.id: answer for answer in repair.responses}
    if (
        len(findings) != len(inventory.findings)
        or len(responses) != len(repair.responses)
        or findings.keys() != responses.keys()
    ):
        raise ValueError("Duplicate or unmatched finding IDs")
    if bool(findings) == bool(repair.reason):
        raise ValueError("A clean re-review requires a reason instead of findings")
    for identifier, item in findings.items():
        responses[identifier].check(item, root, history, (reviewed, fixed))
    if high and not any(
        item.id == high
        and item.severity == "HIGH"
        and item.new
        and not item.recurring
        and item.kind in ("code", "challenge")
        for item in findings.values()
    ):
        raise ValueError("Third round requires a new HIGH fix")
