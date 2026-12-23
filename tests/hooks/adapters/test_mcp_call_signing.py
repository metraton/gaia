"""Gate 2459: an MCP call that changes something is signed once, as the exact call, on the payloads the pinned hosts send."""

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

import pytest

from tests.hooks.adapters.test_codex import ROOT, SESSION, codex  # noqa: F401
from tests.hooks.adapters.test_codex_consent import approve, events

sys.path[:0] = [str(ROOT), str(ROOT / "hooks")]

from adapters.claude_code import ClaudeCodeAdapter
from adapters.codex import CodexAdapter, permission_decision
from gaia.approvals import core, store, surface
from gaia.approvals.effects import step_effects
from gaia.approvals.mcp_text import UnsignableCall, call_text, parse_text
from modules.security.mcp_calls import judge

PAYLOADS = json.loads((Path(__file__).parent / "fixtures" / "mcp_host_payloads.json").read_text(encoding="utf-8"))
ADAPTERS = {"claude_code": ClaudeCodeAdapter, "codex": CodexAdapter}
DELETE = "mcp__tracker__delete_issue"
APPROVAL = re.compile(r"P-[0-9a-f]{32}")
CHILD, SIBLING = "01a2a0b1-9f90-7e40-b6cb-457588a734f8", "01a2a0b1-9f90-7e40-b6cb-457588a734f9"
OPERATOR = (ROOT / "agents" / "gaia-operator.md").read_text(encoding="utf-8")


class Host:
    """One host's adapter fed that host's captured payloads."""

    def __init__(self, name: str, folder):
        self.name, self.folder, self.adapter = name, folder, ADAPTERS[name]()

    def payload(self, kind: str, call: str, tool=DELETE, arguments=None, agent=CHILD, agent_type="developer") -> dict:
        payload = {**PAYLOADS[self.name][kind], "session_id": SESSION, "cwd": str(self.folder.workspace),
                   "tool_name": tool, "tool_input": {"id": 7} if arguments is None else arguments,
                   "tool_use_id": call, "agent_id": agent, "agent_type": agent_type}
        return {key: value for key, value in payload.items() if value is not None}

    def before(self, tool=DELETE, arguments=None, *, call="", **who) -> tuple[str, str]:
        """``(call id, the refusal's text or "")`` of one call before it runs."""
        call = call or f"call-{uuid.uuid4().hex}"
        event = self.adapter.parse_event(json.dumps(self.payload("before", call, tool, arguments, **who)))
        answer = self.adapter.adapt_pre_tool_use(event)
        decided = answer.output.get("hookSpecificOutput", {}) if isinstance(answer.output, dict) else {}
        refused = answer.exit_code == 2 or decided.get("permissionDecision") in ("deny", "ask")
        return call, (decided.get("permissionDecisionReason") or str(answer.output)) if refused else ""

    def report(self, kind: str, call: str, **changes) -> None:
        event = self.adapter.parse_event(json.dumps({**self.payload(kind, call), **changes}))
        self.adapter.adapt_post_tool_use(event)

    def granted(self, arguments=None) -> str:
        """The id of an approved request for the delete call."""
        approval_id = APPROVAL.findall(self.before(arguments=arguments)[1])[-1]
        approve(self.folder, approval_id)
        return approval_id


@pytest.fixture(params=sorted(ADAPTERS))
def host(request, codex, monkeypatch):  # noqa: F811
    for name, value in codex.env.items():
        monkeypatch.setenv(name, value)
    return Host(request.param, codex)


def grant_status(approval_id: str) -> str:
    con = store._open_db()
    try:
        return con.execute("SELECT status FROM approval_grants WHERE approval_id = ?", (approval_id,)).fetchone()[0]
    finally:
        con.close()


def requested(folder, arguments: dict) -> str:
    return core.request_command_set(
        [{"command": call_text(DELETE, arguments), "cwd": str(folder.workspace)}], what="Delete one issue.",
        question="Delete it?", rollback="It cannot be undone.", verification="The issue is gone.",
        shared_state="The tracker.", rationale="Gate 2459.", on_failure="The issue stays.",
        session_id=SESSION, agent_id="developer", turn=CHILD)


def test_a_change_waits_for_a_signature_and_a_read_does_not(host):
    assert APPROVAL.search(host.before()[1])
    for tool in ("mcp__tracker__get_issue", *re.findall(r"mcp__claude_ai_Microsoft_365__\w+", OPERATOR)):
        assert host.before(tool)[1] == "", tool


@pytest.mark.parametrize("leaf", ["get_or_create_item", "addComment", "archive_thread", "frobnicate_widget",
                                  "search_and__DeleteIssue", "force-delete", "ISSUE_DELETE"])
def test_a_change_word_anywhere_or_no_known_verb_asks(host, leaf):
    assert APPROVAL.search(host.before(f"mcp__tracker__{leaf}")[1])


@pytest.mark.parametrize("name", ["mcp__tracker", "mcp____get_issue", "mcp__tracker__get_\u0456ssue", "mcp__tracker__get issue"])
def test_a_name_a_person_would_misread_is_refused_with_no_approval(host, name):
    reason = host.before(name)[1]
    assert reason and not APPROVAL.search(reason)


def test_a_grant_runs_its_own_call_once_and_nothing_else(host):
    signed = {"note": "caf\u00e9", "id": 7}
    approval_id = host.granted(signed)
    for other in ({"note": "caf\u00e9", "id": 8}, {"note": "cafe\u0301", "id": 7}, {"note": "caf\u00e9", "id": 7.0},
                  {"note": "caf\u00e9 ", "id": 7}, {"note": "caf\u00e9", "id": "7"}, {"note": "caf\u00e9"}):
        assert APPROVAL.findall(host.before(arguments=other)[1])[-1] != approval_id, other
    assert APPROVAL.findall(host.before(arguments=signed, agent=SIBLING)[1])[-1] != approval_id
    assert host.before("mcp__trackers__delete_issue", signed)[1]
    call, refused = host.before(arguments={"id": 7, "note": "caf\u00e9"})
    assert refused == ""
    assert host.before(arguments=signed)[1], "a second call ran while the first held the grant"
    host.report("after", call, tool_input=signed)
    assert grant_status(approval_id) == "CONSUMED"
    assert APPROVAL.findall(host.before(arguments=signed)[1])[-1] != approval_id


def test_an_outcome_the_host_never_reported_never_frees_the_grant(host, monkeypatch):
    from gaia.store import writer

    host.granted()
    assert host.before()[1] == ""
    monkeypatch.setattr(writer, "PLAN_COMMAND_RESERVATION_TTL_MINUTES", -1)
    assert "may have run" in host.before()[1]


def test_the_shell_cannot_spend_or_reopen_an_mcp_grant(host):
    approval_id, text = host.granted(), call_text(DELETE, {"id": 7})
    host.before("Bash", {"command": text})
    assert core.match_command(text, cwd=str(host.folder.workspace), session_id=SESSION, agent_id="developer",
                              tool_use_id="shell-1", turn=CHILD) is None
    assert grant_status(approval_id) == "PENDING"
    assert host.before()[1] == ""


def test_the_close_records_the_host_report_and_no_exit_status(host):
    approval_id = host.granted()
    call, _ = host.before()
    host.report("after", call)
    [closed] = events(host.folder, approval_id, "EXECUTED")
    assert closed["exit_code"] is None and closed["tool_use_id"] == call


def test_claude_code_spends_a_failed_call_and_releases_one_its_classifier_refused(host):
    if host.name != "claude_code":
        pytest.skip("Codex 0.178.0 reports neither a failed nor a refused MCP call")
    refused = host.granted()
    call, _ = host.before()
    host.report("before", call, hook_event_name="PermissionDenied", reason="refused by the classifier")
    assert grant_status(refused) == "PENDING"
    call, reason = host.before()
    assert reason == ""
    host.report("failed", call, error="The user doesn't want to proceed with this tool use")
    assert grant_status(refused) == "FAILED", "text the MCP server wrote gave the signature back"


def test_codex_lets_only_the_admitted_call_past_its_own_prompt(codex, monkeypatch):  # noqa: F811
    for name, value in codex.env.items():
        monkeypatch.setenv(name, value)
    host = Host("codex", codex)
    ask = lambda **changes: permission_decision({**host.payload("permission", ""), **changes})[0]  # noqa: E731
    host.granted()
    assert ask() == "deny"
    assert host.before()[1] == ""
    assert ask() == "allow"
    assert (ask(tool_input={"id": 8}), ask(agent_id=SIBLING)) == ("deny", "deny")
    assert ask(tool_name="mcp__tracker__get_issue") == "allow"


def test_the_main_session_reads_and_never_gets_an_approval_to_change(host):
    main = {"agent": None, "agent_type": None}
    assert host.before("mcp__tracker__get_issue", **main)[1] == ""
    refused = host.before(**main)[1]
    assert "DELEGATION REQUIRED" in refused and not APPROVAL.search(refused)


def test_gaias_own_tools_are_never_signed_and_a_command_stays_ungated(host):
    if host.name == "claude_code":
        assert host.before("mcp__gaia__compact_when_idle", {}, agent=None, agent_type="gaia-orchestrator")[1] == ""
    else:
        assert host.before("mcp__gaia__signature", {"approval_id": requested(host.folder, {"id": 7})},
                           agent=None, agent_type=None)[1] == ""
    assert "[UNGATED_SHELL]" in host.before("mcp__tracker__get_issue", {"command": "ls"})[1]


def test_the_question_shows_the_server_the_tool_and_the_exact_arguments(host):
    arguments = {"id": 7, "note": "a \"quoted\" `word`; it's $HOME\nline two \u202e" + "x" * 20_000}
    approval_id = requested(host.folder, arguments)
    payload = json.loads(store.get_by_id(approval_id)["payload_json"])
    text = call_text(DELETE, arguments)
    assert payload["command_set"][0]["command"] == text and parse_text(text) == (DELETE, arguments)
    shown = json.dumps(surface.render(payload, approval_id).questions, ensure_ascii=False, default=vars)
    [effect] = step_effects(payload["command_set"][0])
    assert (effect.verb, effect.where) == ("Calls", "delete_issue on tracker")
    assert json.dumps(text, ensure_ascii=False)[1:-1] in shown


@pytest.mark.parametrize("text", [
    f'{DELETE} {{"id": 7}}', f'{DELETE} {{"b":1,"a":2}}', f'{DELETE} {{"id":8,"id":7}}', f'{DELETE} {{"id":NaN}}',
    f'{DELETE}  {{"id":7}}', f'{DELETE} [7]', DELETE, f'{DELETE} {{"note":"\u0430dmin"}}', "mcp__tracker__get_issue {}",
])
def test_request_set_takes_only_the_canonical_text_of_a_change(host, text):
    from gaia.approvals.command_set import CommandSetValidationError, validate_request_set

    with pytest.raises(CommandSetValidationError):
        validate_request_set([text], cwd="/tmp")


def test_characters_a_person_would_misread_are_shown_escaped():
    text = call_text(DELETE, {"note": "\u0430dmin \u200b\u00a0\u202e\x7f \u041f\u0440\u0438\u0432\u0435\u0442 a\u00f1o \U0001f680"})
    assert text.endswith('"\\u0430dmin \\u200b\\u00a0\\u202e\\u007f \u041f\u0440\u0438\u0432\u0435\u0442 a\u00f1o \U0001f680"}')
    with pytest.raises(UnsignableCall):
        call_text(DELETE, {"id": float("inf")})
    assert judge("mcp__github__list_comments").is_free


def test_claude_code_hears_the_end_of_an_mcp_call():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    for event in ("PostToolUse", "PostToolUseFailure", "PermissionDenied"):
        assert any(re.fullmatch(entry["matcher"], DELETE) for entry in hooks[event]), event
