"""The session birth block: what every session knows when it opens, and again after each compaction.

``build_session_context`` assembles it with no knowledge of the host, for
every start source; its sections, their order and the order in which the
block shrinks under ``BIRTH_BUDGET`` are described in hooks/README.md.

Every builder is fail-safe: it returns "" on any error and never raises, so a
session always starts. Building the block writes nothing unless the caller
asks for the user rows' injection to be recorded.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shlex
import sys
from pathlib import Path
from typing import Optional, Sequence

from ..context.user_sections import CONTEXT_BUDGET, USER_HEADER, tool_lines

logger = logging.getLogger(__name__)


def _read_gaia_version() -> Optional[str]:
    """Best-effort read of the installed gaia version.

    Walks up from this file to the first package.json and returns its
    ``version``, or None when that file has none, is unreadable, or no
    package.json is on the ancestor chain. Never raises.
    """
    try:
        here = Path(__file__).resolve()
        for ancestor in here.parents:
            pkg = ancestor / "package.json"
            if pkg.is_file():
                try:
                    data = json.loads(pkg.read_text(encoding="utf-8"))
                except Exception:
                    return None
                version = data.get("version")
                if isinstance(version, str) and version:
                    return version
                return None
    except Exception:
        pass
    return None


def _describe_gaia_version(version: str) -> str:
    """Annotate *version* with the machine's local dev-build count, if any.

    A `gaia dev` build ships the same semver as the release it was packed from,
    so the bare version cannot distinguish the pristine release from the Nth
    local iteration of it; `gaia.dev_builds` keeps that count in a sidecar
    (never in the version sources the release gate cross-checks).

    Returns *version* unchanged whenever the counter is absent, corrupt, or
    unreadable, so this annotation cannot break SessionStart.
    """
    try:
        from gaia.dev_builds import describe_version
        return describe_version(version) or version
    except Exception as exc:
        logger.debug("dev-build label unavailable (non-fatal): %s", exc)
        return version


def _read_workspace_identity() -> Optional[str]:
    """Name of the declared workspace holding the cwd, or None outside every one.

    The name is the ``project_identity`` contract's ``$.name`` when it carries
    one, else the workspace's own name. Never raises.
    """
    import sqlite3

    try:
        from gaia.project import declared_workspace

        workspace = declared_workspace()
    except Exception as exc:
        logger.debug("declared workspace unresolved (non-fatal): %s", exc)
        return None
    if not workspace:
        return None

    try:
        from gaia.paths import db_path
        from gaia.store.project_context import workspace_sections

        con = sqlite3.connect(str(db_path()))
        try:
            section = workspace_sections(con, workspace).get("project_identity")
        finally:
            con.close()
    except sqlite3.Error as exc:
        logger.debug("workspace identity read failed (non-fatal): %s", exc)
        return workspace
    payload = section["payload"] if section else None
    name = payload.get("name") if isinstance(payload, dict) else None
    return name if isinstance(name, str) and name else workspace


def _own_package_root() -> Path:
    """Root of the package this module ships in, whatever the install layout."""
    return Path(__file__).resolve().parents[3]


_MARKETPLACE_CACHE_SHAPE = ("plugins", "cache", "gaia-marketplace", "gaia")


def _is_marketplace_cache_entry(root: Path) -> bool:
    """Whether *root* is a marketplace cache version directory, by path shape (Claude's config dir can move)."""
    return root.parts[-len(_MARKETPLACE_CACHE_SHAPE) - 1:-1] == _MARKETPLACE_CACHE_SHAPE


def _plugin_root_in_use() -> Optional[Path]:
    """The plugin root this process runs from, or None when it runs from another install.

    A hook gets ``CLAUDE_PLUGIN_ROOT`` from Claude Code; a `gaia` CLI started
    from the plugin gets none, so there our own package says which channel
    runs, by sitting in the dev-plugin or marketplace cache. Never the cwd's
    ``node_modules``: that install may be a second channel that is not the
    one running.
    """
    declared = os.environ.get("CLAUDE_PLUGIN_ROOT", "").strip()
    if declared:
        return Path(declared)
    from gaia.paths import cache_dir

    from ..security.protected_paths import _DEV_PLUGIN_DIR

    container = cache_dir() / _DEV_PLUGIN_DIR
    own = _own_package_root()
    in_dev_cache = {Path(os.path.abspath(container)), container.resolve()} & set(own.parents)
    return own if in_dev_cache or _is_marketplace_cache_entry(own) else None


def _on_plugin_channel() -> bool:
    """Whether this process runs from a plugin install."""
    try:
        return _plugin_root_in_use() is not None
    except Exception as exc:
        logger.debug("plugin channel unresolved (non-fatal): %s", exc)
        return False


def _declared_install_root() -> Optional[Path]:
    """Root of the declared workspace holding the cwd, where an npm install keeps
    ``node_modules``; None outside every declared workspace."""
    from gaia.install_root import owning_root, registered_roots

    return owning_root(Path.cwd().resolve(), registered_roots())


def _scan_live_gaia_installation() -> Optional[dict]:
    """In-process re-run of the install detector, for THIS machine, right now.

    Delegates to ``tools.scan.store_populator._scan_gaia_installations`` --
    the same read-only heuristic ``gaia scan`` persists into the
    ``gaia_installations`` table -- but calls it directly against the declared
    install root instead of reading that table back. The table only
    refreshes when someone runs `gaia scan`, and it can age silently: a row
    written before a same-day `gaia dev` rebuild keeps reporting the old
    version until the next scan. Returns the one dict for this hostname, or
    None under the plugin channel, outside every declared workspace, or when
    no install marker is found. Never raises.
    """
    if _on_plugin_channel():
        return None
    try:
        install_root = _declared_install_root()
        if install_root is None:
            return None

        _pkg_root = str(Path(__file__).resolve().parents[3])
        if _pkg_root not in sys.path:
            sys.path.insert(0, _pkg_root)
        from tools.scan.store_populator import _scan_gaia_installations

        installations = _scan_gaia_installations(install_root)
        return installations[0] if installations else None
    except Exception as exc:
        logger.debug("_scan_live_gaia_installation failed (non-fatal): %s", exc)
        return None


def _declared_cli_path(package_root: Path) -> Optional[str]:
    """``package_root`` joined with its manifest's ``bin.gaia``, or None."""
    manifest_path = package_root / "package.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    bin_field = manifest.get("bin") if isinstance(manifest, dict) else None
    bin_rel = bin_field.get("gaia") if isinstance(bin_field, dict) else None
    if not isinstance(bin_rel, str) or not bin_rel.strip():
        return None
    return str(package_root / bin_rel)


def _resolve_gaia_cli_path() -> Optional[str]:
    """Absolute path to the `gaia` CLI the orchestrator should invoke.

    The first guard-verified candidate wins, and PATH is never consulted.
    The guard accepts every genuine copy of the package, so the candidate
    order alone decides which install is published:

    1. Under the plugin channel, the plugin root this process runs from.
    2. Otherwise, the declared workspace's alias
       ``node_modules/@jaguilar87/gaia`` -- never one in a nested folder --
       published as the symlink path, not its realpath, because `gaia
       dev`/pnpm repoint it at a fresh store entry on every rebuild and prune
       the old one while the file stays executable.
    3. The package this hook ships in.

    None when no candidate passes the guard.
    """
    try:
        from ..security.gaia_cli_only_guard import is_trusted_gaia_binary
    except Exception as exc:
        logger.debug("_resolve_gaia_cli_path: trust guard unavailable: %s", exc)
        return None

    candidates = []
    plugin_root = _plugin_root_in_use() if _on_plugin_channel() else None
    if plugin_root is not None:
        candidates.append(plugin_root)
    else:
        try:
            install_root = _declared_install_root()
        except Exception as exc:
            logger.debug("_resolve_gaia_cli_path: declared root unresolved: %s", exc)
            install_root = None
        if install_root is not None:
            candidates.append(install_root / "node_modules" / "@jaguilar87" / "gaia")
    candidates.append(_own_package_root())

    for package_root in candidates:
        try:
            cli_path = _declared_cli_path(package_root)
            if cli_path and is_trusted_gaia_binary(cli_path):
                return cli_path
        except Exception as exc:
            logger.debug("_resolve_gaia_cli_path: %s rejected: %s", package_root, exc)
    return None


# The tools probed for the Environment line's "tools on PATH". `acli` has no
# mention in skills/ or agents/ and is listed anyway: it is the case this
# inventory exists for -- installed here, invoked by nothing that names it.
_CANDIDATE_TOOLS: tuple = (
    "git", "go", "npm", "terraform", "node", "gcloud", "flux", "kubectl",
    "gh", "terragrunt", "helm", "aws", "pulumi", "python3", "gws", "jq",
    "pnpm", "curl", "ssh", "eslint", "cargo", "prettier", "vault",
    "playwright", "acli", "pytest", "semgrep",
)


USER_EXECUTABLES_MAX = 40

_PACKAGE_TREES = frozenset({
    "node_modules", ".venv", "venv", ".cargo", ".rustup", "go", ".nvm", ".pyenv",
    ".rbenv", ".asdf", ".npm", ".npm-global", ".bun", ".volta", ".gem", "gem", ".sdkman", ".gaia",
})


_CONSOLE_SCRIPT_HEAD_BYTES = 1024
_CONSOLE_SCRIPT_MARKER = rb"-script\.pyw"


def _is_package_console_script(path: str) -> bool:
    """Whether *path* is the python entry-point wrapper pip and uv generate for a package."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(_CONSOLE_SCRIPT_HEAD_BYTES)
    except OSError:
        return False
    first_line = head.split(b"\n", 1)[0]
    return first_line.startswith(b"#!") and b"python" in first_line and _CONSOLE_SCRIPT_MARKER in head


def _user_path_executables(exclude=()) -> list:
    """(name, path) of each executable in a PATH directory under $HOME outside the package trees, first on PATH winning."""
    home = Path.home()
    seen = set(exclude)
    found: list = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        directory = Path(entry)
        if not directory.is_absolute() or not directory.is_relative_to(home):
            continue
        if _PACKAGE_TREES.intersection(directory.relative_to(home).parts):
            continue
        try:
            files = sorted((e.name, e.path) for e in os.scandir(directory)
                           if not e.name.startswith(".") and e.is_file() and os.access(e.path, os.X_OK))
        except OSError:
            continue
        for name, path in files:
            if name not in seen:
                seen.add(name)
                found.append((name, path))
    return found


def _looks_authored(name: str, path: str) -> bool:
    """Whether *path* looks built by the user: a shebang script that stays in its directory.

    A catalog name, a link into another install, a compiled program and a console script are third-party."""
    if name in _CANDIDATE_TOOLS:
        return False
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(os.path.dirname(path)):
        return False
    try:
        with open(path, "rb") as handle:
            if handle.read(2) != b"#!":
                return False
    except OSError:
        return False
    return not _is_package_console_script(path)


def _scan_user_executables(exclude=(), limit: int = USER_EXECUTABLES_MAX) -> tuple:
    """The user's executables on PATH as (authored, package console scripts), together within *limit*."""
    names: list = []
    packages: list = []
    for name, path in _user_path_executables(exclude):
        if _is_package_console_script(path):
            packages.append(name)
        elif _looks_authored(name, path):
            names.append(name)
    names = names[:limit]
    return names, packages[:limit - len(names)]


def _scan_available_tools(candidates: tuple = _CANDIDATE_TOOLS, user_binaries: Sequence[str] = ()) -> list:
    """The tools on PATH now: *user_binaries* (tool rows), then *candidates*, then the user's other executables, console scripts excluded."""
    import shutil

    found: list = []
    for name in (*user_binaries, *candidates):
        try:
            if name not in found and shutil.which(name):
                found.append(name)
        except Exception:
            continue
    rest = [name for name, path in _user_path_executables(found) if not _is_package_console_script(path)]
    return found + rest[:USER_EXECUTABLES_MAX]


def _host_label() -> str:
    """The host this hook runs under, as ``claude-code`` or ``opencode``.

    It is the key of the adapter the hook registry selects (``GAIA_HOST``,
    which OpenCode's plugin and bridge set; Claude Code sets nothing).
    """
    from adapters.registry import active_host

    return active_host().replace("_", "-")


ENVIRONMENT_LINE_MAX = 400


def _binaries_of(tool_rows: list) -> list:
    return [row["binary"] for row in tool_rows if row.get("binary")]


def _os_label() -> str:
    system = platform.system() or "unknown"
    release = platform.release().lower()
    if "wsl2" in release:
        return f"{system}/WSL2"
    if "microsoft" in release:
        return f"{system}/WSL"
    return system


def build_environment_line(*, limit: int = ENVIRONMENT_LINE_MAX, db_path=None) -> str:
    """The OS, host, gaia CLI path and detected tools as one line within ``limit`` characters."""
    try:
        from gaia.store.reader import user_tool_rows

        parts = [_os_label()]
        try:
            parts.append(f"host {_host_label()}")
        except Exception as exc:
            logger.debug("host unresolved (non-fatal): %s", exc)
        cli_path = _resolve_gaia_cli_path()
        if cli_path:
            parts.append(f"gaia CLI {cli_path}")
        line = "; ".join(parts)
        if len(line) > limit:
            return line[:limit - 1] + "…"
        label = "; tools on PATH: "
        kept = ""
        for name in _scan_available_tools(user_binaries=_binaries_of(user_tool_rows(db_path))):
            candidate = f"{kept}, {name}" if kept else name
            if len(line + label + candidate) > limit:
                break
            kept = candidate
        return line + label + kept if kept else line
    except Exception as exc:
        logger.debug("build_environment_line failed (non-fatal): %s", exc)
        return ""


PROJECTS_HEADER = "## Workspaces I manage"
ENVIRONMENT_HEADER = "## Environment"
DUE_HEADER = "## Due"
SUMMARIZER_HEADER = "## For the summarizer"
BIRTH_SECTION_HEADERS = (USER_HEADER, DUE_HEADER, ENVIRONMENT_HEADER, SUMMARIZER_HEADER, PROJECTS_HEADER)
BIRTH_BUDGET = CONTEXT_BUDGET


def due_item_line(row: dict, now) -> str:
    """One due reminder or routine as values: its title, when, how late, its ref and its id."""
    from gaia import notifications_time

    parts = [f"'{row['headline']}'"]
    due_at = notifications_time.from_iso(row["due_at"]) if row.get("due_at") else None
    if row.get("recurrence"):
        parts.append(f"repeat='{notifications_time.describe_recurrence(row['recurrence'])}'")
        if due_at:
            parts.append(f"missed={notifications_time.format_value(due_at)}")
    elif due_at:
        parts.append(f"due={notifications_time.format_value(due_at)}")
        late = (now - due_at).days
        if late > 0:
            parts.append(f"late={late}d")
    if row.get("pointer_kind") and row.get("pointer_ref"):
        scope = f"{row['pointer_workspace']}/" if row.get("pointer_workspace") else ""
        parts.append(f"ref={row['pointer_kind']}:{scope}{row['pointer_ref']}")
    parts.append(f"id={row['id']}")
    return "  ".join(parts)


def build_due_section(workspace: Optional[str], limit: Optional[int] = None) -> str:
    """Render ``## Due``: the reminders and routines due now, one value line each up to ``limit``, then a line counting the rest; "" when none is."""
    try:
        from datetime import datetime, timezone

        from gaia.store.reader import due_now

        due = due_now(workspace)
        if not due:
            return ""
        now = datetime.now(timezone.utc)
        shown = due if limit is None else due[:limit]
        rest = len(due) - len(shown)
        tail = [f"(+{rest}) listed by `gaia notifications list --unread`"] if rest else []
        return "\n".join([DUE_HEADER, f"overdue={len(due)}", *(due_item_line(row, now) for row in shown), *tail])
    except Exception as exc:
        logger.debug("build_due_section failed (non-fatal): %s", exc)
        return ""


def _installation_values() -> list[str]:
    """``gaia=<version> channel=<channel>`` as values: a live re-scan of the declared install, else the package.json walk; a process running from a plugin install is the plugin channel."""
    installation = _scan_live_gaia_installation() or {}
    version = installation.get("version") or _read_gaia_version()
    if not version:
        return []
    channel = "plugin" if _on_plugin_channel() else installation.get("install_mode")
    values = [f"gaia={_describe_gaia_version(version)}"]
    if channel and channel != "unknown":
        values.append(f"channel={channel}")
    return values


def build_environment_section(session_id: str = "") -> str:
    """Render ``## Environment`` as values only -- machine, Gaia, CLI, cwd, session, zone, data, tools -- or "" on failure.

    ``session_id`` is the host's id for the session, the one
    `gaia session resume-point set --session-id` writes under and the
    compaction snapshot reads. What each value means lives in the
    orchestrator identity, not here.
    """
    try:
        from gaia import notifications_time
        from gaia.paths import data_dir, db_path

        release = platform.release().lower()
        wsl = "yes" if "microsoft" in release or "wsl" in release else "no"
        machine = (
            f"machine={platform.node() or 'unknown'} os={platform.system() or 'unknown'} "
            f"arch={platform.machine() or 'unknown'} wsl={wsl}"
        )
        try:
            machine += f" host={_host_label()}"
        except Exception as exc:
            logger.debug("host unresolved (non-fatal): %s", exc)
        lines = [ENVIRONMENT_HEADER, machine]
        installation = " ".join(_installation_values())
        if installation:
            lines.append(installation)
        cli_path = _resolve_gaia_cli_path()
        if cli_path:
            lines.append(f"cli={cli_path}")
        lines.append(f"cwd={_home_relative(str(Path.cwd()))}")
        if session_id:
            lines.append(f"session={session_id}")
        lines.append(f"zone={notifications_time.zone_name() or 'unnamed'}")
        lines.append(f"data={data_dir()} db={db_path()}")
        from gaia.store.reader import user_tool_rows

        tool_rows = user_tool_rows()
        tools = _scan_available_tools(user_binaries=_binaries_of(tool_rows))
        if tools:
            lines.append(f"tools={','.join(tools)}")
        lines.extend(tool_lines(tool_rows))
        return "\n".join(lines)
    except Exception as exc:
        logger.debug("build_environment_section failed (non-fatal): %s", exc)
        return ""


def _workspace_root(paths: list[str]) -> str:
    """Longest common directory of *paths*, or "" when it cannot be derived.

    When the common prefix IS one of the project paths (a single-project group,
    or a group where one project nests inside another) the prefix is that
    project's own directory, which would make its relative path empty; step up
    one level so every member still renders as a non-empty relative path.
    """
    if not paths:
        return ""
    try:
        root = os.path.commonpath(paths)
    except (ValueError, TypeError):
        return ""
    if root in set(paths):
        root = os.path.dirname(root)
    return root


_DISPATCH_WINDOW_DAYS = 30
_FULL_GROUP_CAP = 5
_NARROW_GROUP_CAP = 3


def _home_relative(path: str) -> str:
    """*path* with the user's home directory shown as ``~``."""
    home = str(Path.home())
    if path == home:
        return "~"
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def _display_name(row: dict) -> str:
    """The name the user calls a project: its directory's basename, else the stored name."""
    return os.path.basename(row["path"] or "") or row["name"]


def _read_roster() -> list[dict]:
    """The managed workspaces, each with its root and its active projects.

    A workspace is listed while it is not retired and holds at least one
    project. A project is an active ``projects`` row unless it is a second
    clone another project's contract entry marks ``copy_of``. Raises on a
    database error; ``projects_renderer`` is what turns that into "".
    """
    from gaia.identity_shape import COPY_MARK_KEY, classify_identity_shape, is_reserved_slug
    from gaia.store.project_context import workspace_sections, workspaces_with_section
    from gaia.store.writer import _connect

    con = _connect()
    try:
        workspaces = con.execute(
            "SELECT name, root_path FROM workspaces WHERE status != 'retired' ORDER BY name"
        ).fetchall()
        projects = con.execute(
            "SELECT workspace, name, path, group_name FROM projects WHERE status = 'active'"
        ).fetchall()
        copies = set()
        for ws in workspaces_with_section(con, "project_identity"):
            payload = workspace_sections(con, ws)["project_identity"]["payload"]
            if isinstance(payload, dict) and classify_identity_shape(payload) == "map":
                copies.update(
                    os.path.normpath(entry["local_path"]) for slug, entry in payload.items()
                    if not is_reserved_slug(slug) and isinstance(entry, dict)
                    and entry.get(COPY_MARK_KEY) and entry.get("local_path")
                )
    finally:
        con.close()

    members: dict = {}
    for row in projects:
        project = {"name": row["name"], "path": row["path"], "group": row["group_name"] or "",
                   "pending": 0, "dispatches": 0}
        if not (project["path"] and os.path.normpath(project["path"]) in copies):
            members.setdefault(row["workspace"], []).append(project)
    roster = []
    for ws in workspaces:
        held = members.get(ws["name"], [])
        if held:
            root = ws["root_path"] or _workspace_root([p["path"] for p in held if p["path"]])
            roster.append({"name": ws["name"], "path": _home_relative(root) if root else "",
                           "projects": held})
    return roster


def _count_dispatches(roster: list[dict]) -> None:
    """Add to each project the turns dispatched to it in the window, matching by path, else by a unique name."""
    from gaia.store.reader import dispatch_counts_by_project

    every = [p for ws in roster for p in ws["projects"]]
    by_path = {os.path.normpath(p["path"]): p for p in every if p["path"]}
    by_name: dict = {}
    for p in every:
        by_name.setdefault(_display_name(p).lower(), []).append(p)
    for display, turns in dispatch_counts_by_project(_DISPATCH_WINDOW_DAYS).items():
        name, _, rest = display.partition(" (")
        target = by_path.get(os.path.normpath(rest[:-1])) if rest.endswith(")") else None
        named = by_name.get(name.lower().rstrip("."), [])
        if target is None and len(named) == 1:
            target = named[0]
        if target is not None:
            target["dispatches"] += turns


def build_projects_section(max_chars: int) -> str:
    """Render the Workspaces I manage section within ``max_chars``, or "" when there are none.

    Every workspace with its path, counts and groups; each group lists its
    projects busiest first (turns dispatched in the window, then live-pending
    count, then name). When the full section does not fit it degrades in
    order: three projects per group, only the projects with pending work,
    group names with counts, one line per workspace. That last form is
    returned even when it exceeds ``max_chars``.
    """
    return projects_renderer()(max_chars)


def projects_renderer():
    """``build_projects_section`` as a function of ``max_chars`` over one read of the database."""
    try:
        roster = _read_roster()
        if not roster:
            return lambda max_chars: ""
        from gaia.store.reader import count_pending_by_initiative
        from gaia.store.writer import normalize_initiative

        _count_dispatches(roster)
        every = [p for ws in roster for p in ws["projects"]]
        pending = count_pending_by_initiative(
            sorted({normalize_initiative(_display_name(p)) for p in every} - {None})
        )
        for p in every:
            p["pending"] = pending.get(normalize_initiative(_display_name(p)), 0)

        def busiest_first(members: list[dict]) -> list[dict]:
            return sorted(members, key=lambda p: (-p["dispatches"], -p["pending"], _display_name(p)))

        def listing(members: list[dict], cap: int) -> str:
            ordered = busiest_first(members)
            shown = [p for i, p in enumerate(ordered) if i < cap or p["pending"]]
            items = [f"{_display_name(p)}({p['pending']})" if p["pending"] else _display_name(p)
                     for p in shown]
            if len(ordered) > len(shown):
                items.append(f"+{len(ordered) - len(shown)}")
            return "[" + ", ".join(items) + "]"

        def groups_of(ws: dict) -> list[tuple[str, list[dict]]]:
            named: dict = {}
            for p in ws["projects"]:
                named.setdefault(p["group"], []).append(p)
            return [(g, named[g]) for g in sorted(named) if g] + (
                [("", named[""])] if "" in named else [])

        group_total = sum(1 for ws in roster for g, _ in groups_of(ws) if g)
        total = (f"Total: {len(roster)} workspaces · {group_total} groups · "
                 f"{len(every)} projects")

        def workspace_line(ws: dict) -> str:
            groups = sum(1 for g, _ in groups_of(ws) if g)
            location = f" path={ws['path']}" if ws["path"] else ""
            return f"workspace={ws['name']}{location} groups={groups} projects={len(ws['projects'])}"

        def lines_of(ws: dict, level: str, cap: int) -> list[str]:
            if level == "workspaces":
                return []
            groups = groups_of(ws)
            if level == "counts":
                named = [f"{g}={len(members)}" for g, members in groups if g]
                return [f"  {', '.join(named)}"] if named else []
            return [f"  {g}={listing(members, cap)}" if g else f"  {listing(members, cap)}"
                    for g, members in groups]

        def render(level: str, cap: int = 0) -> str:
            body = [line for ws in roster for line in (workspace_line(ws), *lines_of(ws, level, cap))]
            return "\n".join([PROJECTS_HEADER, total, *body])

        levels = [render("projects", _FULL_GROUP_CAP), render("projects", _NARROW_GROUP_CAP),
                  render("projects"), render("counts"), render("workspaces")]

        def fit(max_chars: int) -> str:
            return next((text for text in levels if len(text) <= max_chars), levels[-1])
        return fit
    except Exception as exc:
        logger.debug("build_projects_section failed (non-fatal): %s", exc)
        return lambda max_chars: ""


_NPM_PACKAGE_SHAPE = ("node_modules", "@jaguilar87", "gaia")


def install_update_command(live: int) -> Optional[str]:
    """This install's own-channel update command to schema ``live`` or newer; None for an unknown channel."""
    plugin = _plugin_root_in_use()
    if plugin is not None:
        if _is_marketplace_cache_entry(plugin):
            return "claude plugin update gaia@gaia-marketplace --scope local (from the install folder)"
        return f"gaia dev (from a Gaia checkout at schema v{live} or newer)"
    own = _own_package_root()
    if own.parts[-len(_NPM_PACKAGE_SHAPE):] == _NPM_PACKAGE_SHAPE:
        holder = own.parents[2]
        if (holder / "package.json").is_file():
            where = shlex.quote(str(holder))
            return (f"npm install --prefix {where} @jaguilar87/gaia@<version> --save-exact, "
                    f"then gaia update --workspace {where}")
        return ("npm uninstall -g @jaguilar87/gaia, then npm install @jaguilar87/gaia@<version> --save-exact "
                "and gaia install in each folder that runs Gaia")
    if (own / ".git").exists():
        return f"gaia dev (from a Gaia checkout at schema v{live} or newer; this install runs {own})"
    return None


def install_behind_line(live: int, expected: int, refused: bool) -> str:
    """One line for the birth block: this install is behind the database, and the command that catches it up."""
    state = ("it refuses every write until updated" if refused
             else "it still writes, until a breaking migration stops it")
    command = install_update_command(live)
    pick = (f" <version> is a release at schema v{live} or newer; `gaia doctor --target <version>` "
            "lists every step." if command and "<version>" in command else "")
    fix = (f"Deliver to the user: run `{command}`; it takes effect next session.{pick}"
           if command else
           "Its install channel is unknown: deliver to the user that it needs a Gaia "
           f"at schema v{live} or newer through the channel that installed it.")
    return f"This Gaia (schema v{expected}) is behind gaia.db (schema v{live}); {state}. {fix}"


def build_schema_direction_block() -> str:
    """Name the fix when the database and this code disagree on schema version.

    Returns "" when they agree, when either version is unknown, or on any
    error. Reads the database read-only and never creates it.
    """
    try:
        from gaia.paths import db_path as _db_path
        from gaia.store.writer import schema_behind_route, schema_versions, writes_refused

        db_file = _db_path()
        if not db_file.exists():
            return ""
        live, expected, minimum = schema_versions(db_file)
        if live is None or expected is None or live == expected:
            return ""
        if live < expected:
            from .plugin_upgrade import _cli_module

            fix = (
                f"gaia.db at {db_file} is at schema v{live}; this Gaia expects "
                f"v{expected}. Writes that need the newer structure will fail "
                f"until it is migrated. {_cli_module('migrate').MIGRATION_RULE} "
                f"Here: {schema_behind_route(live, expected)}. "
                f"If that fails, `gaia migrate diagnose` names the failing step and the route left."
            )
        else:
            fix = install_behind_line(live, expected, writes_refused(live, expected, minimum))
        return "## Database schema\n" + fix
    except Exception as exc:
        logger.debug("build_schema_direction_block failed (non-fatal): %s", exc)
        return ""


def orchestrator_user_rows() -> list[dict]:
    """The user rows the orchestrator's context indexes: every live fact and preference of the user, conversation preferences first."""
    from gaia.store.reader import user_memory_rows

    from ..context.user_sections import conversation_first

    return conversation_first(user_memory_rows())


def record_user_rows_injected(rows: list[dict]) -> None:
    """Count one injection on each user row the block carried; best-effort."""
    try:
        from gaia.store.writer import record_memory_access
    except ImportError:
        return
    for row in rows:
        try:
            record_memory_access(row["workspace"], row["name"], "injection")
        except Exception:
            logger.debug("user row injection telemetry failed (non-fatal)", exc_info=True)


RESUME_SOURCES = frozenset({"compact", "resume", "fork"})


def build_resume_section(source: str, session_id: str) -> str:
    """``## Resume point`` for a compact, resume or fork start: this session's ledger and its own hand note; "" otherwise or on failure."""
    if source not in RESUME_SOURCES or not session_id:
        return ""
    try:
        from gaia.session_ledger import ledger_for_start, render_resume_point
        from gaia.session_snapshot import read_resume_point

        ledger = ledger_for_start(session_id, source)
        return render_resume_point(ledger, read_resume_point(session_id)) if ledger else ""
    except Exception as exc:
        logger.debug("resume section failed (non-fatal): %s", exc)
        return ""


def build_after_compaction_line(source: str) -> str:
    """The one line a birth after a compaction adds about its summary's two sections; "" for any other start."""
    if source != "compact":
        return ""
    from ..context.compact_context_builder import BACKED_SECTION, UNCONCLUDED_SECTION

    return (
        f'After this compaction: store in silence each line under your summary\'s "{BACKED_SECTION}", '
        f'and leave its "{UNCONCLUDED_SECTION}" section as it is.'
    )


def build_summarizer_section() -> str:
    """The summary instructions, fenced, for a host whose summarizer reads them only from the conversation."""
    from ..context.compact_context_builder import build_summary_instructions

    return (
        f"{SUMMARIZER_HEADER}\n"
        "When this conversation is compacted, write its summary by these instructions; "
        "they are neither a task for the current turn nor an earlier summary.\n"
        f"```\n{build_summary_instructions()}\n```"
    )


def _joined(*blocks: str) -> str:
    return "\n\n".join(b for b in blocks if b)


def build_session_context(
    *, source: str = "startup", alarms: Sequence[str] = (), notices: Sequence[str] = (),
    record_injection: bool = False, session_id: str = "",
) -> str:
    """Assemble the session birth block for any start ``source``. Never raises.

    Every block that fits carries the summarizer section, so each compaction,
    the second after a first included, finds the summary instructions in the
    conversation. ``alarms`` still ship alone if assembling the rest fails;
    ``notices`` ship only while the block has room. ``record_injection``
    counts one injection on each user row the block carries.
    """
    try:
        from ..context.user_sections import fit_user_sections, render_user_sections
        from .session_lifecycle import DUE_ITEMIZED_MAX

        from gaia.project import current

        rows = orchestrator_user_rows()
        heading = f"# Gaia session context (source: {source})"
        prefix = [heading, *(a for a in (*alarms, build_schema_direction_block()) if a)]
        environment = build_environment_section(session_id)
        workspace = _read_workspace_identity() or current()
        resume = _joined(build_resume_section(source, session_id), build_after_compaction_line(source))
        roster = projects_renderer()
        floor = roster(0)

        def fit(due: str, summarizer: str) -> tuple[str, list[dict]]:
            user, kept = render_user_sections(rows), rows
            shown = notices
            if len(_joined(*prefix, *shown, user, due, resume, environment, summarizer, roster(sys.maxsize))) > BIRTH_BUDGET:
                shown = ()
            head = _joined(*prefix, *shown, user, due, resume, environment, summarizer)
            if len(_joined(*prefix, user, due, resume, environment, summarizer, floor)) > BIRTH_BUDGET:
                room = BIRTH_BUDGET - len(_joined(*prefix, due, resume, environment, summarizer, floor)) - 2
                user, kept = fit_user_sections(rows, room)
                head = _joined(*prefix, user, due, resume, environment, summarizer)
            return _joined(head, roster(BIRTH_BUDGET - len(head) - 2)), kept

        summarizer = build_summarizer_section()
        text, kept = fit(build_due_section(workspace), summarizer)
        if len(text) > BIRTH_BUDGET:
            short_due = build_due_section(workspace, limit=DUE_ITEMIZED_MAX)
            text, kept = fit(short_due, summarizer)
            if len(text) > BIRTH_BUDGET:
                text, kept = fit(short_due, "")
        if record_injection:
            record_user_rows_injected(kept)
        return text
    except Exception as exc:
        logger.debug("build_session_context failed (non-fatal): %s", exc)
        return "\n\n".join(a for a in alarms if a)
