"""The parity ledger computed from passes (X9): each capability a host's parity table counts as carried names the
scenario that proves it, and the capability holds on that host only when that scenario's cell ended as declared."""

from __future__ import annotations

import sys

from tests.host_contract import matrix
from tests.host_contract.contract import SCENARIOS
from tests.host_contract.hosts.base import REPO

if str(REPO / "hooks") not in sys.path:
    sys.path.insert(0, str(REPO / "hooks"))

from adapters import codex_parity, opencode_parity  # noqa: E402

PROVES = {
    "tool policy": "C1",
    "web tool policy": "D13",
    "file read policy": "C5a",
    "dispatch kernel": "E1",
    "child resume": "E7",
    "signature question": "F3",
    "post-tool audit": "C2",
    "MCP signature close": "F7a",
    "memory skill load": "B8",
    "child compaction kernel": "G2",
    "dispatch row close": "E5",
    "contract summary after dispatch": "E5",
    "SubagentStop gate and relay": "E6",
    "session birth block": "B1",
    "startup maintenance": "A1",
    "start maintenance and the session row": "A1",
    "session end and turn-end heartbeat": "B6",
    "session end": "B6",
    "turn-end heartbeat": "B5",
    "per-message heartbeat and notifications": "B4",
    "per-prompt lines": "B12",
    "primary compaction refresh": "G1",
    "skills at birth": "B9",
}


def carried() -> dict[str, list[str]]:
    """Per host, the capabilities its parity table counts as carried by a host hook."""
    return {
        "opencode": [c.name for c in opencode_parity.CAPABILITIES if c.opencode_hook],
        "codex": [c.name for c in codex_parity.CAPABILITIES if c.codex_event],
    }


def judge(results: dict, hosts: list[str]) -> tuple[bool, list[str]]:
    """Fail a carried capability whose scenario is missing, or whose installed cell did not end as declared."""
    expected = {"run": "passed", "pending": "xfailed"}
    ok, lines = True, []
    for host, names in carried().items():
        if host not in hosts:
            continue
        for name in names:
            scenario = PROVES.get(name)
            if scenario is None:
                ok = False
                lines.append(f"LEDGER FAIL {host}: '{name}' names no scenario")
                continue
            cell = matrix.cell(scenario, host)
            if cell.kind not in expected:
                lines.append(f"ledger {host}: '{name}' -> {scenario} {cell.kind} {cell.owner}")
                continue
            if scenario not in SCENARIOS:
                lines.append(f"ledger OWED {host}: '{name}' -> {scenario}, not built yet (task 1433, gate 2455)")
                continue
            got = results.get(f"{scenario}|{host}|installed", {}).get("outcome", "not-run")
            if got != expected[cell.kind]:
                ok = False
                lines.append(f"LEDGER FAIL {host}: '{name}' -> {scenario} ended {got}")
            elif cell.kind == "pending":
                lines.append(f"ledger {host}: '{name}' -> {scenario} not holding: {cell.reason}")
    return ok, lines
