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
from tests.opencode.test_v2_dispatch import MAIN, _bridge, _dispatch, _start

sys.path[:0] = [str(ROOT), str(ROOT / "hooks")]

from adapters.claude_code import ClaudeCodeAdapter
from adapters.codex import CodexAdapter, permission_decision
from gaia.approvals import core, form_question, store
from gaia.approvals.display import short_id
from gaia.approvals.mcp_text import UnsignableCall, call_text, parse_text
from modules.security.mcp_calls import judge

PAYLOADS = json.loads((Path(__file__).parent / "fixtures" / "mcp_host_payloads.json").read_text(encoding="utf-8"))
DELETE = "mcp__tracker__delete_issue"
EFFECT = "⚠ Calls delete_issue on tracker  (Gaia cannot undo it)"
APPROVAL = re.compile(r"P-[0-9a-f]{32}")
CHILD, SIBLING = "01a2a0b1-9f90-7e40-b6cb-457588a734f8", "01a2a0b1-9f90-7e40-b6cb-457588a734f9"
OPERATOR = (ROOT / "agents" / "gaia-operator.md").read_text(encoding="utf-8")


class Host:
    """Claude Code's or Codex's adapter fed that host's captured payloads."""

    name, adapter_class, shell, own_tool = "", ClaudeCodeAdapter, "Bash", ("", {})

    def __init__(self, folder, monkeypatch):
        self.folder, self.adapter = folder, self.adapter_class()

    def session(self, agent=CHILD) -> str:
        """The session a request of *agent* is filed under."""
        return SESSION

    def payload(self, kind: str, call: str, tool=DELETE, arguments=None, agent=CHILD, agent_type="developer") -> dict:
        payload = {**PAYLOADS[self.name][kind], "session_id": SESSION, "cwd": str(self.folder.workspace),
                   "tool_name": tool, "tool_input": {"id": 7} if arguments is None else arguments,
                   "tool_use_id": call, "agent_id": agent, "agent_type": agent_type}
        return {key: value for key, value in payload.items() if value is not None}

    def before(self, tool=DELETE, arguments=None, **who) -> tuple[str, str]:
        """``(call id, the refusal's text or "")`` of one call before it runs."""
        call = f"call-{uuid.uuid4().hex}"
        event = self.adapter.parse_event(json.dumps(self.payload("before", call, tool, arguments, **who)))
        answer = self.adapter.adapt_pre_tool_use(event)
        decided = answer.output.get("hookSpecificOutput", {}) if isinstance(answer.output, dict) else {}
        refused = answer.exit_code == 2 or decided.get("permissionDecision") in ("deny", "ask")
        return call, (decided.get("permissionDecisionReason") or str(answer.output)) if refused else ""

    def report(self, kind: str, call: str, arguments=None, **changes) -> None:
        """Send the host's *kind* event for the end of *call*."""
        payload = {**self.payload(kind, call, arguments=arguments), **changes}
        self.adapter.adapt_post_tool_use(self.adapter.parse_event(json.dumps(payload)))

    def granted(self, arguments=None) -> str:
        """The id of an approved request for the delete call."""
        approval_id = APPROVAL.findall(self.before(arguments=arguments)[1])[-1]
        approve(self.folder, approval_id)
        return approval_id


class ClaudeCode(Host):
    name, own_tool = "claude_code", ("mcp__gaia__compact_when_idle", {})

    def screens(self, approval_id: str) -> list[str]:
        """The question with the Approve preview the host shows beside it."""
        [shown] = core.question_batch([approval_id])
        [question] = shown.questions
        return [f"{question['question']}\n\n{question['options'][0]['preview']}"]

    def report(self, kind: str, call: str, arguments=None, **changes) -> None:
        if kind == "refused":
            kind, changes = "before", {"hook_event_name": "PermissionDenied", "reason": "refused by the classifier"}
        super().report(kind, call, arguments, **changes)


class Codex(Host):
    name, adapter_class, own_tool = "codex", CodexAdapter, ("mcp__gaia__signature", {"approval_id": f"P-{'0' * 32}"})

    def screens(self, approval_id: str) -> list[str]:
        """The one message of the form."""
        return [form_question.message(approval_id)]


class OpenCode(Host):
    """OpenCode's bridge fed what the plugin sends for the host's captured events."""

    name, shell, own_tool = "opencode", "shell", ("gaia_compact_when_idle", {})

    def __init__(self, folder, monkeypatch):
        super().__init__(folder, monkeypatch)
        monkeypatch.setenv("GAIA_HOST", "opencode")
        monkeypatch.setenv("GAIA_OPENCODE_ATTESTATION_DIR", str(folder.data / "ledger"))
        for index, child in enumerate((CHILD, SIBLING)):
            assert _dispatch(f"dispatch-{index}", "project=none run the probe")["action"] == "allow"
            _start(f"dispatch-{index}", child=child)

    def screens(self, approval_id: str) -> list[str]:
        """The question, and the one Details asks again."""
        [shown] = core.question_batch([approval_id], one_per_session=True, per_command=True)
        return [question["question"] for question in (*shown.questions, *shown.details_questions)]

    def session(self, agent=CHILD) -> str:
        return agent or MAIN

    def payload(self, kind: str, call: str, tool=DELETE, arguments=None, agent=CHILD, agent_type="developer") -> dict:
        payload = {**PAYLOADS["opencode"][kind], "sessionID": self.session(agent), "id": call,
                   "input": {"id": 7} if arguments is None else arguments, "agent": agent_type or "gaia-orchestrator",
                   "agentID": agent, "rootSessionID": MAIN, "cwd": str(self.folder.workspace)}
        server, _, leaf = tool.removeprefix("mcp__").partition("__")
        if tool.startswith("mcp__"):
            payload.update(tool=f"{server}_{leaf}", mcp={"server": server, "tool": leaf})
        else:
            payload.update(tool=tool, mcp=None)
        return {key: value for key, value in payload.items() if value is not None}

    def claim(self, session: str, role: str) -> dict:
        """The identity the plugin attests *session* with."""
        ask = {"event": "identity.attest", "issuer": "opencode-runtime"}
        claim = _bridge({**ask, "sessionID": MAIN, "role": "gaia-orchestrator"})
        if session != MAIN:
            claim = _bridge({**ask, "sessionID": session, "role": role, "parentAttestation": claim["attestation"]})
        return {"role": role, "capabilities": [], "issuer": "opencode-runtime", "attestation": claim["attestation"],
                "verified": True}

    def before(self, tool=DELETE, arguments=None, **who) -> tuple[str, str]:
        call = f"call-{uuid.uuid4().hex}"
        raw = self.payload("before", call, tool, arguments, **who)
        answer = _bridge({**raw, "roleContext": self.claim(raw["sessionID"], raw["agent"])})
        return call, "" if answer["action"] == "allow" else answer["reason"]

    def report(self, kind: str, call: str, arguments=None, **changes) -> None:
        payload = self.payload(kind, call, arguments=arguments)
        if "error" in changes:
            payload["result"] = {**payload["result"], "error": changes["error"]}
        assert _bridge(payload)["action"] == "allow"


HOSTS = {kind.name: kind for kind in (ClaudeCode, Codex, OpenCode)}


def build(name: str, folder, monkeypatch) -> Host:
    for key, value in folder.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(folder.workspace)
    return HOSTS[name](folder, monkeypatch)


@pytest.fixture(params=sorted(HOSTS))
def host(request, codex, monkeypatch):  # noqa: F811
    return build(request.param, codex, monkeypatch)


def grant_status(approval_id: str) -> str:
    con = store._open_db()
    try:
        return con.execute("SELECT status FROM approval_grants WHERE approval_id = ?", (approval_id,)).fetchone()[0]
    finally:
        con.close()


def requested(host: Host, arguments: dict, *, command: str = "", folder: Path | None = None) -> str:
    return core.request_command_set(
        [{"command": command or call_text(DELETE, arguments), "cwd": str(folder or host.folder.workspace)}],
        what="Delete one issue.",
        question="Delete it?", rollback="It cannot be undone.", verification="The issue is gone.",
        shared_state="The tracker.", rationale="Gate 2459.", on_failure="The issue stays.",
        session_id=host.session(), agent_id="developer", turn=CHILD)


def test_a_change_waits_for_a_signature_and_a_read_does_not(host):
    assert APPROVAL.search(host.before()[1])
    for tool in ("mcp__tracker__get_issue", *re.findall(r"mcp__claude_ai_Microsoft_365__\w+", OPERATOR)):
        assert host.before(tool)[1] == "", tool


@pytest.mark.parametrize("leaf", ["get_or_create_item", "addComment", "archive_thread", "frobnicate_widget",
                                  "search_and__DeleteIssue", "force-delete", "ISSUE_DELETE", "search_deleteissue"])
def test_a_change_word_anywhere_or_no_known_verb_asks(host, leaf):
    assert APPROVAL.search(host.before(f"mcp__tracker__{leaf}")[1])


@pytest.mark.parametrize("leaf", ["list_comments", "get_deployments", "list_updates", "get_createtime", "query_postgres",
                                  "list_importers", "get_settings", "find_removable", "list_connections", "get_updatedat"])
def test_an_ordinary_read_with_a_change_verb_inside_a_word_stays_free(leaf):
    assert judge(f"mcp__tracker__{leaf}").is_free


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
    host.report("after", call, signed)
    assert grant_status(approval_id) == "CONSUMED"
    assert APPROVAL.findall(host.before(arguments=signed)[1])[-1] != approval_id


def test_an_outcome_the_host_never_reported_never_frees_the_grant(host, monkeypatch):
    from gaia.store import writer

    host.granted()
    assert host.before()[1] == ""
    monkeypatch.setattr(writer, "PLAN_COMMAND_RESERVATION_TTL_MINUTES", -1)
    reason = host.before()[1]
    assert "may have run" in reason and "answered No at the host's own prompt" in reason


def test_a_new_signature_naming_another_folder_replaces_the_one_whose_outcome_is_unknown(host):
    first, elsewhere = host.granted(), host.folder.workspace / "elsewhere"
    elsewhere.mkdir()
    lost, _ = host.before()
    second = requested(host, {"id": 7}, folder=elsewhere)
    assert grant_status(first) == "REVOKED"
    approve(host.folder, second)
    host.report("after", lost)
    assert grant_status(second) == "PENDING", "the lost call's report spent the new signature"
    assert host.before(arguments={"id": 8})[1]
    call, refused = host.before()
    assert refused == ""
    assert host.before()[1], "the call ran twice on one signature"
    host.report("after", call)
    assert (grant_status(first), grant_status(second)) == ("REVOKED", "CONSUMED")


def test_a_shell_command_signed_for_one_folder_keeps_its_signature_when_another_folder_asks(host):
    elsewhere = host.folder.workspace / "elsewhere"
    elsewhere.mkdir()
    first = requested(host, {}, command="git push origin main")
    approve(host.folder, first)
    requested(host, {}, command="git push origin main", folder=elsewhere)
    assert grant_status(first) == "PENDING"


@pytest.mark.parametrize("failed", [False, True])
def test_the_shell_cannot_spend_or_reopen_an_mcp_grant(host, failed):
    """Claude Code lets a line that is no command Gaia knows reach the shell; it must not touch the signature."""
    approval_id, text = host.granted(), call_text(DELETE, {"id": 7})
    if failed and host.name == "codex":
        pytest.skip("Codex 0.178.0 reports no failed MCP call")
    if failed:
        call, _ = host.before()
        host.report("failed", call)
    expected = "FAILED" if failed else "PENDING"
    refused = host.before(host.shell, {"command": text})[1]
    if host.name == "claude_code":
        assert refused == ""
    assert core.match_command(text, cwd=str(host.folder.workspace), session_id=host.session(), agent_id="developer",
                              tool_use_id="shell-1", turn=CHILD) is None
    assert grant_status(approval_id) == expected
    assert bool(host.before()[1]) is failed


def test_the_close_records_the_host_report_and_no_exit_status(host):
    approval_id = host.granted()
    call, _ = host.before()
    host.report("after", call)
    [closed] = events(host.folder, approval_id, "EXECUTED")
    assert closed["exit_code"] is None and closed["tool_use_id"] == call


def test_a_call_the_host_refused_gives_its_signature_back_and_a_failed_one_does_not(host):
    if host.name == "codex":
        pytest.skip("Codex 0.178.0 reports neither a failed nor a refused MCP call")
    approval_id = host.granted()
    call, _ = host.before()
    host.report("refused", call)
    assert grant_status(approval_id) == "PENDING"
    call, reason = host.before()
    assert reason == ""
    host.report("failed", call, error={"claude_code": "The user doesn't want to proceed with this tool use",
                                       "opencode": "Permission denied: tracker_delete_issue"}[host.name])
    assert grant_status(approval_id) == "FAILED", "text the MCP server wrote gave the signature back"


def test_codex_lets_only_the_admitted_call_past_its_own_prompt(codex, monkeypatch):  # noqa: F811
    host = build("codex", codex, monkeypatch)
    ask = lambda **changes: permission_decision({**host.payload("permission", ""), **changes})[0]  # noqa: E731
    host.granted()
    assert ask() == "deny"
    assert host.before()[1] == ""
    assert ask() == "allow"
    assert (ask(tool_input={"id": 8}), ask(agent_id=SIBLING)) == ("deny", "deny")
    assert ask(tool_name="mcp__tracker__get_issue") == "allow"


@pytest.mark.parametrize("tool, mcp, expected", [
    ("tracker_get_issue", None, "[UNGATED_TOOL]"),
    ("mcp__tracker__get_issue", None, "[UNGATED_TOOL]"),
    ("tracker__get_issue", {"server": "tracker_", "tool": "get_issue"}, "[MCP_UNSIGNABLE]"),
    ("tracker_x", {"server": "tracker", "tool": None}, None),
])
def test_opencode_takes_only_the_plugins_match_for_an_mcp_tool(codex, monkeypatch, tool, mcp, expected):  # noqa: F811
    host = build("opencode", codex, monkeypatch)
    raw = {**host.payload("before", "call-1"), "tool": tool, "mcp": mcp}
    answer = _bridge({**raw, "roleContext": host.claim(CHILD, "developer")})
    assert answer["action"] == "deny" and (expected is None or answer["reason"].startswith(expected)), answer


def test_the_main_session_reads_and_never_gets_an_approval_to_change(host):
    main = {"agent": None, "agent_type": None}
    assert host.before("mcp__tracker__get_issue", **main)[1] == ""
    refused = host.before(**main)[1]
    assert "DELEGATION REQUIRED" in refused and not APPROVAL.search(refused)


def test_gaias_own_tools_are_never_signed_and_a_command_stays_ungated(host):
    tool, arguments = host.own_tool
    if host.name == "codex":
        arguments = {"approval_id": requested(host, {"id": 7})}
    primary = "gaia-orchestrator" if host.name == "claude_code" else None
    assert host.before(tool, arguments, agent=None, agent_type=primary)[1] == ""
    assert "[UNGATED_SHELL]" in host.before("mcp__tracker__get_issue", {"command": "ls"})[1]


def test_every_screen_shows_the_effect_and_the_whole_exact_call(host):
    arguments = {"id": 7, "note": "a \"quoted\" `word`; it's $HOME\nline two \u202e" + "x" * (400 if host.name == "codex" else 20_000)}
    approval_id = requested(host, arguments)
    payload = json.loads(store.get_by_id(approval_id)["payload_json"])
    text = call_text(DELETE, arguments)
    assert payload["command_set"][0]["command"] == text and parse_text(text) == (DELETE, arguments)
    for screen in host.screens(approval_id):
        before_the_call, found, _ = screen.partition(text)
        assert found and EFFECT in before_the_call, screen[:600]


def test_each_host_asks_the_host_contract_suites_change_in_its_own_layout(host):
    text = f'{DELETE} {{"id":7,"note":"hc f7a"}}'
    details = (f"[ GAIA-SECURITY ] [ DETAILS ] [ developer ] [ EFFECT: {EFFECT} ] [ COMMAND: {text} ] "
               "[ DOES: (sin descripción declarada) ] [ IMPACT: no declarado ] [ VERIFICATION: The issue is gone. ] "
               "[ SHARED-STATE: The tracker. ] [ ROLLBACK: It cannot be undone. ]")
    approval_id = requested(host, {"note": "hc f7a", "id": 7})
    asked = (f"Approval request · developer · 1 command\n\nDetail: Delete one issue.\n\nWhat will happen:\n{EFFECT}\n\n"
             f"Step 1: {EFFECT}\n\n`{text}`")
    assert host.screens(approval_id) == {
        "claude_code": [asked],
        "opencode": [f"[ GAIA-SECURITY ] [ AGENT-REQUEST ] [ developer ] [ EFFECT: {EFFECT} ] [ COMMAND ] [ {text} ]",
                     details],
        "codex": [f"Approval request · developer · 1 command\nDetail: Delete one issue.\n"
                  f"Type ok to run it once, or no to reject it. Anything else decides nothing.\nStep 1: {EFFECT}\n`{text}`\n\n"
                  f"What will happen:\n{EFFECT}\n\n"
                  f"Why: Gate 2459.\n\nWhat it touches: The tracker.\n\nIf it fails midway: The issue stays.\n\n"
                  f"How to undo: It cannot be undone.\n\nHow to check: The issue is gone.\n\nReference: {short_id(approval_id)}"],
    }[host.name]


@pytest.mark.parametrize("text", [
    f'{DELETE} {{"id": 7}}', f'{DELETE} {{"b":1,"a":2}}', f'{DELETE} {{"id":8,"id":7}}', f'{DELETE} {{"id":NaN}}',
    f'{DELETE}  {{"id":7}}', f'{DELETE} [7]', DELETE, f'{DELETE} {{"note":"\u0430dmin"}}', "mcp__tracker__get_issue {}",
])
def test_request_set_takes_only_the_canonical_text_of_a_change(host, text):
    from gaia.approvals.command_set import CommandSetValidationError, validate_request_set

    with pytest.raises(CommandSetValidationError):
        validate_request_set([text], cwd="/tmp")


@pytest.mark.parametrize("value, shown", [
    ("\u0430dmin", "\\u0430dmin"),
    ("\u0441\u043e\u0440", "\\u0441\\u043e\\u0440"),
    ("\u039d\u039f", "\\u039d\\u039f"),
    ("\u041f\u03c1\u0438\u0432\u0435\u0442", "\\u041f\\u03c1\\u0438\\u0432\\u0435\\u0442"),
    ("\u13aa\u13a0", "\\u13aa\\u13a0"),
    ("\u200b\u00a0\u202e\x7f", "\\u200b\\u00a0\\u202e\\u007f"),
    ("\u041f\u0440\u0438\u0432\u0435\u0442 a\u00f1o \u65e5\u672c\u306e \U0001f680", "\u041f\u0440\u0438\u0432\u0435\u0442 a\u00f1o \u65e5\u672c\u306e \U0001f680"),
])
def test_a_character_or_word_that_passes_for_another_is_shown_escaped(value, shown):
    text = call_text(DELETE, {"note": value})
    assert text.endswith(f'"{shown}"}}') and parse_text(text) == (DELETE, {"note": value})


def test_arguments_with_no_json_form_are_refused():
    with pytest.raises(UnsignableCall):
        call_text(DELETE, {"id": float("inf")})


def test_claude_code_hears_the_end_of_an_mcp_call():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    for event in ("PostToolUse", "PostToolUseFailure", "PermissionDenied"):
        assert any(re.fullmatch(entry["matcher"], DELETE) for entry in hooks[event]), event
