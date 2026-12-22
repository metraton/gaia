"""What the session hooks hand Codex 0.178.0 when its launcher runs them on the measured payloads, in an isolated store."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "codex" / "linux" / "0.178.0"
LAUNCHER = ROOT / "hooks" / "codex_launch.sh"
RUNTIME = [os.path.realpath(sys.executable), os.path.realpath(shutil.which("timeout") or "/usr/bin/timeout")]
SESSION = "01a28629-348e-7c70-ab5b-be74cf8a25f9"
ENTRIES = {
    "SessionStart": "hooks/session_start.py",
    "UserPromptSubmit": "hooks/user_prompt_submit.py",
    "Stop": "hooks/stop_hook.py",
    "SessionEnd": "hooks/session_end_hook.py",
}
CODEX_OUTPUT_KEYS = {"hookSpecificOutput", "systemMessage"}
PREFERENCE = "Never use tables in an answer."
CONCLUSION = "hc specialist closed: nothing left"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher; Windows runs codex_launch.ps1")


@pytest.fixture
def codex(tmp_path):
    """An installed-looking folder, a home and a Gaia data dir of its own, and the environment Codex gives a hook."""
    workspace, home, data = tmp_path / "ws", tmp_path / "home", tmp_path / "data"
    workspace.mkdir()
    home.mkdir()
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GAIA_", "CLAUDE", "CODEX", "OPENCODE"))}
    env.update(HOME=str(home), GAIA_DATA_DIR=str(data), GAIA_DB=str(data / "gaia.db"), PYTHONDONTWRITEBYTECODE="1")
    return SimpleNamespace(workspace=workspace, data=data, env=env)


def hook(codex, event: str, **fields) -> dict:
    """Run *event*'s entry through the launcher on the measured payload; the JSON it printed, {} for silence."""
    payload = {**json.loads((FIXTURES / f"{event}.main.json").read_text(encoding="utf-8"))["payload"],
               "cwd": str(codex.workspace), "session_id": SESSION, **fields}
    done = subprocess.run(["sh", str(LAUNCHER), event, ENTRIES[event], *RUNTIME], input=json.dumps(payload), text=True,
                          capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout) if done.stdout.strip() else {}


def context(output: dict) -> str:
    assert set(output) <= CODEX_OUTPUT_KEYS, f"a key outside Codex's hook schema: {sorted(output)}"
    return (output.get("hookSpecificOutput") or {}).get("additionalContext", "")


def gaia(codex, *args: str) -> None:
    done = subprocess.run([sys.executable, str(ROOT / "bin" / "gaia"), *args], text=True, capture_output=True,
                          cwd=codex.workspace, env=codex.env, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-3000:]


def registry(codex) -> dict:
    path = codex.data / "session_registry.json"
    return json.loads(path.read_text(encoding="utf-8")).get("sessions", {}) if path.is_file() else {}


def age_heartbeat(codex) -> None:
    path = codex.data / "session_registry.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["sessions"][SESSION]["last_heartbeat"] = 1.0
    path.write_text(json.dumps(document), encoding="utf-8")


def seed_after_start(codex) -> None:
    """A conversation preference (also a memory change), a reminder due now and a specialist of this session closed."""
    sys.path.insert(0, str(ROOT))
    from gaia.store.writer import add_task_notification, finalize_agent_contract_handoff

    gaia(codex, "memory", "add", "--name", "user_pref_hc", "--type", "user", "--kind", "preference",
         "--surface", "conversation", "--description", PREFERENCE, "--body", "Seeded by the Codex channel test.")
    database = codex.data / "gaia.db"
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    add_task_notification(task_name="hc", headline="HC reminder due", kind="reminder", due_at=past, db_path=database)
    agent = "a0123456789abcdef"
    envelope = {"agent_status": {"agent_state": "COMPLETE", "agent_id": agent}, "conclusion": CONCLUSION}
    finalize_agent_contract_handoff(f"{agent}.0123456789ab", agent, "global", "COMPLETE", json.dumps(envelope),
                                    session_id=SESSION, db_path=database)


def test_the_birth_block_reaches_codex_in_its_schema_once(codex):
    birth = context(hook(codex, "SessionStart", source="startup"))
    resumed = context(hook(codex, "SessionStart", source="resume"))

    assert "host=codex" in birth and "# Gaia session context (source: startup)" in birth
    assert resumed.count("## Environment") == 1 and "host=codex" in resumed
    assert "# Gaia session context" not in resumed and "## For the summarizer" not in resumed


def test_each_prompt_carries_each_line_once_and_a_taken_line_is_not_repeated(codex):
    hook(codex, "SessionStart", source="startup")
    seed_after_start(codex)
    age_heartbeat(codex)

    first = context(hook(codex, "UserPromptSubmit"))
    beat = registry(codex)[SESSION]["last_heartbeat"]
    second = context(hook(codex, "UserPromptSubmit", prompt="a second message"))

    assert beat > 1.0
    for text in (first, second):
        assert text.count(f'~ Your conversation preferences: "{PREFERENCE}"') == 1, text
    for line in ("HC reminder due", "~ user memory changed:", CONCLUSION):
        assert first.count(line) == 1, (line, first)
        assert line not in second, (line, second)


def test_stop_measures_the_final_answer_and_refreshes_the_heartbeat(codex):
    hook(codex, "SessionStart", source="startup")
    gaia(codex, "memory", "add", "--name", "user_pref_hc", "--type", "user", "--kind", "preference",
         "--surface", "conversation", "--description", PREFERENCE, "--body", "Seeded by the Codex channel test.")
    age_heartbeat(codex)

    output = hook(codex, "Stop", last_assistant_message="| a | b |\n|---|---|\n| 1 | 2 |")

    assert output == {}
    assert registry(codex)[SESSION]["last_heartbeat"] > 1.0
    sys.path.insert(0, str(ROOT))
    from gaia.store.reader import _connect

    con = _connect(codex.data / "gaia.db")
    measured = con.execute("SELECT COUNT(*) FROM harness_events WHERE type = 'answer.form_measured'").fetchone()[0]
    assert measured == 1


def test_session_end_unregisters_the_session_the_payload_names(codex):
    hook(codex, "SessionStart", source="startup")
    assert SESSION in registry(codex)

    assert hook(codex, "SessionEnd") == {}

    assert SESSION not in registry(codex)
