"""What lets a brief, a plan change and a gate's evidence reach an honest close."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT, _REPO_ROOT / "bin", _REPO_ROOT / "hooks"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
if str(_REPO_ROOT / "tests") not in sys.path:
    sys.path.append(str(_REPO_ROOT / "tests"))

from test_brief_plan_managed import (  # noqa: E402
    _BRIEF,
    _WS,
    _brief_id,
    _cli,
    _gate,
    _pass,
    _seed,
    db,  # noqa: F401  (fixture)
)
from test_brief_plan_managed_phase_b import (  # noqa: E402
    _GAIA,
    _finished,
    _statuses,
    guard,  # noqa: F401  (fixture)
)


def _decisions(db: Path) -> list[str]:
    con = sqlite3.connect(str(db))
    try:
        return [r[0] for r in con.execute(
            "SELECT d.decision FROM brief_decisions d JOIN briefs b ON b.id = d.brief_id "
            "WHERE b.name = ? ORDER BY d.id", (_BRIEF,))]
    finally:
        con.close()


def test_a_skipped_task_gives_up_its_coverage_so_the_brief_closes(db):
    from gaia.store.writer import (
        add_gate_to_task, add_task_to_plan, link_task_criteria, set_task_status,
    )

    _finished(db)
    add_task_to_plan(_WS, _BRIEF, 2, "moved to another brief", db_path=db)
    add_gate_to_task(_WS, _BRIEF, 2, "command", evidence_shape="pytest -q", db_path=db)
    link_task_criteria(_WS, _BRIEF, 2, ["AC-1"], db_path=db)
    set_task_status(_WS, _BRIEF, 2, "skipped", db_path=db)

    assert _cli("brief", ["brief", "close", _BRIEF]) == 0

    assert _statuses(db) == {"brief": "closed", "plan": "closed", "ac": "done"}


def test_an_ac_covered_only_by_skipped_tasks_does_not_compute_done(db):
    from gaia.briefs.store import derive_brief_state
    from gaia.evidence.store import insert_evidence
    from gaia.store.writer import link_task_criteria, set_task_status

    _seed(db)
    link_task_criteria(_WS, _BRIEF, 1, ["AC-1"], db_path=db)
    insert_evidence(_WS, _brief_id(db), "AC-1", type="text", text="ok", db_path=db)
    set_task_status(_WS, _BRIEF, 1, "skipped", db_path=db)

    (ac,) = derive_brief_state(_WS, _BRIEF, db_path=db)["acceptance_criteria"]
    assert (ac["done"], ac["covered_by"], ac["skipped_cover"]) == (False, [], [1])


def test_an_open_change_is_withdrawn_into_a_decision_and_frees_the_plan(db):
    from gaia.store.writer import (
        apply_plan_change, approve_plan_change, list_plan_changes,
        propose_plan_change, request_plan_change, withdraw_plan_change,
    )

    (gate_1,) = _seed(db)
    _pass(db, 1, gate_1)
    change_id = request_plan_change(_WS, _BRIEF, "add task 13", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, change_id, "add task 13 after task 1",
                        [(1, "feeds task 13")], db_path=db)
    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)

    assert _cli("plan", ["plan", "change", "withdraw", _BRIEF, str(change_id),
                         "--reason", "the user discarded task 13"]) == 0

    (change,) = list_plan_changes(_WS, _BRIEF, db_path=db)
    assert (change["status"], change["withdrawn_reason"], change["proposal"]) == (
        "withdrawn", "the user discarded task 13", "add task 13 after task 1")
    assert change["tasks"] == [{"order_num": 1, "reason": "feeds task 13", "gates": []}]
    assert _decisions(db) == [
        f"Plan change #{change_id} withdrawn while approved: the user discarded task 13"]
    assert _gate(db, gate_1)["stale_at"] is None, "a withdrawn change stales nothing"
    with pytest.raises(ValueError, match="'withdrawn'; this step needs it 'approved'"):
        apply_plan_change(_WS, _BRIEF, change_id, db_path=db)

    next_id = request_plan_change(_WS, _BRIEF, "something else", db_path=db)["change_id"]
    propose_plan_change(_WS, _BRIEF, next_id, "x", [], db_path=db)
    approve_plan_change(_WS, _BRIEF, next_id, db_path=db)
    apply_plan_change(_WS, _BRIEF, next_id, db_path=db)
    with pytest.raises(ValueError, match="only an open change"):
        withdraw_plan_change(_WS, _BRIEF, next_id, "too late", db_path=db)
    with pytest.raises(ValueError, match="reason"):
        withdraw_plan_change(_WS, _BRIEF, next_id, " ", db_path=db)


def test_apply_stales_only_the_gates_the_proposal_names(db, capsys):
    from gaia.store.writer import (
        add_gate_to_task, approve_plan_change, list_plan_changes, request_plan_change,
    )

    gate_a, gate_x = _seed(db, tasks=2)
    gate_b = add_gate_to_task(_WS, _BRIEF, 1, "command", evidence_shape="ruff check",
                              db_path=db)["gate_id"]
    for order, gate in ((1, gate_a), (1, gate_b), (2, gate_x)):
        _pass(db, order, gate)
    change_id = request_plan_change(_WS, _BRIEF, "criterion 1 moved", db_path=db)["change_id"]

    assert _cli("plan", ["plan", "change", "propose", _BRIEF, str(change_id),
                         "--summary", "rewrite gate a", "--affects", f"1/{gate_x}:wrong task"]) != 0
    assert _cli("plan", ["plan", "change", "propose", _BRIEF, str(change_id),
                         "--summary", "rewrite gate a",
                         "--affects", f"1/{gate_a}:criterion 1 rewritten",
                         "--affects", "2:its input moved"]) == 0
    approve_plan_change(_WS, _BRIEF, change_id, db_path=db)
    capsys.readouterr()
    assert _cli("plan", ["plan", "change", "apply", _BRIEF, str(change_id)]) == 0

    out = capsys.readouterr().out
    assert f"task 1: gate {gate_a} stale" in out and f"task 2: gate {gate_x} stale" in out
    assert _gate(db, gate_a)["stale_at"] is not None
    assert _gate(db, gate_b)["stale_at"] is None, "a gate the proposal did not name keeps its verdict"
    assert _gate(db, gate_x)["stale_at"] is not None, "a task named without gates stales them all"
    (change,) = list_plan_changes(_WS, _BRIEF, db_path=db)
    assert change["tasks"] == [
        {"order_num": 1, "reason": "criterion 1 rewritten", "gates": [gate_a]},
        {"order_num": 2, "reason": "its input moved", "gates": []},
    ]


def test_the_v76_migration_keeps_open_changes_open():
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE task_gates (id INTEGER PRIMARY KEY);"
        "CREATE TABLE plan_changes (id INTEGER PRIMARY KEY, plan_id INTEGER, status TEXT);"
        "INSERT INTO plan_changes VALUES (1, 1, 'proposed');"
    )
    con.executescript((_REPO_ROOT / "scripts" / "migrations" / "v75_to_v76.sql").read_text())

    assert con.execute("SELECT status, withdrawn_at FROM plan_changes").fetchone() == ("proposed", None)
    assert con.execute("SELECT COUNT(*) FROM plan_change_gates").fetchone() == (0,)


def test_evidence_refuses_an_ac_the_brief_does_not_have(db):
    from gaia.evidence.store import insert_evidence

    _seed(db)
    with pytest.raises(ValueError, match="'AC-9' is not an AC of this brief; its ACs are: AC-1"):
        insert_evidence(_WS, _brief_id(db), "AC-9", type="text", text="x", db_path=db)


def test_evidence_takes_its_ac_from_the_gate_and_refuses_an_ambiguous_or_foreign_one(db, capsys):
    from gaia.evidence.store import insert_evidence
    from gaia.store.writer import link_task_criteria

    gate_1, gate_2 = _seed(db, tasks=2, acs=("AC-1", "AC-2", "AC-3"))
    link_task_criteria(_WS, _BRIEF, 1, ["AC-2"], db_path=db)
    link_task_criteria(_WS, _BRIEF, 2, ["AC-1", "AC-3"], db_path=db)

    capsys.readouterr()
    assert _cli("evidence", ["evidence", "add", "--brief", _BRIEF, "--gate", str(gate_1),
                             "--type", "text", "--text", "CI green"]) == 0
    assert "ac=AC-2" in capsys.readouterr().out

    with pytest.raises(ValueError, match="covers AC-1, AC-3; name one with --ac"):
        insert_evidence(_WS, _brief_id(db), None, type="text", text="x", gate_id=gate_2,
                        db_path=db)
    with pytest.raises(ValueError, match="covers AC-2, not 'AC-1'"):
        insert_evidence(_WS, _brief_id(db), "AC-1", type="text", text="x", gate_id=gate_1,
                        db_path=db)
    assert _cli("evidence", ["evidence", "add", "--brief", _BRIEF, "--type", "text",
                             "--text", "x"]) == 1
    assert "name the AC (--ac) or the gate" in capsys.readouterr().err


def test_gate_list_text_shows_each_gates_evidence_shape(db, capsys):
    _seed(db)
    capsys.readouterr()
    assert _cli("task", ["task", "gate", "list", _BRIEF, "1"]) == 0
    assert "evidence_shape: pytest -q" in capsys.readouterr().out


def test_brief_new_on_a_specialist_lane_is_a_clean_error(db, monkeypatch, capsys):
    monkeypatch.setenv("GAIA_DISPATCH_AGENT", "developer")
    assert _cli("brief", ["brief", "new", "--headless", "--title", "from a specialist"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("Error: forbidden:") and "Traceback" not in err


@pytest.mark.table("command", [
    "plan change withdraw my-brief 4 --reason=dropped",
    "brief retire my-brief --descope-open --reason=overtaken",
])
def test_the_orchestrator_may_withdraw_a_change_and_retire_with_descope(guard, command):
    allowed, reason = guard.check(f"{_GAIA} {command}", {})
    assert allowed is True, reason


@pytest.mark.table("command", [
    "plan change withdraw my-brief 4",
    "plan change withdraw my-brief --reason=x",
    "brief retire my-brief --descope-open",
])
def test_withdraw_and_retire_still_need_their_shape(guard, command):
    allowed, _reason = guard.check(f"{_GAIA} {command}", {})
    assert allowed is False
