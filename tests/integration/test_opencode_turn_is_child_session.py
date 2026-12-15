"""On OpenCode a dispatched turn is its child session, through the real plugin, bridge and approvals CLI."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys

import pytest

from tests.integration.test_opencode_consent_retry_e2e import (
    AGENT_ID, DISPATCH_CALL_ID, GAIA_CLI, ROOT_SESSION_ID, SESSION_ID,
    _approve_set, _before, _drive, _grant, _request_set, _step, db_env,  # noqa: F401
)

COMMAND = "git push origin main"
RESUME_CALL_ID = "call-t7-resume"
OTHER_CHILD = "ses-t7-other"
OTHER_DISPATCH = "call-t7-other-dispatch"


def _dispatch(label, call_id, child, *, resumes=False):
    args = {"subagent_type": AGENT_ID, "prompt": "project=none", **({"task_id": child} if resumes else {})}
    return [
        {"kind": "before", "label": label, "sessionID": ROOT_SESSION_ID, "callID": call_id,
         "tool": "task", "args": args},
        {"kind": "task-part", "label": f"{label}-bound", "sessionID": ROOT_SESSION_ID, "callID": call_id,
         "childSessionID": child},
        {"kind": "after-task", "label": f"{label}-done", "sessionID": ROOT_SESSION_ID, "callID": call_id,
         "childSessionID": child, "args": args},
    ]


def _shell_env(label, session, call_id):
    return {"kind": "shell-env", "label": label, "sessionID": session, "callID": call_id}


def _sent(driven, call_id):
    return next(item["sent"] for item in driven["exchanges"]
                if item["sent"].get("event") == "tool.execute.before" and item["sent"].get("callID") == call_id)


def _request(env, shell_env, caller, session_id=SESSION_ID, agent=AGENT_ID):
    requester = [] if shell_env.get("GAIA_DISPATCH_AGENT") else ["--agent-id", agent, "--session-id", session_id]
    argv = [sys.executable, str(GAIA_CLI), "approvals", "request-set", "--command", COMMAND,
            "--does", "Publica la rama.", "--impact", "Queda visible.", "--what", "Publicar la rama.",
            "--question", "¿Publico la rama?", "--rationale", "Publish the branch",
            "--verification", "git -C . log --oneline -1", "--rollback", "revert the published revision",
            "--shared-state", "Sí: publica en el remoto compartido.",
            *requester, "--caller", caller, "--json"]
    return subprocess.run(argv, cwd=env["WORKSPACE"], env={**env, **shell_env},
                          capture_output=True, text=True, timeout=180)


def _sealed_turn(db, approval_id):
    with sqlite3.connect(db) as con:
        payload = con.execute("SELECT payload_json FROM approvals WHERE id=?", (approval_id,)).fetchone()[0]
    return json.loads(payload).get("requested_turn")


def test_a_resumed_child_spends_the_grant_its_session_sealed_before_the_resume(db_env):
    env, db = db_env
    approval = _request_set(env, (COMMAND,))
    _approve_set(env, approval)
    driven = _drive(env, [
        *_dispatch("resume", RESUME_CALL_ID, SESSION_ID, resumes=True),
        _before("spend", COMMAND, call_id="call-t7-spend"),
        _shell_env("spend-env", SESSION_ID, "call-t7-spend"),
    ])
    assert _step(driven, "resume-bound")["allowed"], _step(driven, "resume-bound")
    assert _sent(driven, "call-t7-spend")["agentID"] == SESSION_ID
    assert _step(driven, "spend")["allowed"], _step(driven, "spend")
    assert _step(driven, "spend-env")["env"]["GAIA_DISPATCH_TURN"] == SESSION_ID
    assert _grant(db, approval)["reservation_tool_use_id"] == "call-t7-spend"


@pytest.mark.parametrize("sealed_for", ["other-child-session", "dispatch-callid"])
def test_a_grant_sealed_for_another_turn_is_not_spent_by_this_child(db_env, sealed_for):
    env, db = db_env
    caller = OTHER_CHILD if sealed_for == "other-child-session" else DISPATCH_CALL_ID
    requested = _request(env, {}, caller)
    assert requested.returncode == 0, requested.stdout + requested.stderr
    approval = json.loads(requested.stdout.strip().splitlines()[-1])["approval_id"]
    _approve_set(env, approval)
    driven = _drive(env, [_before("foreign", COMMAND, call_id="call-t7-foreign")])
    assert not _step(driven, "foreign")["allowed"]
    assert _grant(db, approval)["reservation_tool_use_id"] is None


def test_another_child_session_cannot_spend_this_childs_grant(db_env):
    env, db = db_env
    approval = _request_set(env, (COMMAND,))
    _approve_set(env, approval)
    driven = _drive(env, [
        *_dispatch("other", OTHER_DISPATCH, OTHER_CHILD),
        {"kind": "before", "label": "other-spend", "sessionID": OTHER_CHILD, "callID": "call-t7-other",
         "tool": "bash", "command": COMMAND},
    ])
    assert _sent(driven, "call-t7-other")["agentID"] == OTHER_CHILD
    assert not _step(driven, "other-spend")["allowed"]
    assert _grant(db, approval)["reservation_tool_use_id"] is None


def test_the_child_caller_must_be_its_session_and_resolves_its_birth_row(db_env):
    env, db = db_env
    driven = _drive(env, [
        _before("read", "git status", call_id="call-t7-read"),
        _shell_env("read-env", SESSION_ID, "call-t7-read"),
    ])
    shell_env = _step(driven, "read-env")["env"]
    assert shell_env["GAIA_DISPATCH_TURN"] == SESSION_ID
    assert shell_env["GAIA_DISPATCH_AGENT"] == AGENT_ID
    refused = _request(env, shell_env, DISPATCH_CALL_ID)
    assert refused.returncode != 0
    assert f"this shell runs the turn {SESSION_ID}" in refused.stdout + refused.stderr
    from gaia.agent_identity import caller_agent
    assert caller_agent(SESSION_ID) == AGENT_ID
    accepted = _request(env, shell_env, SESSION_ID)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    approval = json.loads(accepted.stdout.strip().splitlines()[-1])["approval_id"]
    assert _sealed_turn(db, approval) == SESSION_ID


def test_the_primary_session_exports_no_turn_and_names_main(db_env):
    env, db = db_env
    driven = _drive(env, [
        {"kind": "before", "label": "root-read", "sessionID": ROOT_SESSION_ID, "callID": "call-t7-root",
         "tool": "bash", "command": "gaia approvals list"},
        _shell_env("root-env", ROOT_SESSION_ID, "call-t7-root"),
    ], auto_safe_idle=False)
    assert "agentID" not in _sent(driven, "call-t7-root")
    assert _step(driven, "root-read")["allowed"], _step(driven, "root-read")
    root_env = _step(driven, "root-env")
    assert root_env["allowed"], root_env
    assert "GAIA_DISPATCH_TURN" not in root_env["env"] and "GAIA_DISPATCH_AGENT" not in root_env["env"]
    accepted = _request(env, root_env["env"], "main", session_id=ROOT_SESSION_ID, agent="gaia-orchestrator")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    approval = json.loads(accepted.stdout.strip().splitlines()[-1])["approval_id"]
    assert _sealed_turn(db, approval) == "main"
