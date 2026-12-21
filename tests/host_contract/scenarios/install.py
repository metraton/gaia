"""Group A (install and load): Gaia lives in the folder it was installed in, and nowhere else."""

from __future__ import annotations

import json
import sys

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus
from tests.host_contract.mock_model import dynamic, say, shell
from tests.host_contract.scenarios.common import in_child, lines, shown

INTEGRITY = "## Install integrity"


@scenario("A2", "load.every_call_judged", "every tool call a specialist executes passes Gaia's pre-tool judgment: "
          "the hook trace holds one judged line per executed shell call")
def a2_every_call_judged(host):
    commands = [f"echo hc_a2_{n}" for n in range(3)]
    in_child(host, *(shell(c) for c in commands))
    answered_by_mock(host, "child1")
    seen = shown(host, "child1")
    ran = [c for c in commands if c.split()[1] in seen]
    stimulus(len(ran) == len(commands), "the specialist's shell calls did not all run", ran, host.evidence())
    judged = lines(host, "pre_tool_use", tool=host.shell_tool)
    expect(len(judged) >= len(ran), f"{len(ran)} executed shell calls left {len(judged)} judged lines",
           host.trace()[-20:])


@scenario("A3", "install.footprint_in_folder", "installing Gaia into a folder changes nothing in the user's own host "
          "config: every file under the host's user-level homes is byte-identical before and after the install, "
          "and an install for another host leaves no Claude Code folder behind", controls=False)
def a3_footprint(host):
    before, after = host.footprint["before"], host.footprint["after"]
    changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
    expect(not changed, "the install wrote outside the folder", changed)
    if host.name != "claude_code":
        claude = host.workspace / ".claude"
        left = sorted(p.relative_to(host.workspace).as_posix() for p in [claude, *claude.rglob("*")] if p.exists())
        expect(not left, f"the {host.name} install wrote into .claude", left)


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


@scenario("A6", "install.uninstall_unloads", "after `gaia uninstall` takes the host's channel out of the folder, a "
          "new session there gets nothing from Gaia: no session row, no birth block", controls=False)
def a6_uninstall(host):
    live = {1: {}, 2: {}}

    def while_live(turn: int, text: str):
        def step(seen: str):
            live[turn].update(host.registry())
            return say(text)
        return dynamic(step)

    host.script.on("main", 1, while_live(1, "HC_A6_BEFORE"))
    host.script.on("main", 2, while_live(2, "HC_A6_AFTER"))
    before = host.turn("HC_TURN=1 a session with Gaia installed")
    stimulus(before.session in live[1], "the installed session did not register while it ran", host.evidence())
    gone = host.run([sys.executable, str(host.package / "bin" / "gaia"), "uninstall", "--channel", host.channel,
                     "--workspace", str(host.workspace), "--no-backup"])
    after = host.turn("HC_TURN=2 a new session after the uninstall", cwd=host.workspace)
    answered_by_mock(host)
    opened = {r.turn: r.context() for r in reversed(host.script.of("main"))}
    stimulus(2 in opened, "the session after the uninstall never reached the mock", host.evidence())
    expect(after.session not in live[2], "the session after the uninstall registered with Gaia",
           gone["stdout"][-1500:])
    expect(f"host={host.birth_host}" not in opened[2], "the session after the uninstall carries Gaia's birth block",
           gone["stdout"][-1500:])
    expect(gone["exit"] == 0, "gaia uninstall failed", gone["stdout"][-1500:], gone["stderr"][-1500:])


@scenario("A7", "install.integrity_notice", "a session born after a file Gaia's install recorded has changed names "
          "that file in an Install integrity notice")
def a7_integrity(host):
    recorded = [host.workspace / d / "gaia-manifest.json" for d in (".claude", ".codex")]
    manifest = next((m for m in recorded if m.is_file()), recorded[0])
    entries = json.loads(manifest.read_text(encoding="utf-8")).get("entries", []) if manifest.is_file() else []
    files = [e["path"] for e in entries if "json_ops" not in e and (host.workspace / e["path"]).is_file()
             and e.get("written", {}).get("type") in ("file", "symlink")]
    if files:
        changed = host.workspace / files[0]
        body = changed.read_bytes()
        changed.unlink()
        changed.write_bytes(body + b"\n")
    host.script.on("main", 1, say("HC_A7_DONE"))
    host.turn("HC_TURN=1 a session after the change")
    answered_by_mock(host)
    birth = host.script.of("main")[0].context()
    expect(files, "the install recorded no plain file to change", manifest.is_file(),
           [(e.get("path"), e.get("written", {}).get("type"), "json_ops" in e) for e in entries])
    expect(INTEGRITY in birth and files[0] in birth, "the birth block names no changed install file", files[:1],
           birth[:3000])
