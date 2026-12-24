"""bin/validate-sandbox.sh, run against stub npm and gaia, keeps the caller's host session out of its sandbox and leaves no folder behind."""

import os
import subprocess
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "validate-sandbox.sh"
_SESSION_VARS = ("GAIA_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def test_the_sandbox_gaia_install_sees_no_host_session(tmp_path):
    """A release check from a host session passes its install gate: the sandbox's `gaia install` sees no session id."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    probe = tmp_path / "probe"
    _stub(stubs / "npm", "exit 0\n")
    reads = "|".join(f"${{{name}-unset}}" for name in _SESSION_VARS)
    _stub(stubs / "gaia", f'printf "%s|{reads}" "$1" > "{probe}"\nexit 3\n')
    tarball = tmp_path / "gaia.tgz"
    tarball.write_bytes(b"")
    sandboxes = tmp_path / "sandboxes"
    sandboxes.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("GAIA_DB", "GAIA_DATA_DIR", "VIRTUAL_ENV")}
    env.update({name: "parent-session" for name in _SESSION_VARS})
    # A virtualenv's python3 answers `-m site --user-base` with exit 1, which the script reads as a failure.
    path = [p for p in os.environ["PATH"].split(os.pathsep) if not (Path(p).parent / "pyvenv.cfg").exists()]
    env.update(PATH=os.pathsep.join([str(stubs), *path]), TMPDIR=str(sandboxes))

    result = subprocess.run(
        ["bash", str(_SCRIPT), "--tarball", str(tarball), "--target", "sandbox"],
        env=env, capture_output=True, text=True, timeout=300,
    )

    assert result.returncode == 3, result.stdout + result.stderr
    assert probe.read_text() == "install|unset|unset|unset"
    assert list(sandboxes.iterdir()) == []
