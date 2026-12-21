"""Group A (install and load): Gaia lives in the folder it was installed in, and nowhere else."""

from __future__ import annotations

from tests.host_contract.contract import expect, scenario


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
