"""Per Claude Code hook capability, the Codex event that carries it or why none does; plan 108 tasks 7-10 build the rest."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple

from .opencode_parity import COMMAND_GATE_MATCHER, Registration

# The hook events Codex 0.178.0 fires, measured in plan 108 task 1.
CODEX_EVENTS: FrozenSet[str] = frozenset({
    "SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
    "Stop", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
})

# multi_agent_v1, which a model outside Codex's catalog gets: each tool's hook spelling and the input key naming the child.
V1_AGENT_TOOLS: Dict[str, Tuple[str, Optional[str]]] = {
    "spawn_agent": ("spawn_agent", None),
    "wait_agent": ("multi_agent_v1wait_agent", "targets"),
    "send_input": ("multi_agent_v1send_input", "target"),
    "resume_agent": ("multi_agent_v1resume_agent", "id"),
    "close_agent": ("multi_agent_v1close_agent", "target"),
}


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
        name="MCP signature close", row="T10",
        claude_code=_registrations("PostToolUse", "mcp__.*"),
        codex_event="PostToolUse",
    ),
    Capability(
        name="failed or refused MCP call", row="T10",
        claude_code=_registrations("PostToolUseFailure", "mcp__.*") | _registrations("PermissionDenied", "mcp__.*"),
        exclusion="Codex 0.178.0 fires no event for an MCP result with isError or a refused prompt, so the signature stays "
                  "spent with its outcome unknown and the next call is told to read the server first.",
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
        exclusion="Codex has no skill tool and its main session's shell is the gaia lane, so no load can be seen; "
                  "on Codex the memory-skill guard is lifted and the human-register reminder is not shown "
                  "(memory_skill_guard.skill_loads_observable).",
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

EXCLUDED_ROWS: FrozenSet[str] = frozenset({"B05", "T09", "T10", "D12", "D15", "D18", "K06", "A02"})
