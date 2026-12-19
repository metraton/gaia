"""The Codex adapter: Codex 0.178.0 hook payloads and responses mirror Claude Code's, so this subclass declares only what differs.

`.codex/hooks.json` runs every entry with ``GAIA_HOST=codex`` (``hooks/codex_launch.sh``), which selects this adapter.
What `hooks/adapters/codex_parity.py` names per capability is the Codex hook that carries it; the tool names below are
the ones a code-mode session sends to PreToolUse, measured in plan 108 task 1.
"""

from __future__ import annotations

from typing import FrozenSet

from .claude_code import ClaudeCodeAdapter
from .tool_policy import PolicyVerdict
from .types import HookEvent, HookResponse, HostCapability, HostDistribution

HOST = "codex"

# Codex runs a nested exec_command as "Bash"; a collaboration tool arrives with its namespace flattened.
SHELL_TOOL = "Bash"
PATCH_TOOL = "apply_patch"
TOOL_NAMES: FrozenSet[str] = frozenset({
    SHELL_TOOL,
    PATCH_TOOL,
    "view_image",
    "collaborationspawn_agent",
    "collaborationwait_agent",
    "collaborationlist_agents",
    "collaborationfollowup_task",
    "request_user_input_async",
})
MCP_TOOL_PREFIX = "mcp__"

# A patch names its targets inside tool_input.command, which the shared write gate does not read yet.
PATCH_UNGATED = (
    "[CODEX_PATCH_UNGATED] Gaia does not check apply_patch targets on Codex yet, so the patch did not run. "
    "Make the change with a shell command Gaia can classify, or wait for the Codex patch gate."
)


def is_codex_tool(tool_name: str) -> bool:
    """Whether *tool_name* is one Codex 0.178.0 sends to PreToolUse: a listed tool or an ``mcp__<server>__<tool>`` call."""
    return tool_name in TOOL_NAMES or tool_name.startswith(MCP_TOOL_PREFIX)


class CodexAdapter(ClaudeCodeAdapter):
    """Claude Code's adapter with Codex's host name, distribution, capabilities and tool vocabulary.

    The payload is marked ``_gaia_host = "codex"``, which delegate mode reads to judge the main session with Codex's
    tool names. Codex has no native consent prompt that Gaia may answer and no updatedInput, so neither is declared.
    """

    PRIMARY_AGENT_TYPE = "codex-primary"
    HOST_NAME = HOST
    AGENT_ID_NAMES_SCRATCH = False

    _CAPABILITIES: FrozenSet[HostCapability] = frozenset({
        HostCapability.OUT_OF_BAND_APPROVAL,
        HostCapability.STRUCTURED_PERMISSION_DECISION,
        HostCapability.CONTEXT_INJECTION,
    })

    def parse_event(self, stdin_data: str) -> HookEvent:
        """Claude Code's parse, the payload marked as Codex's."""
        from modules.orchestrator.delegate_mode import CODEX_HOST, HOST_MARKER_KEY

        event = super().parse_event(stdin_data)
        event.payload[HOST_MARKER_KEY] = CODEX_HOST
        return event

    def detect_distribution(self) -> HostDistribution:
        """Codex has one channel: the installed folder's ``.codex/``, which names the package through its hook commands."""
        return HostDistribution(channel=HOST, root=None)

    def adapt_pre_tool_use(self, event: HookEvent) -> HookResponse:
        """Refuse a patch, whose targets go unchecked; every other call takes Claude Code's path."""
        if event.payload.get("tool_name") == PATCH_TOOL:
            return self._format_pre_tool_verdict(PolicyVerdict(decision="deny", reason=PATCH_UNGATED))
        return super().adapt_pre_tool_use(event)
