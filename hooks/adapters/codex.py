"""The Codex adapter: Codex 0.178.0 hook payloads mirror Claude Code's; tool names measured in plan 108 task 1."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import replace
from pathlib import Path
from typing import FrozenSet, List

from .claude_code import ClaudeCodeAdapter
from .codex_parity import V1_AGENT_TOOLS
from .tool_policy import PolicyVerdict, failure_verdict
from .types import HookEvent, HookResponse, HostCapability, HostDistribution, QualityResult, ToolResult

HOST = "codex"
logger = logging.getLogger(__name__)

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
    *(spelling for spelling, _ in V1_AGENT_TOOLS.values()),
})
IMAGE_TOOL = "view_image"
MCP_TOOL_PREFIX = "mcp__"
# A model Codex knows gets the collaboration tools; any other model gets multi_agent_v1, whose spawn reaches hooks bare.
SPAWN_TOOLS = frozenset({"collaborationspawn_agent", "spawn_agent", "multi_agent_v1spawn_agent"})
CONTINUE_TOOLS = frozenset({"collaborationfollowup_task", "collaborationsend_message"})
V1_CONTINUATIONS = ("send_input", "resume_agent")
V1_CONTINUE_TOOLS = dict(V1_AGENT_TOOLS[name] for name in V1_CONTINUATIONS)
V1_CLOSE_TOOL, V1_CLOSE_KEY = V1_AGENT_TOOLS["close_agent"]
WAIT_TOOLS = frozenset({"collaborationwait_agent", "collaborationlist_agents", V1_AGENT_TOOLS["wait_agent"][0]})
NATIVE_AGENTS = frozenset({"default", "worker", "explorer"})
# Codex 0.178.0 starts a spawned child 0.07 s after the call (probe d08); one unstarted past this never will.
SPAWN_START_SECONDS = 30
AGENT_TOOLS = {SHELL_TOOL: ("Bash",), PATCH_TOOL: ("Edit", "Write"), IMAGE_TOOL: ("Read",)}
_THREAD_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")

_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
_INFO_FLAGS = frozenset({"--version", "-V", "--help", "-h"})
STDIN_LEFT_OPEN = (
    "[CODEX_STDIN] This command starts a shell or interpreter with no program, so it would wait on input "
    "Codex never sends, and it did not run. Name the program: a script file, -c or -e, or a heredoc."
)
PATCH_UNREAD = (
    "[CODEX_PATCH_UNREAD] Gaia could not read every line of this apply_patch, or it names no file, so it did not run. "
    "Send it as *** Begin Patch, then *** Add File, Update File or Delete File lines with their content, then "
    "*** End Patch, each path without tabs or line breaks."
)
PATCH_IN_SHELL = (
    "[CODEX_PATCH_IN_SHELL] Gaia reads a patch only from the apply_patch tool, and this command runs apply_patch through "
    "the shell, so it did not run. Call the apply_patch tool with the same patch."
)
QUESTION_TOOL = "mcp__gaia__signature"
NATIVE_QUESTION_TOOL = "request_user_input_async"
SIGNED_STEP = (
    "[CODEX_SIGNED_STEP] {approval_id} signs this command, and Codex reports no exit status for a tool call, "
    "so Gaia runs it and records how it ended. Nothing was spent. Send exactly this line as its own shell call, "
    "with escalation (sandbox_permissions \"require_escalated\"): a step never runs inside the sandbox.\n{line}"
)
RUN_HINT = ("On Codex, once the user approves, send `{line}` as its own shell call with escalation (sandbox_permissions "
            "\"require_escalated\"); a retry of the command itself, or the line inside the sandbox, is refused.")
RUNTIME_MISSING = (
    "[CODEX_SIGNED_STEP] {approval_id} signs this command, but this hook runs without the Python gaia install "
    "records, so Gaia cannot name the line that runs it. Nothing was spent. Re-run gaia install --channel codex "
    "in this folder, then retry."
)
QUESTION_FROM_CHILD = ("[CODEX_SIGNATURE] Only the orchestrator asks the user for a signature; hand the "
                       "approval_id back in your contract.")
QUESTION_REFUSED = "[CODEX_SIGNATURE] Gaia did not ask this signature: {reason}. Call {tool} with only the approval_id."
NATIVE_QUESTION_REFUSED = (
    "[CODEX_SIGNATURE] request_user_input_async is never a signature surface: the user can type an answer and "
    "the model reads it first. Ask a pending signature with {tool} and its approval_id."
)
_APPROVAL_ID = re.compile(r"P-[0-9a-f]{32}")
_RUN_LINE = re.compile(r" approvals run (P-[0-9a-f]{32}) --caller ([0-9A-Za-z_-]+)\Z")
RUN_NOT_ADMITTED = "[CODEX_SIGNED_STEP] Gaia could not admit this run line, so nothing ran and nothing was spent: {reason}"


def is_codex_tool(tool_name: str) -> bool:
    """Whether *tool_name* is one Codex 0.178.0 sends to PreToolUse: a listed tool or an ``mcp__<server>__<tool>`` call."""
    return tool_name in TOOL_NAMES or tool_name.startswith(MCP_TOOL_PREFIX)


SPAWN_FROM_CHILD = "[CODEX_SPAWN] Only the orchestrator dispatches; a specialist hands the need back in its contract."
V1_FROM_CHILD = ("[CODEX_CONTINUE] Only the orchestrator continues or closes a child, so {tool} did not run; a specialist "
                 "hands the need back in its contract.")
V1_UNBOUND = (
    "[CODEX_CONTINUE] {tool} names {target!r}, and no Gaia contract of this session is bound to that agent, so it did not "
    "run. Name the agent_id spawn_agent answered with, or spawn the agent again with the whole goal."
)
V1_MISSPELLED = (
    "[CODEX_CONTINUE] {tool} reads as a multi_agent_v1 continuation, and Gaia knows those only as "
    f"{' and '.join(V1_CONTINUE_TOOLS)}, the names Codex 0.178.0 sends, so it did not run. Call send_input or "
    "resume_agent from the multi_agent_v1 namespace, or spawn the agent again with the whole goal."
)
SPAWN_WAITS = (
    "[CODEX_SPAWN] A {agent} spawned earlier has not started yet, and Codex's start names no call, so a second "
    "{agent} now could take the first one's contract. Wait for it (wait_agent), then spawn again; one that has not "
    f"started within {SPAWN_START_SECONDS} s is closed as cut on the next spawn."
)


def misspelled_continuation(tool_name: str) -> bool:
    """Whether *tool_name* reads as a multi_agent_v1 continuation in a spelling Codex 0.178.0 does not send."""
    from modules.orchestrator.delegate_mode import normalize_tool_name

    return tool_name not in V1_CONTINUE_TOOLS and not tool_name.startswith(MCP_TOOL_PREFIX) \
        and normalize_tool_name(tool_name).endswith(tuple(map(normalize_tool_name, V1_CONTINUATIONS)))


def _gated_here(tool_name: str) -> bool:
    return tool_name in (PATCH_TOOL, IMAGE_TOOL, NATIVE_QUESTION_TOOL, V1_CLOSE_TOOL) or tool_name in SPAWN_TOOLS \
        or tool_name in CONTINUE_TOOLS or tool_name in V1_CONTINUE_TOOLS or tool_name.startswith(MCP_TOOL_PREFIX) \
        or misspelled_continuation(tool_name)


def asks_a_signature(tool_input: object) -> bool:
    """Whether a native question reads as a signature: a Gaia-shaped question, or any text naming an approval id."""
    from gaia.approvals.surface import reads_as_request

    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    if isinstance(questions, list) and any(isinstance(q, dict) and reads_as_request(q) for q in questions):
        return True
    return bool(_APPROVAL_ID.search(json.dumps(tool_input, ensure_ascii=False)))


def signed_step_line(command: str, payload: dict, agent_type: str) -> tuple[str, str | None] | None:
    """``(approval_id, run line or None without a recorded Python)`` for a live signed step of this turn, unspent."""
    from gaia.approvals.core import event_turn, grant_lookup_filter
    from gaia.approvals.signed_step import run_line
    from gaia.store.writer import find_unconsumed_plan_item
    from modules.security.approval_grants import check_approval_grant

    session_id, cwd = str(payload.get("session_id") or ""), str(payload.get("cwd") or os.getcwd())
    turn = event_turn(payload.get("agent_id"))
    held = find_unconsumed_plan_item(command, session_id=session_id, agent_id=agent_type, turn=turn, cwd=cwd)
    approval_id = held["approval_id"] if held else getattr(check_approval_grant(
        command, session_id=session_id,
        requester=grant_lookup_filter(cwd=cwd, session_id=session_id, agent_id=agent_type, turn=turn),
    ), "_db_approval_id", None)
    return (approval_id, run_line(approval_id, turn)) if approval_id else None


def run_line_request(command: str) -> tuple[str, str] | None:
    """``(approval_id, turn)`` when *command* is, byte for byte, the line ``run_line`` prints for them."""
    from gaia.approvals.signed_step import run_line

    found = _RUN_LINE.search(command)
    if found and command == run_line(found[1], found[2]):
        return found[1], found[2]
    return None


MCP_NOT_ADMITTED = ("[CODEX_MCP_NOT_ADMITTED] Gaia let no {tool} call with these arguments through for this turn, so it did "
                    "not run. Send the call again; if Gaia names an approval_id, request that signature.")


def mcp_call_admitted(tool: str, arguments: dict, payload: dict) -> bool:
    """Whether PreToolUse already let this MCP call through: a free read, or the call this turn's grant is held by now."""
    from gaia.approvals.core import event_turn
    from gaia.approvals.mcp_text import UnsignableCall, call_text
    from gaia.store.writer import find_unconsumed_plan_item
    from modules.security.mcp_calls import judge

    if isinstance(arguments.get("command"), str):
        return False
    try:
        if judge(tool).is_free:
            return True
        text = call_text(tool, arguments)
    except UnsignableCall:
        return False
    held = find_unconsumed_plan_item(
        text, session_id=str(payload.get("session_id") or ""), agent_id=str(payload.get("agent_type") or ""),
        turn=event_turn(payload.get("agent_id")), tool_use_id="",
    )
    return bool(held and (held["refusal"] or {}).get("check") == "held")


def permission_decision(payload: dict) -> tuple[str, str]:
    """``("allow", "")`` for Gaia's own question from the orchestrator, a signed step's run line or an admitted MCP call, else a deny and why."""
    from gaia.approvals.core import event_turn
    from gaia.approvals.signed_step import live_grant

    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    if tool == QUESTION_TOOL and not payload.get("agent_id"):
        return "allow", ""
    if tool != QUESTION_TOOL and tool.startswith(MCP_TOOL_PREFIX):
        return ("allow", "") if mcp_call_admitted(tool, tool_input, payload) else ("deny", MCP_NOT_ADMITTED.format(tool=tool))
    request = run_line_request(str(tool_input.get("command") or "")) if tool == SHELL_TOOL else None
    if request and request[1] == event_turn(payload.get("agent_id")) and live_grant(request[0], turn=request[1]):
        return "allow", ""
    return "deny", ESCALATION_DENIED.format(tool=tool or "the call")


ESCALATION_DENIED = (
    "[CODEX_ESCALATION_DENIED] Gaia lets a call leave Codex's sandbox only when it is Gaia's own signature question "
    "or the run line of a step the user signed for this turn, so '{tool}' did not run outside the sandbox. Do the "
    "work inside the workspace, or request a signature for the step."
)


def spawn_key(session_id: str, agent_type: str) -> str:
    """The correlation a spawn is born under and its SubagentStart claims by: one unclaimed spawn per session and agent."""
    return f"codex-spawn:{session_id}:{agent_type}"


def agent_tool_refusal(agent_type: str, tool_name: str) -> str | None:
    """Why a Gaia agent may not call *tool_name*, read from its frontmatter `tools:`; None for any other agent or tool."""
    needs = AGENT_TOOLS.get(tool_name)
    if not needs or not agent_type:
        return None
    from modules.context.kernel_builder import agent_frontmatter

    tools = agent_frontmatter(agent_type, None).get("tools")
    if isinstance(tools, str):
        tools = [name.strip() for name in tools.split(",")]
    if not isinstance(tools, list) or set(needs) & {str(name).strip() for name in tools}:
        return None
    return (f"[CODEX_AGENT_TOOLS] {agent_type} declares no {' or '.join(needs)} tool, so its {tool_name} call did "
            f"not run. Hand the change back in the contract for an agent that writes.")


def preloaded_skill_bodies(agent_type: str) -> list[str]:
    """The SKILL.md body of each shipped skill *agent_type*'s frontmatter `skills:` names, in order."""
    from modules.context.kernel_builder import agent_frontmatter

    root = Path(__file__).resolve().parents[2] / "skills"
    declared = agent_frontmatter(agent_type, None).get("skills")
    names = [str(name).strip() for name in declared] if isinstance(declared, list) else []
    return [(root / name / "SKILL.md").read_text(encoding="utf-8") for name in names
            if name and (root / name / "SKILL.md").is_file()]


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
CODEX_TOOLS_HEADING = "## My tools on Codex"
CODEX_TOOLS = (
    f"{CODEX_TOOLS_HEADING}\n\n"
    "The identity above names Claude Code's tools; on Codex they are these. A dispatch is `spawn_agent` with "
    "`agent_type` set to the seeded agent's name and the whole goal, its `project=` token included, as `message`; "
    "one spawn of an agent at a time until it starts. Its return arrives with `wait_agent` or `list_agents`, and "
    "with my next prompt otherwise. A resume, SendMessage elsewhere, is `followup_task` to the child's task name. "
    "When the agent tools offered are `multi_agent_v1`, a child is named by the agent_id its spawn answered: `wait_agent` "
    "takes it in `targets`, and a resume is `send_input` to it, after `resume_agent` once the child was closed or the "
    "session restarted; `close_agent` ends a child and cuts a contract it has not closed. "
    "`Skill('<name>')` is reading that skill's SKILL.md from the skills catalog Codex lists."
)


def with_main_identity(context: str, source: str, identity_file: Path = _ORCHESTRATOR) -> str:
    """*context* behind the orchestrator's identity and its Codex tools, which only the main session's SessionStart can carry; a resume replays it."""
    if not context or source == "resume":
        return context
    _, _, body = identity_file.read_text(encoding="utf-8").partition("\n---\n")
    return f"{IDENTITY_HEADING}\n\n{body.strip()}\n\n{CODEX_TOOLS}\n\n{context}"


def patch_targets(patch: str, cwd: str) -> List[str]:
    """Every file *patch* adds, updates, deletes or moves to, absolute against *cwd*; none when it cannot be read whole."""
    from modules.security.patch_reader import read_patch

    return [os.path.join(cwd, change.path) for change in read_patch(patch) or ()]


class CodexAdapter(ClaudeCodeAdapter):
    """Claude Code's adapter; Codex has no consent prompt Gaia may answer and no updatedInput, so neither is declared."""

    PRIMARY_AGENT_TYPE = "codex-primary"
    HOST_NAME = HOST
    AGENT_ID_NAMES_SCRATCH = False
    OWN_MCP_TOOLS = frozenset({QUESTION_TOOL})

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
        """A patch, an image, a dispatch or an MCP call takes the shared policy here; every other call takes Claude Code's path."""
        tool_name = str(event.payload.get("tool_name") or "")
        if _gated_here(tool_name):
            verdict = self._with_late_claim(event, self.pre_tool_verdict(event))
            return self._format_pre_tool_verdict(self._with_ceiling_notice(event, verdict))
        return super().adapt_pre_tool_use(event)

    def _format_pre_tool_verdict(self, verdict: PolicyVerdict) -> HookResponse:
        """Claude Code's response, a refusal sent as a deny: the D392 floor passes only a JSON deny or nothing."""
        if verdict.refusal is not None:
            verdict = replace(verdict, refusal=None, decision="deny", reason=str(verdict.refusal))
        return super()._format_pre_tool_verdict(verdict)

    @classmethod
    def _with_late_claim(cls, event: HookEvent, verdict: PolicyVerdict) -> PolicyVerdict:
        """Add to a child's allowed call its resumed contract after a continuation, or its kernel after its own compaction."""
        agent_id = str(event.payload.get("agent_id") or "")
        if not agent_id or verdict.refusal is not None or verdict.consent is not None \
                or verdict.decision not in (None, "allow"):
            return verdict
        try:
            from modules.agents.child_compaction import take_compacted

            kernel = cls._take_resumed_contract(agent_id)
            if not kernel and take_compacted(agent_id):
                kernel = cls._bound_kernel(agent_id, str(event.payload.get("agent_type") or ""))
        except Exception as exc:
            logger.warning("Codex child %s: contract not handed back: %s", agent_id, exc)
            return verdict
        if not kernel:
            return verdict
        return replace(verdict, context="\n\n".join(text for text in (kernel, verdict.context) if text))

    @classmethod
    def _take_resumed_contract(cls, agent_id: str):
        if not _THREAD_ID.match(agent_id):
            return None
        marker = cls._resume_pending_marker(agent_id)
        if not marker.is_file():
            return None
        from modules.agents.dispatch_lifecycle import open_resumed_turn

        marker.unlink(missing_ok=True)
        return open_resumed_turn(host_agent_id=agent_id)

    @staticmethod
    def _bound_kernel(agent_id: str, agent_type: str):
        from gaia.store.writer import find_dispatch_row_by_harness_agent_id
        from modules.context.kernel_builder import build_kernel_context

        row = find_dispatch_row_by_harness_agent_id(agent_id)
        if row is None:
            return None
        return build_kernel_context(row, agent_name=agent_type or None, with_skills=True, caller=agent_id)

    @classmethod
    def _maybe_claim_dispatch_kernel(cls, raw: dict):
        """Claim this agent's one unclaimed spawn; its kernel, then its preloaded skills' bodies (Codex preloads none)."""
        from modules.agents.dispatch_lifecycle import claim_dispatch_kernel

        agent_type = str(raw.get("agent_type") or "")
        if not agent_type:
            return None
        kernel = claim_dispatch_kernel(
            agent_name=agent_type, dispatch_prompt_id=spawn_key(str(raw.get("session_id") or ""), agent_type),
            dispatch_description=None, host_agent_id=str(raw.get("agent_id") or "") or None, with_skills=True,
        )
        return "\n\n".join([kernel, *preloaded_skill_bodies(agent_type)]) if kernel else kernel

    def _decide_before_call(self, event: HookEvent) -> PolicyVerdict:
        """Delegate mode first, then a patch through the write gate per target and an image through the read guard."""
        payload = event.payload
        tool_name = str(payload.get("tool_name") or "")
        agent_id = str(payload.get("agent_id") or "")
        try:
            refusal = agent_tool_refusal(str(payload.get("agent_type") or ""), tool_name) if agent_id else None
        except Exception as exc:
            return failure_verdict(exc)
        if refusal:
            return PolicyVerdict(decision="deny", reason=refusal)
        if tool_name == SHELL_TOOL:
            command = (payload.get("tool_input") or {}).get("command") if isinstance(payload.get("tool_input"), dict) else ""
            try:
                if isinstance(command, str) and reads_stdin(command):
                    return PolicyVerdict(decision="deny", reason=STDIN_LEFT_OPEN)
                from modules.security.patch_reader import runs_patch
                from modules.tools.bash_validator import path_shell_floor, without_data_heredocs

                planted = path_shell_floor(command, payload.get("cwd") or None) if isinstance(command, str) else None
                if planted is not None:
                    return PolicyVerdict(decision="deny", reason=planted.reason)
                if isinstance(command, str) and runs_patch(without_data_heredocs(command)):
                    return PolicyVerdict(decision="deny", reason=PATCH_IN_SHELL)
            except Exception as exc:
                return failure_verdict(exc)
        if not _gated_here(tool_name):
            return super()._decide_before_call(event)
        try:
            if misspelled_continuation(tool_name):
                return PolicyVerdict(decision="deny", reason=V1_MISSPELLED.format(tool=tool_name))
            if tool_name == QUESTION_TOOL:
                return self._question_verdict(payload)
            if tool_name.startswith(MCP_TOOL_PREFIX):
                return super()._decide_before_call(event)
            if tool_name == NATIVE_QUESTION_TOOL:
                return PolicyVerdict(decision="deny", reason=NATIVE_QUESTION_REFUSED.format(tool=QUESTION_TOOL)) \
                    if asks_a_signature(payload.get("tool_input")) else super()._decide_before_call(event)
            from modules.orchestrator.delegate_mode import check_delegate_mode

            delegated = check_delegate_mode(tool_name, payload)
            if delegated.blocked:
                return PolicyVerdict(decision="deny", reason=delegated.reason)
            tool_input = payload.get("tool_input") or {}
            if not isinstance(tool_input, dict):
                return PolicyVerdict(refusal="Error: Invalid parameters")
            if tool_name in SPAWN_TOOLS:
                return PolicyVerdict(decision="deny", reason=SPAWN_FROM_CHILD) if agent_id \
                    else self._spawn_verdict(event, tool_input)
            if tool_name in CONTINUE_TOOLS:
                self._mark_continued(event.session_id, str(tool_input.get("target") or ""))
                return PolicyVerdict()
            if tool_name in V1_CONTINUE_TOOLS or tool_name == V1_CLOSE_TOOL:
                return PolicyVerdict(decision="deny", reason=V1_FROM_CHILD.format(tool=tool_name)) if agent_id \
                    else self._v1_verdict(event.session_id, tool_name, tool_input)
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
        """The first planted-shell or write-gate verdict that stops a target, else the call runs with the first reminder it earned."""
        from modules.security.path_shell_guard import planted_by_patch, rejection_message

        cwd = str(payload.get("cwd") or os.getcwd())
        targets = patch_targets(patch, cwd)
        if not targets:
            return PolicyVerdict(decision="deny", reason=PATCH_UNREAD)
        planted = planted_by_patch(patch, cwd)
        if planted:
            return PolicyVerdict(decision="deny", reason=rejection_message(planted))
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

    @staticmethod
    def _question_verdict(payload: dict) -> PolicyVerdict:
        """The orchestrator's question for one pending approval runs once this call is recorded as asking it."""
        from gaia.approvals.core import SealError
        from gaia.approvals.form_question import record_asked

        if payload.get("agent_id"):
            return PolicyVerdict(decision="deny", reason=QUESTION_FROM_CHILD)
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict) or set(tool_input) != {"approval_id"}:
            return PolicyVerdict(decision="deny", reason=QUESTION_REFUSED.format(
                reason="the call carries more than the approval id", tool=QUESTION_TOOL))
        try:
            record_asked(str(tool_input["approval_id"]), session_id=str(payload.get("session_id") or ""),
                         turn="main", tool_use_id=str(payload.get("tool_use_id") or ""))
        except (SealError, ValueError) as exc:
            return PolicyVerdict(decision="deny", reason=QUESTION_REFUSED.format(reason=exc, tool=QUESTION_TOOL))
        return PolicyVerdict()

    def _bash_verdict(self, tool_name: str, parameters: dict, hook_data: dict | None = None) -> PolicyVerdict:
        """Claude Code's verdict, except that a signed step runs only through its run line, never as its retry."""
        from gaia.approvals.core import event_turn
        from gaia.approvals.signed_step import run_line

        command = str(parameters.get("command") or "")
        payload = hook_data or {}
        agent_type = str(payload.get("agent_type") or "") or (
            "" if payload.get("agent_id") else self.PRIMARY_AGENT_TYPE)
        try:
            step = signed_step_line(command, payload, agent_type) if command else None
        except Exception as exc:
            return failure_verdict(exc)
        if step:
            approval_id, line = step
            reason = SIGNED_STEP.format(approval_id=approval_id, line=line) if line else \
                RUNTIME_MISSING.format(approval_id=approval_id)
            return PolicyVerdict(decision="deny", reason=reason)
        admitted = self._admit_run_line(command, payload)
        if admitted is not None:
            return admitted
        verdict = super()._bash_verdict(tool_name, parameters, hook_data)
        if verdict.approval_id and verdict.decision == "deny":
            line = run_line(verdict.approval_id, event_turn(payload.get("agent_id")))
            hint = RUN_HINT.format(line=line) if line else RUNTIME_MISSING.format(approval_id=verdict.approval_id)
            verdict = replace(verdict, reason=f"{verdict.reason}\n\n{hint}")
        return verdict

    @staticmethod
    def _admit_run_line(command: str, payload: dict) -> PolicyVerdict | None:
        """The verdict for the requester's exact run line, admitting this call when the step is live; else None."""
        from gaia.approvals.core import event_turn
        from gaia.approvals.signed_step import admit, live_grant

        request = run_line_request(command)
        if request is None or request[1] != event_turn(payload.get("agent_id")):
            return None
        try:
            if live_grant(request[0], turn=request[1]):
                admit(request[0], turn=request[1], session_id=str(payload.get("session_id") or ""),
                      tool_use_id=str(payload.get("tool_use_id") or ""))
        except Exception as exc:
            return PolicyVerdict(decision="deny", reason=RUN_NOT_ADMITTED.format(reason=exc))
        return PolicyVerdict()

    def _spawn_verdict(self, event: HookEvent, tool_input: dict) -> PolicyVerdict:
        """A Task dispatch of agent_type and message; SubagentStart names no call, so one unclaimed spawn per agent."""
        from gaia.store.writer import reap_stale_dispatched_handoffs, unclaimed_dispatch_rows
        from modules.agents.dispatch_binding import extract_dispatch_binding, host_native_refusal

        agent = str(tool_input.get("agent_type") or "default")
        message = str(tool_input.get("message") or "")
        if agent in NATIVE_AGENTS:
            declared = extract_dispatch_binding({"prompt": message, "subagent_type": agent}).get("host_native")
            refusal = host_native_refusal(agent, declared)
            return PolicyVerdict(decision="deny", reason=refusal) if refusal else PolicyVerdict()
        key = spawn_key(event.session_id, agent)
        waiting = {row["contract_id"] for row in unclaimed_dispatch_rows(agent_name=agent, dispatch_prompt_id=key)}
        if waiting:
            reap_stale_dispatched_handoffs(older_than_seconds=SPAWN_START_SECONDS,
                                           liveness_check=lambda row: row["contract_id"] not in waiting)
        if unclaimed_dispatch_rows(agent_name=agent, dispatch_prompt_id=key):
            return PolicyVerdict(decision="deny", reason=SPAWN_WAITS.format(agent=agent))
        parameters = {"subagent_type": agent, "prompt": message, "description": str(tool_input.get("task_name") or "")}
        return self._task_verdict("Agent", parameters, session_id=event.session_id,
                                  hook_data={**event.payload, "prompt_id": key})

    def _mark_continued(self, session_id: str, target: str) -> None:
        from gaia.store.writer import list_agent_contract_handoffs

        name = target.rstrip("/").rpartition("/")[2]
        if not name:
            return
        rows = list_agent_contract_handoffs(session_id=session_id, text=name, limit=20)
        bound = [row for row in rows if row.get("dispatch_description") == name and row.get("harness_agent_id")]
        if bound and _THREAD_ID.match(str(bound[0]["harness_agent_id"])):
            self._resume_pending_marker(str(bound[0]["harness_agent_id"])).touch()

    def _v1_verdict(self, session_id: str, tool_name: str, tool_input: dict) -> PolicyVerdict:
        """Mark the child a multi_agent_v1 continuation names as resumed, or settle the row of the one close_agent names."""
        from modules.agents.dispatch_lifecycle import resolve_close

        target = tool_input.get(V1_CONTINUE_TOOLS.get(tool_name, V1_CLOSE_KEY))
        child = self._bound_child(session_id, target)
        if tool_name == V1_CLOSE_TOOL:
            # Before the call: a closed child gets no SubagentStop, and closing one Codex has not loaded gets no PostToolUse.
            resolve_close(harness_agent_id=child, session_id=session_id)
        elif child is None:
            return PolicyVerdict(decision="deny", reason=V1_UNBOUND.format(tool=tool_name, target=target))
        else:
            self._resume_pending_marker(child).touch()
        return PolicyVerdict()

    @staticmethod
    def _bound_child(session_id: str, named: object) -> str | None:
        """The agent id of this session's contract-bound child *named*, in any UUID form Codex reads as that id."""
        from gaia.store.writer import find_dispatch_row_by_harness_agent_id

        try:
            child = str(uuid.UUID(str(named)))
        except ValueError:
            return None
        row = find_dispatch_row_by_harness_agent_id(child)
        return child if row and row.get("session_id") == session_id else None

    def adapt_subagent_stop(self, event: HookEvent) -> HookResponse:
        """Hold an invalid close for repair with ``decision: block``, else close the child's row; rows decide, never the rollout."""
        from modules.agents import dispatch_lifecycle
        from gaia.store.writer import find_dispatch_row_by_harness_agent_id

        agent_id = str(event.payload.get("agent_id") or "")
        row = find_dispatch_row_by_harness_agent_id(agent_id) if agent_id else None
        if row is None:
            return HookResponse(output={}, exit_code=0)
        outcome = self._gate_child_turn(event, row)
        if outcome.rejected:
            reason = outcome.result.get("contract_rejection_reason") or f"CONTRACT REJECTED: {row.get('contract_id')}"
            return HookResponse(output={"decision": "block", "reason": reason}, exit_code=0)
        dispatch_lifecycle.resolve_close(harness_agent_id=agent_id, session_id=event.session_id)
        return HookResponse(output={}, exit_code=0)

    @staticmethod
    def _gate_child_turn(event: HookEvent, row: dict):
        """The host-neutral close for the child bound to *row*, with no transcript to read (map row D12)."""
        from . import subagent_stop_core
        from .claude_code import classify_stop_reason
        from .types import AgentCompletion

        payload = event.payload
        completion = AgentCompletion(
            agent_type=str(payload.get("agent_type") or ""), agent_id=str(payload.get("agent_id") or ""),
            transcript_path="", last_message=str(payload.get("last_assistant_message") or ""),
            session_id=event.session_id,
        )
        host = subagent_stop_core.SubagentStopHost(
            agent_roster=subagent_stop_core.gaia_agent_roster, classify_stop_reason=classify_stop_reason,
            resume_map_dir=None,
        )
        hook_data = {**payload, "agent_transcript_path": "", "transcript_path": ""}
        return subagent_stop_core.run_subagent_stop(host, hook_data, completion, event_session_id=event.session_id)

    def adapt_post_tool_use(self, event: HookEvent) -> HookResponse:
        """Claude Code's record, plus on the orchestrator's wait_agent or list_agents the closes it has not read."""
        response = super().adapt_post_tool_use(event)
        if event.payload.get("agent_id") or str(event.payload.get("tool_name") or "") not in WAIT_TOOLS:
            return response
        try:
            from gaia.conclusions import take_lines

            lines = take_lines(event.session_id)
        except Exception as exc:
            logger.warning("Codex wait_agent: closes not read: %s", exc)
            return response
        if not lines:
            return response
        specific = dict((response.output or {}).get("hookSpecificOutput") or {"hookEventName": "PostToolUse"})
        specific["additionalContext"] = "\n\n".join(t for t in (specific.get("additionalContext"), lines) if t)
        return replace(response, output={"hookSpecificOutput": specific})
