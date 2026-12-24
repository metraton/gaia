"""`gaia release check`'s opencode:load gate passes the packed tarball and fails one OpenCode 2 cannot load."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _opencode_load, release  # noqa: E402

REQUIRED = os.environ.get("GAIA_REQUIRE_OPENCODE2") == "1"


@pytest.fixture(scope="module")
def good_tarball(tmp_path_factory) -> Path:
    if _opencode_load.find_binary() is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_OPENCODE2=1 but no OpenCode 2 binary (GAIA_OPENCODE2_BIN or opencode on PATH)")
        pytest.skip("no OpenCode 2 binary; CI's host-contract opencode job runs this with a pinned 2.6.1")
    given = os.environ.get("GAIA_OPENCODE2_TARBALL")
    if given:
        return Path(given)
    out = tmp_path_factory.mktemp("pack")
    packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out), str(REPO)],
                            capture_output=True, text=True, timeout=300, check=False)
    assert packed.returncode == 0, packed.stderr
    return next(out.glob("*.tgz"))


def _with_broken_entry(good: Path, out: Path) -> Path:
    """*good* with an opencode/index.ts that passes the install's static check but whose import throws in OpenCode."""
    body = b'throw new Error("unloadable")\nexport default { id: "gaia", async setup() {} }\n'
    bad = out / "unloadable.tgz"
    with tarfile.open(good) as source, tarfile.open(bad, "w:gz") as target:
        for member in source.getmembers():
            if member.name == "package/opencode/index.ts":
                member.size = len(body)
                target.addfile(member, io.BytesIO(body))
            else:
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
    return bad


def test_the_gate_passes_the_good_tarball_citing_the_load_line(good_tarball):
    result = release.gate_opencode_load({"action": "created", "tarball": good_tarball})

    assert result["status"] == "PASS", result["detail"]
    assert 'msg="loading plugin"' in result["detail"] and "/opencode/index.ts" in result["detail"]


def test_the_gate_fails_a_tarball_opencode_2_cannot_load(good_tarball, tmp_path):
    result = release.gate_opencode_load({"action": "created", "tarball": _with_broken_entry(good_tarball, tmp_path)})

    assert result["status"] == "FAIL"
    assert "failed to load plugin" in result["detail"]


def test_the_gate_skips_without_opencode_2_and_fails_a_failed_pack(monkeypatch):
    assert release.gate_opencode_load({"action": "error", "details": "boom"})["status"] == "FAIL"
    monkeypatch.setattr(_opencode_load, "find_binary", lambda env=None: None)
    assert release.gate_opencode_load({"action": "created", "tarball": "x.tgz"})["status"] == "SKIP"
