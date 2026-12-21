"""`gaia release check`'s codex:load gate passes the packed tarball and reports why a load failed."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _codex_load, release  # noqa: E402

REQUIRED = os.environ.get("GAIA_REQUIRE_CODEX") == "1"


def test_the_gate_skips_without_a_codex_binary():
    with patch.object(_codex_load, "find_binary", return_value=None):
        result = release.gate_codex_load({"action": "created", "tarball": "/nowhere.tgz"})

    assert result["status"] == "SKIP" and "GAIA_CODEX_BIN" in result["detail"]


def test_the_gate_fails_when_npm_pack_failed():
    result = release.gate_codex_load({"action": "error", "details": "boom"})

    assert result["status"] == "FAIL" and "boom" in result["detail"]


def test_the_gate_fails_naming_the_load_problem():
    unloaded = {"loaded": False, "problems": ["the hook trace holds no session_start line for session t1"]}
    with patch.object(_codex_load, "find_binary", return_value="/bin/codex"), \
            patch.object(_codex_load, "check_tarball", return_value=unloaded):
        result = release.gate_codex_load({"action": "created", "tarball": "/x.tgz"})

    assert result["status"] == "FAIL" and "no session_start line" in result["detail"]


def test_the_verdict_takes_the_row_the_registry_held_while_the_session_ran():
    trace = [{"hook": "session_start", "session": "t1"}]
    birth = [{"input": [{"content": "machine=m host=codex"}]}]

    held = _codex_load.verdict("t1", {"t1": {"host": "codex"}}, birth, trace)
    never = _codex_load.verdict("t1", {}, birth, trace)
    silent = _codex_load.verdict("t1", {"t1": {"host": "codex"}}, [{"input": []}], trace)

    assert held["loaded"], held["problems"]
    assert not never["loaded"] and "no host-codex row" in never["problems"][0]
    assert not silent["loaded"] and "no birth block" in silent["problems"][0]


def test_the_gate_passes_the_packed_tarball_in_a_real_codex(tmp_path):
    if _codex_load.find_binary() is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_CODEX=1 but no Codex binary (GAIA_CODEX_BIN or codex on PATH)")
        pytest.skip("no Codex binary; CI's host-contract codex jobs run this with a pinned 0.178.0")
    tarball = os.environ.get("GAIA_CODEX_TARBALL")
    if not tarball:
        packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(tmp_path),
                                 str(REPO)], capture_output=True, text=True, timeout=300, check=False)
        assert packed.returncode == 0, packed.stderr
        tarball = str(next(tmp_path.glob("*.tgz")))

    result = release.gate_codex_load({"action": "created", "tarball": tarball})

    assert result["status"] == "PASS", result["detail"]
    assert "host codex" in result["detail"] and "session_start" in result["detail"]
