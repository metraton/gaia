"""The measured Codex hook payloads parse, and each names the Codex version and platform it came from."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "codex"
MEASURED = ("0.149.1", "0.178.0")
EVENTS = {
    "SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest",
    "Stop", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
}
ACTORS = {"main", "child"}


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("version", MEASURED)
def test_each_measured_version_answers_every_event_for_main_and_child(version):
    index = _read(FIXTURES / version / "index.json")
    assert index["codex_version"] == version
    assert index["platform"].strip()
    assert set(index["events"]) == EVENTS
    for event, actors in index["events"].items():
        assert set(actors) == ACTORS, event
        for actor, entry in actors.items():
            assert isinstance(entry["fired"], bool), (event, actor)
            fixture = entry["fixture"]
            assert (fixture is not None) == entry["fired"], (event, actor)
            if fixture:
                assert (FIXTURES / version / fixture).is_file(), (event, actor, fixture)


@pytest.mark.parametrize("version", MEASURED)
def test_every_payload_fixture_names_its_version_platform_and_event(version):
    payloads = [path for path in (FIXTURES / version).glob("*.json") if path.name != "index.json"]
    assert payloads, version
    for path in payloads:
        fixture = _read(path)
        assert fixture["codex_version"] == version, path.name
        assert fixture["platform"].strip(), path.name
        assert fixture["event"] in EVENTS and fixture["actor"] in ACTORS, path.name
        assert path.name == f"{fixture['event']}.{fixture['actor']}.json"
        payload = fixture["payload"]
        assert isinstance(payload, dict) and payload.get("session_id"), path.name
        assert payload.get("hook_event_name", fixture["event"]) == fixture["event"], path.name
        assert bool(payload.get("agent_id")) == (fixture["actor"] == "child"), path.name
