"""Antigravity PreToolUse hook adapter for `.claude/hooks/guard_release.py`.

Delegates command inspection to `.claude/hooks/guard_release.py`'s `denial_reason`
so the release, production-host, and main-branch guards remain single-source-of-truth
without modifying the Claude Code hook.

Antigravity contract note: unlike Claude Code (which passes silently on empty stdout),
Antigravity's PreToolUse requires an explicit `decision` field (`"allow"` or `"deny"`)
in stdout JSON. Printing `{}` or exiting silently denies every matched `run_command` call.

When the guard cannot load or crashes, this adapter prints a `deny` with the error, so the agent
is told why and stops for the owner.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType


def _load_claude_guard() -> ModuleType:
    guard_path = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "guard_release.py"
    spec = importlib.util.spec_from_file_location("_claude_guard_release", guard_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load guard module from {guard_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _allow() -> int:
    print(json.dumps({"decision": "allow"}))
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return _allow()
    if not isinstance(payload, dict):
        return _allow()
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return _allow()
    args = tool_call.get("args")
    command = args.get("CommandLine") if isinstance(args, dict) else None
    if not isinstance(command, str):
        return _allow()
    cwd = payload.get("cwd")
    try:
        guard = _load_claude_guard()
        reason = guard.denial_reason(command, cwd if isinstance(cwd, str) else None)
    except Exception as error:  # any crash must deny with a reason the agent can read
        reason = (
            f"The guard hook crashed ({type(error).__name__}: {error}), so this command is "
            "blocked instead of running unchecked. Stop and tell the owner. Don't edit the hook "
            "yourself."
        )
    if reason:
        print(json.dumps({"decision": "deny", "reason": reason}))
        return 0
    return _allow()


if __name__ == "__main__":
    sys.exit(main())
