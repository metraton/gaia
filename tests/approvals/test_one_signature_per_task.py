"""One task, one signature: a Claude Code signature carries up to 10 commands, and every consent invariant holds."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

from tests.hooks.test_terminal_event_close import (  # noqa: F401 - the fixture is used by name
    AGENT_ID,
    AGENT_TYPE,
    SESSION,
    _adapter,
    _outcomes,
    _post_success,
    _pre,
    _REPO_ROOT,
    host,
)

COMMIT = "git commit --allow-empty -m 'chore: record the release'"
TASK = [
    "git push origin main",
    "git push origin v1.4.0",
    "gh pr merge 41 --squash",
    "gh pr merge 42 --squash",
    COMMIT,
    "gh pr merge 43 --squash",
    "gh release create v1.4.0 --generate-notes",
    "gh workflow run deploy.yml",
    "gh pr close 44",
]
SIGNED = [command for command in TASK if command != COMMIT]


def _env(data_dir, **extra) -> dict:
    env = {key: value for key, value in os.environ.items()
           if key not in ("GAIA_DB", "GAIA_DISPATCH_AGENT", "GAIA_HOST_SESSION_ID")
           and not key.startswith("CLAUDE")}
    return {**env, "GAIA_DATA_DIR": str(data_dir), **extra}


def _gaia(host, *argv, caller="main", **extra) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), "approvals", *argv, "--caller", caller],
        cwd=host["repo"], env=_env(host["db"].parent, **extra),
        capture_output=True, text=True, timeout=180,
    )


def _request(host, commands, *, agent=AGENT_TYPE, session=SESSION, what="Release version 1.4.0.", **extra):
    argv = ["request-set"]
    for position, command in enumerate(commands, start=1):
        argv += ["--command", command, "--does", f"Step {position} of the release.",
                 "--impact", "Changes the remote repository."]
    argv += ["--what", what, "--question", "Release version 1.4.0?",
             "--rollback", "Revert on main; the published release cannot be undone.",
             "--verification", "gh release view v1.4.0", "--shared-state", "Yes: main and the release.",
             "--json"]
    if "GAIA_DISPATCH_AGENT" not in extra:
        argv += ["--session-id", session, "--agent-id", agent]
    return _gaia(host, *argv, caller=AGENT_ID, **extra)


def _requested(host, commands, **kwargs) -> str:
    result = _request(host, commands, **kwargs)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])["approval_id"]


def _rows(db, sql, *args) -> list:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _answer(question: dict, label: str, repo: str) -> None:
    _adapter().adapt_post_tool_use(_adapter().parse_event(json.dumps({
        "session_id": SESSION, "transcript_path": "/nonexistent/transcript.jsonl", "cwd": repo,
        "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_ask",
        "tool_input": {"questions": [question]},
        "tool_response": {"questions": [question], "answers": {question["question"]: label}},
    })))


def _asked(host, approval_id: str) -> dict:
    from gaia.approvals import core

    [shown] = core.hand_out_question([approval_id], session_id=SESSION, agent_id="gaia-orchestrator")
    core.record_presentation(approval_id, native_ref="toolu_ask", session_id=SESSION, agent_id="gaia-orchestrator")
    return shown.questions[0]


def test_a_task_of_eight_signed_commands_is_one_question_showing_every_command(host):
    approval_id = _requested(host, TASK)

    asked = _gaia(host, "question", CLAUDE_CODE_SESSION_ID=SESSION)
    assert asked.returncode == 0, asked.stdout + asked.stderr
    [question] = json.loads(asked.stdout)["questions"]
    lines = question["question"].splitlines()
    assert lines[0] == f"Approval request · {AGENT_TYPE} · {len(TASK)} commands"
    assert lines[-1] == "· Runs 1 local step  (no risk)", "the unsigned commit is shown, last"
    assert not any(command in question["question"] for command in TASK)
    preview = question["options"][0]["preview"].split("\n\n")
    assert preview[1::2] == [f"`{command}`" for command in TASK]
    assert question["options"][0]["description"] == f"Authorizes exactly these {len(TASK)} commands"
    assert _rows(host["db"], "SELECT id FROM approvals WHERE status = 'pending'") == [(approval_id,)]


def test_the_same_task_in_opencode_still_splits_at_four_commands(host):
    refused = _request(host, TASK, GAIA_HOST_SESSION_ID="ses-opencode",
                       GAIA_DISPATCH_AGENT=AGENT_TYPE, GAIA_DISPATCH_TURN=AGENT_ID)

    assert refused.returncode != 0
    assert "at most 4 commands on this host" in refused.stdout + refused.stderr
    assert _rows(host["db"], "SELECT COUNT(*) FROM approvals") == [(0,)]


def test_one_approve_runs_exactly_the_sealed_commands_in_order(host):
    repo = host["repo"]
    approval_id = _requested(host, TASK)
    adapter = _adapter()

    assert _pre(adapter, TASK[0], "toolu_early", repo) is None, "nothing runs before Approve"
    _answer(_asked(host, approval_id), "Approve", repo)

    assert _pre(adapter, "git push origin main --force", "toolu_other_bytes", repo) is None
    assert _pre(adapter, TASK[2], "toolu_out_of_order", repo) is None
    for position, command in enumerate(TASK):
        ran = _pre(adapter, command, f"toolu_step_{position}", repo)
        assert ran is not None, f"step {position + 1} ({command}) runs under the one signature"
        _post_success(adapter, ran, f"toolu_step_{position}", repo)

    assert [payload["command"] for _, payload in _outcomes(approval_id)] == SIGNED
    assert _rows(host["db"], "SELECT status FROM approval_grants WHERE approval_id = ?", approval_id) == [("CONSUMED",)]
    assert _pre(adapter, TASK[0], "toolu_again", repo) is None, "a spent signature runs nothing more"


def test_reject_on_the_one_question_rejects_every_command(host):
    repo = host["repo"]
    approval_id = _requested(host, TASK)

    _answer(_asked(host, approval_id), "Reject", repo)

    assert _rows(host["db"], "SELECT status FROM approvals WHERE id = ?", approval_id) == [("rejected",)]
    assert _rows(host["db"], "SELECT COUNT(*) FROM approval_grants WHERE approval_id = ?", approval_id) == [(0,)]
    adapter = _adapter()
    for position, command in enumerate(SIGNED):
        assert _pre(adapter, command, f"toolu_rejected_{position}", repo) is None, command


def test_question_with_no_ids_asks_every_pending_signature_of_this_session(host):
    from gaia.approvals import core, store

    first = _requested(host, SIGNED[:2], agent="developer", what="Publish main and its tag.")
    second = _requested(host, SIGNED[2:4], agent="gitops-operator", what="Merge the two release PRs.")
    _requested(host, SIGNED[4:5], session="ses-elsewhere", what="Close a PR in another session.")
    phraseless = core.seal_request(
        "command", [{"command": "gh pr close 99", "cwd": host["repo"]}],
        what="Close PR 99.", session_id=SESSION, agent_id="developer", operation="MUTATIVE command intercepted: close",
    )
    store.insert_requested(phraseless, agent_id="developer", session_id=SESSION)

    asked = _gaia(host, "question", CLAUDE_CODE_SESSION_ID=SESSION)
    assert asked.returncode == 0, asked.stdout + asked.stderr
    questions = json.loads(asked.stdout)["questions"]
    assert [q["header"] for q in questions] == ["Signature 1/2", "Signature 2/2"]
    assert [q["question"].splitlines()[0] for q in questions] == [
        "Approval request · developer · 2 commands",
        "Approval request · gitops-operator · 2 commands",
    ]
    assert core.match_question_batch(questions)[0].approval_id == first
    assert core.match_question_batch(questions)[1].approval_id == second

    opencode = _gaia(host, "question", GAIA_HOST_SESSION_ID="ses-opencode")
    assert opencode.returncode != 0 and "name the approval ids" in opencode.stdout + opencode.stderr
