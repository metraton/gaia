"""
gaia.hooks_build -- content identity of a wired/running Gaia hooks tree.

The problem this solves: `gaia dev` content-addresses the packed tarball
(``jaguilar87-gaia-<ver>+<sha8>.tgz``, see ``bin/cli/_pack_helpers.content_hash8``)
but never bumps the tarball's INTERNAL ``package.json`` version. So two
genuinely different dev builds ship the SAME semver (e.g. 5.1.3). Any
freshness signal keyed on semver alone is blind to that drift.

``hooks_content_hash`` closes that gap by producing a deterministic digest of
the hooks tree's actual bytes, so two same-version builds with different code
produce different digests. It is the directory-tree analogue of
``_pack_helpers.content_hash8`` (same SHA-256 / first-8-hex convention),
extended from one file to a whole tree.

Home rationale: this module lives in the ``gaia`` package because that is the
ONE import root reachable from BOTH callers -- the SessionStart hook (which
adds the package root to ``sys.path`` and already imports ``gaia.paths``) and
``bin/cli/doctor.py`` (which inserts the package root before importing
``gaia.store.writer``). ``bin/cli/_pack_helpers`` is NOT reachable from the
hook (``bin/`` is not on the hook's path), so the shared digest cannot live
there without duplication.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from gaia.text_digest import text_sha256

# File suffixes that constitute the executable identity of a hooks tree. The
# hooks tree is Python entry points + modules plus the generated hooks.json /
# any config JSON; compiled artefacts (``.pyc`` under ``__pycache__``) are
# derived, not source, and are excluded so a stale bytecode cache never
# perturbs the digest.
_HASHED_SUFFIXES = frozenset({".py", ".json"})


def hooks_content_hash(hooks_dir: Path) -> str:
    """Return an 8-hex content digest of the hooks tree rooted at *hooks_dir*.

    Deterministic across processes and machines: the aggregate SHA-256 folds
    each ``*.py`` / ``*.json`` file's POSIX-relative path and its SHA-256 with
    CRLF folded to LF (``gaia.text_digest.text_sha256``), in
    sorted-path order, so the result depends only on the tree's content and
    layout -- not on filesystem iteration order or absolute location. The first
    8 hex chars are returned, matching ``content_hash8``'s convention.

    Returns ``""`` when *hooks_dir* is not a directory (a missing/unresolvable
    tree is the caller's signal to degrade, never a false match: ``""`` never
    equals a real digest).
    """
    hooks_dir = Path(hooks_dir)
    if not hooks_dir.is_dir():
        return ""

    files = sorted(
        p
        for p in hooks_dir.rglob("*")
        if p.is_file() and p.suffix in _HASHED_SUFFIXES
    )

    return _digest(files, hooks_dir)


_BUILD_TREES = ("hooks", "skills", "gaia")
_DERIVED_DIRS = frozenset({"__pycache__", "node_modules"})


def build_content_hash(package_root: Path) -> str:
    """8-hex digest of every non-derived file a build runs (hooks with mods, skills, gaia/); "" when none exists."""
    root = Path(package_root)
    files = sorted(
        p
        for tree in _BUILD_TREES if (root / tree).is_dir()
        for p in (root / tree).rglob("*")
        if p.is_file() and p.suffix != ".pyc"
        and not _DERIVED_DIRS.intersection(p.relative_to(root).parts)
    )
    return _digest(files, root) if files else ""


def pinned_build(hooks_dir: Path) -> dict:
    """The session registry's ``pinned_build`` marker for the hooks tree a host session runs: its path, hooks and build digests."""
    hooks_dir = Path(hooks_dir)
    return {
        "hooks_path": str(hooks_dir),
        "hooks_hash": hooks_content_hash(hooks_dir),
        "build_hash": build_content_hash(hooks_dir.parent),
    }


def _digest(files: list, base: Path) -> str:
    agg = hashlib.sha256()
    for p in files:
        agg.update(p.relative_to(base).as_posix().encode("utf-8"))
        agg.update(b"\0")
        agg.update(text_sha256(p).encode("ascii"))
        agg.update(b"\n")
    return agg.hexdigest()[:8]


__all__ = ["build_content_hash", "hooks_content_hash", "pinned_build"]
