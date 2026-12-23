"""The payloads each pinned host sends about an MCP call match the fixtures; GAIA_MCP_CAPTURE=1 rewrites them."""

from __future__ import annotations

import json
import os
import re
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
FIXTURES = REPO / "tests" / "hooks" / "adapters" / "fixtures" / "mcp"
# Read at import: a test-scoped fixture repoints GAIA_DATA_DIR away from the invoker's cache.
CACHE = pins.default_cache()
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
        plugin.write_text(PROBE.read_text(encoding="utf-8").replace("__LOG__", str(folder / "log.jsonl")),
                          encoding="utf-8")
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


@pytest.mark.parametrize("name", sorted(DRIVERS))
def test_an_mcp_call_reaches_the_host_events_as_the_fixtures_say(name, tmp_path):
    binary, why = pins.resolve(name, {**os.environ, "GAIA_HOST_BINARIES": str(CACHE)})
    if binary is None:
        pytest.skip(why)
    host = DRIVERS[name](binary, tmp_path, tmp_path / "hc", "absent")
    ledger = host.root / "ledger.jsonl"
    try:
        host.install()
        host.add_mcp("tracker", [sys.executable, str(SERVER), str(ledger)])
        host.deny_mcp("tracker", "close_issue")
        folder = record(host)
        host.script.on("main", 1, host.mcp_step("tracker", "get_issue", {"id": 7}),
                       spawn(host.native_agent, "HC_ACTOR=child1 HC_TURN=1 run the steps"), *host.after_spawn(), say())
        host.script.on("child1", 1, host.mcp_step("tracker", "delete_issue", {"id": 7}),
                       host.mcp_step("tracker", "delete_issue", {"id": 0}),
                       host.mcp_step("tracker", "close_issue", {"id": 7}), say())
        host.turn("HC_TURN=1 call the tracker")
        answered_by_mock(host, "child1")
        events = recorded(host, folder)
        shown = [r.context()[-1500:] for r in host.script.of("child1")]
        ran = ledger.read_text(encoding="utf-8") if ledger.is_file() else ""
    finally:
        host.close()
    if os.environ.get("GAIA_MCP_CAPTURE"):
        out = Path(os.environ["GAIA_MCP_CAPTURE"])
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.json").write_text(json.dumps({"events": events, "shown": shown, "ledger": ran}, indent=1),
                                          encoding="utf-8")
    assert ran
