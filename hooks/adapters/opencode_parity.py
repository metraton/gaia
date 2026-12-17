"""How OpenCode 2 answers for each Gaia capability a Claude Code hook registration carries.

A capability is transported when it names the OpenCode 2 hook that carries it
today, excluded when it states why OpenCode needs no counterpart, and a gap
otherwise; a gap names the hook planned to carry it. ``tests/hooks/adapters/test_host_parity_alarm.py``
reads Claude Code's registrations from ``build/gaia.manifest.json`` and the
hooks ``opencode/index.ts`` registers, and fails on a transport the plugin does
not register, a hook OpenCode 2 does not offer, or a gap that ``PENDING_GAPS``
does not assign to the task that closes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple

Registration = Tuple[str, str]


@dataclass(frozen=True)
class Capability:
    """A Gaia capability, the Claude Code registrations that carry it, and OpenCode's answer.

    A registration is ``(event, matcher token)``; an event registered with no
    matcher has the empty token.
    """

    name: str
    claude_code: FrozenSet[Registration]
    opencode_hook: Optional[str] = None
    planned_hook: Optional[str] = None
    exclusion: Optional[str] = None

    @property
    def is_gap(self) -> bool:
        return not self.opencode_hook and not self.exclusion


# The hooks OpenCode 2.6.1 offers a plugin, as ``<namespace>.<name>`` for
# ``ctx.<namespace>.hook("<name>")``, measured in the plan 107 task 1 map.
OPENCODE_HOOKS: FrozenSet[str] = frozenset({
    "session.prompt",
    "session.compaction",
    "session.experimental.idle",
    "session.fork",
    "tool.execute.before",
    "tool.execute.after",
    "shell.create.before",
})


def _registrations(event: str, *tokens: str) -> FrozenSet[Registration]:
    return frozenset((event, token) for token in (tokens or ("",)))


_SESSION_SOURCES = ("startup", "resume", "clear", "compact", "fork")

# The PreToolUse matcher in build/gaia.manifest.json that sends Bash, PowerShell, Monitor, MCP and
# unknown tools to the hook. It must be the same string as the manifest, or this registration goes
# unclaimed. The tools it excludes either have their own entry or carry no command.
COMMAND_GATE_MATCHER = (
    "^(?!Agent$)(?!Artifact$)(?!AskUserQuestion$)(?!CronCreate$)(?!CronDelete$)(?!CronList$)"
    "(?!Edit$)(?!EndConversation$)(?!EnterPlanMode$)(?!EnterWorktree$)(?!ExitPlanMode$)"
    "(?!ExitWorktree$)(?!Glob$)(?!Grep$)(?!ListAgents$)(?!ListMcpResourcesTool$)(?!LSP$)"
    "(?!NotebookEdit$)(?!PushNotification$)(?!Read$)(?!ReadMcpResourceTool$)(?!ReportFindings$)"
    "(?!ScheduleWakeup$)(?!SendFeedback$)(?!SendMessage$)(?!SendUserFile$)(?!ShareOnboardingGuide$)"
    "(?!Skill$)(?!SubagentHandback$)(?!Task$)(?!TaskCreate$)(?!TaskGet$)(?!TaskList$)(?!TaskOutput$)"
    "(?!TaskStop$)(?!TaskUpdate$)(?!TodoWrite$)(?!ToolSearch$)(?!WaitForMcpServers$)(?!WebFetch$)"
    "(?!WebSearch$)(?!Write$)"
)

CAPABILITIES: Tuple[Capability, ...] = (
    Capability(
        name="tool policy",
        claude_code=_registrations(
            "PreToolUse", COMMAND_GATE_MATCHER,
            "Read", "Edit", "Write", "Glob", "Grep", "NotebookEdit",
        ),
        planned_hook="tool.execute.before",
    ),
    Capability(
        name="web tool policy",
        claude_code=_registrations("PreToolUse", "WebSearch", "WebFetch"),
        planned_hook="tool.execute.before",
    ),
    Capability(
        name="dispatch kernel",
        claude_code=_registrations("PreToolUse", "Task", "Agent")
        | _registrations("SubagentStart", "*"),
        planned_hook="session.prompt",
    ),
    Capability(
        name="signature question",
        claude_code=_registrations("PreToolUse", "AskUserQuestion")
        | _registrations("PostToolUse", "AskUserQuestion"),
        planned_hook="tool.execute.before",
    ),
    Capability(
        name="post-tool audit",
        claude_code=_registrations("PostToolUse", "Bash", "PowerShell", "Monitor")
        | _registrations("PostToolUseFailure", "Bash", "PowerShell", "Monitor")
        | _registrations("PermissionDenied", "Bash", "PowerShell", "Monitor"),
        planned_hook="tool.execute.after",
    ),
    Capability(
        name="memory skill load",
        claude_code=_registrations("PostToolUse", "Skill"),
        planned_hook="tool.execute.after",
    ),
    Capability(
        name="child compaction kernel",
        claude_code=_registrations("PreCompact"),
        planned_hook="session.compaction",
    ),
    Capability(
        name="dispatch row close",
        claude_code=_registrations("SubagentStop", "*"),
        planned_hook="session.experimental.idle",
    ),
    Capability(
        name="SendMessage resume",
        claude_code=_registrations("PreToolUse", "SendMessage"),
        exclusion="OpenCode resumes a child session natively and has no SendMessage tool to validate.",
    ),
    Capability(
        name="TaskCompleted",
        claude_code=_registrations("TaskCompleted"),
        exclusion="Agent-teams event with no OpenCode counterpart; the Claude Code handler only passes through.",
    ),
    Capability(
        name="session birth block",
        claude_code=_registrations("SessionStart", "startup", "resume", "clear", "fork"),
        planned_hook="session.prompt",
    ),
    Capability(
        name="startup maintenance",
        claude_code=_registrations("SessionStart", *_SESSION_SOURCES),
        opencode_hook="session.prompt",
    ),
    Capability(
        name="session end and turn-end heartbeat",
        claude_code=_registrations("SessionEnd") | _registrations("Stop"),
        planned_hook="session.experimental.idle",
    ),
    Capability(
        name="per-message heartbeat and notifications",
        claude_code=_registrations("UserPromptSubmit"),
        planned_hook="session.prompt",
    ),
    Capability(
        name="primary compaction refresh",
        claude_code=_registrations("SessionStart", "compact") | _registrations("PostCompact"),
        planned_hook="session.compaction",
    ),
    Capability(
        name="contract summary after dispatch",
        claude_code=_registrations("PostToolUse", "Task"),
        planned_hook="tool.execute.after",
    ),
    Capability(
        name="session events digest",
        claude_code=_registrations("PreToolUse", "Task", "Agent")
        | _registrations("SubagentStart", "*"),
        planned_hook="session.prompt",
    ),
    Capability(
        name="SubagentStop gate and relay",
        claude_code=_registrations("SubagentStop", "*"),
        planned_hook="session.experimental.idle",
    ),
    Capability(
        name="skills at birth",
        claude_code=_registrations("SubagentStart", "*"),
        planned_hook="session.prompt",
    ),
)

# Every capability opencode/index.ts does not carry yet, with the plan task
# that closes it (plan 107, brief gaia-on-opencode-2).
_TASK_5 = "plan 107 task 5: main session lifecycle (birth, per-prompt lines, heartbeat, compaction, skill load)"
_TASK_6 = "plan 107 task 6: dispatch lifecycle (kernel, events digest, skills at birth, contract close)"
_TASK_7 = "plan 107 task 7: tool, shell, file and web gate, signature question, post-tool audit"

PENDING_GAPS: Dict[str, str] = {
    "session birth block": _TASK_5,
    "per-message heartbeat and notifications": _TASK_5,
    "session end and turn-end heartbeat": _TASK_5,
    "primary compaction refresh": _TASK_5,
    "child compaction kernel": _TASK_5,
    "memory skill load": _TASK_5,
    "dispatch kernel": _TASK_6,
    "session events digest": _TASK_6,
    "skills at birth": _TASK_6,
    "dispatch row close": _TASK_6,
    "SubagentStop gate and relay": _TASK_6,
    "contract summary after dispatch": _TASK_6,
    "tool policy": _TASK_7,
    "web tool policy": _TASK_7,
    "signature question": _TASK_7,
    "post-tool audit": _TASK_7,
}
