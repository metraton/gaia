"""Which birth the next message of a main OpenCode 2 session carries, kept on disk because the plugin's memory dies with its server."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STARTUP = "startup"
COMPACT = "compact"
RESUME = "resume"
FORK = "fork"


def _path(session_id: str) -> Path:
    from gaia.paths import state_dir

    return state_dir() / "opencode_birth" / f"{re.sub(r'[^A-Za-z0-9._-]', '-', session_id)[:120]}.json"


def _read(session_id: str) -> Optional[dict]:
    try:
        state = json.loads(_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def _write(session_id: str, state: dict) -> None:
    path = _path(session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps(state), encoding="utf-8")
        staged.replace(path)
    except OSError as exc:
        logger.warning("OpenCode birth cursor not written for %s: %s", session_id, exc)


def take(session_id: str, server: str, *, forked: bool = False) -> Optional[str]:
    """Record and return the birth source of this message on *server*, or None when the session already has its birth.

    A fork's first message gets ``fork``: its history, birth included, is a copy of the session it forked from.
    """
    state = _read(session_id)
    if state is None:
        source = FORK if forked else STARTUP
    elif state.get("compacted"):
        source = COMPACT
    elif server and state.get("server") != server:
        source = RESUME
    else:
        return None
    _write(session_id, {"server": server, "compacted": False})
    return source


def mark_compacted(session_id: str) -> None:
    """Make the next message of *session_id* carry the birth after a compaction."""
    _write(session_id, {**(_read(session_id) or {}), "compacted": True})


def forget(session_id: str) -> None:
    """Drop the cursor of a removed session."""
    try:
        _path(session_id).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("OpenCode birth cursor not removed for %s: %s", session_id, exc)
