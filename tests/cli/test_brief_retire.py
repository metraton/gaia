"""`gaia brief retire` archives overtaken work without a completion handoff, never live work."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch, bootstrapped_db_template):
    from tests.conftest import copy_bootstrapped_db

    db_path = tmp_path / "gaia.db"
    copy_bootstrapped_db(bootstrapped_db_template, db_path)
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    return db_path


def _seed(db_path: Path, name: str, brief_status: str, plan_status: str | None,
          tasks: tuple[str, ...], acs: tuple[str, ...]) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("INSERT OR IGNORE INTO workspaces (name) VALUES ('me')")
        brief_id = con.execute(
            "INSERT INTO briefs (workspace, name, status) VALUES ('me', ?, ?)",
            (name, brief_status),
        ).lastrowid
        plan_id = None if plan_status is None else con.execute(
            "INSERT INTO plans (brief_id, status, content) VALUES (?, ?, 'p')",
            (brief_id, plan_status),
        ).lastrowid
        for order, status in enumerate(tasks, start=1):
            con.execute(
                "INSERT INTO tasks (plan_id, order_num, status) VALUES (?, ?, ?)",
                (plan_id, order, status),
            )
        for index, status in enumerate(acs, start=1):
            con.execute(
                "INSERT INTO acceptance_criteria (brief_id, ac_id, status) VALUES (?, ?, ?)",
                (brief_id, f"AC-{index}", status),
            )
        con.commit()
    finally:
        con.close()


def _statuses(db_path: Path, name: str) -> tuple[str, str | None, list[str]]:
    con = sqlite3.connect(str(db_path))
    try:
        brief_id, brief_status = con.execute(
            "SELECT id, status FROM briefs WHERE name = ?", (name,)
        ).fetchone()
        plan = con.execute("SELECT status FROM plans WHERE brief_id = ?", (brief_id,)).fetchone()
        plan_status = plan[0] if plan else None
        decisions = [r[0] for r in con.execute(
            "SELECT decision FROM brief_decisions WHERE brief_id = ? ORDER BY id", (brief_id,)
        )]
        return brief_status, plan_status, decisions
    finally:
        con.close()


def _retire(tmp_path: Path, name: str, dispatch_agent: str | None = None, *extra: str):
    return _gaia(tmp_path, dispatch_agent, "brief", "retire", name,
                 "--reason", "overtaken by the app team's suite", "--workspace", "me", *extra)


def _gaia(tmp_path: Path, dispatch_agent: str | None, *argv: str):
    env = {k: v for k, v in os.environ.items() if k != "GAIA_DISPATCH_AGENT"}
    env["GAIA_DB"] = str(tmp_path / "gaia.db")
    if dispatch_agent is not None:
        env["GAIA_DISPATCH_AGENT"] = dispatch_agent
    result = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "bin" / "gaia"), *argv],
        env=env, cwd=str(tmp_path), capture_output=True, text=True, check=False, timeout=60,
    )
    print(f"$ gaia {' '.join(argv)}\n{result.stdout}{result.stderr}exit={result.returncode}")
    return result


@pytest.mark.parametrize("brief_status, plan_status", [
    ("open", "draft"),
    ("in-progress", "active"),
])
def test_overtaken_brief_ends_archived_with_its_plan_closed_and_reason_recorded(
    tmp_db, tmp_path, brief_status, plan_status
):
    from gaia.briefs.store import verify_brief

    _seed(tmp_db, "overtaken", brief_status, plan_status,
          tasks=("done", "skipped"), acs=("done", "descoped"))

    result = _retire(tmp_path, "overtaken")
    assert result.returncode == 0, result.stderr
    assert f"{brief_status} -> archived" in result.stdout
    assert _statuses(tmp_db, "overtaken") == (
        "archived", "closed", ["Retired without completion: overtaken by the app team's suite"],
    )
    kinds = {i["kind"] for i in verify_brief("me", "overtaken", db_path=tmp_db)["inconsistencies"]}
    assert "closed_plan_without_completion_handoff" not in kinds


@pytest.mark.parametrize("tasks, acs, agent, blocker", [
    (("skipped", "pending"), ("descoped",), None, "task order_num=2 is 'pending'"),
    (("skipped",), ("descoped", "pending"), None, "AC 'AC-2' is 'pending'"),
    (("skipped",), ("descoped",), "developer", "restricted to curator agents"),
])
def test_live_work_or_a_non_curator_is_refused_by_name_and_nothing_is_written(
    tmp_db, tmp_path, tasks, acs, agent, blocker
):
    _seed(tmp_db, "live", "in-progress", "active", tasks=tasks, acs=acs)

    result = _retire(tmp_path, "live", dispatch_agent=agent)
    assert result.returncode != 0
    assert blocker in result.stderr
    assert _statuses(tmp_db, "live") == ("in-progress", "active", [])


def test_a_pending_ac_that_computes_done_is_synced_not_a_blocker(tmp_db):
    from gaia.briefs.store import retire_brief

    _seed(tmp_db, "synced", "in-progress", "active", tasks=("done", "skipped"), acs=("pending",))
    con = sqlite3.connect(str(tmp_db))
    try:
        task_id, brief_id = con.execute(
            "SELECT t.id, p.brief_id FROM tasks t JOIN plans p ON p.id = t.plan_id "
            "WHERE t.order_num = 1"
        ).fetchone()
        con.execute("INSERT INTO task_gates (task_id, verification_type, status) "
                    "VALUES (?, 'self_review', 'pass')", (task_id,))
        con.execute("INSERT INTO task_acceptance_criteria (task_id, ac_id) VALUES (?, 'AC-1')", (task_id,))
        con.execute("INSERT INTO evidence (brief_id, ac_id, type, text) VALUES (?, 'AC-1', 'text', 'ok')",
                    (brief_id,))
        con.commit()
    finally:
        con.close()

    result = retire_brief("me", "synced", "overtaken", db_path=tmp_db)

    assert (result["retired"], result["synced"]) == (True, ["AC-1"])
    con = sqlite3.connect(str(tmp_db))
    try:
        assert con.execute("SELECT status FROM acceptance_criteria WHERE ac_id = 'AC-1' "
                           "AND brief_id = ?", (brief_id,)).fetchone()[0] == "done"
    finally:
        con.close()


def test_descope_open_settles_open_work_and_retires_in_one_command(tmp_db, tmp_path):
    _seed(tmp_db, "overtaken", "in-progress", "active",
          tasks=("done", "pending", "pending"), acs=("pending", "pending", "blocked", "descoped"))
    con = sqlite3.connect(str(tmp_db))
    try:
        brief_id, plan_id = con.execute(
            "SELECT b.id, p.id FROM briefs b JOIN plans p ON p.brief_id = b.id "
            "WHERE b.name = 'overtaken'").fetchone()
        done_task, open_task = (con.execute(
            "SELECT id FROM tasks WHERE plan_id = ? AND order_num = ?", (plan_id, order)
        ).fetchone()[0] for order in (1, 2))
        con.execute("UPDATE plans SET pause_reason = 'waiting on the vendor', "
                    "paused_at = '2026-12-01T00:00:00Z' WHERE id = ?", (plan_id,))
        con.execute("INSERT INTO task_gates (task_id, verification_type, status) "
                    "VALUES (?, 'self_review', 'pass')", (done_task,))
        con.executemany("INSERT INTO task_acceptance_criteria (task_id, ac_id) VALUES (?, 'AC-1')",
                        [(done_task,), (open_task,)])
        con.execute("INSERT INTO evidence (brief_id, ac_id, type, text) VALUES (?, 'AC-1', 'text', 'ok')",
                    (brief_id,))
        con.commit()
    finally:
        con.close()

    refused = _retire(tmp_path, "overtaken", "developer", "--descope-open")
    assert refused.returncode != 0 and "restricted to curator agents" in refused.stderr
    assert _statuses(tmp_db, "overtaken") == ("in-progress", "active", [])

    result = _retire(tmp_path, "overtaken", None, "--descope-open")
    assert result.returncode == 0, result.stderr

    reason = "overtaken by the app team's suite"
    assert _statuses(tmp_db, "overtaken") == ("archived", "closed", [
        f"Tasks T2, T3 pending -> skipped at retirement: {reason}",
        f"AC-2 pending -> descoped at retirement: {reason}",
        f"AC-3 blocked -> descoped at retirement: {reason}",
        f"Retired without completion: {reason}",
    ])
    con = sqlite3.connect(str(tmp_db))
    try:
        assert [r[0] for r in con.execute(
            "SELECT status FROM tasks WHERE plan_id = ? ORDER BY order_num", (plan_id,))] == [
            "done", "skipped", "skipped"]
        assert [r[0] for r in con.execute(
            "SELECT status FROM acceptance_criteria WHERE brief_id = ? ORDER BY id", (brief_id,))] == [
            "done", "descoped", "descoped", "descoped"], "AC-1 computes done once T2 is skipped"
        assert con.execute("SELECT pause_reason FROM plans WHERE id = ?", (plan_id,)).fetchone()[0] is None
    finally:
        con.close()


def test_a_brief_with_no_plan_retires_and_closes_saying_there_was_no_plan(tmp_db, tmp_path):
    _seed(tmp_db, "unplanned", "draft", None, tasks=(), acs=("pending", "blocked", "done"))
    _seed(tmp_db, "unplanned-done", "draft", None, tasks=(), acs=("descoped",))

    retired = _retire(tmp_path, "unplanned", None, "--descope-open")
    closed = _gaia(tmp_path, None, "brief", "close", "unplanned-done", "--workspace", "me")

    assert retired.returncode == 0, retired.stderr
    assert "no plan to close" in retired.stdout
    reason = "overtaken by the app team's suite"
    assert _statuses(tmp_db, "unplanned") == ("archived", None, [
        f"AC-1 pending -> descoped at retirement: {reason}",
        f"AC-2 blocked -> descoped at retirement: {reason}",
        f"Retired without completion: {reason}",
    ])
    assert closed.returncode == 0, closed.stderr
    assert "no plan to close" in closed.stdout
    assert _statuses(tmp_db, "unplanned-done")[:2] == ("closed", None)


def test_a_retirement_needs_a_reason_and_a_finished_brief_is_not_retired(tmp_db):
    from gaia.briefs.store import retire_brief

    _seed(tmp_db, "no-reason", "open", "draft", tasks=("skipped",), acs=("descoped",))
    _seed(tmp_db, "finished", "closed", "closed", tasks=("done",), acs=("done",))

    with pytest.raises(ValueError, match="needs a reason"):
        retire_brief("me", "no-reason", "  ", db_path=tmp_db)
    with pytest.raises(ValueError, match="set-status finished archived"):
        retire_brief("me", "finished", "r", db_path=tmp_db)


def test_an_ac_status_reason_is_recorded_as_a_brief_decision(tmp_db):
    from gaia.store.writer import set_ac_status

    _seed(tmp_db, "descope", "open", "draft", tasks=("pending",), acs=("pending",))

    result = set_ac_status("me", "descope", "AC-1", "descoped",
                           reason="covered by the app suite", db_path=tmp_db)

    assert result["decision_id"] is not None
    assert _statuses(tmp_db, "descope")[2] == ["AC-1 pending -> descoped: covered by the app suite"]
