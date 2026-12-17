"""Managed briefs and plans, phase B: pause, re-verification, plan history,
the managed change flow, and the orchestrator's lane over them.

Matchable as one suite::

    pytest tests/test_brief_plan_managed_phase_b.py -q

Like phase A, every test runs against a disposable substrate and goes through
the real writers, CLI handlers, birth validator and orchestrator guard.
"""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT, _REPO_ROOT / "bin", _REPO_ROOT / "hooks"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
# Appended, not prepended: tests/cli would otherwise shadow bin/cli.
if str(_REPO_ROOT / "tests") not in sys.path:
    sys.path.append(str(_REPO_ROOT / "tests"))

from test_brief_plan_managed import (  # noqa: E402  (shared phase A helpers)
    _BRIEF,
    _WS,
    _brief_id,
    _cli,
    _gate,
    _pass,
    _seed,
    _task_status,
    db,  # noqa: F401  (fixture)
)


def _plan_row(db: Path) -> dict:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    try:
        return dict(con.execute(
            "SELECT p.* FROM plans p JOIN briefs b ON b.id = p.brief_id "
            "WHERE b.name = ?", (_BRIEF,)).fetchone())
    finally:
        con.close()


def _task_id(db: Path, order: int) -> int:
    con = sqlite3.connect(str(db))
    try:
        return con.execute(
            "SELECT t.id FROM tasks t JOIN plans p ON p.id = t.plan_id "
            "JOIN briefs b ON b.id = p.brief_id WHERE b.name = ? AND t.order_num = ?",
            (_BRIEF, order)).fetchone()[0]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 1. Pause (AC-5): an active plan stops with a reason and resumes where it was.
# ---------------------------------------------------------------------------

def test_pausing_needs_a_reason_and_an_active_plan(db):
    from gaia.store.writer import pause_plan, set_plan_status

    _seed(db)
    with pytest.raises(ValueError, match="reason"):
        pause_plan(_WS, _BRIEF, "  ", db_path=db)

    set_plan_status(_WS, _BRIEF, "draft", db_path=db)
    with pytest.raises(ValueError, match="active"):
        pause_plan(_WS, _BRIEF, "waiting on the vendor", db_path=db)


def test_a_paused_plan_keeps_its_tasks_and_resumes_where_it_was(db):
    from gaia.store.writer import pause_plan, resume_plan, set_plan_status

    gate_1, _gate_2 = _seed(db, tasks=2)
    _pass(db, 1, gate_1)

    pause_plan(_WS, _BRIEF, "waiting on the vendor", db_path=db)
    plan = _plan_row(db)
    assert plan["status"] == "active", "paused means approved-but-stopped"
    assert plan["pause_reason"] == "waiting on the vendor"
    assert plan["paused_at"] is not None
    with pytest.raises(ValueError, match="paused"):
        set_plan_status(_WS, _BRIEF, "closed", db_path=db)

    resume_plan(_WS, _BRIEF, db_path=db)
    plan = _plan_row(db)
    assert plan["paused_at"] is None and plan["pause_reason"] is None
    assert _task_status(db, 1) == "done"
    assert _task_status(db, 2) == "pending"


def test_a_paused_plan_refuses_the_birth_of_a_task_execution(db):
    from gaia.store.writer import pause_plan, resume_plan
    from modules.agents.dispatch_binding import (
        DEGRADABLE_BINDING_REASONS,
        DispatchBindingError,
        validate_dispatch_binding,
    )

    _seed(db)
    task_id = _task_id(db, 1)
    pause_plan(_WS, _BRIEF, "waiting on the vendor", db_path=db)

    with pytest.raises(DispatchBindingError) as exc:
        validate_dispatch_binding(kind="task_execution", plan_task_id=task_id,
                                  db_path=db)
    assert exc.value.reason == "plan_task_id_plan_paused"
    assert "waiting on the vendor" in str(exc.value)
    assert exc.value.reason in DEGRADABLE_BINDING_REASONS

    resume_plan(_WS, _BRIEF, db_path=db)
    validate_dispatch_binding(kind="task_execution", plan_task_id=task_id,
                              db_path=db)


def test_a_task_of_a_plan_that_is_not_active_is_not_dispatched(db):
    from gaia.store.writer import set_plan_status
    from modules.agents.dispatch_binding import (
        DEGRADABLE_BINDING_REASONS,
        DispatchBindingError,
        validate_dispatch_binding,
    )

    _seed(db)
    task_id = _task_id(db, 1)
    set_plan_status(_WS, _BRIEF, "draft", db_path=db)

    with pytest.raises(DispatchBindingError) as exc:
        validate_dispatch_binding(kind="task_execution", plan_task_id=task_id,
                                  db_path=db)
    assert exc.value.reason == "plan_task_id_plan_not_active"
    assert "'draft'" in str(exc.value)
    assert exc.value.reason in DEGRADABLE_BINDING_REASONS

    set_plan_status(_WS, _BRIEF, "active", db_path=db)
    validate_dispatch_binding(kind="task_execution", plan_task_id=task_id,
                              db_path=db)


def test_a_change_is_requested_only_on_an_active_plan(db, capsys):
    from gaia.store.writer import request_plan_change, set_plan_status

    _seed(db)
    set_plan_status(_WS, _BRIEF, "draft", db_path=db)
    with pytest.raises(ValueError, match="active"):
        request_plan_change(_WS, _BRIEF, "scope moved", db_path=db)
    assert _cli("plan", ["plan", "change", "request", _BRIEF,
                         "--reason", "scope moved"]) != 0
    assert "active" in capsys.readouterr().err

    set_plan_status(_WS, _BRIEF, "active", db_path=db)
    assert request_plan_change(_WS, _BRIEF, "scope moved",
                               db_path=db)["status"] == "requested"


# ---------------------------------------------------------------------------
# 2. Re-verification (AC-1, second trigger).
# ---------------------------------------------------------------------------

def test_reverification_keeps_the_verdict_marks_it_stale_and_reopens(db):
    from gaia.store.writer import request_gate_reverification

    (gate_id,) = _seed(db)
    _pass(db, 1, gate_id)
    assert _task_status(db, 1) == "done"

    res = request_gate_reverification(_WS, _BRIEF, 1, gate_id,
                                      "suspect flaky runner", db_path=db)

    gate = _gate(db, gate_id)
    assert gate["status"] == "pass", "the old verdict is kept"
    assert gate["stale_at"] is not None
    assert "suspect flaky runner" in gate["stale_reason"]
    assert _task_status(db, 1) == "pending"
    assert res["derived_closure"]["action"] == "reopen"

    _pass(db, 1, gate_id)
    assert _gate(db, gate_id)["stale_at"] is None
    assert _task_status(db, 1) == "done"


def test_reverification_needs_an_approved_gate_and_a_reason(db):
    from gaia.store.writer import request_gate_reverification

    (gate_id,) = _seed(db)
    with pytest.raises(ValueError, match="pass"):
        request_gate_reverification(_WS, _BRIEF, 1, gate_id, "why", db_path=db)
    _pass(db, 1, gate_id)
    with pytest.raises(ValueError, match="reason"):
        request_gate_reverification(_WS, _BRIEF, 1, gate_id, "", db_path=db)


# ---------------------------------------------------------------------------
# 3. Plan history (decision 5).
# ---------------------------------------------------------------------------

def test_resaving_an_existing_plan_keeps_the_previous_version_and_its_reason(db, capsys):
    from gaia.store.writer import get_plan, get_plan_history, upsert_plan

    _seed(db)
    upsert_plan(_WS, _BRIEF, content="plan v2", status="active",
                reason="split task 1", db_path=db)
    upsert_plan(_WS, _BRIEF, content="plan v2", status="active", db_path=db)

    history = get_plan_history(_WS, _BRIEF, db_path=db)
    assert [(v["version"], v["content"], v["reason"]) for v in history] == [
        (1, "plan", "split task 1"),
    ], "an unchanged re-save records no version"
    assert get_plan(_WS, _BRIEF, db_path=db)["version"] == 2

    assert _cli("plan", ["plan", "history", _BRIEF]) == 0
    out = capsys.readouterr().out
    assert "v1" in out and "split task 1" in out and "v2 (current)" in out


def test_the_cli_refuses_a_content_change_without_a_reason(db):
    _seed(db)
    assert _cli("plan", ["plan", "save", "--brief", _BRIEF, "--content", "other"]) == 1
    assert _cli("plan", ["plan", "save", "--brief", _BRIEF, "--content", "other",
                         "--reason", "rewrote the approach"]) == 0


# ---------------------------------------------------------------------------
# 4. Managed change (AC-4, decision 4).
# ---------------------------------------------------------------------------

def test_an_applied_change_versions_the_plan_and_stales_only_affected_tasks(db):
    from gaia.store.writer import (
        apply_plan_change,
        approve_plan_change,
        get_plan,
        get_plan_history,
        list_plan_changes,
        propose_plan_change,
        request_plan_change,
    )

    gate_1, gate_2 = _seed(db, tasks=2)
    _pass(db, 1, gate_1)
    _pass(db, 2, gate_2)

    with pytest.raises(ValueError, match="justification"):
        request_plan_change(_WS, _BRIEF, "", db_path=db)
    change_id = request_plan_change(
        _WS, _BRIEF, "the API moved to v2", db_path=db)["change_id"]
    with pytest.raises(ValueError, match="open change"):
        request_plan_change(_WS, _BRIEF, "another", db_path=db)
    with pytest.raises(ValueError, match="proposed"):
        approve_plan_change(_WS, _BRIEF, change_id, db_path=db)

    propose_plan_change(_WS, _BRIEF, change_id, "re-point task 2 at v2",
                        [(2, "calls the old endpoint")], db_path=db)
    with pytest.raises(ValueError, match="approved"):
        apply_plan_change(_WS, _BRIEF, change_id, db_path=db)
    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)

    res = apply_plan_change(_WS, _BRIEF, change_id, content="plan for v2",
                            db_path=db)

    assert res["version"] == 2
    plan = get_plan(_WS, _BRIEF, db_path=db)
    assert plan["content"] == "plan for v2" and plan["version"] == 2
    (old,) = get_plan_history(_WS, _BRIEF, db_path=db)
    assert old["content"] == "plan" and "the API moved to v2" in old["reason"]
    assert old["change_id"] == change_id

    assert _task_status(db, 1) == "done", "an untouched verified task stays done"
    assert _gate(db, gate_1)["stale_at"] is None
    assert _task_status(db, 2) == "pending"
    assert "calls the old endpoint" in _gate(db, gate_2)["stale_reason"]

    (change,) = list_plan_changes(_WS, _BRIEF, db_path=db)
    assert change["status"] == "applied"
    assert change["tasks"] == [{"order_num": 2, "reason": "calls the old endpoint", "gates": []}]


def _change_status(db: Path, change_id: int) -> str:
    from gaia.store.writer import list_plan_changes

    return next(c["status"] for c in list_plan_changes(_WS, _BRIEF, db_path=db)
                if c["id"] == change_id)


def test_approving_a_change_over_a_failed_gate_takes_the_signed_flag(db, capsys):
    from gaia.store.writer import propose_plan_change, request_plan_change, set_gate_status

    _, gate_2 = _seed(db, tasks=2)
    set_gate_status(_WS, _BRIEF, 2, gate_2, "fail", cause="product", db_path=db)
    change_id = request_plan_change(_WS, _BRIEF, "accept a stand-in", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "reword the check",
                        [(2, f"gate {gate_2} relaxed")], db_path=db)

    assert _cli("plan", ["plan", "change", "approve", _BRIEF, str(change_id)]) == 1
    err = capsys.readouterr().err
    assert f"gate(s) {gate_2}" in err
    assert f"approve {_BRIEF} {change_id} --workspace {_WS} --rewrites-failed-gate" in err
    assert _change_status(db, change_id) == "proposed"

    assert _cli("plan", ["plan", "change", "approve", _BRIEF, str(change_id),
                         "--rewrites-failed-gate"]) == 0
    assert _change_status(db, change_id) == "approved"
    assert _cli("plan", ["plan", "change", "apply", _BRIEF, str(change_id)]) == 0
    assert _change_status(db, change_id) == "applied"


def test_a_change_that_leaves_the_failed_gate_out_approves_unsigned(db):
    from gaia.store.writer import (
        add_gate_to_task,
        approve_plan_change,
        propose_plan_change,
        request_plan_change,
        set_gate_status,
    )

    (failed,) = _seed(db, tasks=1)
    other = add_gate_to_task(_WS, _BRIEF, 1, "command", evidence_shape="pytest -q -k b",
                             db_path=db)["gate_id"]
    set_gate_status(_WS, _BRIEF, 1, failed, "fail", cause="product", db_path=db)
    change_id = request_plan_change(_WS, _BRIEF, "tighten the other check", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "tighten",
                        [(1, "only the other gate", [other])], db_path=db)

    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)
    assert _change_status(db, change_id) == "approved"


def test_a_stale_fail_still_takes_the_signed_flag(db):
    from gaia.store.writer import (
        approve_plan_change,
        propose_plan_change,
        request_plan_change,
        set_gate_status,
        update_gate,
    )

    (gate,) = _seed(db, tasks=1)
    set_gate_status(_WS, _BRIEF, 1, gate, "fail", cause="product", db_path=db)
    update_gate(_WS, _BRIEF, 1, gate, evidence_shape="pytest -q -k looser", db_path=db)
    assert _gate(db, gate)["stale_at"] is not None and _gate(db, gate)["status"] == "fail"
    change_id = request_plan_change(_WS, _BRIEF, "loosen", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "loosen", [(1, "relaxed")], db_path=db)

    with pytest.raises(ValueError, match="--rewrites-failed-gate"):
        approve_plan_change(_WS, _BRIEF, change_id, db_path=db)


def test_a_gate_that_fails_after_an_unsigned_approve_stops_the_apply(db):
    from gaia.store.writer import (
        apply_plan_change,
        approve_plan_change,
        get_plan,
        propose_plan_change,
        request_plan_change,
        set_gate_status,
    )

    (gate,) = _seed(db, tasks=1)
    change_id = request_plan_change(_WS, _BRIEF, "reword", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "reword", [(1, "reworded")], db_path=db)
    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)
    set_gate_status(_WS, _BRIEF, 1, gate, "fail", cause="product", db_path=db)

    with pytest.raises(ValueError, match=f"gate\\(s\\) {gate}.*withdraw"):
        apply_plan_change(_WS, _BRIEF, change_id, content="looser plan", db_path=db)
    assert _change_status(db, change_id) == "approved"
    assert get_plan(_WS, _BRIEF, db_path=db)["content"] == "plan"


def test_only_the_flagged_approve_asks_for_a_signature():
    from modules.security.mutative_verbs import detect_mutative_command

    assert not detect_mutative_command("gaia plan change approve my-brief 4").is_mutative
    signed = detect_mutative_command(
        "gaia plan change approve my-brief 4 --rewrites-failed-gate")
    assert signed.is_mutative and "--rewrites-failed-gate" in signed.dangerous_flags


def test_the_v57_migration_keeps_existing_plans_readable():
    migration = _REPO_ROOT / "scripts" / "migrations" / "v56_to_v57.sql"
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(
        "CREATE TABLE briefs (id INTEGER PRIMARY KEY);"
        "CREATE TABLE plans (id INTEGER PRIMARY KEY, brief_id INTEGER, status TEXT,"
        " content TEXT, created_at TEXT, updated_at TEXT);"
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY, plan_id INTEGER);"
        "INSERT INTO briefs VALUES (1);"
        "INSERT INTO plans VALUES (1, 1, 'active', 'old plan', 'c', 'u');"
    )
    con.executescript(migration.read_text())

    plan = dict(con.execute("SELECT * FROM plans").fetchone())
    assert plan["status"] == "active" and plan["content"] == "old plan"
    assert plan["paused_at"] is None and plan["pause_reason"] is None
    for table in ("plan_versions", "plan_changes", "plan_change_tasks"):
        assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# 5. The orchestrator's lane (AC-7).
# ---------------------------------------------------------------------------

_GAIA = "/abs/path/bin/gaia"


@pytest.fixture()
def guard(monkeypatch):
    from modules.security import gaia_cli_only_guard as g

    monkeypatch.setattr(g, "is_trusted_gaia_binary", lambda token: token == _GAIA)
    return g


@pytest.mark.table("command", [
    "plan pause my-brief --reason=vendor",
    "plan resume my-brief",
    "plan history my-brief",
    "plan change list my-brief",
    "plan change request my-brief --reason=api-moved",
    "plan change approve my-brief 4",
    "plan change approve my-brief 4 --rewrites-failed-gate",
    "task gate reverify my-brief 1 3 --reason=flaky",
    "brief decision add my-brief --text=keep-sqlite",
])
def test_the_orchestrator_may_coordinate_the_plan(guard, command):
    allowed, reason = guard.check(f"{_GAIA} {command}", {})
    assert allowed is True, reason


@pytest.mark.table("command", [
    "task gate set-status my-brief 1 3 pass",
    "task gate set-status my-brief 1 3 fail --cause=product",
    "task set-status my-brief 1 done --override --reason=x",
    "evidence add my-brief AC-1 --type=text --text=x",
    "ac set-status my-brief AC-1 done",
    "plan change propose my-brief 4 --summary=x --affects=2:y",
    "plan change apply my-brief 4",
    "task cover my-brief 1 AC-1",
    "task depend my-brief 2 1",
    "plan pause my-brief",
    "task gate reverify my-brief 1 3",
    "plan change request my-brief",
])
def test_the_orchestrator_may_not_judge_close_or_restructure(guard, command):
    allowed, _reason = guard.check(f"{_GAIA} {command}", {})
    assert allowed is False


def _epilog_section(start: str, end: str) -> str:
    text = (_REPO_ROOT / "bin" / "gaia").read_text(encoding="utf-8")
    epilog = text.split('_EPILOG = """', 1)[1].split('"""', 1)[0]
    return epilog.split(start, 1)[1].split(end, 1)[0]


def test_the_help_epilog_lists_the_new_lane():
    mine = _epilog_section("WRITE the orchestrator owns", "WRITE a specialist owns")
    for verb in ("pause", "resume", "change request|approve", "gate reverify",
                 "decision add"):
        assert verb in mine, verb
    reads = _epilog_section("READ -- changes nothing", "WRITE the orchestrator owns")
    assert "history" in reads and "change list" in reads
    theirs = _epilog_section("WRITE a specialist owns", "The READ lane")
    for verb in ("change propose|apply", "cover", "depend"):
        assert verb in theirs, verb


def test_brief_verify_recommends_only_verbs_in_the_orchestrators_lane(db, guard):
    from gaia.briefs.store import set_status_brief, verify_brief

    _seed(db, acs=("AC-1", "AC-2"))
    set_status_brief(_WS, _BRIEF, "in-progress", db_path=db)
    set_status_brief(_WS, _BRIEF, "closed", db_path=db)

    details = [i["detail"] for i in
               verify_brief(_WS, _BRIEF, db_path=db)["inconsistencies"]]
    assert any("AC-1" in d and "closed" in d for d in details)
    assert not any("ac set-status" in d for d in details)
    commands = [c for d in details for c in re.findall(r"`gaia ([^`]+)`", d)]
    for command in commands:
        tokens = tuple(command.split())
        assert guard.match_allowed_phrase(tokens, guard.ALLOWED_PHRASES), command


# ---------------------------------------------------------------------------
# 6. Final adjustments: open-question marks and the stdin plan body.
# ---------------------------------------------------------------------------

def test_brief_verify_reports_every_field_still_marked_falta_aclarar(db):
    from gaia.briefs import upsert_brief
    from gaia.briefs.store import verify_brief

    _seed(db, acs=("AC-1", "AC-2"))
    upsert_brief(_WS, _BRIEF, {
        "title": _BRIEF,
        "objective": "FALTA ACLARAR: which tenants?",
        "context": "settled",
        "approach": "FALTA ACLARAR: sync or async?",
        "out_of_scope": "FALTA ACLARAR: the admin UI?",
        "acceptance_criteria": [
            {"ac_id": "AC-1", "description": "FALTA ACLARAR: what latency?"},
            {"ac_id": "AC-2", "description": "export holds"},
        ],
    }, db_path=db)

    result = verify_brief(_WS, _BRIEF, db_path=db)
    marked = [i["detail"] for i in result["inconsistencies"]
              if i["kind"] == "unresolved_clarification"]
    assert len(marked) == 4, marked
    for where in ("objective", "approach", "out_of_scope", "AC-1"):
        assert any(where in d for d in marked), where
    assert not any("context" in d or "AC-2" in d for d in marked)
    assert result["pass"] is False

    upsert_brief(_WS, _BRIEF, {
        "title": _BRIEF, "objective": "all tenants", "context": "settled",
        "approach": "async", "out_of_scope": "the admin UI",
        "acceptance_criteria": [
            {"ac_id": "AC-1", "description": "p95 under 200 ms"},
            {"ac_id": "AC-2", "description": "export holds"},
        ],
    }, db_path=db)
    kinds = {i["kind"] for i in
             verify_brief(_WS, _BRIEF, db_path=db)["inconsistencies"]}
    assert "unresolved_clarification" not in kinds


def test_save_and_apply_read_the_plan_body_from_stdin(db, monkeypatch):
    import io

    from gaia.store.writer import (
        approve_plan_change,
        get_plan,
        propose_plan_change,
        request_plan_change,
    )

    _seed(db)
    body = "## Plan\n\nquotes ' \" backticks ` and $HOME stay literal\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(body))
    assert _cli("plan", ["plan", "save", "--brief", _BRIEF, "--content-file", "-",
                         "--reason", "full plan body"]) == 0
    assert get_plan(_WS, _BRIEF, db_path=db)["content"] == body

    change_id = request_plan_change(_WS, _BRIEF, "scope moved", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "re-point task 1",
                        [(1, "scope moved")], db_path=db)
    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)
    monkeypatch.setattr("sys.stdin", io.StringIO(body + "v2\n"))
    assert _cli("plan", ["plan", "change", "apply", _BRIEF, str(change_id),
                         "--content-file", "-"]) == 0
    assert get_plan(_WS, _BRIEF, db_path=db)["content"] == body + "v2\n"


# ---------------------------------------------------------------------------
# 7. One "done": the text surfaces show the computed state, and verify flags
#    a stored AC status that contradicts it.
# ---------------------------------------------------------------------------

def _mixed_states(db: Path) -> dict:
    """AC-1 computes done while stored pending; AC-2 stays not done.

    T1 (covers AC-1) passes; T2 (covers AC-2) waits on T3; T3 passed, then
    its gate changed, so its verdict is stale and it reopened.
    """
    from gaia.evidence.store import insert_evidence
    from gaia.store.writer import link_task_criteria, link_task_dependencies, update_gate

    gate_1, _, gate_3 = _seed(db, tasks=3, acs=("AC-1", "AC-2"))
    link_task_criteria(_WS, _BRIEF, 1, ["AC-1"], db_path=db)
    link_task_criteria(_WS, _BRIEF, 2, ["AC-2"], db_path=db)
    link_task_dependencies(_WS, _BRIEF, 2, [3], db_path=db)
    _pass(db, 1, gate_1)
    _pass(db, 3, gate_3)
    update_gate(_WS, _BRIEF, 3, gate_3, evidence_shape="changed", db_path=db)
    insert_evidence(_WS, _brief_id(db), "AC-1", type="text", text="3 passed",
                    gate_id=gate_1, db_path=db)
    return {"gate_3": gate_3}


def test_brief_close_help_recommends_no_verb_outside_the_lane(db, capsys):
    with pytest.raises(SystemExit):
        _cli("brief", ["brief", "close", "--help"])
    out = capsys.readouterr().out
    assert "set-status" not in out, out
    assert "descoped" in out


# ---------------------------------------------------------------------------
# 8. One verb closes a finished plan and its brief: it syncs the stored AC
#    status to the computed one, refuses on inconsistencies, curator only.
# ---------------------------------------------------------------------------

def _finished(db: Path) -> None:
    """Last task verified: AC-1 computes done while stored pending, plan still active."""
    from gaia.evidence.store import insert_evidence
    from gaia.store.writer import link_task_criteria

    (gate_1,) = _seed(db)
    link_task_criteria(_WS, _BRIEF, 1, ["AC-1"], db_path=db)
    _pass(db, 1, gate_1)
    insert_evidence(_WS, _brief_id(db), "AC-1", type="text", text="passed",
                    gate_id=gate_1, db_path=db)
    # Real rows: the producer is bound to its plan task and the verifier to its
    # producer; neither carries a brief_id.
    con = sqlite3.connect(str(db))
    try:
        producer = con.execute(
            "INSERT INTO agent_contract_handoffs "
            "(agent_id, workspace, plan_task_id, agent_state, raw_handoff_json) "
            "VALUES ('a0123456789abcdef', ?, ?, 'COMPLETE', '{}')",
            (_WS, _task_id(db, 1))).lastrowid
        con.execute(
            "INSERT INTO agent_contract_handoffs "
            "(agent_id, workspace, parent_handoff_id, agent_state, raw_handoff_json) "
            "VALUES ('a0123456789abcde0', ?, ?, 'COMPLETE', '{}')", (_WS, producer))
        con.commit()
    finally:
        con.close()


def _statuses(db: Path) -> dict:
    con = sqlite3.connect(str(db))
    try:
        return {
            "brief": con.execute("SELECT status FROM briefs WHERE name = ?",
                                 (_BRIEF,)).fetchone()[0],
            "plan": con.execute(
                "SELECT p.status FROM plans p JOIN briefs b ON b.id = p.brief_id "
                "WHERE b.name = ?", (_BRIEF,)).fetchone()[0],
            "ac": con.execute(
                "SELECT a.status FROM acceptance_criteria a JOIN briefs b "
                "ON b.id = a.brief_id WHERE b.name = ? AND a.ac_id = 'AC-1'",
                (_BRIEF,)).fetchone()[0],
        }
    finally:
        con.close()


def test_the_orchestrator_may_close_a_brief(guard):
    allowed, reason = guard.check(f"{_GAIA} brief close my-brief", {})
    assert allowed is True, reason


def test_close_syncs_the_computed_ac_and_closes_the_plan_and_the_brief(db):
    _finished(db)
    assert _statuses(db) == {"brief": "open", "plan": "active", "ac": "pending"}

    assert _cli("brief", ["brief", "close", _BRIEF]) == 0

    assert _statuses(db) == {"brief": "closed", "plan": "closed", "ac": "done"}


def test_close_refuses_while_verify_finds_inconsistencies(db, capsys):
    _mixed_states(db)

    assert _cli("brief", ["brief", "close", _BRIEF]) != 0

    err = capsys.readouterr().err
    assert "AC-2" in err
    statuses = _statuses(db)
    assert statuses == {"brief": "open", "plan": "active", "ac": "pending"}, (
        "a refused close writes nothing, the AC sync included"
    )


@pytest.mark.table("command", [
    "brief set-status my-brief closed",
    "plan set-status my-brief closed",
])
def test_the_orchestrator_cannot_close_without_verify(guard, command):
    allowed, reason = guard.check(f"{_GAIA} {command}", {})
    assert allowed is False
    assert "gaia brief close my-brief" in reason


def test_a_subagent_cannot_close_a_brief(db, monkeypatch):
    _finished(db)
    monkeypatch.setenv("GAIA_DISPATCH_AGENT", "developer")

    assert _cli("brief", ["brief", "close", _BRIEF]) != 0

    assert _statuses(db) == {"brief": "open", "plan": "active", "ac": "pending"}


def test_brief_show_text_shows_computed_ac_and_task_states(db, capsys):
    ids = _mixed_states(db)

    assert _cli("brief", ["brief", "show", _BRIEF]) == 0
    out = capsys.readouterr().out
    lines = {line.split(":")[0].strip("- "): line for line in out.splitlines()
             if line.startswith("- ")}
    assert "Source of truth in frontmatter" not in out
    assert "(computed: done;" in lines["AC-1"], lines["AC-1"]
    assert "stored: pending, contradicts it" in lines["AC-1"], lines["AC-1"]
    assert "(computed: not done" in lines["AC-2"], lines["AC-2"]
    assert "stored" not in lines["AC-2"], "an agreeing stored status is not repeated"
    assert "(status:" not in out, "the stored status never stands in for done"
    assert lines["T1"] == "- T1: done"
    assert lines["T2"] == "- T2: blocked by T3"
    assert lines["T3"] == f"- T3: not done, stale verdict on gate {ids['gate_3']}"


def test_brief_verify_flags_a_stored_ac_status_contradicting_the_computed_one(db):
    from gaia.briefs.store import verify_brief
    from gaia.evidence.store import insert_evidence
    from gaia.store.writer import set_ac_status

    _mixed_states(db)
    insert_evidence(_WS, _brief_id(db), "AC-2", type="text", text="looks fine",
                    db_path=db)
    set_ac_status(_WS, _BRIEF, "AC-2", "done", db_path=db)

    flagged = [i["detail"] for i in verify_brief(_WS, _BRIEF, db_path=db)["inconsistencies"]
               if i["kind"] == "ac_status_contradicts_computed"]
    assert len(flagged) == 2, flagged
    ac_1 = next(d for d in flagged if "AC-1" in d)
    ac_2 = next(d for d in flagged if "AC-2" in d)
    assert "'pending'" in ac_1 and "computes as done" in ac_1
    assert "'done'" in ac_2 and "computes as not done" in ac_2
    assert not any("set-status" in d for d in flagged)
