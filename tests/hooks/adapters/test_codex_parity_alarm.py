"""Codex parity alarm: every Claude Code hook registration is answered by a Codex hook `gaia install --channel codex` wires, or excluded with a reason."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import AbstractSet, Iterable, List

ROOT = Path(__file__).resolve().parents[3]
for folder in (ROOT / "hooks", ROOT / "bin"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from adapters.codex_parity import CAPABILITIES, CODEX_EVENTS, EXCLUDED_ROWS, Capability, Registration  # noqa: E402
from cli._codex_install import HOOK_ENTRIES  # noqa: E402


def claude_code_registrations() -> frozenset:
    manifest = json.loads((ROOT / "build" / "gaia.manifest.json").read_text())
    return frozenset(
        (event, token)
        for event, entries in manifest["hooks"]["matchers"].items()
        for entry in entries
        for token in (entry.get("matcher") or "").split("|")
    )


def parity_failures(
    registrations: AbstractSet[Registration],
    capabilities: Iterable[Capability],
    wired_events: AbstractSet[str],
) -> List[str]:
    """Return one message per parity break, each naming the capability or registration at fault."""
    capabilities = tuple(capabilities)
    claimed = frozenset().union(*(capability.claude_code for capability in capabilities))
    failures = [
        f"Claude Code registers {event}[{token}] and Codex neither transports nor excludes it"
        for event, token in sorted(registrations - claimed)
    ]
    failures += [
        f"a capability claims {event}[{token}], which Claude Code does not register"
        for event, token in sorted(claimed - registrations)
    ]
    for capability in capabilities:
        if bool(capability.codex_event) == bool(capability.exclusion):
            failures.append(f"{capability.name}: needs exactly one of a Codex transport and an exclusion")
        event = capability.codex_event
        if event and event not in CODEX_EVENTS:
            failures.append(f"{capability.name}: {event!r} is not a Codex hook event")
        elif event and event not in wired_events:
            failures.append(f"{capability.name}: transport {event!r} is not wired by gaia install --channel codex")
    return failures


def test_codex_parity_alarm_answers_every_claude_code_registration():
    failures = parity_failures(claude_code_registrations(), CAPABILITIES, frozenset(HOOK_ENTRIES))

    assert not failures, "\n".join(failures)


def test_codex_exclusions_are_the_declared_rows():
    assert {c.row for c in CAPABILITIES if c.exclusion} == EXCLUDED_ROWS == {
        "B05", "T09", "D12", "D15", "D18", "K06", "A02"}


def test_codex_parity_alarm_names_an_unanswered_registration():
    registrations = claude_code_registrations() | {("PreToolUse", "FutureTool")}

    failures = parity_failures(registrations, CAPABILITIES, frozenset(HOOK_ENTRIES))

    assert failures == ["Claude Code registers PreToolUse[FutureTool] and Codex neither transports nor excludes it"]


def test_codex_parity_alarm_names_a_capability_with_no_answer():
    capabilities = CAPABILITIES + (
        Capability(name="synthetic", row="Z99", claude_code=frozenset({("PreToolUse", "Task")})),
    )

    failures = parity_failures(claude_code_registrations(), capabilities, frozenset(HOOK_ENTRIES))

    assert failures == ["synthetic: needs exactly one of a Codex transport and an exclusion"]


def test_codex_parity_alarm_refuses_a_transport_the_installer_does_not_wire():
    wired = frozenset(HOOK_ENTRIES) - {"PreCompact"}

    failures = parity_failures(claude_code_registrations(), CAPABILITIES, wired)

    assert failures == ["child compaction kernel: transport 'PreCompact' is not wired by gaia install --channel codex"]
