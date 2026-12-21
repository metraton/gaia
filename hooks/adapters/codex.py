"""The Codex adapter: Codex 0.178.0 hook payloads mirror Claude Code's; tool names measured in plan 108 task 1."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path
from typing import FrozenSet, List

from .claude_code import ClaudeCodeAdapter
from .tool_policy import PolicyVerdict, failure_verdict
from .types import HookEvent, HookResponse, HostCapability, HostDistribution, QualityResult, ToolResult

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
IMAGE_TOOL = "view_image"
MCP_TOOL_PREFIX = "mcp__"

_PATCH_TARGET = re.compile(r"(?m)^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$")
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
_INFO_FLAGS = frozenset({"--version", "-V", "--help", "-h"})
STDIN_LEFT_OPEN = (
    "[CODEX_STDIN] This command starts a shell or interpreter with no program, so it would wait on input "
    "Codex never sends, and it did not run. Name the program: a script file, -c or -e, or a heredoc."
)
PATCH_UNREAD = (
    "[CODEX_PATCH_UNREAD] This apply_patch names no file Gaia can read, so it did not run. "
    "Send the patch with its *** Add File, Update File or Delete File lines."
)


def is_codex_tool(tool_name: str) -> bool:
    """Whether *tool_name* is one Codex 0.178.0 sends to PreToolUse: a listed tool or an ``mcp__<server>__<tool>`` call."""
    return tool_name in TOOL_NAMES or tool_name.startswith(MCP_TOOL_PREFIX)


def _gated_here(tool_name: str) -> bool:
    return tool_name in (PATCH_TOOL, IMAGE_TOOL) or tool_name.startswith(MCP_TOOL_PREFIX)


def reads_stdin(command: str) -> bool:
    """Whether *command* starts a shell or interpreter naming no program, with no pipe, redirect or heredoc feeding it."""
    from modules.security.mutative_verbs import _argv_runs_unnamed_program
    from modules.tools.shell_parser import parse_command, shell_words

    if _PIPE.search(command):
        return False
    for component in parse_command(command):
        words = shell_words(component)
        if words and "<" not in component and not _INFO_FLAGS.intersection(words) \
                and _argv_runs_unnamed_program(tuple(words)):
            return True
    return False


IDENTITY_HEADING = "# Your identity: gaia-orchestrator"
_ORCHESTRATOR = Path(__file__).resolve().parents[2] / "agents" / "gaia-orchestrator.md"


def with_main_identity(context: str, source: str, identity_file: Path = _ORCHESTRATOR) -> str:
    """*context* behind the orchestrator's identity, which only the main session's SessionStart can carry; a resume replays it."""
    if not context or source == "resume":
        return context
    _, _, body = identity_file.read_text(encoding="utf-8").partition("\n---\n")
    return f"{IDENTITY_HEADING}\n\n{body.strip()}\n\n{context}"


def patch_targets(patch: str, cwd: str) -> List[str]:
    """Every file *patch* adds, updates, deletes or moves to, absolute against *cwd*."""
    return [os.path.join(cwd, target) for target in _PATCH_TARGET.findall(patch or "")]


class CodexAdapter(ClaudeCodeAdapter):
    """Claude Code's adapter; Codex has no consent prompt Gaia may answer and no updatedInput, so neither is declared."""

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

    def parse_post_tool_use(self, raw: dict) -> ToolResult:
        """Claude Code's parse, except a text tool_response: Codex's shell result, output with no exit status in it."""
        result = super().parse_post_tool_use(raw)
        response = raw.get("tool_response")
        if raw.get("hook_event_name") == "PostToolUse" and isinstance(response, str):
            return replace(result, output=response, exit_code=None)
        return result

    def format_quality_response(self, result: QualityResult) -> HookResponse:
        """An empty Stop answer: Codex's Stop output schema has no field for Gaia's quality result."""
        return HookResponse(output={}, exit_code=0)

    def adapt_pre_tool_use(self, event: HookEvent) -> HookResponse:
        """A patch, an image or an MCP call takes the shared policy here; every other call takes Claude Code's path."""
        tool_name = str(event.payload.get("tool_name") or "")
        if _gated_here(tool_name):
            verdict = self.pre_tool_verdict(event)
            return self._format_pre_tool_verdict(self._with_ceiling_notice(event, verdict))
        return super().adapt_pre_tool_use(event)

    def _decide_before_call(self, event: HookEvent) -> PolicyVerdict:
        """Delegate mode first, then a patch through the write gate per target and an image through the read guard."""
        payload = event.payload
        tool_name = str(payload.get("tool_name") or "")
        if tool_name == SHELL_TOOL:
            command = (payload.get("tool_input") or {}).get("command") if isinstance(payload.get("tool_input"), dict) else ""
            try:
                if isinstance(command, str) and reads_stdin(command):
                    return PolicyVerdict(decision="deny", reason=STDIN_LEFT_OPEN)
            except Exception as exc:
                return failure_verdict(exc)
        if not _gated_here(tool_name):
            return super()._decide_before_call(event)
        try:
            from modules.orchestrator.delegate_mode import check_delegate_mode

            delegated = check_delegate_mode(tool_name, payload)
            if delegated.blocked:
                return PolicyVerdict(decision="deny", reason=delegated.reason)
            tool_input = payload.get("tool_input") or {}
            if not isinstance(tool_input, dict):
                return PolicyVerdict(refusal="Error: Invalid parameters")
            if tool_name == PATCH_TOOL:
                return self._patch_verdict(payload, str(tool_input.get("command") or ""))
            if tool_name == IMAGE_TOOL:
                from modules.security.sensitive_read_guard import check_file_tool

                path = tool_input.get("path") or tool_input.get("file_path") or ""
                refusal = check_file_tool("Read", {"file_path": path}, cwd=payload.get("cwd") or None)
                return PolicyVerdict(decision="deny", reason=refusal) if refusal else PolicyVerdict()
            from .tool_policy import ungated_command_verdict

            return ungated_command_verdict(tool_name, tool_input)
        except Exception as exc:
            return failure_verdict(exc)

    def _patch_verdict(self, payload: dict, patch: str) -> PolicyVerdict:
        """The first write-gate verdict that stops a target, else the call runs with the first reminder it earned."""
        targets = patch_targets(patch, str(payload.get("cwd") or os.getcwd()))
        if not targets:
            return PolicyVerdict(decision="deny", reason=PATCH_UNREAD)
        agent_id = payload.get("agent_id", "")
        allowed = PolicyVerdict()
        for target in targets:
            verdict = self._write_edit_verdict(
                PATCH_TOOL, {"file_path": target}, session_id=payload.get("session_id", ""),
                is_subagent=bool(agent_id), agent_id=agent_id, agent_type=payload.get("agent_type", ""),
            )
            if verdict.refusal is not None or verdict.consent is not None or verdict.decision == "deny":
                return verdict
            if verdict.context and not allowed.context:
                allowed = PolicyVerdict(context=verdict.context)
        return allowed
