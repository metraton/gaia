#!/usr/bin/env python3
"""
Tests for ClaudeCodeAdapter.

Validates:
1. parse_event with realistic Claude Code JSON payloads
2. parse_pre_tool_use for Bash and Agent tools
3. parse_post_tool_use with result data
4. parse_agent_completion with SubagentStop data
5. format_validation_response (allow, deny with nonce, permanent block)
6. format_completion_response (valid, needs repair)
7. format_context_response
8. format_ask_response
9. detect_distribution (PLUGIN via env var, NPM default)
10. Edge cases: missing fields, malformed JSON
"""

import sys
import json
import os
from pathlib import Path

import pytest

# Add hooks to path
HOOKS_DIR = Path(__file__).parent.parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from adapters.claude_code import ClaudeCodeAdapter
from adapters.types import (
    AgentCompletion,
    CompletionResult,
    ContextResult,
    HookEvent,
    HookEventType,
    HookResponse,
    HostDistribution,
    PermissionDecision,
    ToolResult,
    ValidationRequest,
    ValidationResult,
)
from modules.agents import artifact_skill_reminder


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def adapter():
    """Fresh ClaudeCodeAdapter instance with clean env."""
    # Ensure CLAUDE_PLUGIN_ROOT is not set for default tests
    old_val = os.environ.pop("CLAUDE_PLUGIN_ROOT", None)
    a = ClaudeCodeAdapter()
    yield a
    # Restore env
    if old_val is not None:
        os.environ["CLAUDE_PLUGIN_ROOT"] = old_val
    else:
        os.environ.pop("CLAUDE_PLUGIN_ROOT", None)


@pytest.fixture
def pre_tool_use_bash_payload():
    """Realistic PreToolUse Bash event from Claude Code."""
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "sess-abc123",
        "tool_name": "Bash",
        "tool_input": {
            "command": "git status",
            "description": "Show working tree status",
        },
    }


@pytest.fixture
def pre_tool_use_agent_payload():
    """Realistic PreToolUse Agent/Task event from Claude Code."""
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "sess-def456",
        "tool_name": "Agent",
        "tool_input": {
            "subagent_type": "cloud-troubleshooter",
            "prompt": "Investigate pod crashloop in namespace prod",
            "description": "Diagnose pod crash in prod",
        },
    }


@pytest.fixture
def post_tool_use_payload():
    """Realistic PostToolUse event from Claude Code."""
    return {
        "hook_event_name": "PostToolUse",
        "session_id": "sess-abc123",
        "tool_name": "Bash",
        "tool_input": {
            "command": "kubectl get pods -n default",
        },
        "tool_response": {
            "output": "NAME           READY   STATUS    RESTARTS   AGE\nweb-abc-123    1/1     Running   0          2d",
            "exit_code": 0,
            "duration_ms": 450,
        },
    }


@pytest.fixture
def subagent_stop_payload():
    """Realistic SubagentStop event from Claude Code."""
    return {
        "hook_event_name": "SubagentStop",
        "session_id": "sess-ghi789",
        "agent_type": "cloud-troubleshooter",
        "agent_id": "a1b2c3d0f1e2d3c4b",
        "agent_transcript_path": "/tmp/transcripts/a1b2c3d0f1e2d3c4b.jsonl",
        "last_assistant_message": "Task complete. Pod was OOMKilled.\n\n```agent_contract_handoff\n{\"agent_state\": \"COMPLETE\", \"agent_id\": \"a1b2c3d0f1e2d3c4b\", \"pending_steps\": [], \"next_action\": \"done\"}\n```",
        "cwd": "/home/user/project",
        "stop_hook_active": True,
        "permission_mode": "default",
    }


# ============================================================================
# T004: parse_event tests
# ============================================================================


class TestParseEvent:
    """Test parse_event with realistic Claude Code JSON."""

    def test_parse_pre_tool_use_bash(self, adapter, pre_tool_use_bash_payload):
        """Parse a PreToolUse Bash event."""
        stdin_data = json.dumps(pre_tool_use_bash_payload)
        event = adapter.parse_event(stdin_data)

        assert event.event_type == HookEventType.PRE_TOOL_USE
        assert event.session_id == "sess-abc123"
        assert event.payload["tool_name"] == "Bash"
        assert event.payload["tool_input"]["command"] == "git status"
        assert event.distribution == HostDistribution(channel="npm")
        assert event.distribution.root is None

    def test_parse_pre_tool_use_agent(self, adapter, pre_tool_use_agent_payload):
        """Parse a PreToolUse Agent event with subagent_type."""
        stdin_data = json.dumps(pre_tool_use_agent_payload)
        event = adapter.parse_event(stdin_data)

        assert event.event_type == HookEventType.PRE_TOOL_USE
        assert event.session_id == "sess-def456"
        assert event.payload["tool_name"] == "Agent"
        assert event.payload["tool_input"]["subagent_type"] == "cloud-troubleshooter"

    def test_parse_post_tool_use(self, adapter, post_tool_use_payload):
        """Parse a PostToolUse event with result."""
        stdin_data = json.dumps(post_tool_use_payload)
        event = adapter.parse_event(stdin_data)

        assert event.event_type == HookEventType.POST_TOOL_USE
        assert event.session_id == "sess-abc123"
        assert event.payload["tool_response"]["exit_code"] == 0

    def test_parse_subagent_stop(self, adapter, subagent_stop_payload):
        """Parse a SubagentStop event with transcript path."""
        stdin_data = json.dumps(subagent_stop_payload)
        event = adapter.parse_event(stdin_data)

        assert event.event_type == HookEventType.SUBAGENT_STOP
        assert event.session_id == "sess-ghi789"
        assert event.payload["agent_type"] == "cloud-troubleshooter"
        assert event.payload["agent_id"] == "a1b2c3d0f1e2d3c4b"

    def test_parse_event_empty_stdin(self, adapter):
        """Empty stdin raises ValueError."""
        with pytest.raises(ValueError, match="Empty stdin data"):
            adapter.parse_event("")

    def test_parse_event_whitespace_stdin(self, adapter):
        """Whitespace-only stdin raises ValueError."""
        with pytest.raises(ValueError, match="Empty stdin data"):
            adapter.parse_event("   \n\t  ")

    def test_parse_event_invalid_json(self, adapter):
        """Malformed JSON raises ValueError."""
        with pytest.raises(ValueError, match="Invalid JSON"):
            adapter.parse_event("{not valid json}")

    def test_parse_event_missing_hook_event_name(self, adapter):
        """Missing hook_event_name raises ValueError."""
        with pytest.raises(ValueError, match="Missing required field: hook_event_name"):
            adapter.parse_event(json.dumps({"session_id": "s1"}))

    def test_parse_event_unknown_event_type(self, adapter):
        """Unknown event type raises ValueError."""
        with pytest.raises(ValueError, match="Unknown hook event type"):
            adapter.parse_event(json.dumps({
                "hook_event_name": "NonExistentEvent",
                "session_id": "s1",
            }))

    def test_parse_event_json_array(self, adapter):
        """JSON array instead of object raises ValueError."""
        with pytest.raises(ValueError, match="Expected JSON object"):
            adapter.parse_event(json.dumps([1, 2, 3]))

    def test_parse_event_missing_session_id(self, adapter):
        """Missing session_id defaults to empty string (non-fatal)."""
        stdin_data = json.dumps({"hook_event_name": "PreToolUse"})
        event = adapter.parse_event(stdin_data)
        assert event.session_id == ""

    def test_parse_event_with_plugin_channel(self):
        """When CLAUDE_PLUGIN_ROOT is set, channel is PLUGIN."""
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/opt/plugins/gaia"
        try:
            a = ClaudeCodeAdapter()
            stdin_data = json.dumps({
                "hook_event_name": "PreToolUse",
                "session_id": "s1",
            })
            event = a.parse_event(stdin_data)
            assert event.distribution == HostDistribution(
                channel="plugin", root=Path("/opt/plugins/gaia")
            )
        finally:
            del os.environ["CLAUDE_PLUGIN_ROOT"]


# ============================================================================
# T005: parse_pre_tool_use tests
# ============================================================================


class TestParsePreToolUse:
    """Test parse_pre_tool_use helper method."""

    def test_bash_command(self, adapter, pre_tool_use_bash_payload):
        """Extract command from Bash tool input."""
        req = adapter.parse_pre_tool_use(pre_tool_use_bash_payload)

        assert isinstance(req, ValidationRequest)
        assert req.tool_name == "Bash"
        assert req.command == "git status"
        assert req.tool_input == pre_tool_use_bash_payload["tool_input"]
        assert req.session_id == "sess-abc123"

    def test_agent_prompt(self, adapter, pre_tool_use_agent_payload):
        """Extract prompt from Agent tool input."""
        req = adapter.parse_pre_tool_use(pre_tool_use_agent_payload)

        assert isinstance(req, ValidationRequest)
        assert req.tool_name == "Agent"
        assert req.command == "Investigate pod crashloop in namespace prod"
        assert req.tool_input["subagent_type"] == "cloud-troubleshooter"

    def test_task_prompt(self, adapter):
        """Extract prompt from Task tool input (lowercase tool name)."""
        payload = {
            "tool_name": "Task",
            "tool_input": {"prompt": "Run terraform plan"},
            "session_id": "s1",
        }
        req = adapter.parse_pre_tool_use(payload)
        assert req.tool_name == "Task"
        assert req.command == "Run terraform plan"

    def test_unknown_tool_fallback(self, adapter):
        """Unknown tool falls back to command then prompt."""
        payload = {
            "tool_name": "CustomTool",
            "tool_input": {"prompt": "do something"},
            "session_id": "s1",
        }
        req = adapter.parse_pre_tool_use(payload)
        assert req.command == "do something"

    def test_missing_fields(self, adapter):
        """Missing fields default to empty strings/dicts."""
        req = adapter.parse_pre_tool_use({})
        assert req.tool_name == ""
        assert req.command == ""
        assert req.tool_input == {}
        assert req.session_id == ""


# ============================================================================
# T006: parse_post_tool_use tests
# ============================================================================


class TestParsePostToolUse:
    """Test parse_post_tool_use helper method."""

    def test_successful_bash_result(self, adapter, post_tool_use_payload):
        """Extract result from successful Bash execution."""
        result = adapter.parse_post_tool_use(post_tool_use_payload)

        assert isinstance(result, ToolResult)
        assert result.tool_name == "Bash"
        assert result.command == "kubectl get pods -n default"
        assert "web-abc-123" in result.output
        assert result.exit_code == 0
        assert result.session_id == "sess-abc123"

    def test_failed_command(self, adapter):
        """Extract result from failed command."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "kubectl get pods -n nonexistent"},
            "tool_response": {
                "output": "Error from server (NotFound): namespaces \"nonexistent\" not found",
                "exit_code": 1,
                "duration_ms": 200,
            },
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 1
        assert "NotFound" in result.output

    def test_missing_tool_response(self, adapter):
        """Missing tool_response defaults gracefully."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.output == ""
        assert result.exit_code == 0

    # ------------------------------------------------------------------ #
    # Real Claude Code harness shapes. Verified against ~17.9k recorded
    # Bash tool_responses: SUCCESS is a dict {stdout, stderr(empty),
    # interrupted, isImage, noOutputExpected, [returnCodeInterpretation]}
    # with NO 'exit_code' and NO 'output'; FAILURE is a bare STRING (the
    # error text). The pre-fix code read .get('output')/.get('exit_code'),
    # so it never saw a failure -- hence the 261-EXECUTED / 0-FAILED split.
    # ------------------------------------------------------------------ #

    def test_real_harness_success_dict_uses_stdout(self, adapter):
        """Success dict: read 'stdout' (not 'output'); exit_code resolves to 0."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "ls -la"},
            "tool_response": {
                "stdout": "total 42\ndrwxr-xr-x 5 user user 4096 .",
                "stderr": "",
                "interrupted": False,
                "isImage": False,
                "noOutputExpected": False,
            },
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 0
        assert "total 42" in result.output

    def test_real_harness_failure_is_bare_string(self, adapter):
        """Failure form: tool_response is a bare STRING -> exit_code 1 (failed)."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "kubectl apply -f bad.yaml"},
            "tool_response": "Error from server (Invalid): error validating data",
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 1, (
            "A bare-string tool_response is the harness failure form and must "
            "yield a non-zero exit_code so success resolves to False"
        )
        assert "Error from server" in result.output

    def test_interrupted_dict_is_failure(self, adapter):
        """Success-shaped dict with interrupted=True -> treated as failure."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "sleep 999"},
            "tool_response": {
                "stdout": "",
                "stderr": "",
                "interrupted": True,
                "isImage": False,
                "noOutputExpected": False,
            },
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 1

    def test_is_error_flag_is_failure(self, adapter):
        """Defensive: an explicit is_error flag (future/other tools) -> failure."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "false"},
            "tool_response": {"stdout": "", "is_error": True},
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 1

    def test_return_code_interpretation_is_not_failure(self, adapter):
        """A benign non-zero (grep no-match) stays a dict and must NOT be failure.

        The harness itself does not mark these is_error, so neither do we --
        this guards against false FAILED events for grep/diff/find.
        """
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "grep foo missing.txt"},
            "tool_response": {
                "stdout": "",
                "stderr": "",
                "interrupted": False,
                "isImage": False,
                "returnCodeInterpretation": "No matches found",
                "noOutputExpected": False,
            },
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        assert result.exit_code == 0


# ============================================================================
# T007: parse_agent_completion tests
# ============================================================================


class TestParseAgentCompletion:
    """Test parse_agent_completion helper method."""

    def test_full_payload(self, adapter, subagent_stop_payload):
        """Extract agent completion from full SubagentStop payload."""
        comp = adapter.parse_agent_completion(subagent_stop_payload)

        assert isinstance(comp, AgentCompletion)
        assert comp.agent_type == "cloud-troubleshooter"
        assert comp.agent_id == "a1b2c3d0f1e2d3c4b"
        assert comp.transcript_path == "/tmp/transcripts/a1b2c3d0f1e2d3c4b.jsonl"
        assert '"agent_state": "COMPLETE"' in comp.last_message
        assert comp.session_id == "sess-ghi789"

    def test_missing_fields(self, adapter):
        """Missing fields default to empty strings."""
        comp = adapter.parse_agent_completion({})
        assert comp.agent_type == ""
        assert comp.agent_id == ""
        assert comp.transcript_path == ""
        assert comp.last_message == ""
        assert comp.session_id == ""


# ============================================================================
# Bug B: adapt_subagent_stop must use event.session_id, not the synthetic
# env-derived id from get_or_create_session_id()
# ============================================================================


class TestAdaptSubagentStopSessionId:
    """Regression test for Bug B / P-a11d14e0.

    The old code called ``session_id = get_or_create_session_id()`` which
    falls back to an env-var-derived synthetic id when CLAUDE_SESSION_ID is
    not set. Pending approval records are persisted with the real
    ``event.session_id`` from the stdin event, so the synthetic id never
    matched and ``cleanup_approval`` / ``consume_session_grants`` never ran
    for the right session. The fix is to prefer ``event.session_id`` and
    only fall back to the synthetic id when the event carries none.
    """

    def test_session_id_resolution_prefers_event(
        self, adapter, subagent_stop_payload, monkeypatch
    ):
        """Even when CLAUDE_SESSION_ID env points at a different (synthetic)
        session, the adapter must use the session_id from the parsed event.
        """
        from adapters.types import HookEvent, HookEventType, HostDistribution

        # Point the env-derived synthetic id at a value that does NOT match
        # the event's session_id. The old buggy code would pick this one.
        monkeypatch.setenv("CLAUDE_SESSION_ID", "synthetic-mismatch")

        event = HookEvent(
            event_type=HookEventType.SUBAGENT_STOP,
            session_id=subagent_stop_payload["session_id"],  # "sess-ghi789"
            payload=subagent_stop_payload,
            distribution=HostDistribution(channel="npm"),
        )

        # Stub the modules adapt_subagent_stop pulls in. We only care about
        # which session_id reaches cleanup_approval / consume_session_grants.
        captured = {}

        def _fake_cleanup_approval(agent_type, session_id=None, preserve_nonces=None):
            captured["cleanup_agent_type"] = agent_type
            captured["cleanup_session_id"] = session_id
            captured["cleanup_preserve_nonces"] = preserve_nonces

        def _fake_consume_session_grants(session_id):
            captured["consumed_session_id"] = session_id
            return 0

        # Patch every module the adapter imports lazily so the test isolates
        # the session_id resolution path. Each lambda is intentionally
        # cheap — the goal is to let adapt_subagent_stop walk past every
        # side-effect call without doing anything that could mask the bug
        # under test.
        import sys as _sys
        import types as _types

        def _install_stub(module_name, attrs):
            module = _types.ModuleType(module_name)
            for k, v in attrs.items():
                setattr(module, k, v)
            monkeypatch.setitem(_sys.modules, module_name, module)

        _install_stub(
            "modules.agents.contract_validator",
            {
                "extract_commands_executed": lambda *_a, **_k: [],
                "parse_contract": lambda *_a, **_k: None,
                "validate": lambda *_a, **_k: _types.SimpleNamespace(
                    is_valid=True, error_message=""
                ),
                "validate_approval_request": lambda *_a, **_k: None,
                "validate_verbatim_outputs_consistency": lambda *_a, **_k: None,
                "_resolve_status": lambda *_a, **_k: "COMPLETE",
            },
        )
        _install_stub(
            "modules.agents.response_contract",
            {
                "save_validation_result": lambda *_a, **_k: None,
                "validate_response_contract": lambda *_a, **_k: _types.SimpleNamespace(
                    valid=True, errors=[], warnings=[]
                ),
                "resolve_agent_id": lambda *_a, **_k: "agent-id",
            },
        )
        _install_stub(
            "modules.agents.task_info_builder",
            {
                "build_task_info_from_hook_data": lambda hook_data, _agent_output: {
                    "agent": hook_data.get("agent_type", "unknown"),
                    "agent_id": hook_data.get("agent_id", "unknown"),
                    "task_id": "task-id",
                    "agent_transcript_path": hook_data.get(
                        "agent_transcript_path", ""
                    ),
                },
            },
        )
        _install_stub(
            "modules.agents.transcript_reader",
            {
                "read_transcript": lambda *_a, **_k: "",
                "read_full_transcript_text": lambda *_a, **_k: "",
            },
        )
        _install_stub(
            "modules.audit.workflow_auditor",
            {
                "audit": lambda *_a, **_k: None,
                "signal_gaia_analysis": lambda *_a, **_k: None,
            },
        )
        _install_stub(
            "modules.audit.workflow_recorder",
            {"record": lambda *_a, **_k: None},
        )
        _install_stub(
            "modules.context.context_writer",
            {
                "process_context_updates": lambda *_a, **_k: None,
                "process_update_contracts": lambda *_a, **_k: None,
            },
        )
        _install_stub(
            "modules.memory.episode_writer", {"write": lambda *_a, **_k: None}
        )
        _install_stub(
            "modules.security.approval_cleanup",
            {"cleanup": _fake_cleanup_approval},
        )
        _install_stub(
            "modules.security.approval_grants",
            {"consume_session_grants": _fake_consume_session_grants},
        )

        # Synthetic id (the buggy fallback) — confirm it differs from the
        # event id so the assertion below has teeth.
        from modules.session.session_manager import get_or_create_session_id

        synthetic = get_or_create_session_id()
        assert synthetic == "synthetic-mismatch", (
            "Test scaffolding broken: env-derived synthetic id should "
            "reflect the monkeypatched CLAUDE_SESSION_ID."
        )
        assert event.session_id != synthetic

        # Make the gaia-agents check pass so adapt_subagent_stop reaches
        # the cleanup branch instead of bailing on the native-agent path.
        monkeypatch.setattr(
            adapter,
            "_get_gaia_agent_names",
            lambda: [subagent_stop_payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(event)

        # (M1) The grant sweep was removed; the session_id resolution (Bug B) is
        # now observed via cleanup_approval, which still receives the event's
        # session_id rather than the env-derived synthetic id.
        assert captured.get("cleanup_session_id") == event.session_id, (
            "adapt_subagent_stop must run SubagentStop hygiene for the session_id "
            "carried by the stdin event (Bug B). Falling back to the "
            "env-derived synthetic id breaks cleanup for the real "
            "session that owned the pending approval."
        )


# ============================================================================
# Phase 2: which APPROVAL_REQUEST envelope adapt_subagent_stop reads when
# deciding the nonces to preserve
# ============================================================================


class TestAdaptSubagentStopPreservesApprovalRequest:
    """adapt_subagent_stop must not delete pendings that this turn's OWN
    record still references via agent_state=APPROVAL_REQUEST -- and "own
    record" means the persisted dispatch row, never the fenced block in the
    final message.

    The positive case (an APPROVAL_REQUEST on a reachable row keeps its nonce)
    is owned by tests/hooks/test_subagent_stop_nonce_preservation.py, which
    runs against a real database rather than these stubs. What remains here is
    the negative: a fence that names an approval_id with no row behind it no
    longer keeps anything alive, because the fence is not read.
    """

    def _install_module_stubs(self, monkeypatch, captured, parsed_contract):
        """Install the same module stubs as the Bug-B test, but let the
        adapter receive a synthesised parsed_contract value so we can drive
        the APPROVAL_REQUEST branch under test.
        """
        import sys as _sys
        import types as _types

        def _fake_cleanup_approval(agent_type, session_id=None, preserve_nonces=None):
            captured["cleanup_agent_type"] = agent_type
            captured["cleanup_session_id"] = session_id
            captured["cleanup_preserve_nonces"] = preserve_nonces

        def _fake_consume_session_grants(session_id):
            captured["consumed_session_id"] = session_id
            return 0

        def _install_stub(module_name, attrs):
            module = _types.ModuleType(module_name)
            for k, v in attrs.items():
                setattr(module, k, v)
            monkeypatch.setitem(_sys.modules, module_name, module)

        _install_stub(
            "modules.agents.contract_validator",
            {
                "extract_commands_executed": lambda *_a, **_k: [],
                # The single behavioural difference vs the Bug-B test: we
                # return the synthesised contract instead of None so the
                # APPROVAL_REQUEST extraction branch executes.
                "parse_contract": lambda *_a, **_k: parsed_contract,
                "validate": lambda *_a, **_k: _types.SimpleNamespace(
                    is_valid=True, error_message=""
                ),
                "validate_approval_request": lambda *_a, **_k: None,
                "validate_verbatim_outputs_consistency": lambda *_a, **_k: None,
                "_resolve_status": lambda *_a, **_k: "APPROVAL_REQUEST",
            },
        )
        _install_stub(
            "modules.agents.response_contract",
            {
                "save_validation_result": lambda *_a, **_k: None,
                "validate_response_contract": lambda *_a, **_k: _types.SimpleNamespace(
                    valid=True, errors=[], warnings=[]
                ),
                "resolve_agent_id": lambda *_a, **_k: "agent-id",
            },
        )
        _install_stub(
            "modules.agents.task_info_builder",
            {
                "build_task_info_from_hook_data": lambda hook_data, _agent_output: {
                    "agent": hook_data.get("agent_type", "unknown"),
                    "agent_id": hook_data.get("agent_id", "unknown"),
                    "task_id": "task-id",
                    "agent_transcript_path": hook_data.get(
                        "agent_transcript_path", ""
                    ),
                },
            },
        )
        _install_stub(
            "modules.agents.transcript_reader",
            {
                "read_transcript": lambda *_a, **_k: "",
                "read_full_transcript_text": lambda *_a, **_k: "",
            },
        )
        _install_stub(
            "modules.audit.workflow_auditor",
            {
                "audit": lambda *_a, **_k: None,
                "signal_gaia_analysis": lambda *_a, **_k: None,
            },
        )
        _install_stub(
            "modules.audit.workflow_recorder",
            {"record": lambda *_a, **_k: None},
        )
        _install_stub(
            "modules.context.context_writer",
            {
                "process_context_updates": lambda *_a, **_k: None,
                "process_update_contracts": lambda *_a, **_k: None,
            },
        )
        _install_stub(
            "modules.memory.episode_writer", {"write": lambda *_a, **_k: None}
        )
        _install_stub(
            "modules.security.approval_cleanup",
            {"cleanup": _fake_cleanup_approval},
        )
        _install_stub(
            "modules.security.approval_grants",
            {"consume_session_grants": _fake_consume_session_grants},
        )

    def _build_event(self, subagent_stop_payload):
        from adapters.types import HookEvent, HookEventType, HostDistribution
        return HookEvent(
            event_type=HookEventType.SUBAGENT_STOP,
            session_id=subagent_stop_payload["session_id"],
            payload=subagent_stop_payload,
            distribution=HostDistribution(channel="npm"),
        )

    def test_fence_only_approval_request_no_longer_preserves_its_nonce(
        self, adapter, subagent_stop_payload, monkeypatch
    ):
        """Inverted by the fence retirement. This used to assert that an
        APPROVAL_REQUEST read out of the final message produced
        preserve_nonces={approval_id}; with no persisted row behind it there
        is now nothing for the adapter to read, so it preserves nothing.

        Safe because preserve_nonces only shields a pending from the TTL sweep
        (modules/security/approval_cleanup.py expires at 24h and never revokes
        by session membership), so a pending minted during this turn is not at
        risk either way. session_id must still reach cleanup -- that half of
        the Bug-B contract is untouched by the retirement.
        """
        captured = {}
        parsed_contract = {
            "agent_status": {
                "agent_state": "APPROVAL_REQUEST",
                "agent_id": "a12345abc0f1e2d3c",
            },
            "approval_request": {
                "approval_id": "preserved-nonce-deadbeef",
                "operation": "Bash",
                "exact_content": "kubectl apply -f manifest.yaml",
            },
        }

        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-ghi789")
        monkeypatch.setattr(
            adapter,
            "_get_gaia_agent_names",
            lambda: [subagent_stop_payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(subagent_stop_payload))

        assert not captured.get("cleanup_preserve_nonces"), (
            "adapt_subagent_stop must not resurrect the fence as a source of "
            "preserved nonces: with no reachable dispatch row, this turn has "
            "no record naming an approval_id, whatever its final message says."
        )
        assert captured.get("cleanup_session_id") == "sess-ghi789", (
            "Cleanup must also receive the session_id from the event "
            "(Phase 1 contract). Preserve-nonces alone is insufficient; "
            "the cleanup scan still needs to match the session."
        )

    def test_complete_contract_passes_no_preserve_nonces(
        self, adapter, subagent_stop_payload, monkeypatch
    ):
        """A normal COMPLETE contract carries no approval_id; cleanup must
        receive preserve_nonces=None so the legacy delete-all behaviour
        applies. This proves the preserve path is opt-in, not default.
        """
        captured = {}
        parsed_contract = {
            "agent_status": {
                "agent_state": "COMPLETE",
                "agent_id": "a99999abc",
            },
            "approval_request": None,
        }

        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-ghi789")
        monkeypatch.setattr(
            adapter,
            "_get_gaia_agent_names",
            lambda: [subagent_stop_payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(subagent_stop_payload))

        assert captured.get("cleanup_preserve_nonces") in (None, set()), (
            "A non-APPROVAL_REQUEST contract must not preserve any nonce. "
            "Passing an empty set or None is acceptable; passing a "
            "populated set would leak pendings across cleanup cycles."
        )

    def test_approval_request_without_approval_id_does_not_preserve(
        self, adapter, subagent_stop_payload, monkeypatch
    ):
        """A malformed APPROVAL_REQUEST contract (missing approval_id) must
        not propagate a falsy value as a preserved nonce. Better to clean
        than to keep junk that nobody can reference.
        """
        captured = {}
        parsed_contract = {
            "agent_status": {
                "agent_state": "APPROVAL_REQUEST",
                "agent_id": "amalformed",
            },
            # approval_request present but no approval_id field
            "approval_request": {"operation": "Bash"},
        }

        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-ghi789")
        monkeypatch.setattr(
            adapter,
            "_get_gaia_agent_names",
            lambda: [subagent_stop_payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(subagent_stop_payload))

        assert captured.get("cleanup_preserve_nonces") in (None, set()), (
            "Missing approval_id must NOT result in preserving '' or "
            "another falsy placeholder -- the cleanup-skip predicate uses "
            "set membership and a junk nonce would silently shield "
            "unrelated pendings."
        )


class TestAdaptSubagentStopFencelessPlanStatusReachesEpisode:
    """Regression: a turn that closes with no fenced ``agent_contract_handoff``
    block, but whose contract was correctly finalized and reconstructed from
    the persisted draft, must still leave workflow_metrics/episode plan_status
    with the REAL state the reconstructed envelope declares -- for ANY of the
    six valid states, not only COMPLETE.

    ``task_info["plan_status"]`` is computed once, in
    ``build_task_info_from_hook_data``, BEFORE ``parse_contract`` and BEFORE
    the finalized-draft reconstruction that runs later in
    ``adapt_subagent_stop``. A fenceless turn has nothing there to parse, so
    it carries the empty string forward unless the adapter re-derives it from
    the (possibly reconstructed) envelope's resolved ``agent_state`` -- which
    is exactly what this test pins.

    Uses the REAL ``modules.audit.workflow_recorder.record`` (left unstubbed)
    so the actual task_info -> workflow_metrics["plan_status"] wiring runs,
    and stubs only ``modules.memory.episode_writer.write`` to capture the
    metrics dict it receives -- the same dict that becomes the episodes row.
    """

    def _install_module_stubs(self, monkeypatch, captured):
        import sys as _sys
        import types as _types

        def _fake_write_episode(metrics, anomalies=None, commands_executed=None, **_kw):
            captured["metrics"] = metrics
            return "ep_test"

        def _install_stub(module_name, attrs):
            module = _types.ModuleType(module_name)
            for k, v in attrs.items():
                setattr(module, k, v)
            monkeypatch.setitem(_sys.modules, module_name, module)

        _install_stub(
            "modules.agents.contract_validator",
            {
                "extract_commands_executed": lambda *_a, **_k: [],
                # No fence in the final message -- the fenceless case under test.
                "parse_contract": lambda *_a, **_k: None,
                "validate": lambda *_a, **_k: _types.SimpleNamespace(
                    is_valid=True, error_message="", missing=[]
                ),
                "validate_approval_request": lambda *_a, **_k: None,
                "validate_verbatim_outputs_consistency": lambda *_a, **_k: None,
                # Real behaviour, not a hardcoded state: resolve from whatever
                # agent_status dict the (possibly reconstructed) contract holds.
                "_resolve_status": lambda agent_status: str(
                    (agent_status or {}).get("agent_state", "")
                ).strip().upper(),
            },
        )
        _install_stub(
            "modules.agents.response_contract",
            {
                "save_validation_result": lambda *_a, **_k: None,
                "validate_response_contract": lambda *_a, **_k: _types.SimpleNamespace(
                    valid=True, errors=[], warnings=[], missing=[], invalid=[]
                ),
                "resolve_agent_id": lambda *_a, **_k: "agent-id",
            },
        )
        _install_stub(
            "modules.agents.task_info_builder",
            {
                "build_task_info_from_hook_data": lambda hook_data, _agent_output: {
                    "agent": hook_data.get("agent_type", "unknown"),
                    "agent_id": hook_data.get("agent_id", "unknown"),
                    "task_id": "task-id",
                    "agent_transcript_path": hook_data.get(
                        "agent_transcript_path", ""
                    ),
                    "description": "some task",
                    "tags": [],
                    "exit_code": 0,
                    "tier": "T0",
                    # The exact bug value: empty because no fence was found.
                    "plan_status": "",
                },
            },
        )
        _install_stub(
            "modules.agents.transcript_reader",
            {
                "read_transcript": lambda *_a, **_k: "",
                "read_full_transcript_text": lambda *_a, **_k: "",
            },
        )
        _install_stub(
            "modules.audit.workflow_auditor",
            {
                "audit": lambda *_a, **_k: [],
                "signal_gaia_analysis": lambda *_a, **_k: None,
            },
        )
        # modules.audit.workflow_recorder is intentionally left REAL -- see
        # class docstring: it is the code under test.
        _install_stub(
            "modules.context.context_writer",
            {
                "process_context_updates": lambda *_a, **_k: None,
                "process_update_contracts": lambda *_a, **_k: {"updated": False},
            },
        )
        _install_stub("modules.memory.episode_writer", {"write": _fake_write_episode})
        _install_stub(
            "modules.security.approval_cleanup",
            {"cleanup": lambda *_a, **_k: None},
        )
        _install_stub(
            "modules.security.approval_grants",
            {"consume_session_grants": lambda *_a, **_k: 0},
        )

    def _build_event(self, subagent_stop_payload):
        from adapters.types import HookEvent, HookEventType, HostDistribution
        return HookEvent(
            event_type=HookEventType.SUBAGENT_STOP,
            session_id=subagent_stop_payload["session_id"],
            payload=subagent_stop_payload,
            distribution=HostDistribution(channel="npm"),
        )

    def test_reconstructed_non_complete_state_reaches_workflow_metrics(
        self, adapter, subagent_stop_payload, monkeypatch
    ):
        captured = {}
        # A finalized draft declaring BLOCKED -- deliberately NOT COMPLETE, to
        # pin that the fix covers any valid state, not only the terminal one.
        reconstructed_contract = {
            "agent_status": {"agent_state": "BLOCKED", "agent_id": "a" + "b" * 16},
            "evidence_report": {},
        }
        subagent_stop_payload["last_assistant_message"] = "Closing with no fence."

        self._install_module_stubs(monkeypatch, captured)
        monkeypatch.setattr(
            adapter,
            "_reconstruct_contract_from_finalized_draft",
            lambda **_k: reconstructed_contract,
        )
        monkeypatch.setattr(
            adapter, "_get_gaia_agent_names",
            lambda: [subagent_stop_payload["agent_type"]],
        )
        monkeypatch.setenv("CLAUDE_SESSION_ID", subagent_stop_payload["session_id"])

        adapter.adapt_subagent_stop(self._build_event(subagent_stop_payload))

        assert "metrics" in captured, "episode_writer.write was never reached"
        assert captured["metrics"]["plan_status"] == "BLOCKED", (
            "task_info['plan_status'] was computed from agent_output alone, "
            "before reconstruction -- a fenceless turn must still carry the "
            "REAL reconstructed state (any of the six valid states, not "
            "just COMPLETE) into workflow_metrics and the episodes row"
        )


# ============================================================================
# Anchor-tracking version of Bug B / P-a11d14e0: adapt_subagent_stop must
# resolve the SAME session_id the anchors were saved under
# (event.session_id), and must persist context_anchor_hit_rate as
# a genuine measurement -- never a placeholder zero for "we didn't measure".
#
# Unlike the other classes in this file, modules.context.anchor_tracker is
# NOT stubbed here: the real save_anchors/load_anchors/compute_anchor_hits
# run against a monkeypatched _anchors_dir (tmp_path), so these tests
# exercise the actual save -> load -> compute transfer end to end.
# ============================================================================


class TestAdaptSubagentStopAnchorHits:
    """Three distinct states must never collapse into the same persisted
    value: no anchors saved (unmeasured), anchors saved but no trackable
    tool calls observed (unmeasured), and anchors saved and genuinely
    checked against tool calls (a real rate, possibly 0.0)."""

    def _install_module_stubs(self, monkeypatch, captured, parsed_contract):
        """Same stub set as the Bug-B test, minus modules.context.anchor_tracker
        (left real) and with a record() stub that captures anchor_hits."""
        import sys as _sys
        import types as _types

        def _fake_cleanup_approval(agent_type, session_id=None, preserve_nonces=None):
            pass

        def _fake_consume_session_grants(session_id):
            return 0

        def _fake_record(task_info, agent_output, session_context, **kwargs):
            captured["anchor_hits"] = kwargs.get("anchor_hits")
            return {}

        def _install_stub(module_name, attrs):
            module = _types.ModuleType(module_name)
            for k, v in attrs.items():
                setattr(module, k, v)
            monkeypatch.setitem(_sys.modules, module_name, module)

        _install_stub(
            "modules.agents.contract_validator",
            {
                "extract_commands_executed": lambda *_a, **_k: [],
                "parse_contract": lambda *_a, **_k: parsed_contract,
                "validate": lambda *_a, **_k: _types.SimpleNamespace(
                    is_valid=True, error_message=""
                ),
                "validate_approval_request": lambda *_a, **_k: None,
                "validate_verbatim_outputs_consistency": lambda *_a, **_k: None,
                "_resolve_status": lambda *_a, **_k: "COMPLETE",
            },
        )
        _install_stub(
            "modules.agents.response_contract",
            {
                "save_validation_result": lambda *_a, **_k: None,
                "validate_response_contract": lambda *_a, **_k: _types.SimpleNamespace(
                    valid=True, errors=[], warnings=[]
                ),
                "resolve_agent_id": lambda *_a, **_k: "agent-id",
            },
        )
        _install_stub(
            "modules.agents.task_info_builder",
            {
                "build_task_info_from_hook_data": lambda hook_data, _agent_output: {
                    "agent": hook_data.get("agent_type", "unknown"),
                    "agent_id": hook_data.get("agent_id", "unknown"),
                    "task_id": "task-id",
                    "agent_transcript_path": hook_data.get(
                        "agent_transcript_path", ""
                    ),
                },
            },
        )
        _install_stub(
            "modules.agents.transcript_reader",
            {
                "read_transcript": lambda *_a, **_k: "",
                "read_full_transcript_text": lambda *_a, **_k: "",
            },
        )
        _install_stub(
            "modules.audit.workflow_auditor",
            {
                "audit": lambda *_a, **_k: None,
                "signal_gaia_analysis": lambda *_a, **_k: None,
            },
        )
        _install_stub(
            "modules.audit.workflow_recorder",
            {"record": _fake_record},
        )
        _install_stub(
            "modules.context.context_writer",
            {
                "process_context_updates": lambda *_a, **_k: None,
                # Unlike the sibling test classes above, this class's contract
                # is always a dict, so adapt_subagent_stop's
                # isinstance(parsed_contract, dict) branch always calls this
                # and unconditionally does result.get(...) on it -- must be a
                # dict, not None.
                "process_update_contracts": lambda *_a, **_k: {},
            },
        )
        _install_stub(
            "modules.memory.episode_writer", {"write": lambda *_a, **_k: None}
        )
        _install_stub(
            "modules.security.approval_cleanup",
            {"cleanup": _fake_cleanup_approval},
        )
        _install_stub(
            "modules.security.approval_grants",
            {"consume_session_grants": _fake_consume_session_grants},
        )

    def _build_event(self, subagent_stop_payload):
        from adapters.types import HookEvent, HookEventType, HostDistribution
        return HookEvent(
            event_type=HookEventType.SUBAGENT_STOP,
            session_id=subagent_stop_payload["session_id"],
            payload=subagent_stop_payload,
            distribution=HostDistribution(channel="npm"),
        )

    def _make_transcript(self, tmp_path, entries):
        import json as _json
        path = tmp_path / "transcript.jsonl"
        with open(path, "w") as f:
            for entry in entries:
                f.write(_json.dumps(entry) + "\n")
        return str(path)

    def test_no_anchors_saved_leaves_rate_unmeasured(
        self, adapter, subagent_stop_payload, monkeypatch, tmp_path,
    ):
        """No anchor file exists at all (nothing saved at PreToolUse time)
        -> anchor_hits must stay None -> context_anchor_hit_rate persists
        as None, not a false 0.0."""
        monkeypatch.setattr(
            "modules.context.anchor_tracker._anchors_dir", lambda: tmp_path,
        )
        transcript_path = self._make_transcript(tmp_path, [
            {"message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/etc/hosts"}},
            ]}},
        ])
        payload = dict(subagent_stop_payload)
        payload["agent_transcript_path"] = transcript_path

        captured = {}
        parsed_contract = {
            "agent_status": {"agent_state": "COMPLETE", "agent_id": "a1b2c3d0f1e2d3c4b"},
            "approval_request": None,
        }
        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setattr(
            adapter, "_get_gaia_agent_names", lambda: [payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(payload))

        assert captured.get("anchor_hits") is None, (
            "No anchors were ever saved for this session+agent -- "
            "load_anchors() must return empty, and anchor_hits must stay "
            "None (unmeasured), never a computed 0.0."
        )

    def test_anchors_saved_but_no_trackable_tool_calls_leaves_rate_unmeasured(
        self, adapter, subagent_stop_payload, monkeypatch, tmp_path,
    ):
        """Anchors WERE saved, but the transcript has zero trackable tool
        calls (e.g. the agent used only non-trackable tools). This must
        stay unmeasured (None), not collapse to a false 0.0 -- total_checked
        would be 0, which is not the same claim as 'agent ignored context'.
        """
        monkeypatch.setattr(
            "modules.context.anchor_tracker._anchors_dir", lambda: tmp_path,
        )
        from modules.context.anchor_tracker import save_anchors

        payload = dict(subagent_stop_payload)
        transcript_path = self._make_transcript(tmp_path, [
            {"message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "NotebookEdit", "input": {}},
            ]}},
        ])
        payload["agent_transcript_path"] = transcript_path

        save_anchors(
            payload["session_id"], payload["agent_type"], payload["agent_id"],
            {"qxo-monorepo/terraform"},
        )

        captured = {}
        parsed_contract = {
            "agent_status": {"agent_state": "COMPLETE", "agent_id": "a1b2c3d0f1e2d3c4b"},
            "approval_request": None,
        }
        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setattr(
            adapter, "_get_gaia_agent_names", lambda: [payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(payload))

        assert captured.get("anchor_hits") is None, (
            "Anchors existed but zero trackable tool calls were observed -- "
            "there is no observation window to measure against, so the "
            "rate must stay unmeasured (None), not a false 0.0."
        )

    def test_anchors_saved_and_touched_yields_nonnull_rate(
        self, adapter, subagent_stop_payload, monkeypatch, tmp_path,
    ):
        """The full, fixed transfer: anchors saved under the real
        event.session_id, tool calls reference them, and the computed rate
        reaches record_workflow as a genuine non-null value."""
        monkeypatch.setattr(
            "modules.context.anchor_tracker._anchors_dir", lambda: tmp_path,
        )
        from modules.context.anchor_tracker import save_anchors

        payload = dict(subagent_stop_payload)
        transcript_path = self._make_transcript(tmp_path, [
            {"message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {
                    "file_path": "/home/user/qxo-monorepo/terraform/main.tf",
                }},
            ]}},
        ])
        payload["agent_transcript_path"] = transcript_path

        # Saved keyed by the SAME (session_id, agent_type, agent_id) the event
        # carries -- this is exactly what the fixed save-at-SubagentStart
        # path now does once the host assigns agent_id.
        save_anchors(
            payload["session_id"], payload["agent_type"], payload["agent_id"],
            {"qxo-monorepo/terraform"},
        )

        captured = {}
        parsed_contract = {
            "agent_status": {"agent_state": "COMPLETE", "agent_id": "a1b2c3d0f1e2d3c4b"},
            "approval_request": None,
        }
        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setattr(
            adapter, "_get_gaia_agent_names", lambda: [payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(payload))

        anchor_hits = captured.get("anchor_hits")
        assert anchor_hits is not None, (
            "Anchors were saved under the event's session_id and a tool "
            "call referenced one -- this must produce a real measurement."
        )
        assert anchor_hits["hit_rate"] == 1.0
        assert anchor_hits["total_checked"] == 1
        assert anchor_hits["hits"] == 1

    def test_anchors_saved_but_not_touched_yields_real_zero(
        self, adapter, subagent_stop_payload, monkeypatch, tmp_path,
    ):
        """Anchors existed AND trackable tool calls were observed, but none
        referenced an anchor -- this is a genuine 0.0, distinct from the
        unmeasured None of the two tests above."""
        monkeypatch.setattr(
            "modules.context.anchor_tracker._anchors_dir", lambda: tmp_path,
        )
        from modules.context.anchor_tracker import save_anchors

        payload = dict(subagent_stop_payload)
        transcript_path = self._make_transcript(tmp_path, [
            {"message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/etc/hosts"}},
            ]}},
        ])
        payload["agent_transcript_path"] = transcript_path

        save_anchors(
            payload["session_id"], payload["agent_type"], payload["agent_id"],
            {"qxo-monorepo/terraform"},
        )

        captured = {}
        parsed_contract = {
            "agent_status": {"agent_state": "COMPLETE", "agent_id": "a1b2c3d0f1e2d3c4b"},
            "approval_request": None,
        }
        self._install_module_stubs(monkeypatch, captured, parsed_contract)
        monkeypatch.setattr(
            adapter, "_get_gaia_agent_names", lambda: [payload["agent_type"]],
        )

        adapter.adapt_subagent_stop(self._build_event(payload))

        anchor_hits = captured.get("anchor_hits")
        assert anchor_hits is not None, (
            "There WAS an observation window (one trackable tool call) -- "
            "this must be a measured result, not None."
        )
        assert anchor_hits["hit_rate"] == 0.0
        assert anchor_hits["total_checked"] == 1
        assert anchor_hits["hits"] == 0


# ============================================================================
# T004: format_validation_response tests
# ============================================================================


class TestFormatValidationResponse:
    """Test format_validation_response output shape."""

    def test_allow_response(self, adapter):
        """Allowed command produces permissionDecision: allow."""
        result = ValidationResult(allowed=True, reason="Safe command", tier="T0")
        resp = adapter.format_validation_response(result)

        assert isinstance(resp, HookResponse)
        assert resp.exit_code == 0
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["hookEventName"] == "PreToolUse"
        assert hook_out["permissionDecision"] == "allow"
        assert hook_out["permissionDecisionReason"] == "Safe command"
        assert "updatedInput" not in hook_out

    def test_deny_with_nonce(self, adapter):
        """Denied mutative command includes nonce in response, exit 0."""
        result = ValidationResult(
            allowed=False,
            reason="Mutative operation requires approval",
            tier="T3",
            nonce="abc123def456",
        )
        resp = adapter.format_validation_response(result)

        assert resp.exit_code == 0  # Corrective deny, not permanent block
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "deny"
        assert "Mutative" in hook_out["permissionDecisionReason"]

    def test_permanent_block(self, adapter):
        """Permanently blocked command produces exit code 2."""
        result = ValidationResult(
            allowed=False,
            reason="Command permanently blocked by policy",
            tier="BLOCKED",
            nonce=None,
        )
        resp = adapter.format_validation_response(result)

        assert resp.exit_code == 2
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "deny"

    def test_allow_with_updated_input(self, adapter):
        """Allowed with modified input includes updatedInput."""
        result = ValidationResult(
            allowed=True,
            reason="Footer stripped",
            tier="T0",
            modified_input={"command": "git status"},
        )
        resp = adapter.format_validation_response(result)

        assert resp.exit_code == 0
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "allow"
        assert hook_out["updatedInput"] == {"command": "git status"}

    def test_deny_without_nonce_not_blocked_tier(self, adapter):
        """Deny without nonce but not BLOCKED tier -> exit 0 (corrective)."""
        result = ValidationResult(
            allowed=False,
            reason="Corrective policy violation",
            tier="T3",
            nonce=None,
        )
        resp = adapter.format_validation_response(result)
        assert resp.exit_code == 0


# ============================================================================
# T004: format_ask_response tests
# ============================================================================


class TestFormatAskResponse:
    """Test format_ask_response for interactive permission."""

    def test_ask_response(self, adapter):
        """Ask response produces permissionDecision: ask."""
        resp = adapter.format_ask_response("Should I proceed with this operation?")

        assert isinstance(resp, HookResponse)
        assert resp.exit_code == 0
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "ask"
        assert hook_out["permissionDecisionReason"] == "Should I proceed with this operation?"


# ============================================================================
# T004: format_completion_response tests
# ============================================================================


class TestFormatCompletionResponse:
    """Test format_completion_response for SubagentStop."""

    def test_valid_completion(self, adapter):
        """Valid contract produces minimal response."""
        result = CompletionResult(
            contract_valid=True,
            episode_id="ep-abc-123",
            context_updated=False,
        )
        resp = adapter.format_completion_response(result)

        assert isinstance(resp, HookResponse)
        assert resp.exit_code == 0
        assert resp.output["contract_valid"] is True
        assert resp.output["anomalies_detected"] == 0
        assert resp.output["episode_id"] == "ep-abc-123"
        assert "repair_needed" not in resp.output

    def test_needs_repair(self, adapter):
        """Invalid contract with repair needed includes anomalies."""
        result = CompletionResult(
            contract_valid=False,
            anomalies=[
                {"type": "missing_status", "severity": "critical"},
                {"type": "missing_evidence", "severity": "warning"},
            ],
            repair_needed=True,
        )
        resp = adapter.format_completion_response(result)

        assert resp.exit_code == 0
        assert resp.output["contract_valid"] is False
        assert resp.output["anomalies_detected"] == 2
        assert resp.output["repair_needed"] is True
        assert len(resp.output["anomalies"]) == 2

    def test_context_updated(self, adapter):
        """Context updated flag appears when set."""
        result = CompletionResult(context_updated=True)
        resp = adapter.format_completion_response(result)
        assert resp.output["context_updated"] is True

    def test_default_completion(self, adapter):
        """Default CompletionResult produces clean response."""
        result = CompletionResult()
        resp = adapter.format_completion_response(result)
        assert resp.output["contract_valid"] is True
        assert resp.output["anomalies_detected"] == 0
        assert "episode_id" not in resp.output
        assert "repair_needed" not in resp.output
        assert "context_updated" not in resp.output


# ============================================================================
# T004: format_context_response tests
# ============================================================================


class TestFormatContextResponse:
    """Test format_context_response for SubagentStart."""

    def test_with_context(self, adapter):
        """Context injection produces hookSpecificOutput with additionalContext."""
        result = ContextResult(
            context_injected=True,
            additional_context="# Project Context\nRegion: us-east4\nCluster: dev",
            sections_provided=["project_identity", "environment"],
        )
        resp = adapter.format_context_response(result)

        assert resp.exit_code == 0
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["hookEventName"] == "SubagentStart"
        assert "additionalContext" in hook_out
        assert "Project Context" in hook_out["additionalContext"]
        assert resp.output["sections_provided"] == ["project_identity", "environment"]

    def test_no_context(self, adapter):
        """No context injection produces hookSpecificOutput without additionalContext."""
        result = ContextResult()
        resp = adapter.format_context_response(result)
        assert resp.exit_code == 0
        hook_out = resp.output["hookSpecificOutput"]
        assert hook_out["hookEventName"] == "SubagentStart"
        assert "additionalContext" not in hook_out

    def test_injected_but_no_content(self, adapter):
        """context_injected=True but no additional_context omits the field."""
        result = ContextResult(context_injected=True, additional_context=None)
        resp = adapter.format_context_response(result)
        hook_out = resp.output["hookSpecificOutput"]
        assert "additionalContext" not in hook_out


# ============================================================================
# T004: detect_distribution tests
# ============================================================================


class TestDetectDistribution:
    """Test distribution model detection (channel + root)."""

    def test_npm_default(self, adapter):
        """Default channel (no env var) is the npm channel with no root."""
        os.environ.pop("CLAUDE_PLUGIN_ROOT", None)
        dist = adapter.detect_distribution()
        assert dist == HostDistribution(channel="npm")
        assert dist.root is None

    def test_plugin_with_env_var(self):
        """CLAUDE_PLUGIN_ROOT env var triggers the plugin channel + root."""
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/opt/plugins/gaia"
        try:
            a = ClaudeCodeAdapter()
            assert a.detect_distribution() == HostDistribution(
                channel="plugin", root=Path("/opt/plugins/gaia")
            )
        finally:
            del os.environ["CLAUDE_PLUGIN_ROOT"]

    def test_plugin_root_path(self):
        """_get_plugin_root returns Path from env var."""
        os.environ["CLAUDE_PLUGIN_ROOT"] = "/opt/plugins/gaia"
        try:
            a = ClaudeCodeAdapter()
            root = a._get_plugin_root()
            assert root == Path("/opt/plugins/gaia")
        finally:
            del os.environ["CLAUDE_PLUGIN_ROOT"]

    def test_no_plugin_root(self, adapter):
        """_get_plugin_root returns None when env var is not set."""
        os.environ.pop("CLAUDE_PLUGIN_ROOT", None)
        assert adapter._get_plugin_root() is None

    def test_empty_plugin_root(self, adapter):
        """Empty CLAUDE_PLUGIN_ROOT is treated as not set (npm channel)."""
        os.environ["CLAUDE_PLUGIN_ROOT"] = ""
        try:
            assert adapter.detect_distribution() == HostDistribution(channel="npm")
        finally:
            del os.environ["CLAUDE_PLUGIN_ROOT"]


# ============================================================================
# Edge cases
# ============================================================================


class TestEdgeCases:
    """Edge cases and boundary conditions."""

    def test_parse_event_none_input(self, adapter):
        """None input raises ValueError (not TypeError)."""
        with pytest.raises(ValueError, match="Empty stdin data"):
            adapter.parse_event(None)

    def test_parse_pre_tool_use_empty_tool_input(self, adapter):
        """Empty tool_input produces empty command."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {},
            "session_id": "s1",
        }
        req = adapter.parse_pre_tool_use(payload)
        assert req.command == ""

    def test_parse_post_tool_use_non_integer_exit_code(self, adapter):
        """Non-integer exit_code falls through to default 0."""
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "tool_response": {"output": "file.txt", "exit_code": "not_a_number"},
            "session_id": "s1",
        }
        result = adapter.parse_post_tool_use(payload)
        # An unparseable exit_code coerces to 0 (a benign success default) rather
        # than storing a str in an int field -- matches this test's docstring and
        # keeps the downstream `success = exit_code == 0` check well-typed.
        assert result.exit_code == 0

    def test_format_validation_response_empty_reason(self, adapter):
        """Empty reason string is still included."""
        result = ValidationResult(allowed=True, reason="")
        resp = adapter.format_validation_response(result)
        assert resp.output["hookSpecificOutput"]["permissionDecisionReason"] == ""

    def test_roundtrip_parse_and_format(self, adapter, pre_tool_use_bash_payload):
        """Parse event -> extract request -> validate -> format response."""
        # Parse
        stdin_data = json.dumps(pre_tool_use_bash_payload)
        event = adapter.parse_event(stdin_data)

        # Extract
        req = adapter.parse_pre_tool_use(event.payload)
        assert req.tool_name == "Bash"
        assert req.command == "git status"

        # Validate (mock business logic)
        validation = ValidationResult(allowed=True, reason="Safe read-only command", tier="T0")

        # Format
        resp = adapter.format_validation_response(validation)
        assert resp.exit_code == 0
        assert resp.output["hookSpecificOutput"]["permissionDecision"] == "allow"

    def test_all_p0_event_types_parseable(self, adapter):
        """All P0 event types can be parsed."""
        for event_name in ["PreToolUse", "PostToolUse", "SubagentStop"]:
            stdin_data = json.dumps({
                "hook_event_name": event_name,
                "session_id": "s1",
            })
            event = adapter.parse_event(stdin_data)
            assert event.event_type.value == event_name


# ============================================================================
# TestIsProtected: mutation-targeted tests for _is_protected in
# _adapt_write_edit (L948-965 of hooks/adapters/claude_code.py).
#
# The 24 surviving mutants from the baseline (mutation-bash-validator-
# claude-code-baseline.md) are driven to zero by this class.
#
# Strategy: call _adapt_write_edit directly with is_subagent=False so that
# the foreground path (request_consent -> format_ask_response) is exercised
# without needing DB.  Protected paths must return permissionDecision=="ask";
# non-protected paths must return the pass-through (output={}, exit_code=0).
# ============================================================================


def _hooks_dir():
    """An install-shaped hooks/ directory (not this repo's own checkout).

    Protection follows the installation, not the repository (decision
    decision_gaia_proteccion_sigue_a_la_instalacion_no_al_repo): a path under
    THIS checkout's own hooks/ is no longer protected, so the fixtures below
    need a path shaped like a live install (`.claude/hooks/...`) to still
    exercise is_protected_hook_path's "ask" branch. The predicate only
    inspects the path string (no file I/O), so the target need not exist on
    disk -- and neither did it when this pointed at the real checkout."""
    return Path.home() / ".claude" / "hooks"


def _protected_py():
    """A .py path inside an install-shaped hooks/ that must always be protected."""
    return str(_hooks_dir() / "modules" / "security" / "approval_grants.py")


def _protected_json():
    """A .json path inside an install-shaped hooks/ that must always be
    protected (kills the < ".md" and <= ".md" operator mutants on L956)."""
    return str(_hooks_dir() / "hooks.json")


def _exempt_md():
    """A .md path inside an install-shaped hooks/ that must be EXEMPT from
    protection."""
    return str(_hooks_dir() / "README.md")


class TestIsProtected:
    """Mutation-killing tests for _is_protected (L948-965).

    Triage of the 24 baseline survivors:
    - All 24 are KILLABLE (real coverage gaps); none are equivalent.
    - Tests are organised by the source-line they target; the mutant
      stable-ids are annotated inline so coverage is traceable.
    """

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _is_protected(response: HookResponse) -> bool:
        """True when the adapter refused the main-session write as protected and sent it to a specialist."""
        output = response.output.get("hookSpecificOutput", {})
        return output.get("permissionDecision") == "deny" and output.get(
            "permissionDecisionReason", ""
        ).startswith("[PROTECTED_PATH]")

    @staticmethod
    def _is_passthrough(response: HookResponse) -> bool:
        """True when the adapter returned the pass-through (allow) response."""
        return response.output == {} and response.exit_code == 0

    # ------------------------------------------------------------------
    # L948-953: p.resolve() exception path
    # Mutant: ExceptionReplacer|952:19-952:28|5
    # ------------------------------------------------------------------

    def test_resolve_exception_falls_back_to_raw_path(self, adapter, monkeypatch, tmp_path):
        """When p.resolve() raises, the adapter falls back to the raw Path.

        The ExceptionReplacer mutant narrows the caught class, so a broader
        exception would propagate and crash the adapter.  We verify that even
        after a mocked OSError the function still works correctly: a settings
        path that contains .claude in its *raw* parts is still protected.
        """
        # Construct a synthetic raw path whose .parts already contain '.claude'
        # so rp = p (the fallback) is sufficient to find the '.claude' component.
        synthetic = tmp_path / ".claude" / "settings.json"
        synthetic.parent.mkdir(parents=True)
        synthetic.touch()

        import pathlib
        original_resolve = pathlib.Path.resolve

        def _exploding_resolve(self, *args, **kwargs):
            if str(self) == str(synthetic):
                raise OSError("simulated resolve failure")
            return original_resolve(self, *args, **kwargs)

        monkeypatch.setattr(pathlib.Path, "resolve", _exploding_resolve)

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(synthetic)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "When resolve() raises, the raw path fallback must still detect "
            ".claude and protect the settings file — kills ExceptionReplacer|952"
        )

    # ------------------------------------------------------------------
    # L955-958: hooks-dir .md exemption
    # Mutants: AddNot|956|45, Eq_Gt|956|6, Eq_GtE|956|6, Eq_Is|956|6,
    #          Eq_IsNot|956|6, Eq_Lt|956|6, Eq_LtE|956|6, Eq_NotEq|956|6,
    #          ReplaceFalseWithTrue|957|3
    # ------------------------------------------------------------------

    def test_hooks_dir_py_file_is_protected(self, adapter):
        """A .py file inside the hooks directory must always be blocked.

        Kills: ReplaceTrueWithFalse|958|7 (return True → return False)
        """
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": _protected_py()}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "Writing a .py file inside the hooks directory must be blocked — "
            "kills ReplaceTrueWithFalse|958:23-958:27|7"
        )

    def test_hooks_dir_json_file_is_protected(self, adapter):
        """A .json file inside the hooks directory must be blocked.

        .json < .md and .json <= .md lexicographically; if the operator were
        mutated to < or <=, a .json file would be *falsely exempt*.
        Kills: Eq_Lt|956|6, Eq_LtE|956|6
        """
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": _protected_json()}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "A .json file inside hooks/ must be protected — kills the "
            "< and <= comparison operator mutants on L956"
        )

    def test_hooks_dir_toml_file_is_protected(self, adapter):
        """A .toml file inside the hooks directory must be blocked.

        .toml > .md lexicographically; if the operator were mutated to >,
        >= or !=, non-.md files would be *falsely exempt*.
        Kills: Eq_Gt|956|6, Eq_GtE|956|6, Eq_NotEq|956|6
        """
        toml_path = str(_hooks_dir() / "some-config.toml")
        # The file doesn't need to exist — _is_protected only inspects the
        # *path string*; resolve() may return the non-existent path unchanged.
        resp = adapter._adapt_write_edit(
            "Edit", {"file_path": toml_path}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "A .toml file inside hooks/ must be protected — kills Eq_Gt, "
            "Eq_GtE, Eq_NotEq mutants on L956"
        )

    def test_hooks_dir_md_file_is_NOT_protected(self, adapter):
        """A .md file inside the hooks directory must be EXEMPT.

        .md files are documentation; they don't execute code.  The md-exemption
        clause must return False, not True.
        Kills: AddNot|956|45, ReplaceFalseWithTrue|957|3, Eq_Is|956|6,
               Eq_IsNot|956|6 (IsNot makes ALL files exempt, so any non-.md
               test above already catches it; this test specifically guards
               the .md → False return).
        """
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": _exempt_md()}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            ".md files inside hooks/ are documentation — they must pass "
            "through (exempt from protection). Kills AddNot|956|45, "
            "ReplaceFalseWithTrue|957|3, and Eq_Is|956|6"
        )

    def test_hooks_dir_py_is_protected_confirms_md_exemption_is_not_total(self, adapter):
        """Cross-check: .py in hooks/ is protected AND .md is not.

        When the 'is not .md' mutant (Eq_IsNot, making ALL hooks files exempt)
        is active, BOTH this test and test_hooks_dir_py_file_is_protected fail.
        Having both assertions in the same run ensures the mutant is caught
        even if one test would accidentally pass.
        Kills: Eq_IsNot|956|6
        """
        py_resp = adapter._adapt_write_edit(
            "Write", {"file_path": _protected_py()}, is_subagent=False
        )
        md_resp = adapter._adapt_write_edit(
            "Write", {"file_path": _exempt_md()}, is_subagent=False
        )
        assert self._is_protected(py_resp), ".py in hooks/ must be protected"
        assert self._is_passthrough(md_resp), ".md in hooks/ must be exempt"

    # ------------------------------------------------------------------
    # L959: ValueError exception handler for relative_to()
    # Mutant: ExceptionReplacer|959:19-959:29|6
    # ------------------------------------------------------------------

    def test_value_error_from_relative_to_is_caught(self, adapter, tmp_path):
        """A path outside hooks_dir triggers ValueError in relative_to();
        the handler must catch it and continue to the settings check.

        If the ExceptionReplacer mutant narrows to a non-ValueError class, the
        exception propagates and the adapter crashes instead of inspecting the
        settings name.
        """
        # A path that is NOT inside hooks_dir but IS settings.json in .claude
        external_settings = tmp_path / ".claude" / "settings.json"
        external_settings.parent.mkdir()
        external_settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(external_settings)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "ValueError from relative_to() must be caught so the settings "
            "check on L961 can run — kills ExceptionReplacer|959:19-959:29|6"
        )

    # ------------------------------------------------------------------
    # L961: p.name in (...) settings name check
    # Mutant: AddNot|961|46
    # ------------------------------------------------------------------

    def test_settings_json_in_claude_is_protected(self, adapter, tmp_path):
        """settings.json inside a .claude directory must be blocked.

        Kills: AddNot|961|46 (inverts the name check, letting settings slip
        through), ZeroIterationForLoop|962|0 (loop never runs),
        ReplaceTrueWithFalse|964|8 (return False when .claude found),
        ReplaceFalseWithTrue|965|4 (final return True — over-blocks).
        """
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        settings = claude_dir / "settings.json"
        settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(settings)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "settings.json inside .claude must be protected — kills "
            "AddNot|961|46, ZeroIterationForLoop|962|0, "
            "ReplaceTrueWithFalse|964|8"
        )

    def test_settings_local_json_in_claude_is_protected(self, adapter, tmp_path):
        """settings.local.json inside a .claude directory must be blocked.

        Separate from settings.json: both names must be in the protected set.
        """
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        settings_local = claude_dir / "settings.local.json"
        settings_local.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(settings_local)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "settings.local.json inside .claude must be protected"
        )

    def test_settings_json_outside_claude_is_NOT_protected(self, adapter, tmp_path):
        """settings.json NOT under a .claude directory must pass through.

        This test prevents AddNot|961|46 (inverted name check) from silently
        over-blocking legitimate settings files in the user's project.
        Also kills ReplaceFalseWithTrue|965|4 (final return True = everything
        protected): a random settings.json would wrongly be blocked.
        """
        # No .claude component anywhere in the path
        project_settings = tmp_path / "project" / "settings.json"
        project_settings.parent.mkdir()
        project_settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(project_settings)}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            "settings.json without a .claude component must NOT be protected — "
            "kills AddNot|961|46 and ReplaceFalseWithTrue|965|4"
        )

    # ------------------------------------------------------------------
    # L962-963: for-loop and part == ".claude" check
    # Mutants: ZeroIterationForLoop|962|0, AddNot|963|47,
    #          Eq_Gt|963|7, Eq_GtE|963|7, Eq_Is|963|7, Eq_IsNot|963|7,
    #          Eq_Lt|963|7, Eq_LtE|963|7, Eq_NotEq|963|7
    # ------------------------------------------------------------------

    def test_deeply_nested_claude_settings_is_protected(self, adapter, tmp_path):
        """A settings.json several levels inside a .claude directory must be
        blocked — the for loop must iterate all parts.

        Kills: ZeroIterationForLoop|962|0 (loop skipped entirely),
               Eq_Gt|963|7 and Eq_GtE|963|7 (home > .claude, user > .claude,
               so they trip on the wrong part),
               Eq_NotEq|963|7 (returns True on every non-.claude part).
        """
        deep = tmp_path / "workspaces" / "projectA" / ".claude" / "sub" / "settings.json"
        deep.parent.mkdir(parents=True)
        deep.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(deep)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "settings.json deeply nested under .claude/ must be protected — "
            "kills ZeroIterationForLoop|962|0 and comparison mutants on L963"
        )

    def test_claude_string_identity_not_used(self, adapter, tmp_path):
        """The part == '.claude' check must not rely on string interning (is).

        CPython does not intern path components from Path.parts, so
        part is '.claude' returns False in practice. The Eq_Is mutant
        therefore leaves settings.json unprotected.
        """
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        settings = claude_dir / "settings.json"
        settings.touch()

        # Construct the path through a string round-trip to defeat any
        # accidental interning of the literal constant.
        path_str = str(settings)
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": path_str}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "Protection must not depend on string interning — "
            "kills Eq_Is|963:28-963:30|7"
        )

    def test_part_is_not_clause_does_not_over_block(self, adapter, tmp_path):
        """When the part == '.claude' check is inverted (IsNot mutant), every
        part that is NOT '.claude' triggers return True, which over-blocks all
        settings.json files regardless of path.  A legitimate settings.json
        without .claude must not be blocked.

        Kills: Eq_IsNot|963|7
        """
        # Path whose .parts contain only non-.claude components
        project_dir = tmp_path / "myproject" / "config"
        project_dir.mkdir(parents=True)
        settings = project_dir / "settings.json"
        settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(settings)}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            "settings.json without .claude must NOT be blocked — "
            "kills Eq_IsNot|963:28-963:30|7"
        )

    def test_lt_lte_operator_does_not_over_block_settings(self, adapter, tmp_path):
        """Parts before '.claude' in lexicographic order (e.g. '/', 'home')
        satisfy part < '.claude' and part <= '.claude' but are NOT '.claude'.

        If the operator is mutated to < or <=, those earlier path parts would
        trigger return True and over-block any settings.json regardless of path.
        """
        # A path like /tmp/... whose first parts ("/", "tmp", ...) are all
        # lexicographically < ".claude" (since "/" < "." and digit < letter).
        # With the Lt mutant active, the loop would return True on the first
        # part ("/"), so a non-.claude path would be wrongly blocked.
        # We guard with the test_settings_json_outside_claude_is_NOT_protected
        # test above (same assertion, different reasoning angle).
        #
        # Here we construct a path that starts with a part strictly less than
        # ".claude" and verify it still passes through.
        project_dir = tmp_path / "aaa" / "bbb"
        project_dir.mkdir(parents=True)
        settings = project_dir / "settings.json"
        settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(settings)}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            "Parts before .claude lexicographically must NOT trigger protection — "
            "kills Eq_Lt|963|7 and Eq_LtE|963|7"
        )

    # ------------------------------------------------------------------
    # L964: return True when .claude found
    # Mutant: ReplaceTrueWithFalse|964|8
    # (also killed by test_settings_json_in_claude_is_protected above)
    # ------------------------------------------------------------------

    def test_settings_json_in_dotclaude_workspace_is_protected(self, adapter, tmp_path):
        """Confirm .claude/settings.json protection from a workspace-like path.

        This is a separate scenario from the tmp_path variant above: simulates
        a real user workspace (e.g. /home/user/ws/me/.claude/settings.json).
        Kills: ReplaceTrueWithFalse|964:31-964:35|8
        """
        workspace = tmp_path / "ws" / "me"
        workspace.mkdir(parents=True)
        claude_dir = workspace / ".claude"
        claude_dir.mkdir()
        settings = claude_dir / "settings.json"
        settings.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(settings)}, is_subagent=False
        )
        assert self._is_protected(resp), (
            "Workspace .claude/settings.json must be protected — "
            "kills ReplaceTrueWithFalse|964:31-964:35|8"
        )

    # ------------------------------------------------------------------
    # L965: final return False
    # Mutant: ReplaceFalseWithTrue|965|4
    # (also covered by test_settings_json_outside_claude_is_NOT_protected)
    # ------------------------------------------------------------------

    def test_regular_file_is_NOT_protected(self, adapter, tmp_path):
        """A regular file (not in hooks_dir, not settings in .claude) must
        pass through — protects against the final return False → True mutation
        which would cause every single file to be blocked.

        Kills: ReplaceFalseWithTrue|965:19-965:24|4
        """
        regular = tmp_path / "project" / "main.py"
        regular.parent.mkdir()
        regular.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(regular)}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            "An ordinary project file must NOT be blocked — "
            "kills ReplaceFalseWithTrue|965:19-965:24|4"
        )

    def test_non_settings_name_in_claude_is_NOT_protected(self, adapter, tmp_path):
        """A file with a non-settings name inside .claude must pass through.

        The name guard on L961 must be precise: only settings.json and
        settings.local.json are covered; arbitrary files in .claude are not.
        Guards against AddNot|963|47 which would flip every non-.claude part
        check and over-block config.yaml or other files.
        """
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        other = claude_dir / "config.yaml"
        other.touch()

        resp = adapter._adapt_write_edit(
            "Write", {"file_path": str(other)}, is_subagent=False
        )
        assert self._is_passthrough(resp), (
            "config.yaml inside .claude must NOT be protected (only "
            "settings.json / settings.local.json are) — guards AddNot|963|47"
        )

    @pytest.mark.parametrize("parameters", [{"file_path": ""}, {}])
    def test_a_write_naming_no_file_path_is_refused(self, adapter, parameters):
        """The protected-path gate cannot judge a write that names no file, so it does not run."""
        for is_subagent in (False, True):
            resp = adapter._adapt_write_edit("Write", parameters, is_subagent=is_subagent)
            assert resp.output["hookSpecificOutput"]["permissionDecision"] == "deny", resp.output

    @pytest.mark.parametrize("tool, parameters", [
        ("Write", {"file_path": "notes.txt", "content": "hi"}),
        ("Edit", {"file_path": "notes.txt", "old_string": "hi", "new_string": "ho"}),
        ("MultiEdit", {"file_path": "notes.txt", "edits": [{"old_string": "hi", "new_string": "ho"}]}),
        ("NotebookEdit", {"notebook_path": "book.ipynb", "new_source": "print(1)", "edit_mode": "replace"}),
    ])
    def test_every_file_tool_names_its_file_and_an_ordinary_write_runs(self, adapter, tmp_path, tool, parameters):
        """Each Claude Code file tool's own path key reaches the gate, so an ordinary write is not refused for naming no file."""
        parameters = {key: str(tmp_path / value) if key.endswith("_path") else value for key, value in parameters.items()}
        event = adapter.parse_event(json.dumps({
            "session_id": "ses-file-tools", "transcript_path": "/nonexistent/transcript.jsonl",
            "cwd": str(tmp_path), "permission_mode": "acceptEdits", "hook_event_name": "PreToolUse",
            "agent_id": "a0f1e2d3c4b5a6978", "agent_type": "developer", "tool_name": tool,
            "tool_input": parameters, "tool_use_id": f"toolu_{tool}",
        }))
        output = adapter.adapt_pre_tool_use(event).output
        assert output.get("hookSpecificOutput", {}).get("permissionDecision", "allow") == "allow", output
        assert "names no file_path" not in json.dumps(adapter._adapt_write_edit(tool, parameters).output)


# ============================================================================
# TestArtifactSkillReminder: the advisory once-per-turn reminder added to
# _adapt_write_edit's non-protected-path branch (artifact_skill_reminder.py).
# ============================================================================


class TestArtifactSkillReminder:
    """A non-protected subagent Write/Edit of a governed extension (e.g.
    .py) gets a one-shot 'allow' reminder naming the governing skill. Never
    blocks; never fires for the foreground path; never repeats within a
    turn for the same skill.

    The reminder text must travel in ``additionalContext`` -- with
    ``permissionDecision: "allow"``, Claude Code's own hook contract
    surfaces ``permissionDecisionReason`` only in logs and the debug
    transcript, never to the model (``code.claude.com/docs/en/hooks.md``,
    "PreToolUse decision control"), so a reminder placed only there is
    inert: the agent never sees it. ``additionalContext`` is the documented
    channel for text Claude should read, and it can coexist with
    ``permissionDecision``/``permissionDecisionReason`` in the same
    ``hookSpecificOutput``.
    """

    @pytest.fixture(autouse=True)
    def _isolated_reminder_cache(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            artifact_skill_reminder, "REMINDER_CACHE_DIR", tmp_path / "reminders",
        )

    @staticmethod
    def _reminder_context(response: HookResponse):
        """The additionalContext if the response carries one, else None.

        This is the channel the agent actually reads -- see the class
        docstring on why permissionDecisionReason is not a substitute.
        """
        return response.output.get("hookSpecificOutput", {}).get(
            "additionalContext"
        )

    def test_subagent_write_of_governed_extension_reminds_once(self, adapter, tmp_path):
        target = str(tmp_path / "project" / "main.py")
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": target},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )
        context = self._reminder_context(resp)
        assert context is not None, "first governed write this turn must remind"
        assert "code-standards" in context
        assert resp.output["hookSpecificOutput"]["permissionDecision"] == "allow"
        assert resp.exit_code == 0

    def test_reminder_does_not_rely_on_permissionDecisionReason_as_the_channel(
        self, adapter, tmp_path,
    ):
        """Documents WHY the reminder cannot travel in
        permissionDecisionReason: with permissionDecision "allow", Claude
        Code's hook contract surfaces that field only in logs and the debug
        transcript, never to the model. A permissionDecisionReason may still
        be present (e.g. for the audit log), but it must not be the sole or
        primary carrier of the reminder text -- additionalContext must carry
        it independently of whatever permissionDecisionReason says. This
        guards against a future edit reverting the fix because
        permissionDecisionReason "looks redundant" with additionalContext."""
        target = str(tmp_path / "project" / "main.py")
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": target},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )
        hook_specific = resp.output["hookSpecificOutput"]
        assert hook_specific["permissionDecision"] == "allow", (
            "the decision must stay 'allow' -- this is what guarantees the "
            "reminder never blocks or prompts the user"
        )
        assert "code-standards" in hook_specific.get("additionalContext", ""), (
            "the skill name must reach the agent via additionalContext -- "
            "the only field Claude Code delivers to the model when the "
            "decision is 'allow'"
        )

    def test_second_write_same_turn_same_skill_does_not_repeat(self, adapter, tmp_path):
        first = str(tmp_path / "project" / "main.py")
        second = str(tmp_path / "project" / "other.py")

        resp1 = adapter._adapt_write_edit(
            "Write", {"file_path": first},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )
        resp2 = adapter._adapt_write_edit(
            "Write", {"file_path": second},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )

        assert self._reminder_context(resp1) is not None, (
            "first governed write this turn must remind"
        )
        assert resp2.output == {} and resp2.exit_code == 0, (
            "second governed write in the SAME turn must not repeat the "
            "reminder -- dedup is once per turn, per artifact class"
        )

    def test_different_agent_id_is_a_fresh_turn_and_reminds_again(self, adapter, tmp_path):
        first = str(tmp_path / "project" / "main.py")
        second = str(tmp_path / "project" / "other.py")

        adapter._adapt_write_edit(
            "Write", {"file_path": first},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )
        resp2 = adapter._adapt_write_edit(
            "Write", {"file_path": second},
            session_id="sess-1", is_subagent=True, agent_id="adef456",
        )
        assert self._reminder_context(resp2) is not None, (
            "a different agent_id is a different turn -- must remind again"
        )

    def test_foreground_write_never_reminds(self, adapter, tmp_path):
        """is_subagent=False (the orchestrator / foreground path) must NEVER
        trigger the reminder, regardless of extension -- exact passthrough,
        preserving the existing foreground contract other tests rely on."""
        target = str(tmp_path / "project" / "main.py")
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": target}, is_subagent=False,
        )
        assert resp.output == {} and resp.exit_code == 0, (
            "foreground writes must be an exact passthrough -- no reminder"
        )

    def test_subagent_write_without_agent_id_never_reminds(self, adapter, tmp_path):
        """is_subagent=True with an empty agent_id has nothing stable to key
        the per-turn dedup on, so it must not remind (mirrors should_remind's
        own missing-id guard)."""
        target = str(tmp_path / "project" / "main.py")
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": target},
            session_id="sess-1", is_subagent=True, agent_id="",
        )
        assert resp.output == {} and resp.exit_code == 0

    def test_unrecognized_extension_never_reminds(self, adapter, tmp_path):
        """A .txt file maps to no governing skill in artifact_skill_map --
        must pass through exactly, never reminding."""
        target = str(tmp_path / "project" / "notes.txt")
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": target},
            session_id="sess-1", is_subagent=True, agent_id="aabc123",
        )
        assert resp.output == {} and resp.exit_code == 0, (
            "an extension with no artifact_skill_map rule must never remind"
        )

    def test_protected_path_takes_priority_over_reminder(self, adapter):
        """A protected .py file inside hooks/ must still be blocked (ask) --
        the reminder branch is only reachable for non-protected paths. Uses
        the foreground path (is_subagent=False), like TestIsProtected above,
        so this stays a pure _is_protected check with no DB dependency."""
        protected = _protected_py()
        resp = adapter._adapt_write_edit(
            "Write", {"file_path": protected}, is_subagent=False,
        )
        assert (
            resp.output.get("hookSpecificOutput", {}).get("permissionDecision")
            != "allow"
        ), "a protected path must not be silently allowed via the reminder branch"


