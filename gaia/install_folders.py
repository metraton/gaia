"""Every folder that installs Gaia, one file per folder in the data home so concurrent installs never rewrite each other."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from gaia.paths import state_dir

_SCHEMA = 1


def registry_dir() -> Path:
    """The directory holding one record per install folder."""
    return state_dir() / "install-folders"


def _entry(folder: Path) -> Path:
    return registry_dir() / f"{hashlib.sha256(os.fsencode(folder)).hexdigest()}.json"


def record(folder: Path) -> Path:
    """Record *folder* as a Gaia install folder; rewrites nothing when it is already recorded."""
    folder = Path(folder).resolve()
    path = _entry(folder)
    payload = {"schema": _SCHEMA, "folder": str(folder)}
    try:
        if json.loads(path.read_text(encoding="utf-8")) == payload:
            return path
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name, suffix=".pending", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def forget(folder: Path) -> bool:
    """Drop *folder*'s record; False when none was kept."""
    try:
        _entry(Path(folder).resolve()).unlink()
    except FileNotFoundError:
        return False
    return True


def folders() -> list[Path]:
    """Every recorded folder that still exists, sorted; an unreadable record, another schema's or a folder that is gone is skipped."""
    found = set()
    for path in sorted(registry_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(data, dict) and data.get("schema") == _SCHEMA
                and isinstance(data.get("folder"), str) and Path(data["folder"]).is_dir()):
            found.add(Path(data["folder"]))
    return sorted(found)
