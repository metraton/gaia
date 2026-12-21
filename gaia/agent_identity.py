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

HOST_SESSION_ENVS = ("GAIA_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_SESSION_ID")

CODEX_THREAD_ENV = "CODEX_THREAD_ID"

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


def host_exported_agent() -> str:
    """The dispatched agent the host exported to this shell, or "": only OpenCode's plugin exports one, Claude Code none."""
    return dispatch_agent_from_env() if os.environ.get(HOST_SESSION_ENVS[0]) else ""


def host_session_from_env() -> str:
    """Return the host session id this process runs under, or "" outside a host."""
    return next((os.environ[name] for name in HOST_SESSION_ENVS if os.environ.get(name)), "")


def codex_thread_turn() -> tuple[str, str]:
    """``(thread, child)`` for a Codex shell: the thread that runs it, and that thread again when it is not the root session's."""
    thread = (os.environ.get(CODEX_THREAD_ENV) or "").strip()
    if not thread or not os.environ.get("CODEX_SESSION_ID"):
        return "", ""
    return thread, ("" if thread == os.environ["CODEX_SESSION_ID"].strip() else thread)


def inherited_dispatch() -> tuple[str, str]:
    """The dispatch agent and turn the nearest ancestor process started with under this host session, else ("", "")."""
    session = host_session_from_env()
    pid = os.getppid()
    for _ in range(64):
        if not session or pid <= 1:
            break
        try:
            environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
            parent = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]
        except (OSError, IndexError):
            break
        values = dict(item.decode(errors="replace").split("=", 1) for item in environ if b"=" in item)
        if values.get(DISPATCH_AGENT_ENV):
            if session not in (values.get(name) for name in HOST_SESSION_ENVS):
                break
            return canonical_agent_name(values[DISPATCH_AGENT_ENV]), (values.get(DISPATCH_TURN_ENV) or "").strip()
        pid = int(parent)
    return "", ""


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
    """Say why the callers *named* disagree with the identity this shell was exported, or None."""
    if not named or not all(name.strip() for name in named):
        return f"{CALLER_FLAG} needs a value: your turn id, or {MAIN_SESSION_CALLER}"
    if len(set(named)) > 1:
        return f"{CALLER_FLAG} names {len(set(named))} different callers; name one"
    caller = named[0]
    agent, turn = dispatch_agent_from_env(), dispatch_turn_from_env()
    if not agent:
        agent, turn = inherited_dispatch()
    codex_thread, codex_child = codex_thread_turn()
    if codex_thread and not codex_child and caller != MAIN_SESSION_CALLER:
        return f"{CALLER_FLAG} {caller} names a dispatched turn, but this shell runs the main session"
    if codex_child and not turn:
        agent, turn = agent or caller_agent(codex_child) or "dispatched", codex_child
    if caller == MAIN_SESSION_CALLER and agent:
        return (f"{CALLER_FLAG} {caller} names the main session, but this shell runs "
                f"the {agent} turn {turn or '(unnamed)'}")
    if caller != MAIN_SESSION_CALLER and turn and caller != turn:
        return f"{CALLER_FLAG} {caller} names another turn; this shell runs the turn {turn}"
    return None


_bound_caller = ""


def bind_caller(caller: str) -> None:
    """Make a verified *caller* the turn every reader in this process and its children sees."""
    global _bound_caller
    _bound_caller = caller
    if caller != MAIN_SESSION_CALLER:
        os.environ[DISPATCH_TURN_ENV] = caller


def bound_caller() -> str:
    """The ``--caller`` this process verified and bound (a turn id or the main-session value), else ""."""
    return _bound_caller


def caller_agent(turn: str) -> str:
    """The agent the hook-born contract row of *turn* names, read from its live link; "" when none does."""
    from gaia.store.writer import BIRTH_AGENT_NAME_KEY, find_dispatch_row_by_harness_agent_id

    row = find_dispatch_row_by_harness_agent_id(turn) or {}
    try:
        envelope = json.loads(row.get("raw_handoff_json") or "{}")
    except (TypeError, ValueError):
        return ""
    return canonical_agent_name(envelope.get(BIRTH_AGENT_NAME_KEY)) if isinstance(envelope, dict) else ""


def bind_caller_agent(caller: str) -> str | None:
    """Judge this process as the agent turn *caller* was born as, never as a human under a host session; say why it cannot run, or None."""
    if caller == MAIN_SESSION_CALLER:
        return None
    recorded, exported = caller_agent(caller), dispatch_agent_from_env()
    if exported:
        if recorded and recorded != exported:
            return (f"{CALLER_FLAG} {caller} was dispatched as {recorded}, but this shell "
                    f"exports {DISPATCH_AGENT_ENV}={exported}")
        return None
    if not recorded and not host_session_from_env():
        return None
    if not recorded:
        return (f"{CALLER_FLAG} {caller} names a dispatched turn, but no contract row the hook "
                f"wrote for it records its agent, so it cannot be judged as that agent and did "
                f"not run. A turn whose contract closed before Gaia kept its agent's name "
                f"cannot write again: it needs a fresh dispatch.")
    os.environ[DISPATCH_AGENT_ENV] = recorded
    return None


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
