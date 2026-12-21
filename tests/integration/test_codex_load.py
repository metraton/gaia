"""The packed tarball, installed with `gaia install --channel codex`, loads in a real Codex: one `codex exec` turn against a loopback scripted model holds a host-codex session row while it runs, gets a birth block naming host codex and leaves a SessionStart hook trace line in the folder's own Gaia store; with its hooks unregistered it gets none of them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _codex_load  # noqa: E402

# The CI jobs that install the pinned Codex set this, so a missing binary fails there instead of skipping.
REQUIRED = os.environ.get("GAIA_REQUIRE_CODEX") == "1"


@pytest.fixture(scope="module")
def binary():
    found = _codex_load.find_binary()
    if found is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_CODEX=1 but no Codex 0.178.0 or later (GAIA_CODEX_BIN or codex on PATH)")
        pytest.skip("no Codex 0.178.0 or later; CI's host-contract codex jobs check this load as scenario A1")
    return found


@pytest.fixture(scope="module")
def tarball(tmp_path_factory) -> Path:
    """GAIA_CODEX_TARBALL when CI hands its packed artifact, else this tree packed without lifecycle scripts, which would rewrite the checkout."""
    given = os.environ.get("GAIA_CODEX_TARBALL")
    if given:
        return Path(given)
    out = tmp_path_factory.mktemp("pack")
    packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out), str(REPO)],
                            capture_output=True, text=True, timeout=300, check=False, shell=sys.platform == "win32")
    assert packed.returncode == 0, packed.stderr
    return next(out.glob("*.tgz"))


def test_the_packed_tarball_loads_in_codex(binary, tarball):
    result = _codex_load.check_tarball(tarball, binary=binary)
    print(json.dumps({"thread": result.get("thread"), "sessions": result.get("sessions"),
                      "trace": result.get("trace")}, indent=1))

    assert result["loaded"], (result["problems"], result.get("run", {}).get("stderr", "")[-2000:])
    assert result["live_sessions"][result["thread"]]["host"] == "codex"
    assert result["thread"] not in result["sessions"], "SessionEnd unregisters the session it ends"
    starts = [line for line in result["trace"] if line.get("hook") == "session_start"]
    assert starts and starts[0]["event"] == "SessionStart", result["trace"]
    pre_tool = [line for line in result["trace"] if line.get("hook") == "pre_tool_use"]
    assert result["shell_sent"], (result["tools"], result["requests"])
    assert pre_tool and not any(line.get("fail_open") for line in pre_tool), (result["trace"],
                                                                              result["run"]["stdout"][-3000:])


HEADLINE = "hc s03 main gaia write"


def _main_gaia_write(package: Path) -> str:
    return (f"{package / 'bin' / 'gaia'} notifications add --kind reminder --at 2099-01-01T09:00 "
            f"--headline '{HEADLINE}' --caller main")


@pytest.mark.skipif(sys.platform == "win32", reason="sandboxed writes on Windows are task 1427's (gaia-on-codex 13)")
def test_the_main_session_runs_the_installed_gaia_and_its_write_lands_under_the_sandbox(binary, tarball):
    result = _codex_load.check_tarball(tarball, binary=binary, shell_step=_main_gaia_write)

    assert result["loaded"] and result["shell_sent"], (result["problems"], result["tools"])
    assert HEADLINE in result["reminders"], (result["shell_outputs"], result["run"]["stdout"][-3000:])


def _drop_writable_roots(workspace: Path) -> None:
    config = workspace / ".codex" / "config.toml"
    kept = [line for line in config.read_text(encoding="utf-8").splitlines() if not line.startswith("writable_roots")]
    config.write_text("\n".join(kept) + "\n", encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="sandboxed writes on Windows are task 1427's (gaia-on-codex 13)")
def test_without_the_installed_writable_root_the_sandbox_refuses_that_write(binary, tarball):
    result = _codex_load.check_tarball(tarball, binary=binary, shell_step=_main_gaia_write,
                                       prepare=_drop_writable_roots)

    assert result["shell_sent"] and HEADLINE not in result["reminders"], result["shell_outputs"]


def _unregister_hooks(workspace: Path) -> None:
    (workspace / ".codex" / "hooks.json").unlink()


def test_with_hooks_unregistered_the_load_check_fails(binary, tarball):
    result = _codex_load.check_tarball(tarball, binary=binary, prepare=_unregister_hooks)

    assert not result["loaded"], result
    assert result["thread"] and not result["trace"], result
    assert any("no host-codex row" in problem for problem in result["problems"]), result["problems"]
