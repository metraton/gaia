"""Point every shell of a session at its tmp folder through the host's session env file."""

from __future__ import annotations

import logging
import shlex
import sys
from pathlib import Path, PureWindowsPath
from typing import Optional

logger = logging.getLogger(__name__)

_EXPORT = "export TMPDIR="


def export_session_tmpdir(env_file: Optional[str], session_id: str) -> Optional[Path]:
    """Create the session's tmp folder (``tempfile`` ignores a missing TMPDIR) and leave one ``export TMPDIR=`` line for it in *env_file*; None when skipped or failed."""
    if not env_file or not session_id:
        return None
    from gaia.paths import session_tmp_dir

    folder = session_tmp_dir(session_id)
    target = Path(env_file)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        kept = [
            line for line in (target.read_text(encoding="utf-8").splitlines() if target.exists() else [])
            if not line.startswith(_EXPORT)
        ]
        target.write_text("\n".join([*kept, _EXPORT + shlex.quote(str(folder))]) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("session TMPDIR not exported to %s: %s", env_file, exc)
        return None
    return folder


def bash_path(directory, windows: Optional[bool] = None) -> str:
    """*directory* as a bash PATH entry: Git Bash's ``/c/...`` form on Windows, where ``C:`` would split at the colon."""
    windows = sys.platform == "win32" if windows is None else windows
    if not windows:
        return str(directory)
    path = PureWindowsPath(directory)
    if not path.drive.endswith(":"):
        return path.as_posix()
    return f"/{path.drive[0].lower()}/" + "/".join(path.parts[1:])


def export_session_cli(env_file: Optional[str], bin_dir: Path, windows: Optional[bool] = None) -> bool:
    """Put *bin_dir* first on the session shell's PATH through *env_file*; False when skipped or failed.

    Must match OpenCode's ``shell.env`` in ``opencode/plugin.ts``, which puts the
    same ``bin`` first: otherwise a bare ``gaia`` runs another install's CLI on one host.
    """
    if not env_file or not (bin_dir / "gaia").is_file():
        return False
    line = f'export PATH={shlex.quote(bash_path(bin_dir, windows))}:"$PATH"'
    target = Path(env_file)
    try:
        kept = [old for old in (target.read_text(encoding="utf-8").splitlines() if target.exists() else [])
                if old != line]
        target.write_text("\n".join([*kept, line]) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("session gaia CLI not exported to %s: %s", env_file, exc)
        return False
    return True
