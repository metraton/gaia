"""The packed tarball loads in a real OpenCode 2 started in an isolated home, proven by its server log; a V1-shaped export and a file-path registration do not."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _opencode_load  # noqa: E402

# The CI job that installs the pinned OpenCode 2 sets this, so a missing binary fails there instead of skipping.
REQUIRED = os.environ.get("GAIA_REQUIRE_OPENCODE2") == "1"


@pytest.fixture(scope="module")
def binary():
    found = _opencode_load.find_binary()
    if found is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_OPENCODE2=1 but no OpenCode 2 binary (GAIA_OPENCODE2_BIN or opencode on PATH)")
        pytest.skip("no OpenCode 2 binary; CI's host-contract opencode job checks this load as scenario A1")
    return found


@pytest.fixture(scope="module")
def tarball(tmp_path_factory) -> Path:
    """GAIA_OPENCODE2_TARBALL when CI hands its packed artifact, else this tree packed without lifecycle scripts, which would rewrite the checkout."""
    given = os.environ.get("GAIA_OPENCODE2_TARBALL")
    if given:
        return Path(given)
    out = tmp_path_factory.mktemp("pack")
    packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out), str(REPO)],
                            capture_output=True, text=True, timeout=300, check=False)
    assert packed.returncode == 0, packed.stderr
    return next(out.glob("*.tgz"))


@pytest.fixture
def package(tmp_path, tarball) -> Path:
    """The tarball laid out as npm installs it into a folder."""
    return _opencode_load.lay_out(tarball, tmp_path)


def _v1_export(workspace: Path, package: Path) -> None:
    (package / "opencode" / "index.ts").write_text("export const GaiaOpenCodePlugin = async () => ({})\n")


def _file_path_registration(workspace: Path, package: Path) -> None:
    config_path = workspace / "opencode.json"
    config = json.loads(config_path.read_text())
    config["plugins"] = [str(package / "opencode" / "index.ts")]
    config_path.write_text(json.dumps(config, indent=2))


def test_the_packed_tarball_loads_in_opencode_2(binary, package):
    result = _opencode_load.check_package(package, binary=binary)

    assert result["loaded"], (result["problems"], result["server"])
    loads = [e for e in result["events"] if e.kind == "loaded"]
    entry = f"entrypoint=file://{package.resolve().as_posix()}/opencode/index.ts "
    assert any(entry in e.text for e in loads), [e.text for e in loads]
    assert re.fullmatch(r"2\.\d+\.\d+", loads[-1].host_version or ""), loads[-1]


@pytest.mark.parametrize("control, logged", [(_v1_export, "failed to load plugin"),
                                             (_file_path_registration, "must be a directory")],
                         ids=["v1-export", "file-path"])
def test_a_negative_control_fails_the_load_check(binary, package, control, logged):
    result = _opencode_load.check_package(package, binary=binary, prepare=control)
    seen = (result["problems"], [line for line in result["log"].splitlines() if "plugin" in line.lower()])

    assert not result["loaded"], seen
    assert any(e.kind == "failed" and logged in e.text for e in result["events"]), seen
