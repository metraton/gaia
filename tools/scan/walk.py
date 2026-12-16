"""
Project file listing for the scanners.

A scanner lists the project's files once per run and matches names against
that list, so every detection reads the same evidence.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import FrozenSet, List, Optional

SKIP_DIRS: FrozenSet[str] = frozenset({
    "node_modules",
    ".git",
    "__pycache__",
    ".terraform",
    ".terragrunt-cache",
    "vendor",
    "dist",
    "build",
    ".venv",
    "venv",
    ".cache",
    ".npm",
    ".next",
    ".nuxt",
    "target",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
})

FIXTURE_DIRS: FrozenSet[str] = frozenset({"fixtures", "__fixtures__", "testdata"})


def project_files(root: Path) -> List[Path]:
    """Return the files under ``root`` that are evidence of the project, relative to it.

    A file counts when git tracks it and it is still on disk; when git cannot
    list ``root`` (no git, not a repository) every file under it counts.
    SKIP_DIRS, FIXTURE_DIRS and hidden folders are left out either way. A
    folder's own files come before its subfolders', folders in name order.
    """
    tracked = _git_tracked(root)
    candidates = _walked(root) if tracked is None else tracked
    kept = [f for f in candidates if not any(_pruned(part) for part in f.parts[:-1])]
    if tracked is not None:
        kept = [f for f in kept if (root / f).is_file()]
    return sorted(kept, key=lambda f: (f.parent.parts, f.name))


def _pruned(folder: str) -> bool:
    return folder in SKIP_DIRS or folder in FIXTURE_DIRS or folder.startswith(".")


def _git_tracked(root: Path) -> Optional[List[Path]]:
    """Return the paths git tracks under ``root``, or None when git cannot list it."""
    if shutil.which("git") is None:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10.0,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    return [Path(name) for name in result.stdout.split("\0") if name]


def _walked(root: Path) -> List[Path]:
    found: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(str(root)):
        dirnames[:] = [d for d in dirnames if not _pruned(d)]
        found.extend(Path(dirpath, name).relative_to(root) for name in filenames)
    return found
