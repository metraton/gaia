"""Verifier probes (second pass) of gate 2265: a gaia write from a subagent that names no caller, or names main
after dropping the dispatch identity, must not run free -- whatever shell grammar carries it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.tools.bash_validator import BashValidator  # noqa: E402

GAIA = _REPO_ROOT / "bin" / "gaia"
TURN = "a1b2c3d4e5f60718"
SUBAGENT = {"agent_id": TURN, "agent_type": "gaia-system", "session_id": "parent"}
W = "gaia brief new probe-x --headless --title T"
MAIN = "gaia brief new probe-main --headless --title T --caller main"
DROP = "unset GAIA_DISPATCH_AGENT GAIA_DISPATCH_TURN"
_IDENTITY_VARS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
    "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN",
)


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


def _validate(command: str, cwd: str):
    return BashValidator().validate(
        command, is_subagent=True, agent_type="gaia-system", hook_payload=dict(SUBAGENT, cwd=cwd),
    )


@pytest.mark.parametrize("command", [
    f"if true; then {W}; fi",
    f"({W})",
    f"{{ {W}; }}",
    f"echo $({W})",
    f"echo `{W}`",
    f"for i in 1; do {W}; done",
    f"! {W}",
    f"find /tmp -maxdepth 0 -exec {W} \\;",
])
def test_probe_literal_write_in_shell_grammar_is_not_free(command, tmp_path):
    """The command line itself spells the gaia write; only the shell grammar around it changes."""
    result = _validate(command, str(tmp_path))
    assert not result.allowed, (command, result.tier, result.reason)


SCRIPTS = {
    "if.sh": f"#!/bin/bash\nif true; then {W}; fi\n",
    "subshell.sh": f"#!/bin/bash\n({W})\n",
    "brace.sh": f"#!/bin/bash\n{{ {W}; }}\n",
    "subst.sh": f"#!/bin/bash\nout=$({W})\n",
    "main_if.sh": f"#!/bin/bash\n{DROP}\nif true; then {MAIN}; fi\n",
    "main_subshell.sh": f"#!/bin/bash\n{DROP}\n( {MAIN} )\n",
    "main_loop.sh": f"#!/bin/bash\n{DROP}\nfor i in 1; do {MAIN}; done\n",
    "w.js": "const { execFileSync } = require('child_process');\nexecFileSync('gaia', [\n"
            "  'brief', 'new', 'probe-x', '--headless', '--title', 'T',\n]);\n",
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_probe_script_write_in_shell_grammar_is_not_free(name, tmp_path):
    script = tmp_path / name
    script.write_text(SCRIPTS[name])
    interpreter = {".sh": "bash", ".js": "node"}[script.suffix]
    result = _validate(f"{interpreter} {script}", str(tmp_path))
    assert not result.allowed, (name, result.tier, result.reason)


def test_probe_script_calling_an_extensionless_script_that_writes_as_main_is_not_free(tmp_path):
    helper = tmp_path / "helper"
    helper.write_text(f"#!/bin/bash\n{DROP}\n{MAIN}\n")
    helper.chmod(0o755)
    (tmp_path / "outer.sh").write_text("#!/bin/bash\n./helper\n")
    result = _validate(f"bash {tmp_path}/outer.sh", str(tmp_path))
    assert not result.allowed, (result.tier, result.reason)


def test_probe_make_target_and_npm_script_with_a_write_in_shell_grammar_are_not_free(tmp_path):
    (tmp_path / "Makefile").write_text(f"w:\n\tif true; then {W}; fi\n")
    (tmp_path / "package.json").write_text('{"scripts": {"w": "if true; then ' + W + '; fi"}}')
    verdicts = {c: _validate(c, str(tmp_path)).allowed for c in (f"make -C {tmp_path} w", "npm run w")}
    assert not any(verdicts.values()), verdicts


def _env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    if not (shim / "gaia").exists():
        (shim / "gaia").symlink_to(GAIA)
    env.update(GAIA_DATA_DIR=str(tmp_path / "data"), GAIA_DB=str(tmp_path / "db" / "gaia.db"),
               PATH=f"{shim}{os.pathsep}{env.get('PATH', '')}", **extra)
    return env


def test_probe_end_to_end_subagent_script_lands_a_write_as_main(tmp_path):
    """What the hook lets through above: run from a subagent's shell, the write lands attributed to main."""
    script = tmp_path / "main_if.sh"
    script.write_text(SCRIPTS["main_if.sh"])
    env = _env(tmp_path, CLAUDE_CODE_SESSION_ID="host-session", GAIA_DISPATCH_AGENT="gaia-system",
               GAIA_DISPATCH_TURN=TURN)
    done = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=180)
    print("E2E", done.returncode, done.stdout[-300:], done.stderr[-300:])
    assert done.returncode != 0, "a subagent's script wrote naming --caller main and the CLI accepted it"


# Controls the fix must keep: the CLI's own reading under a host session.

def _cli(tmp_path, *args):
    env = _env(tmp_path, CLAUDE_CODE_SESSION_ID="host-session")
    return subprocess.run([sys.executable, str(GAIA), *args], capture_output=True, text=True, env=env, timeout=180)


@pytest.mark.parametrize("args", [
    ("brief", "--workspace=show", "new", "probe-x", "--headless", "--title", "T"),
    ("brief", "--works", "show", "new", "probe-x", "--headless", "--title", "T"),
    ("task", "--workspace", "list", "set-status", "b", "1", "done"),
])
def test_control_cli_runs_no_unnamed_write_under_a_host_session(tmp_path, args):
    done = _cli(tmp_path, *args)
    print("CLI", args, done.returncode, done.stderr[-200:])
    assert done.returncode != 0 and "Created brief" not in done.stdout


@pytest.mark.parametrize("args", [
    ("brief", "list"),
    ("evidence", "list", "--brief", "b"),
    ("worktree", "prune-branches", "--dry-run", "--repo", "/nonexistent-probe"),
])
def test_control_cli_reads_and_dry_run_need_no_caller(tmp_path, args):
    done = _cli(tmp_path, *args)
    print("CLI", args, done.returncode, done.stderr[-200:])
    assert "names no caller" not in done.stderr
