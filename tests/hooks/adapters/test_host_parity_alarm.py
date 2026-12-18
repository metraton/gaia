"""Parity alarm: every Gaia capability a Claude Code hook carries is transported by an OpenCode 2 hook the plugin registers, excluded with a reason, or pending on a named task.

``GAIA_HOST_PARITY_STRICT=1`` ignores ``PENDING_GAPS``, so the alarm reports
every open gap instead of only the unassigned ones.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import AbstractSet, Iterable, List, Mapping

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "hooks"))

from adapters.opencode_parity import CAPABILITIES, OPENCODE_HOOKS, PENDING_GAPS, Capability, Registration


def claude_code_registrations() -> frozenset:
    manifest = json.loads((ROOT / "build" / "gaia.manifest.json").read_text())
    return frozenset(
        (event, token)
        for event, entries in manifest["hooks"]["matchers"].items()
        for entry in entries
        for token in (entry.get("matcher") or "").split("|")
    )


def plugin_hooks() -> frozenset:
    """The hooks opencode/index.ts registers, as ``<namespace>.<name>`` for ``ctx.<namespace>.hook("<name>")``."""
    source = (ROOT / "opencode" / "index.ts").read_text()
    return frozenset(
        f"{namespace}.{name}"
        for namespace, name in re.findall(r'ctx\.(\w+)\.hook\(\s*"([\w.]+)"', source)
    )


def parity_failures(
    registrations: AbstractSet[Registration],
    capabilities: Iterable[Capability],
    registered_hooks: AbstractSet[str],
    pending: Mapping[str, str],
) -> List[str]:
    """Return one message per parity break, each naming the capability or registration at fault."""
    capabilities = tuple(capabilities)
    claimed = frozenset().union(*(capability.claude_code for capability in capabilities))
    failures = [
        f"Claude Code registers {event}[{token}] and no capability claims it"
        for event, token in sorted(registrations - claimed)
    ]
    failures += [
        f"a capability claims {event}[{token}], which Claude Code does not register"
        for event, token in sorted(claimed - registrations)
    ]
    failures += [
        f"opencode/index.ts registers {hook!r}, which is not an OpenCode 2 hook"
        for hook in sorted(registered_hooks - OPENCODE_HOOKS)
    ]
    for capability in capabilities:
        if capability.opencode_hook and capability.exclusion:
            failures.append(f"{capability.name}: declares both a transport and an exclusion")
        for hook in (capability.opencode_hook, capability.planned_hook):
            if hook and hook not in OPENCODE_HOOKS:
                failures.append(f"{capability.name}: {hook!r} is not an OpenCode 2 hook")
        if capability.opencode_hook and capability.opencode_hook not in registered_hooks:
            failures.append(
                f"{capability.name}: transport {capability.opencode_hook!r} is not registered by opencode/index.ts"
            )
        if capability.is_gap and capability.name not in pending:
            carriers = ", ".join(f"{event}[{token}]" for event, token in sorted(capability.claude_code))
            failures.append(
                f"{capability.name}: OpenCode neither transports it nor declares a reasoned exclusion ({carriers})"
            )
        if not capability.is_gap and capability.name in pending:
            failures.append(f"{capability.name}: no longer a gap, remove it from the pending register")
    known = {capability.name for capability in capabilities}
    failures += [
        f"pending register names {name!r}, which is not a declared capability"
        for name in sorted(set(pending) - known)
    ]
    return failures


def test_host_parity_alarm_holds_every_open_gap_on_a_named_task():
    pending = {} if os.environ.get("GAIA_HOST_PARITY_STRICT") == "1" else PENDING_GAPS

    failures = parity_failures(claude_code_registrations(), CAPABILITIES, plugin_hooks(), pending)

    assert not failures, "\n".join(failures)


def test_host_parity_alarm_reads_the_hooks_the_v2_plugin_registers():
    assert plugin_hooks() == {
        "session.prompt", "session.compaction", "session.experimental.idle", "tool.execute.after",
    }


def test_host_parity_alarm_names_a_capability_with_no_transport_or_exclusion():
    registrations = claude_code_registrations() | {("FutureEvent", "")}
    capabilities = CAPABILITIES + (
        Capability(name="synthetic capability", claude_code=frozenset({("FutureEvent", "")})),
    )

    failures = parity_failures(registrations, capabilities, plugin_hooks(), PENDING_GAPS)

    assert failures == [
        "synthetic capability: OpenCode neither transports it nor declares a reasoned exclusion (FutureEvent[])"
    ]


def test_host_parity_alarm_names_a_claude_code_registration_no_capability_claims():
    registrations = claude_code_registrations() | {("PreToolUse", "FutureTool")}

    failures = parity_failures(registrations, CAPABILITIES, plugin_hooks(), PENDING_GAPS)

    assert failures == ["Claude Code registers PreToolUse[FutureTool] and no capability claims it"]


def test_host_parity_alarm_refuses_a_transport_the_plugin_does_not_register():
    capabilities = tuple(
        Capability(name=c.name, claude_code=c.claude_code, opencode_hook="tool.execute.before")
        if c.name == "tool policy" else c
        for c in CAPABILITIES
    )
    pending = {name: task for name, task in PENDING_GAPS.items() if name != "tool policy"}

    failures = parity_failures(claude_code_registrations(), capabilities, plugin_hooks(), pending)

    assert failures == [
        "tool policy: transport 'tool.execute.before' is not registered by opencode/index.ts"
    ]


def test_host_parity_alarm_refuses_a_v1_event_name():
    capabilities = tuple(
        Capability(name=c.name, claude_code=c.claude_code, planned_hook="chat.message")
        if c.name == "dispatch kernel" else c
        for c in CAPABILITIES
    )

    failures = parity_failures(claude_code_registrations(), capabilities, plugin_hooks(), PENDING_GAPS)

    assert failures == ["dispatch kernel: 'chat.message' is not an OpenCode 2 hook"]


def test_host_parity_alarm_refuses_a_pending_entry_for_a_transported_capability():
    pending = {**PENDING_GAPS, "startup maintenance": "task 0"}

    failures = parity_failures(claude_code_registrations(), CAPABILITIES, plugin_hooks(), pending)

    assert failures == ["startup maintenance: no longer a gap, remove it from the pending register"]
