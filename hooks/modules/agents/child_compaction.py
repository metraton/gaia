"""A child compacted at its PreCompact gets its kernel back with its next call (Codex has no other channel, K05)."""

from __future__ import annotations

import re
from pathlib import Path

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _marker(harness_agent_id: str) -> Path:
    from gaia.paths import state_dir

    directory = state_dir() / "child_compacted"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / _UNSAFE.sub("-", harness_agent_id)[:120]


def mark_compacted(harness_agent_id: str) -> None:
    """Record that this child's context compacted and its kernel is owed."""
    if harness_agent_id:
        _marker(harness_agent_id).touch()


def take_compacted(harness_agent_id: str) -> bool:
    """Whether this child's kernel is owed, clearing the mark so it is handed back once."""
    if not harness_agent_id:
        return False
    marker = _marker(harness_agent_id)
    if not marker.is_file():
        return False
    marker.unlink(missing_ok=True)
    return True
