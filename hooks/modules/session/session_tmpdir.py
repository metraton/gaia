"""Point every shell of a session at its tmp folder through the host's session env file."""

from __future__ import annotations

import logging
import shlex
from pathlib import Path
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
