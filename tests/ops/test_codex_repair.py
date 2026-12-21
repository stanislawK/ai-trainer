"""Re-review cannot consume a round without complete, current evidence."""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from scripts import codex_review_round as rounds


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    def packet(root: Path, step: str, number: int, digest: str) -> Path:
        folder = root / f"review-{step}-{number}"
        folder.mkdir()
        return folder

    monkeypatch.setattr(rounds, "prepare", packet)
    path = tmp_path / "state.md"
    path.write_text("review-round delivery 1 a -\n")
    return path


def mutate(state: Path, case: str, inventory: dict[str, Any], repair: dict[str, Any]) -> None:
    item = inventory["findings"][0]
    response = repair["responses"][0]
    if case == "outside":
        response["proof"]["path"] = "../outside"
    if case == "roles":
        inventory["mode"] = "parallel"
    if case == "reason":
        repair["reason"] = "sync"
    if case == "resolved":
        item["kind"] = "owner"
        response["decision"] = "confirmed finding-7"
        with state.open("a") as out:
            out.write("decision: confirmed finding-7\n")
    if case == "docs":
        item["executable"] = False
        response.update(red=None, green=None, rationale="instruction only")
    if case in ("malformed", "duplicate-key"):
        report = state.parent / "red.json"
        report.write_text("[]" if case == "malformed" else '{"a":1,"a":2}')
        response["red"]["sha256"] = sha256(report.read_bytes()).hexdigest()


def record(state: Path, case: str, step: str = "delivery", number: int = 1) -> None:
    reviewed, fixed = ("a", "b") if number == 1 else ("b", "c")
    key = f"{step}-{number}-{reviewed}"
    root = state.parent
    finding = dict(
        id="finding-7",
        role="code-reviewer",
        severity="HIGH",
        ac="AC1",
        kind="code",
        new=True,
        recurring=False,
    )
    inventory: dict[str, Any] = dict(
        version=1, mode="combined", verdicts={"code-reviewer": "FAIL"}, findings=[finding]
    )
    if case == "pair":
        inventory.update(mode="parallel", verdicts={"code-reviewer": "FAIL", "ac-skeptic": "PASS"})
    proof = root / "green.log"
    proof.write_text("both entry points")
    evidence = dict(path="green.log", sha256=sha256(proof.read_bytes()).hexdigest())
    red = root / "red.log"
    red.write_text("direct caller still exposed")

    def run(stage: str, log: Path, status: int) -> dict[str, str]:
        report = root / f"{stage}.json"
        report.write_text(
            json.dumps(
                dict(
                    stage=stage,
                    exit=status,
                    ac="AC1",
                    head="d" if case == "wrong-head" else reviewed if stage == "red" else fixed,
                    fingerprint=None if stage == "red" or case == "no-key" else "a" * 64,
                    clean=case != "dirty",
                    command=[None]
                    if case == "invalid-command"
                    else [
                        "uv",
                        "run",
                        "pytest",
                        "-q",
                        "--tb=short",
                        "-n",
                        "0",
                        "-x",
                        f"tests/test.py::{stage if case == 'wrong' else 'test_cli'}",
                    ],
                    log_sha256=sha256(log.read_bytes()).hexdigest(),
                )
            )
        )
        return dict(path=report.name, sha256=sha256(report.read_bytes()).hexdigest())

    response: dict[str, Any] = dict(
        id="finding-7",
        fix="sanitize",
        rule="never expose",
        entry_points="CLI and direct",
        adjacent="failure",
        counterexample="sentinel",
        risk="none",
        proof=evidence,
        red=run("red", red, 1),
        green=run("green", proof, 1 if case == "bad-exit" else 0),
    )
    repair: dict[str, Any] = dict(version=1, fixed=fixed, responses=[response])
    mutate(state, case, inventory, repair)
    if case == "missing":
        return
    if case == "duplicate":
        repair["responses"].append(response)
    if case == "omitted":
        inventory["findings"].append(finding | {"id": "direct"})
    if case == "incomplete":
        del response["adjacent"]
    if case == "waive":
        response.update(red=None, green=None, rationale="skip")
    if case == "tamper":
        red.write_text("changed")
    if case == "manual":
        finding["kind"] = "owner"
    if case == "stale":
        repair["fixed"] = "c"
    if case == "changed":
        proof.write_text("different")
    if case in ("sync", "empty"):
        inventory.update(verdicts={"code-reviewer": "PASS"}, findings=[])
        repair.update(responses=[], reason="base advanced" if case == "sync" else " ")
    source = root / f"findings-{key}.json"
    source.write_text(json.dumps(inventory))
    with state.open("a") as out:
        digest = sha256(source.read_bytes()).hexdigest()
        line = f"review-inventory {step} {number} {reviewed} {digest}\n"
        out.write(line * (2 if case == "conflict" else 1))
    (root / f"repair-{key}.json").write_text(json.dumps(repair))


@pytest.mark.parametrize(
    "case",
    [
        "wrong-head",
        "no-key",
        "dirty",
        "invalid-command",
        "wrong",
        "outside",
        "roles",
        "reason",
        "malformed",
        "duplicate-key",
        "bad-exit",
        "waive",
        "tamper",
        "missing",
        "duplicate",
        "omitted",
        "incomplete",
        "manual",
        "stale",
        "changed",
        "empty",
        "conflict",
    ],
)
def test_block(state: Path, case: str) -> None:
    record(state, case)
    before = state.read_bytes()
    assert rounds.main([str(state), "delivery", "b"]) == 1
    assert state.read_bytes() == before
    assert not (state.parent / "review-delivery-2").exists()


@pytest.mark.parametrize("case", ["pair", "combined", "sync", "resolved", "docs"])
def test_concurrent(state: Path, case: str) -> None:
    record(state, case)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(rounds.main, [[str(state), "delivery", "b"]] * 2))
    assert sorted(results) == [0, 1]
    assert state.read_text().count("review-round delivery 2") == 1


def test_unqualified_third(state: Path) -> None:
    with state.open("a") as out:
        out.write("review-round delivery 2 b -\nreview-fixed delivery 2 b new HIGH other c\n")
    record(state, "combined", number=2)
    assert rounds.main([str(state), "delivery", "c", "--fixed-new-high", "other"]) == 1


def test_same_commit_new_acs(state: Path) -> None:
    record(state, "sync")
    path = state.parent / "repair-delivery-1-a.json"
    path.write_text(json.dumps(dict(version=1, fixed="a", responses=[], reason="ACs changed")))
    assert rounds.main([str(state), "delivery", "a"]) == 0
