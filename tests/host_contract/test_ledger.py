"""The parity ledger and the verdict judge their inputs: no host binary is started here."""

from __future__ import annotations

import json

import pytest

import tests.host_contract.scenarios  # noqa: F401  (registers the scenarios)
from tests.host_contract import ledger, matrix, verdict
from tests.host_contract.contract import SCENARIOS


def test_every_carried_capability_names_a_scenario_id():
    missing = [(host, name) for host, names in ledger.carried().items() for name in names
               if name not in ledger.PROVES]
    assert not missing, missing


def test_a_named_scenario_is_registered_or_reported_owed(tmp_path):
    named = {ledger.PROVES[n] for n in ledger.carried()["opencode"] if ledger.PROVES[n] not in SCENARIOS}
    owed = sorted(s for s in named if matrix.cell(s, "opencode").kind in ("run", "pending"))
    owned = sorted(named - set(owed))
    ok, lines = verdict.judge([_results(tmp_path, _all_declared("passed"))])
    assert ok, lines
    assert all(any(f"-> {s}, not built yet" in line for line in lines) for s in owed), (owed, lines)
    assert all(any(f"-> {s} " in line and matrix.cell(s, "opencode").owner in line for line in lines)
               for s in owned), (owned, lines)


def _results(tmp_path, cells: dict):
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"hosts": ["opencode"], "legs": ["installed"], "tier": 2, "cells": cells}))
    return path


def _all_declared(outcome_for_run: str) -> dict:
    cells = {}
    for key, kind in verdict.declared(["opencode"], ["installed"], 2).items():
        cells[key] = {"outcome": outcome_for_run if kind == "run" else "xfailed"}
    return cells


def test_the_verdict_passes_when_every_cell_ended_as_declared(tmp_path):
    ok, lines = verdict.judge([_results(tmp_path, _all_declared("passed"))])
    assert ok, lines


@pytest.mark.parametrize(("run", "passes"), [
    ({"keyword": "", "collected": ["C1|opencode|installed"]}, False),
    ({"keyword": "C1-", "collected": ["C1|opencode|installed"]}, True),
    ({"keyword": "C", "collected": ["C1|opencode|installed", "C2|opencode|installed"]}, False),
    ({"keyword": "none", "collected": []}, False),
], ids=["whole-run", "its-selection-ran", "a-selected-cell-did-not", "nothing-selected"])
def test_only_a_filtered_run_is_judged_on_the_cells_it_selected(tmp_path, run, passes):
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"hosts": ["opencode"], "legs": ["installed"], "tier": 2, **run,
                                "cells": {"C1|opencode|installed": {"outcome": "passed"}}}))

    ok, lines = verdict.judge([path])

    assert ok is passes, lines
    assert any(line.startswith("PARTIAL RUN") for line in lines) is bool(run["keyword"]), lines


def test_a_capability_whose_scenario_failed_fails_the_ledger(tmp_path):
    cells = _all_declared("passed")
    scenario = ledger.PROVES["tool policy"]
    assert matrix.cell(scenario, "opencode").kind == "run"
    cells[f"{scenario}|opencode|installed"] = {"outcome": "failed"}
    ok, lines = verdict.judge([_results(tmp_path, cells)])
    assert not ok
    assert any(line.startswith("LEDGER FAIL opencode: 'tool policy'") for line in lines), lines
