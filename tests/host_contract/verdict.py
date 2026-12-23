"""Judge a run's results files: every declared cell ran and ended as declared; ``later`` cells counted per owner."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import tests.host_contract.scenarios  # noqa: F401  (registers the scenarios)
from tests.host_contract import ledger, matrix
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
    filtered = [run["keyword"] for run in runs if run.get("keyword")]
    if filtered:
        chosen = {key for run in runs for key in run["collected"]}
        lines.append(f"PARTIAL RUN, -k {filtered}: {len(chosen)} of {len(want)} declared cells judged, no ledger")
        want = {key: kind for key, kind in want.items() if key in chosen}
        ok = bool(want)
    for key, kind in sorted(want.items()):
        got = results.get(key, {}).get("outcome", "not-run")
        if got != EXPECTED[kind]:
            ok = False
            lines.append(f"FAIL {key}: {kind} cell ended {got}")
    lines += [f"cells {host}: {' '.join(dict.fromkeys(k.split('|')[0] for k in want if f'|{host}|' in k))}"
              for host in hosts]
    later = Counter(matrix.cell(s, h).owner for s in SCENARIOS for h in hosts if matrix.cell(s, h).kind == "later")
    lines.append(f"{len(want)} declared cells over {hosts} {legs} tier {tier}; {len(results)} results")
    lines += [f"later {count} cells: {owner}" for owner, count in sorted(later.items())]
    if "installed" in legs and not filtered:
        held, ledger_lines = ledger.judge(results, hosts)
        ok = ok and held
        lines += ledger_lines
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
