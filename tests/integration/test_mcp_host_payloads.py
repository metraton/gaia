"""What each pinned host tells Gaia about an MCP call is what the committed fixtures say; GAIA_MCP_CAPTURE=<folder> keeps a copy."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tests.host_contract import pins
from tests.host_contract.contract import answered_by_mock
from tests.host_contract.hosts import DRIVERS
from tests.host_contract.mock_model import say, spawn

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "tests" / "host_contract" / "fixtures" / "mcp_tracker.py"
PROBE = REPO / "tests" / "opencode" / "fixtures" / "v2-2.6.1" / "mcp_probe_plugin.ts"
PAYLOADS = json.loads((REPO / "tests" / "hooks" / "adapters" / "fixtures" / "mcp_host_payloads.json").read_text(encoding="utf-8"))
# Read at import: a test-scoped fixture repoints GAIA_DATA_DIR away from the invoker's cache.
CACHE = pins.default_cache()
ODD_SERVER = "odd srv-1.x_"
EVENTS = {"claude_code": ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied", "PermissionRequest"),
          "codex": ("PreToolUse", "PostToolUse", "PermissionRequest")}
RECORDER = """import json, pathlib, sys, time
payload = json.load(sys.stdin)
pathlib.Path(sys.argv[1], f"{time.time_ns()}.json").write_text(json.dumps(payload), encoding="utf-8")
"""


def record(host) -> Path:
    """Keep every tool event the host sends, with no Gaia in the folder."""
    folder = host.root / "payloads"
    folder.mkdir()
    if host.name == "opencode":
        plugin = host.workspace / ".opencode" / "plugins" / "probe" / "index.ts"
        plugin.parent.mkdir(parents=True)
        log = json.dumps(str(folder / "log.jsonl"))[1:-1]
        plugin.write_text(PROBE.read_text(encoding="utf-8").replace("__LOG__", log), encoding="utf-8")
        return folder
    recorder = host.root / "record.py"
    recorder.write_text(RECORDER, encoding="utf-8")
    line = f'"{sys.executable}" "{recorder}" "{folder}"'
    path = host.settings if host.name == "claude_code" else host.hooks_path
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    config["hooks"] = {event: [{"hooks": [{"type": "command", "command": line, "timeout": 60}]}]
                       for event in EVENTS[host.name]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")
    return folder


def recorded(host, folder: Path) -> list:
    if host.name == "opencode":
        return [json.loads(line) for line in (folder / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.iterdir())]


def holds(actual, expected) -> bool:
    """Whether *actual* carries everything *expected* names; ``<...>`` stands for any text and a duration for any number."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and (key == "duration_ms" or holds(actual[key], value)) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and all(any(holds(item, value) for item in actual) for value in expected)
    if isinstance(expected, str) and expected.startswith("<") and expected.endswith(">") and "\n" not in expected:
        return isinstance(actual, str) and bool(actual)
    return actual == expected


def about(events: list, call: int) -> list:
    """The tool events of the calls made with ``{"id": call}``, in order."""
    datas = [event.get("data", event) for event in events if str(event.get("kind", "tool.execute")).startswith("tool.execute")]
    return [data for data in datas if (data.get("input") or data.get("tool_input")) == {"id": call}]


@pytest.mark.parametrize("name", sorted(DRIVERS))
def test_an_mcp_call_reaches_the_host_events_as_the_fixtures_say(name, tmp_path):
    binary, why = pins.resolve(name, {**os.environ, "GAIA_HOST_BINARIES": str(CACHE)})
    if binary is None:
        (pytest.fail if os.environ.get("GAIA_HOST_BINARIES") else pytest.skip)(why)
    host = DRIVERS[name](binary, tmp_path, tmp_path / "hc", "absent")
    ledger = host.root / "ledger.jsonl"
    try:
        host.install()
        host.add_mcp("tracker", [sys.executable, str(SERVER), str(ledger)])
        if name == "opencode":
            host.add_mcp(ODD_SERVER, [sys.executable, str(SERVER), str(ledger)])
            host.rule_mcp("tracker", "delete_issue", "ask")
        elif name == "codex":
            for tool in ("get_issue", "delete_issue"):
                host.rule_mcp("tracker", tool, "approve")
        host.deny_mcp("tracker", "close_issue")
        folder = record(host)
        host.script.on("main", 1, host.mcp_step("tracker", "get_issue", {"id": 7}),
                       spawn(host.native_agent, "HC_ACTOR=child1 HC_TURN=1 run the steps"), *host.after_spawn(), say())
        host.script.on("child1", 1, host.mcp_step("tracker", "delete_issue", {"id": 7}),
                       host.mcp_step("tracker", "delete_issue", {"id": 0}),
                       host.mcp_step("tracker", "close_issue", {"id": 5}), say())
        host.turn("HC_TURN=1 call the tracker")
        answered_by_mock(host, "child1")
        if name == "opencode":
            host.script.on("main", 2, host.mcp_step("tracker", "delete_issue", {"id": 9}), say())
            host.run([host.binary, "run", "--server", host.url, "--format", "json", "HC_TURN=2 call the tracker"], timeout=120)
        events = recorded(host, folder)
        shown = [r.context()[-1500:] for r in host.script.of("child1")]
        ran = [json.loads(line)["arguments"]["id"] for line in ledger.read_text(encoding="utf-8").splitlines()]
    finally:
        host.close()
    if os.environ.get("GAIA_MCP_CAPTURE"):
        out = Path(os.environ["GAIA_MCP_CAPTURE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.json").write_text(json.dumps({"events": events, "shown": shown, "ran": ran}, indent=1),
                                          encoding="utf-8")

    assert ran == [7, 7, 0], "the tracker ran a call its host refused, or missed one it allowed"
    fixture = {kind: value for kind, value in PAYLOADS[name].items() if kind != "version"}
    if name == "opencode":
        answers = {kind: event["data"] for event in events for kind in (event["kind"],) if kind in ("mcp.list", "tool.list")}
        assert holds(answers["mcp.list"], fixture["servers"])
        for entry in fixture["registry"]:
            assert any(holds(found, entry) for found in answers["tool.list"]), entry["id"]
        fixture = {kind: value for kind, value in fixture.items() if kind.startswith("host_")}
        assert not any("status" in data for data in about(events, 5)), "OpenCode now reports the end of a call its deny rule withheld"
    elif name == "codex":
        assert [data["hook_event_name"] for data in about(events, 0) if data["hook_event_name"] == "PostToolUse"] == [], (
            "Codex now reports a failed MCP call, so the grant can close on it")
    datas = [event.get("data", event) for event in events]
    for kind, expected in fixture.items():
        assert any(holds(data, expected) for data in datas), (kind, about(events, 7))
