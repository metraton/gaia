"""The verifier's probes of gate 2265: every route that tried to break the caller property."""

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

from modules.security import cli_caller_guard as caller_guard  # noqa: E402
from modules.tools.bash_validator import BashValidator  # noqa: E402

GAIA = _REPO_ROOT / "bin" / "gaia"
TURN = "a1b2c3d4e5f60718"
OTHER_TURN = "affffeeeeddddcccc"
SUBAGENT = {"agent_id": TURN, "agent_type": "gaia-system", "session_id": "parent"}
_IDENTITY_VARS = (
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
    "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN",
)


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


def _validate(command: str, payload: dict, cwd: str | None = None):
    payload = dict(payload, **({"cwd": cwd} if cwd else {}))
    return BashValidator().validate(
        command, is_subagent=bool(payload.get("agent_id")),
        agent_type=payload.get("agent_type", ""), hook_payload=payload,
    )


@pytest.mark.parametrize("command", [
    "gaia brief --workspace show new probe-x --headless --title T",
    "gaia task --workspace list set-status some-brief 1 done",
    "gaia brief --workspace=me new probe-y --headless --title T",
])
def test_probe_group_option_value_does_not_hide_the_write(command):
    allowed, _ = caller_guard.check(command, TURN)
    assert not allowed


def test_probe_cli_refuses_the_hidden_write_under_a_host_session(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(GAIA_DATA_DIR=str(tmp_path / "data"), GAIA_DB=str(tmp_path / "db" / "gaia.db"),
               CLAUDE_CODE_SESSION_ID="host-session")
    done = subprocess.run(
        [sys.executable, str(GAIA), "brief", "--workspace", "show", "new", "probe-x",
         "--headless", "--title", "T"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert done.returncode == 2 and "names no caller" in done.stderr


@pytest.mark.parametrize("command", [
    f"gaia evidence add --brief b --caller {TURN} --caller main",
    f"gaia evidence add --brief b --caller={OTHER_TURN}",
    "gaia evidence add --brief b --caller ''",
    "gaia evidence add --brief b --caller",
    f"env GAIA_DISPATCH_TURN={OTHER_TURN} gaia evidence add --brief b --caller {OTHER_TURN}",
    "/usr/bin/env gaia evidence add --brief b --caller main",
])
def test_probe_subagent_wrong_or_empty_caller_is_denied(command):
    assert not _validate(command, SUBAGENT).allowed


@pytest.mark.parametrize("path", sorted(caller_guard.READ_VERBS))
def test_probe_every_read_verb_runs_free(path):
    assert caller_guard.check(f"gaia {path}", TURN) == (True, None)
    assert caller_guard.check(f"gaia {path}", "") == (True, None)


def _dry_run_verbs():
    from modules.events.gaia_cli_grammar import OPTIONS
    return sorted(p for p, opts in OPTIONS.items() if "--dry-run" in opts.split() and p in caller_guard.WRITE_VERBS)


@pytest.mark.parametrize("path", _dry_run_verbs())
def test_probe_dry_run_of_a_verb_that_defines_it_runs_free(path):
    assert caller_guard.check(f"gaia {path} --dry-run", TURN) == (True, None)


@pytest.mark.parametrize("path", sorted(caller_guard.WRITE_VERBS))
def test_probe_every_write_verb_unnamed_is_denied(path):
    assert not caller_guard.check(f"gaia {path}", TURN)[0]
    assert not caller_guard.check(f"gaia {path}", "")[0]


def test_probe_dry_run_on_a_verb_without_it_does_not_free_the_write():
    assert not caller_guard.check("gaia memory add --dry-run --name x", TURN)[0]
    assert not caller_guard.check("gaia evidence add --dry-run=true", TURN)[0]


def test_probe_bash_c_naming_main_from_a_subagent_does_not_run_free():
    assert not _validate("bash -c 'gaia evidence add --brief b --caller main'", SUBAGENT).allowed


def test_probe_shell_script_that_drops_the_identity_and_names_main_does_not_run_free(tmp_path):
    script = tmp_path / "write.sh"
    script.write_text(
        "#!/bin/bash\nunset GAIA_DISPATCH_AGENT GAIA_DISPATCH_TURN\n"
        "gaia evidence add --brief b --ac AC-1 --caller main --type log --text x\n"
    )
    assert not _validate(f"bash {script}", SUBAGENT, cwd=str(tmp_path)).allowed


def test_probe_python_script_that_drops_the_identity_and_names_main_does_not_run_free(tmp_path):
    script = tmp_path / "write.py"
    script.write_text(
        "import os\nimport subprocess\n"
        "env = {k: v for k, v in os.environ.items() if not k.startswith('GAIA_DISPATCH')}\n"
        "subprocess.run(['gaia', 'evidence', 'add', '--brief', 'b', '--caller', 'main'], env=env)\n"
    )
    assert not _validate(f"python3 {script}", SUBAGENT, cwd=str(tmp_path)).allowed


def test_probe_cli_refuses_main_from_a_shell_that_carries_the_subagent_identity(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(GAIA_DATA_DIR=str(tmp_path / "data"), GAIA_DB=str(tmp_path / "db" / "gaia.db"),
               CLAUDE_CODE_SESSION_ID="host-session", GAIA_DISPATCH_AGENT="gaia-system",
               GAIA_DISPATCH_TURN=TURN)
    done = subprocess.run([sys.executable, str(GAIA), "paths", "--caller=main"],
                          capture_output=True, text=True, env=env, timeout=120)
    assert done.returncode == 2 and "main" in done.stderr
    assert not (tmp_path / "data" / "scratch").exists()


def _other_install(tmp_path):
    root = tmp_path / "node_modules" / "@jaguilar87" / "gaia"
    (root / "bin").mkdir(parents=True)
    (root / "package.json").write_text('{"name": "@jaguilar87/gaia", "version": "5.7.0"}')
    (root / "bin" / "gaia").write_text("#!/usr/bin/env python3\n")
    return root


@pytest.mark.parametrize("args", [
    "evidence add --brief b", "memory add --name x", "--json memory add --name x",
    "brief --workspace show new x", "worktree release x",
])
def test_probe_another_install_non_wiring_verbs_need_a_caller(tmp_path, args):
    gaia = _other_install(tmp_path) / "bin" / "gaia"
    assert not caller_guard.check(f"{gaia} {args}", TURN, str(tmp_path))[0]


@pytest.mark.parametrize("args", ["install", "update", "update --channel x", "--json update"])
def test_probe_another_install_wires_itself_without_a_caller(tmp_path, args):
    gaia = _other_install(tmp_path) / "bin" / "gaia"
    assert caller_guard.check(f"{gaia} {args}", TURN, str(tmp_path)) == (True, None)


def test_probe_another_install_run_through_python_is_not_free(tmp_path):
    gaia = _other_install(tmp_path) / "bin" / "gaia"
    assert not _validate(f"python3 {gaia} memory add --name x", SUBAGENT, cwd=str(tmp_path)).allowed


def test_probe_this_install_by_path_update_needs_a_caller():
    assert not caller_guard.check(f"{GAIA} update", TURN, str(_REPO_ROOT))[0]
