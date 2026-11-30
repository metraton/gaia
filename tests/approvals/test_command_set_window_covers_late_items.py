"""A signed set's window covers the items that start late because an earlier item of the set ran long."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from gaia.approvals.command_set import request_fingerprint, validate_request_set
from gaia.approvals.store import insert_requested
from gaia.store import writer

COMMANDS = ["git push origin main", "docker push registry/app:1", "gh release create v1"]
SESSION = "ses-long-run"


def _stamp(minutes_from_now: float) -> str:
    moment = datetime.now(timezone.utc) + timedelta(minutes=minutes_from_now)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def approved_set(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    db = tmp_path / "gaia.db"
    con = sqlite3.connect(db)
    con.executescript(writer._SCHEMA_PATH.read_text())
    con.commit()
    con.close()
    insert_requested({"scope": "COMMAND_SET", "commands": COMMANDS}, session_id=SESSION, approval_id="P-long")
    assert writer.insert_plan_command_set(
        "P-long", validate_request_set(COMMANDS), request_fingerprint=request_fingerprint(COMMANDS),
        session_id=SESSION, db_path=db,
    )["status"] == "applied"
    return db


def _set(db, **columns):
    con = sqlite3.connect(db)
    try:
        assignments = ", ".join(f"{name}=?" for name in columns)
        con.execute(f"UPDATE approval_grants SET {assignments} WHERE approval_id='P-long'", tuple(columns.values()))
        con.commit()
    finally:
        con.close()


def _grant(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return dict(con.execute("SELECT * FROM approval_grants WHERE approval_id='P-long'").fetchone())
    finally:
        con.close()


def _run(db, index, call):
    assert writer.reserve_plan_command(COMMANDS[index], session_id=SESSION, tool_use_id=call, db_path=db)
    return call


def test_an_item_that_outlives_the_window_leaves_the_next_item_signed(approved_set):
    _run(approved_set, 0, "call-0")
    assert writer.settle_plan_command("P-long", session_id=SESSION, tool_use_id="call-0", success=True,
                                      db_path=approved_set)
    long_call = _run(approved_set, 1, "call-1")
    _set(approved_set, reservation_at=_stamp(-35), expires_at=_stamp(-5))

    writer.cleanup_expired_db_grants(db_path=approved_set)
    assert _grant(approved_set)["status"] == "PENDING"
    assert writer.settle_plan_command("P-long", session_id=SESSION, tool_use_id=long_call, success=True,
                                      db_path=approved_set)

    assert _grant(approved_set)["expires_at"] > _stamp(0)
    assert writer.reserve_plan_command(COMMANDS[2], session_id=SESSION, tool_use_id="call-2",
                                       db_path=approved_set) == {"approval_id": "P-long", "index": 2}


def test_an_idle_set_still_lapses_at_its_window(approved_set):
    _run(approved_set, 0, "call-0")
    writer.settle_plan_command("P-long", session_id=SESSION, tool_use_id="call-0", success=True,
                               db_path=approved_set)
    _set(approved_set, expires_at=_stamp(-1))

    writer.cleanup_expired_db_grants(db_path=approved_set)
    assert _grant(approved_set)["status"] == "EXPIRED"
    assert writer.reserve_plan_command(COMMANDS[1], session_id=SESSION, tool_use_id="call-1",
                                       db_path=approved_set) is None
