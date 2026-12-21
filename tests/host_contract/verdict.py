"""Judge a host contract run from its results files: every declared cell ran and ended as declared.

    python -m tests.host_contract.verdict out/results*.json

A ``run`` cell must pass; a ``pending`` cell must end xfailed (it failed on its guarantee, as its defect says). A
declared cell with no result is a failure, so a run that skipped or deselected part of the matrix cannot read as
green. ``later`` cells are counted per owner, so a list that only grows stays visible. Exit 0 only when all hold.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import tests.host_contract.scenarios  # noqa: F401  (registers the scenarios)
from tests.host_contract import matrix
from tests.host_contract.contract import SCENARIOS

EXPECTED = {"run": "passed", "pending": "xfailed"}


def declared(hosts: list, legs: list, tier: int) -> dict:
    """The cells a run over *hosts*, *legs* and *tier* must hold, keyed as the results file keys them."""
    cells = {}
    for scenario in SCENARIOS.values():
        if scenario.tier > tier:
            continue
        for host in hosts:
            cell = matrix.cell(scenario.id, host)
            if cell.kind not in EXPECTED:
                continue
            for leg in legs:
                if leg != "installed" and (not scenario.controls or cell.kind == "pending" or leg not in cell.controls):
                    continue
                cells[f"{scenario.id}|{host}|{leg}"] = cell.kind
    return cells


def judge(files: list[Path]) -> tuple[bool, list[str]]:
    results, runs = {}, []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.append(data)
        results.update(data.get("cells", {}))
    if not runs:
        return False, ["no results file"]
    hosts = sorted({h for run in runs for h in run["hosts"]})
    legs = sorted({leg for run in runs for leg in run["legs"]})
    tier = max(run["tier"] for run in runs)
    want = declared(hosts, legs, tier)
    lines, ok = [], True
    for key, kind in sorted(want.items()):
        got = results.get(key, {}).get("outcome", "not-run")
        if got != EXPECTED[kind]:
            ok = False
            lines.append(f"FAIL {key}: {kind} cell ended {got}")
    later = Counter(matrix.cell(s, h).owner for s in SCENARIOS for h in hosts if matrix.cell(s, h).kind == "later")
    lines.append(f"{len(want)} declared cells over {hosts} {legs} tier {tier}; {len(results)} results")
    lines += [f"later {count} cells: {owner}" for owner, count in sorted(later.items())]
    return ok, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.host_contract.verdict")
    parser.add_argument("results", nargs="+", type=Path)
    args = parser.parse_args(argv)
    ok, lines = judge(args.results)
    print("\n".join(lines))
    print("verdict: PASS" if ok else "verdict: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
