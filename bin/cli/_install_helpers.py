"""
_install_helpers.py -- shared helpers for `gaia install` and `gaia update`.

This module centralises the workspace-level configuration logic that both
`install.py` (first-time bootstrap) and `update.py` (post-upgrade sync) need
to invoke. Every helper is idempotent: re-running over a populated workspace
must not corrupt or duplicate data.

Public helpers exposed to install/update:

  - merge_local_permissions   Union gaia permissions into `settings.local.json`.
  - merge_local_hooks         Register Gaia's hooks in `settings.local.json` for the
                              workspace's channel (none under the plugin).
  - merge_worktree_settings   Force `worktree.bgIsolation: "none"` into `settings.local.json`,
                              but only for a workspace that is not inside a git working tree.
  - manage_symlinks           Create or repair `.claude/{agents,hooks,...}` symlinks.
  - register_plugin           Write `.claude/plugin-registry.json` with the version.

Each helper returns a result dict with the shape:

    {"action": "created" | "updated" | "noop" | "skipped" | "error",
     "path":   "<absolute path of the artifact touched>",
     "details": "<human-readable one-liner>"}

Callers report these dicts to the user. ``dry_run=True`` is honoured by
every helper -- no filesystem mutation occurs and the returned ``action``
reflects what *would* have happened.

Naming convention: this module is private (leading underscore) because the
helper API is stable for the install/update CLI commands but not part of
the public Gaia plugin contract.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Any

# plugin_setup.py owns the permission merge and the single hook writer; they are orchestrated
# here to return the {action, path, details} contract, so install/update and session setup cannot diverge.

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent  # bin/cli -> bin -> pkg/
_HOOKS_ROOT = _PACKAGE_ROOT / "hooks"

# plugin_setup's package __init__ imports the top-level `adapters` package,
# which resolves only with hooks/ itself on sys.path -- hence the runtime form
# `modules.core.plugin_setup`, not `hooks.modules.core...`.
if str(_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(_HOOKS_ROOT))

try:
    from modules.core.plugin_setup import (  # type: ignore  # noqa: E402
        merge_gaia_permissions,
        resolve_hook_channel,
        sync_workspace_hooks,
    )
except Exception:  # noqa: BLE001
    merge_gaia_permissions = None  # type: ignore[assignment]
    resolve_hook_channel = None  # type: ignore[assignment]
    sync_workspace_hooks = None  # type: ignore[assignment]


# The permission mode Gaia pins in every workspace it installs into. It is
# written explicitly rather than inherited because the host has changed its own
# default under already-installed workspaces: "auto" mode instructs agents to
# prefer shell writers over Read/Edit/Write, the one channel where the
# protected-path guard is handed a command string instead of the target path.
_DEFAULT_PERMISSION_MODE = "acceptEdits"

try:
    from modules.core.plugin_setup import AUTO_COMPACT as _AUTO_COMPACT  # type: ignore  # noqa: E402
    from modules.core.plugin_setup import HIDDEN_ATTRIBUTION as _HIDDEN_ATTRIBUTION  # type: ignore  # noqa: E402
except Exception:  # noqa: BLE001
    _AUTO_COMPACT = {"autoCompactEnabled": True}
    _HIDDEN_ATTRIBUTION = {"commit": "", "pr": "", "sessionUrl": False}


def _result(action: str, path: Path | str, details: str) -> dict[str, Any]:
    """Build the canonical helper return dict."""
    return {"action": action, "path": str(path), "details": details}


def _read_json(path: Path) -> dict | None:
    """Read JSON, returning None on any error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_json(path: Path, data: dict) -> None:
    """Write JSON with indent=2 + trailing newline (matches gaia conventions)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def configure_opencode_plugin(
    workspace: Path,
    plugin_root: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Register Gaia's packaged OpenCode plugin without touching ``.claude/``, never from a plugin-cache copy."""
    from cli._install_state import cache_entry  # noqa: PLC0415

    pkg_root = plugin_root or _PACKAGE_ROOT
    config_root = stable_package_root(workspace, pkg_root)
    plugin_dir = config_root / "opencode"
    entry_path = plugin_dir / _OPENCODE_ENTRY
    policy_path = pkg_root / "opencode" / "agent-policy.json"
    config_path = workspace / "opencode.json"
    cached = cache_entry(config_root)
    if cached is not None:
        return _result(
            "error",
            config_path,
            f"this gaia runs from the Claude Code plugin cache ({config_root}), which Claude Code removes "
            f"after the next plugin update; install the package in {workspace} (`npm install "
            f"@jaguilar87/gaia@{cached[1]} --save-exact`) and run its own `npx gaia install --channel opencode`",
        )
    version = opencode_version()
    if version is not None and version[0] < 2:
        return _result(
            "error",
            config_path,
            f"OpenCode {'.'.join(map(str, version))} is installed; Gaia needs OpenCode 2 (2.6.1 or later)",
        )
    if not entry_path.is_file():
        return _result("error", config_path, f"OpenCode plugin entry not found: {entry_path}")
    try:
        entry_source = entry_path.read_text(encoding="utf-8")
    except OSError as exc:
        return _result("error", config_path, f"OpenCode plugin entry cannot be read: {exc}")
    if not _OPENCODE_V2_DEFAULT.search(entry_source):
        return _result(
            "error",
            config_path,
            f"OpenCode plugin entry {entry_path} has no default {{id: \"gaia\", setup}} export, "
            "the only part of the module OpenCode 2 reads",
        )
    policy = _read_json(policy_path)
    if not isinstance(policy, dict):
        return _result("error", config_path, f"OpenCode agent policy is invalid: {policy_path}")

    try:
        skill_links = _link_opencode_skills(
            workspace, config_root, dry_run=dry_run
        )
    except OSError as exc:
        return _result("error", config_path, f"could not link OpenCode skills: {exc}")
    if skill_links is None:
        return _result("error", config_path, "OpenCode skill path conflicts with a user-managed file")
    linked_skills, skills_changed = skill_links

    existing = _read_json(config_path) if config_path.exists() else {}
    if existing is None:
        return _result("error", config_path, "opencode.json is not valid JSON")
    for key in _OPENCODE_PLUGIN_KEYS:
        items = existing.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            return _result("error", config_path, f"opencode.json {key} must be an array of strings")

    entry = str(plugin_dir)
    desired = without_gaia_opencode_plugins(existing, entry)
    desired["plugins"] = [*desired.get("plugins", []), entry]
    try:
        agents = _opencode_agents(config_root, policy, existing.get("agent"))
    except ValueError as exc:
        return _result("error", config_path, str(exc))
    present = existing["agent"] if isinstance(existing.get("agent"), dict) else {}
    users = _users_agent_rules(workspace, existing, present)
    desired["agent"] = {
        name: agent if agent is present.get(name) else _with_user_rules(agent, users.get(name, {}))
        for name, agent in agents.items()
    }
    desired["default_agent"] = "gaia-orchestrator"
    config_changed = existing != desired
    if not config_changed and not skills_changed:
        return _result("noop", config_path, "Gaia OpenCode configuration already up to date")
    if dry_run:
        return _result("updated", config_path, "would register Gaia OpenCode plugin and canonical agents")
    if config_changed:
        _write_json(config_path, desired)
    return _result(
        "updated",
        config_path,
        f"registered Gaia OpenCode plugin, {len(linked_skills)} skill links, and canonical agents",
    )


# OpenCode 2 loads a registered directory through its index and rejects a file path
# (tests/opencode/fixtures/v2-2.6.1/run10-plugins-key.json).
_OPENCODE_ENTRY = "index.ts"
_OPENCODE_V2_DEFAULT = re.compile(r'export\s+default\s*\{\s*id\s*:\s*"gaia"\s*,\s*(?:async\s+)?setup\b')
_OPENCODE_PLUGIN_KEYS = ("plugin", "plugins")
_GAIA_PACKAGE_SPEC = re.compile(r"@jaguilar87/gaia(?:@\S+)?")


def opencode_version() -> tuple[int, ...] | None:
    """The version of the ``opencode`` on PATH, or None when there is none or it prints no version."""
    binary = shutil.which("opencode")
    if binary is None:
        return None
    try:
        printed = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=30, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", printed)
    return tuple(int(part) for part in match.groups()) if match else None


def is_gaia_opencode_plugin(item: str, entry: str | None = None) -> bool:
    """True when an opencode.json plugin item loads Gaia: this install's entry or any earlier form of it."""
    from cli._install_state import cache_entry  # noqa: PLC0415

    if item == entry or _GAIA_PACKAGE_SPEC.fullmatch(item.strip()):
        return True
    normalized = item.replace("\\", "/").rstrip("/")
    for suffix in ("/opencode/plugin.ts", "/opencode"):
        if normalized.endswith(suffix):
            root = normalized[: -len(suffix)]
            return root.endswith("/@jaguilar87/gaia") or cache_entry(root) is not None
    return False


def without_gaia_opencode_plugins(config: dict, entry: str | None = None) -> dict:
    """*config* with every Gaia item removed from both plugin keys; a key left empty is dropped."""
    stripped = dict(config)
    for key in _OPENCODE_PLUGIN_KEYS:
        items = stripped.get(key)
        if not isinstance(items, list):
            continue
        kept = [item for item in items if not (isinstance(item, str) and is_gaia_opencode_plugin(item, entry))]
        if kept:
            stripped[key] = kept
        else:
            stripped.pop(key)
    return stripped


def stable_package_root(workspace: Path, package_root: Path) -> Path:
    """Prefer the workspace's stable package link over pnpm's versioned store.

    Python resolves the ``gaia`` executable's symlink before deriving
    ``_PACKAGE_ROOT``.  With pnpm that turns the package root into a transient
    ``node_modules/.pnpm/...`` directory which is removed on the next install.
    A host config that persists that canonical path (OpenCode's plugin and
    prompt files, Codex's hook commands) breaks after an upgrade, and Codex
    drops its hook trust when a command string changes.  The workspace
    dependency link is the package manager's stable indirection and follows the
    currently installed package.
    """
    workspace_package = workspace / "node_modules" / "@jaguilar87" / "gaia"
    try:
        if (
            workspace_package.is_dir()
            and workspace_package.resolve() == package_root.resolve()
        ):
            return workspace_package.absolute()
    except OSError:
        pass
    return package_root.absolute()


def _link_opencode_skills(
    workspace: Path, package_root: Path, *, dry_run: bool = False
) -> tuple[list[str], bool] | None:
    """Expose canonical skills to OpenCode in ``.opencode/skills``; see ``link_skills``."""
    return link_skills(package_root / "skills", workspace / ".opencode" / "skills", dry_run=dry_run)


def link_skills(skills_root: Path, target_root: Path, *, dry_run: bool = False) -> tuple[list[str], bool] | None:
    """Expose the skills in *skills_root* under *target_root* and prune the ones a release retired.

    Each skill is a symlink to the package; where symlinks are unavailable
    (Windows without the privilege) it is a copy marked with
    ``_OPENCODE_SKILL_COPY_MARKER`` and refreshed when the package's differs.
    Only a link into this package's skills or a marked copy is Gaia's to
    replace or prune; any other entry is the user's. Returns None when a
    shipped skill's name is taken by the user's entry.
    """
    if not skills_root.is_dir():
        raise OSError(f"skills source not found: {skills_root}")
    if not dry_run:
        target_root.mkdir(parents=True, exist_ok=True)

    shipped = {
        source.name: source
        for source in sorted(skills_root.iterdir())
        if (source / "SKILL.md").is_file()
    }
    linked: list[str] = []
    changed = False
    for name, source in shipped.items():
        target = target_root / name
        if target.is_symlink():
            if target.resolve(strict=False) == source.resolve():
                linked.append(name)
                continue
        elif _is_opencode_skill_copy(target):
            if _same_tree(source, target):
                linked.append(name)
                continue
        elif target.exists():
            return None
        if not dry_run:
            _remove_tree_or_link(target)
            _place_opencode_skill(source, target)
        changed = True
        linked.append(name)

    for target in sorted(target_root.iterdir()) if target_root.is_dir() else []:
        if target.name in shipped or not _is_gaia_opencode_skill(target, skills_root):
            continue
        if not dry_run:
            _remove_tree_or_link(target)
        changed = True
    return linked, changed


_OPENCODE_SKILL_COPY_MARKER = ".gaia-skill-copy"


def _is_opencode_skill_copy(target: Path) -> bool:
    return not target.is_symlink() and (target / _OPENCODE_SKILL_COPY_MARKER).is_file()


def _is_gaia_opencode_skill(target: Path, skills_root: Path) -> bool:
    """True for a link into *skills_root* (dangling or not) or a marked copy."""
    if target.is_symlink():
        pointed = Path(os.readlink(target))
        return pointed.parent in (skills_root, skills_root.resolve()) or (
            target.resolve(strict=False).parent == skills_root.resolve()
        )
    return _is_opencode_skill_copy(target)


def _tree_files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and path.name != _OPENCODE_SKILL_COPY_MARKER
    }


def _same_tree(source: Path, copy: Path) -> bool:
    return _tree_files(source) == _tree_files(copy)


def _place_opencode_skill(source: Path, target: Path) -> None:
    try:
        target.symlink_to(source, target_is_directory=True)
    except OSError:
        shutil.copytree(source, target)
        (target / _OPENCODE_SKILL_COPY_MARKER).write_text(f"{source}\n")


def _remove_tree_or_link(target: Path) -> None:
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)


# Each name must equal a key of `tool` in opencode/plugin.ts: the wildcard deny
# hides any plugin tool the frontmatter translation does not name.
_OPENCODE_ORCHESTRATOR_PLUGIN_TOOLS = ("gaia_compact_when_idle",)


def _opencode_agents(package_root: Path, policy: dict, existing: object) -> dict:
    """Derive OpenCode agent entries from Gaia's canonical Markdown sources."""
    agents = dict(existing) if isinstance(existing, dict) else {}
    default = policy.get("default", {})
    definitions = []
    for source in _opencode_agent_sources(package_root):
        frontmatter = _agent_frontmatter(source)
        name = frontmatter.get("name")
        description = frontmatter.get("description")
        if not name or not description:
            continue
        definitions.append((source, frontmatter, name, description))
    specialist_names = sorted(
        name for _, _, name, _ in definitions if name != "gaia-orchestrator"
    )
    for source, frontmatter, name, description in definitions:
        host_policy = {**default, **policy.get(name, {})}
        agent = {
            "description": description,
            "mode": host_policy["mode"],
            "prompt": f"{{file:{source.absolute()}}}",
        }
        max_turns = frontmatter.get("maxTurns")
        if max_turns and max_turns.isdigit():
            agent["steps"] = int(max_turns)
        model = frontmatter.get("model")
        if model and model != "inherit" and "/" in model:
            agent["model"] = model
        permission = _opencode_frontmatter_permissions(frontmatter)
        if host_policy["mode"] == "subagent":
            # OpenCode 1.18.32's external-directory prompt is its own: the
            # host waits on the user's reply and the prompt never reaches the
            # plugin, so Gaia could neither answer nor trace it. Subagents go
            # outside the project unprompted, as in Claude Code; the permission
            # does not split reading from writing, so secrets and account paths
            # are held by hooks/modules/security/sensitive_paths.py instead.
            permission["external_directory"] = _opencode_subagent_external_directory()
        permission.update(host_policy.get("permission", {}))
        if name == "gaia-orchestrator":
            # The shipped manifest owns dispatch inventory, not agent-policy.json.
            permission["task"] = {
                "*": "deny",
                **{specialist: "allow" for specialist in specialist_names},
            }
            permission.update(_opencode_orchestrator_paths(package_root))
            permission.update(dict.fromkeys(_OPENCODE_ORCHESTRATOR_PLUGIN_TOOLS, "allow"))
        if permission:
            agent["permission"] = permission
        agents[name] = agent
    return agents


def _opencode_agent_sources(package_root: Path) -> list[Path]:
    """Return only agent sources named by an authoritative inventory."""
    candidates = (
        package_root / "build" / "gaia.manifest.json",
        package_root / "opencode" / "agent-inventory.json",
    )
    entries = next(
        (
            validated
            for candidate in candidates
            if (payload := _read_json(candidate)) is not None
            if (validated := _opencode_inventory_entries(payload)) is not None
        ),
        [],
    )
    orchestrator = package_root / "agents" / "gaia-orchestrator.md"
    specialists = [package_root / entry for entry in entries if entry != "agents/gaia-orchestrator.md"]
    return [orchestrator, *specialists]


def _opencode_inventory_entries(payload: object) -> list[str] | None:
    """Validate an inventory without widening on malformed input."""
    if not isinstance(payload, dict):
        return None
    entries = payload.get("agents")
    if not isinstance(entries, list) or not all(isinstance(item, str) for item in entries):
        return None
    if len(entries) != len(set(entries)):
        return None
    for entry in entries:
        path = PurePosixPath(entry)
        if path.is_absolute() or len(path.parts) != 2:
            return None
        if path.parts[0] != "agents" or path.suffix != ".md" or ".." in path.parts:
            return None
    return entries


def _opencode_orchestrator_paths(package_root: Path) -> dict[str, Any]:
    """Admit the installed CLI and canonical evidence roots, leaving verb authority to Gaia's guard."""
    from gaia.paths import evidence_dir, scratch_dir

    cli = str(package_root.absolute() / "bin" / "gaia")
    roots = [scratch_dir().resolve().as_posix(), evidence_dir().resolve().as_posix()]
    if any(char in path for path in [cli, *roots] for char in "*?"):
        raise ValueError("OpenCode permission paths cannot contain wildcard characters (* or ?)")

    # OpenCode's last-match policy must not inherit the stale bare-name grant.
    bash = {"*": "deny"}
    for executable in (cli, shlex.quote(cli)):
        bash[executable] = "allow"
        bash[f"{executable} *"] = "allow"
    return {
        "bash": bash,
        "external_directory": {"*": "deny", **{f"{root}/**": "allow" for root in roots}},
        "edit": "deny",
        "glob": "deny",
        "grep": "deny",
    }


def _opencode_subagent_external_directory() -> dict[str, str]:
    """Allow every directory; Gaia's and OpenCode's own roots are named too, so they stay open if the wildcard narrows."""
    from gaia.paths import evidence_dir, scratch_dir, tmp_dir, worktrees_dir

    roots = [
        *(path.resolve().as_posix() for path in (scratch_dir(), evidence_dir(), tmp_dir(), worktrees_dir())),
        _opencode_tmp_root(),
    ]
    if any(char in root for root in roots for char in "*?"):
        raise ValueError("OpenCode permission paths cannot contain wildcard characters (* or ?)")
    return {"*": "allow", **{f"{root}/**": "allow" for root in roots}}


def _opencode_tmp_root() -> str:
    """Return OpenCode's Global.Path.tmp, which it computes as os.tmpdir() joined with "opencode"."""
    from gaia.paths import tmp_dir

    base = next((os.environ[name] for name in ("TMPDIR", "TMP", "TEMP") if os.environ.get(name)), "/tmp")
    # A TMPDIR under Gaia's tmp root is the per-dispatch one Gaia gives agent
    # shells, present when an agent runs the install; OpenCode never has it.
    if Path(base).resolve().is_relative_to(tmp_dir().resolve()):
        base = "/tmp"
    return (Path(base) / "opencode").as_posix()


_OPENCODE_TOOL_NAMES = {
    "Agent": "task",
    "AskUserQuestion": "question",
    "Bash": "bash",
    "Edit": "edit",
    "Glob": "glob",
    "Grep": "grep",
    "Read": "read",
    "Skill": "skill",
    "WebFetch": "webfetch",
    "WebSearch": "websearch",
    "Write": "edit",
}
_OPENCODE_STRICTNESS = {"allow": 0, "ask": 1, "deny": 2}


def _opencode_permission_name(tool: str) -> str | None:
    """The name OpenCode's permission map gives a tool Gaia's frontmatter lists; None for one it has no name for.

    OpenCode 2.6.1 registers an MCP tool as ``<server>_<tool>``, each part with
    what is not a letter, digit, ``_`` or ``-`` written as ``_``.
    """
    server, _, name = tool.removeprefix("mcp__").partition("__")
    if tool.startswith("mcp__") and server and name:
        return "_".join(re.sub(r"[^A-Za-z0-9_-]", "_", part) for part in (server, name))
    return _OPENCODE_TOOL_NAMES.get(tool)


def _users_agent_rules(workspace: Path, config: dict, agents: dict) -> dict:
    """What the user wrote inside the agents of opencode.json: what the install manifest does not record as Gaia's."""
    from cli import _manifest  # noqa: PLC0415

    recorded = _manifest.user_part(workspace, "opencode.json", config)
    if recorded is None:
        return {name: unrecorded_agent_rules(agent) for name, agent in agents.items() if isinstance(agent, dict)}
    rules = recorded.get("agent")
    return {name: rules[name] for name in agents if isinstance(rules, dict) and isinstance(rules.get(name), dict)}


def unrecorded_agent_rules(agent: dict) -> dict:
    """The user's part of an agent no manifest records: the permissions whose names no Gaia release wrote."""
    if "prompt" not in agent:
        return agent
    written = {"*", "external_directory", *_OPENCODE_TOOL_NAMES.values()}
    rules = agent.get("permission")
    kept = {
        name: rule for name, rule in (rules.items() if isinstance(rules, dict) else ())
        if name not in written and not name.startswith("gaia_")
    }
    return {"permission": kept} if kept else {}


def _with_user_rules(gaias: dict, users: dict, *, permission: bool = False) -> dict:
    """*gaias* plus what *users* adds; a value both hold is Gaia's unless the user's permission is as strict or stricter."""
    merged = dict(gaias)
    for key, value in users.items():
        ruled = permission or key == "permission"
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            value = _with_user_rules(merged[key], value, permission=ruled)
        elif key in merged and not (
            ruled and min(_strictness(value)) >= max(_strictness(merged[key]))
        ):
            continue
        # OpenCode applies the last rule that matches, so the user's go after Gaia's.
        if permission and key != "*":
            merged.pop(key, None)
        merged[key] = value
    return merged


def _strictness(rule: object) -> list[int]:
    """How strict each action of an OpenCode permission rule is; an unknown one counts as the loosest."""
    actions = rule.values() if isinstance(rule, dict) and rule else [rule]
    return [_OPENCODE_STRICTNESS.get(action, 0) if isinstance(action, str) else 0 for action in actions]


def _opencode_frontmatter_permissions(frontmatter: dict[str, Any]) -> dict[str, Any]:
    """Translate Gaia tool and skill declarations to OpenCode permissions."""
    permission: dict[str, Any] = {"*": "deny"}
    for listed, action in (("tools", "allow"), ("disallowedTools", "deny")):
        for tool in frontmatter.get(listed, []):
            name = _opencode_permission_name(tool)
            if name:
                permission[name] = action
    # The frontmatter `skills:` list means different things on the two hosts.
    # In Claude Code it is PRELOAD ONLY, not an access grant: "This field
    # controls which skills are preloaded, not which skills the subagent can
    # access" (code.claude.com/docs/en/sub-agents.md) -- any installed skill
    # remains invocable via the Skill tool regardless of what is listed. In
    # OpenCode, `skill` permission is real access control: "deny" hides the
    # skill from the tool's listing and rejects access (opencode.ai/docs/
    # skills). Denying the wildcard here and allowing only the listed names
    # would make OpenCode's on-demand skill routing (skills loaded by
    # description match, not preload, e.g. `agent-protocol`'s branch table)
    # unreachable, since most on-demand skills are absent from every agent's
    # preload list. Allow the wildcard unconditionally so OpenCode's skill
    # reachability matches Claude Code's.
    permission["skill"] = {"*": "allow"}
    return permission


def _agent_frontmatter(source: Path) -> dict[str, Any]:
    """Read the frontmatter fields needed by the OpenCode generator."""
    try:
        lines = source.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    if not lines or lines[0] != "---":
        return {}
    values: dict[str, Any] = {}
    list_key: str | None = None
    for line in lines[1:]:
        if line == "---":
            break
        stripped = line.strip()
        if list_key and stripped.startswith("- "):
            values[list_key].append(stripped[2:].strip())
            continue
        list_key = None
        key, separator, value = line.partition(":")
        if not separator:
            continue
        if key in {"name", "description", "maxTurns", "model", "effort", "permissionMode"}:
            values[key] = value.strip()
        elif key in {"tools", "disallowedTools"}:
            raw = value.strip().strip("[]")
            values[key] = [item.strip() for item in raw.split(",") if item.strip()]
        elif key == "skills":
            values[key] = []
            list_key = key
    return values


def verify_orchestrator_artifact() -> dict[str, Any]:
    """Refuse a package whose agents cannot start the host as the orchestrator."""
    from gaia.agent_identity import missing_orchestrator_identity

    missing = missing_orchestrator_identity(_PACKAGE_ROOT, plugin=False)
    if missing:
        return _result("error", _PACKAGE_ROOT, f"refusing to wire this package: {missing}")
    return _result("noop", _PACKAGE_ROOT, "package carries the orchestrator agent")


def merge_local_permissions(
    workspace: Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge gaia permissions, env vars, agent identity, auto-compact and hidden attribution into settings.local.json.

    Permissions go through ``plugin_setup.merge_gaia_permissions``, the merge
    the session setup runs: Gaia's allow entries are authoritative, and the
    deny rules and tool names it retired are removed while the user's stay.

    Args:
        workspace: directory containing .claude/.
        dry_run: if True, compute the diff but do not write.
    """
    claude_dir = workspace / ".claude"
    local_path = claude_dir / "settings.local.json"

    if not claude_dir.exists():
        return _result("skipped", local_path, ".claude/ not found")
    if merge_gaia_permissions is None:
        return _result("error", local_path, "permission merge unavailable: hooks package not importable")

    existing = _read_json(local_path) if local_path.exists() else {}
    if existing is None:
        existing = {}

    changed_fields: list[str] = []

    # Agent identity (always set if not gaia-orchestrator)
    if existing.get("agent") != "gaia-orchestrator":
        existing["agent"] = "gaia-orchestrator"
        changed_fields.append("agent")

    # env vars (smart merge -- preserve user values)
    env = existing.setdefault("env", {})
    if "CLAUDE_CODE_DISABLE_AUTO_MEMORY" not in env:
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
        changed_fields.append("env.CLAUDE_CODE_DISABLE_AUTO_MEMORY")

    perms = existing.get("permissions", {})
    merged = merge_gaia_permissions(perms)
    if set(perms.get("allow", [])) != set(merged["allow"]):
        changed_fields.append("permissions.allow")
    if perms.get("deny") != merged.get("deny"):
        changed_fields.append("permissions.deny")
    existing["permissions"] = merged

    # Supplied only when absent -- a mode the user chose is theirs to keep,
    # matching how the env vars above are merged.
    if "defaultMode" not in existing["permissions"]:
        existing["permissions"]["defaultMode"] = _DEFAULT_PERMISSION_MODE
        changed_fields.append("permissions.defaultMode")

    for key, value in _AUTO_COMPACT.items():
        if key not in existing:
            existing[key] = value
            changed_fields.append(key)

    # Enforced rather than supplied-when-absent: nothing Gaia publishes may
    # carry Claude attribution, and the Bash guard refuses it downstream, so a
    # user value re-enabling it is reset. Other attribution sub-keys survive.
    attribution = existing.get("attribution")
    if not isinstance(attribution, dict):
        attribution = {}
    for key, value in _HIDDEN_ATTRIBUTION.items():
        if attribution.get(key) != value:
            attribution[key] = value
            changed_fields.append(f"attribution.{key}")
    existing["attribution"] = attribution

    if not changed_fields:
        return _result("noop", local_path, "settings.local.json already up to date")

    if dry_run:
        return _result(
            "updated",
            local_path,
            f"would update {len(changed_fields)} field(s): {', '.join(changed_fields)}",
        )

    _write_json(local_path, existing)
    return _result(
        "updated",
        local_path,
        f"merged {len(changed_fields)} field(s): {', '.join(changed_fields)}",
    )


def merge_local_hooks(
    workspace: Path,
    plugin_root: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Register Gaia's hooks in settings.local.json through the single writer.

    Delegates to ``plugin_setup.sync_workspace_hooks``, the same merge the
    session setup runs, for the channel that owns this workspace: the plugin
    channel (``CLAUDE_PLUGIN_ROOT`` set, or a workspace enabling the Gaia
    plugin) leaves zero Gaia entries; otherwise the npm channel writes the
    (event, matcher, command) triples hooks.json ships and prunes retired
    ones. User entries are never touched.

    Args:
        workspace: directory containing .claude/.
        plugin_root: gaia package root (where hooks/hooks.json lives).
            Defaults to the resolved package root of this module.
        dry_run: if True, compute the diff but do not write.
    """
    claude_dir = workspace / ".claude"
    local_path = claude_dir / "settings.local.json"
    pkg_root = plugin_root or _PACKAGE_ROOT

    if not claude_dir.exists():
        return _result("skipped", local_path, ".claude/ not found")
    if sync_workspace_hooks is None:
        return _result("error", local_path, "hook writer unavailable: hooks package not importable")

    hooks_json_path = pkg_root / "hooks" / "hooks.json"
    if not hooks_json_path.is_file():
        hooks_json_path = claude_dir / "hooks" / "hooks.json"

    channel = resolve_hook_channel(workspace, npm_copy=True)
    action, details = sync_workspace_hooks(workspace, channel, hooks_json_path, dry_run=dry_run)
    return _result(action, local_path, details)


# Claude Code >= 2.1.143 defaults `worktree.bgIsolation` to "worktree": a
# background session (including the one `claude agents` launches) gets
# CLAUDE_JOB_DIR set and the harness tries to isolate writes into a git
# worktree. Without a git repo it cannot, and every subagent Edit/Write in the
# workspace is silently blocked; "none" unblocks them.
#
# Inside a git working tree `git worktree add` has a repo to target, so the
# harness works as designed and forcing "none" would undo the isolation the
# user chose. Gaia therefore forces this value ONLY for a workspace with no git
# working tree; inside one the key is left alone, present or absent.
_WORKTREE_BG_ISOLATION_KEY = "bgIsolation"
_WORKTREE_BG_ISOLATION_VALUE = "none"

_GIT_RESOLVE_TIMEOUT_SECONDS = 5


def _workspace_is_inside_git_work_tree(workspace: Path) -> bool:
    """True when *workspace* sits inside a git working tree.

    Covers a repo's own root, any subdirectory of one (git discovers the
    repo upward however deep -- a `.claude/` installed a few levels into a
    monorepo still counts), a linked worktree, and a submodule. False for
    a bare repo (there is no working tree to isolate into, so the harness
    bug this override guards against still applies) and false for a
    directory that merely CONTAINS unrelated git repositories as children
    -- git only searches upward from *workspace*, never downward, so an
    umbrella folder over independent nested repos never reads as "inside"
    one of them just because one of its subdirectories is a repo.

    Any failure running git (git missing, permission denied, or a
    malformed/inaccessible repo) is treated as "no working tree" -- the
    same conservative default this override already had before this
    predicate existed, so a detection failure can only ever widen the set
    of workspaces `bgIsolation` protects, never narrow it.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(workspace), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=_GIT_RESOLVE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def merge_worktree_settings(workspace: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Force `worktree.bgIsolation: "none"` into settings.local.json --
    but ONLY for a workspace that is not inside a git working tree.

    Authoritative on this ONE key for that ONE case -- like the `agent`
    identity field in merge_local_permissions, not like the env-var
    smart-merge in the same function. Gaia needs this exact value to take
    effect in EVERY install of a non-git workspace, including a re-install
    over one that already carries a `worktree.bgIsolation` set to
    something else (a stale harness default, or a value written before
    this fix existed) -- so an existing value that is not already "none"
    is normalized rather than preserved THERE. Any OTHER key nested under
    `worktree` (present or future harness options) is left untouched;
    only `bgIsolation` is ever Gaia-owned, and only outside a git working
    tree.

    A workspace inside a git working tree is skipped entirely -- this key
    is not read, not compared, and not written, regardless of what it
    currently holds or whether it is present at all. See
    `_workspace_is_inside_git_work_tree` for exactly what counts.
    """
    claude_dir = workspace / ".claude"
    local_path = claude_dir / "settings.local.json"

    if not claude_dir.exists():
        return _result("skipped", local_path, ".claude/ not found")

    if _workspace_is_inside_git_work_tree(workspace):
        return _result(
            "skipped", local_path,
            "workspace is inside a git working tree -- worktree.bgIsolation "
            "is left to the user/harness, never forced",
        )

    existing = _read_json(local_path) if local_path.exists() else {}
    if existing is None:
        existing = {}

    worktree = existing.get("worktree")
    if not isinstance(worktree, dict):
        worktree = {}

    if worktree.get(_WORKTREE_BG_ISOLATION_KEY) == _WORKTREE_BG_ISOLATION_VALUE:
        return _result("noop", local_path, 'worktree.bgIsolation already "none"')

    if dry_run:
        return _result(
            "updated", local_path, 'would set worktree.bgIsolation to "none"',
        )

    worktree[_WORKTREE_BG_ISOLATION_KEY] = _WORKTREE_BG_ISOLATION_VALUE
    existing["worktree"] = worktree
    _write_json(local_path, existing)
    return _result("updated", local_path, 'set worktree.bgIsolation to "none"')


# Directories the package exposes via .claude/<name> symlinks
_SYMLINK_NAMES = ["agents", "tools", "hooks", "config", "skills", "opencode"]
# Files (not dirs) we link or copy into .claude/
_SYMLINK_FILES = ["CHANGELOG.md"]

# When symlink_to fails (Windows without the "Create symbolic links"
# privilege -> OSError / WinError 1314), manage_symlinks falls back to a REAL
# copy. A copy passes `resolve(strict=True)` (so doctor's Symlinks check stays
# green) but is otherwise indistinguishable from a user-managed file, and would
# fall into the "user-managed, never refreshed" branch -> silent staleness on a
# reinstall/update. This registry, written next to the copies in
# `.claude/`, records the package VERSION each fallback copy was materialized
# from, so the copy is (a) RECOGNIZABLE as Gaia-managed and (b) REFRESHABLE:
# manage_symlinks re-materializes it when the stamped version drifts from the
# package version, exactly as it repairs a stale symlink. `doctor.py`
# (check_symlinks_freshness) reads the same file to evaluate a copy's freshness
# by its stamp rather than by `resolved.parent/package.json` (which is not the
# package root for a copy). Keep this literal in sync with
# `doctor._FALLBACK_STAMP_FILE` (a test asserts parity).
_FALLBACK_STAMP_FILE = ".gaia-symlink-fallback.json"


def _unstamped_copy_state(source: Path, copy: Path) -> str:
    """Class of an unstamped `.claude/<name>` against the package: same, older (most files shared) or foreign."""
    if not source.is_dir() or not copy.is_dir():
        same = source.is_file() and copy.is_file() and source.read_bytes() == copy.read_bytes()
        return "same" if same else "older"
    shipped = _tree_files_without_bytecode(source)
    mine = _tree_files_without_bytecode(copy)
    if mine == shipped:
        return "same"
    if not mine:
        return "older"
    shared = sum(1 for rel in mine if rel in shipped)
    return "older" if shared * 2 > len(mine) else "foreign"


def _tree_files_without_bytecode(root: Path) -> dict[str, bytes]:
    return {
        rel: data for rel, data in _tree_files(root).items()
        if "__pycache__" not in rel.split("/")
    }


def _move_copy_aside(link: Path) -> Path:
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    aside = link.with_name(f"{link.name}.unstamped-{stamp}")
    counter = 1
    while aside.exists() or aside.is_symlink():
        counter += 1
        aside = link.with_name(f"{link.name}.unstamped-{stamp}-{counter}")
    link.rename(aside)
    return aside


def _read_stamps(claude_dir: Path) -> dict:
    """Read the fallback-copy stamp registry ({} when absent/invalid)."""
    data = _read_json(claude_dir / _FALLBACK_STAMP_FILE)
    return data if isinstance(data, dict) else {}


def _set_stamp(claude_dir: Path, name: str, version: str) -> None:
    """Record that `.claude/<name>` is a Gaia-managed copy of `version`."""
    stamps = _read_stamps(claude_dir)
    stamps[name] = {"version": version, "kind": "copy"}
    _write_json(claude_dir / _FALLBACK_STAMP_FILE, stamps)


def _clear_stamp(claude_dir: Path, name: str) -> None:
    """Drop any fallback stamp for `name` (called when a symlink succeeds, so a
    copy that later becomes a real symlink is no longer treated as a copy).

    Removes the stamp file entirely once empty to keep `.claude/` clean. A
    no-op when there is no stamp to clear -- never creates the file.
    """
    stamp_path = claude_dir / _FALLBACK_STAMP_FILE
    stamps = _read_stamps(claude_dir)
    if name not in stamps:
        return
    del stamps[name]
    if stamps:
        _write_json(stamp_path, stamps)
    else:
        try:
            stamp_path.unlink()
        except OSError:
            pass


def _materialize_copy(target: Path, link: Path) -> None:
    """Copy `target` to `link` -- copytree for dirs, copy2 for files."""
    if target.is_dir():
        shutil.copytree(target, link)
    else:
        shutil.copy2(target, link)


def _remove_link_entry(link: Path) -> None:
    """Remove `link` whether it is a symlink, a file, or a copied directory."""
    if link.is_symlink() or link.is_file():
        link.unlink()
    elif link.is_dir():
        shutil.rmtree(link)
    elif link.exists():
        link.unlink()


def _create_link_or_copy(
    target: Path, link: Path, claude_dir: Path, version: str
) -> tuple[str, str | None]:
    """Create `link` -> `target` as a symlink; fall back to a real copy.

    On platforms where symlink creation is unavailable (Windows without the
    privilege -> OSError / WinError 1314), materialize a copy instead and stamp
    it with `version` so freshness logic can recognize and refresh it later.

    Returns ``(kind, error)`` where ``kind`` is ``"symlink"`` or ``"copy"`` on
    success (``error`` None), or ``("error", <msg>)`` when even the copy failed.
    """
    try:
        link.symlink_to(target)
    except OSError:
        # Symlink unavailable -> copy is the universal floor.
        try:
            _materialize_copy(target, link)
        except OSError as exc:
            return "error", str(exc)
        _set_stamp(claude_dir, link.name, version)
        return "copy", None
    # Symlink succeeded -> this name is no longer a fallback copy.
    _clear_stamp(claude_dir, link.name)
    return "symlink", None


_LINK_PROBE = ".gaia-link-probe"


def _can_create_link(claude_dir: Path, target: Path) -> bool:
    probe = claude_dir / _LINK_PROBE
    try:
        _remove_link_entry(probe)
        probe.symlink_to(target)
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:
        pass
    return True


def _symlink_is_stale(link: Path, plugin_root: Path) -> tuple[bool, str | None]:
    """Return (stale, reason).

    A symlink is stale when EITHER:

      * its target no longer exists (dangling), OR
      * its resolved target no longer matches the DESIRED package location
        (``plugin_root / link.name``) -- even when the old target still
        exists.

    The second case is the fix for the stale-symlink defect: a workspace
    previously wired to an OLDER installed copy (e.g. a prior pnpm virtual-
    store entry that is still on disk) must be re-pointed at the freshly
    installed package. Without this, ``manage_symlinks`` classified a
    valid-but-old link as "valid" and never repaired it, so a new install
    never reached the runtime -- ``.claude/hooks`` (and agents/skills/...)
    kept resolving to the old code. ``plugin_root`` was previously accepted
    but unused; it is now the anchor for the desired target.
    """
    try:
        raw = os.readlink(link)
    except OSError:
        return False, None

    if os.path.isabs(raw):
        target = Path(raw)
    else:
        target = (link.parent / raw).resolve(strict=False)

    if not target.exists():
        return True, f"target missing: {raw}"

    # Desired target for this link: the same-named entry under the package
    # root we are installing from. Compare CANONICAL paths so a link that
    # already resolves to the desired package (possibly via an intermediate
    # package-manager symlink) is left untouched, while one resolving to a
    # different (older) location is repaired.
    desired = plugin_root / link.name
    try:
        target_real = target.resolve(strict=False)
        desired_real = desired.resolve(strict=False)
    except OSError:
        return False, None

    if desired.exists() and target_real != desired_real:
        return True, f"points to {target_real}, expected {desired_real}"

    return False, None


def manage_symlinks(
    workspace: Path,
    plugin_root: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create/repair .claude/<name> symlinks pointing at the plugin root.

    Idempotent: existing valid symlinks are preserved; broken or
    legacy-target symlinks are repaired.

    Windows fallback: when symlink creation is unavailable (no privilege ->
    OSError / WinError 1314), the entry is materialized as a REAL copy stamped
    with the package version (see _FALLBACK_STAMP_FILE). Such a copy is NOT
    treated as an immutable user-managed file -- it is refreshed on a reinstall/
    update whenever the stamped version drifts from the package version, exactly
    as a stale symlink is repaired. An unstamped entry is classed by content.
    """
    claude_dir = workspace / ".claude"
    pkg_root = plugin_root or _PACKAGE_ROOT

    if not claude_dir.exists():
        return _result("skipped", claude_dir, ".claude/ not found")

    version = _read_plugin_version(pkg_root) or "unknown"

    fixed: list[str] = []
    valid: list[str] = []
    failed: list[dict] = []
    unmanaged: list[str] = []
    can_link: bool | None = None

    for name in _SYMLINK_NAMES + _SYMLINK_FILES:
        link = claude_dir / name
        target = pkg_root / name

        if not target.exists():
            # Source not in package; skip silently (e.g. a release without skills/)
            continue

        # If link does not exist as anything (no entry, not even broken symlink)
        if not link.exists() and not link.is_symlink():
            if dry_run:
                fixed.append(name)
                continue
            kind, err = _create_link_or_copy(target, link, claude_dir, version)
            if err:
                failed.append({"name": name, "error": err})
            else:
                fixed.append(name if kind == "symlink" else f"{name} (copy)")
            continue

        # Entry exists -- check if it's a stale symlink
        if link.is_symlink():
            stale, reason = _symlink_is_stale(link, pkg_root)
            if stale:
                if dry_run:
                    fixed.append(f"{name} ({reason})")
                    continue
                try:
                    link.unlink()
                except OSError as exc:
                    failed.append({"name": name, "error": str(exc)})
                    continue
                kind, err = _create_link_or_copy(target, link, claude_dir, version)
                if err:
                    failed.append({"name": name, "error": err})
                else:
                    fixed.append(f"{name} ({reason})")
            else:
                valid.append(name)
            continue

        # Regular file/dir already exists. A stamp marks a Gaia-materialized
        # fallback copy; without one the content decides (_unstamped_copy_state).
        stamp = _read_stamps(claude_dir).get(name)
        unstamped = stamp is None
        if unstamped:
            state = _unstamped_copy_state(target, link)
            if state == "foreign":
                valid.append(name)
                unmanaged.append(name)
                continue
            drifted = state == "older"
            if state == "same" and not dry_run:
                _set_stamp(claude_dir, name, version)
        else:
            drifted = stamp.get("version") != version

        if not drifted:
            if can_link is None:
                can_link = _can_create_link(claude_dir, target)
            if not can_link:
                if unstamped:
                    fixed.append(f"{name} (adopted copy)")
                else:
                    valid.append(name)
                continue

        if dry_run:
            if drifted:
                fixed.append(f"{name} ({'unstamped older copy' if unstamped else 'stale copy'})")
            else:
                fixed.append(f"{name} (copy to link)")
            continue
        try:
            if unstamped and drifted:
                aside = _move_copy_aside(link)
            else:
                _remove_link_entry(link)
        except OSError as exc:
            failed.append({"name": name, "error": str(exc)})
            continue
        kind, err = _create_link_or_copy(target, link, claude_dir, version)
        if err and unstamped and drifted:
            failed.append({"name": name, "error": f"{err}; previous copy kept as {aside.name}"})
        elif err:
            failed.append({"name": name, "error": err})
        elif unstamped and drifted:
            fixed.append(f"{name} (refreshed unstamped copy; previous kept as {aside.name})")
        elif drifted or kind == "copy":
            fixed.append(f"{name} (refreshed copy)")
        else:
            fixed.append(f"{name} (copy to link)")

    total = len(fixed) + len(valid)
    if failed:
        details = f"{len(fixed)} fixed, {len(valid)} valid, {len(failed)} failed"
        action = "error"
    elif fixed:
        details = f"{len(fixed)} fixed, {len(valid)} valid"
        action = "updated"
    else:
        details = f"{total} valid"
        action = "noop"

    if unmanaged:
        details += (
            f"; kept, not a Gaia tree and no stamp: {', '.join(unmanaged)}"
            " (move it aside and run `gaia update` to let Gaia manage it)"
        )
    out = _result(action, claude_dir, details)
    out["fixed"] = fixed
    out["valid"] = valid
    out["failed"] = failed
    out["unmanaged"] = unmanaged
    return out


def _read_plugin_version(plugin_root: Path) -> str | None:
    """Read version from plugin_root/package.json. None on failure."""
    pkg_json = plugin_root / "package.json"
    data = _read_json(pkg_json)
    if not data:
        return None
    return data.get("version")


def _read_plugin_name(plugin_root: Path) -> str:
    """Read package name from plugin_root/package.json or fall back to dir name."""
    pkg_json = plugin_root / "package.json"
    data = _read_json(pkg_json)
    if data and data.get("name"):
        # @jaguilar87/gaia -> "gaia" is the canonical registry identity: Gaia
        # ships as a single unified plugin. Strip scope for the registry
        # (Claude Code does the same).
        name = data["name"]
        if "/" in name:
            name = name.split("/", 1)[1]
        return name
    # No package.json / no name -- "gaia" is the canonical fallback identity.
    return "gaia"


def register_plugin(
    workspace: Path,
    plugin_root: Path | None = None,
    *,
    source: str = "cli-install",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Write .claude/plugin-registry.json with the installed package metadata.

    Idempotent: if the registry already records the current version,
    nothing changes.

    Args:
        workspace: directory containing .claude/.
        plugin_root: gaia package root (for reading version).
        source: identifier recorded in registry.source. Common values:
            "cli-install" (manual gaia install), "npm-postinstall",
            "cli-update", "plugin-mode".
    """
    pkg_root = plugin_root or _PACKAGE_ROOT
    claude_dir = workspace / ".claude"
    registry_path = claude_dir / "plugin-registry.json"

    plugin_name = _read_plugin_name(pkg_root)
    version = _read_plugin_version(pkg_root) or "unknown"

    desired = {
        "installed": [{"name": plugin_name, "version": version}],
        "source": source,
    }

    if not claude_dir.exists():
        if dry_run:
            return _result("created", registry_path, f"would create registry for {plugin_name}@{version}")
        claude_dir.mkdir(parents=True, exist_ok=True)

    existing = _read_json(registry_path) if registry_path.exists() else None
    if existing == desired:
        return _result("noop", registry_path, f"{plugin_name}@{version} already registered")

    # Preserve "source" when it was set by a higher-priority installer
    # (e.g. plugin-mode set by SessionStart) and only the version differs.
    if existing and existing.get("source") in ("plugin-mode",) and source == "cli-update":
        # Don't overwrite plugin-mode source -- only update the version inside.
        installed = existing.get("installed") or []
        if installed and installed[0].get("name") == plugin_name and installed[0].get("version") == version:
            return _result("noop", registry_path, f"{plugin_name}@{version} already registered (plugin-mode)")

    if dry_run:
        return _result(
            "updated" if existing else "created",
            registry_path,
            f"would register {plugin_name}@{version} (source={source})",
        )

    _write_json(registry_path, desired)
    action = "updated" if existing else "created"
    return _result(action, registry_path, f"registered {plugin_name}@{version} (source={source})")


__all__ = [
    "configure_opencode_plugin",
    "merge_local_permissions",
    "merge_local_hooks",
    "merge_worktree_settings",
    "manage_symlinks",
    "register_plugin",
]
