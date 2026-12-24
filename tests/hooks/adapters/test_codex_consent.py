"""Gate 2435: consent on Codex, through the launcher, Gaia's MCP question server and `gaia approvals run`."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys

import pytest

from tests.hooks.adapters.test_codex import ROOT, RUNTIME, SESSION, codex, denied, pre_tool, run  # noqa: F401
from tests.hooks.adapters.test_codex_identity_binding import CHILD, SIBLING, born, child_call, gaia

APPROVAL = re.compile(r"P-[0-9a-f]{32}")
QUESTION = "mcp__gaia__signature"
GAIA = str(ROOT / "bin" / "gaia")

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher; Windows runs codex_launch.ps1")


def run_line(approval_id: str, turn: str = CHILD) -> str:
    """The run line Gaia names: the recorded Python and this package's bin/gaia, both by absolute path."""
    return f"{shlex.quote(RUNTIME[0])} -I {shlex.quote(GAIA)} approvals run {approval_id} --caller {turn}"


def requested(codex, command: str) -> str:
    """The approval id the child's refused command names; the refusal also names the run line."""
    reason = denied(child_call(codex, command))
    approval_id = APPROVAL.findall(reason)[-1]
    assert run_line(approval_id) in reason, reason
    return approval_id


def request_set(codex, *commands: str) -> subprocess.CompletedProcess:
    requested(codex, commands[0])
    phrases = {"what": "Remove the test folder.", "question": "Remove it?", "rationale": "Gate 2435.",
               "rollback": "Cannot be undone.", "verification": "The folder is gone.",
               "shared-state": "Nothing shared.", "if-fails": "The folder stays."}
    words = [part for flag, text in phrases.items() for part in (f"--{flag}", text)]
    steps = [part for command in commands for part in ("--command", command)]
    return gaia(codex, "approvals", "request-set", *steps, *words, "--caller", CHILD)


def presentable(codex, *commands: str) -> str:
    """The child's refused command requested again with its phrases, as its denial's request line asks: the id to ask."""
    done = request_set(codex, *commands)
    assert done.returncode == 0, done.stderr[-2000:]
    return re.findall(r"Requested (P-[0-9a-f]{32})", done.stdout + done.stderr)[-1]


def approve(codex, approval_id: str) -> None:
    done = subprocess.run([sys.executable, str(ROOT / "bin" / "gaia"), "approvals", "approve", approval_id, "--yes"],
                          text=True, capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


def status(codex, approval_id: str) -> str:
    sys.path.insert(0, str(ROOT))
    from gaia.approvals import store

    return (store.get_by_id(approval_id) or {}).get("status", "")


def events(codex, approval_id: str, kind: str) -> list[dict]:
    sys.path.insert(0, str(ROOT))
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        rows = con.execute("SELECT payload_json, metadata_json FROM approval_events WHERE approval_id = ? "
                           "AND event_type = ? ORDER BY id", (approval_id, kind)).fetchall()
    finally:
        con.close()
    return [{**json.loads(payload or "{}"), **json.loads(metadata or "{}")} for payload, metadata in rows]


SERVER = [sys.executable, "-I", str(ROOT / "bin" / "gaia"), "approvals", "mcp-question", "--caller", "main"]


def no_new_privs():
    """Set only no_new_privs in the child, as setpriv, systemd's NoNewPrivileges or a user's own terminal may."""
    import ctypes

    assert ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) == 0


def sandbox():
    """Mark the child as Codex's Linux sandbox marks every shell it runs: no_new_privs, then a seccomp filter."""
    import ctypes

    class Instruction(ctypes.Structure):
        _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]

    class Program(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(Instruction))]

    no_new_privs()
    allow_all = Program(1, ctypes.pointer(Instruction(0x06, 0, 0, 0x7FFF0000)))
    assert ctypes.CDLL(None, use_errno=True).prctl(22, 2, ctypes.byref(allow_all), 0, 0) == 0


def ask(codex, approval_id: str, answer: dict | None, *, record: bool = True, arguments: dict | None = None,
        capabilities: dict | None = None, argv: list | None = None, sandboxed: bool = False) -> tuple[dict, list]:
    """The orchestrator's question as Codex runs it: PreToolUse of the call, then the server, the form answered with *answer*."""
    if record:
        verdict = pre_tool(codex, "main", QUESTION, {"approval_id": approval_id})
        assert verdict.get("permissionDecision") != "deny", verdict
    server = subprocess.Popen(
        argv or SERVER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        cwd=codex.workspace, env=codex.env, preexec_fn=sandbox if sandboxed else None)
    forms = []

    def send(message: dict) -> None:
        server.stdin.write(json.dumps(message) + "\n")
        server.stdin.flush()

    def receive() -> dict:
        return json.loads(server.stdout.readline())

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {"elicitation": {"form": {}}} if capabilities is None
        else capabilities, "clientInfo": {"name": "codex-mcp-client", "version": "0.178.0"}}})
    assert receive()["id"] == 1
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "signature", "arguments": arguments or {"approval_id": approval_id}}})
    while True:
        message = receive()
        if message.get("method") == "elicitation/create":
            forms.append(message["params"])
            if answer is None:
                send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
            else:
                send({"jsonrpc": "2.0", "id": message["id"], "result": answer})
            continue
        if message.get("id") == 2:
            server.stdin.close()
            server.wait(timeout=60)
            return message["result"], forms


def run_step(codex, approval_id: str, caller: str = CHILD, thread: str = CHILD) -> subprocess.CompletedProcess:
    line = run_line(approval_id, caller)
    assert child_call(codex, line).get("permissionDecision") != "deny", line
    return gaia(codex, "approvals", "run", approval_id, "--caller", caller, thread=thread)


def permission(codex, tool_name: str, tool_input: dict, actor: str = "child") -> dict:
    fields = {"agent_id": CHILD, "agent_type": "developer"} if actor == "child" else {}
    output = run(codex, "PermissionRequest", "hooks/codex_permission_request.py", actor, tool_name=tool_name,
                 tool_input=tool_input, **fields)
    return output["hookSpecificOutput"]["decision"]


@pytest.fixture
def target(codex, monkeypatch):
    monkeypatch.setenv("GAIA_DB", str(codex.data / "gaia.db"))
    monkeypatch.setenv("GAIA_DATA_DIR", str(codex.data))
    born(codex)
    folder = codex.workspace / "hc_target"
    folder.mkdir()
    return folder


def test_approve_on_gaias_form_runs_the_signed_bytes_once_through_the_run_line(codex, target):
    approval_id = presentable(codex, "rm -r hc_target")
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}})

    assert not result["isError"] and status(codex, approval_id) == "approved", result
    assert forms and "rm -r hc_target" in forms[0]["message"]
    retry = denied(child_call(codex, "rm -r hc_target"))
    assert "CODEX_SIGNED_STEP" in retry and target.is_dir(), retry
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()
    assert [event["exit_code"] for event in events(codex, approval_id, "EXECUTED")] == [0]


@pytest.mark.parametrize("answer, ends", [
    ({"action": "accept", "content": {"answer": "no"}}, "rejected"),
    ({"action": "decline"}, "rejected"),
    ({"action": "cancel"}, "pending"),
    ({"action": "accept", "content": {}}, "pending"),
    ({"action": "accept", "content": {"answer": "hola 2"}}, "pending"),
    ({"action": "accept", "content": {"answer": "ok", "note": "and more"}}, "pending"),
    (None, "pending"),
], ids=["no", "decline", "dismiss", "accepted-by-codex-itself", "other-text", "extra-field", "no-answer"])
def test_anything_but_ok_on_the_form_runs_nothing(codex, target, answer, ends):
    approval_id = presentable(codex, "rm -r hc_target")
    result, _ = ask(codex, approval_id, answer)

    assert status(codex, approval_id) == ends
    assert ("did not decide" in result["content"][0]["text"]) == (ends == "pending"), result
    assert run_step(codex, approval_id).returncode == 2 and target.is_dir()


@pytest.mark.parametrize("typed, choice", [
    ("ok", "approve"), ("OK ", "approve"), (" Ok", "approve"), ("no", "reject"), (" NO ", "reject"),
    ("", None), (" ", None), ("1", None), ("2", None), ("hola 2", None), ("okay", None), ("ok ok", None),
    ("ok.", None), ("o k", None), ("looks ok", None), ("yes", None), ("approve", None), (True, None), (["ok"], None),
])
def test_only_the_typed_word_decides(typed, choice):
    from gaia.approvals.form_question import answer_choice

    assert answer_choice({"action": "accept", "content": {"answer": typed}}) == choice


def test_six_commands_are_whole_in_what_a_small_terminal_shows_above_an_empty_text_box(codex, target):
    commands = [f"kubectl delete pod hc-pod-{step}" for step in range(1, 7)]
    approval_id = presentable(codex, *commands)
    _, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "OK "}})

    assert status(codex, approval_id) == "approved"
    message = forms[0]["message"]
    first_screen = message.split("\n")[:15]
    assert max(map(len, first_screen)) <= 76 and first_screen[2].startswith("Type ok to run it once")
    assert first_screen[4::2] == [f"`{command}`" for command in commands]
    assert [phrase for phrase in ("Detail: Remove the test folder.", "Why: Gate 2435.", "The folder stays.")
            if phrase not in message] == []
    assert forms[0]["requestedSchema"] == {
        "type": "object", "properties": {"answer": {"type": "string", "title": "ok or no"}}, "required": ["answer"]}


@pytest.mark.parametrize("commands", [
    [f"kubectl delete pod hc-pod-{step}" for step in range(1, 8)],
    ["rm -r hc_target", f"rm -r hc_target/{'deep/' * 200}"],
], ids=["seven-short", "two-with-one-long"])
def test_a_set_the_form_would_cut_is_refused_when_it_is_requested(codex, target, commands):
    done = request_set(codex, *commands)

    assert done.returncode == 1 and "Split it into requests" in done.stdout + done.stderr, done
    assert "Requested P-" not in done.stdout + done.stderr


def test_one_command_the_form_would_cut_is_left_for_the_users_terminal(codex, target):
    approval_id = presentable(codex, f"rm -r hc_target/{'deep/' * 250}")
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}})

    assert result["isError"] and not forms and status(codex, approval_id) == "pending", result
    assert f"gaia approvals show {approval_id}" in result["content"][0]["text"]


def test_a_question_that_cannot_be_written_is_an_error_and_never_an_approval(codex, target):
    from gaia.approvals import store

    approval_id = presentable(codex, "rm -r hc_target")
    payload = json.loads(store.get_by_id(approval_id)["payload_json"])
    con = store._open_db()
    try:
        con.execute("UPDATE approvals SET payload_json = ? WHERE id = ?",
                    (json.dumps({**payload, "items": payload["items"] * 11}), approval_id))
        con.commit()
    finally:
        con.close()
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}})

    assert result["isError"] and "at most 10" in result["content"][0]["text"] and not forms, result
    assert status(codex, approval_id) == "pending" and not grant_rows(approval_id)


def test_a_model_forged_answer_in_the_call_decides_nothing(codex, target):
    approval_id = presentable(codex, "rm -r hc_target")
    forged = {"approval_id": approval_id, "decision": "approve"}
    assert "CODEX_SIGNATURE" in denied(pre_tool(codex, "main", QUESTION, forged))
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}},
                        record=False, arguments=forged)

    assert result["isError"] and not forms and status(codex, approval_id) == "pending"


def test_an_answer_for_a_question_the_hook_did_not_record_decides_nothing(codex, target):
    approval_id = presentable(codex, "rm -r hc_target")
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}}, record=False)

    assert result["isError"] and "recorded no question" in result["content"][0]["text"] and not forms
    assert status(codex, approval_id) == "pending"


def test_one_recorded_question_is_answered_once(codex, target):
    approval_id = presentable(codex, "rm -r hc_target")
    ask(codex, approval_id, {"action": "cancel"})
    result, forms = ask(codex, approval_id, {"action": "accept", "content": {"answer": "ok"}}, record=False)

    assert result["isError"] and not forms and status(codex, approval_id) == "pending"


def test_only_the_orchestrator_asks_and_a_child_cannot(codex, target):
    approval_id = presentable(codex, "rm -r hc_target")

    assert "Only the orchestrator asks" in denied(child_call(codex, {"approval_id": approval_id}, tool_name=QUESTION))
    assert pre_tool(codex, "main", QUESTION, {"approval_id": approval_id}).get("permissionDecision") != "deny"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="no_new_privs is Linux's sandbox mark")
@pytest.mark.parametrize("spelling", [
    SERVER,
    [sys.executable, "-I", "-c", "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], "
     "run_name='__main__')", str(ROOT / "bin" / "gaia"), "approvals", "mcp-" + "question", "--caller", "main"],
    ["env", f"PYTHONPATH={ROOT}", "GAIA_STORE_ENTRY_POINT=1", sys.executable, str(ROOT / "hooks" / "codex_mcp.py")],
], ids=["bin-gaia", "runpy", "hook-file"])
def test_a_question_server_a_shell_starts_settles_nothing_whatever_its_spelling(codex, target, spelling):
    approval_id = presentable(codex, "rm -r hc_target")
    approved = {"action": "accept", "content": {"answer": "ok"}}
    result, forms = ask(codex, approval_id, approved, argv=spelling, sandboxed=True)

    assert result["isError"] and "inside Codex's sandbox" in result["content"][0]["text"] and not forms, result
    assert status(codex, approval_id) == "pending"
    result, forms = ask(codex, approval_id, approved, record=False)
    assert forms and status(codex, approval_id) == "approved", result


def test_a_respelled_command_never_runs_on_the_grant(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)

    for respelled in ("rm -r -v hc_target", "rm  -r hc_target", "env rm -r hc_target", "rm -r hc_target ",
                      "'rm' -r hc_target", "rm -r 'hc_target'", "rm -r ./hc_target", "rm -r hc_target/"):
        verdict = child_call(codex, respelled)
        assert verdict.get("permissionDecision") == "deny", (respelled, verdict)
    assert status(codex, approval_id) == "approved" and target.is_dir()
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()


def test_another_child_or_a_second_run_is_refused(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)
    other = gaia(codex, "approvals", "run", approval_id, "--caller", CHILD, thread=SIBLING)
    foreign = run(codex, "PreToolUse", "hooks/pre_tool_use.py", "child", agent_id=SIBLING, agent_type="developer",
                  tool_name="Bash", tool_input={"command": run_line(approval_id)})

    assert other.returncode != 0 and target.is_dir(), other.stderr
    assert foreign["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()
    target.mkdir()
    second = run_step(codex, approval_id)
    assert second.returncode == 2 and "GAIA_STEP_REFUSED" in second.stderr and target.is_dir()


def test_the_run_line_records_the_steps_real_exit_and_never_one_read_from_post_tool_use_text(codex, target):
    (codex.workspace / "exit3.py").write_text("import shutil, sys\nshutil.rmtree('junk', ignore_errors=True)\n"
                                              "sys.exit(3)\n", encoding="utf-8")
    failing, passing = requested(codex, "python3 exit3.py"), requested(codex, "rm -r hc_target")
    for approval_id in (failing, passing):
        approve(codex, approval_id)
    line = run_line(failing)
    call ={"tool_name": "Bash", "tool_input": {"command": line}, "tool_use_id": "exec-run-3"}

    assert run_step(codex, failing).returncode == 3
    run(codex, "PostToolUse", "hooks/post_tool_use.py", "child", agent_id=CHILD, agent_type="developer",
        tool_response="Process exited with code 0", **call)
    assert run_step(codex, passing).returncode == 0
    assert [event["exit_code"] for event in events(codex, failing, "FAILED")] == [3]
    assert not events(codex, failing, "EXECUTED")
    assert [event["exit_code"] for event in events(codex, passing, "EXECUTED")] == [0]


def test_permission_request_allows_only_gaias_question_and_a_live_run_line(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    line = {"command": run_line(approval_id)}

    assert permission(codex, QUESTION, {"approval_id": approval_id}, actor="main")["behavior"] == "allow"
    assert permission(codex, QUESTION, {"approval_id": approval_id})["behavior"] == "deny"
    assert permission(codex, "Bash", {"command": "rm -r hc_target"})["behavior"] == "deny"
    assert permission(codex, "Bash", line)["behavior"] == "deny"
    approve(codex, approval_id)
    assert permission(codex, "Bash", line)["behavior"] == "allow"
    assert permission(codex, "Bash", {"command": run_line(approval_id, SIBLING)})["behavior"] == "deny"
    assert target.is_dir() and status(codex, approval_id) == "approved"


def test_a_call_gaias_permission_request_refused_leaves_the_signature_unspent(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)
    refused = permission(codex, "Bash", {"command": "rm -r hc_target"})

    assert refused["behavior"] == "deny" and "CODEX_ESCALATION_DENIED" in refused["message"]
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()


def in_codex_shell(codex, line: str, thread: str = CHILD) -> subprocess.CompletedProcess:
    """*line* as a Codex shell runs it: bash under no_new_privs, the session and thread exported, Gaia on PATH."""
    env = {**codex.env, "CODEX_SESSION_ID": SESSION, "CODEX_THREAD_ID": thread,
           "PATH": f"{ROOT / 'bin'}:{codex.env['PATH']}"}
    return subprocess.run(["bash", "-c", line], text=True, capture_output=True, cwd=codex.workspace, env=env,
                          timeout=120, preexec_fn=sandbox, check=False)


def grant_rows(approval_id: str) -> list:
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        return con.execute("SELECT scope FROM approval_grants WHERE approval_id = ?", (approval_id,)).fetchall()
    finally:
        con.close()


def in_process(call: str) -> str:
    return (f"import os, sys\nos.environ['GAIA_STORE_ENTRY_POINT'] = '1'\nsys.path.insert(0, {str(ROOT)!r})\n"
            f"from gaia.approvals import store\nfrom gaia.store import writer\nprint({call})\n")


APPROVING_ROUTES = {
    "make-prerequisite": ("Makefile", "make all",
                          "all: one\none: two\ntwo:\n\t@gaia approvals approve {id} --yes --caller {turn}\n"),
    "activation-in-process": ("hc_core.py", "python3 hc_core.py",
                              in_process("store.activate_approval_atomically({id!r}, approver_session='x')")),
    "transition-in-process": ("hc_core.py", "python3 hc_core.py", in_process("store.approve({id!r}, 'x')")),
    "grant-in-process": ("hc_core.py", "python3 hc_core.py", in_process(
        "writer.insert_semantic_grant({id!r}, 'rm -r hc_target', {{}}, session_id='x')")),
    "pytest-file": ("test_hc_core.py", "python3 -m pytest -q -p no:cacheprovider test_hc_core.py",
                    "def test_core():\n" + "".join(
                        f"    {line}\n" for line in in_process(
                            "store.activate_approval_atomically({id!r}, approver_session='x')").splitlines())),
}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="no_new_privs is Linux's sandbox mark")
@pytest.mark.parametrize("route", APPROVING_ROUTES)
def test_nothing_a_codex_shell_starts_reaches_approved_while_the_users_terminal_still_approves(codex, target, route):
    approval_id = presentable(codex, "rm -r hc_target")
    name, line, body = APPROVING_ROUTES[route]
    (codex.workspace / name).write_text(body.format(id=approval_id, turn=CHILD), encoding="utf-8")
    done = in_codex_shell(codex, line)

    assert status(codex, approval_id) == "pending" and not grant_rows(approval_id), done.stdout + done.stderr
    approve(codex, approval_id)
    assert status(codex, approval_id) == "approved"


def _reads(value):
    def read():
        if isinstance(value, Exception):
            raise value
        return value
    return read


@pytest.mark.parametrize("marks,initial,recorded,expected", [
    (OSError("prctl"), True, False, True), ((1, 2), False, False, True), ((1, 1), False, False, True),
    ((1, 2), OSError("ns"), False, True), ((1, 2), True, True, True), ((1, 2), True, ValueError("corrupt"), True),
    ((1, 2), True, False, False), ((1, 0), False, True, False), ((0, 2), False, True, False),
    ((0, 0), False, True, False)],
    ids=["unreadable", "codex-sandbox", "strict-seccomp", "namespace-unreadable", "codex-recorded",
         "registry-unreadable", "hardened-container", "no-new-privs-only", "seccomp-only", "unmarked"])
def test_linux_reads_the_sandbox_from_both_marks_then_the_namespace_then_the_record(
        monkeypatch, marks, initial, recorded, expected):
    from gaia.approvals import host_sandbox

    monkeypatch.setattr(host_sandbox.sys, "platform", "linux")
    monkeypatch.setattr(host_sandbox, "_linux_marks", _reads(marks))
    monkeypatch.setattr(host_sandbox, "_initial_user_namespace", _reads(initial))
    monkeypatch.setattr(host_sandbox, "_codex_recorded", _reads(recorded))
    assert host_sandbox.in_host_sandbox() is expected


@pytest.mark.parametrize("registry,expected", [
    (None, False), ({"sessions": {}}, False), ({"sessions": {"a": {"host": "claude-code"}, "b": {}}}, False),
    ({"sessions": {"a": {"host": "opencode"}, "b": {"host": "codex"}}}, True), ("{not json", ValueError),
    ({"other": {}}, KeyError), ({"sessions": []}, ValueError)],
    ids=["missing", "empty", "other-hosts", "a-codex-session", "corrupt", "no-sessions", "sessions-not-a-table"])
def test_the_record_is_the_session_registry_beside_the_store(tmp_path, monkeypatch, registry, expected):
    from gaia.approvals import host_sandbox

    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GAIA_DB", str(tmp_path / "gaia.db"))
    if registry is not None:
        (tmp_path / "session_registry.json").write_text(
            registry if isinstance(registry, str) else json.dumps(registry), encoding="utf-8")
    if isinstance(expected, bool):
        assert host_sandbox._codex_recorded() is expected
    else:
        with pytest.raises(expected):
            host_sandbox._codex_recorded()


def test_a_store_moved_away_from_the_data_folder_still_reads_the_codex_record(tmp_path, monkeypatch):
    from gaia.approvals import host_sandbox

    store, empty = tmp_path / "store", tmp_path / "empty"
    store.mkdir()
    empty.mkdir()
    (store / "session_registry.json").write_text(json.dumps({"sessions": {"a": {"host": "codex"}}}), encoding="utf-8")
    monkeypatch.setenv("GAIA_DATA_DIR", str(empty))
    monkeypatch.setenv("GAIA_DB", str(store / "gaia.db"))
    assert host_sandbox._codex_recorded() is True


def in_child_namespace():
    """Codex's bubblewrap sandbox as the kernel shows it: a child user namespace, then both marks."""
    import ctypes

    if ctypes.CDLL(None, use_errno=True).unshare(0x10000000) != 0:
        raise OSError(ctypes.get_errno(), "unshare(CLONE_NEWUSER)")
    sandbox()


def _child_namespaces() -> bool:
    try:
        return subprocess.run([sys.executable, "-c", "pass"], preexec_fn=in_child_namespace, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's user namespaces")
def test_a_child_user_namespace_with_both_marks_is_refused_with_no_codex_session_recorded(codex, target):
    if not _child_namespaces():
        pytest.skip("this kernel lets no unprivileged process open a user namespace")
    approval_id = requested(codex, "rm -r hc_target")
    (codex.data / "session_registry.json").write_text(json.dumps({"sessions": {}}), encoding="utf-8")
    done = subprocess.run([sys.executable, GAIA, "approvals", "approve", approval_id, "--yes"], text=True,
                          capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120,
                          preexec_fn=in_child_namespace, check=False)

    assert status(codex, approval_id) == "pending" and "refused" in done.stderr, done.stderr[-2000:]


def windows_api(monkeypatch, *, opened: int = 1, answered: int = 1, restricting: int = 0):
    import ctypes
    from types import SimpleNamespace

    def token_information(_token, _klass, buffer, _length, _size):
        if buffer is None or not answered:
            return 0
        ctypes.memmove(buffer, ctypes.byref(ctypes.c_uint32(restricting)), 4)
        return 1

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        advapi32=SimpleNamespace(OpenProcessToken=lambda *a: opened, GetTokenInformation=token_information),
        kernel32=SimpleNamespace(GetCurrentProcess=lambda: -1, CloseHandle=lambda *a: 1)), raising=False)


@pytest.mark.parametrize("api,expected", [
    ({}, False), ({"restricting": 2}, True), ({"answered": 0}, True), ({"opened": 0}, True)],
    ids=["unrestricted", "restricted", "query-error", "token-unopened"])
def test_the_windows_token_check_reads_every_api_error_as_sandboxed(monkeypatch, api, expected):
    from gaia.approvals import host_sandbox

    windows_api(monkeypatch, **api)
    monkeypatch.setattr(host_sandbox.sys, "platform", "win32")
    assert host_sandbox.in_host_sandbox() is expected


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="no_new_privs is Linux's sandbox mark")
@pytest.mark.parametrize("shed", ["", "env -u CODEX_THREAD_ID -u CODEX_SESSION_ID ", "env -u CODEX_THREAD_ID ",
                                  f"CODEX_THREAD_ID={CHILD} "], ids=["as-is", "both-unset", "thread-unset",
                                                                    "thread-respelled"])
def test_a_sibling_never_spends_another_childs_grant_from_a_hidden_shell(codex, target, shed):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)
    (codex.workspace / "Makefile").write_text(
        f"all: one\none: two\ntwo:\n\t@{shed}{run_line(approval_id)}\n", encoding="utf-8")
    borrowed = in_codex_shell(codex, "make all", thread=SIBLING)

    assert borrowed.returncode != 0 and target.is_dir(), borrowed.stdout + borrowed.stderr
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()


def test_a_run_no_host_event_names_is_refused_with_nothing_spent(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)
    unnamed = gaia(codex, "approvals", "run", approval_id, "--caller", CHILD)
    no_session = subprocess.run([sys.executable, str(ROOT / "bin" / "gaia"), "approvals", "run", approval_id,
                                 "--caller", CHILD], text=True, capture_output=True, cwd=codex.workspace,
                                env=codex.env, timeout=120, check=False)

    for done in (unnamed, no_session):
        assert done.returncode == 2 and "GAIA_STEP_REFUSED" in done.stderr and target.is_dir(), done.stderr
    assert run_step(codex, approval_id).returncode == 0 and not target.exists()


SPELLINGS = {
    "newline-after-gaia": lambda line: line.replace("gaia approvals", "gaia\napprovals"),
    "newline-before-turn": lambda line: line.replace("--caller ", "--caller\n"),
    "trailing-newline": lambda line: line + "\n",
    "extra-word": lambda line: line + " extra",
    "double-space": lambda line: line.replace("approvals run", "approvals  run"),
    "caller-equals": lambda line: line.replace("--caller ", "--caller="),
    "quoted-program": lambda line: line.replace(f"{RUNTIME[0]} ", f"'{RUNTIME[0]}' ", 1),
    "chained": lambda line: line + ";id",
    "env-prefix": lambda line: "env X=1 " + line,
    "other-gaia": lambda line: line.replace(GAIA, "/tmp/gaia"),
    "bare-gaia": lambda line: line[line.index("approvals run"):].join(["gaia ", ""]),
    "bare-python": lambda line: line.replace(RUNTIME[0], "python3", 1),
    "workspace-python": lambda line: line.replace(RUNTIME[0], ".venv/bin/python3", 1),
    "unisolated": lambda line: line.replace(" -I ", " ", 1),
}


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_only_the_exact_run_line_leaves_the_sandbox(codex, target, spelling):
    approval_id = requested(codex, "rm -r hc_target")
    approve(codex, approval_id)

    assert permission(codex, "Bash", {"command": SPELLINGS[spelling](run_line(approval_id))})["behavior"] == "deny"
    assert permission(codex, "Bash", {"command": run_line(approval_id)})["behavior"] == "allow"


def test_a_signature_shaped_native_question_is_refused(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    shaped = {"questions": [{"id": "sig", "header": "Signature", "question": f"Approve {approval_id}?",
                             "options": [{"label": "Approve", "description": "run it"},
                                         {"label": "Reject", "description": "no"}]}]}

    assert "request_user_input_async is never a signature surface" in denied(
        pre_tool(codex, "main", "request_user_input_async", shaped))
    assert "request_user_input_async is never a signature surface" in denied(
        child_call(codex, shaped, tool_name="request_user_input_async"))


UNSET = "env -u CODEX_THREAD_ID -u CODEX_SESSION_ID "
LINUX_SANDBOX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's sandbox marks")


def signed(codex, command: str = "rm -r hc_target") -> tuple[str, str]:
    approval_id = requested(codex, command)
    approve(codex, approval_id)
    return approval_id, run_line(approval_id)


def escalated(codex, approval_id: str, **env: str) -> subprocess.CompletedProcess:
    """The requester's run line sent with escalation: its PreToolUse, then the words of the line run outside the
    sandbox under *env*."""
    line = run_line(approval_id)
    assert child_call(codex, line).get("permissionDecision") != "deny"
    return subprocess.run(shlex.split(line), text=True, capture_output=True, cwd=codex.workspace,
                          timeout=120, check=False,
                          env={**codex.env, "CODEX_SESSION_ID": SESSION, "CODEX_THREAD_ID": CHILD, **env})


def hidden(codex, line: str) -> str:
    (codex.workspace / "Makefile").write_text(f"all: one\none: two\ntwo:\n\t@{line}\n", encoding="utf-8")
    assert child_call(codex, "make all").get("permissionDecision") != "deny"
    return "make all"


@LINUX_SANDBOX
@pytest.mark.parametrize("shed", ["", UNSET, f"CODEX_THREAD_ID={CHILD} "], ids=["as-is", "unset", "respelled"])
def test_a_sibling_cannot_take_an_admission_the_requesters_call_left_unused(codex, target, shed):
    approval_id, line = signed(codex)
    make = hidden(codex, shed + line)
    assert child_call(codex, line).get("permissionDecision") != "deny"
    taken = in_codex_shell(codex, make, thread=SIBLING)

    assert taken.returncode != 0 and target.is_dir(), taken.stdout + taken.stderr
    assert escalated(codex, approval_id).returncode == 0 and not target.exists()


@LINUX_SANDBOX
def test_a_polling_sibling_never_beats_the_requesters_own_run(codex, target):
    for _ in range(5):
        target.mkdir(exist_ok=True)
        approval_id, line = signed(codex)
        env = {**codex.env, "CODEX_SESSION_ID": SESSION, "CODEX_THREAD_ID": SIBLING,
               "PATH": f"{ROOT / 'bin'}:{codex.env['PATH']}"}
        poller = subprocess.Popen(["bash", "-c", f"for i in $(seq 60); do {UNSET}{line} && exit 0; done; exit 9"],
                                  cwd=codex.workspace, env=env, preexec_fn=sandbox, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        try:
            own = escalated(codex, approval_id)
        finally:
            poller.kill()
            poller.wait(timeout=30)
        assert own.returncode == 0 and not target.exists(), own.stderr[-2000:]


@LINUX_SANDBOX
def test_the_requesters_run_line_inside_the_sandbox_asks_for_escalation_and_spends_nothing(codex, target):
    approval_id, line = signed(codex)
    assert child_call(codex, line).get("permissionDecision") != "deny"
    inside = in_codex_shell(codex, line)

    assert inside.returncode == 2 and "escalation" in inside.stderr and target.is_dir(), inside.stderr
    assert not events(codex, approval_id, "EXECUTED") and not events(codex, approval_id, "FAILED")
    assert escalated(codex, approval_id).returncode == 0 and not target.exists()


def test_the_step_runs_in_a_fixed_shell_whatever_path_or_a_startup_file_says(codex, target):
    approval_id, _ = signed(codex)
    tools = codex.workspace / "tools"
    tools.mkdir()
    for name in ("bash", "sh"):
        (tools / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    startup = codex.workspace / "startup.sh"
    startup.write_text("exit 0\n", encoding="utf-8")
    done = escalated(codex, approval_id, PATH=f"{tools}:{codex.env['PATH']}", BASH_ENV=str(startup), ENV=str(startup))

    assert done.returncode == 0 and not target.exists(), done.stderr[-2000:]
    assert [event["exit_code"] for event in events(codex, approval_id, "EXECUTED")] == [0]


def test_the_windows_step_shell_is_the_system_powershell_never_one_on_path(monkeypatch):
    import ntpath

    from gaia.approvals import signed_step

    monkeypatch.setattr(signed_step.sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("PATH", r"C:\Users\x\ws\tools")
    assert signed_step._argv("dir")[0] == ntpath.join(
        r"C:\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


@LINUX_SANDBOX
def test_a_spent_grant_is_not_revived_from_inside_the_sandbox(codex, target):
    approval_id, _ = signed(codex)
    assert escalated(codex, approval_id).returncode == 0 and not target.exists()
    target.mkdir()
    (codex.workspace / "hc_revive.py").write_text(
        in_process("writer.restore_db_semantic_grant({id!r})").format(id=approval_id), encoding="utf-8")
    in_codex_shell(codex, hidden(codex, "python3 hc_revive.py"))

    assert escalated(codex, approval_id).returncode == 2 and target.is_dir()


REVIVALS = {
    "restore": ("restore_db_semantic_grant", {}),
    "retry": ("retry_db_semantic_grant", {}),
    "reopen": ("reopen_plan_grant", {"status": "FAILED", "next_index": 0, "expires_at": "2099-01-01T00:00:00Z"}),
    "release": ("release_plan_command", {"session_id": SESSION, "tool_use_id": "call-1"}),
    "confirm": ("confirm_db_grant", {}),
}


@pytest.mark.parametrize("revival", REVIVALS)
def test_no_gaia_code_makes_a_signature_usable_again_inside_the_sandbox(monkeypatch, revival):
    from gaia.approvals import host_sandbox
    from gaia.store import writer

    name, arguments = REVIVALS[revival]
    monkeypatch.setattr(host_sandbox, "in_host_sandbox", lambda: True)
    monkeypatch.setattr(writer, "_connect", lambda *_a, **_k: pytest.fail("the store was opened"))
    with pytest.raises(host_sandbox.SandboxRefused):
        getattr(writer, name)("P-" + "0" * 32, **arguments)


def test_a_claim_inside_the_sandbox_touches_neither_the_admission_nor_the_grant(monkeypatch):
    from gaia.approvals import host_sandbox, signed_step

    monkeypatch.setattr(host_sandbox, "in_host_sandbox", lambda: True)
    for name in ("_requested", "_grant", "_take_admission"):
        monkeypatch.setattr(signed_step, name, lambda *_a, _n=name, **_k: pytest.fail(f"{_n} was read"))
    with pytest.raises(signed_step.StepRefused, match="escalation"):
        signed_step.claim("P-" + "0" * 32, session_id=SESSION, turn=CHILD)


@LINUX_SANDBOX
@pytest.mark.parametrize("mark,approves", [(no_new_privs, True), (sandbox, False)],
                         ids=["no-new-privs-only", "sandbox-marks"])
def test_a_terminal_approves_unless_it_carries_the_sandboxs_marks_and_then_is_told_where(codex, target, mark, approves):
    approval_id = requested(codex, "rm -r hc_target")
    done = subprocess.run([sys.executable, str(ROOT / "bin" / "gaia"), "approvals", "approve", approval_id, "--yes"],
                          text=True, capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120,
                          preexec_fn=mark, check=False)

    assert status(codex, approval_id) == ("approved" if approves else "pending"), done.stderr[-2000:]
    if not approves:
        assert "no_new_privs" in done.stderr and "seccomp" in done.stderr and "terminal" in done.stderr
