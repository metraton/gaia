#!/usr/bin/env python3
"""Codex PermissionRequest hook: Gaia's own question and a signed step's run line leave the sandbox; nothing else does."""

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


def _handle_permission_request(event) -> None:
    from adapters.codex import ESCALATION_DENIED, permission_decision

    payload = event.payload or {}
    try:
        behavior, message = permission_decision(payload)
    except Exception:
        behavior, message = "deny", ESCALATION_DENIED.format(tool=payload.get("tool_name") or "the call")
    decision = {"behavior": behavior, **({"message": message} if message else {})}
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))
    sys.exit(0)


if __name__ == "__main__":
    run_hook(_handle_permission_request, hook_name="codex_permission_request")
