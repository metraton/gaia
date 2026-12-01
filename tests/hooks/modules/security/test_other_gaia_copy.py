"""A Gaia CLI run by the path of another install is refused outright, naming this session's CLI; nothing is minted for it."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for entry in (str(_REPO_ROOT), str(_REPO_ROOT / "hooks")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from modules.security import mutative_verbs, tiers  # noqa: E402

AGENT = "a59642996486723b3"
CONTRACT = f"{AGENT}.3d485ee1bddc"
HARNESS = "abb8688fb406175e2"
SESSION = "fcd612ec-f757-4a32-8f71-bf01428f22b7"
CURRENT_CLI = str(mutative_verbs._HOOK_ROOT / "bin" / "gaia")


def _gaia_copy(root: Path) -> Path:
    (root / "bin").mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "bin": {"gaia": "bin/gaia"}}))
    cli = root / "bin" / "gaia"
    cli.write_text((_REPO_ROOT / "bin" / "gaia").read_text())
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    return root


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = Path(os.path.realpath(tmp_path))
    monkeypatch.setenv("GAIA_DATA_DIR", str(root / "data"))
    monkeypatch.setenv("GAIA_DB", str(root / "data" / "gaia.db"))
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    from gaia.paths import ensure_layout
    from gaia.store.writer import insert_dispatched_handoff, stamp_harness_agent_id

    ensure_layout()
    insert_dispatched_handoff(CONTRACT, AGENT, "me", session_id=SESSION, agent_name="gaia-system")
    assert stamp_harness_agent_id(CONTRACT, HARNESS)["status"] == "applied"
    previous = _gaia_copy(root / "home" / ".claude" / "plugins" / "cache" / "gaia-marketplace" / "gaia" / "5.8.0-rc.3")
    stray = root / "elsewhere" / "bin" / "gaia"
    stray.parent.mkdir(parents=True)
    stray.write_text("#!/bin/sh\necho stray\n")
    stray.chmod(stray.stat().st_mode | stat.S_IXUSR)
    return {"OLD": str(previous), "STRAY": str(stray), "CWD": str(root)}


def _verdict(command: str, cwd: str, *, main_session: bool = False):
    mutative_verbs.detect_mutative_command.cache_clear()
    tiers._classify_command_tier_cached.cache_clear()
    payload = {
        "session_id": SESSION, "cwd": cwd, "permission_mode": "acceptEdits",
        "hook_event_name": "PreToolUse", "tool_name": "Bash",
        "tool_input": {"command": command, "description": "Probe"},
        "tool_use_id": "toolu_01OtherGaiaCopy",
    }
    if not main_session:
        payload.update(agent_id=HARNESS, agent_type="gaia:gaia-system")
    adapter = ClaudeCodeAdapter()
    return adapter.pre_tool_verdict(adapter.parse_event(json.dumps(payload)))


def _pending() -> list:
    from gaia.approvals.store import list_pending

    return list_pending(all_sessions=True)


@pytest.mark.parametrize("command, main_session", [
    ("{OLD}/bin/gaia memory append feedback_x --body 'one more line'", True),
    ("{OLD}/bin/gaia memory append feedback_x --body 'one more line'", False),
    ("{OLD}/bin/gaia memory list --kind defect", False),
    ("python3 {OLD}/bin/gaia contract view", False),
    ("env FOO=1 {OLD}/bin/gaia brief list", False),
], ids=["main-session-write", "subagent-write", "read-verb", "through-python", "behind-env"])
def test_a_previous_install_cli_is_refused_naming_the_current_cli_and_mints_nothing(world, command, main_session):
    verdict = _verdict(command.format(**world), world["CWD"], main_session=main_session)

    assert verdict.consent is None and not verdict.approval_id
    assert verdict.refusal is not None
    assert "floor.other-gaia-copy" in verdict.refusal and CURRENT_CLI in verdict.refusal
    assert _pending() == []


def test_a_request_set_for_a_previous_install_cli_is_refused_before_any_row(world):
    from gaia.approvals.command_set import CommandSetValidationError, validate_request_set

    command = f"{world['OLD']}/bin/gaia memory append feedback_x --body 'one more line'"

    with pytest.raises(CommandSetValidationError, match="floor.other-gaia-copy"):
        validate_request_set([command], cwd=world["CWD"], scratch_owner="")


@pytest.mark.parametrize("command", [
    "{OLD}/bin/gaia update --workspace {CWD}",
    "python3 {OLD}/bin/gaia install --path --workspace {CWD}",
], ids=["npm-step-update", "launcher-step-install"])
def test_another_copy_wiring_itself_asks_for_a_signature_instead_of_the_floor(world, command):
    verdict = _verdict(command.format(**world), world["CWD"])

    assert verdict.approval_id or verdict.consent is not None
    assert "floor.other-gaia-copy" not in (verdict.refusal or "")


def test_a_gaia_path_that_is_no_install_still_asks_for_a_signature(world):
    verdict = _verdict(f"{world['STRAY']} memory list", world["CWD"])

    assert verdict.approval_id or verdict.consent is not None
    assert "floor.other-gaia-copy" not in (verdict.refusal or "")
