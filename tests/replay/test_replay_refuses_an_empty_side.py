"""A replay that compared nothing cannot pass: a side that classified no unit, or lost units to a worker failure, is a violation naming it."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools.validator_replay import replay  # noqa: E402

CAPS = {"history_newly_asking_max_count": 5, "history_newly_asking_max_fraction": 0.5,
        "pinned_changes_max_outside_declared": 0, "loosened_unreviewed_max": 0, "newly_blocked_unreasoned_max": 0, "new_errors_max": 0}
COMMANDS = ("ls", "cat a", "pwd")
LOST = {"verdict": "ERROR", "rule": "worker-lost"}


@pytest.fixture
def run_replay(tmp_path):
    table = tmp_path / "table.json"
    table.write_text(json.dumps({"header": {}, "rows": [{"id": "r-ls", "command": "ls", "expected": "FREE"}]}))
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [{"id": "c-pwd", "command": "pwd", "context": "none"}]}))
    db = tmp_path / "gaia.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE harness_events (id INTEGER PRIMARY KEY, workspace TEXT, ts TEXT NOT NULL, type TEXT NOT NULL,"
                " source TEXT, agent TEXT, result TEXT, severity TEXT, payload TEXT)")
    con.execute("CREATE TABLE approvals (id TEXT PRIMARY KEY, status TEXT, payload_json TEXT, created_at TEXT)")
    for command in COMMANDS:
        con.execute("INSERT INTO harness_events (ts, type, payload) VALUES ('2026-11-01T00:00:00Z', 'tool.called', ?)",
                    (json.dumps({"tool": "Bash", "command": command}),))
    con.commit()
    con.close()

    def run(old=None, new=None, **options):
        classifiers = None if old is None and new is None else (old, new)
        return replay.run(caps=CAPS, out=tmp_path / "out", db=db, table=table, cases=cases, classifiers=classifiers,
                          repo=tmp_path / "no-repository", **options)
    return run


def _classifies(units):
    return {key: {"verdict": "FREE", "rule": "free.read"} for key in units}


def _loses_all(units):
    return {key: dict(LOST) for key in units}


def _loses_the_first(units):
    found = _classifies(units)
    found[next(iter(units))] = dict(LOST)
    return found


def test_a_side_that_classified_nothing_fails_the_run_and_names_the_side(run_replay):
    old_empty = run_replay(_loses_all, _classifies)
    assert not old_empty["changes"]
    assert any(violation.startswith("old side") for violation in old_empty["violations"]), old_empty["violations"]
    new_empty = run_replay(_classifies, _loses_all)
    assert any(violation.startswith("new side") for violation in new_empty["violations"]), new_empty["violations"]
    both = run_replay(_loses_all, _loses_all)
    assert [v.split(" classified")[0] for v in both["violations"] if "classified no unit" in v] == ["old side", "new side"]


def test_a_side_that_lost_some_of_its_units_to_a_worker_fails_the_run_and_names_the_side(run_replay):
    result = run_replay(_loses_the_first, _classifies)
    assert any("old side" in violation and "worker-lost" in violation for violation in result["violations"]), result["violations"]


def test_sides_that_both_classify_keep_their_result(run_replay):
    result = run_replay(_classifies, _classifies)
    assert result["violations"] == [] and result["changes"] == []


def test_a_unit_timing_out_is_not_a_lost_worker(run_replay):
    def times_out_one(units):
        found = _classifies(units)
        found[next(iter(units))] = {"verdict": "ERROR", "rule": "timeout"}
        return found
    assert run_replay(times_out_one, _classifies)["violations"] == []


def test_with_no_explicit_base_the_run_refuses_to_start_and_names_the_variable(run_replay):
    with pytest.raises(ValueError, match="GAIA_REPLAY_OLD"):
        run_replay()
