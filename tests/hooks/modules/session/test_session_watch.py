"""The watcher that unregisters a Codex process's sessions when it ends, on real processes."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[4] / "hooks"
sys.path.insert(0, str(HOOKS))

from modules.session import session_lifecycle, session_registry, session_watch  # noqa: E402

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the watcher runs on Windows only")
SLEEPER = [sys.executable, "-c", "import time; time.sleep(300)"]


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    return tmp_path / "session_registry.json"


def rows(registry: Path) -> set:
    return set(json.loads(registry.read_text(encoding="utf-8"))["sessions"])


def owner_of(process: subprocess.Popen) -> dict:
    return {"pid": process.pid, "created": session_watch._created(session_watch._kernel32(), int(process._handle))}


def until(condition, seconds: float = 30) -> bool:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.1)
    return condition()


def test_only_the_rows_that_name_the_ended_process_leave(registry):
    ended, live = {"pid": 7, "created": 1}, {"pid": 7, "created": 2}
    session_registry.register_session("ended", owner=ended)
    session_registry.register_session("resumed", owner=ended)
    session_registry.register_session("resumed", owner=live)
    session_registry.register_session("unowned")

    assert session_registry.unregister_owner(ended) == 1
    assert rows(registry) == {"resumed", "unowned"}
    assert session_registry.owner_recorded(live) and not session_registry.owner_recorded(ended)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows watches Codex")
@pytest.mark.parametrize("host", ["codex", "claude_code"])
def test_off_windows_no_session_is_watched(registry, monkeypatch, host):
    monkeypatch.setenv("GAIA_HOST", host)
    monkeypatch.setattr(session_watch, "start_watch", lambda owner: pytest.fail("a watcher was started"))
    session_lifecycle.run_start_maintenance(session_lifecycle.SessionStart(
        session_id="s", source="startup", is_headless=True, pinned_build=None, workspace_dir=registry.parent))

    assert "owner" not in json.loads(registry.read_text(encoding="utf-8"))["sessions"]["s"]


@windows_only
def test_a_session_stays_while_its_process_lives_and_leaves_when_it_ends(registry):
    host = subprocess.Popen(SLEEPER)
    try:
        owner = owner_of(host)
        session_registry.register_session("watched", owner=owner)
        session_registry.register_session("unowned")
        session_watch.start_watch(owner)
        time.sleep(3)
        assert rows(registry) == {"watched", "unowned"}
    finally:
        host.kill()
        host.wait()

    assert until(lambda: rows(registry) == {"unowned"}), rows(registry)


def running(pid: int) -> bool:
    api = session_watch._kernel32()
    handle = api.OpenProcess(session_watch._SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        return api.WaitForSingleObject(handle, 0) != 0
    finally:
        api.CloseHandle(handle)


@windows_only
def test_an_uninstall_leaves_the_watcher_no_file_to_hold_and_it_ends_with_its_process(registry, tmp_path, monkeypatch):
    package = tmp_path / "package"
    shutil.copytree(HOOKS.parent, package, ignore=shutil.ignore_patterns(".git", "node_modules", "tests"))
    monkeypatch.setattr(session_watch, "__file__", str(package / "hooks/modules/session/session_watch.py"))
    host = subprocess.Popen(SLEEPER)
    try:
        owner = owner_of(host)
        session_registry.register_session("watched", owner=owner)
        watcher = session_watch.start_watch(owner)
        time.sleep(10)
        shutil.rmtree(package)
        assert running(watcher) and rows(registry) == {"watched"}
    finally:
        host.kill()
        host.wait()

    assert until(lambda: rows(registry) == set()), rows(registry)
    assert until(lambda: not running(watcher))


@windows_only
def test_a_reused_pid_counts_as_ended_and_an_unreadable_process_does_not(monkeypatch):
    host = subprocess.Popen(SLEEPER)
    try:
        owner = owner_of(host)
        assert session_watch.ended({**owner, "created": owner["created"] - 1})
        monkeypatch.setattr(session_watch, "_created", lambda api, handle: None)
        assert not session_watch.ended(owner)
    finally:
        host.kill()
        host.wait()


@windows_only
def test_the_owner_is_the_nearest_codex_above_the_hook(tmp_path):
    venv.create(tmp_path / "env", with_pip=False)
    scripts = tmp_path / "env" / "Scripts"
    codex = (scripts / "python.exe").replace(scripts / "codex.exe")
    asked = (f"import json, sys; sys.path.insert(0, {str(HOOKS)!r}); "
             "from modules.session.session_watch import codex_owner; print(json.dumps(codex_owner()))")
    relay = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {asked!r}])"
    host = subprocess.Popen([str(codex), "-c", relay.replace("sys.executable", repr(sys.executable))],
                            stdout=subprocess.PIPE, text=True)
    owner = owner_of(host)

    assert json.loads(host.communicate(timeout=60)[0]) == owner
