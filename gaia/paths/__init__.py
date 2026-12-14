"""
gaia.paths -- Canonical path resolver and layout manager for Gaia storage substrate.

Patterns inspired by engram (https://github.com/koaning/engram), MIT License.
No runtime dependency on engram; patterns lifted with attribution.

Public API::

    from gaia.paths import (
        data_dir,
        db_path,
        snapshot_dir,
        state_dir,
        workspaces_dir,
        logs_dir,
        session_dir,
        events_dir,
        cache_dir,
        scratch_dir,
        evidence_dir,
        worktrees_dir,
        tmp_dir,
        dispatch_tmp_dir,
        session_tmp_dir,
        rejected_turns_dir,
        ensure_layout,
        workspace_id,  # alias for gaia.project.current()
        create_snapshot,             # gaia.paths.snapshot -- shared backup helper
        enforce_retention,
        latest_snapshot_age_seconds,
    )

Environment variables:
    GAIA_DATA_DIR: Override the root data directory (default: ~/.gaia).
    GAIA_DB: Relocate the database file alone; it outranks GAIA_DATA_DIR for db_path.
"""

from gaia.paths.layout import ensure_layout
from gaia.paths.resolver import (
    cache_dir,
    data_dir,
    db_path,
    dispatch_tmp_dir,
    events_dir,
    evidence_dir,
    logs_dir,
    rejected_turns_dir,
    scratch_dir,
    session_dir,
    session_tmp_dir,
    snapshot_dir,
    state_dir,
    tmp_dir,
    workspaces_dir,
    worktrees_dir,
)
from gaia.paths.snapshot import (
    create_snapshot,
    enforce_retention,
    latest_snapshot_age_seconds,
)

__all__ = [
    "data_dir",
    "db_path",
    "snapshot_dir",
    "state_dir",
    "workspaces_dir",
    "logs_dir",
    "session_dir",
    "events_dir",
    "cache_dir",
    "scratch_dir",
    "evidence_dir",
    "worktrees_dir",
    "tmp_dir",
    "dispatch_tmp_dir",
    "session_tmp_dir",
    "rejected_turns_dir",
    "ensure_layout",
    "workspace_id",
    "create_snapshot",
    "enforce_retention",
    "latest_snapshot_age_seconds",
]


def workspace_id(cwd=None):
    """Return the current workspace identity (alias for gaia.project.current).

    That is the declared workspace whose root is nearest above ``cwd``, else
    ``'global'``.

    Args:
        cwd: Directory to resolve identity for. Defaults to Path.cwd().

    Returns:
        Workspace identity string (never empty).
    """
    from gaia.project import current
    return current(cwd=cwd)
