"""How Codex answers for each Gaia capability a Claude Code hook registration carries (map row R08).

A capability is transported when it names the Codex hook event that carries it, and excluded when it states why Codex
has no counterpart. ``tests/hooks/adapters/test_codex_parity_alarm.py`` reads Claude Code's registrations from
``build/gaia.manifest.json`` and the events `gaia install --channel codex` wires from
``bin/cli/_codex_install.py::HOOK_ENTRIES``, and fails on a registration no capability claims, a capability with
neither or both answers, or a transport the installer does not wire. A transport names where the capability travels;
the adapter's handling of it is built by plan 108 tasks 7 to 10. ``row`` is the capability's row in the Codex map.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Optional, Tuple

from .opencode_parity import COMMAND_GATE_MATCHER, Registration

# The hook events Codex 0.178.0 fires, measured in plan 108 task 1.
CODEX_EVENTS: FrozenSet[str] = frozenset({
    "SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
    "Stop", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
})


@dataclass(frozen=True)
class Capability:
    """A Gaia capability, the Claude Code registrations that carry it, and Codex's answer."""

    name: str
    row: str
    claude_code: FrozenSet[Registration]
    codex_event: Optional[str] = None
    exclusion: Optional[str] = None


def _registrations(event: str, *tokens: str) -> FrozenSet[Registration]:
    return frozenset((event, token) for token in (tokens or ("",)))


_SESSION_SOURCES = ("startup", "resume", "clear", "compact", "fork")
_SHELLS = ("Bash", "PowerShell", "Monitor")

CAPABILITIES: Tuple[Capability, ...] = (
    Capability(
        name="tool policy", row="T01",
        claude_code=_registrations("PreToolUse", COMMAND_GATE_MATCHER, "Edit", "Write", "NotebookEdit"),
        codex_event="PreToolUse",
    ),
    Capability(
        name="file read policy", row="T07",
        claude_code=_registrations("PreToolUse", "Read", "Glob", "Grep"),
        codex_event="PreToolUse",
    ),
    Capability(
        name="hosted web tools", row="T09",
        claude_code=_registrations("PreToolUse", "WebSearch", "WebFetch"),
        exclusion="A hosted web search fires no Codex hook; the installed config turns it off "
                  "(web_search = \"disabled\") where the config can.",
    ),
    Capability(
        name="dispatch kernel", row="T14",
        claude_code=_registrations("PreToolUse", "Task", "Agent") | _registrations("SubagentStart", "*"),
        codex_event="SubagentStart",
    ),
    Capability(
        name="child resume", row="D08",
        claude_code=_registrations("PreToolUse", "SendMessage"),
        codex_event="PreToolUse",
    ),
    Capability(
        name="signature question", row="C01",
        claude_code=_registrations("PreToolUse", "AskUserQuestion") | _registrations("PostToolUse", "AskUserQuestion"),
        codex_event="PreToolUse",
    ),
    Capability(
        name="post-tool audit", row="A01",
        claude_code=_registrations("PostToolUse", *_SHELLS) | _registrations("PostToolUseFailure", *_SHELLS)
        | _registrations("PermissionDenied", *_SHELLS),
        codex_event="PostToolUse",
    ),
    Capability(
        name="files_checked", row="A02",
        claude_code=_registrations("PreToolUse", "Read", "Glob", "Grep"),
        exclusion="Codex has no file-read tool; a read is a shell command, so the harness rebuilds commands_run "
                  "and leaves files_checked empty.",
    ),
    Capability(
        name="memory skill load", row="D15",
        claude_code=_registrations("PostToolUse", "Skill"),
        codex_event="PostToolUse",
    ),
    Capability(
        name="contract summary after dispatch", row="D10",
        claude_code=_registrations("PostToolUse", "Task"),
        codex_event="PostToolUse",
    ),
    Capability(
        name="dispatch row close", row="D09",
        claude_code=_registrations("SubagentStop", "*"),
        codex_event="SubagentStop",
    ),
    Capability(
        name="transcript rescues", row="D12",
        claude_code=_registrations("SubagentStop", "*"),
        exclusion="Codex calls its rollout transcript no stable interface; rescues resolve by row only.",
    ),
    Capability(
        name="TaskCompleted", row="D18",
        claude_code=_registrations("TaskCompleted"),
        exclusion="Agent-teams event with no Codex counterpart; the Claude Code handler only passes through.",
    ),
    Capability(
        name="session birth block", row="B01",
        claude_code=_registrations("SessionStart", "startup", "resume", "clear", "fork"),
        codex_event="SessionStart",
    ),
    Capability(
        name="start maintenance and the session row", row="B06",
        claude_code=_registrations("SessionStart", *_SESSION_SOURCES),
        codex_event="SessionStart",
    ),
    Capability(
        name="session TMPDIR", row="B05",
        claude_code=_registrations("SessionStart", *_SESSION_SOURCES),
        exclusion="Codex gives hooks no environment file, so a shell inherits Codex's own TMPDIR.",
    ),
    Capability(
        name="session end", row="D17",
        claude_code=_registrations("SessionEnd"),
        codex_event="SessionEnd",
    ),
    Capability(
        name="turn-end heartbeat", row="D16",
        claude_code=_registrations("Stop"),
        codex_event="Stop",
    ),
    Capability(
        name="per-prompt lines", row="P01",
        claude_code=_registrations("UserPromptSubmit"),
        codex_event="UserPromptSubmit",
    ),
    Capability(
        name="child compaction kernel", row="K05",
        claude_code=_registrations("PreCompact"),
        codex_event="PreCompact",
    ),
    Capability(
        name="primary compaction refresh", row="K02",
        claude_code=_registrations("SessionStart", "compact") | _registrations("PostCompact"),
        codex_event="PostCompact",
    ),
    Capability(
        name="scheduled compaction", row="K06",
        claude_code=frozenset(),
        exclusion="The compact_when_idle mod tool has no Codex counterpart; the user types /compact.",
    ),
)

EXCLUDED_ROWS: FrozenSet[str] = frozenset({"B05", "T09", "D12", "D18", "K06", "A02"})
