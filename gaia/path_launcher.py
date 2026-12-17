"""The machine-wide ``gaia`` launcher earlier installs wrote (``~/.local/bin/gaia``): Gaia runs per folder now, so it is found and named for removal, never written."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

LAUNCHER = "~/.local/bin/gaia"
_PACKAGE = "@jaguilar87/gaia"
# The header line of every launcher file `gaia install --path` wrote: the 5.x POSIX wrapper, gaia.cmd and gaia.ps1.
_MARK = "gaia -- workspace-bound launcher"
_ENCODINGS = {".cmd": None, ".ps1": "utf-8-sig"}
_BAKED_BIN = re.compile(r'"([^"\r\n]+)[\\/]bin[\\/]gaia"')


def _windows(windows: bool | None) -> bool:
    return sys.platform == "win32" if windows is None else windows


def launcher_files(link: Path | str = LAUNCHER, windows: bool | None = None) -> list[Path]:
    """The files the launcher at *link* is made of on the platform."""
    link = Path(link).expanduser()
    return [link.with_suffix(suffix) for suffix in _ENCODINGS] if _windows(windows) else [link]


def _gaia_package(root: Path) -> bool:
    try:
        return json.loads((root / "package.json").read_text(encoding="utf-8")).get("name") == _PACKAGE
    except (OSError, ValueError, AttributeError):
        return False


def _inspect(path: Path) -> dict | None:
    if path.is_symlink():
        target = Path(os.readlink(path))
        target = target if target.is_absolute() else path.parent / target
        if target.name != "gaia" or target.parent.name != "bin":
            return None
        if not target.exists():
            return {"path": path, "runs": None}
        root = Path(os.path.realpath(target)).parent.parent
        return {"path": path, "runs": root} if _gaia_package(root) else None
    try:
        text = path.read_text(encoding=_ENCODINGS.get(path.suffix, "utf-8"), errors="replace")
    except OSError:
        return None
    if _MARK not in text:
        return None
    baked = _BAKED_BIN.search(text)
    root = Path(baked.group(1)) if baked else None
    return {"path": path, "runs": root if root is not None and _gaia_package(root) else None}


def machine_launchers(link: Path | str = LAUNCHER, windows: bool | None = None) -> list[dict]:
    """Every file of the launcher at *link* that a `gaia install --path` wrote, each with the package it ``runs`` (None once that is gone)."""
    return [found for path in launcher_files(link, windows) if (found := _inspect(path))]


def removal_command(paths, windows: bool | None = None) -> str:
    """The shell command that deletes *paths* (one path or several) in the platform's own shell."""
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    if _windows(windows):
        return "Remove-Item -LiteralPath " + ",".join("'" + str(p).replace("'", "''") + "'" for p in paths)
    return "rm " + " ".join(shlex.quote(str(p)) for p in paths)
