"""SessionStart points every shell sourcing the session env file at one tmp folder under Gaia's data dir."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(REPO_ROOT / "hooks"), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.session.session_tmpdir import bash_path, export_session_cli, export_session_tmpdir

PROBE = "import os, tempfile; print(os.environ['TMPDIR']); print(tempfile.gettempdir())"


@pytest.fixture
def inherited(tmp_path, monkeypatch):
    """A TMPDIR the hook process inherited, which the exported folder must not follow."""
    folder = tmp_path / "inherited"
    folder.mkdir()
    monkeypatch.setenv("TMPDIR", str(folder))
    return folder


def _sourced_shell(env_file: Path) -> tuple:
    script = f". {shlex.quote(str(env_file))}; {shlex.quote(sys.executable)} -c {shlex.quote(PROBE)}"
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         env={**os.environ, "TMPDIR": "/tmp"})
    assert run.returncode == 0, run.stderr
    exported, used = run.stdout.strip().splitlines()
    return Path(exported), Path(used)


def _tmpdir_lines(env_file: Path) -> list:
    return [line for line in env_file.read_text().splitlines() if line.startswith("export TMPDIR=")]


def test_env_file_points_the_session_shell_at_its_folder_under_the_data_dir(tmp_path, monkeypatch, inherited):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    env_file = tmp_path / "sessionstart-hook-0.sh"

    folder = export_session_tmpdir(str(env_file), "sess-one")

    exported, used = _sourced_shell(env_file)
    assert exported == folder
    assert folder.parent == (tmp_path / "data").resolve() / "tmp"
    assert used == folder
    assert inherited not in folder.parents


def test_without_a_data_dir_override_the_folder_is_under_the_home_data_dir(tmp_path, monkeypatch, inherited):
    monkeypatch.delenv("GAIA_DATA_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    env_file = tmp_path / "env.sh"

    folder = export_session_tmpdir(str(env_file), "sess-one")

    assert folder.parent == tmp_path / "home" / ".gaia" / "tmp"
    assert _sourced_shell(env_file)[1] == folder


def test_rerun_on_resume_or_compact_leaves_one_effective_line(tmp_path, monkeypatch, inherited):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    env_file = tmp_path / "env.sh"
    env_file.write_text("export OTHER=kept\n")

    first = export_session_tmpdir(str(env_file), "sess-one")
    again = export_session_tmpdir(str(env_file), "sess-one")

    assert first == again
    assert len(_tmpdir_lines(env_file)) == 1
    assert "export OTHER=kept" in env_file.read_text().splitlines()
    assert _sourced_shell(env_file)[0] == first


def test_each_session_gets_its_own_folder(tmp_path, monkeypatch, inherited):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))

    one = export_session_tmpdir(str(tmp_path / "one.sh"), "sess-one")
    two = export_session_tmpdir(str(tmp_path / "two.sh"), "sess-two")

    assert one != two and one.parent == two.parent


@pytest.mark.parametrize("env_file", [None, ""])
def test_without_an_env_file_nothing_is_written_and_nothing_fails(tmp_path, monkeypatch, env_file):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))

    assert export_session_tmpdir(env_file, "sess-one") is None
    assert not (tmp_path / "data" / "tmp").exists()


def test_a_bare_gaia_in_the_session_shell_runs_this_install_cli_and_not_a_shared_one(tmp_path):
    install_bin, shared_bin = tmp_path / "install" / "bin", tmp_path / "shared-bin"
    for folder in (install_bin, shared_bin):
        folder.mkdir(parents=True)
        (folder / "gaia").write_text("#!/bin/sh\n")
        (folder / "gaia").chmod(0o755)
    env_file = tmp_path / "env.sh"

    export_session_cli(str(env_file), install_bin)
    export_session_cli(str(env_file), install_bin)

    script = f". {shlex.quote(str(env_file))}; command -v gaia"
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{shared_bin}:/usr/bin:/bin"})
    assert run.stdout.strip() == str(install_bin / "gaia")
    assert len([line for line in env_file.read_text().splitlines() if line.startswith("export PATH=")]) == 1


@pytest.mark.parametrize("directory, entry", [
    (r"C:\Users\user\ws\node_modules\@jaguilar87\gaia\bin", "/c/Users/user/ws/node_modules/@jaguilar87/gaia/bin"),
    (r"D:\Program Files\gaia\bin", "/d/Program Files/gaia/bin"),
    (r"\\server\share\gaia\bin", "//server/share/gaia/bin"),
])
def test_a_windows_bin_folder_is_written_as_one_git_bash_path_entry(directory, entry):
    assert bash_path(directory, windows=True) == entry


def test_a_windows_export_line_keeps_the_entry_whole_before_the_colon(tmp_path):
    install_bin = tmp_path / "install" / "bin"
    install_bin.mkdir(parents=True)
    (install_bin / "gaia").write_text("")
    env_file = tmp_path / "env.sh"

    assert export_session_cli(str(env_file), install_bin, windows=True)
    assert env_file.read_text() == f'export PATH={shlex.quote(install_bin.as_posix())}:"$PATH"\n'
