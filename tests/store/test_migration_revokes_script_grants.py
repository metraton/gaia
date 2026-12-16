"""Migration v77 -> v78 withdraws every live script grant, with its reason, and touches no other grant."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "scripts"))
import migration_guard  # noqa: E402

_BOOTSTRAP_PY = _REPO_ROOT / "scripts" / "bootstrap_database.py"
_SCHEMA_SQL = _REPO_ROOT / "gaia" / "store" / "schema.sql"
_REASON = "revoked by migration v78: a signed script runs once and frees no later run"

_GRANTS = [
    # approval_id, scope, status, revoked_at, failure_reason
    ("P-live-script", "SCOPE_SCRIPT", "PENDING", None, None),
    ("P-revoked-script", "SCOPE_SCRIPT", "REVOKED", "2026-12-02T00:00:00Z", None),
    ("P-live-set", "COMMAND_SET", "PENDING", None, None),
    ("P-failed-set", "COMMAND_SET", "FAILED", None, "exit 1"),
]


def _bootstrap():
    spec = importlib.util.spec_from_file_location("gaia_bootstrap_v78", _BOOTSTRAP_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.SCHEMA_FILE = _SCHEMA_SQL
    return module


def _migrate(bootstrap, db: Path, expected: int, *, consent: bool = True) -> int:
    bootstrap.GAIA_DB = db
    bootstrap._read_expected_schema_version = lambda: expected
    return bootstrap.main([migration_guard.CONSENT_FLAG, f"v{expected - 1}..v{expected}"] if consent else [])


def _grants(db: Path) -> dict:
    con = sqlite3.connect(db)
    try:
        rows = con.execute("SELECT approval_id, status, revoked_at, failure_reason FROM approval_grants")
        return {row[0]: row[1:] for row in rows}
    finally:
        con.close()


@pytest.fixture
def v77(tmp_path):
    bootstrap = _bootstrap()
    db = tmp_path / "gaia.db"
    assert _migrate(bootstrap, db, 77) == 0
    con = sqlite3.connect(db)
    con.executemany(
        "INSERT INTO approval_grants (approval_id, command_set_json, scope, status, revoked_at, failure_reason) "
        "VALUES (?, '{}', ?, ?, ?, ?)",
        _GRANTS,
    )
    con.commit()
    con.close()
    return bootstrap, db


def test_every_live_script_grant_is_revoked_with_its_reason_and_nothing_else_moves(v77):
    bootstrap, db = v77

    assert _migrate(bootstrap, db, 78) == 0

    after = _grants(db)
    status, revoked_at, reason = after["P-live-script"]
    assert (status, reason) == ("REVOKED", _REASON)
    assert revoked_at
    before = {grant[0]: grant[2:] for grant in _GRANTS}
    for untouched in ("P-revoked-script", "P-live-set", "P-failed-set"):
        assert after[untouched] == before[untouched], untouched


def test_the_revocation_waits_for_a_consent_naming_the_chain(v77):
    bootstrap, db = v77

    assert _migrate(bootstrap, db, 78, consent=False) != 0
    assert _grants(db)["P-live-script"] == ("PENDING", None, None)
