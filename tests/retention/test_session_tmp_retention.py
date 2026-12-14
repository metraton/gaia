"""The session sweep reclaims a session's tmp folder once its session ended and the folder went quiet."""

import importlib
import json
import os
import time
from pathlib import Path

import pytest

DAY = 86400.0


def _age(path: Path, days: float) -> None:
    when = time.time() - days * DAY
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            os.utime(os.path.join(dirpath, name), (when, when))
    os.utime(path, (when, when))


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A temp data home with no gaia.db and a registry holding one live session, ``sess-live``."""
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    import gaia.retention.fs_rules as fs_rules
    import gaia.retention.liveness as liveness
    import gaia.retention.session_sweep as session_sweep

    for module in (liveness, fs_rules, session_sweep):
        importlib.reload(module)
    from hooks.modules.session import session_registry

    registry = tmp_path / "session_registry.json"
    monkeypatch.setattr(session_registry, "_get_registry_path", lambda: registry)
    registry.write_text(json.dumps({"sessions": {"sess-live": {"last_heartbeat": time.time()}}}), encoding="utf-8")
    return tmp_path


def _session_folder(session_id: str, days: float) -> Path:
    from gaia.paths import session_tmp_dir

    folder = session_tmp_dir(session_id)
    (folder / "pytest-of-user").mkdir(parents=True)
    (folder / "pytest-of-user" / "big.bin").write_bytes(b"x" * 4096)
    _age(folder, days)
    return folder


def _tmp_verdicts(home: Path) -> dict:
    from gaia.retention.session_sweep import plan

    return {Path(item["path"]).name: item for item in plan(home, repos=[], sizes=False) if item["kind"] == "tmp"}


def test_an_ended_session_folder_quiet_past_the_grace_window_goes(home):
    folder = _session_folder("sess-ended", days=3)

    verdict = _tmp_verdicts(home)[folder.name]

    assert verdict["verdict"] == "remove", verdict
    assert "session" in verdict["reason"]


def test_a_live_session_keeps_its_folder_however_quiet(home):
    folder = _session_folder("sess-live", days=3)

    assert _tmp_verdicts(home)[folder.name]["verdict"] == "keep"


def test_an_ended_session_folder_touched_inside_the_grace_window_stays(home):
    folder = _session_folder("sess-ended", days=3)
    (folder / "pytest-of-user" / "big.bin").touch()

    assert _tmp_verdicts(home)[folder.name]["verdict"] == "keep"


def test_an_unreadable_registry_removes_no_session_folder(home):
    folder = _session_folder("sess-ended", days=3)
    (home / "session_registry.json").write_text("not json", encoding="utf-8")

    assert _tmp_verdicts(home)[folder.name]["verdict"] == "refuse"


def test_the_sweep_removes_the_ended_folder_and_spares_the_live_one(home):
    from gaia.retention.session_sweep import run

    ended = _session_folder("sess-ended", days=3)
    live = _session_folder("sess-live", days=3)

    report = run(home, repos=[], mode="on")

    assert [Path(item["path"]).name for item in report["removed"]] == [ended.name]
    assert not ended.exists() and live.exists()
