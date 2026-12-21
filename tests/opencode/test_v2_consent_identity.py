"""Consent and identity for a specialist's shell on OpenCode 2, through the bridge in process."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.opencode.test_v2_dispatch import CHILD, MAIN, OTHER_CHILD, _bridge, _dispatch, isolated  # noqa: F401

_ROOT = Path(__file__).resolve().parents[2]
COMMAND = "kubectl delete pod gaia-consent-probe"
APPROVAL_ID = re.compile(r"P-[0-9a-f]{32}")


def _bind(child: str, call_id: str) -> None:
    assert _dispatch(call_id, "project=none run the probe")["action"] == "allow"
    _bridge({
        "event": "tool.execute.after", "sessionID": MAIN, "tool": "subagent", "id": call_id,
        "input": {"agent": "developer", "prompt": "p"},
        "result": {"output": f"working (sessionID: {child})", "metadata": {"sessionID": child, "status": "running"}},
    })
    _bridge({"event": "subagent.start", "sessionID": child, "callID": call_id, "agent": "developer"})


def _claim(child: str) -> dict:
    parent = _bridge({"event": "identity.attest", "sessionID": MAIN, "role": "gaia-orchestrator", "issuer": "opencode-runtime"})
    claim = _bridge({"event": "identity.attest", "sessionID": child, "role": "developer", "issuer": "opencode-runtime",
                     "parentAttestation": parent["attestation"]})
    assert claim["action"] == "allow", claim
    return {"role": "developer", "capabilities": [], "issuer": "opencode-runtime", "attestation": claim["attestation"], "verified": True}


def _shell(child: str, call_id: str, command: str = COMMAND) -> dict:
    import bridge

    return bridge.handle({
        "event": "tool.execute.before", "tool": "shell", "sessionID": child, "id": call_id, "agent": "developer",
        "agentID": child, "input": {"command": command, "description": "probe"}, "roleContext": _claim(child),
        "rootSessionID": MAIN, "cwd": str(_ROOT),
    }, shell_env_transport=True)


def _ran(child: str, call_id: str, command: str = COMMAND, error: str | None = None) -> dict:
    result = {"output": "" if error else "pod deleted", "exitCode": 1 if error else 0, **({"error": error} if error else {})}
    return _bridge({
        "event": "tool.execute.after", "sessionID": child, "tool": "shell", "id": call_id, "agent": "developer",
        "agentID": child, "input": {"command": command}, "result": result,
    })


def _gaia(*args: str, turn: str | None = CHILD, session: str = CHILD) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GAIA_DISPATCH", "CLAUDE_"))}
    env.update({"GAIA_HOST_SESSION_ID": session, "GAIA_DISPATCH_AGENT": "developer"})
    if turn:
        env["GAIA_DISPATCH_TURN"] = turn
    return subprocess.run([sys.executable, str(_ROOT / "bin" / "gaia"), *args], capture_output=True, text=True, env=env, timeout=120)


def _request(caller: str | None = CHILD) -> subprocess.CompletedProcess:
    return _gaia(
        "approvals", "request-set", "--command", COMMAND, "--cwd", str(_ROOT),
        "--what", "Remove the probe pod", "--question", "Delete the probe pod?",
        "--shared-state", "One pod in the probe namespace", "--rollback", "Recreate the pod from its manifest",
        "--verification", "kubectl get pod gaia-consent-probe shows it gone",
        *(("--caller", caller) if caller else ()),
    )


def _present(call_id: str, approval_id: str) -> dict:
    return _bridge({"event": "signature.present", "sessionID": MAIN, "callID": call_id, "approvalID": approval_id, "token": f"tok-{call_id}"})


def _decide(call_id: str, approval_id: str, requester: str, pick: str) -> dict:
    return _bridge({"event": "signature.decide", "approvalID": approval_id, "requesterSessionID": requester,
                    "callID": call_id, "token": f"tok-{call_id}", "answer": {"q1": pick}})


def _signed(isolated) -> str:
    _bind(CHILD, "dispatch-1")
    refused = _shell(CHILD, "shell-1")
    assert refused["action"] == "deny" and refused.get("approval_id"), refused
    requested = _request()
    assert requested.returncode == 0, requested.stdout + requested.stderr
    approval_id = APPROVAL_ID.search(requested.stdout + requested.stderr).group(0)
    shown = _present("question-1", approval_id)
    assert shown["action"] == "allow", shown
    assert _decide("question-1", approval_id, shown["requesterSessionID"], "Approve")["status"] == "approved"
    return approval_id


def test_a_mutative_shell_command_is_refused_before_it_runs_and_never_rewritten(isolated):
    _bind(CHILD, "dispatch-1")
    refused = _shell(CHILD, "shell-1")
    assert refused["action"] == "deny"
    assert APPROVAL_ID.fullmatch(refused["approval_id"])
    assert "request-set" in refused["reason"]
    allowed = _shell(CHILD, "shell-read", "git status")
    assert allowed["action"] == "allow"
    assert "updated_input" not in allowed and "updated_input" not in refused


def test_the_signature_form_is_computed_from_the_sealed_command_and_reads_on_one_line(isolated):
    _bind(CHILD, "dispatch-1")
    _shell(CHILD, "shell-1")
    requested = _request()
    approval_id = APPROVAL_ID.search(requested.stdout + requested.stderr).group(0)
    shown = _present("question-1", approval_id)
    assert shown["action"] == "allow", shown
    assert shown["requesterSessionID"] == CHILD
    field = shown["form"]["fields"][0]
    assert COMMAND in field["description"]
    assert "\n" not in field["description"].strip(), "the question must read whole when newlines are not rendered"
    assert [option["value"] for option in field["options"]] == ["Approve", "Reject", "Details"]
    assert all(option["label"].startswith(option["value"] + ": ") for option in field["options"])
    assert shown["detailsForm"]["fields"][0]["description"].strip()


def test_the_signed_bytes_run_once_for_the_requesting_child_only(isolated):
    approval_id = _signed(isolated)
    _bind(OTHER_CHILD, "dispatch-2")
    assert _shell(OTHER_CHILD, "shell-other")["action"] == "deny", "another subagent spends nothing"
    allowed = _shell(CHILD, "shell-2")
    assert allowed["action"] == "allow", allowed
    assert "updated_input" not in allowed
    _ran(CHILD, "shell-2")
    again = _shell(CHILD, "shell-3")
    assert again["action"] == "deny", "a second run asks again"
    assert again.get("approval_id") != approval_id


@pytest.mark.parametrize("padded", [COMMAND + " ", " " + COMMAND, COMMAND + "\n"])
def test_a_grant_runs_only_its_exact_bytes(isolated, padded):
    _signed(isolated)
    assert _shell(CHILD, "shell-padded", padded)["action"] == "deny", "whitespace around the signed command is other bytes"
    assert _shell(CHILD, "shell-2")["action"] == "allow", "the exact signed bytes still run"


def test_a_reject_grants_nothing_and_the_retry_is_refused(isolated):
    _bind(CHILD, "dispatch-1")
    _shell(CHILD, "shell-1")
    requested = _request()
    approval_id = APPROVAL_ID.search(requested.stdout + requested.stderr).group(0)
    shown = _present("question-1", approval_id)
    decided = _decide("question-1", approval_id, shown["requesterSessionID"], "Reject")
    assert decided["status"] == "rejected" and "nothing runs" in decided["notice"]
    assert _shell(CHILD, "shell-2")["action"] == "deny"


def test_a_details_answer_decides_nothing(isolated):
    _bind(CHILD, "dispatch-1")
    _shell(CHILD, "shell-1")
    requested = _request()
    approval_id = APPROVAL_ID.search(requested.stdout + requested.stderr).group(0)
    shown = _present("question-1", approval_id)
    assert _decide("question-1", approval_id, shown["requesterSessionID"], "Details") == {"action": "allow", "reply": "details"}
    assert _shell(CHILD, "shell-2")["action"] == "deny"


def test_a_call_the_host_refuses_gives_its_signature_back(isolated):
    _signed(isolated)
    assert _shell(CHILD, "shell-2")["action"] == "allow"
    _ran(CHILD, "shell-2", error="Permission denied: shell")
    retried = _shell(CHILD, "shell-3")
    assert retried["action"] == "allow", "the host refused the first run, so the signature is still unspent"


def test_every_judged_call_leaves_one_hook_trace_line_under_its_policy_name(isolated):
    _bind(CHILD, "dispatch-1")
    _shell(CHILD, "shell-1")
    _shell(CHILD, "shell-read", "git status")
    _bridge({"event": "tool.execute.before", "tool": "webfetch", "sessionID": CHILD, "id": "fetch-1",
             "agent": "developer", "agentID": CHILD, "input": {"url": "http://127.0.0.1:9/x"},
             "roleContext": _claim(CHILD)})
    trace = Path(os.environ["GAIA_DATA_DIR"]) / "logs" / "hook-trace.jsonl"
    lines = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()] if trace.is_file() else []
    judged = [(line["tool"], line["session"], line["blocked"]) for line in lines
              if line["hook"] == "pre_tool_use" and line.get("session") == CHILD]
    assert judged == [("Bash", CHILD, True), ("Bash", CHILD, False), ("WebFetch", CHILD, False)], lines


def test_the_child_shell_carries_its_turn_agent_and_session_temporaries(isolated):
    _bind(CHILD, "dispatch-1")
    allowed = _shell(CHILD, "shell-read", "git status")
    env = allowed["shell_env"]
    assert (env["session_id"], env["root_session_id"], env["turn"], env["agent_type"]) == (CHILD, MAIN, CHILD, "developer")
    tmp = Path(env["tmpdir"])
    assert tmp.is_dir() and tmp.parent == Path(os.environ["GAIA_DATA_DIR"]).resolve() / "tmp"
    assert Path(env["bin"], "gaia").is_file()


def test_a_cli_write_is_attributed_to_its_turn_and_any_other_caller_is_refused(isolated):
    _bind(CHILD, "dispatch-1")
    _shell(CHILD, "shell-1")
    named_other = _request(caller=OTHER_CHILD)
    assert named_other.returncode != 0
    assert f"names another turn; this shell runs the turn {CHILD}" in named_other.stderr
    unnamed = _request(caller=None)
    assert unnamed.returncode != 0
    assert "--caller" in unnamed.stdout + unnamed.stderr
    requested = _request()
    assert requested.returncode == 0, requested.stdout + requested.stderr
    approval_id = APPROVAL_ID.search(requested.stdout + requested.stderr).group(0)
    shown = json.loads(_gaia("approvals", "show", approval_id, "--json").stdout)["approval"]
    assert (shown.get("agent_id"), shown.get("session_id")) == ("developer", CHILD), shown
