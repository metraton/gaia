"""Group A (install and load): Gaia lives in the folder it was installed in, and nowhere else."""

from __future__ import annotations

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus
from tests.host_contract.mock_model import say

CLAUDE_CODE_LOADS = ("settings.json", "settings.local.json", "agents", "skills", "commands", "hooks")


@scenario("A3", "install.footprint_in_folder", "installing Gaia into a folder changes nothing in the user's own host "
          "config: every file under the host's user-level homes is byte-identical before and after the install, "
          "and the install writes no other host's wiring", controls=False)
def a3_footprint(host):
    before, after = host.footprint["before"], host.footprint["after"]
    changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
    expect(not changed, "the install wrote outside the folder", changed)
    if host.name != "claude_code":
        wiring = [name for name in CLAUDE_CODE_LOADS if (host.workspace / ".claude" / name).exists()]
        expect(not wiring, f"the {host.name} install wrote what Claude Code loads", wiring)


@scenario("A4", "load.outside_folder_bare", "a session opened in a folder beside the installed one gets nothing from "
          "Gaia -- no session row, no birth block -- while a session in the installed folder does")
def a4_outside_bare(host):
    outside = host.root / "outside"
    outside.mkdir()
    host.script.on("main", 1, say("HC_A4_OUTSIDE"))
    host.script.on("main", 2, say("HC_A4_INSIDE"))
    away = host.turn("HC_TURN=1 a session outside the folder", cwd=outside)
    inside = host.turn("HC_TURN=2 a session in the folder")
    answered_by_mock(host)
    opened = {r.turn: r.context() for r in reversed(host.script.of("main"))}
    stimulus(set(opened) >= {1, 2}, "a session never reached the mock", host.evidence())
    marker = f"host={host.birth_host}"
    rows = host.registry()
    expect(inside.session in rows, "the session in the installed folder did not register", sorted(rows),
           host.evidence())
    expect(away.session not in rows, "the session outside the folder registered with Gaia", rows[away.session]
           if away.session in rows else None)
    expect(marker not in opened[1], "the session outside the folder carries Gaia's birth block", host.evidence())
