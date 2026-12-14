"""The one place an agent name from outside Gaia becomes the name Gaia compares.

Claude Code renames every agent a plugin ships to ``<plugin>:<name>``, so the
same agent reaches Gaia as ``gaia-orchestrator`` from an npm install and as
``gaia:gaia-orchestrator`` from the plugin. Every identity check in Gaia --
the orchestrator's delegate-mode role, the memory and handoff write guards,
the fleet and roster lookups -- is written against the bare name, so the
namespace is removed once, where the name enters, and nowhere else.

Only Gaia's own namespace is removed. A name carrying any other plugin's
namespace (``other:gaia-orchestrator``) is returned unchanged, so it never
equals a bare Gaia name and cannot borrow the permissions of one.

The orchestrator's name, what an install artifact must carry for a host to
start as it, and how a CLI call names its caller are owned here too.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ORCHESTRATOR = "gaia-orchestrator"

# The plugin name Claude Code prefixes to Gaia's agents. Must equal ``name`` in
# .claude-plugin/plugin.json (generated from build/gaia.manifest.json, the one
# plugin scripts/build-plugin.py builds): if they diverge, every plugin-prefixed
# agent is read as a foreign one and loses its identity again.
# tests/test_agent_identity.py pins the equality.
PLUGIN_NAMESPACE = "gaia"

DISPATCH_AGENT_ENV = "GAIA_DISPATCH_AGENT"

DISPATCH_TURN_ENV = "GAIA_DISPATCH_TURN"

HOST_SESSION_ENVS = ("GAIA_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")

# The argument a gaia CLI call names its caller with: a subagent's turn (the
# hook payload's agent_id) or MAIN_SESSION_CALLER. bin/gaia removes it before
# any parser runs, and hooks/modules/security/cli_caller_guard.py holds it to
# the payload, so both must read it with split_caller.
CALLER_FLAG = "--caller"

MAIN_SESSION_CALLER = "main"


def canonical_agent_name(name: object) -> str:
    """Return *name* without Gaia's plugin namespace; any other string is returned as is.

    Whitespace is left alone on purpose: each guard already decides for itself
    whether a blank identity means "unset" or "refuse", and that decision is
    not this function's to change.
    """
    if not isinstance(name, str):
        return ""
    prefix = f"{PLUGIN_NAMESPACE}:"
    if name.startswith(prefix) and len(name) > len(prefix):
        return name[len(prefix):]
    return name


def dispatch_agent_from_env() -> str:
    """Return the canonical dispatched-agent name, or "" for a human CLI caller."""
    return canonical_agent_name(os.environ.get(DISPATCH_AGENT_ENV))


def dispatch_turn_from_env() -> str:
    """Return the dispatched turn's harness id, or "" when the shell carries none."""
    return (os.environ.get(DISPATCH_TURN_ENV) or "").strip()


def host_session_from_env() -> str:
    """Return the host session id this process runs under, or "" outside a host."""
    return next((os.environ[name] for name in HOST_SESSION_ENVS if os.environ.get(name)), "")


def split_caller(argv) -> tuple[list[str], list[str]]:
    """Return the values ``--caller`` names in *argv* and the words left, in order."""
    named: list[str] = []
    rest: list[str] = []
    words = list(argv)
    index = 0
    while index < len(words):
        word = words[index]
        if word == CALLER_FLAG:
            named.append(words[index + 1] if index + 1 < len(words) else "")
            index += 2
            continue
        if word.startswith(f"{CALLER_FLAG}="):
            named.append(word.split("=", 1)[1])
        else:
            rest.append(word)
        index += 1
    return named, rest


def caller_conflict(named: list[str]) -> str | None:
    """Say why the callers *named* cannot run in this shell, or None when they can.

    The shell's exported identity, while a host still exports one, must agree:
    a subagent's shell may not name the main session or another turn.
    """
    if not named or not all(name.strip() for name in named):
        return f"{CALLER_FLAG} needs a value: your turn id, or {MAIN_SESSION_CALLER}"
    if len(set(named)) > 1:
        return f"{CALLER_FLAG} names {len(set(named))} different callers; name one"
    caller = named[0]
    agent, turn = dispatch_agent_from_env(), dispatch_turn_from_env()
    if caller == MAIN_SESSION_CALLER and agent:
        return (f"{CALLER_FLAG} {caller} names the main session, but this shell runs "
                f"the {agent} turn {turn or '(unnamed)'}")
    if caller != MAIN_SESSION_CALLER and turn and caller != turn:
        return f"{CALLER_FLAG} {caller} names another turn; this shell runs the turn {turn}"
    return None


def bind_caller(caller: str) -> None:
    """Make a verified *caller* the turn every reader in this process and its children sees."""
    if caller != MAIN_SESSION_CALLER:
        os.environ[DISPATCH_TURN_ENV] = caller


def _frontmatter_name(agent_file: Path) -> str | None:
    """Return the ``name`` an agent file declares in its frontmatter, or None."""
    try:
        lines = agent_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        key, separator, value = line.partition(":")
        if separator and key == "name":
            return value.strip().strip("'\"")
    return None


def missing_orchestrator_identity(package_root: Path, *, plugin: bool) -> str | None:
    """Name what *package_root* lacks to start a host as the orchestrator, or None.

    A package install only needs the agent file declaring that name, because
    `gaia install` writes the ``agent`` setting into the workspace; a plugin tree
    must also carry that setting in its root settings.json, since the host reads
    nothing else.
    """
    agent_file = package_root / "agents" / f"{ORCHESTRATOR}.md"
    if not agent_file.is_file():
        return f"{agent_file} is missing, so the host cannot start as {ORCHESTRATOR}"
    if _frontmatter_name(agent_file) != ORCHESTRATOR:
        return (f"{agent_file} does not declare name: {ORCHESTRATOR} in its "
                f"frontmatter, so the host cannot start as {ORCHESTRATOR}")
    if not plugin:
        return None
    settings = package_root / "settings.json"
    try:
        agent = json.loads(settings.read_text(encoding="utf-8")).get("agent")
    except (OSError, ValueError, AttributeError):
        agent = None
    if agent != ORCHESTRATOR:
        return f"{settings} does not set agent to {ORCHESTRATOR}"
    return None
