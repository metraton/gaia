#!/usr/bin/env python3
"""
SessionEnd hook for Claude Code Agent System.

Fires when a Claude Code session terminates. Unregisters the session from
the user-scoped session registry so that T12/T13 liveness filters stop
considering it live.

It hands session_lifecycle.end_session the session id the event carries;
a registry failure never blocks shutdown.
"""

import sys
import json
import logging
from pathlib import Path

_hooks_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_hooks_dir))
_pkg_root = str(_hooks_dir.parent)
if _pkg_root not in sys.path:
    sys.path.insert(0, _pkg_root)

from modules.core.hook_entry import run_hook
from modules.core.logging_setup import configure_hook_logging
from modules.core.state import resolve_session_id
from modules.session.session_lifecycle import end_session

configure_hook_logging("session_end")
logger = logging.getLogger(__name__)


def _handle_session_end(event) -> None:
    """Unregister the session the event names and answer with an empty response.

    Args:
        event: Parsed HookEvent from the adapter layer.
    """
    session_id = resolve_session_id(event.payload)
    end_session(None if session_id == "default" else session_id)
    print(json.dumps({}))
    sys.exit(0)


def main() -> None:
    """Run the SessionEnd handler under ``run_hook``; a named function so tests can call it without a subprocess."""
    run_hook(_handle_session_end, hook_name="session_end_hook")


if __name__ == "__main__":
    main()
