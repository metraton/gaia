"""A signed command reruns without a new signature only when its run failed with no effect or never started."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.hooks.test_terminal_event_close import (  # noqa: F401 - the fixture is used by name
    AGENT_ID,
    AGENT_TYPE,
    SESSION,
    _adapter,
    _grant,
    _post_failure,
    _post_success,
    _pre,
    host,
)

PUSH = "git push origin feat/x"
MERGE = "gh pr merge 7 --squash"
SCRIPT = "make deploy"
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _requested(repo: str, commands: list[str], *, turn: str = AGENT_ID) -> str:
    from gaia.approvals import core

    return core.request_command_set(
        [{"command": command, "cwd": repo, "does": "Publishes a step.", "impact": "Lands on the remote."}
         for command in commands],
        what="Publish the branch and merge it.", question="Publish the branch?",
        session_id=SESSION, agent_id=AGENT_TYPE, rollback="Revert on main.",
        verification="gh pr view 7", shared_state="Yes: the remote branch.", turn=turn,
    )


def _approve(approval_id: str) -> str:
    from gaia.approvals import core

    core.record_presentation(approval_id, native_ref="toolu_question", session_id=SESSION, agent_id="gaia-orchestrator")
    assert core.decide(native_ref="toolu_question", option_key="approve", session_id=SESSION).status == "activated"
    return approval_id


def _approved(repo: str, commands: list[str], *, turn: str = AGENT_ID) -> str:
    return _approve(_requested(repo, commands, turn=turn))


def _expire(db, approval_id: str) -> None:
    con = sqlite3.connect(db)
    try:
        con.execute(
            "UPDATE approval_grants SET expires_at='2000-01-01T00:00:00Z', status='EXPIRED' WHERE approval_id=?",
            (approval_id,),
        )
        con.commit()
    finally:
        con.close()


def _fail(adapter, command: str, tool_use_id: str, repo: str) -> None:
    ran = _pre(adapter, command, tool_use_id, repo)
    assert ran is not None
    _post_failure(adapter, ran, tool_use_id, repo, error="Exit code 1")


def test_a_retry_after_a_non_zero_exit_runs_free_and_finishes_the_set(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved(repo, [PUSH, MERGE])
    _fail(adapter, PUSH, "toolu_first", repo)
    assert _grant(host["db"], approval_id)["status"] == "FAILED"

    for position, command in enumerate([PUSH, MERGE]):
        ran = _pre(adapter, command, f"toolu_retry_{position}", repo)
        assert ran is not None, f"{command} runs under the same signature"
        _post_success(adapter, ran, f"toolu_retry_{position}", repo)

    assert _grant(host["db"], approval_id)["status"] == "CONSUMED"
    con = sqlite3.connect(host["db"])
    pending = con.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
    con.close()
    assert pending == 0, "the request the first block sealed is withdrawn once the retry runs"


def test_a_retry_after_a_successful_run_asks_again(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved(repo, [PUSH])
    ran = _pre(adapter, PUSH, "toolu_first", repo)
    _post_success(adapter, ran, "toolu_first", repo)

    assert _pre(adapter, PUSH, "toolu_again", repo) is None
    assert _grant(host["db"], approval_id)["status"] == "CONSUMED"


def test_an_expired_grant_whose_command_never_ran_runs_inside_the_window(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved(repo, [PUSH])
    from gaia.store.writer import _now_iso

    con = sqlite3.connect(host["db"])
    con.execute("UPDATE approval_grants SET expires_at=?, status='EXPIRED' WHERE approval_id=?", (_now_iso(), approval_id))
    con.commit()
    con.close()

    assert _pre(adapter, PUSH, "toolu_late", repo) is not None


def test_an_expired_grant_past_the_retry_window_asks_again(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved(repo, [PUSH])
    con = sqlite3.connect(host["db"])
    con.execute("UPDATE approval_grants SET created_at='2000-01-01T00:00:00Z' WHERE approval_id=?", (approval_id,))
    con.commit()
    con.close()
    _expire(host["db"], approval_id)

    assert _pre(adapter, PUSH, "toolu_late", repo) is None


def test_the_retry_window_runs_an_hour_from_approve_when_the_request_waited_45_minutes(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _requested(repo, [PUSH])
    asked = datetime.now(timezone.utc) - timedelta(minutes=45)
    con = sqlite3.connect(host["db"])
    con.execute("UPDATE approvals SET created_at=? WHERE id=?", (asked.strftime(STAMP), approval_id))
    con.commit()
    con.close()
    _approve(approval_id)
    _fail(adapter, PUSH, "toolu_first", repo)

    assert _pre(adapter, PUSH, "toolu_retry", repo) is not None
    con = sqlite3.connect(host["db"])
    decided, = con.execute("SELECT decided_at FROM approvals WHERE id=?", (approval_id,)).fetchone()
    reopened_until, = con.execute(
        "SELECT expires_at FROM approval_grants WHERE approval_id=?", (approval_id,),
    ).fetchone()
    con.close()
    gap = datetime.strptime(reopened_until, STAMP) - datetime.strptime(decided, STAMP)
    assert abs(gap - timedelta(minutes=60)) <= timedelta(seconds=1)


def test_a_different_command_text_never_reuses_the_grant(host):
    repo, adapter = host["repo"], _adapter()
    _approved(repo, [PUSH])
    _fail(adapter, PUSH, "toolu_first", repo)

    assert _pre(adapter, "git push origin feat/y", "toolu_other", repo) is None
    assert _pre(adapter, f"{PUSH} --force", "toolu_forced", repo) is None


def test_another_turns_grant_neither_runs_nor_retries_here(host):
    repo, adapter = host["repo"], _adapter()
    approval_id = _approved(repo, [PUSH], turn="a0000000000000000")

    assert _pre(adapter, PUSH, "toolu_first", repo) is None
    assert _pre(adapter, PUSH, "toolu_retry", repo) is None
    assert _grant(host["db"], approval_id)["status"] == "PENDING"


def test_a_failed_command_whose_exit_cannot_prove_no_effect_asks_again(host):
    repo, adapter = host["repo"], _adapter()
    Path(repo, "Makefile").write_text("deploy:\n\tgh workflow run deploy.yml\n")
    approval_id = _approved(repo, [SCRIPT])
    _fail(adapter, SCRIPT, "toolu_first", repo)

    assert _pre(adapter, SCRIPT, "toolu_retry", repo) is None
    assert _grant(host["db"], approval_id)["status"] == "FAILED"


@pytest.mark.parametrize(("command", "proves"), [
    ("git push origin feat/x", True),
    ("git -C /repo push -u origin feat/x", True),
    ("gh pr merge 7 --squash --repo o/r", True),
    ("mywrapper pr merge 7 --squash", False),
    ("gh workflow run deploy.yml", True),
    ("git push origin feat/x v1.0", False),
    ("git push --tags origin", False),
    ("gh pr merge 7 --squash --delete-branch", False),
    ("gh release create v1 dist/app.tgz", False),
    ("bash deploy.sh", False),
    ("terraform apply plan.out", False),
    ("kubectl apply -f k8s/", False),
    ("git push origin feat/x | tee push.log", False),
])
def test_only_a_one_effect_command_counts_a_failure_as_no_effect(command, proves):
    from gaia.approvals.retry import failure_proves_no_effect

    assert failure_proves_no_effect(command) is proves
