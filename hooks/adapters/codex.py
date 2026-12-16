"""Local Codex hook protocol. No chat or tool response can grant consent."""

import json
import re

from .base import HookAdapter
from .tool_policy import ToolPolicy
from .types import (
    BootstrapResult,
    ContextResult,
    HookEvent,
    HookEventType,
    HookResponse,
    HostCapability,
    HostDistribution,
    ToolResult,
)

NOTICE = "Gaia Codex preview. Protected actions stay blocked. Never infer consent from chat or memory."
# PowerShell is reported as Bash. Until the host can attest to consent, only
# simple observations can pass, even if the shared shell policy is silent.
OBSERVATION = re.compile(
    r"(?:Get-Location|Get-ChildItem|Get-Item [a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*|pwd|ls|git status --short)"
)


def deny(reason, approval_id=None):
    return HookResponse(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": str(reason or NOTICE),
            }
        },
        approval_id=approval_id,
    )


def context(name, message):
    if not message:
        return HookResponse({})
    return HookResponse({"hookSpecificOutput": {"hookEventName": name, "additionalContext": message}})


class CodexAdapter(ToolPolicy, HookAdapter):
    HOST_NAME = "codex"
    PRIMARY_AGENT_TYPE = "codex-primary"

    def detect_distribution(self):
        return HostDistribution("project")

    def capabilities(self):
        return frozenset({HostCapability.STRUCTURED_PERMISSION_DECISION, HostCapability.CONTEXT_INJECTION})

    def parse_event(self, stdin_data):
        raw = json.loads(stdin_data)
        if not isinstance(raw, dict) or not isinstance(raw.get("session_id"), str) or not raw["session_id"]:
            raise ValueError("Missing Codex session")
        kind = HookEventType(raw.get("hook_event_name"))
        raw["_gaia_host"] = "codex"
        if kind in (HookEventType.PRE_TOOL_USE, HookEventType.POST_TOOL_USE):
            for key in ("tool_use_id", "tool_name", "cwd", "turn_id"):
                if not isinstance(raw.get(key), str) or not raw[key].strip():
                    raise ValueError(f"Missing {key}")
            args = raw.get("tool_input")
            if not isinstance(args, dict):
                raise ValueError("Invalid tool input")
            if raw["tool_name"] == "exec_command":
                raw["tool_name"] = "Bash"
                raw["tool_input"] = {**args, "command": args.get("cmd")}
            name = raw["tool_name"]
            if name in {"followup_task", "list_agents", "wait_agent", "interrupt_agent", "send_message"}:
                raw["tool_name"] = "collaboration." + name
            if name == "request_user_input_async":
                raw["tool_name"] = "request_user_input"
            if name == "mcp__gaia__gaia_preview_approval":
                raw["tool_name"] = "mcp__gaia__preview_approval"
            if name in {"spawn_agent", "collaboration.spawn_agent", "collaborationspawn_agent"}:
                raw["tool_name"] = "Agent"
                raw["tool_input"] = {
                    **args,
                    "subagent_type": args.get("agent_type", ""),
                    "prompt": args.get("message", ""),
                    "description": args.get("task_name", ""),
                }
        return HookEvent(
            kind,
            raw["session_id"],
            raw,
            self.detect_distribution(),
            host_agent_id=raw.get("agent_id"),
            call_id=raw.get("tool_use_id"),
        )

    def read_permission_decision(self, output):
        return output.get("hookSpecificOutput", {}).get("permissionDecision")

    def read_permission_reason(self, output):
        return output.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    def format_validation_response(self, result):
        if not result.allowed or result.modified_input is not None:
            return deny(result.reason)
        return HookResponse({})

    def request_consent(self, request):
        return deny(request.reason, request.approval_id)

    def format_ask_response(self, reason, updated_input=None):
        return deny(reason)

    def adapt_pre_tool_use(self, event):
        raw = event.payload
        name, args = raw["tool_name"], raw["tool_input"]
        if name == "Bash":
            command = args.get("command")
            if not isinstance(command, str) or not OBSERVATION.fullmatch(command):
                return deny(NOTICE)
            if args.get("workdir", raw["cwd"]) != raw["cwd"] or args.get("shell"):
                return deny("Gaia cannot verify a shell or directory override.")
        else:
            from modules.orchestrator.delegate_mode import CODEX_ALLOWED_TOOLS, normalize_tool_name

            if normalize_tool_name(name) not in CODEX_ALLOWED_TOOLS and name != "mcp__gaia__preview_approval":
                return deny(NOTICE)
        verdict = self.pre_tool_verdict(event)
        if (
            verdict.refusal is not None
            or verdict.consent is not None
            or verdict.decision not in (None, "allow")
            or verdict.updated_input is not None
        ):
            return deny(verdict.refusal or verdict.reason or NOTICE, verdict.approval_id)
        return context("PreToolUse", verdict.context)

    def parse_post_tool_use(self, raw):
        response = raw.get("tool_response")
        code = response.get("exit_code") if isinstance(response, dict) else raw.get("exit_code")
        # This CLI build passes plain output even for a non-zero exit.
        # Never use output text to infer success or close an approval.
        if type(code) is not int:
            return None
        return ToolResult(
            raw["tool_name"],
            raw["tool_input"].get("command", ""),
            str(response),
            code,
            raw["session_id"],
            raw["tool_use_id"],
        )

    def adapt_post_tool_use(self, event):
        result = self.parse_post_tool_use(event.payload)
        if result is None:
            from modules.core.state import clear_hook_state

            clear_hook_state(session_id=event.session_id, tool_use_id=event.call_id)
            return HookResponse({})
        return context("PostToolUse", self.post_tool_verdict(event, result).context)

    def adapt_session_start(self, raw):
        return BootstrapResult(session_type=raw.get("source", "startup"), additional_context=NOTICE)

    def format_bootstrap_response(self, result):
        return context("SessionStart", result.additional_context)

    def adapt_subagent_start(self, raw):
        return ContextResult(context_injected=True, additional_context=NOTICE)

    def format_context_response(self, result):
        return context("SubagentStart", result.additional_context)

    def format_completion_response(self, result):
        if result.repair_needed or not result.contract_valid:
            return HookResponse({"decision": "block", "reason": "Gaia requires a valid agent contract."})
        return HookResponse({})

    def adapt_subagent_stop(self, event):
        # A pending approval pauses the assignment. Never finalize it as work done.
        return HookResponse({})
