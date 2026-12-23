"""What a real Codex hands its hooks for each multi_agent_v1 tool under a model id its catalog lacks; GAIA_CODEX_CAPTURE=1
writes the payloads as the committed fixtures, else they must match them."""

from __future__ import annotations

import json
import os
import platform
import re
import sys
from pathlib import Path

import pytest

from tests.host_contract.contract import answered_by_mock
from tests.host_contract.hosts.codex import Codex
from tests.host_contract.mock_model import say, shell, spawn
from tests.integration.test_codex_load import binary  # noqa: F401

VERSION = "0.178.0"
FIXTURES = (Path(__file__).resolve().parents[1] / "hooks" / "adapters" / "fixtures" / "codex" / "linux" / VERSION
            / "multi_agent_v1")
EVENTS = ("PreToolUse", "PostToolUse")
TOOLS = ("spawn_agent", "wait_agent", "send_input", "resume_agent", "close_agent")
RECORDER = """import json, pathlib, sys, time
payload = json.load(sys.stdin)
pathlib.Path(sys.argv[1], f"{time.time_ns()}.json").write_text(json.dumps(payload), encoding="utf-8")
"""


def record_hooks(host: Codex) -> Path:
    """Wire a hook that keeps each payload Codex sends, with no Gaia in the folder."""
    folder, recorder = host.root / "payloads", host.root / "record.py"
    folder.mkdir()
    recorder.write_text(RECORDER, encoding="utf-8")
    line = f'"{sys.executable}" "{recorder}" "{folder}"'
    host.hooks_path.parent.mkdir(parents=True, exist_ok=True)
    host.hooks_path.write_text(json.dumps({"hooks": {event: [{"hooks": [
        {"type": "command", "command": line, "commandWindows": line, "timeout": 60}]}] for event in EVENTS}}),
        encoding="utf-8")
    return folder


def shape(payload: dict) -> dict:
    """*payload* with what differs per run named by its order: ids, the child's nickname, the folder's paths."""
    text = json.dumps({key: value for key, value in payload.items() if key not in ("cwd", "transcript_path")},
                      sort_keys=True)
    for n, found in enumerate(dict.fromkeys(re.findall(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", text))):
        text = text.replace(found, f"<id {n}>")
    return json.loads(re.sub(r'(nickname\\":\\")[^\\]+', r"\1<nickname>", text))


@pytest.mark.skipif(sys.platform == "win32", reason="the fixtures are Linux's; E7b drives the same calls on Windows")
def test_the_v1_agent_tools_reach_hooks_as_the_fixtures_say(binary, tmp_path):  # noqa: F811
    host = Codex(binary, tmp_path, tmp_path / "hc", "absent")
    try:
        host.install()
        host.offer_v1()
        folder = record_hooks(host)
        host.script.on("main", 1, spawn("default", "HC_ACTOR=child1 HC_TURN=1 run the step"), *host.after_spawn(),
                       host.v1("send_input", message="HC_TURN=2 run the next step"), *host.after_spawn(),
                       host.v1("close_agent"), host.v1("resume_agent"), say())
        for turn in (1, 2):
            host.script.on("child1", turn, shell(f"echo hc_v1_{turn}"), say())
        host.turn("HC_TURN=1 drive every agent tool")
        answered_by_mock(host, "child1")
        payloads = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.iterdir())]
        root = str(host.root)
    finally:
        host.close()
    seen = {}
    for payload in payloads:
        name = next((tool for tool in TOOLS if payload["tool_name"].endswith(tool)), None)
        if name:
            seen.setdefault(f"{payload['hook_event_name']}.{name}", payload)

    assert sorted(seen) == sorted(f"{event}.{tool}" for event in EVENTS for tool in TOOLS)
    for name, payload in seen.items():
        path = FIXTURES / f"{name}.json"
        if os.environ.get("GAIA_CODEX_CAPTURE"):
            FIXTURES.mkdir(parents=True, exist_ok=True)
            kept = json.loads(json.dumps(payload).replace(root, "/home/user/hc"))
            path.write_text(json.dumps({
                "actor": "main", "codex_version": VERSION, "event": payload["hook_event_name"], "payload": kept,
                "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
                "scenario": Path(__file__).stem}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        assert shape(payload) == shape(json.loads(path.read_text(encoding="utf-8"))["payload"]), name
