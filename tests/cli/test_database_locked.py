"""A database another session holds is waited for, then reported in one line, never as a traceback."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def test_upsert_project_waits_out_a_lock_held_by_another_session(monkeypatch):
    import gaia.store.writer as writer

    attempts = []

    def locked_twice(*_a, **_kw):
        attempts.append(1)
        if len(attempts) < 3:
            raise sqlite3.OperationalError("database is locked")
        return {"status": "applied"}

    monkeypatch.setattr(writer, "_upsert_project_once", locked_twice)
    monkeypatch.setattr(writer, "_WRITE_RETRY_BASE_SLEEP", 0)
    assert writer.upsert_project("me", "p") == {"status": "applied"}
    assert len(attempts) == 3


def _dispatcher(monkeypatch):
    loader = importlib.machinery.SourceFileLoader("gaia_dispatcher_under_test", str(_REPO_ROOT / "bin" / "gaia"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    monkeypatch.setattr(module, "_ensure_db_bootstrapped", lambda _sub: None)
    return module


def _plugin(error: Exception):
    def register(subparsers):
        subparsers.add_parser("probe")

    def cmd_probe(_args):
        raise error

    return types.SimpleNamespace(register=register, cmd_probe=cmd_probe)


def test_a_lock_past_the_retry_window_is_one_clean_line(monkeypatch, capsys):
    dispatcher = _dispatcher(monkeypatch)
    rc = dispatcher._run_with_plugins(["probe"], [("probe", _plugin(sqlite3.OperationalError("database is locked")))])
    err = capsys.readouterr().err
    assert rc == 1
    assert "stayed locked by another session" in err
    assert "Traceback" not in err


def test_any_other_operational_error_still_raises(monkeypatch):
    import pytest

    dispatcher = _dispatcher(monkeypatch)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        dispatcher._run_with_plugins(["probe"], [("probe", _plugin(sqlite3.OperationalError("no such table: x")))])
