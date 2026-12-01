"""
gaia doctor -- System health checks for Gaia.

The checks are the functions registered with ``@register_check(name, order)``;
``cmd_doctor`` runs them in ascending ``order``.

Severity: pass / info / warning / error (error = Gaia is broken for the user,
warning = degraded but usable, info = advisory).
Exit codes: 0=healthy, 1=warnings, 2=errors; with --channels or --target the
same three codes carry the install verdict alone (aligned, residue, split).

A warning or error prints its ``fix`` hint inline. Checks only report; the one
exception is ``--fix``, which repairs the orchestrator ``agent`` field in
settings.local.json and rebuilds the ``episodes_fts`` index.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


def command_arg(value) -> str:
    """*value* quoted as one argument for this platform's shell.

    gaia/ is imported here, not at module top, because doctor is also loaded
    with only bin/ on sys.path.
    """
    from gaia.subprocess_text import command_arg as quote  # noqa: PLC0415

    return quote(value)


# (order, name, fn) tuples populated by @register_check and run by cmd_doctor in order.
_CHECKS = []


def register_check(name: str, order: int):
    """Register a check function in the global ordered registry.

    Args:
        name: Display name for the check (used as identifier for fallbacks).
        order: Integer priority -- lower runs first. Use multiples of 10 to
            leave room for future inserts.
    """
    def decorator(fn):
        _CHECKS.append((order, name, fn))
        _CHECKS.sort(key=lambda x: x[0])
        return fn
    return decorator


def _result(name: str, severity: str, detail: str, fix: str = None) -> dict:
    """Create a check result dict."""
    ok = severity in ("pass", "info")
    r = {"name": name, "severity": severity, "ok": ok, "detail": detail}
    if fix:
        r["fix"] = fix
    return r


def _derive_workspace(override: str = None) -> Path:
    """Derive the consumer workspace from the running script's install path.

    Algorithm
    ---------
    1. If *override* is given (from --workspace), validate it has .claude/
       and return it directly. (Highest priority -- always wins.)
    1b. Else if the ``GAIA_WORKSPACE_PATH`` env var is set AND points at a dir
       containing ``.claude/``, return it. This is set by the Windows launcher
       (see install.py Step 6.5), which bakes the resolved workspace so a
       global-shim invocation resolves the SAME workspace POSIX derives from
       ``__file__``. Without this, the npm global ``gaia.cmd`` runs ``bin/gaia``
       from the npm prefix, ``__file__`` lands there, and the derivation below
       yields the npm prefix as the "workspace" -- a false CRITICAL. An env var
       that is unset OR points at a dir without ``.claude/`` falls through to
       the ``__file__`` derivation (it is a hint, not an override).
    2. Resolve Path(__file__) to its realpath and find the FIRST (leftmost)
       ``node_modules`` path segment; the workspace is everything before it.
       When that has neither ``package.json`` nor ``.claude/`` -- a global
       install, where it is the npm prefix -- the recorded root holding the
       cwd (step 5) wins, else the cwd itself when its install manifest shows
       Gaia wired it, else that folder as it is.
    3. Sanity-check that ``@jaguilar87`` and ``gaia`` both appear somewhere
       after that ``node_modules`` segment, confirming the script really is
       running from inside the gaia package tree.
    4. If the derived workspace IS the Gaia source package itself (its
       package.json has name "@jaguilar87/gaia"), treat the workspace as a
       dev self-install and look one directory up for the real consumer
       workspace (which must also have node_modules/@jaguilar87/gaia/);
       without one, step 5 applies.
    5. If the script is NOT inside any node_modules/.../@jaguilar87/gaia/
       tree (the plugin, a global install, a checkout), the workspace is the
       root recorded in gaia.db that contains ``CLAUDE_PROJECT_DIR`` when the
       host sets it, else the cwd; a ``CLAUDE_PROJECT_DIR`` outside every
       recorded root that holds ``.claude/`` is taken as is. Recorded roots
       only: an unrecorded ``.claude/`` above the cwd may be one an earlier
       cwd-anchored write seeded, so the walk up to it is never taken.
    6. Nothing resolved: exit 2 with the two remedies.

    Why "leftmost node_modules", not "node_modules immediately followed by
    @jaguilar87/gaia": a plain npm/hoisted install puts the package directly
    at ``<workspace>/node_modules/@jaguilar87/gaia/...``, so the two forms
    agree there. But pnpm installs into a content-addressed virtual store and
    SYMLINKS the package in; once ``Path.resolve()`` follows that symlink the
    physical path becomes
    ``<workspace>/node_modules/.pnpm/@jaguilar87+gaia@X.Y.Z/node_modules/@jaguilar87/gaia/...``
    -- a SECOND, nested ``node_modules/@jaguilar87/gaia`` sits inside the
    first. Requiring the pattern to appear immediately after ``node_modules``
    matched that nested occurrence and derived the workspace as the ``.pnpm``
    store subdirectory itself (which has no ``.claude/``), producing a false
    CRITICAL report instead of the real project root. The leftmost
    ``node_modules`` is always the one directly under the real workspace
    root, regardless of how many package-manager-internal layers sit between
    it and the actual ``@jaguilar87/gaia`` package files.
    """
    # --- Explicit override via --workspace flag ---
    if override:
        ws = Path(override).resolve()
        if not (ws / ".claude").is_dir():
            print(
                f"gaia doctor: --workspace path has no .claude/ directory: {ws}",
                file=sys.stderr,
            )
            sys.exit(2)
        return ws

    # --- GAIA_WORKSPACE_PATH env (baked by the Windows launcher) ---
    # Consulted BEFORE the __file__ derivation but AFTER --workspace. Only
    # honored when it resolves to a dir with .claude/; otherwise fall through
    # (never a cwd walk-up). See docstring 1b.
    env_ws = os.environ.get("GAIA_WORKSPACE_PATH")
    if env_ws:
        candidate = Path(env_ws).expanduser().resolve()
        if (candidate / ".claude").is_dir():
            return candidate

    # --- Derive from __file__ realpath ---
    script_path = Path(__file__).resolve()
    parts = script_path.parts

    nm_index = next((i for i, part in enumerate(parts) if part == "node_modules"), None)

    if (
        nm_index is not None
        and "@jaguilar87" in parts[nm_index + 1:]
        and "gaia" in parts[nm_index + 1:]
    ):
        # Reconstruct the workspace path from the parts before node_modules/.
        # On POSIX, parts[0] == '/', so Path(*parts[:i]) builds correctly.
        # Guard i==0 (should never happen in practice) just in case.
        workspace = (
            Path(parts[0]).joinpath(*parts[1:nm_index]) if nm_index > 0 else Path("/")
        )

        # Check whether this workspace is itself the Gaia source package.
        # When a developer installs Gaia into the source repo (common dev
        # workflow), the resulting path is:
        #   <source_repo>/node_modules/@jaguilar87/gaia/bin/cli/doctor.py
        # We detect this by checking package.json name.
        pkg_json = workspace / "package.json"
        data = _read_json(pkg_json)
        if data and data.get("name") == "@jaguilar87/gaia":
            # This is a self-install inside the Gaia source repo.
            # Walk one level up to find the real consumer workspace.
            parent = workspace.parent
            parent_nm = parent / "node_modules" / "@jaguilar87" / "gaia"
            if parent_nm.is_dir():
                return parent
            # No consumer above the source repo -- fall through to the recorded workspace.
        elif pkg_json.is_file() or (workspace / ".claude").is_dir():
            return workspace
        else:
            # A folder with no package.json is npm's global prefix, which no
            # install wires. A bare `gaia install` wires the cwd and declares
            # no workspace, so the cwd counts when its manifest says Gaia wired it.
            return _recorded_workspace() or _wired_start() or workspace

    recorded = _recorded_workspace()
    if recorded is not None:
        return recorded

    print(
        "gaia doctor: could not resolve a workspace to check (not running from "
        "a workspace's node_modules, no workspace root recorded in gaia.db "
        f"contains {_workspace_start()}, and GAIA_WORKSPACE_PATH is not set to a "
        "directory with .claude/).\n"
        "  Fix it one of two ways:\n"
        "    - run `gaia doctor --workspace <path>` to check a specific "
        "workspace now, or\n"
        "    - reinstall with `gaia update --workspace <path>` (on Windows "
        "this also persists GAIA_WORKSPACE_PATH so doctor resolves the "
        "workspace automatically).",
        file=sys.stderr,
    )
    sys.exit(2)


def _workspace_start() -> Path:
    """Where the session stands: the host's project dir when it sets one, else the cwd."""
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    return Path(project_dir).expanduser().resolve() if project_dir else Path.cwd().resolve()


def _wired_start() -> "Path | None":
    """:func:`_workspace_start` when a Gaia install manifest wires it, else None."""
    from cli._manifest import manifest_path  # noqa: PLC0415

    start = _workspace_start()
    return start if manifest_path(start).is_file() else None


def _recorded_workspace() -> "Path | None":
    """The recorded workspace root containing :func:`_workspace_start`, or None.

    ``gaia.install_root.installed_root`` is not reused whole: past the recorded
    roots it walks up to any ``.plugin-initialized`` marker and finally returns
    the start itself, which would turn a folder outside every workspace into a
    workspace instead of the exit-2 hint.
    """
    from gaia.install_root import owning_root, registered_roots  # noqa: PLC0415

    start = _workspace_start()
    root = owning_root(start, registered_roots(_db_path()))
    if root is None and os.environ.get("CLAUDE_PROJECT_DIR", "").strip() and (start / ".claude").is_dir():
        return start
    return root


def _read_json(path: Path):
    """Read and parse a JSON file, returning None on any error."""
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def _package_root() -> Path:
    """Return the gaia package root (parent of bin/)."""
    return Path(__file__).resolve().parent.parent.parent


# The schema version this CLI build expects to find in gaia.db. Adding
# scripts/migrations/v<PREV>_to_v<N>.sql bumps this constant in the same commit
# (tests/cli/test_schema_version_lockstep.py enforces it). A database behind
# this number makes `check_schema_version` warn and point at `gaia migrate apply`.
EXPECTED_SCHEMA_VERSION = 75

# Locations the doctor reads outside the workspace, module-level so tests can
# redirect them to a tmp path.
_INSTALL_ERROR_MARKER = Path("~/.gaia/last-install-error.json").expanduser()
# The user-scoped session registry the SessionStart hook writes (a JSON file,
# NOT a DB table).
_SESSION_REGISTRY_PATH = Path("~/.claude/session_registry.json").expanduser()
# Claude Code's user settings: a plugin enabled or a hook registered here runs
# in every workspace, so hook counting has to include it.
_USER_SETTINGS_PATH = Path("~/.claude/settings.json").expanduser()

_NPM_PACKAGE_DIR = Path("node_modules") / "@jaguilar87" / "gaia"

# Claude Code's record of every installed plugin and the project or user scope it serves.
_INSTALLED_PLUGINS_PATH = Path("~/.claude/plugins/installed_plugins.json").expanduser()

_KNOWN_MARKETPLACES_PATH = Path("~/.claude/plugins/known_marketplaces.json").expanduser()


def _plugins_record(default: Path) -> Path:
    """*default*'s file inside the plugins root Claude Code uses, which ``CLAUDE_CODE_PLUGIN_CACHE_DIR`` can move."""
    from cli import _install_state  # noqa: PLC0415

    return _install_state.claude_plugins_dir(default.parent) / default.name


def _db_path() -> Path:
    """gaia.db as the store resolves it: GAIA_DB > GAIA_DATA_DIR > ~/.gaia."""
    from gaia.paths.resolver import db_path  # noqa: PLC0415
    return db_path()

# Env vars the host CLI (Claude Code) may export into a `gaia` CLI subprocess
# to advertise the current session id. Empirically (probed 2026-07), a plain
# `gaia doctor` subprocess sees CLAUDE_CODE_SESSION_ID -- and its value is the
# exact key under which the SessionStart hook registers the session. The
# adapter-owned CLAUDE_SESSION_ID (hooks/adapters/host_session.py) is kept as a
# secondary for forward-compat but was NOT observed in the CLI subprocess env.
# Order = precedence.
_SESSION_ID_ENV_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")


def _current_session_id() -> "str | None":
    """Return the host session id from the environment, or None.

    Reads the env vars in _SESSION_ID_ENV_VARS in precedence order. Returns
    None when none is set (or all are empty) so the caller can DEGRADE to an
    advisory result rather than emit a false pass.
    """
    for var in _SESSION_ID_ENV_VARS:
        val = os.environ.get(var)
        if val:
            return val
    return None


def _load_hooks_content_hash():
    """Import gaia.hooks_build.hooks_content_hash, inserting the package root.

    Kept lazy (not a top-level import) because doctor.py runs as a bin/cli
    script whose sys.path does not include the package root until we add it --
    the same insertion the memory_* checks perform before importing
    gaia.store.writer. Returns the callable, or None if the module is missing
    (a broken/partial install), so callers degrade instead of crashing.
    """
    try:
        import sys as _sys  # noqa: PLC0415
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.hooks_build import hooks_content_hash  # noqa: PLC0415
        return hooks_content_hash
    except Exception:
        return None


def _describe_gaia_version(version: str) -> str:
    """Annotate *version* with this machine's local dev-build count, if any.

    Same lazy package-root insertion as `_load_hooks_content_hash` (doctor runs
    as a bin/cli script whose sys.path lacks the package root). Returns
    *version* unchanged when the counter is absent, corrupt, or unreadable, so
    the check reports the pristine version rather than degrading its severity.
    """
    try:
        import sys as _sys  # noqa: PLC0415
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.dev_builds import describe_version  # noqa: PLC0415
        return describe_version(version) or version
    except Exception:
        return version

# Canonical set of hook events Gaia wires. This is the same set asserted by
# tests/hooks/adapters/test_plugin_manifests.py::test_hooks_json_has_all_required_events
# and generated from build/gaia.manifest.json's hooks.matchers. It is the
# floor used when the shipped hooks.json cannot be resolved at runtime;
# _expected_hook_events() prefers the live hooks.json so the check self-heals
# if the event set changes. merge_local_hooks (bin/cli/_install_helpers.py)
# copies every event from hooks.json into settings.local.json in npm mode, so
# a correctly-installed workspace carries this complete set.
CANONICAL_HOOK_EVENTS = frozenset({
    "PreToolUse", "PostToolUse", "SubagentStop", "SessionStart",
    "SessionEnd", "UserPromptSubmit", "Stop", "TaskCompleted",
    "SubagentStart", "PostCompact", "PreCompact",
})


def _expected_hook_events(project_root: Path) -> set:
    """Resolve the set of hook events a healthy workspace should register.

    Prefers the event keys of the shipped hooks.json (via the .claude/hooks
    symlink), which is the source merge_local_hooks copies into
    settings.local.json. Falls back to CANONICAL_HOOK_EVENTS when hooks.json
    is absent or unreadable, so the check never silently under-validates.
    """
    hooks_json = project_root / ".claude" / "hooks" / "hooks.json"
    data = _read_json(hooks_json) if hooks_json.is_file() else None
    if isinstance(data, dict):
        events = data.get("hooks", data)
        if isinstance(events, dict) and events:
            return set(events.keys())
    return set(CANONICAL_HOOK_EVENTS)


def _settings_sources(project_root: Path) -> "list[tuple[str, Path]]":
    """(label, path) of every settings file Claude Code reads hooks and plugins from."""
    claude_dir = project_root / ".claude"
    return [
        ("settings.local.json", claude_dir / "settings.local.json"),
        ("settings.json", claude_dir / "settings.json"),
        ("user settings", _USER_SETTINGS_PATH),
    ]


def _gaia_plugin_decisions(project_root: Path) -> "dict[str, tuple[bool, str]]":
    """key -> (enabled, settings label) for every ``gaia@<marketplace>`` key the settings name.

    The rule is ``plugin_setup.gaia_plugin_decisions`` -- the one the hook
    writer decides its channel by -- so doctor cannot contradict it, nor
    itself: the channel check and the plugin-tree pick both read this.
    """
    from cli import _install_helpers  # noqa: F401, PLC0415 -- puts hooks/ on sys.path
    from modules.core.plugin_setup import gaia_plugin_decisions  # noqa: PLC0415

    return gaia_plugin_decisions(_settings_sources(project_root))


def _active_channels(project_root: Path) -> dict:
    """The Gaia channels live for *project_root*.

    ``plugin`` is active when this process runs under the plugin
    (``CLAUDE_PLUGIN_ROOT``) or any settings file Claude Code reads for this
    workspace enables it -- the user's included, which the hook writer does not
    consult. ``npm`` is the package copy under the workspace's node_modules.
    """
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "").strip()
    decisions = _gaia_plugin_decisions(project_root)
    enabled_in = [
        label for label, _ in _settings_sources(project_root)
        if any(on and where == label for on, where in decisions.values())
    ]
    npm = project_root / _NPM_PACKAGE_DIR
    return {
        "plugin": bool(root or enabled_in),
        "plugin_root": Path(root) if root else None,
        "plugin_enabled_in": enabled_in,
        "npm": npm if (npm / "package.json").is_file() else None,
    }


def _installed_gaia_installs() -> "dict[str, list]":
    """installed_plugins.json entries per ``gaia@<marketplace>`` key whose tree exists."""
    record = _read_json(_plugins_record(_INSTALLED_PLUGINS_PATH))
    plugins = record.get("plugins") if isinstance(record, dict) else None
    installed: dict = {}
    for key, entries in (plugins or {}).items():
        if key.split("@", 1)[0] != "gaia":
            continue
        found = [
            install for install in (entries if isinstance(entries, list) else [])
            if isinstance(install, dict) and Path(install.get("installPath", "")).is_dir()
        ]
        if found:
            installed[key] = found
    return installed


def _served_tree(key: str, install: dict) -> Path:
    """The tree Claude Code loads *install* of *key* from.

    A directory marketplace is loaded in place, so its installPath is only the
    copy taken at the first install and goes stale on every rebuild.
    """
    known = _read_json(_plugins_record(_KNOWN_MARKETPLACES_PATH))
    marketplace = known.get(key.partition("@")[2]) if isinstance(known, dict) else None
    if isinstance(marketplace, dict):
        source = marketplace.get("source")
        location = marketplace.get("installLocation")
        if (isinstance(source, dict) and source.get("source") == "directory"
                and isinstance(location, str) and location and Path(location).is_dir()):
            return Path(location)
    return Path(install["installPath"])


def _plugin_tree(project_root: Path) -> "Path | None":
    """The plugin install that serves *project_root*, or None off the plugin channel.

    CLAUDE_PLUGIN_ROOT when the host exported it, else the install Claude Code
    recorded for this project (local scope) or for every project (user scope)
    under a key the settings enable -- a second gaia@ install that is switched
    off never names the tree. None as well when the plugin is enabled but no
    install can be located: the checks that consult this then fall back to the
    workspace's own files.
    """
    channels = _active_channels(project_root)
    if not channels["plugin"]:
        return None
    if channels["plugin_root"] is not None:
        return channels["plugin_root"]
    by_key = _installed_gaia_installs()
    enabled = [key for key, (on, _) in _gaia_plugin_decisions(project_root).items() if on]
    installs = [(key, install) for key in enabled for install in by_key.get(key, [])]
    local = [(k, i) for k, i in installs if i.get("scope") == "local"
             and Path(i.get("projectPath", "")).resolve() == project_root.resolve()]
    user = [(k, i) for k, i in installs if i.get("scope") == "user"]
    chosen = local + user
    return _served_tree(*chosen[0]) if chosen else None


def _shipped_hooks(channels: dict) -> dict:
    """The hooks mapping Gaia ships for the active channel, {} when none is readable.

    The plugin's own hooks.json when its root is known, else the npm copy's,
    else the one beside this doctor.
    """
    candidates = [
        root / "hooks" / "hooks.json"
        for root in (channels["plugin_root"], channels["npm"])
        if root is not None
    ]
    candidates.append(_package_root() / "hooks" / "hooks.json")
    for path in candidates:
        data = _read_json(path)
        hooks = data.get("hooks", data) if isinstance(data, dict) else None
        if isinstance(hooks, dict) and hooks:
            return hooks
    return {}


def _hook_handlers(hooks: dict):
    """Yield (event, matcher, command) for every command handler in a hooks mapping."""
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            handlers = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(handlers, list):
                continue
            for handler in handlers:
                if isinstance(handler, dict) and isinstance(handler.get("command"), str):
                    yield event, entry.get("matcher", ""), handler["command"]


def _gaia_registrations(project_root: Path, channels: dict, shipped: dict) -> "list[tuple]":
    """(source, event, matcher, command) for every Gaia hook registration.

    The plugin registers every shipped handler through its hooks.json; the
    settings files contribute the handlers the hook writer's own ownership test
    (``plugin_setup.is_gaia_hook_command``) claims.
    """
    registrations = []
    if channels["plugin"]:
        source = "plugin hooks.json"
        if channels["plugin_root"] is None:
            source += f" (plugin enabled in {', '.join(channels['plugin_enabled_in'])})"
        registrations += [(source, e, m, c) for e, m, c in _hook_handlers(shipped)]
    from cli.cleanup import _gaia_hook_predicate  # noqa: PLC0415
    is_gaia = _gaia_hook_predicate(project_root)
    for label, path in _settings_sources(project_root):
        data = _read_json(path)
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if isinstance(hooks, dict):
            registrations += [(label, e, m, c) for e, m, c in _hook_handlers(hooks) if is_gaia(c)]
    return registrations


def _hook_fix(project_root: Path, channels: dict) -> str:
    """The command that leaves exactly one channel registering Gaia's hooks."""
    from cli import _manifest  # noqa: PLC0415

    ws = command_arg(str(project_root))
    uninstall_npm = _manifest.uninstall_command(project_root, "npm")
    if channels["plugin"] and channels["npm"]:
        return (
            f"Keep one channel: `claude plugin disable gaia` keeps npm; "
            f"`{uninstall_npm}` then `npm uninstall @jaguilar87/gaia` keeps the plugin"
        )
    if channels["plugin"]:
        return f"`{uninstall_npm}` (the plugin registers the hooks itself)"
    if channels["npm"]:
        return f"`gaia install --workspace {ws}`"
    return (
        f"`gaia install --workspace {ws}` from the Gaia you run, or "
        f"`claude plugin install gaia@gaia-marketplace` to use the plugin"
    )


def _hook_command_words(command: str) -> "list[str]":
    """The words of a hook command, quotes honored and every backslash kept.

    On Windows the host may hand a hook command to CMD, where a backslash is
    the path separator and never an escape.
    """
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""
    return list(lexer)


def _command_problems(command: str, project_root: Path, plugin_root: "Path | None") -> "list[str] | None":
    """What keeps *command* from running, [] when it resolves, None when unverifiable.

    A command still carrying ``${CLAUDE_PLUGIN_ROOT}`` is expanded by the host
    at run time; without that root in this process it cannot be checked.
    Relative paths resolve against the workspace, the directory hooks run in.
    """
    if "${CLAUDE_PLUGIN_ROOT}" in command:
        if plugin_root is None:
            return None
        command = command.replace("${CLAUDE_PLUGIN_ROOT}", plugin_root.as_posix())
    try:
        tokens = _hook_command_words(command)
    except ValueError:
        return [f"unparseable command `{command}`"]
    if not tokens:
        return ["empty command"]
    problems = []
    interpreter = tokens[0]
    if "/" in interpreter or "\\" in interpreter:
        found = Path(interpreter).is_file()
    else:
        found = shutil.which(interpreter) is not None
    if not found:
        problems.append(f"interpreter `{interpreter}` not found")
    for script in (t for t in tokens[1:] if not t.startswith("-")):
        path = Path(script)
        if not path.is_absolute():
            path = project_root / path
        if not path.is_file():
            problems.append(f"{script} does not exist")
    return problems


@register_check("Package integrity", order=5)
def check_package_integrity() -> dict:
    """Check that critical files the package SHOULD ship are present.

    The list is fixed in this function. A missing file is an error, so a
    tarball published without the DB bootstrapper fails here instead of later.

    The authoritative bootstrapper is the cross-platform Python port
    scripts/bootstrap_database.py: `install.py::_run_bootstrap`, the lazy
    bootstrap (bin/gaia), and `gaia update` all invoke it via
    `python3 <path>` (no `sqlite3` CLI and no `bash` required, so it works
    on Windows). Presence-only -- exec bit is irrelevant for a `python3
    <path>` invocation.
    """
    pkg_root = _package_root()
    required = [
        # The CRITICAL file: install.py shells out to this to bootstrap the DB.
        "scripts/bootstrap_database.py",
        # Top-level package metadata.
        "package.json",
        # bin/gaia is the entry point invoked by the launcher.
        "bin/gaia",
        # Hook entry points loaded by Claude Code via settings.local.json.
        "hooks/pre_tool_use.py",
    ]

    missing = [rel for rel in required if not (pkg_root / rel).is_file()]

    if missing:
        return _result(
            "Package integrity",
            "error",
            f"missing files: {', '.join(missing)}",
            "Your Gaia install is incomplete. Reinstall an exact version: "
            "`gaia doctor --target <version>` lists the steps. If it persists, file a bug.",
        )

    return _result(
        "Package integrity",
        "pass",
        f"{len(required)}/{len(required)} critical files present",
    )


@register_check("Gaia", order=10)
def check_gaia_version() -> dict:
    """Check that package.json is readable and has a version.

    The detail carries the local dev-build count when there is one
    (``v5.3.0 (dev.7, build fb27693c)``). It belongs on THIS line rather than a
    check of its own: the question "which Gaia is this" is exactly what order
    10 answers, and the adjacent question -- "is the build I am RUNNING the
    wired one" -- is already owned by "Hooks active & fresh" (order 150), which
    compares the session's pinned digest against the wired one. A separate
    check would split one identity across two lines and duplicate half of each.
    The annotation is a pure suffix over a counter that degrades to silence, so
    it adds no failure mode to this check's pass/error verdict.
    """
    pkg_path = _package_root() / "package.json"
    data = _read_json(pkg_path)
    if data and "version" in data:
        return _result("Gaia", "pass", f"v{_describe_gaia_version(data['version'])}")
    return _result("Gaia", "error", "Version unknown", "Reinstall @jaguilar87/gaia")


@register_check("Last install error", order=15)
def check_last_install_error() -> dict:
    """Surface a postinstall failure that left a marker file.

    `gaia install --postinstall` cannot fail loudly (npm aborts the whole
    transaction on non-zero exit). Instead, when a non-fatal step fails it
    writes ~/.gaia/last-install-error.json. This check reads that marker
    and reports it as an ERROR so the user knows the workspace is in a
    degraded state -- and what to do.
    """
    if not _INSTALL_ERROR_MARKER.is_file():
        return _result("Last install error", "pass", "no recent install errors")

    data = _read_json(_INSTALL_ERROR_MARKER)
    if not data:
        return _result(
            "Last install error",
            "warning",
            f"marker present at {_INSTALL_ERROR_MARKER} but unreadable",
            "Delete the marker manually and run `gaia update`.",
        )

    step = data.get("step", "unknown step")
    detail = data.get("detail", "no detail")
    ts = data.get("timestamp", "unknown time")
    workspace = data.get("workspace", "unknown workspace")
    return _result(
        "Last install error",
        "error",
        f"postinstall failed at step '{step}' ({ts}) in {workspace}: {detail}",
        "Run `gaia update` in the affected workspace to repair. "
        "If the same step fails again, file a bug with this marker attached.",
    )


@register_check("Claude Code", order=20)
def check_claude_code() -> dict:
    """Report the Claude Code version, flag one too old to honour onFailure, info when none is installed."""
    from gaia.hook_shell import claude_code_version_finding, running_host_binary  # noqa: PLC0415

    finding = claude_code_version_finding()
    if finding:
        return _result("Claude Code", finding.severity, finding.message, "claude update")
    host = running_host_binary()
    for cmd in ([host] if host else []) + ["claude", "claude-code"]:
        if os.path.isabs(cmd) or shutil.which(cmd):
            try:
                proc = subprocess.run(
                    [cmd, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                version_line = proc.stdout.strip().split("\n")[0] if proc.stdout else cmd
                return _result("Claude Code", "pass", version_line)
            except Exception:
                return _result("Claude Code", "pass", cmd)

    return _result("Claude Code", "info", "Not installed", "npm install -g @anthropic-ai/claude-code")


@register_check("Hook shell", order=25)
def check_hook_shell(project_root: Path | None = None) -> dict:
    """Error when the host cannot resolve the `sh` every hook command starts with; name it and its source."""
    from gaia.hook_shell import GIT_BASH_OVERRIDE, describe_hook_shell, missing_hook_shell, resolve_hook_shell  # noqa: PLC0415

    problem = missing_hook_shell(workspace=project_root)
    if problem:
        return _result("Hook shell", "error", problem,
                       f"Install Git for Windows, or set {GIT_BASH_OVERRIDE} to its bash.exe")
    found = resolve_hook_shell(project_root)
    return _result("Hook shell", "pass", f"hooks start with {describe_hook_shell(found)}" if found else "sh not required")


@register_check("Hook Python", order=27)
def check_hook_python() -> dict:
    """Error when none of the names hooks/launch.sh tries runs as Python 3."""
    from gaia.hook_shell import hook_python  # noqa: PLC0415

    argv = hook_python()
    if argv:
        return _result("Hook Python", "pass", f"hooks run {' '.join(argv)}")
    if sys.platform == "win32":
        fix = ("Install Python from https://www.python.org/downloads/windows/ and turn off the python.exe "
               "and python3.exe entries in Settings > Apps > Advanced app settings > App execution aliases")
    else:
        fix = "Install Python 3.12+ and put it on PATH as python3"
    return _result("Hook Python", "error", "no Python 3 runs as python3, python or py -3 on PATH", fix)


_LAUNCHER_DIR = Path("~/.local/bin")


def _path_first_fix(directory: Path) -> str:
    """The command that puts *directory* first on the user's PATH, in the syntax of this platform's shell."""
    if sys.platform == "win32":
        return (f"[Environment]::SetEnvironmentVariable('Path', '{directory};' + "
                f"[Environment]::GetEnvironmentVariable('Path', 'User'), 'User'), then open a new terminal")
    return f"export PATH={command_arg(str(directory))}:\"$PATH\" in your shell profile"


@register_check("PATH gaia", order=28)
def check_path_gaia() -> dict:
    """Report the `gaia` that wins on PATH and warn when it runs a plugin version Claude Code no longer records, or a different Gaia version than this doctor.

    A source checkout beside its installed copy at the same version is the
    normal `gaia dev` state and is only info: a warning there would fire on
    every dev run. Build drift between two copies of one version is the
    Source parity check's to report.
    """
    from cli._converge import _package_version, launcher_package  # noqa: PLC0415
    from gaia.path_launcher import stale_install  # noqa: PLC0415

    winner = shutil.which("gaia")
    if not winner:
        return _result("PATH gaia", "info", "no `gaia` on PATH", "Run `gaia install --path` from your workspace")
    package, here = launcher_package(Path(winner)), _package_root()
    current = stale_install(package) if package is not None else None
    if current is not None:
        python = "python" if sys.platform == "win32" else "python3"
        fix = (f"Start a Claude Code session, which moves the launcher to the current install, or run "
               f"{python} {command_arg(str(current[0] / 'bin' / 'gaia'))} install --path from your workspace"
               if current else "Reinstall the Gaia plugin in Claude Code, then start a session")
        return _result("PATH gaia", "warning", f"`gaia` on PATH is {winner}, which runs {package}, "
                       "a version Claude Code no longer records as installed", fix)
    if package is not None and package.resolve() == here.resolve():
        return _result("PATH gaia", "pass", f"`gaia` on PATH is {winner} (this package)")
    version = _package_version(package)
    if version is not None and version == _package_version(here):
        return _result("PATH gaia", "info", f"`gaia` on PATH is {winner}, which runs {package}: "
                       f"the same v{version} as this doctor ({here})")
    runs = package or "a package Gaia cannot identify"
    return _result("PATH gaia", "warning", f"`gaia` on PATH is {winner}, which runs {runs}, not {here}",
                   _path_first_fix(_LAUNCHER_DIR.expanduser()))


# The Windows launcher pins the Python that ran `gaia install`; uninstalling or
# upgrading that Python leaves the launcher pointing at nothing.
_WINDOWS_LAUNCHER = _LAUNCHER_DIR / "gaia.cmd"


@register_check("Launcher Python", order=29)
def check_launcher_python() -> dict:
    """Warn when the Python the Windows gaia.cmd launcher pins no longer runs."""
    from gaia.hook_shell import runs_python3  # noqa: PLC0415

    launcher = _WINDOWS_LAUNCHER.expanduser()
    try:
        text = launcher.read_text(errors="replace")
    except OSError:
        return _result("Launcher Python", "pass", "no Windows launcher to check")
    fix = "Re-run `gaia install --path` from your workspace to pin the Python you run now"
    pinned = re.search(r'^"([^"]+)" "[^"]+" %\*$', text, re.MULTILINE)
    if pinned is None:
        return _result("Launcher Python", "warning", f"{launcher} pins no Python (written by an older Gaia)", fix)
    python = pinned.group(1)
    if runs_python3([python]):
        return _result("Launcher Python", "pass", f"{launcher} runs {python}")
    return _result("Launcher Python", "warning",
                   f"{launcher} runs {python}, which no longer runs as Python 3 (removed or upgraded)", fix)


@register_check("Git long paths", order=26)
def check_git_long_paths() -> dict:
    """Warn on Windows when the user's git leaves core.longpaths off; the command is the user's to run."""
    from gaia.subprocess_text import ENABLE_LONG_PATHS_COMMAND, long_paths_disabled  # noqa: PLC0415

    problem = long_paths_disabled()
    if problem:
        return _result("Git long paths", "warning", problem, f"If you want it, run: {ENABLE_LONG_PATHS_COMMAND}")
    return _result("Git long paths", "pass", "core.longpaths enabled or not required")


@register_check("Python", order=30)
def check_python() -> dict:
    """Check Python version >= 3.9."""
    version = sys.version.split()[0]
    parts = version.split(".")
    try:
        major, minor = int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return _result("Python", "error", f"Could not parse: {version}", "Install Python 3.9+")

    if major < 3 or (major == 3 and minor < 9):
        return _result("Python", "error", f"Python {version} (need >=3.9)", "Upgrade Python to 3.9+")

    return _result("Python", "pass", f"Python {version}")


@register_check("Workspace initialized", order=35)
def check_workspace_initialized(project_root: Path) -> dict:
    """Meta-check: this workspace is Gaia-aware end-to-end.

    Individual checks (symlinks, settings, identity) test pieces of the
    workspace state. This one tests the *conjunction* -- a workspace is
    only useful to Gaia when .claude/, plugin-registry.json, and a
    settings.local.json with hooks all exist together. Failing any of the
    three means the workspace is not initialized; the others will surface
    their own errors, but this check gives the user one actionable hint.
    On the plugin channel the plugin carries the registration and the hooks,
    so only .claude/ is the workspace's own.
    """
    claude_dir = project_root / ".claude"
    plugin = _plugin_tree(project_root)
    if plugin is not None:
        if not claude_dir.is_dir():
            return _result("Workspace initialized", "error", "missing: .claude/",
                           "Open Claude Code in this folder once with the gaia plugin enabled")
        return _result("Workspace initialized", "pass", f"Gaia-aware workspace (plugin at {plugin})")
    registry = claude_dir / "plugin-registry.json"
    settings = claude_dir / "settings.local.json"

    missing = []
    if not claude_dir.is_dir():
        missing.append(".claude/")
    if not registry.is_file():
        missing.append("plugin-registry.json")
    if not settings.is_file():
        missing.append("settings.local.json")

    # Off the plugin channel settings.local.json is where Gaia's hooks live, so
    # a file without them leaves the workspace uninitialized; the plugin
    # registers them through its own hooks.json instead.
    if settings.is_file() and not _active_channels(project_root)["plugin"]:
        data = _read_json(settings)
        if data and not data.get("hooks"):
            missing.append("hooks in settings.local.json")

    if missing:
        return _result(
            "Workspace initialized",
            "error",
            f"missing: {', '.join(missing)}",
            f"Run: `gaia install --workspace {project_root}`",
        )
    return _result("Workspace initialized", "pass", "Gaia-aware workspace")


@register_check("Install channel", order=36)
def check_install_channel(project_root: Path) -> dict:
    """Name the channels active for this workspace: plugin, npm local, opencode, or a pair.

    The package copy under node_modules is npm's unless the manifest records
    package channels without npm: then it is the copy OpenCode runs, which
    registers no Claude Code hooks and so sits beside the plugin.
    """
    name = "Install channel"
    channels = _active_channels(project_root)
    from cli import _manifest  # noqa: PLC0415

    recorded = (_manifest.load(project_root) or {}).get("package_channels", [])
    if recorded and "npm" not in recorded:
        channels["npm"] = None
    active = []
    if channels["plugin"]:
        where = (
            f"CLAUDE_PLUGIN_ROOT={channels['plugin_root']}" if channels["plugin_root"]
            else f"enabled in {', '.join(channels['plugin_enabled_in'])}"
        )
        active.append(f"plugin ({where})")
    if channels["npm"]:
        pkg = _read_json(channels["npm"] / "package.json") or {}
        active.append(f"npm local {pkg.get('version', '?')} ({channels['npm']})")
    if "opencode" in recorded:
        active.append(f"opencode ({project_root / 'opencode.json'})")
    if not active:
        # A global npm package or a checkout wires a workspace through its
        # settings alone, with no plugin and no local copy to detect.
        if _gaia_registrations(project_root, channels, _shipped_hooks(channels)):
            return _result(name, "info",
                           "no plugin and no local npm copy; hooks wired through settings "
                           "(global npm package or a checkout)")
        installed = sorted(_installed_gaia_installs())
        detail = "no Gaia channel active in this workspace"
        if installed:
            detail += f" ({', '.join(installed)} installed but not enabled)"
        return _result(name, "warning", detail, _hook_fix(project_root, channels))
    if channels["plugin"] and channels["npm"]:
        return _result(name, "info",
                       f"{' and '.join(active)} -- both active; Hook registrations shows whether hooks run twice")
    return _result(name, "pass", " and ".join(active))


def _install_report(project_root: Path) -> dict:
    """``cli._install_state.read`` of this machine, the plugin records taken where this module reads them."""
    from cli import _install_state  # noqa: PLC0415

    machine = _install_state.Machine.current(project_root, _USER_SETTINGS_PATH, _INSTALLED_PLUGINS_PATH.parent)
    return _install_state.read(machine)


@register_check("Channel versions", order=37)
def check_channel_versions(project_root: Path) -> dict:
    """Fail when the channels present on this machine run different versions or disagree with their records."""
    report = _install_report(project_root)
    severity = {"split": "error", "residue": "warning"}.get(report["status"], "pass")
    first = next((f["detail"] for f in report["findings"] if f["severity"] != "info"), None)
    detail = f"{', '.join(report['versions']) or 'no Gaia copy found'}" + (f"; {first}" if first else "")
    result = _result("Channel versions", severity, detail,
                     "`gaia doctor --channels` names every split; `--target <version>` lists what closes it")
    result["install"] = {key: report[key] for key in ("status", "exit_code", "errors", "warnings", "versions")}
    return result


@register_check("Plugin registered", order=40)
def check_plugin_mode(project_root: Path) -> dict:
    """Check that the gaia plugin is registered: by Claude Code on the plugin channel, else in plugin-registry.json."""
    plugin = _plugin_tree(project_root)
    if plugin is not None:
        return _result("Plugin registered", "pass", f"gaia (plugin at {plugin})")
    registry_path = project_root / ".claude" / "plugin-registry.json"
    if not registry_path.is_file():
        return _result("Plugin registered", "warning", "No plugin-registry.json",
                       f"`gaia install --workspace {command_arg(str(project_root))}` or restart Claude Code")

    data = _read_json(registry_path)
    if not data:
        return _result("Plugin registered", "warning", "Invalid plugin-registry.json", "Delete and restart Claude Code")

    installed = [p.get("name", "") for p in (data.get("installed") or [])]
    source = data.get("source", "unknown")

    # "gaia" is the single unified plugin identity.
    if "gaia" in installed:
        return _result("Plugin registered", "pass", f"gaia (source: {source})")

    return _result("Plugin registered", "warning", f"gaia not registered: {', '.join(installed)}", "Verify installation")


@register_check("Schema version", order=45)
def check_schema_version() -> dict:
    """Check that gaia.db schema matches the CLI's EXPECTED_SCHEMA_VERSION.

    MAX(version) below EXPECTED_SCHEMA_VERSION is a warning that points at
    `gaia migrate plan` and `gaia migrate apply`.

    A DB newer than the code is judged by its compatibility window
    (``gaia.store.writer.writes_refused``): inside it is a warning, past it an
    error, because the store refuses every write there.

    No DB file is info; a DB sqlite cannot open, a missing schema_version
    table (legacy DB) or an unreadable one is a warning.
    """
    db_path = _db_path()

    if not db_path.is_file():
        return _result(
            "Schema version",
            "info",
            f"no DB at {db_path} (created by the first `gaia` command)",
        )

    try:
        con = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return _result(
            "Schema version",
            "warning",
            f"could not open {db_path}: {exc}",
            "Delete the corrupt DB and run `gaia install --skip-workspace`.",
        )

    try:
        cur = con.cursor()
        # A missing schema_version table means a legacy DB -- warn.
        cur.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='schema_version'"
        )
        if cur.fetchone() is None:
            return _result(
                "Schema version",
                "warning",
                "schema_version table missing (legacy DB)",
                "Run `gaia install --skip-workspace` to upgrade the DB schema.",
            )

        cur.execute("SELECT MAX(version) FROM schema_version")
        row = cur.fetchone()
        live = row[0] if row and row[0] is not None else 0
    except sqlite3.Error as exc:
        return _result(
            "Schema version",
            "warning",
            f"could not read schema_version: {exc}",
            "Run `gaia install --skip-workspace` to repair the DB.",
        )
    finally:
        con.close()

    if live < EXPECTED_SCHEMA_VERSION:
        # Code AHEAD of the DB -- the forward direction. `gaia migrate apply`
        # moves the DB forward; `gaia doctor` only reports.
        return _result(
            "Schema version",
            "warning",
            f"DB schema_version={live}, code expects {EXPECTED_SCHEMA_VERSION} "
            f"(code ahead of DB -- forward migration pending)",
            "Run `gaia migrate plan` to see the chain, then `gaia migrate apply`.",
        )
    if live > EXPECTED_SCHEMA_VERSION:
        from gaia.store.writer import (  # noqa: PLC0415
            schema_ahead_message,
            schema_compatible_notice,
            schema_versions,
            writes_refused,
        )
        minimum = schema_versions(db_path)[2]
        fix = (
            "`gaia doctor --target <version>` lists the steps to an exact version on every channel "
            "present, then `gaia update` (npm channel); never downgrade the database"
        )
        if writes_refused(live, EXPECTED_SCHEMA_VERSION, minimum):
            return _result(
                "Schema version", "error",
                schema_ahead_message(live, EXPECTED_SCHEMA_VERSION, db_path, minimum), fix,
            )
        return _result(
            "Schema version", "warning",
            schema_compatible_notice(live, EXPECTED_SCHEMA_VERSION, minimum, db_path), fix,
        )
    return _result("Schema version", "pass", f"v{live} matches code expectation")


@register_check("DB backups", order=44)
def check_db_backups() -> dict:
    """Report the newest gaia.db backup's age, size and verification; warn past 48h or after a failed run."""
    try:
        from gaia.paths import snapshot_dir, state_dir  # noqa: PLC0415
        from gaia.paths.backup import STATUS_FILE, backup_health  # noqa: PLC0415
    except ImportError as exc:
        return _result("DB backups", "info", f"backup health unavailable: {exc}")
    health = backup_health(snapshot_dir(), state_dir() / STATUS_FILE)
    fix = None
    if health["severity"] != "pass":
        fix = f"start a session to take one; the last run is recorded in {state_dir() / STATUS_FILE}"
    return _result("DB backups", health["severity"], health["detail"], fix)


@register_check("Temp space", order=43)
def check_temp_space() -> dict:
    """Size, free space and medium of the host's temp spool and Gaia's tmp; warn when one is small or nearly full."""
    try:
        from gaia.temp_volume import health  # noqa: PLC0415
    except ImportError as exc:
        return _result("Temp space", "info", f"temp check unavailable: {exc}")
    found = health()
    return _result("Temp space", found["severity"], found["detail"], found["fix"] or None)


@register_check("Sweep leftovers", order=43)
def check_sweep_leftovers() -> dict:
    """The sweep switch in force, and what the last sweep left: listed-only items and refusals, sizes within a budget."""
    try:
        from gaia.retention import session_sweep  # noqa: PLC0415
    except ImportError as exc:
        return _result("Sweep leftovers", "info", f"sweep report unavailable: {exc}")
    switch = f"{session_sweep.SWEEP_ENV}={session_sweep.mode()}"
    report = session_sweep.last_report()
    if not report:
        return _result("Sweep leftovers", "info", f"{switch}; no sweep has run yet ({session_sweep.report_path()})")
    listed = [{**i, "verb": "would remove"} for i in report.get("would_remove") or []]
    listed += [{**i, "verb": "refused"} for i in report.get("refused") or []]
    head = (
        f"{switch}; last sweep ({report.get('mode', 'on')}) removed {len(report.get('removed') or [])}, "
        f"listed {len(report.get('would_remove') or [])} it would remove, refused {len(report.get('refused') or [])}"
    )
    if not listed:
        return _result("Sweep leftovers", "pass", head)
    shown = listed[:20]
    session_sweep.measure_sizes(shown, budget_seconds=session_sweep.DOCTOR_SIZE_BUDGET_SECONDS)
    lines = []
    for item in shown:
        size = "size not measured" if item["size"] is None else "%.0f MiB" % (int(item["size"]) / 2**20)
        lines.append(f"{item['verb']} {item['kind']} {item['path']} ({size}): {item['reason']}")
    more = f"\n    +{len(listed) - len(shown)} more" if len(listed) > len(shown) else ""
    return _result(
        "Sweep leftovers", "info", f"{head}:\n    " + "\n    ".join(lines) + more,
        "`gaia cleanup --sweep --dry-run` lists every item with its size",
    )


@register_check("Episodes growth", order=48)
def check_episodes_growth() -> dict:
    """Report gaia.db growth: FILE size vs the episodes TABLE size (distinct).

    The ``episodes`` table is the dominant growth driver and is pruned
    automatically at 90 days (gaia.store.writer.prune_episodes). This check
    surfaces:

      * the gaia.db FILE size on disk (the whole database, all tables + indexes
        + freelist), and
      * the episodes TABLE size alone (via the ``dbstat`` vtab), plus its row
        count, and
      * the freelist -- pages freed by DELETEs but not yet returned to the OS
        (reclaimable with ``VACUUM``).

    The file size and the table size are DIFFERENT numbers; reporting them
    separately shows how much of the file is the episodes table vs other
    tables vs dead freelist space. It is informational only -- it never fails
    the doctor run.

    Skipped cleanly when the DB does not exist yet or cannot be read; the
    episodes table size falls back to "unavailable" when the SQLite build has
    no ``dbstat`` vtab (a compile-time option).
    """
    db_path = _db_path()

    if not db_path.is_file():
        return _result(
            "Episodes growth",
            "info",
            f"no DB at {db_path} (created by the first `gaia` command)",
        )

    try:
        file_mb = db_path.stat().st_size / (1024 * 1024)
    except OSError:
        file_mb = None

    try:
        con = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return _result("Episodes growth", "info", f"could not open {db_path}: {exc}")

    try:
        cur = con.cursor()
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='episodes'"
        )
        if cur.fetchone() is None:
            return _result("Episodes growth", "info", "episodes table not present yet")
        cur.execute("SELECT COUNT(*) FROM episodes")
        row = cur.fetchone()
        count = row[0] if row else 0

        # Freelist: pages freed by DELETEs but not yet released to the OS.
        # freelist_bytes = freelist_count * page_size; reclaimed by VACUUM.
        page_size = cur.execute("PRAGMA page_size").fetchone()[0]
        freelist_pages = cur.execute("PRAGMA freelist_count").fetchone()[0]
        free_mb = (page_size * freelist_pages) / (1024 * 1024)

        # episodes TABLE size (distinct from the whole-file size). dbstat is a
        # compile-time-optional vtab; treat its absence as "size unavailable".
        episodes_mb = None
        try:
            r = cur.execute(
                "SELECT SUM(pgsize) FROM dbstat WHERE name = 'episodes'"
            ).fetchone()
            if r and r[0] is not None:
                episodes_mb = r[0] / (1024 * 1024)
        except sqlite3.Error:
            episodes_mb = None
    except sqlite3.Error as exc:
        return _result("Episodes growth", "info", f"could not read episodes: {exc}")
    finally:
        con.close()

    if file_mb is not None:
        file_part = f"gaia.db file {file_mb:.1f} MB"
        if file_mb > 0:
            file_part += (
                f" (freelist {free_mb:.1f} MB, "
                f"{free_mb / file_mb * 100:.0f}% reclaimable via VACUUM)"
            )
        else:
            file_part += f" (freelist {free_mb:.1f} MB, reclaimable via VACUUM)"
    else:
        file_part = "gaia.db file unknown size"

    tbl_str = (
        f"{episodes_mb:.1f} MB" if episodes_mb is not None
        else "size unavailable (no dbstat)"
    )
    return _result(
        "Episodes growth",
        "info",
        f"{file_part}; episodes table {tbl_str}, rows={count} "
        f"(retention: 90d, auto-pruned)",
    )


@register_check("Workspace roots", order=49)
def check_workspace_roots() -> dict:
    """Report active workspaces whose root is unrecorded, naming the declaration that records it.

    ``gaia worktree create`` refuses every repository of such a workspace, and
    only `gaia workspace declare` records a root. The finding is info, not a
    warning: a fresh install creates exactly these rows, and they limit
    worktree creation, not the health of the install.
    """
    from gaia.paths import db_path  # noqa: PLC0415

    database = db_path()
    if not database.is_file():
        return _result("Workspace roots", "info", f"no DB at {database}")
    try:
        con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT name FROM workspaces WHERE status = 'active' "
                "AND (root_path IS NULL OR root_path = '') ORDER BY name"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return _result("Workspace roots", "info", f"could not read workspace roots: {exc}")

    missing = [name for (name,) in rows]
    if not missing:
        return _result("Workspace roots", "pass", "every active workspace has a recorded root")
    return _result(
        "Workspace roots",
        "info",
        f"no recorded root for {', '.join(missing)}; `gaia install` records none, only "
        "`gaia workspace declare` does, and until then `gaia worktree create` refuses their repositories",
        "; ".join(
            f"gaia workspace declare {command_arg(name)} <workspace root>" for name in missing
        ),
    )


@register_check("Project copies", order=51)
def check_project_copies() -> dict:
    """Report every second clone of a project, recorded by the scan as a ``copy`` facet."""
    from gaia.paths import db_path  # noqa: PLC0415

    database = db_path()
    if not database.is_file():
        return _result("Project copies", "info", f"no DB at {database}")
    try:
        con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT f.key, p.workspace, p.name, p.path FROM project_facets f "
                "JOIN projects p ON p.workspace = f.workspace AND p.name = f.project "
                "WHERE f.scope = 'copy' ORDER BY f.key"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return _result("Project copies", "info", f"could not read project copies: {exc}")

    if not rows:
        return _result("Project copies", "pass", "no project has a second clone")
    return _result(
        "Project copies",
        "warning",
        f"{len(rows)} second clone(s): "
        + "; ".join(f"{copy} copies {ws}/{name} at {path}" for copy, ws, name, path in rows),
        "remove the copy, or give it its own remote if it is a different project",
    )


@register_check("User tools", order=64)
def check_user_tools() -> dict:
    """Report tool rows whose binary is absent from PATH, and authored executables on PATH with no tool row."""
    import shutil  # noqa: PLC0415

    from gaia.paths import db_path  # noqa: PLC0415

    database = db_path()
    if not database.is_file():
        return _result("User tools", "info", f"no DB at {database}")
    try:
        con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT name, binary FROM memory WHERE kind = 'tool' AND owner_level = 'user' "
                "AND deleted_at IS NULL ORDER BY binary"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return _result("User tools", "info", f"could not read tool rows: {exc}")

    hooks_dir = Path(__file__).resolve().parents[2] / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    from modules.session.session_manifest import _scan_user_executables  # noqa: PLC0415

    recorded = {binary for _, binary in rows}
    absent = [f"{name} (binary {binary})" for name, binary in rows if not shutil.which(binary)]
    unrecorded = [name for name in _scan_user_executables()[0] if name not in recorded]
    findings = []
    if absent:
        findings.append("tool rows whose binary is not on PATH: " + ", ".join(absent))
    if unrecorded:
        findings.append("authored executables with no tool row: " + ", ".join(unrecorded))
    if not findings:
        return _result("User tools", "pass", f"{len(rows)} tool row(s), every binary on PATH")
    return _result(
        "User tools", "warning" if absent else "info", "; ".join(findings),
        "retire a row whose program is gone (new row + link --kind=supersedes, or reclassify); "
        "describe an authored executable with gaia memory add --type=user --kind=tool --binary=<name>",
    )


@register_check("Workspace registry", order=63)
def check_workspace_registry() -> dict:
    """Report what `gaia workspace curate` would fix, and the integrations listings leave out.

    A phantom that owns rows or history, a stale alias and a dangling facet
    warn. A phantom with nothing at all and an unevidenced integration are
    info: a fresh install leaves exactly such a workspace row, and the
    integrations stay in the database, hidden, by design.
    """
    from gaia.paths import db_path  # noqa: PLC0415
    from gaia.store.workspace_curation import plan_curation  # noqa: PLC0415

    database = db_path()
    if not database.is_file():
        return _result("Workspace registry", "info", f"no DB at {database}")
    try:
        plan = plan_curation(db_path=database)
    except sqlite3.Error as exc:
        return _result("Workspace registry", "info", f"could not read the registry: {exc}")

    warnings = [
        f"{len(plan['retire'])} phantom(s) to retire into their owner: "
        + ", ".join(f"{r['workspace']} -> {r['into']}" for r in plan["retire"])
        if plan["retire"] else "",
        f"{len(plan['unresolved'])} phantom(s) owning rows with no declared owner: "
        + ", ".join(r["workspace"] for r in plan["unresolved"])
        if plan["unresolved"] else "",
        f"{len(plan['drop_aliases'])} stale alias(es): "
        + ", ".join(f"{a['alias']} -> {a['target']}" for a in plan["drop_aliases"])
        if plan["drop_aliases"] else "",
        f"{len(plan['drop_facets'])} facet(s) whose folder is gone: "
        + ", ".join(f["key"] for f in plan["drop_facets"])
        if plan["drop_facets"] else "",
    ]
    notes = [
        f"{len(plan['hide'])} empty phantom(s) to hide: "
        + ", ".join(h["workspace"] for h in plan["hide"])
        if plan["hide"] else "",
        f"{plan['hidden_integrations']} integration(s) with no version or install path "
        "left out of listings" if plan["hidden_integrations"] else "",
    ]
    detail = "; ".join(part for part in warnings + notes if part)
    if not detail:
        return _result("Workspace registry", "pass", "no phantom, stale alias or dangling facet")
    return _result(
        "Workspace registry",
        "warning" if any(warnings) else "info",
        detail,
        "gaia workspace curate --dry-run" if any(warnings) or plan["hide"] else None,
    )


@register_check("Schema v12 tables", order=46)
def check_schema_v12_tables() -> dict:
    """Check that v12 approval tables and triggers are present in gaia.db.

    v12 introduces `approvals`, `approval_events`, and three triggers that
    enforce the hash-chain and append-only invariants. This check catches the
    case where the ledger says v12 but the DDL was not actually applied (the
    partial-apply silent failure documented in the memory atom about
    bootstrap_database.sh and triggered-based migrations).

    Skipped cleanly when:
      - gaia.db does not exist (fresh machine, no DB yet)
      - MAX(schema_version) < 12 (migration not yet applied)
    """
    db_path = _db_path()

    if not db_path.is_file():
        return _result(
            "Schema v12 tables",
            "info",
            f"no DB at {db_path} (nothing to verify yet)",
        )

    try:
        con = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return _result(
            "Schema v12 tables",
            "warning",
            f"could not open {db_path}: {exc}",
            "Delete the corrupt DB and run `gaia install --skip-workspace`.",
        )

    try:
        cur = con.cursor()

        # If we're not at v12 yet, skip this check -- migration is pending.
        cur.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version")
        live_version = cur.fetchone()[0]
        if live_version < 12:
            return _result(
                "Schema v12 tables",
                "info",
                f"schema at v{live_version} (v12 migration not yet applied)",
            )

        # Verify both tables exist.
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('approvals', 'approval_events') ORDER BY name"
        )
        found_tables = {row[0] for row in cur.fetchall()}
        missing_tables = {"approvals", "approval_events"} - found_tables

        # Verify three triggers exist.
        expected_triggers = {
            "ai_approval_events_hash",
            "bu_approval_events_immutable",
            "bd_approval_events_immutable",
        }
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' "
            "AND name IN ('ai_approval_events_hash', "
            "'bu_approval_events_immutable', 'bd_approval_events_immutable')"
        )
        found_triggers = {row[0] for row in cur.fetchall()}
        missing_triggers = expected_triggers - found_triggers

    except sqlite3.Error as exc:
        return _result(
            "Schema v12 tables",
            "warning",
            f"could not query sqlite_master: {exc}",
            "Run `gaia install --skip-workspace` to repair the DB.",
        )
    finally:
        con.close()

    issues = []
    if missing_tables:
        issues.append(f"missing tables: {', '.join(sorted(missing_tables))}")
    if missing_triggers:
        issues.append(f"missing triggers: {', '.join(sorted(missing_triggers))}")

    if issues:
        return _result(
            "Schema v12 tables",
            "error",
            "; ".join(issues),
            "Live DDL is missing v12 objects. Run `gaia install --skip-workspace` to apply migration.",
        )

    return _result(
        "Schema v12 tables",
        "pass",
        "2 tables + 3 hash-chain triggers present",
    )


@register_check("Schema DDL consistency", order=47)
def check_schema_ddl_consistency() -> dict:
    """Compare live CHECK constraints in gaia.db against gaia/store/schema.sql.

    This check is the complement of `check_schema_version`. That check compares
    the ledger's version with EXPECTED_SCHEMA_VERSION. This one catches "the
    ledger says vN but the live DDL was never actually migrated".

    Mechanism:
      1. SELECT sql FROM sqlite_master for each critical table.
      2. Parse the CHECK constraint's allowed-value list with a regex.
      3. Parse the corresponding CHECK from gaia/store/schema.sql.
      4. Compare as sets; report drift.

    Monitored: `memory.type`. To guard another CHECK, add a row to
    `_DDL_TARGETS`.

    A missing DB is info and a table missing from the live DB is skipped:
    neither is "drift", just "not initialised yet".
    """
    db_path = _db_path()
    schema_path = _package_root() / "gaia" / "store" / "schema.sql"

    if not db_path.is_file():
        return _result(
            "Schema DDL consistency",
            "info",
            f"no DB at {db_path} (nothing to compare)",
        )
    if not schema_path.is_file():
        return _result(
            "Schema DDL consistency",
            "warning",
            f"schema.sql not shipped at {schema_path}",
            "Your Gaia install is incomplete. Reinstall.",
        )

    # (table_name, column_name) pairs to verify. Add new tuples here when
    # future migrations widen or narrow a CHECK constraint that needs guarding.
    _DDL_TARGETS = [("memory", "type")]

    try:
        schema_text = schema_path.read_text()
    except OSError as exc:
        return _result(
            "Schema DDL consistency",
            "warning",
            f"could not read schema.sql: {exc}",
            "Reinstall Gaia.",
        )

    try:
        con = sqlite3.connect(str(db_path))
    except sqlite3.Error as exc:
        return _result(
            "Schema DDL consistency",
            "warning",
            f"could not open {db_path}: {exc}",
            "Delete the corrupt DB and run `gaia install --skip-workspace`.",
        )

    drifts: list[str] = []
    try:
        cur = con.cursor()
        for table, column in _DDL_TARGETS:
            cur.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            )
            row = cur.fetchone()
            if row is None or not row[0]:
                continue
            live_values = _extract_check_values(row[0], column)
            source_values = _extract_check_values(schema_text, column, table=table)

            if live_values is None or source_values is None:
                # Could not parse one side -- treat as inconclusive rather
                # than false-positive. This keeps the check honest: it only
                # fires when we can actually prove drift.
                continue

            if live_values != source_values:
                missing = source_values - live_values
                extra = live_values - source_values
                parts = [f"{table}.{column} drift"]
                parts.append(f"live=({', '.join(sorted(live_values))})")
                parts.append(f"source=({', '.join(sorted(source_values))})")
                if missing:
                    parts.append(f"missing in live: {sorted(missing)}")
                if extra:
                    parts.append(f"extra in live: {sorted(extra)}")
                drifts.append(" | ".join(parts))
    except sqlite3.Error as exc:
        return _result(
            "Schema DDL consistency",
            "warning",
            f"could not read sqlite_master: {exc}",
            "Run `gaia install --skip-workspace` to repair the DB.",
        )
    finally:
        con.close()

    if drifts:
        return _result(
            "Schema DDL consistency",
            "error",
            "; ".join(drifts),
            "Live DDL is behind schema.sql -- the schema_version ledger is "
            "lying. Run `gaia install --skip-workspace` to apply pending migrations.",
        )

    return _result(
        "Schema DDL consistency",
        "pass",
        f"{len(_DDL_TARGETS)}/{len(_DDL_TARGETS)} CHECK constraints in sync",
    )


def _extract_check_values(
    sql_text: str, column: str, table: "str | None" = None
) -> "set[str] | None":
    """Extract the allowed-value set from a `CHECK (<column> IN (...))` clause.

    Returns the parsed set of literal values (without surrounding quotes),
    or None if the column / CHECK clause cannot be located.

    When *table* is given the search is narrowed to the CREATE TABLE block for
    that table before the CHECK pattern is applied.  This is essential when
    parsing a multi-table schema file (e.g. schema.sql) where multiple tables
    share the same column name -- without narrowing, ``re.search`` would always
    return the first match in the file, which may belong to the wrong table.

    Used by `check_schema_ddl_consistency` to compare live DDL against
    schema.sql. Kept module-level (not nested) so tests can exercise the
    parser independently.
    """
    import re  # noqa: PLC0415

    search_text = sql_text

    if table is not None:
        # Narrow to the CREATE TABLE block for the target table.
        # Matches from "CREATE TABLE [IF NOT EXISTS] <table> (" up to the
        # balancing closing ");" that terminates the statement.
        tbl_pattern = re.compile(
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + re.escape(table) + r"\s*\(",
            re.IGNORECASE | re.DOTALL,
        )
        tbl_match = tbl_pattern.search(sql_text)
        if tbl_match is None:
            return None
        # Walk forward from the opening "(" to find its balancing ")".
        depth = 0
        start = tbl_match.end() - 1  # position of the opening "("
        end = start
        for i, ch in enumerate(sql_text[start:], start=start):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        search_text = sql_text[start : end + 1]

    # Pattern: CHECK (<column> IN ('a', 'b', ...))
    # Tolerates whitespace, newlines, and extra parens around the IN clause.
    pattern = re.compile(
        r"CHECK\s*\(\s*" + re.escape(column) + r"\s+IN\s*\(([^)]+)\)\s*\)",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(search_text)
    if not match:
        return None

    raw = match.group(1)
    # Extract each single-quoted literal -- robust against commas and spaces.
    literals = re.findall(r"'([^']*)'", raw)
    if not literals:
        return None
    return set(literals)


@register_check("Symlinks", order=50)
def check_symlinks(project_root: Path) -> dict:
    """Check .claude/ symlinks resolve to package content; on the plugin channel, the plugin's own trees."""
    names = ["agents", "tools", "hooks", "config", "skills", "opencode", "CHANGELOG.md"]
    critical = {"agents", "hooks", "skills"}
    plugin = _plugin_tree(project_root)
    if plugin is not None:
        missing = sorted(name for name in critical if not (plugin / name).is_dir())
        if missing:
            return _result("Symlinks", "error", f"plugin at {plugin} lacks {', '.join(missing)}",
                           "`claude plugin update gaia` (or reinstall it)")
        return _result("Symlinks", "pass", f"agents, hooks, skills served by the plugin at {plugin}")
    valid = 0
    has_critical_missing = False

    for name in names:
        link_path = project_root / ".claude" / name
        if link_path.exists():
            try:
                link_path.resolve(strict=True)
                valid += 1
            except OSError:
                if name in critical:
                    has_critical_missing = True
        else:
            if name in critical:
                has_critical_missing = True

    total = len(names)
    if valid == total:
        return _result("Symlinks", "pass", f"{valid}/{total} valid")

    severity = "error" if has_critical_missing else "warning"
    return _result("Symlinks", severity, f"{valid}/{total} valid",
                   f"`gaia install --workspace {command_arg(str(project_root))}`")


def _semver_tuple(v) -> tuple:
    """Coarse MAJOR.MINOR.PATCH tuple for version comparison (prerelease/build
    metadata dropped). Unknown/unreadable versions sort lowest."""
    if not isinstance(v, str) or not v:
        return (-1,)
    base = v.split("+", 1)[0].split("-", 1)[0]
    out = []
    for part in base.split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out) if out else (-1,)


# Keep in sync with _install_helpers._FALLBACK_STAMP_FILE (a test asserts
# parity). This registry records the package version each fallback COPY was
# materialized from, so a copy's freshness can be judged by its stamp rather
# than by resolved.parent/package.json (which is not the package root for a
# copy). Imported as a literal to avoid pulling _install_helpers (and hooks/
# onto sys.path) into the diagnostic.
_FALLBACK_STAMP_FILE = ".gaia-symlink-fallback.json"


@register_check("Symlinks freshness", order=55)
def check_symlinks_freshness(project_root: Path) -> dict:
    """Warn when .claude/hooks resolves to a STALE package extraction.

    The .claude/hooks symlink can survive a reinstall while still pointing at
    a stale package extraction (e.g. an old pnpm virtual-store entry), so
    hooks keep running old code even though node_modules/@jaguilar87/gaia was
    updated.

    Two independent staleness signals, because semver alone is blind to the
    dev-pack reality: ``gaia dev`` content-addresses the tarball
    (``...+<sha8>.tgz``) but NEVER bumps the tarball's internal package.json
    version (see bin/cli/dev.py::content_address_tarball), so two genuinely
    different dev builds both report the SAME semver. A pure
    ``_semver_tuple`` comparison therefore reports a stale dev-pack extraction
    as "fresh". This check also compares the CONTENT hash of the resolved
    vs installed hooks trees (gaia.hooks_build.hooks_content_hash), catching
    the same-version / different-content drift that semver misses. The semver
    comparison is retained as the first, coarser signal (an actually-older
    package is the clearer diagnosis to surface).
    """
    name = "Symlinks freshness"
    hooks_link = project_root / ".claude" / "hooks"
    nm_gaia = project_root / "node_modules" / "@jaguilar87" / "gaia"

    installed = _read_json(nm_gaia / "package.json")
    installed_ver = installed.get("version") if installed else None
    if not installed_ver:
        # Plugin-mode / no local node_modules package -- nothing to compare.
        return _result(name, "info", "no installed node_modules package to compare against")

    if not hooks_link.exists():
        return _result(name, "info", ".claude/hooks not present")

    # Fallback-copy freshness (Windows without symlink privilege): when
    # .claude/hooks is a Gaia-materialized COPY (not a symlink), resolve()
    # points at the copy itself, so resolved.parent/package.json is NOT the
    # package root and the semver/content signals below cannot see staleness.
    # Judge such a copy by the version stamp manage_symlinks recorded.
    if not hooks_link.is_symlink():
        stamps = _read_json(project_root / ".claude" / _FALLBACK_STAMP_FILE) or {}
        stamp = stamps.get("hooks")
        if stamp is not None:
            stamped_ver = stamp.get("version")
            if not stamped_ver or stamped_ver == "unknown":
                return _result(name, "info", ".claude/hooks is a managed copy (version unknown)")
            if _semver_tuple(stamped_ver) < _semver_tuple(installed_ver):
                return _result(
                    name, "warning",
                    f".claude/hooks is a copy of gaia {stamped_ver} but {installed_ver} is installed",
                    "Run `gaia update` to refresh the copied hooks",
                )
            copies = ", ".join(sorted(stamps))
            return _result(
                name, "warning",
                f".claude copies of gaia {stamped_ver}, not links: {copies}",
                "Allow symbolic links (Windows Developer Mode, or the Create symbolic links privilege), "
                "then run `gaia update` to turn the copies into links",
            )
        hooks_content_hash = _load_hooks_content_hash()
        copy_hash = hooks_content_hash(hooks_link) if hooks_content_hash else ""
        installed_hash = hooks_content_hash(nm_gaia / "hooks") if hooks_content_hash else ""
        if copy_hash and installed_hash:
            if copy_hash == installed_hash:
                return _result(
                    name, "info",
                    f".claude/hooks is an unstamped copy of the installed gaia {installed_ver}",
                    "Run `gaia update` to stamp it, so later updates refresh it",
                )
            return _result(
                name, "warning",
                f".claude/hooks is a copy with no version stamp and its content differs from "
                f"the installed gaia {installed_ver} (hooks {copy_hash}, installed {installed_hash})",
                "Run `gaia update` to refresh it; the old copy is kept beside it. "
                "A folder with few of Gaia's files is left as it is and reported",
            )

    try:
        resolved = hooks_link.resolve(strict=True)
    except OSError:
        return _result(
            name, "warning", ".claude/hooks does not resolve",
            "Run `gaia update` to repair symlinks",
        )

    # resolved is <pkg>/hooks -> its parent is the package root.
    target = _read_json(resolved.parent / "package.json")
    target_ver = target.get("version") if target else None
    if target_ver is None:
        return _result(name, "info", f"hooks -> {resolved} (version unknown); installed {installed_ver}")

    # Signal 1 (coarse): an actually-older semver at the resolved package.
    if _semver_tuple(target_ver) < _semver_tuple(installed_ver):
        return _result(
            name, "warning",
            f".claude/hooks resolves to gaia {target_ver} but {installed_ver} is installed",
            "Run `gaia update` (or `gaia dev --workspace <ws> --channel npm` from source) to re-point hooks at the current package",
        )

    # Signal 2 (content): same (or newer) semver, but does the resolved hooks
    # tree's CONTENT match the installed package's hooks tree? This is the
    # dev-pack case semver cannot see. Best-effort: if the hasher is
    # unavailable or a tree cannot be digested (empty string), fall back to the
    # semver-equal pass rather than fabricating a warning.
    hooks_content_hash = _load_hooks_content_hash()
    if hooks_content_hash is not None:
        resolved_hash = hooks_content_hash(resolved)
        installed_hash = hooks_content_hash(nm_gaia / "hooks")
        if resolved_hash and installed_hash and resolved_hash != installed_hash:
            return _result(
                name, "warning",
                f".claude/hooks resolves to a DIFFERENT build (content {resolved_hash}) "
                f"than installed (content {installed_hash}); both report v{target_ver}",
                "Run `gaia update` (or `gaia dev --workspace <ws> --channel npm` from source) to re-point hooks at the current build",
            )
        if resolved_hash and installed_hash:
            return _result(
                name, "pass",
                f"hooks at v{target_ver} (build {resolved_hash}) matches installed",
            )

    return _result(name, "pass", f"hooks at {target_ver} matches installed {installed_ver}")


def _load_source_parity():
    """Import gaia.source_parity, inserting the package root.

    Same lazy insertion and degrade-to-None contract as
    `_load_hooks_content_hash` -- doctor.py runs as a bin/cli script whose
    sys.path lacks the package root.
    """
    try:
        import sys as _sys  # noqa: PLC0415
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia import source_parity  # noqa: PLC0415
        return source_parity
    except Exception:
        return None


def _resolve_source_root(project_root: Path, parity) -> "Path | None":
    """Locate the Gaia SOURCE checkout this workspace's install should mirror.

    Two routes, in precedence:

      1. The package root of the CLI now running. This resolves when doctor is
         explicitly invoked from a Gaia source checkout; `gaia dev` does not
         mutate a global package-manager link or PATH launcher.
      2. The workspace's ``file:`` dependency spec, when it points at a
         DIRECTORY -- link mode, where the install is the checkout itself.
         A dev-pack spec points at a tarball and does not resolve here.

    Returns None when neither yields a checkout, which is the normal answer for
    an npm-registry install: there is no source to compare against, and the
    caller must report that rather than invent a verdict.
    """
    pkg_root = _package_root()
    if parity.is_source_checkout(pkg_root):
        return pkg_root

    spec = _gaia_dep_spec(project_root)
    if spec and spec.startswith("file:"):
        target = (project_root / spec[len("file:"):]).expanduser()
        if parity.is_source_checkout(target):
            return target.resolve()
    return None


# Enough coordinates to start reading, few enough to stay one scannable line.
_PARITY_NAMED_LIMIT = 5


@register_check("Source parity", order=56)
def check_source_parity(project_root: Path) -> dict:
    """Detect an installed package whose code is not the source it claims to be.

    The package Claude Code loads hooks and agents from can hold a different
    copy of the working tree than the source checkout (even one no commit ever
    held), so a commit's tests pass while its code never runs. Orders 55 and
    150 compare wired-vs-installed and running-vs-wired; this one compares
    installed-vs-source.

    A divergence is a warning, never an error: source ahead of installed is
    also the ordinary state of a working tree between an edit and the next
    `gaia dev`. The message names the diverging files.
    """
    name = "Source parity"

    parity = _load_source_parity()
    if parity is None:
        return _result(name, "info", "gaia.source_parity unavailable -- parity NOT verified")

    source_root = _resolve_source_root(project_root, parity)
    if source_root is None:
        return _result(
            name, "info",
            "no Gaia source checkout resolvable from this CLI -- parity NOT verified "
            "(expected for an npm-registry install: there is nothing to compare against)",
        )

    nm_gaia = project_root / "node_modules" / "@jaguilar87" / "gaia"
    if not nm_gaia.is_dir():
        return _result(name, "info", "no node_modules @jaguilar87/gaia install to compare against (plugin-mode?)")
    try:
        installed_root = nm_gaia.resolve(strict=True)
    except OSError:
        return _result(
            name, "warning", "node_modules/@jaguilar87/gaia does not resolve",
            f"Run {_package_dev_command(project_root)} to reinstall",
        )

    if installed_root == source_root:
        return _result(name, "pass", f"the install IS the source checkout ({source_root}) -- nothing can drift")

    trees = parity.shipped_trees(source_root)
    if trees is None:
        return _result(
            name, "info",
            f"{source_root}/package.json declares no `files` -- cannot tell what ships; parity NOT verified",
        )

    report = parity.compare(source_root, installed_root, trees)
    divergent = report["divergent"]
    if not divergent:
        return _result(
            name, "pass",
            f"{report['compared']} shipped files identical to the source checkout at {source_root}",
        )

    named = ", ".join(f"{path} ({reason})" for path, reason in divergent[:_PARITY_NAMED_LIMIT])
    overflow = len(divergent) - _PARITY_NAMED_LIMIT
    more = f", +{overflow} more" if overflow > 0 else ""
    return _result(
        name, "warning",
        f"{len(divergent)} of {report['compared']} shipped files diverge from the source "
        f"checkout at {source_root}: {named}{more}",
        "That code is written but NOT running -- Claude Code loads hooks, agents and skills "
        f"from the install, not from the source tree. Rebuild with "
        f"{_package_dev_command(project_root)}, then restart Claude Code.",
    )


def _package_dev_command(project_root: Path) -> str:
    """One `gaia dev` line per package channel recorded for *project_root*, or a `<channel>` template."""
    manifest = _read_json(project_root / ".claude" / "gaia-manifest.json") or {}
    recorded = [channel for channel in ("npm", "opencode") if channel in manifest.get("package_channels", ())]
    if not recorded:
        return (f"`gaia dev --workspace {project_root} --channel <channel>` "
                "(`gaia dev --help` lists the channels)")
    return " and ".join(f"`gaia dev --workspace {project_root} --channel {channel}`" for channel in recorded)


def _gaia_dep_spec(project_root: Path) -> "str | None":
    """The workspace's declared @jaguilar87/gaia dependency spec, or None.

    A ``file:`` spec means a LOCAL (dev) install; a registry range/semver means
    an NPM install. Reads every supported dependency section in precedence.
    """
    from gaia.install_provenance import declared_dependency_spec

    return declared_dependency_spec(project_root)


def _provenance_summary(record: dict) -> str:
    """One channel's line: which channel, built from which commit, how far behind, what drifted."""
    commit = record.get("commit") or "unknown commit"
    line = f"{record.get('channel', 'npm')} channel from {commit[:12]}"
    if record.get("behind"):
        line += f", {record['behind']} commit(s) behind the source HEAD"
    notes = record.get("notes") or []
    findings = record.get("diagnostics") or [
        "recorded artifact and destination match" if notes
        else "recorded source, artifact and destination match"]
    return f"{line}: " + "; ".join(notes + findings)


def _dev_plugin_enabled(project_root: Path) -> bool:
    from cli import _install_helpers  # noqa: F401, PLC0415 -- puts hooks/ on sys.path
    from cli._dev_plugin import PLUGIN_ID  # noqa: PLC0415
    from modules.core.plugin_setup import enabled_gaia_plugins  # noqa: PLC0415

    return any(key == PLUGIN_ID for key, _ in enabled_gaia_plugins(project_root))


@register_check("Install provenance", order=57)
def check_install_provenance(project_root: Path) -> dict:
    """Diagnose recorded dev-install drift, retaining legacy resolution checks when no record exists."""
    from gaia.install_provenance import inspect_install

    name = "Install provenance"
    records = [record for record in (
        inspect_install(project_root, _gaia_dep_spec(project_root)),
        inspect_install(project_root, None, channel="plugin") if _dev_plugin_enabled(project_root) else None,
    ) if record is not None]
    if records:
        diagnostics = [d for record in records for d in record["diagnostics"]]
        noted = any(record.get("notes") for record in records)
        summary = "; ".join(_provenance_summary(record) for record in records)
        result = _result(name, "error" if diagnostics else "info" if noted else "pass", summary,
                         "Inspect provenance and reinstall from the selected source if intended")
        result["provenance"] = records[0]
        result["provenance_by_channel"] = {record.get("channel", "npm"): record for record in records}
        return result
    nm_gaia = project_root / "node_modules" / "@jaguilar87" / "gaia"
    installed = _read_json(nm_gaia / "package.json")
    installed_ver = installed.get("version") if installed else None
    spec = _gaia_dep_spec(project_root)

    # No installed package and no declared dep: there is no npm install to
    # compare, so this never passes; it names the plugin when that is the channel.
    if not installed_ver and not spec:
        channels = _active_channels(project_root)
        if channels["plugin_root"] is not None:
            plugin = _read_json(channels["plugin_root"] / "package.json") or {}
            return _result(name, "info",
                           f"plugin-mode: plugin {plugin.get('version', '?')} at {channels['plugin_root']}; "
                           "no node_modules @jaguilar87/gaia install to compare")
        if channels["plugin"]:
            return _result(name, "info",
                           f"plugin-mode: plugin enabled in {', '.join(channels['plugin_enabled_in'])}; "
                           "no node_modules @jaguilar87/gaia install to compare")
        return _result(name, "info", "no node_modules @jaguilar87/gaia install detected (plugin-mode?)")

    is_local = spec is not None and spec.startswith("file:")

    if is_local:
        try:
            nm_gaia.resolve(strict=True)
        except OSError:
            return _result(
                name, "warning",
                "local (file:) install but node_modules/@jaguilar87/gaia does not resolve",
                f"Run {_package_dev_command(project_root)} to reinstall",
            )
        return _result(
            name, "pass",
            f"local (file:) install {installed_ver or '?'} resolves correctly",
        )

    # NPM (registry) install: offline, so report mode + version and defer the
    # latest-version comparison to an explicit, network-using command.
    return _result(
        name, "info",
        f"npm (registry) install {installed_ver or '?'}; latest-version check skipped (offline)",
        "Check for a newer release with `npm outdated @jaguilar87/gaia` (network), then `gaia update`",
    )


def _resolve_global_gaia() -> "dict | None":
    """Resolve the ``gaia`` a bare, unqualified PATH invocation would run.

    Mirrors what a user's shell does for a plain ``gaia <subcommand>``:
    ``command -v gaia`` (``shutil.which``), then follow any symlink to the
    real launcher script. The launcher is always shipped at ``<pkg_root>/bin/gaia``
    (same layout ``_package_root()`` assumes for the running script), so the
    package root is two levels up from the resolved file.

    Returns None when ``gaia`` is not on PATH, or the resolved target does
    not exist -- both are the caller's signal to degrade to an advisory
    result rather than fabricate a comparison.
    """
    which_path = shutil.which("gaia")
    if not which_path:
        return None
    try:
        resolved = Path(which_path).resolve(strict=True)
    except OSError:
        return None

    # npm on Windows writes copied shims (gaia, gaia.cmd, gaia.ps1) into the
    # global prefix beside its node_modules instead of a link into bin/.
    pkg_root = resolved.parent.parent
    shim_package = resolved.parent / "node_modules" / "@jaguilar87" / "gaia"
    if resolved.parent.name != "bin" and shim_package.is_dir():
        pkg_root = shim_package
    pkg_json = _read_json(pkg_root / "package.json")
    version = pkg_json.get("version") if pkg_json else None

    content_hash = None
    hooks_content_hash = _load_hooks_content_hash()
    if hooks_content_hash is not None:
        hooks_dir = pkg_root / "hooks"
        if hooks_dir.is_dir():
            content_hash = hooks_content_hash(hooks_dir) or None

    return {"root": pkg_root, "version": version, "hash": content_hash}


def _resolve_workspace_expected_gaia(project_root: Path) -> "dict | None":
    """Resolve which ``gaia`` build THIS workspace expects.

    Prefers the workspace's own ``node_modules/@jaguilar87/gaia`` (a local or
    dev-pack install), falling
    back to whatever ``.claude/hooks`` resolves to (mirrors
    ``check_symlinks_freshness``) when there is no node_modules install.

    Returns None when neither source is present -- a plugin-mode workspace
    with no local expectation to compare against.
    """
    hooks_content_hash = _load_hooks_content_hash()

    nm_gaia = project_root / "node_modules" / "@jaguilar87" / "gaia"
    pkg_json = _read_json(nm_gaia / "package.json")
    if pkg_json:
        try:
            root = nm_gaia.resolve(strict=True)
        except OSError:
            root = nm_gaia
        content_hash = None
        if hooks_content_hash is not None and (root / "hooks").is_dir():
            content_hash = hooks_content_hash(root / "hooks") or None
        return {
            "root": root,
            "version": pkg_json.get("version"),
            "hash": content_hash,
            "source": "node_modules/@jaguilar87/gaia",
        }

    hooks_link = project_root / ".claude" / "hooks"
    if hooks_link.exists():
        try:
            resolved = hooks_link.resolve(strict=True)
        except OSError:
            return None
        root = resolved.parent
        pkg_json = _read_json(root / "package.json")
        content_hash = hooks_content_hash(resolved) or None if hooks_content_hash is not None else None
        return {
            "root": root,
            "version": pkg_json.get("version") if pkg_json else None,
            "hash": content_hash,
            "source": ".claude/hooks",
        }

    return None


@register_check("Global CLI alignment", order=58)
def check_global_cli_alignment(project_root: Path) -> dict:
    """Detect a PATH ``gaia`` that silently shadows what this workspace expects.

    The gap this closes: a stale GLOBAL install (e.g. an old ``npm install -g
    @jaguilar87/gaia`` left over from before local/dev installs became the
    norm) can sit earlier on PATH than the workspace's own gaia, so a bare
    ``gaia <subcommand>`` silently runs the global copy instead of the
    workspace's dev-pack shim -- with no warning that the two differ.

    Two independent signals, because a dev-pack rebuild (``gaia dev``)
    content-addresses the tarball but never bumps the tarball's internal
    ``package.json`` version (see ``check_symlinks_freshness``), so two
    genuinely different builds can report the identical semver:

      1. Version -- compares ``package.json`` version at each side.
      2. Content hash -- when versions match, compares the hooks tree's
         content digest (``gaia.hooks_build.hooks_content_hash``) to catch a
         same-version, different-code drift semver alone cannot see.

    A single physical file (PATH gaia IS the workspace's own install, e.g. a
    workspace-local ``node_modules/.bin`` shim or an intentional symlink) is
    always a pass regardless of the above -- there is nothing to diverge from.

    Advisory (info) when there is nothing to compare: no ``gaia`` resolvable
    on PATH, or no workspace-local install (node_modules or .claude/hooks) to
    check it against (plugin-mode).
    """
    name = "Global CLI alignment"

    global_info = _resolve_global_gaia()
    if global_info is None:
        return _result(
            name, "info",
            "no `gaia` resolvable on PATH -- nothing to compare against this workspace",
        )

    workspace_info = _resolve_workspace_expected_gaia(project_root)
    if workspace_info is None:
        return _result(
            name, "info",
            "no workspace-local gaia install (node_modules or .claude/hooks) to compare against (plugin-mode?)",
        )

    try:
        if os.path.samefile(global_info["root"], workspace_info["root"]):
            return _result(
                name, "pass",
                f"PATH gaia and the workspace's expected install are the same tree "
                f"({global_info['root']}, v{global_info['version'] or '?'})",
            )
    except OSError:
        pass

    g_ver, w_ver = global_info["version"], workspace_info["version"]
    g_root, w_root = global_info["root"], workspace_info["root"]

    if g_ver != w_ver:
        return _result(
            name, "warning",
            f"PATH gaia resolves to {g_root} (v{g_ver or '?'}) but this workspace "
            f"expects {w_root} (v{w_ver or '?'}, via {workspace_info['source']})",
            "Realign the global install with the workspace build "
            f"(`gaia doctor --target {w_ver or '<version>'}` lists the steps), or reorder PATH so "
            "the workspace's own gaia (its node_modules/.bin shim, ahead of the global "
            "install) wins.",
        )

    g_hash, w_hash = global_info["hash"], workspace_info["hash"]
    if g_hash and w_hash and g_hash != w_hash:
        return _result(
            name, "warning",
            f"PATH gaia ({g_root}) and this workspace's expected install "
            f"({w_root}, via {workspace_info['source']}) both report v{g_ver} but differ "
            f"in content (global build {g_hash} vs workspace build {w_hash})",
            "Realign the global install with the workspace build (reinstall the global "
            "copy from the same source), or reorder PATH so the workspace's own gaia "
            "wins over the global one.",
        )

    return _result(
        name, "pass",
        f"PATH gaia (v{g_ver or '?'}) matches this workspace's expected install "
        f"(v{w_ver or '?'}, via {workspace_info['source']})",
    )


@register_check("Executed copy alignment", order=59)
def check_executed_copy_alignment(project_root: Path) -> dict:
    """Detect a runtime entry that no longer matches the checkout it once linked.

    Every harness that loads Gaia from node_modules/@jaguilar87/gaia (OpenCode's
    plugin loader, Claude Code's .claude/ symlinks, a bare `require`) runs
    whatever that path resolves to at THAT moment. `gaia dev` always records a
    packed tarball; Gaia itself has no source-linking install mode, but a
    manually created local dependency (e.g. a hand-run `npm link`/`pnpm link`
    against this checkout) leaves node_modules as a live source symlink
    instead. A subsequent package-manager operation can replace either
    representation, so this check compares the executed entry with the
    current declaration.

    ALIGNED (pass): the resolved entry carries gaia.source_parity.SOURCE_MARKER
    -- whatever runs today IS the live checkout.
    MATERIALIZED (info): the resolved entry is a non-checkout copy while
    package.json pins a local tarball. That is the normal state of every
    tarball install (`gaia dev`, `npm install <tgz>`, the release sandbox),
    since the package ships without SOURCE_MARKER. A replaced source link
    leaves the same filesystem state and no trace of the link, so this check
    cannot tell the two apart; check_install_provenance diagnoses a diverged
    source link wherever `gaia dev` recorded one. The realpath actually
    resolved is always named in the detail.
    BROKEN (warning): the entry does not resolve at all.

    Out of scope (info): no local node_modules entry at all (plugin-mode), or
    a non-tarball spec (a registry install, or a `file:` dir spec already
    covered by check_source_parity) -- neither carries the link-vs-pin
    duality this check exists to catch.
    """
    name = "Executed copy alignment"
    nm_gaia = project_root / "node_modules" / "@jaguilar87" / "gaia"

    # is_symlink() also catches a DANGLING link (exists() alone follows it and
    # reports False), which must still reach the resolve() below to warn.
    if not nm_gaia.exists() and not nm_gaia.is_symlink():
        return _result(name, "info", "no node_modules/@jaguilar87/gaia entry to check (plugin-mode?)")

    try:
        resolved = nm_gaia.resolve(strict=True)
    except OSError:
        return _result(
            name, "warning",
            f"node_modules/@jaguilar87/gaia does not resolve ({nm_gaia})",
            f"Run {_package_dev_command(project_root)} to reinstall",
        )

    parity = _load_source_parity()
    if parity is not None and parity.is_source_checkout(resolved):
        return _result(
            name, "pass",
            f"aligned: node_modules/@jaguilar87/gaia -> {resolved} "
            "(the executed entry IS a Gaia source checkout)",
        )

    spec = _gaia_dep_spec(project_root)
    is_tarball_pin = bool(spec) and spec.startswith("file:") and spec.endswith(".tgz")
    if not is_tarball_pin:
        return _result(
            name, "info",
            f"node_modules/@jaguilar87/gaia -> {resolved}; not a source checkout, and "
            f"package.json pins {spec or 'no local spec'} (not a local tarball) -- no "
            "link-vs-pin duality to check",
        )

    return _result(
        name, "info",
        f"materialized: node_modules/@jaguilar87/gaia -> {resolved} is the copy "
        f"installed from the pinned tarball {spec} (the normal tarball install); "
        "whether a source link was replaced is not recorded here -- see Install provenance",
        f"If you expected this workspace to run a live source checkout, run "
        f"{_package_dev_command(project_root)} to repack and reinstall from source.",
    )


def _frontmatter_block(path: Path) -> "str | None":
    """Return the YAML frontmatter block (between the first two `---` fences).

    Component definitions (skills' SKILL.md, agents' <name>.md) open with a
    ``---`` fenced frontmatter block. Returns the text BETWEEN the fences, or
    None when the file is unreadable or has no opening ``---`` on line 1.

    Deliberately regex/string-based, not a YAML parse: doctor.py ships with
    zero third-party deps (stdlib only, like _extract_check_values), and the
    two fields these checks read (`name`, `skills`) are simple enough that a
    full YAML engine would be dead weight.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    # Split on fence lines. parts[0] == "" (before first ---), parts[1] == body.
    import re  # noqa: PLC0415
    parts = re.split(r"(?m)^---\s*$", text, maxsplit=2)
    if len(parts) < 3:
        return None
    return parts[1]


def _frontmatter_name(path: Path) -> "str | None":
    """Extract the `name:` value from a component's frontmatter, or None."""
    block = _frontmatter_block(path)
    if block is None:
        return None
    import re  # noqa: PLC0415
    m = re.search(r"(?m)^name:\s*(.+?)\s*$", block)
    if not m:
        return None
    # Strip optional surrounding quotes.
    return m.group(1).strip().strip("'\"")


def _frontmatter_skills(path: Path) -> "list[str]":
    """Extract the `skills:` list items from an agent's frontmatter.

    Supports the block-list form used across agents/*.md::

        skills:
          - agent-protocol
          - security-tiers

    Returns [] when there is no `skills:` key or the block is unreadable.
    """
    block = _frontmatter_block(path)
    if block is None:
        return []
    import re  # noqa: PLC0415
    lines = block.splitlines()
    skills: list[str] = []
    in_skills = False
    for line in lines:
        if re.match(r"(?m)^skills:\s*$", line):
            in_skills = True
            continue
        if in_skills:
            item = re.match(r"^\s*-\s*(.+?)\s*$", line)
            if item:
                skills.append(item.group(1).strip().strip("'\""))
                continue
            # A non-list, non-blank line ends the skills block.
            if line.strip() and not line.startswith(" "):
                break
    return skills


@register_check("Component naming", order=52)
def check_component_naming(project_root: Path) -> dict:
    """Check each skill/agent's frontmatter `name:` matches its dir/file name.

    Two conventions are enforced:
      - skills/<dir>/SKILL.md must declare ``name: <dir>``.
      - agents/<name>.md must declare ``name: <name>``.

    A mismatch silently breaks skill/agent resolution (the loader keys on the
    directory/file name, not the declared name), so it is an error. Files with
    no parseable frontmatter `name:` are reported separately as a warning --
    they are malformed but not necessarily a name collision.

    Advisory (info) when the skills/ and agents/ dirs are absent -- an
    un-scanned workspace, not a naming fault.
    """
    skills_dir = project_root / ".claude" / "skills"
    agents_dir = project_root / ".claude" / "agents"

    if not skills_dir.is_dir() and not agents_dir.is_dir():
        return _result(
            "Component naming", "info", "no skills/ or agents/ dirs found",
            "Run `gaia scan` or `gaia update`",
        )

    mismatches: list[str] = []
    missing_name: list[str] = []
    checked = 0

    # Skills: each subdir with a SKILL.md.
    if skills_dir.is_dir():
        for entry in sorted(skills_dir.iterdir()):
            skill_md = entry / "SKILL.md"
            if not (entry.is_dir() and skill_md.is_file()):
                continue
            checked += 1
            declared = _frontmatter_name(skill_md)
            if declared is None:
                missing_name.append(f"skills/{entry.name}/SKILL.md")
            elif declared != entry.name:
                mismatches.append(
                    f"skills/{entry.name}/SKILL.md declares name='{declared}'"
                )

    # Agents: each <name>.md (skip README.md and other non-agent docs).
    if agents_dir.is_dir():
        for entry in sorted(agents_dir.glob("*.md")):
            if entry.name == "README.md":
                continue
            checked += 1
            declared = _frontmatter_name(entry)
            stem = entry.stem
            if declared is None:
                missing_name.append(f"agents/{entry.name}")
            elif declared != stem:
                mismatches.append(
                    f"agents/{entry.name} declares name='{declared}'"
                )

    if mismatches:
        return _result(
            "Component naming", "error",
            f"{len(mismatches)} name/dir mismatch(es): {'; '.join(mismatches)}",
            "Rename the component's frontmatter `name:` to match its "
            "directory/file name (the loader keys on the path, not the name).",
        )
    if missing_name:
        return _result(
            "Component naming", "warning",
            f"{len(missing_name)} component(s) with no parseable frontmatter "
            f"name: {', '.join(missing_name)}",
            "Add a `name:` field to the component's frontmatter.",
        )
    return _result("Component naming", "pass", f"{checked} components name-matched")


@register_check("Skill cross-refs", order=53)
def check_skill_cross_refs(project_root: Path) -> dict:
    """Check that every skill an agent declares resolves to a real skill dir.

    Each agents/<name>.md frontmatter carries a ``skills:`` block-list; every
    entry must resolve to ``skills/<entry>/SKILL.md``. A dangling reference
    means the agent will fail skill injection at dispatch time, so it is an
    error -- the same severity model as check_agent_resolution, which validates
    the router's agent references.

    Advisory (info) when the agents/ dir is absent (un-scanned workspace).
    """
    agents_dir = project_root / ".claude" / "agents"
    skills_dir = project_root / ".claude" / "skills"

    if not agents_dir.is_dir():
        return _result(
            "Skill cross-refs", "info", "no agents/ dir found",
            "Run `gaia scan` or `gaia update`",
        )

    dangling: list[str] = []
    checked_refs = 0

    for entry in sorted(agents_dir.glob("*.md")):
        if entry.name == "README.md":
            continue
        for skill_name in _frontmatter_skills(entry):
            checked_refs += 1
            if not (skills_dir / skill_name / "SKILL.md").is_file():
                dangling.append(f"{entry.name} -> '{skill_name}'")

    if dangling:
        return _result(
            "Skill cross-refs", "error",
            f"{len(dangling)} dangling skill reference(s): {', '.join(dangling)}",
            "Fix the agent's `skills:` list or create the missing "
            "skills/<name>/SKILL.md (agents fail skill injection otherwise).",
        )

    if checked_refs == 0:
        return _result(
            "Skill cross-refs", "info", "no skill references declared in agents",
        )
    return _result("Skill cross-refs", "pass", f"{checked_refs} skill references resolve")


_PROSE_PAREN_SYMBOL_RE = r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\(\)`"

_SOURCE_MODULE_ROOTS = ("gaia", "hooks", "bin", "tools", "scripts")


def _is_codebase_symbol(ref: str) -> bool:
    """Decide whether a bare symbol reference names one of THIS repo's symbols.

    Discriminates a claim about a codebase symbol from an ordinary mention of a
    language builtin or a third-party API, which cannot be anchored to a Gaia
    file and must not be demanded to. Two accepted shapes: a dotted chain whose
    head is one of this repo's top-level packages, or a leaf carrying an
    underscore -- a multi-word snake_case (or `_`-prefixed private) name is a
    codebase-specific identifier, never an English word.

    Deliberate recall gap: a single bare word (``register``, ``exec``, ``main``)
    is ambiguous by construction and is NOT matched, so a genuine one-word
    symbol reference goes unflagged. Widening to catch it would flag every
    English word written with parentheses.
    """
    if "." in ref and ref.split(".", 1)[0] in _SOURCE_MODULE_ROOTS:
        return True
    leaf = ref.rsplit(".", 1)[-1]
    return "_" in leaf


def _strip_fenced_blocks(text: str) -> list[str]:
    """Return the document's lines with fenced code-block bodies blanked.

    Line-aligned so a reported line number matches the file. A fenced block is
    code being shown, not a citation making a claim, so its contents are not
    scanned.
    """
    lines: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            lines.append("")
            continue
        lines.append("" if fenced else line)
    return lines


@register_check("Symbol anchors", order=54)
def check_symbol_anchors(project_root: Path) -> dict:
    """Check skill/agent symbol references carry their ``file.py::symbol`` anchor.

    An anchored reference is resolvable: a checker can open the file and confirm
    the symbol is still there. The same reference written as prose parentheses --
    ``_is_protected()`` -- names no file, so nothing can resolve it and nothing
    invalidates it when the symbol is deleted.

    Matches only an EMPTY-paren backticked identifier. A call written with
    arguments (``Path("/x").unlink()``, ``execSync("kubectl delete ...")``) is
    illustrating usage rather than citing a symbol, and demanding an anchor
    there would be wrong. ``_is_codebase_symbol`` then filters to references
    that could be anchored at all.

    Warning, not error: an un-anchored reference is authoring drift-blindness,
    not a broken install -- nothing fails at dispatch time because of it.

    Advisory (info) when neither dir is present -- an un-scanned workspace.
    Vendored trees (``node_modules``) are skipped: third-party docs are not
    Gaia components and their symbols anchor to nothing here.
    """
    import re  # noqa: PLC0415

    roots = [
        project_root / ".claude" / "skills",
        project_root / ".claude" / "agents",
    ]
    if not any(root.is_dir() for root in roots):
        return _result(
            "Symbol anchors", "info", "no skills/ or agents/ dirs found",
            "Run `gaia scan` or `gaia update`",
        )

    pattern = re.compile(_PROSE_PAREN_SYMBOL_RE)
    unanchored: list[str] = []
    scanned = 0

    for root in roots:
        if not root.is_dir():
            continue
        for md in sorted(root.rglob("*.md")):
            if "node_modules" in md.parts:
                continue
            try:
                text = md.read_text(encoding="utf-8")
            except OSError:
                continue
            scanned += 1
            rel = md.relative_to(project_root / ".claude")
            for lineno, line in enumerate(_strip_fenced_blocks(text), 1):
                for match in pattern.finditer(line):
                    ref = match.group(1)
                    if _is_codebase_symbol(ref):
                        unanchored.append(f"{rel}:{lineno} `{ref}()`")

    if unanchored:
        shown = "; ".join(unanchored[:8])
        more = f" (+{len(unanchored) - 8} more)" if len(unanchored) > 8 else ""
        return _result(
            "Symbol anchors", "warning",
            f"{len(unanchored)} un-anchored symbol reference(s): {shown}{more}",
            "Rewrite each as `path/to/file.py::symbol` so the reference "
            "resolves and fails loudly when the symbol is deleted.",
        )
    return _result(
        "Symbol anchors", "pass",
        f"{scanned} component docs carry no un-anchored symbol references",
    )


@register_check("Identity", order=60)
def check_identity(project_root: Path) -> dict:
    """Check orchestrator agent is configured.

    On the plugin channel the orchestrator file and the ``agent`` default come
    from the plugin; a workspace ``agent`` field still overrides that default,
    so one naming another agent is an error there too.
    """
    issues = []
    infos = []
    plugin = _plugin_tree(project_root)
    agents_root = plugin if plugin is not None else project_root / ".claude"

    agent_path = agents_root / "agents" / "gaia-orchestrator.md"
    if not agent_path.is_file():
        issues.append(f"gaia-orchestrator.md not found in {agent_path.parent}")

    local_settings = project_root / ".claude" / "settings.local.json"
    local_agent = (_read_json(local_settings) or {}).get("agent") if local_settings.is_file() else None
    if plugin is not None:
        agent = local_agent or (_read_json(plugin / "settings.json") or {}).get("agent")
        if agent != "gaia-orchestrator":
            issues.append(f'Agent set to "{agent}" (expected "gaia-orchestrator")' if agent
                          else "No agent field in the plugin's settings.json")
    elif local_settings.is_file():
        data = _read_json(local_settings)
        if data:
            agent = data.get("agent")
            if agent == "gaia-orchestrator":
                pass  # correct
            elif agent:
                issues.append(f'Agent set to "{agent}" (expected "gaia-orchestrator")')
            else:
                issues.append("No agent field in settings.local.json")
    else:
        issues.append("settings.local.json missing")

    claude_md = project_root / "CLAUDE.md"
    if claude_md.is_file():
        infos.append("Legacy CLAUDE.md present (no longer used)")

    if issues:
        return _result("Identity", "error", "; ".join(issues), "Run `gaia scan` or `gaia update`")
    if infos:
        return _result("Identity", "info", f"Orchestrator configured -- {'; '.join(infos)}")
    return _result("Identity", "pass", "Orchestrator agent configured")


def _load_host_attestation():
    """Import ``modules.security.host_attestation``, inserting hooks/ on sys.path.

    Same lazy-import contract as ``_load_hooks_content_hash`` /
    ``_load_source_parity``: doctor.py runs as a bin/cli script whose sys.path
    lacks hooks/, and the module resolves as ``modules.security.host_attestation``
    only once hooks/ itself is on sys.path (the same convention
    ``check_hooks_importable`` and every hook entry point rely on -- hooks/ has
    no ``__init__.py``, so it is an implicit namespace package). Returns None on
    any import failure so the caller degrades instead of crashing doctor.
    """
    try:
        import sys as _sys  # noqa: PLC0415
        hooks_dir = _package_root() / "hooks"
        if str(hooks_dir) not in _sys.path:
            _sys.path.insert(0, str(hooks_dir))
        from modules.security import host_attestation  # noqa: PLC0415
        return host_attestation
    except Exception:
        return None


@register_check("OpenCode host liveness", order=61)
def check_opencode_host_liveness() -> dict:
    """Report whether the CURRENT host run has a recorded identity attestation.

    OpenCode never logs a successful plugin load -- the absence of a failure
    proves nothing about whether a host is actually alive. So this check does
    not infer liveness from anything indirect; it reads the ONE positive
    signal Gaia has, ``modules.security.host_attestation``'s per-host-run
    ledger (``hooks/modules/security/host_attestation.py``), scoped to
    ``host_run_id()`` -- the namespace of the process that is the PARENT of
    ``gaia doctor`` itself, exactly as every attestation issuer and resolver
    scopes its own reads and writes.

    Three outcomes, and only one of them claims liveness:
      PASS  -- the current host run's ledger file exists and carries at least
               one recorded attestation: a Gaia-side process vouched for this
               run.
      INFO  -- no ledger file for this host run, or a ledger with zero
               records. This is reported as an explicit ABSENCE, never as a
               false pass: it is the ordinary state for any session not
               dispatched under an attested OpenCode host (including a bare
               `gaia doctor` run from a shell), not a failure to diagnose.
      INFO  -- the host_attestation module itself failed to import (a broken
               or partial install) -- degrade rather than crash the run.
    """
    name = "OpenCode host liveness"

    host_attestation = _load_host_attestation()
    if host_attestation is None:
        return _result(
            name, "info",
            "modules.security.host_attestation not importable -- liveness NOT verified",
        )

    host_run = host_attestation.host_run_id()
    path = host_attestation.ledger_path(host_run)
    if not path.is_file():
        return _result(
            name, "info",
            f"no attestation ledger for the current host run ({host_run}) -- "
            "ABSENCE, not a failure: OpenCode never logs a successful load, so "
            "no record here means liveness is unconfirmed, never a false OK",
        )

    data = _read_json(path)
    records = data.get("records") if isinstance(data, dict) else None
    if not isinstance(records, dict) or not records:
        return _result(
            name, "info",
            f"attestation ledger for host run {host_run} exists at {path} but "
            "carries no records -- ABSENCE of attestation, not a failure",
        )

    return _result(
        name, "pass",
        f"host run {host_run} has {len(records)} attestation(s) recorded at {path}",
    )


# OpenCode parses its flags with effect's Config.boolean, which accepts exactly
# these spellings; the specific flag, when set, overrides the umbrella.
_OPENCODE_BOOLEAN = {
    "true": True, "yes": True, "on": True, "1": True, "y": True,
    "false": False, "no": False, "off": False, "0": False, "n": False,
}


@register_check("OpenCode background subagents", order=62)
def check_opencode_background_subagents(project_root: Path) -> dict:
    """Name the shell line OpenCode needs for background subagents when the opencode channel is recorded.

    Reported as info, never a warning: subagents still run in the foreground
    without it, and only the user's shell can set it.
    """
    name = "OpenCode background subagents"
    from cli import _manifest  # noqa: PLC0415

    recorded = (_manifest.load(project_root) or {}).get("package_channels", [])
    if _manifest.OPENCODE_CHANNEL not in recorded:
        return _result(name, "info", "opencode channel not recorded in this workspace")

    specific = "OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS"
    flag = specific if specific in os.environ else "OPENCODE_EXPERIMENTAL"
    raw = os.environ.get(flag)
    enabled = _OPENCODE_BOOLEAN.get(raw)
    if raw is not None and enabled is None:
        return _result(
            name, "info",
            f"OpenCode rejects {flag}={raw!r}: it reads only {'|'.join(_OPENCODE_BOOLEAN)}, "
            f"case-sensitive; use: {_manifest.OPENCODE_BACKGROUND_SUBAGENTS_EXPORT}",
        )
    if enabled:
        return _result(name, "pass", f"background subagents enabled by {flag}={raw}")
    return _result(
        name, "info",
        "OpenCode runs subagents in the foreground only; to enable background subagents add "
        f"this line to your shell profile: {_manifest.OPENCODE_BACKGROUND_SUBAGENTS_EXPORT}",
    )


@register_check("Agent routing", order=65)
def check_agent_resolution(project_root: Path) -> dict:
    """Check every agent the router can dispatch resolves to a real file.

    Routing lives in the ``surface_routing`` table in gaia.db, seeded from each
    agent's ``routing:`` frontmatter block by
    ``tools/scan/seed_surface_routing.py`` at install time. This check reads
    that table through the SAME loader
    (``tools.context.surface_router.load_surface_routing_config``) used by
    routing diagnostics and dispatch support.

    Verifies that each surface's ``primary_agent`` and the top-level
    ``reconnaissance_agent`` map to an ``agents/<name>.md`` that exists. A
    routing entry that points at a missing agent silently breaks dispatch for
    that surface, so an unresolved agent is an error.

    Advisory when the DB or the ``surface_routing`` table is absent/empty (a
    workspace that has not yet run `gaia install`, which is what seeds the
    table): info, not error -- mirrors the loader's own degraded-config
    fallback (``version == "missing"``).
    """
    try:
        import sys as _sys  # noqa: PLC0415
        tools_dir = str(_package_root() / "tools" / "context")
        if tools_dir not in _sys.path:
            _sys.path.insert(0, tools_dir)
        from surface_router import load_surface_routing_config  # noqa: PLC0415
    except ImportError:
        return _result(
            "Agent routing", "warning",
            "tools/context/surface_router.py not importable -- cannot verify routing",
            "Check gaia installation",
        )

    db_path = _db_path()

    try:
        data = load_surface_routing_config(db_path=db_path)
    except Exception as exc:
        return _result(
            "Agent routing", "warning", f"could not query surface_routing table: {exc}",
            "Run `gaia install --skip-workspace` to reseed",
        )

    if not isinstance(data, dict) or data.get("version") == "missing":
        return _result(
            "Agent routing", "info", "surface_routing table not seeded",
            "Run `gaia install --skip-workspace` (seeds via tools/scan/seed_surface_routing.py)",
        )

    plugin = _plugin_tree(project_root)
    agents_dir = (plugin if plugin is not None else project_root / ".claude") / "agents"

    # Collect the agents the router references: one per surface + recon.
    referenced: dict[str, str] = {}  # agent name -> where it is referenced
    for surface, cfg in (data.get("surfaces", {}) or {}).items():
        if isinstance(cfg, dict) and cfg.get("primary_agent"):
            referenced.setdefault(cfg["primary_agent"], f"surface '{surface}'")
    recon = data.get("reconnaissance_agent")
    if recon:
        referenced.setdefault(recon, "reconnaissance_agent")

    if not referenced:
        return _result(
            "Agent routing", "warning", "no agents referenced in surface_routing table",
            "Run `gaia install --skip-workspace` to reseed",
        )

    unresolved = sorted(
        f"{name} ({where})"
        for name, where in referenced.items()
        if not (agents_dir / f"{name}.md").is_file()
    )
    if unresolved:
        return _result(
            "Agent routing", "error",
            f"{len(unresolved)} routed agent(s) not found: {', '.join(unresolved)}",
            "Run `gaia update` to recreate agent files",
        )

    return _result("Agent routing", "pass", f"{len(referenced)} routed agents resolve")


@register_check("Settings", order=70)
def check_settings(project_root: Path) -> dict:
    """Check settings.local.json for permissions and for entries a Gaia release retired.

    Hook registration is counted across every channel by check_hook_registrations.
    """
    from modules.core.plugin_setup import (  # noqa: PLC0415
        RETIRED_DENY_RULES,
        RETIRED_TOOL_NAMES,
        _tool_name,
    )

    fix = f"`gaia install --workspace {command_arg(str(project_root))}`"
    local_path = project_root / ".claude" / "settings.local.json"
    if not local_path.is_file():
        return _result("Settings", "error", "settings.local.json missing", fix)

    data = _read_json(local_path)
    if not data:
        return _result("Settings", "error", "Invalid JSON in settings.local.json",
                       f"Fix or delete {local_path}, then {fix}")

    perms = data.get("permissions", {})
    allow = perms.get("allow", [])
    deny = perms.get("deny", [])
    retired = [e for e in deny if e in RETIRED_DENY_RULES]
    retired += [e for e in allow if _tool_name(e) in RETIRED_TOOL_NAMES]
    if retired:
        return _result("Settings", "warning",
                       f"{len(retired)} permission entries a Gaia release retired remain", fix)

    perm_count = len(allow) + len(deny)
    if not allow:
        return _result("Settings", "info", f"{perm_count} rules -- No allow rules (tools will prompt for approval)")
    return _result("Settings", "pass", f"{perm_count} rules")


def _pair_label(event: str, matcher: str) -> str:
    return f"{event}[{matcher}]" if matcher else event


@register_check("Hook registrations", order=72)
def check_hook_registrations(project_root: Path) -> dict:
    """Every shipped (event, matcher) registered exactly once across all channels.

    Registrations are summed over the plugin's hooks.json and the workspace,
    project and user settings files; zero means the hook never runs, more than
    one means it runs that many times per event.
    """
    name = "Hook registrations"
    channels = _active_channels(project_root)
    shipped = _shipped_hooks(channels)
    expected = {(event, matcher) for event, matcher, _ in _hook_handlers(shipped)}
    fix = _hook_fix(project_root, channels)
    if not expected:
        return _result(name, "error", "no shipped hooks.json readable to count registrations against", fix)

    sources: dict = {}
    for source, event, matcher, _ in _gaia_registrations(project_root, channels, shipped):
        sources.setdefault((event, matcher), []).append(source)

    issues = [f"{_pair_label(*pair)} not registered" for pair in sorted(expected - sources.keys())]
    issues += [
        f"{_pair_label(*pair)} registered {len(found)} times ({', '.join(found)})"
        for pair, found in sorted(sources.items()) if len(found) > 1
    ]
    issues += [
        f"{_pair_label(*pair)} registered but no longer shipped ({', '.join(found)})"
        for pair, found in sorted(sources.items()) if pair not in expected
    ]
    if issues:
        return _result(name, "error", "; ".join(issues), fix)
    return _result(name, "pass", f"{len(expected)} (event, matcher) pairs registered once each")


@register_check("Hook commands", order=74)
def check_hook_commands(project_root: Path) -> dict:
    """Every registered Gaia hook command resolves to an existing interpreter and file."""
    name = "Hook commands"
    channels = _active_channels(project_root)
    registrations = _gaia_registrations(project_root, channels, _shipped_hooks(channels))
    commands = sorted({(source, command) for source, _, _, command in registrations})
    ws = command_arg(str(project_root))
    if channels["npm"] or (project_root / ".claude" / "hooks").exists():
        fix = f"`gaia install --workspace {ws}`"
    else:
        fix = f"`gaia uninstall --workspace {ws}` (removes registrations whose package is gone)"
    if not commands:
        return _result(name, "warning", "no Gaia hook command registered through any channel",
                       _hook_fix(project_root, channels))

    broken = []
    unverified = 0
    for source, command in commands:
        problems = _command_problems(command, project_root, channels["plugin_root"])
        if problems is None:
            unverified += 1
        elif problems:
            broken.append(f"{source}: {'; '.join(problems)}")
    if broken:
        return _result(name, "error", " | ".join(broken), fix)
    checked = len(commands) - unverified
    if not checked:
        return _result(name, "info",
                       f"{unverified} plugin hook commands resolve through CLAUDE_PLUGIN_ROOT, "
                       "which this process does not set; not verified")
    return _result(name, "pass", f"{checked} hook commands resolve to an interpreter and a file")


@register_check("Hook files", order=80)
def check_hook_files(project_root: Path) -> dict:
    """Check all expected hook scripts exist."""
    hooks = [
        ("pre_tool_use.py", True),
        ("post_tool_use.py", True),
        ("user_prompt_submit.py", True),
        ("session_start.py", True),
        ("session_end_hook.py", False),
        ("subagent_stop.py", False),
        ("subagent_start.py", False),
        ("stop_hook.py", False),
        ("task_completed.py", False),
        ("pre_compact.py", False),
        ("post_compact.py", False),
    ]

    errors = []
    warnings = []
    valid = 0
    total = len(hooks)

    for filename, required in hooks:
        hook_path = project_root / ".claude" / "hooks" / filename
        if hook_path.is_file():
            valid += 1
        elif required:
            errors.append(f"{filename} missing")
        else:
            warnings.append(filename)

    if errors:
        return _result("Hook files", "error", "; ".join(errors),
                       f"`gaia install --workspace {command_arg(str(project_root))}`")
    if warnings:
        return _result(
            "Hook files",
            "warning",
            f"{valid}/{total} found (missing: {', '.join(warnings)})",
            f"`gaia install --workspace {command_arg(str(project_root))}`",
        )
    return _result("Hook files", "pass", f"{valid}/{total} found")


@register_check("project-context", order=90)
def check_project_context(project_root: Path) -> dict:
    """Check project context contracts exist in the DB.

    Reads from the project_context_contracts table in gaia.db.
    """
    try:
        from gaia.project import current as _project_current
        from gaia.store.writer import _connect as _store_connect
        ws = _project_current(cwd=project_root)
        con = _store_connect()
        try:
            row = con.execute(
                "SELECT COUNT(*) FROM project_context_contracts WHERE workspace = ?",
                (ws,),
            ).fetchone()
            count = row[0] if row else 0
        finally:
            con.close()
    except Exception as exc:
        return _result("project-context", "warning", f"DB read error: {exc}", "Run `gaia scan`")

    if count == 0:
        return _result("project-context", "info", "No contracts in DB", "Run `gaia scan`")

    if count < 3:
        return _result(
            "project-context", "info",
            f"{count} contracts (expected >=3)",
            "Run `gaia scan` to enrich",
        )

    return _result("project-context", "pass", f"{count} contracts")


@register_check("Project dirs", order=100)
def check_project_dirs(project_root: Path) -> dict:
    """Check paths declared in project-context contracts exist on disk.

    Reads the infrastructure.paths payload from project_context_contracts
    in gaia.db. Falls back gracefully when no paths contract exists.
    """
    try:
        import json as _json
        from gaia.project import current as _project_current
        from gaia.store.writer import _connect as _store_connect
        ws = _project_current(cwd=project_root)
        con = _store_connect()
        try:
            row = con.execute(
                "SELECT payload FROM project_context_contracts "
                "WHERE workspace = ? AND contract_name = 'infrastructure'",
                (ws,),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return _result("Project dirs", "pass", "Skipped (DB read error)")

    if not row:
        return _result("Project dirs", "pass", "Skipped (no infrastructure contract)")

    try:
        payload = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
    except Exception:
        return _result("Project dirs", "pass", "Skipped (parse error)")

    paths = (payload or {}).get("paths") or {}
    issues = []
    verified = 0

    # Path values may be a single string (e.g. "project_root": ".") or a list
    # of strings (e.g. "scan_targets": [".", "src"]). Normalize to a flat list
    # of (label, str) pairs so `project_root / value` is always Path / str.
    for key, value in paths.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            entries = [(f"{key}[{i}]", str(v)) for i, v in enumerate(value) if v]
        else:
            entries = [(key, str(value))]

        for label, dir_path in entries:
            verified += 1
            if not (project_root / dir_path).exists():
                issues.append(f"{label}: {dir_path} not found")

    if issues:
        return _result("Project dirs", "warning", "; ".join(issues), "Create missing directories or update paths")

    return _result("Project dirs", "pass", f"{verified} paths verified")


@register_check("memory_fts5_db", order=120)
def check_memory_fts5_db(project_root: Path) -> dict:
    """Check if episodes_fts virtual table exists and has rows in gaia.db."""
    try:
        import sys as _sys
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.store.writer import _connect as _store_connect
    except ImportError:
        return _result(
            "memory_fts5_db",
            "warning",
            "gaia.store.writer not importable — cannot verify episodes_fts",
            "Check gaia installation",
        )

    try:
        con = _store_connect()
        try:
            row = con.execute("SELECT COUNT(*) FROM episodes_fts").fetchone()
            count = row[0] if row else 0
        finally:
            con.close()
    except Exception as exc:
        return _result(
            "memory_fts5_db",
            "warning",
            f"episodes_fts not accessible in gaia.db: {exc}",
            "Run: gaia doctor --fix",
        )

    if count > 0:
        return _result("memory_fts5_db", "pass", f"episodes_fts in gaia.db: {count} rows indexed")
    return _result(
        "memory_fts5_db",
        "info",
        "episodes_fts table present in gaia.db but empty (no episodes yet)",
    )


@register_check("memory_fts5_count", order=130)
def check_memory_fts5_count(project_root: Path) -> dict:
    """Check FTS5 indexed count against total episode count in gaia.db.

    The indexed count is episodes_fts, the total is episodes; under 90%
    indexed is a warning.
    """
    try:
        import sys as _sys
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.store.writer import _connect as _store_connect
    except ImportError:
        return _result(
            "memory_fts5_count",
            "info",
            "gaia.store.writer not importable — FTS5 count skipped",
        )

    try:
        con = _store_connect()
        try:
            indexed_row = con.execute("SELECT COUNT(*) FROM episodes_fts").fetchone()
            indexed = indexed_row[0] if indexed_row else 0
            total_row = con.execute("SELECT COUNT(*) FROM episodes").fetchone()
            total = total_row[0] if total_row else 0
        finally:
            con.close()
    except Exception as exc:
        return _result("memory_fts5_count", "info", f"Could not query FTS5 count from gaia.db: {exc}")

    if total == 0:
        return _result("memory_fts5_count", "pass", "No episodes to index")

    pct = indexed / total
    if pct < 0.90:
        return _result(
            "memory_fts5_count",
            "warning",
            f"FTS5 index incomplete: {indexed}/{total} episodes indexed ({pct:.0%})",
            "Run: gaia doctor --fix",
        )
    return _result("memory_fts5_count", "pass", f"{indexed}/{total} episodes indexed ({pct:.0%})")


@register_check("hooks-importable", order=145)
def check_hooks_importable(project_root: Path) -> dict:
    """Check that every module under hooks/ imports cleanly on this platform.

    Platform-specific stdlib usage in a hook module (e.g. an unconditional
    `import fcntl` -- POSIX-only, absent on Windows) otherwise surfaces only
    at hook-execution time: Claude Code invokes the hook, Python raises
    ModuleNotFoundError, and the failure is easy to miss because a hook's
    stdout/stderr is not surfaced the way a normal command's is. This check
    eagerly imports every hooks/ module (entry points + modules/*, mirroring
    the sys.path setup pre_tool_use.py etc. rely on: `modules.xxx` /
    `adapters.xxx` resolve because hooks/ itself is on sys.path) so a
    platform incompatibility is caught here, LOUDLY (severity=error, not a
    silent warning), naming the exact module and ImportError.
    """
    import importlib
    import sys as _sys

    hooks_dir = _package_root() / "hooks"
    if not hooks_dir.is_dir():
        return _result(
            "hooks-importable",
            "warning",
            f"hooks/ directory not found at {hooks_dir}",
        )

    if str(hooks_dir) not in _sys.path:
        _sys.path.insert(0, str(hooks_dir))

    module_names = []
    for py_file in sorted(hooks_dir.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(hooks_dir)
        if rel.name == "__init__.py":
            parts = rel.parts[:-1]
            if not parts:
                continue  # hooks/__init__.py itself does not exist today
        else:
            parts = rel.with_suffix("").parts
        module_names.append(".".join(parts))

    failures = []
    for mod_name in module_names:
        try:
            importlib.import_module(mod_name)
        except ImportError as exc:
            failures.append(f"{mod_name}: {exc}")
        except Exception as exc:
            failures.append(f"{mod_name}: {type(exc).__name__}: {exc}")

    total = len(module_names)
    if failures:
        return _result(
            "hooks-importable",
            "error",
            f"{len(failures)}/{total} hook module(s) fail to import on "
            f"{_sys.platform}: " + "; ".join(failures),
            "Fix the platform-specific import named above (guard it behind "
            "a platform check or replace it with a cross-platform equivalent).",
        )
    return _result(
        "hooks-importable",
        "pass",
        f"{total}/{total} hook modules importable on {_sys.platform}",
    )


def _apply_agent_fix(project_root: Path) -> dict:
    """Write agent='gaia-orchestrator' to settings.local.json top-level.

    Preserves the rest of the JSON content; writes indent=2 with a trailing newline.
    """
    settings_path = project_root / ".claude" / "settings.local.json"
    if not settings_path.is_file():
        return {
            "name": "agent_field",
            "status": "failed",
            "detail": "settings.local.json missing",
        }

    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        return {
            "name": "agent_field",
            "status": "failed",
            "detail": f"Could not read settings.local.json: {exc}",
        }

    if data.get("agent") == "gaia-orchestrator":
        return {
            "name": "agent_field",
            "status": "noop",
            "detail": "agent field already set to gaia-orchestrator",
        }

    data["agent"] = "gaia-orchestrator"

    try:
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
    except Exception as exc:
        return {
            "name": "agent_field",
            "status": "failed",
            "detail": f"Could not write settings.local.json: {exc}",
        }

    return {
        "name": "agent_field",
        "status": "applied",
        "detail": "Wrote agent=gaia-orchestrator to settings.local.json",
    }


def _apply_fts5_backfill(project_root: Path) -> dict:
    """Rebuild the episodes_fts index from the episodes table in gaia.db.

    ``episodes_fts`` is a content-linked FTS5 table (``content='episodes'``)
    kept in sync by INSERT/UPDATE/DELETE triggers declared in schema.sql. When
    it drifts from the content table (e.g. rows inserted before the triggers
    existed, or a corrupted index), the canonical repair is the FTS5
    ``'rebuild'`` command, which re-derives the full index from ``episodes``.
    """
    try:
        import sys as _sys
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.store.writer import _connect as _store_connect
    except ImportError as exc:
        return {"name": "fts5_backfill", "status": "failed", "detail": f"gaia.store.writer not importable: {exc}"}

    try:
        con = _store_connect()
        try:
            con.execute("INSERT INTO episodes_fts(episodes_fts) VALUES('rebuild')")
            con.commit()
        finally:
            con.close()
        return {"name": "fts5_backfill", "status": "applied", "detail": "episodes_fts rebuilt from episodes table"}
    except Exception as exc:
        return {"name": "fts5_backfill", "status": "failed", "detail": f"FTS5 rebuild failed: {exc}"}


@register_check("Memory store", order=110)
def check_memory_dirs(project_root: Path) -> dict:
    """Check the episodic memory store is present in gaia.db.

    Episodic memory is DB-canonical (brief ``episodic-workflow-to-db``): every
    agent turn is written as a row in the ``episodes`` table of ``~/.gaia/gaia.db``
    via ``gaia.store.writer.insert_episode``, and the schema's INSERT trigger
    indexes it into ``episodes_fts``. The legacy filesystem layout
    (``.claude/project-context/episodic-memory/`` and
    ``workflow-episodic-memory/``) was superseded by these DB writers and is no
    longer created on the canonical path, so this check validates the DB table
    rather than the absence/presence of those directories.
    """
    try:
        import sys as _sys
        pkg_root = str(_package_root())
        if pkg_root not in _sys.path:
            _sys.path.insert(0, pkg_root)
        from gaia.store.writer import _connect as _store_connect
    except ImportError:
        return _result(
            "Memory store",
            "warning",
            "gaia.store.writer not importable — cannot verify episodes table",
            "Check gaia installation",
        )

    try:
        con = _store_connect()
        try:
            row = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='episodes'"
            ).fetchone()
        finally:
            con.close()
    except Exception as exc:
        return _result(
            "Memory store",
            "warning",
            f"episodes table not accessible in gaia.db: {exc}",
            "Run: gaia doctor --fix",
        )

    if row is not None:
        return _result("Memory store", "pass", "episodes table present in gaia.db")
    return _result(
        "Memory store",
        "warning",
        "episodes table missing from gaia.db",
        # Deliberately not the .sh: that reference path applies pending
        # migrations with no consent gate, and this hint is shown to a user
        # whose database already holds data.
        "Run: gaia install --skip-workspace",
    )


@register_check("Hooks active & fresh", order=150)
def check_hooks_active_fresh(project_root: Path) -> dict:
    """Tell the user whether THIS running session's hooks are the current build.

    The gap this closes: `gaia dev` re-points ``.claude/hooks`` at a freshly
    packed build, but Claude Code loaded its hooks ONCE at session start and
    keeps running that in-memory copy until the session restarts. So "the
    files on disk are fresh" (order 55) does not answer "are the hooks I am
    running fresh?". This check answers the second question by comparing the
    build THIS session pinned at start (SessionStart hook -> session_registry
    ``pinned_build``) against the build ``.claude/hooks`` resolves to NOW.

    Classification:
      * ACTIVE  (pass)    -- pinned build == currently wired build. The running
                             hooks ARE the current code.
      * STALE   (warning) -- pinned build != wired build. A newer build was
                             installed since this session started; restart
                             Claude Code to load it.
      * MISCONFIGURED (warning) -- wired ``.claude/hooks`` != the installed
                             node_modules package. Independent of the session
                             marker; surfaced first because it is a wiring
                             fault, not a staleness one.
      * UNKNOWN (info)    -- no session id in the env, or no pinned_build marker
                             for this session (legacy entry / pre-restart). NOT
                             a false pass: it self-heals on the next SessionStart
                             fire for this session id, and that includes a plain
                             `claude --resume`/`--continue` (SessionStart's
                             matcher is `startup|resume|clear|compact|fork`, so resuming
                             -- or a `/compact` -- re-reads settings and
                             re-runs the hook, which re-pins the marker
                             regardless of `source`) -- not only a brand-new
                             session.
    """
    name = "Hooks active & fresh"
    hooks_link = project_root / ".claude" / "hooks"

    if not hooks_link.exists():
        return _result(name, "info", ".claude/hooks not present")
    try:
        wired = hooks_link.resolve(strict=True)
    except OSError:
        return _result(
            name, "warning", ".claude/hooks does not resolve",
            "Run `gaia update` to repair symlinks",
        )

    hooks_content_hash = _load_hooks_content_hash()
    if hooks_content_hash is None:
        return _result(name, "info", "gaia.hooks_build unavailable -- cannot compute hooks hash")

    wired_hash = hooks_content_hash(wired)
    if not wired_hash:
        return _result(name, "info", f"could not digest wired hooks at {wired}")

    # MISCONFIGURED: wired hooks are not the installed package's hooks. Only
    # meaningful when a node_modules install is present (plugin-mode has none).
    nm_hooks = project_root / "node_modules" / "@jaguilar87" / "gaia" / "hooks"
    if nm_hooks.is_dir():
        installed_hash = hooks_content_hash(nm_hooks)
        if installed_hash and installed_hash != wired_hash:
            return _result(
                name, "warning",
                f".claude/hooks (build {wired_hash}) does not match the installed "
                f"package (build {installed_hash})",
                "Run `gaia update` (or `gaia dev --workspace <ws> --channel npm` from source) to re-point hooks at the installed build",
            )

    # Live-session freshness needs the session id + its pinned marker.
    session_id = _current_session_id()
    if not session_id:
        return _result(
            name, "info",
            f"session id unavailable ({'/'.join(_SESSION_ID_ENV_VARS)} unset) -- "
            f"cannot verify live freshness; wired build {wired_hash}",
        )

    registry = _read_json(_SESSION_REGISTRY_PATH) if _SESSION_REGISTRY_PATH.is_file() else None
    entry = None
    if isinstance(registry, dict):
        entry = (registry.get("sessions") or {}).get(session_id)
    marker = entry.get("pinned_build") if isinstance(entry, dict) else None
    marker_hash = marker.get("hooks_hash") if isinstance(marker, dict) else None

    if not marker_hash:
        return _result(
            name, "info",
            f"no pinned build marker for session {session_id[:8]} (wired build "
            f"{wired_hash}); exit and run `claude --resume` (or start a fresh "
            f"session) to record it -- resuming re-reads settings and re-runs "
            f"SessionStart, so it will refresh this marker",
        )

    if marker_hash == wired_hash:
        return _result(
            name, "pass",
            f"ACTIVE -- running hooks build {wired_hash} is the currently wired build",
        )
    return _result(
        name, "warning",
        f"STALE -- running hooks build {marker_hash} but {wired_hash} is now wired",
        "Hooks changed since session start; restart Claude Code to load the current code",
    )


_SEVERITY_ICONS = {
    "pass": "PASS",
    "info": "INFO",
    "warning": "WARN",
    "error": "FAIL",
}


def _print_human(results: list, version_detail: str = "", workspace: Path = None) -> None:
    """Print human-readable doctor output.

    Format follows brew/npm doctor conventions: one line per check,
    severity tag, inline `Fix:` hint when actionable. Summary line at
    the end counts checks by severity (errors / warnings / info / pass)
    so the user can see at a glance whether the install needs attention.
    """
    version_tag = f" ({version_detail})" if version_detail else ""
    print(f"\n  Gaia Health Check{version_tag}\n")
    if workspace:
        print(f"  Workspace: {workspace}\n")

    for r in results:
        icon = _SEVERITY_ICONS.get(r["severity"], "????")
        # A name past 22 characters pushes its detail to the right.
        print(f"    [{icon}] {r['name']:<22} {r['detail']}")
        if r["severity"] in ("warning", "error") and r.get("fix"):
            print(f"               Fix: {r['fix']}")

    print()

    errors = sum(1 for r in results if r["severity"] == "error")
    warnings = sum(1 for r in results if r["severity"] == "warning")
    infos = sum(1 for r in results if r["severity"] == "info")
    passes = sum(1 for r in results if r["severity"] == "pass")

    counts = f"  Summary: {errors} error(s), {warnings} warning(s), {infos} info, {passes} pass"
    print(counts)

    if errors:
        print("  Status: CRITICAL -- Gaia is degraded. See inline Fix: hints above.\n")
    elif warnings:
        print("  Status: ISSUES FOUND -- usable but degraded. See inline Fix: hints above.\n")
    else:
        print("  Status: HEALTHY\n")


def register(subparsers):
    """Register the doctor subcommand."""
    sub = subparsers.add_parser(
        "doctor",
        help="Run Gaia health checks (read-only unless --fix)",
        description=(
            "Validate the local installation and report drift.\n"
            "\n"
            "Channel-aware: names the active channel (plugin, npm local, or\n"
            "both) and counts each Gaia hook across the plugin's hooks.json and\n"
            "every settings file, the user's included; the plugin with no hooks\n"
            "in the workspace settings is healthy. On the plugin channel the\n"
            "agents, skills, hooks and orchestrator default are judged in the\n"
            "plugin install, not in the workspace's .claude/.\n"
            "\n"
            "Workspace: --workspace, else GAIA_WORKSPACE_PATH, else the folder\n"
            "holding the node_modules this doctor runs from, else the workspace\n"
            "root recorded in gaia.db that contains CLAUDE_PROJECT_DIR or the\n"
            "current folder. Never a walk up to an unrecorded .claude/.\n"
            "\n"
            "Install state: --channels prints, per channel on this machine,\n"
            "what is declared, registered, installed and running, and exits\n"
            "with that verdict alone; --target VERSION adds the host commands\n"
            "that would bring each channel to VERSION, which doctor never runs.\n"
            "\n"
            "Read-only: every check inspects state and prints an inline fix\n"
            "hint. Nothing is written UNLESS --fix is passed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub.add_argument("--json", action="store_true", default=False,
                     help="Emit JSON. bool.")
    sub.add_argument("--fix", action="store_true", default=False,
                     help="MUTATES. Auto-fixes two checks: it sets the "
                          "orchestrator agent field in .claude/"
                          "settings.local.json and rebuilds the episodes_fts "
                          "index in gaia.db. Denied in the orchestrator's CLI "
                          "lane; plain `doctor` is allowed there. bool.")
    sub.add_argument("--workspace", metavar="PATH", default=None,
                     help="Check this workspace's .claude/ instead of auto-deriving. "
                          "Skips the derivation entirely.")
    sub.add_argument("--channels", action="store_true", default=False,
                     help="Only the install state: per channel (Claude Code plugin, npm local and global, "
                          "OpenCode, the PATH launcher) what is declared, registered, installed and running, "
                          "with version and origin, and every split. Exit 0 aligned, 1 residue, 2 split, "
                          "whatever the other checks say. Read-only.")
    sub.add_argument("--target", metavar="VERSION", default=None,
                     help="With the install state, the gaps between this machine and VERSION per channel and "
                          "the host command or settings edit that closes each, the marketplace source spelled "
                          "as declared. Describes; runs nothing. Exit code as --channels.")


def _cmd_channels(project_root: Path, target: "str | None", as_json: bool) -> int:
    """`gaia doctor --channels [--target V]`: the install report, the plan when a target is named, the install verdict as exit code."""
    from cli import _install_state  # noqa: PLC0415

    report = _install_report(project_root)
    target_plan = _install_state.plan(report, target) if target else None
    if as_json:
        print(json.dumps({**report, "plan": target_plan}, indent=2))
    else:
        print()
        print("\n".join(_install_state.format_report(report)))
        if target_plan:
            print("\n".join(_install_state.format_plan(target_plan)))
    return report["exit_code"]


def cmd_doctor(args) -> int:
    """Handler for `gaia doctor`."""
    workspace_override = getattr(args, "workspace", None)
    project_root = _derive_workspace(override=workspace_override)
    if getattr(args, "channels", False) or getattr(args, "target", None):
        return _cmd_channels(project_root, getattr(args, "target", None), getattr(args, "json", False))

    # Iterate the global check registry populated by @register_check.
    # Each check function is invoked with project_root if it accepts an
    # argument, or no args otherwise. The registry is sorted by `order`.
    import inspect  # noqa: PLC0415

    def _invoke(fn):
        sig = inspect.signature(fn)
        if len(sig.parameters) == 0:
            return fn()
        return fn(project_root)

    def _fn_name(fn):
        return getattr(fn, "__name__", repr(fn))

    results = []
    for _order, name, fn in _CHECKS:
        try:
            results.append(_invoke(fn))
        except Exception as exc:
            results.append(_result(name or _fn_name(fn), "error", f"Error: {exc}"))

    has_errors = any(r["severity"] == "error" for r in results)
    has_warnings = any(r["severity"] == "warning" for r in results)

    # --fix: run auto-fixers for triggered checks
    fixes = []
    if getattr(args, "fix", False):
        # ----- Identity: agent field missing in settings.local.json -----
        # Only auto-fix the "No agent field" case. The "Agent set to X" case
        # (agent present but wrong value) is intentionally not auto-fixed:
        # overwriting a user-configured agent requires explicit consent.
        identity_check = next((r for r in results if r["name"] == "Identity"), None)
        if (
            identity_check
            and identity_check["severity"] == "error"
            and "No agent field" in identity_check["detail"]
        ):
            agent_fix = _apply_agent_fix(project_root)
            fixes.append(agent_fix)
            if agent_fix["status"] == "applied":
                # Re-run check_identity to reflect post-fix state
                idx = results.index(identity_check)
                results[idx] = check_identity(project_root)

        # ----- FTS5 backfill -----
        fts5_db_check = next((r for r in results if r["name"] == "memory_fts5_db"), None)
        fts5_count_check = next((r for r in results if r["name"] == "memory_fts5_count"), None)

        db_needs_fix = fts5_db_check and fts5_db_check["severity"] == "info"
        count_needs_fix = fts5_count_check and fts5_count_check["severity"] == "warning"

        if db_needs_fix or count_needs_fix:
            fix_result = _apply_fts5_backfill(project_root)
            fixes.append(fix_result)

            if fix_result["status"] == "applied":
                # Re-run the affected checks to reflect post-fix state
                if fts5_db_check:
                    idx = results.index(fts5_db_check)
                    results[idx] = check_memory_fts5_db(project_root)
                if fts5_count_check:
                    idx = results.index(fts5_count_check)
                    results[idx] = check_memory_fts5_count(project_root)

        # Recompute summary flags once after all fixes have run.
        if fixes:
            has_errors = any(r["severity"] == "error" for r in results)
            has_warnings = any(r["severity"] == "warning" for r in results)

    if getattr(args, "json", False):
        status = "critical" if has_errors else "degraded" if has_warnings else "healthy"
        output = {
            "healthy": not has_errors and not has_warnings,
            "status": status,
            "install": next((r["install"] for r in results if "install" in r), None),
            "checks": results,
            "fixes": fixes,
        }
        print(json.dumps(output, indent=2))
    else:
        gaia_check = next((r for r in results if r["name"] == "Gaia"), None)
        version_detail = gaia_check["detail"] if gaia_check and gaia_check["severity"] == "pass" else ""
        _print_human(results, version_detail, workspace=project_root)
        if fixes:
            print("  Fixes applied:")
            for fix in fixes:
                print(f"    [{fix['status'].upper()}] {fix['name']}: {fix['detail']}")
            print()

    if has_errors:
        return 2
    if has_warnings:
        return 1
    return 0
