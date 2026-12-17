"""
gaia install -- Bootstrap Gaia in this machine + workspace.

This subcommand is the Python entry point for:
  - manual first-time setup (`gaia install` from any workspace)
  - the non-interactive `--postinstall` path, kept for callers that want the
    fail-soft behaviour described below

There is NO npm postinstall hook -- `package.json` carries no `postinstall`
script. Bootstrap is lazy: `bin/gaia` calls `_ensure_db_bootstrapped()` on
first CLI use (for any subcommand outside `_LAZY_BOOTSTRAP_SKIP`: `install`,
`uninstall`, `migrate`, `now`, `lint`) so the DB exists before anything needs
it, without npm or pnpm ever running a lifecycle script. Workspace `.claude/` config is applied on demand by
running `gaia install` (this module) or by the SessionStart hook.

Footprint: Gaia is registered per folder. Every write lands in the install
folder, except the one database and data home every folder shares (`~/.gaia`);
`gaia.install_root.machine_wide_target` refuses the home folder, its ancestors
and the hosts' user configuration as an install folder.

Responsibilities (in order):
  1. Run `gaia migrate apply --apply-after-backup` (`cli.migrate`, engine
     `scripts/bootstrap_database.py`): a verified backup stands in for the
     chain consent -- the cross-platform Python
     bootstrapper for creating/upgrading `~/.gaia/gaia.db` (schema,
     agent_permissions seed, FTS5 backfill, invariant checks). The canonical
     schema source is `gaia/store/schema.sql`. Then seed
     `agent_contract_permissions` and `surface_routing`; a seeding failure is
     reported and does not abort.
  2. Leave workspace `.claude/settings.json` to the user: Gaia neither creates
     nor edits it (releases before 5.9.1 created an empty one).
  3. Merge gaia permissions, env vars, agent identity, auto-compact and hidden attribution
     into `.claude/settings.local.json`; outside a git working tree, also
     force `worktree.bgIsolation: "none"` there.
  4. Register Gaia's hooks in `.claude/settings.local.json` through the single
     writer (`plugin_setup.sync_workspace_hooks`): npm mode writes each
     (event, matcher, command) `hooks.json` ships and prunes retired ones;
     plugin mode (or a workspace enabling the Gaia plugin) writes none, since
     CC reads the plugin's hooks.json directly. User entries are kept.
  5. Create or repair the `.claude/{agents,tools,hooks,config,skills,opencode}`
     symlinks plus a `.claude/CHANGELOG.md` file link, pointing at the
     installed package (`_SYMLINK_NAMES` + `_SYMLINK_FILES` in
     `_install_helpers.py`).
  6. Write `.claude/plugin-registry.json` with `installed[].name == "gaia"`.
  7. Workspace (`gaia.install_root.workspace_status`): reports the declared
     workspace the folder lies in, or the `gaia workspace declare` command
     when it lies in none. Install never declares one. Non-fatal.

Idempotent: re-running over a populated workspace + DB never destroys
state -- the helpers return ``action: noop`` when nothing changed, and
symlink/registry writes detect the already-good case.

Workspace bootstrap and update logic is centralised in `_install_helpers.py`
so `gaia install` and `gaia update` share a single source of truth.

Flags:
  --postinstall      Mark this invocation as a non-interactive bootstrap path
                     (adjusts output). A bootstrap failure is written to the
                     install-error marker and the exit stays 0, and so does a
                     run that wires no channel, so a wrapping install flow does
                     not abort; a refused run (no hook shell, channel conflict)
                     or a `--strict-wiring` failure still exits 1. Nothing in
                     the npm/pnpm lifecycle invokes this automatically --
                     bootstrap is lazy (see bin/gaia:_ensure_db_bootstrapped).
  --quiet            Suppress informational output; only errors print.
  --verbose          Show the bootstrapper's output and report each helper
                     individually.
  --db-path PATH     Override target DB path (default: the path every gaia
                     call resolves, ~/.gaia/gaia.db), handed to the
                     bootstrapper explicitly.
  --workspace PATH   Workspace where settings/symlinks/registry are
                     written (default: $INIT_CWD when npm sets it, else cwd).
  --channel CHANNEL  npm wires Claude Code through this package, opencode
                     wires OpenCode. Without it the workspace decides
                     (`detect_channels`). An explicit npm refuses while the
                     Claude Code plugin is enabled for the workspace;
                     opencode joins either. `--host claude_code|opencode` is
                     the older alias.
  --skip-workspace   Bootstrap the DB only; skip workspace configuration.
                     Useful when running install just to refresh the DB
                     schema from a non-Gaia directory.
  --path             Opt in to the writes outside the workspace: the
                     ~/.local/bin/gaia launcher (a symlink to this package's
                     bin/gaia; `gaia.cmd` + `gaia.ps1` on Windows) and, on
                     Windows, `setx GAIA_WORKSPACE_PATH`. Without it install
                     writes no launcher and sets no variable (the database,
                     install lock and error marker under ~/.gaia aside); a
                     launcher a 5.x install wrote for this workspace is
                     migrated either way. `--no-path` is still accepted and
                     does nothing.
  --strict-wiring    Exit 1 when any requested host or required wiring step
                     fails or is skipped.

Every file and settings key install writes is recorded in the workspace's
manifest, `.claude/gaia-manifest.json` (`cli/_manifest.py`), which
`gaia uninstall` reverts exactly. A workspace wired by an install that
predates the manifest is adopted on the next install. `gaia update` is an
alias of this command.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

# bin/cli/install.py -> bin/cli -> bin -> gaia/
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent

if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

# Helpers shared with `gaia update`. Module-relative import works when run
# via `python bin/gaia install` because bin/ is on sys.path.
from cli import _install_helpers  # type: ignore  # noqa: E402
from cli import migrate  # type: ignore  # noqa: E402
from cli import _manifest  # type: ignore  # noqa: E402
from cli import _legacy_cleanup  # type: ignore  # noqa: E402
from gaia.paths import db_path as _resolved_db_path  # noqa: E402
from gaia import path_launcher  # noqa: E402

_BOOTSTRAP_SCRIPT = migrate.ENGINE

_SEED_CONTRACT_PERMS = _PACKAGE_ROOT / "tools" / "scan" / "seed_contract_permissions.py"
_SEED_SURFACE_ROUTING = _PACKAGE_ROOT / "tools" / "scan" / "seed_surface_routing.py"

# ---------------------------------------------------------------------------
# Channel selection
# ---------------------------------------------------------------------------
#
# The hosts the package channels wire. One point of truth for this parser AND
# `gaia dev`'s, which imports these names rather than repeating them.
#
# Deliberately NOT derived from `hooks/adapters/registry.py::_REGISTRY` at
# runtime, for two reasons that hold at import time:
#   * `hooks/` ships no `__init__.py`, so it is not an importable package from
#     the source root; only tests reach it, via the sys.path insert in
#     `tests/conftest.py`.
#   * `bin/gaia` imports ONLY the single plugin module argv names, precisely so
#     an invocation does not pay for unrelated modules. Reaching the registry
#     would pull `hooks/adapters/claude_code.py` (1,800+ lines) into every
#     `gaia install --help`.
# The divergence that duplication invites is caught instead by the parity
# tripwire in `tests/cli/test_host_multi_install.py`, which does import the
# registry and fails if the two sets stop matching.
SUPPORTED_HOSTS = ("claude_code", "opencode")
PACKAGE_CHANNELS = {"npm": "claude_code", "opencode": "opencode"}
HOST_ALIASES = {host: channel for channel, host in PACKAGE_CHANNELS.items()}
CHANNEL_SUMMARIES = {
    "npm": "Claude Code, wired through this package into .claude/",
    "plugin": "Claude Code plugin gaia@gaia-dev, served from this build into the workspace",
    "opencode": "OpenCode, wired through this package into opencode.json; joins either Claude Code channel",
}
_PLUGIN_SCOPES = {"settings.local.json": "local", "settings.json": "project", "user settings": "user"}


def require_supported_host(host: str) -> None:
    """Raise ValueError unless *host* is one the package channels wire."""
    if host not in SUPPORTED_HOSTS:
        raise ValueError(f"unsupported host {host!r}; choose from {', '.join(SUPPORTED_HOSTS)}")


def missing_channel_message(choices: Sequence[str]) -> str:
    """The error for a command run without a channel, listing *choices*."""
    lines = ["name a channel with --channel; there is no default:"]
    lines += [f"  {name:<9} {CHANNEL_SUMMARIES[name]}" for name in choices]
    if "plugin" not in choices:
        lines.append("The Claude Code plugin is installed by Claude Code, from the install folder: "
                     "claude plugin install gaia@gaia-marketplace --scope local, "
                     "or gaia dev --channel plugin for a source build.")
    return "\n".join(lines)


def resolve_channel(channel: str | None, host: str | None, choices: Sequence[str]) -> str:
    """The channel --channel names, or its --host alias; ValueError listing *choices* when neither is named."""
    if channel is None and host is None:
        raise ValueError(missing_channel_message(choices))
    resolved = channel if channel is not None else HOST_ALIASES.get(host)
    if resolved not in choices:
        raise ValueError(f"unsupported channel {channel or host!r}; choose from {', '.join(choices)}")
    return resolved


def channel_conflict(workspace: Path, channel: str) -> str | None:
    """Why *channel* cannot be installed in *workspace*, or None when nothing excludes it.

    npm and plugin both register Gaia's hooks with Claude Code, so each refuses
    while the other is present; opencode writes no Claude Code wiring and joins either.
    """
    # Imported here: plugin sessions load this module, and the hooks package must stay optional at import.
    from modules.core.plugin_setup import enabled_gaia_plugins, workspace_registers_gaia_hooks  # type: ignore

    beside = "OpenCode can still be added beside it: --channel opencode"
    plugins = enabled_gaia_plugins(workspace) if channel == "npm" else []
    if plugins:
        key, label = plugins[0]
        return (f"the plugin channel is present in {workspace}: {key} is enabled in {label}, "
                "and the npm channel would register Gaia's hooks a second time.\n"
                f"Remove it first: claude plugin uninstall {key} --scope {_PLUGIN_SCOPES[label]}\n{beside}")
    if channel == "plugin" and workspace_registers_gaia_hooks(workspace):
        return (f"the npm channel is present in {workspace}: Gaia's hooks are registered in "
                ".claude/settings.local.json, and the plugin would run them a second time.\n"
                f"Remove it first: {_manifest.uninstall_command(workspace, 'npm')}\n{beside}")
    return None


# ---------------------------------------------------------------------------
# PATH launcher (~/.local/bin/gaia)
# ---------------------------------------------------------------------------
#
# Platform split: the launcher form is chosen by platform. This is a
# hard guard, not a preference -- a bash script has no meaning to the Windows
# shell (PowerShell opens an "open with" dialog on an extensionless file), and
# the POSIX shim's ``{workspace}/node_modules/...`` target does not exist under
# ``npm install -g`` on any platform. So:
#
#   * POSIX  -> one symlink at ``<link>`` to the selected package's declared
#       ``bin/gaia`` entry. Following that link preserves package provenance
#       for the orchestrator's trusted-binary check.
#   * Windows -> ``<link>.cmd`` and ``<link>.ps1``, each of which
#       (a) bakes the resolved workspace path,
#       (b) exports ``GAIA_WORKSPACE_PATH`` so `gaia doctor` resolves the
#           correct workspace from the env instead of deriving it from
#           ``__file__`` (which, via the npm global shim, lands in the npm
#           prefix and yields a false CRITICAL -- see doctor._derive_workspace),
#       (c) execs the ACTUAL installed ``bin/gaia`` dispatcher
#           (``_gaia_entrypoint()`` = ``<package_root>/bin/gaia``), which is
#           valid for BOTH a global (`-g`) and a local install, unlike the
#           legacy POSIX shim's workspace-relative ``node_modules`` path.
#
# PATH precedence vs npm's own shim (Windows): a global npm install of Gaia
# writes its own ``gaia.cmd`` into the npm global prefix (on PATH), and that
# shim execs ``bin/gaia`` WITHOUT setting GAIA_WORKSPACE_PATH. Gaia's launcher
# wins over it only when Gaia's own bin dir (default ``~/.local/bin``) precedes
# the npm prefix on PATH.
#
# Otherwise npm's shim wins, ``__file__`` resolves into the npm prefix, and
# ``doctor._derive_workspace`` derives the npm prefix as the "workspace" and
# emits a false CRITICAL. Two things close it, independent of PATH order:
#   1. `gaia install --path` on Windows PERSISTS GAIA_WORKSPACE_PATH to the USER
#      environment (`setx`, see `_persist_workspace_env`). The next `gaia
#      doctor` is a fresh process that inherits it, so doctor resolves the
#      workspace via the env var regardless of which `gaia` won the PATH.
#   2. `gaia install --path` WARNS when Gaia's launcher dir is not ahead of the
#      npm prefix on PATH (see `_launcher_path_precedence`), so the
#      shadowed-launcher condition is a visible, actionable signal instead of a
#      silent surprise.
#
# On Windows, re-running `gaia install --path` from a different workspace
# rewrites the launchers to point at that workspace and re-persists
# GAIA_WORKSPACE_PATH (last-install-wins, single-valued). POSIX launchers select
# a package, not a workspace.

# Legacy POSIX launcher, retained only to recognize and migrate regular wrappers
# written by earlier versions. New POSIX installs use a package-provenance
# symlink instead.
_LAUNCHER_TEMPLATE = """#!/bin/bash
# gaia -- workspace-bound launcher (workspace path hardcoded at install time)
# Generated by `gaia install`. Re-run install from another workspace to retarget.
exec python3 "{workspace_path}/node_modules/@jaguilar87/gaia/bin/gaia" "$@"
"""

# Windows launchers. Both bake the resolved workspace, export GAIA_WORKSPACE_PATH,
# and dispatch to the ACTUAL installed bin/gaia (global- or local-install safe).
_CMD_LAUNCHER_TEMPLATE = """@echo off
REM gaia -- workspace-bound launcher (generated by `gaia install`)
REM Re-run install from another workspace to retarget. Exports GAIA_WORKSPACE_PATH
REM so `gaia doctor` resolves this workspace instead of deriving from __file__.
set "GAIA_WORKSPACE_PATH={workspace_path}"
set "PYTHONUTF8=1"
"{python}" "{gaia_bin}" %*
"""

_PS1_LAUNCHER_TEMPLATE = """# gaia -- workspace-bound launcher (generated by `gaia install`)
# Re-run install from another workspace to retarget. Exports GAIA_WORKSPACE_PATH
# so `gaia doctor` resolves this workspace instead of deriving from __file__.
$env:GAIA_WORKSPACE_PATH = "{workspace_path}"
$env:PYTHONUTF8 = "1"
& "{python}" "{gaia_bin}" @args
exit $LASTEXITCODE
"""


def _is_windows() -> bool:
    """True on Windows. Isolated so the platform guard is trivially patchable."""
    return sys.platform == "win32"


def _gaia_entrypoint() -> Path:
    """Absolute path to the installed ``bin/gaia`` dispatcher.

    This is ``<package_root>/bin/gaia`` -- the real location of the running
    Gaia package, which resolves correctly under both a global (`npm i -g`)
    and a local install. The legacy POSIX shim's ``{workspace}/node_modules/...``
    assumption breaks under `-g` (there is no workspace-relative node_modules);
    the Windows launchers bake this resolved path instead.
    """
    return _PACKAGE_ROOT / "bin" / "gaia"


def _render_launcher(workspace: Path) -> str:
    """Render the legacy POSIX wrapper for migration detection.

    The workspace must be an absolute, resolved path -- the rendered script
    references it verbatim. Quoting in the template uses double quotes so
    paths with spaces remain a single argument to ``exec``.
    """
    return _LAUNCHER_TEMPLATE.format(workspace_path=str(workspace))


# What 5.x installs wrote at <link>.cmd / <link>.ps1: a bare `python`, no pinned
# interpreter. Recognized by shape so install can replace them; never rendered.
_5X_CMD_LAUNCHER_TEMPLATE = """@echo off
REM gaia -- workspace-bound launcher (generated by `gaia install`)
REM Re-run install from another workspace to retarget. Exports GAIA_WORKSPACE_PATH
REM so `gaia doctor` resolves this workspace instead of deriving from __file__.
set "GAIA_WORKSPACE_PATH={workspace_path}"
python "{gaia_bin}" %*
"""

_5X_PS1_LAUNCHER_TEMPLATE = """# gaia -- workspace-bound launcher (generated by `gaia install`)
# Re-run install from another workspace to retarget. Exports GAIA_WORKSPACE_PATH
# so `gaia doctor` resolves this workspace instead of deriving from __file__.
$env:GAIA_WORKSPACE_PATH = "{workspace_path}"
& python "{gaia_bin}" @args
exit $LASTEXITCODE
"""


def _is_5x_windows_launcher(path: Path, workspace: Path) -> bool:
    """True when *path* holds the .cmd/.ps1 a 5.x install wrote for *workspace*, whichever package it ran."""
    template = _5X_CMD_LAUNCHER_TEMPLATE if path.suffix == ".cmd" else _5X_PS1_LAUNCHER_TEMPLATE
    pattern = (re.escape(template)
               .replace(re.escape("{workspace_path}"), re.escape(str(workspace)))
               .replace(re.escape("{gaia_bin}"), r'[^"\r\n]+'))
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.fullmatch(pattern, text.lstrip("﻿").replace("\r\n", "\n")) is not None


def _legacy_launcher(workspace: Path, link: str = "~/.local/bin/gaia") -> bool:
    """True when *link* (its .cmd/.ps1 on Windows) is what a 5.x install wrote for *workspace*; install migrates it even without --path."""
    path = Path(link).expanduser()
    if _is_windows():
        return any(_is_5x_windows_launcher(path.with_suffix(suffix), workspace) for suffix in (".cmd", ".ps1"))
    if path.is_symlink() or not path.is_file():
        return False
    try:
        return path.read_text(encoding="utf-8") == _render_launcher(workspace)
    except (OSError, UnicodeDecodeError):
        return False


def _render_cmd_launcher(workspace: Path, gaia_bin: Path) -> str:
    """Render the Windows ``gaia.cmd`` launcher (workspace + bin baked in)."""
    return _CMD_LAUNCHER_TEMPLATE.format(
        workspace_path=str(workspace), gaia_bin=str(gaia_bin), python=sys.executable
    )


def _render_ps1_launcher(workspace: Path, gaia_bin: Path) -> str:
    """Render the Windows ``gaia.ps1`` launcher (workspace + bin baked in)."""
    return _PS1_LAUNCHER_TEMPLATE.format(
        workspace_path=str(workspace), gaia_bin=str(gaia_bin), python=sys.executable
    )


def _install_path_launcher(
    target_path: Path | None = None,
    link_path: Path | str = "~/.local/bin/gaia",
    overwrite: bool = False,
    workspace: Path | str | None = None,
    gaia_bin: Path | str | None = None,
) -> dict:
    """Install the selected package's Gaia launcher at `link_path`.

    Platform-guarded: on Windows this writes ``<link>.cmd`` and
    ``<link>.ps1`` (see ``_install_windows_launchers``); on POSIX it writes a
    symlink to the actual ``bin/gaia`` of the package running the installer.
    Resolving the PATH winner therefore reaches the package manifest's declared
    executable rather than an unprovable forwarding wrapper.

    Behavior (POSIX):
      - If `link_path` is the expected symlink: noop.
      - If `link_path` is another symlink: retarget it (legacy migration).
      - If `link_path` is a legacy generated wrapper: migrate it to the symlink.
      - If `link_path` is a directory: skip.
      - If `link_path` is a regular file with different content and
        `overwrite=False`: skip.
      - If `link_path` is a regular file with different content and
        `overwrite=True`: replace.
      - If `link_path` does not exist: create the symlink (and parent dir).

    Args:
        target_path: legacy name for the POSIX package entrypoint target.
        link_path: where the shim is written (default ``~/.local/bin/gaia``).
            On Windows, ``.cmd``/``.ps1`` suffixes are derived from this base.
        overwrite: replace existing different-content files when True.
        workspace: consumer workspace, used by Windows launchers and to
            recognize wrappers generated by older POSIX installs.
        gaia_bin: the selected package's ``bin/gaia`` dispatcher. Defaults to
            ``_gaia_entrypoint()`` for both platforms.

    Returns a dict with `action`, `path`, and `details`. `action` is one
    of: created, replaced, migrated, noop, skipped, error.
    """
    link = Path(link_path).expanduser() if isinstance(link_path, str) else link_path
    link = Path(link).expanduser()

    if workspace is None:
        workspace_resolved = Path.cwd().resolve()
    else:
        workspace_resolved = Path(workspace).expanduser().resolve()

    entry = gaia_bin if gaia_bin is not None else target_path
    entry = Path(entry).expanduser() if entry is not None else _gaia_entrypoint()
    refused = path_launcher.refusal(entry.resolve().parent.parent, link)
    if refused:
        return {"action": "skipped", "path": str(link), "details": refused}

    if _is_windows():
        return _install_windows_launchers(
            link=link,
            workspace=workspace_resolved,
            gaia_bin=entry,
            overwrite=overwrite,
        )

    parent = link.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "action": "error",
            "path": str(link),
            "details": f"failed to create parent {parent}: {exc}",
        }

    expected_target = entry.resolve()
    if not expected_target.is_file():
        return {
            "action": "error",
            "path": str(link),
            "details": f"package entrypoint is not a file: {expected_target}",
        }
    legacy_wrapper = _render_launcher(workspace_resolved)

    def _write_symlink() -> None:
        link.symlink_to(expected_target)

    if link.is_symlink():
        try:
            if link.resolve() == expected_target:
                return {
                    "action": "noop",
                    "path": str(link),
                    "details": "launcher already targets selected package entrypoint",
                }
        except OSError:
            pass
        try:
            link.unlink()
            _write_symlink()
        except OSError as exc:
            return {
                "action": "error",
                "path": str(link),
                "details": f"failed to retarget launcher symlink: {exc}",
            }
        return {
            "action": "migrated",
            "path": str(link),
            "details": "retargeted launcher symlink to selected package entrypoint",
        }

    if link.exists():
        # Regular file or directory in the way.
        if link.is_dir():
            return {
                "action": "skipped",
                "path": str(link),
                "details": "path is a directory; refusing to overwrite",
            }
        try:
            current = link.read_text()
        except OSError as exc:
            return {
                "action": "error",
                "path": str(link),
                "details": f"failed to read existing file: {exc}",
            }
        is_legacy_wrapper = current == legacy_wrapper
        if not is_legacy_wrapper and not overwrite:
            return {
                "action": "skipped",
                "path": str(link),
                "details": (
                    "file exists with different content; "
                    "use --no-path to suppress or remove manually to refresh"
                ),
            }
        try:
            link.unlink()
            _write_symlink()
        except OSError as exc:
            return {
                "action": "error",
                "path": str(link),
                "details": f"failed to replace launcher: {exc}",
            }
        return {
            "action": "migrated" if is_legacy_wrapper else "replaced",
            "path": str(link),
            "details": (
                "migrated generated wrapper to package-provenance symlink"
                if is_legacy_wrapper
                else "replaced previous launcher with package-provenance symlink"
            ),
        }

    # Path does not exist -- create launcher.
    try:
        _write_symlink()
    except OSError as exc:
        return {
            "action": "error",
            "path": str(link),
            "details": f"failed to create launcher symlink: {exc}",
        }
    return {
        "action": "created",
        "path": str(link),
        "details": "package-provenance launcher symlink installed",
    }


def _install_windows_launchers(
    link: Path,
    workspace: Path,
    gaia_bin: Path,
    overwrite: bool = False,
) -> dict:
    """Write the Windows ``gaia.cmd`` + ``gaia.ps1`` launchers.

    Both are derived from ``link`` by suffix: ``<link>.cmd`` and ``<link>.ps1``
    (so a default ``~/.local/bin/gaia`` yields ``gaia.cmd`` / ``gaia.ps1``).
    Each bakes the resolved ``workspace``, exports ``GAIA_WORKSPACE_PATH``, and
    dispatches to ``gaia_bin`` (the actual installed ``bin/gaia``).

    Idempotent and non-destructive, mirroring the POSIX branch:
      - missing            -> created
      - present, matches   -> noop
      - present, drifted   -> replaced (overwrite=True, or a launcher any
                              `gaia install` wrote) / skipped (otherwise)
      - a directory in the way -> skipped

    The aggregate ``action`` is the "strongest" over the two files: error >
    skipped > replaced > created > noop. ``path`` lists both files.
    """
    parent = link.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "action": "error",
            "path": str(link),
            "details": f"failed to create parent {parent}: {exc}",
        }

    encodings = path_launcher.LAUNCHER_ENCODINGS
    targets = [
        (link.with_suffix(".cmd"), _render_cmd_launcher(workspace, gaia_bin), encodings[".cmd"]),
        (link.with_suffix(".ps1"), _render_ps1_launcher(workspace, gaia_bin), encodings[".ps1"]),
    ]

    # Rank so the aggregate reports the most significant per-file outcome.
    rank = {"noop": 0, "created": 1, "replaced": 2, "skipped": 3, "error": 4}
    per_file: list[str] = []
    worst = "noop"

    for path, content, encoding in targets:
        replace = overwrite or path_launcher.is_generated(path)
        action = _write_windows_launcher_file(path, content, overwrite=replace, encoding=encoding)
        per_file.append(f"{path.name}={action}")
        if rank[action] > rank[worst]:
            worst = action

    return {
        "action": worst,
        "path": ", ".join(str(p) for p, _, _ in targets),
        "details": "; ".join(per_file),
    }


def _write_windows_launcher_file(path: Path, content: str, overwrite: bool,
                                 encoding: str | None = None) -> str:
    """Write one Windows launcher file idempotently in *encoding* (None: the locale codec).

    Returns the action string. A file that does not decode in *encoding*, such as
    a .ps1 written in ANSI by an earlier version, counts as different content.
    """
    if path.is_dir():
        return "skipped"
    if path.exists():
        try:
            current = path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            current = None
        except OSError:
            return "error"
        if current == content:
            return "noop"
        if not overwrite:
            return "skipped"
        try:
            path.write_text(content, encoding=encoding)
        except OSError:
            return "error"
        return "replaced"
    try:
        path.write_text(content, encoding=encoding)
    except OSError:
        return "error"
    return "created"


# Old name of _install_path_launcher; tests/cli/test_install.py still imports it.
_create_path_symlink = _install_path_launcher


# ---------------------------------------------------------------------------
# Windows: persist GAIA_WORKSPACE_PATH + PATH-shadow warning
# ---------------------------------------------------------------------------
#
# On Windows the launcher only exports GAIA_WORKSPACE_PATH PROCESS-scoped (see
# the launcher templates). If npm's own `gaia.cmd` wins the PATH lookup, Gaia's
# launcher never runs, the env var is never set, and doctor derives the npm
# prefix as the workspace -> false CRITICAL. Persisting the var at USER scope
# (`setx`) makes doctor resolve the workspace regardless of which `gaia` wins,
# because the next `gaia doctor` is a NEW process that inherits the user env.


def _launcher_manifest_paths() -> list[Path]:
    """Every path `--path` may create outside the workspace, parents included."""
    link = Path("~/.local/bin/gaia").expanduser()
    if _is_windows():
        return [link.with_name("gaia.cmd"), link.with_name("gaia.ps1"), link.parent, link.parent.parent]
    return [link, link.parent, link.parent.parent]


def _persist_workspace_env(workspace: Path) -> dict:
    """Windows only: persist GAIA_WORKSPACE_PATH to the USER environment.

    Uses ``setx GAIA_WORKSPACE_PATH "<workspace>"`` -- a documented, built-in
    Windows command that writes the value under HKCU\\Environment and broadcasts
    WM_SETTINGCHANGE. Chosen over a direct ``winreg.SetValueEx`` because it is
    a single self-contained call (no manual broadcast, no HKCU key handling),
    and it mirrors the subprocess pattern the rest of this module already uses
    (bootstrap, seeders). ``setx`` truncates at 1024 chars, which a workspace
    path never approaches.

    Semantics: last-install-wins, single-valued -- coherent with the launcher,
    which bakes exactly one workspace. ``setx`` applies to FUTURE processes
    (the current shell keeps its old value), which is precisely what doctor
    needs: the next `gaia doctor` invocation is a new process.

    Returns a step-result dict (``action``/``details``) compatible with
    ``_report_step``. Never raises -- a failure here is advisory (the
    process-scoped launcher export still covers the launcher path).
    """
    if not _is_windows():
        return {"action": "noop", "details": "not Windows -- no env persistence needed"}

    value = str(workspace)
    try:
        result = subprocess.run(
            ["setx", "GAIA_WORKSPACE_PATH", value],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return {"action": "error", "details": f"setx invocation failed: {exc}"}

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown error").strip()[:200]
        return {"action": "error", "details": f"setx exited {result.returncode}: {detail}"}

    return {
        "action": "created",
        "details": f"GAIA_WORKSPACE_PATH persisted (user env) -> {value}",
    }


def _npm_config_prefix_posix() -> "Path | None":
    """Best-effort npm global prefix: on POSIX the dir whose ``bin/`` holds the
    global ``gaia`` shim, on Windows the dir that holds it directly.

    ``npm`` is located through PATH first because on Windows it is ``npm.cmd``,
    which a bare ``npm`` argv cannot start.

    Resolution order (first hit wins): the ``NPM_CONFIG_PREFIX`` env var, then
    ``npm config get prefix`` (offline, no network -- it reads local config),
    then the ``~/.npm-global`` directory when it exists. Feeds only an ADVISORY warning, so a heuristic is
    acceptable; a missing/unresolvable prefix returns None (the precedence check
    then only verifies Gaia's own dir is present).
    """
    for var in ("NPM_CONFIG_PREFIX", "npm_config_prefix"):
        val = os.environ.get(var)
        if val:
            return Path(val).expanduser()
    try:
        result = subprocess.run(
            [shutil.which("npm") or "npm", "config", "get", "prefix"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        out = (result.stdout or "").strip()
        if result.returncode == 0 and out and out.lower() not in ("undefined", "null"):
            return Path(out).expanduser()
    except (OSError, subprocess.TimeoutExpired):
        pass
    default = Path("~/.npm-global").expanduser()
    return default if default.is_dir() else None


def _npm_global_prefix() -> "Path | None":
    """Best-effort directory where npm writes the global ``gaia`` shim.

    Cross-platform: on Windows npm writes ``gaia.cmd`` directly into
    ``%APPDATA%\\npm``; on POSIX npm writes the ``gaia`` shim into
    ``<prefix>/bin`` (see ``_npm_config_prefix_posix``). Returns None when the
    location cannot be resolved (then the precedence check only verifies Gaia's
    own dir is present). Feeds only an ADVISORY warning, so a heuristic is fine.
    """
    prefix = _npm_config_prefix_posix()
    if _is_windows():
        appdata = os.environ.get("APPDATA")
        return prefix or (Path(appdata) / "npm" if appdata else None)
    return prefix / "bin" if prefix is not None else None


def _launcher_path_precedence(
    gaia_bin_dir: Path,
    npm_prefix: "Path | None",
    path_dirs: "list[str]",
) -> "str | None":
    """Return an actionable warning when Gaia's launcher will NOT win the
    ``gaia`` name resolution against npm's own shim -- else None.

    Pure and platform-agnostic (every input is passed in), so it is unit-
    testable on any OS. Entries are compared after ``os.path.normpath`` and
    ``os.path.normcase``, so case and separators fold on Windows only.

    Two shadowing conditions produce a warning:
      1. Gaia's launcher dir is not on PATH at all -> npm's shim always wins.
      2. The npm prefix precedes Gaia's dir on PATH -> npm's shim wins.
    """
    def _norm(p) -> str:
        return os.path.normcase(os.path.normpath(str(p)))

    normalized = [_norm(p) for p in path_dirs if p]
    gaia_norm = _norm(gaia_bin_dir)

    gaia_idx = normalized.index(gaia_norm) if gaia_norm in normalized else None

    if gaia_idx is None:
        return (
            f"{gaia_bin_dir} is not on PATH -- npm's own `gaia` shim will run "
            "instead of Gaia's workspace-bound launcher. Add that dir to PATH "
            "(ahead of the npm prefix) so `gaia` resolves to Gaia's launcher."
        )

    if npm_prefix is not None:
        npm_norm = _norm(npm_prefix)
        npm_idx = normalized.index(npm_norm) if npm_norm in normalized else None
        if npm_idx is not None and npm_idx < gaia_idx:
            return (
                f"the npm prefix ({npm_prefix}) precedes Gaia's launcher dir "
                f"({gaia_bin_dir}) on PATH -- npm's `gaia` shim wins, so the "
                "workspace-bound launcher will not run. Move Gaia's dir ahead "
                "of the npm prefix on PATH."
            )

    return None


def _warn_launcher_shadowed(link: "Path | str", quiet: bool) -> "str | None":
    """Emit an actionable warning when the launcher dir will not win ``gaia``
    name resolution against a global npm shim -- on BOTH Windows and POSIX.

    The plain ``PATH launcher: ...=created`` step line is misleading when the
    launcher is shadowed on PATH (it reports creation, not effectiveness); this
    converts that into a visible, actionable signal. Returns the warning message
    (also printed to stderr unless quiet) or None when not shadowed.

    Windows: npm writes ``gaia.cmd`` into its prefix under ``npm install -g``, so
    the check runs on dir precedence alone (the shim is assumed present in the
    install context).

    POSIX: a bare dir-precedence check would over-warn, because npm's prefix
    (e.g. ``/usr/local/bin``) commonly precedes ``~/.local/bin`` even when NO
    global ``gaia`` exists there. So on POSIX the check first confirms npm's
    global bin actually holds a ``gaia`` shim DISTINCT from Gaia's own
    launcher; only then does it evaluate precedence.
    """
    gaia_bin_dir = Path(link).expanduser().parent
    npm_prefix = _npm_global_prefix()

    if not _is_windows():
        # Only meaningful when npm's global bin actually holds a distinct `gaia`
        # shim -- otherwise nothing shadows Gaia's launcher.
        if npm_prefix is None:
            return None
        npm_gaia = npm_prefix / "gaia"
        try:
            if not npm_gaia.exists():
                return None
            launcher = Path(link).expanduser()
            if launcher.exists() and os.path.samefile(npm_gaia, launcher):
                # npm's `gaia` IS Gaia's launcher (e.g. same file via npm link) --
                # aligned, nothing to warn about.
                return None
        except OSError:
            return None

    warning = _launcher_path_precedence(
        gaia_bin_dir=gaia_bin_dir,
        npm_prefix=npm_prefix,
        path_dirs=os.environ.get("PATH", "").split(os.pathsep),
    )
    if warning and not quiet:
        print(f"  [!] PATH launcher: {warning}", file=sys.stderr)
    return warning


def _warn_launcher_dir_absent(link: "Path | str", quiet: bool) -> "str | None":
    """Warn when the launcher's own directory is entirely absent from PATH, so
    a bare ``gaia`` cannot resolve at all -- on BOTH Windows and POSIX.

    This is orthogonal to ``_warn_launcher_shadowed`` (which covers the case
    where a DISTINCT npm global ``gaia`` shim WINS the name lookup). Here the
    condition is unambiguous: the launcher file was written, but its directory
    (default ``~/.local/bin``) is on no PATH entry, so the shell will never find
    ``gaia`` regardless of any npm shim. Without this signal, the
    ``PATH launcher: ...=created`` step line misleads the user into believing a
    bare ``gaia`` now works.

    It fires ONLY on the dir-absent case, never on npm precedence (that is
    ``_warn_launcher_shadowed``'s concern). Entries are compared as
    ``_launcher_path_precedence`` does (``normpath`` + ``normcase``). Returns
    the warning (also printed to stderr unless quiet) or None when the launcher
    dir is already on PATH.
    """
    launcher_dir = Path(link).expanduser().parent

    def _norm(p) -> str:
        return os.path.normcase(os.path.normpath(str(p)))

    path_dirs = {
        _norm(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p
    }
    if _norm(launcher_dir) in path_dirs:
        return None

    warning = (
        f"{launcher_dir} is not on PATH -- a bare `gaia` will not resolve yet. "
        f'Add it to PATH (e.g. add `export PATH="{launcher_dir}:$PATH"` to your '
        "shell profile), or invoke Gaia through your package manager "
        "(`npx gaia ...`) until you do."
    )
    if not quiet:
        print(f"  [!] PATH launcher: {warning}", file=sys.stderr)
    return warning


# ---------------------------------------------------------------------------
# Bootstrap invocation
# ---------------------------------------------------------------------------

def _run_bootstrap(db_path: str | None, verbose: bool, quiet: bool) -> dict:
    """Run `gaia migrate apply --apply-after-backup` (engine: bootstrap_database.py) and return a structured result.

    Returns a dict with:
      - ``rc``: int exit code (0 on success).
      - ``detail``: str -- short human-readable summary, suitable for the
        install-error marker. Empty string on success.

    Always captures stdout/stderr so the caller (_install_channels) has the
    failure detail available for ``_write_install_error_marker`` even
    under the verbose branch. Output is re-emitted to the parent's
    streams to preserve the original UX (visible bootstrap progress in
    verbose mode; failure-only spill in quiet mode).
    """
    if not _BOOTSTRAP_SCRIPT.is_file():
        msg = f"bootstrap script not found at {_BOOTSTRAP_SCRIPT}"
        print(f"gaia install: {msg}; this Gaia package is incomplete. Reinstall it: `{_reinstall_command()}`, "
              "then run `gaia doctor`.", file=sys.stderr)
        return {"rc": 1, "detail": msg}

    try:
        result = migrate.run("apply", db_path=db_path, capture=True, after_backup=True)
    except OSError as exc:
        msg = f"failed to invoke python bootstrapper -- {exc}"
        print(f"gaia install: {msg}. Next: `gaia doctor` checks the Python the hooks and the CLI start with.",
              file=sys.stderr)
        return {"rc": 1, "detail": msg}

    # Without --verbose, --quiet shows the output only when bootstrap fails.
    if verbose or not quiet:
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
    elif result.returncode != 0:
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)

    if result.returncode == 0:
        return {"rc": 0, "detail": ""}

    detail = _summarize_bootstrap_failure(
        rc=result.returncode,
        stdout=result.stdout or "",
        stderr=result.stderr or "",
    )
    return {"rc": result.returncode, "detail": detail}


def _reinstall_command() -> str:
    version = _install_helpers._read_plugin_version(_PACKAGE_ROOT) or "<version>"
    return f"npm install @jaguilar87/gaia@{version} --save-exact (in the install folder)"


def _bootstrap_next_step(db_path: str) -> str:
    shown = f'"{db_path}"' if " " in db_path else db_path
    db = "" if Path(db_path) == Path(_resolved_db_path()) else f" --db {shown}"
    return (f"the database step failed and nothing after it ran. Next: `gaia migrate diagnose{db}` names the "
            "failing step and the route left (no signature needed); keep a verified copy first with "
            f"`gaia migrate backup{db}`.")


def _stranding_refusal(workspace: Path, db_path: str, rewrites_launcher: bool) -> str | None:
    """Why the pending chain may not run: the copies on this machine it would leave unable to write *db_path*, with the steps that upgrade each; None when it strands none."""
    if not Path(db_path).is_file():
        return None
    from cli import _install_state  # noqa: PLC0415

    try:
        store_report = migrate.plan_report(db_path)
    except (OSError, RuntimeError):
        return None
    if store_report.get("direction") != "behind":
        return None
    machine = _install_state.Machine.current(workspace, Path("~/.claude/settings.json").expanduser(),
                                             Path("~/.claude/plugins").expanduser())
    report = _install_state.read(dataclasses.replace(machine, db_path=Path(db_path)),
                                 store_plan=lambda _path: store_report)
    stranded = [copy for copy in _install_state.stranded_copies(report)
                if not (rewrites_launcher and copy["channel"] == "launcher")]
    if not stranded:
        return None
    version = _install_helpers._read_plugin_version(_PACKAGE_ROOT) or "<version>"
    lines = [f"the migration chain {store_report['chain']} lets only builds of schema v{stranded[0]['needs']} or "
             f"later write {db_path}, and these copies on this machine would be left unable to write it:"]
    lines += [f"  {copy['label']} {copy['version']} ({copy['root']}) writes schema v{copy['expects']}" for copy in stranded]
    lines += ["", f"Upgrade them first. `gaia doctor --target {version}` lists every step; these are theirs:"]
    channels = {copy["channel"] for copy in stranded}
    for step in _install_state.plan(report, version)["steps"]:
        if step["channel"] not in channels or step["migrates"]:
            continue
        if step["command"]:
            lines.append(f"  {step['command']}" + (f"   (in {step['cwd']})" if step["cwd"] else ""))
        elif step["file"]:
            lines.append(f"  edit {step['file']}: {step['detail']}")
        else:
            lines.append(f"  {step['detail']}")
    if "launcher" in channels:
        lines.append("  add --path to this command: the `gaia` launcher then runs this copy")
    lines += ["", "Then re-run this command. To migrate anyway and leave those copies unable to write, "
              "re-run it with --accept-stranding. Nothing changed."]
    return "\n".join(lines)


def _install_db_path(db_path: str | None) -> str:
    """The database install bootstraps and seeds: ``--db-path`` when given, else the one every gaia call resolves.

    Resolved here and handed to bootstrap explicitly, since
    scripts/bootstrap_database.py reads GAIA_DB alone and would otherwise
    ignore GAIA_DATA_DIR.
    """
    return str(Path(db_path).expanduser().resolve() if db_path else _resolved_db_path())


def _seed_contract_permissions(db_path: str | None, quiet: bool) -> dict:
    """Invoke seed_contract_permissions to populate agent_contract_permissions.

    Returns a step-result dict compatible with ``_report_step``.  Never raises
    -- seeding failures are logged and reported as action='error' so the install
    continues rather than being aborted for a non-critical step.
    """
    if not _SEED_CONTRACT_PERMS.is_file():
        return {
            "action": "skipped",
            "details": f"seeder not found at {_SEED_CONTRACT_PERMS}",
        }

    env = os.environ.copy()
    cmd = [sys.executable, str(_SEED_CONTRACT_PERMS), "--db-path", _install_db_path(db_path)]

    try:
        result = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"action": "error", "details": f"seeder invocation failed: {exc}"}

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown error").strip()[:200]
        if not quiet:
            sys.stderr.write(f"  [!] contract-permissions seeder: {detail}\n")
        return {"action": "error", "details": detail}

    # Extract summary line from stdout for the step report.
    summary = (result.stdout or "").strip().split("\n")[-1]
    return {"action": "created", "details": summary}


def _seed_surface_routing(db_path: str | None, quiet: bool) -> dict:
    """Invoke seed_surface_routing to populate the surface_routing table.

    Mirror of ``_seed_contract_permissions``: reads each agent's ``routing:``
    frontmatter block and seeds the routing table that
    surface_router.py reads. Returns a
    step-result dict compatible with ``_report_step``. Never raises -- seeding
    failures are logged and reported as action='error' so the install continues.
    """
    if not _SEED_SURFACE_ROUTING.is_file():
        return {
            "action": "skipped",
            "details": f"seeder not found at {_SEED_SURFACE_ROUTING}",
        }

    env = os.environ.copy()
    cmd = [sys.executable, str(_SEED_SURFACE_ROUTING), "--db-path", _install_db_path(db_path)]

    try:
        result = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"action": "error", "details": f"seeder invocation failed: {exc}"}

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "unknown error").strip()[:200]
        if not quiet:
            sys.stderr.write(f"  [!] surface-routing seeder: {detail}\n")
        return {"action": "error", "details": detail}

    summary = (result.stdout or "").strip().split("\n")[-1]
    return {"action": "created", "details": summary}


def _workspace_status(workspace: Path, db_path: str | None) -> dict:
    """Say whether *workspace* is inside a declared workspace; a failure is reported, never fatal."""
    from gaia.install_root import workspace_status

    try:
        return workspace_status(
            workspace, database=Path(db_path).expanduser().resolve() if db_path else None
        )
    except Exception as exc:
        return {"action": "error", "details": f"{type(exc).__name__}: {exc}"}


def _summarize_bootstrap_failure(*, rc: int, stdout: str, stderr: str) -> str:
    """Build a short detail string for the install-error marker.

    The marker file is read by `gaia doctor`, which shows the detail
    inline. It carries the last stderr (else stdout) line naming an error or
    failure; failing that, the first non-empty stderr line; the summary is
    capped at 220 chars.
    """
    candidates: list[str] = []
    for chunk in (stderr, stdout):
        for raw in reversed(chunk.splitlines()):
            line = raw.strip()
            if not line:
                continue
            lower = line.lower()
            if (
                "error" in lower
                or "fail" in lower
                or "parse error" in lower
                or "no such" in lower
            ):
                candidates.append(line)
                break

    if candidates:
        summary = candidates[0]
    elif stderr.strip():
        for raw in stderr.splitlines():
            line = raw.strip()
            if line:
                summary = line
                break
        else:
            summary = f"bootstrap exited rc={rc}"
    else:
        summary = f"bootstrap exited rc={rc} (no stderr captured)"

    if len(summary) > 220:
        summary = summary[:217] + "..."
    return f"bootstrap rc={rc}: {summary}"


# ---------------------------------------------------------------------------
# Install-error marker (~/.gaia/last-install-error.json)
# ---------------------------------------------------------------------------
#
# `gaia doctor` reads this file to surface install failures that happened
# under `--postinstall` (where we cannot abort npm). Interactive `gaia install`
# clears it on success and does not write it on failure (the user sees the
# error in stderr already).

_INSTALL_ERROR_MARKER = Path("~/.gaia/last-install-error.json").expanduser()


def _write_install_error_marker(*, workspace: Path, step: str, detail: str) -> None:
    """Persist a structured install-error marker for `gaia doctor` to pick up.

    Best-effort: failure to write the marker is never fatal (we are already
    in an error path; raising here would mask the original problem).
    """
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "step": step,
        "detail": detail,
        "workspace": str(workspace),
    }
    try:
        _INSTALL_ERROR_MARKER.parent.mkdir(parents=True, exist_ok=True)
        _INSTALL_ERROR_MARKER.write_text(json.dumps(payload, indent=2) + "\n")
    except OSError:
        pass  # marker is advisory; never block the install path on it


def _clear_install_error_marker() -> None:
    """Remove the install-error marker if present (called on a clean install)."""
    try:
        _INSTALL_ERROR_MARKER.unlink()
    except FileNotFoundError:
        return
    except OSError:
        return


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _print_header(*, command: str, postinstall: bool, quiet: bool, workspace: Path) -> None:
    if quiet:
        return
    action = "Updating" if command.endswith("update") else "Installing"
    print(f"\n  {action} Gaia{' (postinstall)' if postinstall else ''}...")
    print(f"  workspace: {workspace}")
    print()


def _report_step(*, name: str, result: dict, quiet: bool, verbose: bool) -> None:
    """Print a one-line result for a helper step."""
    if quiet:
        return
    action = result.get("action", "unknown")
    details = result.get("details", "")
    if action == "noop" and not verbose and not result.get("unmanaged"):
        return
    icon = {
        "created": "+",
        "updated": "~",
        "noop": "=",
        "migrated": "~",
        "skipped": "-",
        "error": "!",
    }.get(action, "?")
    print(f"  [{icon}] {name}: {details}")


def _configure_host(
    host: str,
    *,
    workspace: Path,
    postinstall: bool,
    quiet: bool,
    verbose: bool,
    strict: bool = False,
) -> bool:
    """Wire one host into *workspace*; return whether it was configured.

    Host-scoped only: everything global (DB bootstrap, permission and routing
    seeds) runs once in `_install_channels` before this is called, so wiring N hosts
    re-runs none of it. Returns False instead of an exit code because with
    several hosts requested one host's failure must not decide the command's
    outcome.
    """
    if host == "opencode":
        opencode_res = _install_helpers.configure_opencode_plugin(workspace)
        _report_step(name="OpenCode plugin", result=opencode_res, quiet=quiet, verbose=verbose)
        if strict:
            return opencode_res.get("action") in ("created", "updated", "noop")
        return opencode_res.get("action") != "error"

    identity_res = _install_helpers.verify_orchestrator_artifact()
    if identity_res["action"] == "error":
        print(f"gaia install: {identity_res['details']}. Reinstall the package: `{_reinstall_command()}`, "
              "then re-run this command.", file=sys.stderr)
        return False

    claude_dir = workspace / ".claude"
    if not claude_dir.exists():
        try:
            claude_dir.mkdir(parents=True, exist_ok=True)
            if not quiet:
                print(f"  [+] workspace: created {claude_dir}")
        except OSError as exc:
            if not quiet:
                print(
                    f"  [!] workspace: failed to create {claude_dir}: {exc}. Make {workspace} writable, "
                    f"or pass --workspace <a writable folder>, then re-run this command.",
                    file=sys.stderr,
                )
            return False

    perms_res = _install_helpers.merge_local_permissions(workspace)
    _report_step(name="permissions", result=perms_res, quiet=quiet, verbose=verbose)
    if strict and perms_res.get("action") not in ("created", "updated", "noop"):
        return False

    hooks_res = _install_helpers.merge_local_hooks(workspace)
    _report_step(name="hooks", result=hooks_res, quiet=quiet, verbose=verbose)
    if strict and hooks_res.get("action") not in ("created", "updated", "noop"):
        return False

    worktree_res = _install_helpers.merge_worktree_settings(workspace)
    _report_step(name="worktree", result=worktree_res, quiet=quiet, verbose=verbose)
    if strict and worktree_res.get("action") not in ("created", "updated", "noop"):
        return False

    sym_res = _install_helpers.manage_symlinks(workspace)
    _report_step(name="symlinks", result=sym_res, quiet=quiet, verbose=verbose)
    if strict and sym_res.get("action") not in ("created", "updated", "noop"):
        return False

    registry_source = "npm-postinstall" if postinstall else "cli-install"
    reg_res = _install_helpers.register_plugin(workspace, source=registry_source)
    _report_step(name="plugin-registry", result=reg_res, quiet=quiet, verbose=verbose)
    if strict:
        return reg_res.get("action") in ("created", "updated", "noop")
    return True


def _print_next_steps(
    *,
    quiet: bool,
    postinstall: bool,
    hosts: Sequence[str],
) -> None:
    """Print the post-install steps for the wired hosts, `gaia doctor` once."""
    if quiet:
        return
    restart_steps: list[str] = []
    open_steps: list[str] = []
    for host in hosts:
        if host == "opencode":
            restart_steps.append("Restart OpenCode to load the Gaia plugin.")
            open_steps.append(
                "To let OpenCode run subagents in the background, add this line to "
                f"your shell profile: {_manifest.OPENCODE_BACKGROUND_SUBAGENTS_EXPORT}")
        elif postinstall:
            restart_steps.append("Restart Claude Code to pick up new hooks/agents.")
        else:
            open_steps.append("Open Claude Code in this workspace.")

    verify = "Run `gaia doctor` to verify the installation."
    # A restart is what makes freshly installed hooks live, so it leads when
    # there is one; with nothing to restart, verifying leads instead. `gaia
    # doctor` covers the whole install, so it is listed once however many hosts
    # were wired.
    if restart_steps:
        steps = [*restart_steps, *open_steps, verify]
    else:
        steps = [verify, *open_steps]

    print()
    print("  Gaia ready. Next steps:")
    for index, step in enumerate(steps, start=1):
        print(f"    {index}. {step}")
    print()


# ---------------------------------------------------------------------------
# Plugin interface
# ---------------------------------------------------------------------------

def register(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the 'install' subcommand."""
    p = subparsers.add_parser(
        "install",
        help="First-time setup: bootstrap DB, configure workspace, write registry",
        description=(
            "Bootstrap or refresh Gaia for this workspace + machine.\n"
            "\n"
            "Idempotent end to end: re-running over an existing setup applies\n"
            "schema migrations, re-seeds permissions, and repairs broken symlinks\n"
            "without destroying user state.\n"
            "\n"
            "Without --channel it reuses the channels this workspace recorded,\n"
            "defers Claude Code to the Gaia plugin when one is enabled (removing\n"
            "the npm hook wiring it would duplicate), and otherwise wires npm.\n"
            "\n"
            "The database step backs the database up, verifies the copy, then\n"
            "applies the whole chain in one transaction -- including a chain\n"
            "that reaches existing rows. A database newer than this package is\n"
            "refused untouched. A chain that would leave another Gaia copy on\n"
            "this machine unable to write is refused before anything changes,\n"
            "naming the steps that upgrade that copy (--accept-stranding overrides).\n"
            "One install runs at a time (install.lock).\n"
            "\n"
            "Install declares no workspace and scans nothing. It reports the\n"
            "declared workspace holding the folder (or --workspace), or, when\n"
            "none does, the command that declares one:\n"
            "  gaia workspace declare <name> <path>\n"
            "Then `gaia scan --workspace <name>` indexes its repos.\n"
            "\n"
            "There is no npm postinstall hook -- bootstrap is lazy, triggered\n"
            "by the first `gaia` CLI invocation. Typically called by:\n"
            "  - the user, manually, to re-bootstrap the DB or workspace\n"
            "  - a non-interactive caller passing --postinstall for fail-soft output\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_install_arguments(p)
    return p


def add_install_arguments(p: argparse.ArgumentParser) -> None:
    """The flags of `gaia install`, shared by its alias `gaia update`."""
    p.add_argument(
        "--postinstall",
        action="store_true",
        default=False,
        help="Mark this invocation as the npm postinstall path (adjusts output)",
    )
    p.add_argument(
        "--quiet",
        action="store_true",
        default=False,
        help="Suppress informational output; only errors print",
    )
    p.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=False,
        help="Stream bootstrap.sh output verbatim and report every step",
    )
    p.add_argument(
        "--db-path",
        dest="db_path",
        type=str,
        default=None,
        help="Override DB path (default: ~/.gaia/gaia.db, via GAIA_DB env var)",
    )
    p.add_argument(
        "--workspace",
        dest="workspace",
        type=str,
        default=None,
        help="Workspace where .claude/ is configured (default: cwd)",
    )
    selection = p.add_mutually_exclusive_group()
    selection.add_argument(
        "--channel",
        choices=tuple(PACKAGE_CHANNELS),
        default=None,
        help=(
            "Channel to wire, overriding the choice a bare install makes: npm wires Claude Code through "
            "this package, opencode wires OpenCode. npm refuses while the Claude Code plugin is "
            "enabled for the workspace and names how to remove it; opencode joins "
            "either. The Claude Code plugin itself is installed with `claude plugin "
            "install gaia@gaia-marketplace`."
        ),
    )
    selection.add_argument(
        "--host",
        choices=SUPPORTED_HOSTS,
        default=None,
        help="Alias kept for compatibility: claude_code = --channel npm, opencode = --channel opencode",
    )
    p.add_argument(
        "--skip-workspace",
        dest="skip_workspace",
        action="store_true",
        default=False,
        help="Skip workspace configuration; only bootstrap the DB",
    )
    p.add_argument(
        "--path",
        dest="path",
        action="store_true",
        default=False,
        help=(
            "Also write the `gaia` launcher to ~/.local/bin (gaia.cmd/gaia.ps1 "
            "on Windows) and persist GAIA_WORKSPACE_PATH with setx on Windows. "
            "Recorded in the manifest, so `gaia uninstall` takes them back."
        ),
    )
    # Retired opt-out, accepted so existing callers keep working: nothing is
    # written outside the workspace unless --path asks for it.
    p.add_argument("--no-path", dest="no_path", action="store_true", help=argparse.SUPPRESS)
    p.add_argument(
        "--strict-wiring",
        action="store_true",
        help="Fail if any requested host or required wiring step fails or is skipped",
    )
    p.add_argument(
        "--accept-stranding",
        dest="accept_stranding",
        action="store_true",
        default=False,
        help=(
            "Apply a migration chain that leaves older Gaia copies on this machine unable to write the "
            "database. Without it the install refuses before changing anything, naming each such copy "
            "and the `gaia doctor --target` steps that upgrade it."
        ),
    )


def recorded_channels(workspace: Path) -> tuple[str, ...]:
    """The package channels `gaia install` recorded in *workspace*'s manifest, in wiring order."""
    recorded = (_manifest.load(workspace) or {}).get("package_channels", ())
    return tuple(channel for channel in PACKAGE_CHANNELS if channel in recorded)


def detect_channels(workspace: Path) -> tuple[str, ...]:
    """The package channels a bare `gaia install` wires in *workspace*, decided without asking.

    The recorded channels are reused; an enabled Gaia plugin owns Claude Code,
    so npm is dropped there; a workspace with nothing recorded gets npm; a
    workspace carrying an opencode.json also gets opencode.
    """
    from modules.core.plugin_setup import enabled_gaia_plugins  # type: ignore

    channels = set(recorded_channels(workspace)) or {"npm"}
    if (workspace / "opencode.json").is_file():
        channels.add("opencode")
    if enabled_gaia_plugins(workspace):
        channels.discard("npm")
    return tuple(channel for channel in PACKAGE_CHANNELS if channel in channels)


def _install_workspace(args: argparse.Namespace) -> Path:
    workspace_arg = getattr(args, "workspace", None)
    if workspace_arg:
        return Path(workspace_arg).expanduser().resolve()
    return Path(os.environ.get("INIT_CWD", os.getcwd())).resolve()


def cmd_install(args: argparse.Namespace) -> int:
    """Execute the install subcommand; without --channel the workspace decides (detect_channels)."""
    no_channel = getattr(args, "channel", None) is None and getattr(args, "host", None) is None
    if no_channel and getattr(args, "skip_workspace", False):
        return install_channels(args, ())
    if no_channel:
        return install_channels(args, detect_channels(_install_workspace(args)))
    try:
        channel = resolve_channel(getattr(args, "channel", None), getattr(args, "host", None),
                                  tuple(PACKAGE_CHANNELS))
    except ValueError as exc:
        print(f"gaia install: {exc}\nNext: gaia install --channel <one of those>", file=sys.stderr)
        return 1
    return install_channels(args, (channel,))


INSTALL_LOCK_NAME = "install.lock"
INSTALL_LOCK_TIMEOUT_SECONDS = 30.0


def install_channels(args: argparse.Namespace, channels: Sequence[str], *, command: str = "gaia install") -> int:
    """Run `_install_channels` holding the install lock beside the database, so concurrent runs never interleave.

    A workspace folder that does not exist is refused before anything is
    written, unless the run skips the workspace or is the fail-soft postinstall.
    """
    from modules.core.filelock import LockTimeout, exclusive_file_lock  # type: ignore

    from gaia.install_root import machine_wide_target  # noqa: PLC0415

    workspace = _install_workspace(args)
    exempt = getattr(args, "skip_workspace", False) or getattr(args, "postinstall", False)
    refused = None if getattr(args, "skip_workspace", False) else machine_wide_target(workspace)
    if refused:
        print(f"{command}: refused, {refused}; nothing changed. Next: {command} --workspace <that folder>",
              file=sys.stderr)
        return 1
    if not exempt and not workspace.is_dir():
        print(f"{command}: refused, workspace folder {workspace} does not exist; nothing changed. "
              f"Next: {command} --workspace <an existing folder>", file=sys.stderr)
        return 1
    lock_path = Path(_install_db_path(getattr(args, "db_path", None))).parent / INSTALL_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_file_lock(lock_path, timeout=INSTALL_LOCK_TIMEOUT_SECONDS):
            return _install_channels(args, channels, command=command)
    except LockTimeout:
        print(f"{command}: refused, another install holds {lock_path}; nothing changed. "
              f"Next: re-run `{command}` once that install has finished.", file=sys.stderr)
        return 1


def _install_channels(args: argparse.Namespace, channels: Sequence[str], *, command: str) -> int:
    """Bootstrap the DB once, then wire each of *channels* into the workspace and record them."""
    from gaia.hook_shell import claude_code_version_finding, describe_hook_shell, missing_hook_shell, resolve_hook_shell
    from modules.core.plugin_setup import enabled_gaia_plugins, sync_workspace_hooks  # type: ignore

    hosts = tuple(PACKAGE_CHANNELS[channel] for channel in channels)
    shell_problem = missing_hook_shell(hosts, _install_workspace(args))
    if shell_problem:
        print(f"{command}: refused, {shell_problem} Then re-run `{command}`.", file=sys.stderr)
        return 1
    # No documented signal names the host that will load the plugin, so an
    # old version only warns here; doctor grades the running host.
    version_finding = claude_code_version_finding() if "claude_code" in hosts else None
    if version_finding:
        print(f"{command}: warning, {version_finding.message}", file=sys.stderr)
    postinstall = bool(getattr(args, "postinstall", False))
    quiet = bool(getattr(args, "quiet", False))
    verbose = bool(getattr(args, "verbose", False))
    db_path = _install_db_path(getattr(args, "db_path", None))
    skip_workspace = bool(getattr(args, "skip_workspace", False))
    opt_path = bool(getattr(args, "path", False))
    strict_wiring = bool(getattr(args, "strict_wiring", False))
    workspace = _install_workspace(args)
    if not skip_workspace:
        for channel in channels:
            conflict = channel_conflict(workspace, channel)
            if conflict:
                print(f"{command}: {conflict}", file=sys.stderr)
                return 1
    if not getattr(args, "accept_stranding", False):
        stranding = _stranding_refusal(workspace, db_path, rewrites_launcher=opt_path)
        if stranding:
            print(f"{command}: refused, {stranding}", file=sys.stderr)
            if postinstall:
                _write_install_error_marker(workspace=workspace, step="stranding", detail=stranding)
                return 0
            return 1

    _print_header(command=command, postinstall=postinstall, quiet=quiet, workspace=workspace)
    hook_shell = resolve_hook_shell(workspace) if "claude_code" in hosts and not quiet else None
    if hook_shell:
        print(f"  hook shell: {describe_hook_shell(hook_shell)}\n")

    bootstrap_res = _run_bootstrap(db_path=db_path, verbose=verbose, quiet=quiet)
    rc = bootstrap_res["rc"]
    if rc == 0:
        # The seeders run after bootstrap; a seeding failure is reported but
        # does not abort the install.
        seed_res = _seed_contract_permissions(db_path=db_path, quiet=quiet)
        _report_step(name="contract-permissions", result=seed_res, quiet=quiet, verbose=verbose)
        routing_res = _seed_surface_routing(db_path=db_path, quiet=quiet)
        _report_step(name="surface-routing", result=routing_res, quiet=quiet, verbose=verbose)
    if rc != 0:
        if postinstall:
            # postinstall returns 0, so the marker is how `gaia doctor` learns the failure.
            _write_install_error_marker(
                workspace=workspace,
                step="bootstrap",
                detail=bootstrap_res.get("detail")
                or f"bootstrap exited {rc} (no detail captured)",
            )
            if not quiet:
                print(
                    f"\n  gaia install: bootstrap exited {rc} -- {_bootstrap_next_step(db_path)}\n",
                    file=sys.stderr,
                )
            return 0
        print(f"{command}: {_bootstrap_next_step(db_path)}", file=sys.stderr)
        return rc

    if skip_workspace:
        _print_next_steps(quiet=quiet, postinstall=postinstall, hosts=hosts)
        return 0

    if not workspace.exists():
        if not quiet:
            print(f"  workspace {workspace} does not exist -- skipping configuration. "
                  f"Next: {command} --workspace <an existing folder>", file=sys.stderr)
        return 1 if strict_wiring else 0

    opt_path = opt_path or _legacy_launcher(workspace)
    outside = _launcher_manifest_paths() if opt_path else []
    baseline, baseline_source = _manifest.baseline_for(workspace, outside)
    if baseline_source == "adopted" and not quiet:
        print("  [~] manifest: adopting an install that predates the manifest")

    wired: list[str] = []
    failed: list[str] = []
    for channel in channels:
        configured = _configure_host(
            PACKAGE_CHANNELS[channel],
            workspace=workspace,
            postinstall=postinstall,
            quiet=quiet,
            verbose=verbose,
            strict=strict_wiring,
        )
        (wired if configured else failed).append(channel)

    plugin_owns_claude_code = "npm" not in channels and bool(enabled_gaia_plugins(workspace))
    if plugin_owns_claude_code:
        action, details = sync_workspace_hooks(workspace, "plugin")
        _report_step(name="npm hook wiring", result={"action": action, "details": details},
                     quiet=quiet, verbose=verbose)
        if action == "error":
            failed.append("plugin")

    from gaia.paths.resolver import data_dir

    _report_step(name="5.x data dirs", result=_legacy_cleanup.merge_legacy_data_dirs(workspace, data_dir()),
                 quiet=quiet, verbose=verbose)
    _report_step(name="5.x grant cache", result=_legacy_cleanup.remove_stale_grant_cache(workspace),
                 quiet=quiet, verbose=verbose)

    if failed and not quiet:
        print(f"  [!] channel configuration failed: {', '.join(failed)}. Next: `{command} --verbose` "
              "prints every step and its error; `gaia doctor` names the repair.", file=sys.stderr)

    if strict_wiring and failed:
        return 1

    plugin_only = plugin_owns_claude_code and not failed
    if not wired and not (plugin_only and opt_path):
        # postinstall stays fail-soft: a non-zero exit aborts the consumer's package install.
        return 0 if plugin_only or postinstall else 1

    # The PATH launcher (~/.local/bin/gaia) is written only with --path, or to
    # migrate a launcher a 5.x install wrote for this workspace.
    if opt_path:
        path_res = _install_path_launcher(workspace=workspace)
        _report_step(name="PATH launcher", result=path_res, quiet=quiet, verbose=verbose)
        # Warn when a global npm `gaia` shim would win the name lookup over the launcher.
        shadow_warning = _warn_launcher_shadowed(link="~/.local/bin/gaia", quiet=quiet)
        # Skipped when the shadow check already warned.
        if shadow_warning is None:
            _warn_launcher_dir_absent(link="~/.local/bin/gaia", quiet=quiet)

    from gaia.install_provenance import retire_package_record

    try:
        retired = retire_package_record(workspace)
    except OSError as exc:
        _report_step(name="dev-install record", result={"action": "error", "details": str(exc)}, quiet=quiet, verbose=verbose)
    else:
        if retired is not None:
            _report_step(name="dev-install record", result={"action": "updated", "details": f"retired {retired}"},
                         quiet=quiet, verbose=verbose)

    env_prior: dict = {}
    if opt_path and _is_windows():
        env_prior = _manifest.windows_env_prior()
        env_res = _persist_workspace_env(workspace)
        _report_step(name="workspace-env", result=env_res, quiet=quiet, verbose=verbose)

    manifest = _manifest.record(
        workspace,
        baseline,
        channel=_install_helpers.resolve_hook_channel(
            workspace, npm_copy="npm" in {*recorded_channels(workspace), *wired}
        ) or _manifest.OPENCODE_CHANNEL,
        version=_install_helpers._read_plugin_version(_PACKAGE_ROOT) or "unknown",
        extra=outside,
        env=env_prior,
        package_channels=wired,
    )
    _report_step(
        name="manifest",
        result={"action": "updated", "details": f"{len(manifest['entries'])} entries recorded"},
        quiet=quiet,
        verbose=verbose,
    )

    _report_step(
        name="workspace",
        result=_workspace_status(workspace, db_path),
        quiet=quiet,
        verbose=verbose,
    )

    # A clean install clears any stale install-error marker left by a prior
    # failed bootstrap attempt.
    _clear_install_error_marker()

    _print_next_steps(quiet=quiet, postinstall=postinstall,
                      hosts=[PACKAGE_CHANNELS[channel] for channel in wired])
    return 0
