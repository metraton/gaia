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

Footprint: per folder; only the `~/.gaia` data home is shared (INSTALL.md, Footprint).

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
  --channel CHANNEL  npm (Claude Code), opencode, or codex (the folder's `.codex/`);
                     without it the workspace decides. An explicit npm refuses while
                     the Claude Code plugin is enabled; `--host` is the older alias.
  --skip-workspace   Bootstrap the DB only; skip workspace configuration.
                     Useful when running install just to refresh the DB
                     schema from a non-Gaia directory.
  --strict-wiring   Exit 1 when any requested host or required wiring step
                     fails or is skipped.

Every file and settings key install writes is recorded in the workspace's
manifest (`cli/_manifest.py`): `.claude/gaia-manifest.json`, or `.codex/` or
`.opencode/` without a Claude Code channel. `gaia uninstall` reverts it exactly.
A workspace wired by an install that predates the manifest is adopted on the
next install. `gaia update` is an alias of this command.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

# bin/cli/install.py -> bin/cli -> bin -> gaia/
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent

if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

# Helpers shared with `gaia update`. Module-relative import works when run
# via `python bin/gaia install` because bin/ is on sys.path.
from cli import _install_helpers  # type: ignore  # noqa: E402
from cli import _codex_install  # type: ignore  # noqa: E402
from cli import migrate  # type: ignore  # noqa: E402
from cli import _manifest  # type: ignore  # noqa: E402
from cli import _legacy_cleanup  # type: ignore  # noqa: E402
from gaia.paths import db_path as _resolved_db_path  # noqa: E402

_BOOTSTRAP_SCRIPT = migrate.ENGINE

_SEED_CONTRACT_PERMS = _PACKAGE_ROOT / "tools" / "scan" / "seed_contract_permissions.py"
_SEED_SURFACE_ROUTING = _PACKAGE_ROOT / "tools" / "scan" / "seed_surface_routing.py"

# ---------------------------------------------------------------------------
# Channel selection (the host table, HOSTS, follows the wirers below)
# ---------------------------------------------------------------------------

CHANNEL_SUMMARIES = {
    "npm": "Claude Code, wired through this package into .claude/",
    "plugin": "Claude Code plugin gaia@gaia-dev, served from this build into the workspace",
    "opencode": "OpenCode, wired through this package into opencode.json; joins either Claude Code channel",
    "codex": "Codex, wired through this package into .codex/; joins any other channel",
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
# npm global prefix (read by the install-state planner, `gaia dev` and `gaia release`)
# ---------------------------------------------------------------------------
#
# Gaia writes no `gaia` launcher: each session runs its folder's own CLI by
# the path it is given. A launcher an earlier `gaia install --path` left at
# ~/.local/bin is drift that `gaia doctor` (Stale launcher) names for removal.


def _npm_config_prefix_posix() -> "Path | None":
    """Best-effort npm global prefix: on POSIX the dir whose ``bin/`` holds the
    global ``gaia`` shim, on Windows the dir that holds it directly.

    ``npm`` is located through PATH first because on Windows it is ``npm.cmd``,
    which a bare ``npm`` argv cannot start.

    Resolution order (first hit wins): the ``NPM_CONFIG_PREFIX`` env var, then
    ``npm config get prefix`` (offline, no network -- it reads local config),
    then the ``~/.npm-global`` directory when it exists. A heuristic, since
    every reader only reports; an unresolvable prefix returns None.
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
    location cannot be resolved.
    """
    prefix = _npm_config_prefix_posix()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return prefix or (Path(appdata) / "npm" if appdata else None)
    return prefix / "bin" if prefix is not None else None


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


_RERUN_INSTALL = ("Then re-run this command. To migrate anyway and leave those copies unable to write, "
                  "re-run it with --accept-stranding. Nothing changed.")


def _stranding_refusal(workspace: Path, db_path: str, then: str = _RERUN_INSTALL) -> str | None:
    """Why the pending chain may not run: the copies on this machine it would leave unable to write *db_path*, with the steps that upgrade each and *then*, the way on; None when it strands none."""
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
    stranded = _install_state.stranded_copies(report)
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
    lines += ["", then]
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
    return HOSTS[host].wire(workspace=workspace, postinstall=postinstall, quiet=quiet, verbose=verbose,
                            strict=strict)


def _wired(result: dict, strict: bool) -> bool:
    if strict:
        return result.get("action") in ("created", "updated", "noop")
    return result.get("action") != "error"


def _wire_opencode(*, workspace: Path, quiet: bool, verbose: bool, strict: bool, **_: object) -> bool:
    opencode_res = _install_helpers.configure_opencode_plugin(workspace)
    _report_step(name="OpenCode plugin", result=opencode_res, quiet=quiet, verbose=verbose)
    return _wired(opencode_res, strict)


def _wire_codex(*, workspace: Path, quiet: bool, verbose: bool, strict: bool, **_: object) -> bool:
    codex_res = _codex_install.configure_codex(workspace)
    _report_step(name="Codex", result=codex_res, quiet=quiet, verbose=verbose)
    return _wired(codex_res, strict)


def _wire_claude_code(
    *, workspace: Path, postinstall: bool, quiet: bool, verbose: bool, strict: bool = False
) -> bool:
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


@dataclasses.dataclass(frozen=True)
class HostRow:
    """One host the package channels wire: its channel name, its wirer, and what a bare install detects it by."""

    channel: str
    wire: Callable[..., bool]
    detect: Callable[[Path], bool] | None = None


# The hosts the package channels wire; `gaia dev` imports these names. Not read from the adapter registry at
# runtime, which would load an adapter into every --help; tests/cli/test_host_multi_install.py pins the parity.
HOSTS = {
    "claude_code": HostRow("npm", _wire_claude_code),
    "opencode": HostRow("opencode", _wire_opencode, detect=lambda workspace: (workspace / "opencode.json").is_file()),
    "codex": HostRow("codex", _wire_codex, detect=lambda workspace: (workspace / ".codex").is_dir()),
}
SUPPORTED_HOSTS = tuple(HOSTS)
PACKAGE_CHANNELS = {row.channel: host for host, row in HOSTS.items()}
HOST_ALIASES = {host: channel for channel, host in PACKAGE_CHANNELS.items()}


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
        elif host == "codex":
            unsupported = _codex_install.support_finding()
            open_steps.append(
                f"Codex does not work with Gaia on this machine yet: {unsupported}." if unsupported else
                "Open Codex in this folder and trust its project and its hooks when Codex asks; "
                "Codex runs with Gaia only when opened here, not from a folder inside it.")
            unconfirmed = _codex_install.unconfirmed_notice()
            if unconfirmed:
                open_steps.append(f"Know this first: {unconfirmed}.")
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
            "this package, opencode wires OpenCode, codex writes this folder's .codex/ for Codex "
            f"{'.'.join(map(str, _codex_install.MIN_VERSION))} or later. npm refuses while the Claude Code "
            "plugin is enabled for the workspace and names how to remove it; opencode and codex join "
            "either. The Claude Code plugin itself is installed with `claude plugin "
            "install gaia@gaia-marketplace`."
        ),
    )
    selection.add_argument(
        "--host",
        choices=SUPPORTED_HOSTS,
        default=None,
        help="Alias kept for compatibility: claude_code = --channel npm, opencode = --channel opencode, "
             "codex = --channel codex",
    )
    p.add_argument(
        "--skip-workspace",
        dest="skip_workspace",
        action="store_true",
        default=False,
        help="Skip workspace configuration; only bootstrap the DB",
    )
    # Retired opt-out, accepted so existing callers keep working: install writes no launcher.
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
    host's own trace (an opencode.json, a .codex folder) adds that host.
    """
    from modules.core.plugin_setup import enabled_gaia_plugins  # type: ignore

    channels = set(recorded_channels(workspace)) or {"npm"}
    channels.update(row.channel for row in HOSTS.values() if row.detect and row.detect(workspace))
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
    strict_wiring = bool(getattr(args, "strict_wiring", False))
    workspace = _install_workspace(args)
    if not skip_workspace:
        for channel in channels:
            conflict = channel_conflict(workspace, channel)
            if conflict:
                print(f"{command}: {conflict}", file=sys.stderr)
                return 1
    if not getattr(args, "accept_stranding", False):
        stranding = _stranding_refusal(workspace, db_path)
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

    from gaia import install_folders  # noqa: PLC0415

    try:
        install_folders.record(workspace)
    except OSError as exc:
        _report_step(name="install folder", result={"action": "error", "details": str(exc)}, quiet=quiet,
                     verbose=verbose)
    baseline, baseline_source = _manifest.baseline_for(workspace)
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
    if not wired:
        # postinstall stays fail-soft: a non-zero exit aborts the consumer's package install.
        return 0 if plugin_only or postinstall else 1

    from gaia.install_provenance import retire_package_record

    try:
        retired = retire_package_record(workspace)
    except OSError as exc:
        _report_step(name="dev-install record", result={"action": "error", "details": str(exc)}, quiet=quiet, verbose=verbose)
    else:
        if retired is not None:
            _report_step(name="dev-install record", result={"action": "updated", "details": f"retired {retired}"},
                         quiet=quiet, verbose=verbose)

    manifest = _manifest.record(
        workspace,
        baseline,
        channel=_install_helpers.resolve_hook_channel(
            workspace, npm_copy="npm" in {*recorded_channels(workspace), *wired}
        ) or _manifest.OPENCODE_CHANNEL,
        version=_install_helpers._read_plugin_version(_PACKAGE_ROOT) or "unknown",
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
