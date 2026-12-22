"""codex_launch.ps1 on Windows: the hook gets the recorded Python's whole path and the event's exact bytes."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROBE = ("import json, os, sys\n"
         "data = sys.stdin.buffer.read()\n"
         "print(json.dumps({'python': os.environ.get('GAIA_PYTHON'), 'stdin': data.hex(), 'ran': sys.executable}))\n")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="codex_launch.ps1 runs in Windows PowerShell")


@pytest.fixture
def package(tmp_path):
    """A package folder and a Python, each at a path that holds a space."""
    hooks = tmp_path / "gaia package" / "hooks"
    hooks.mkdir(parents=True)
    shutil.copy(ROOT / "hooks" / "codex_launch.ps1", hooks)
    (hooks / "probe.py").write_text(PROBE, encoding="utf-8")
    venv.create(tmp_path / "some python", with_pip=False)
    return hooks, tmp_path / "some python" / "Scripts" / "python.exe"


def launch(package, code_page: str) -> dict:
    hooks, python = package
    shell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    line = (f'chcp {code_page} >nul & {shell} -NoProfile -NonInteractive -ExecutionPolicy Bypass '
            f'-File "{hooks / "codex_launch.ps1"}" SessionStart hooks/probe.py "{python}"')
    done = subprocess.run(f'cmd.exe /d /s /c "{line}"', input=b'{"a": "\xc3\xa9"}', capture_output=True,
                          timeout=120, check=False, creationflags=subprocess.CREATE_NEW_CONSOLE)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@windows_only
@pytest.mark.parametrize("code_page", ["437", "65001"])
def test_the_hook_gets_the_whole_recorded_path_and_the_exact_bytes(package, code_page):
    seen = launch(package, code_page)

    assert seen["python"] == str(package[1])
    assert Path(seen["ran"]) == package[1]
    assert bytes.fromhex(seen["stdin"]) == b'{"a": "\xc3\xa9"}'


@pytest.mark.parametrize("script", [
    pytest.param(path, id=path) for path in subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "*.ps1"], capture_output=True, text=True, check=False).stdout.split()])
def test_no_powershell_script_assigns_over_a_typed_parameter(script):
    """PowerShell names ignore case, so ``$python = @(...)`` coerces into ``param([string]$Python)``."""
    text = (ROOT / script).read_text(encoding="utf-8")
    parameters = re.search(r"(?m)^param\((.*)\)", text)[1]
    typed = {name.lower() for name in re.findall(r"\]\s*\$(\w+)", parameters)}
    assigned = {name.lower() for name in re.findall(r"(?m)^\s*\$(\w+)\s*=[^=]", text)}

    assert not typed & assigned
