#!/usr/bin/env python3
"""Codex PermissionRequest hook: every escalation is denied with its reason until Gaia can grant one (AC-4)."""

import json
import sys
from pathlib import Path

_hooks_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_hooks_dir))
_pkg_root = str(_hooks_dir.parent)
if _pkg_root not in sys.path:
    sys.path.insert(0, _pkg_root)

from modules.core.hook_entry import run_hook
from modules.core.logging_setup import configure_hook_logging

configure_hook_logging("codex_permission_request")

DENIED = (
    "[CODEX_ESCALATION_DENIED] Gaia does not grant Codex escalations yet, so '{tool}' did not run outside "
    "the sandbox. Do the work inside the workspace, or name the step for a Gaia signature."
)


def _handle_permission_request(event) -> None:
    tool = (event.payload or {}).get("tool_name") or "the call"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "deny", "message": DENIED.format(tool=tool)},
    }}))
    sys.exit(0)


if __name__ == "__main__":
    run_hook(_handle_permission_request, hook_name="codex_permission_request")
