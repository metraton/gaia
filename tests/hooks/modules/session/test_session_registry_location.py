"""The session registry is Gaia state, so it lives in Gaia's data home and never in Claude Code's user folder."""

import json
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[4] / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.session import session_registry  # noqa: E402


@pytest.fixture
def machine(tmp_path, monkeypatch):
    home, data = tmp_path / "home", tmp_path / "data"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.delenv("GAIA_DB", raising=False)
    return home, data


def test_a_registered_session_is_written_to_the_data_home(machine):
    home, data = machine

    session_registry.register_session("s-1")

    assert "s-1" in json.loads((data / "session_registry.json").read_text())["sessions"]
    assert not (home / ".claude").exists()


def test_a_registry_an_older_gaia_left_in_the_claude_folder_moves_to_the_data_home(machine):
    home, data = machine
    legacy = home / ".claude" / "session_registry.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"sessions": {"old": {"started_at": "x", "last_heartbeat": 1.0}}}))

    session_registry.register_session("s-2")

    assert set(json.loads((data / "session_registry.json").read_text())["sessions"]) == {"old", "s-2"}
    assert not legacy.exists()


def test_a_claude_folder_registry_beside_the_data_home_one_is_reported_not_merged(machine, monkeypatch, caplog):
    home, data = machine
    legacy = home / ".claude" / "session_registry.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"sessions": {"old": {"started_at": "x", "last_heartbeat": 1.0}}}))
    data.mkdir()
    (data / "session_registry.json").write_text(json.dumps({"sessions": {}}))
    monkeypatch.setattr(session_registry, "_coexistence_logged", False)

    session_registry.register_session("s-3")

    assert session_registry.coexisting_legacy_registry() == legacy
    assert legacy.exists() and str(legacy) in caplog.text
    sys.path.insert(0, str(HOOKS_DIR.parent / "bin"))
    from cli import doctor

    result = doctor.check_session_registry()
    assert result["severity"] == "warning" and str(legacy) in result["fix"]
