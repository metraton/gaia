"""A script the user signed runs again free while its bytes, and the local files it names, are unchanged."""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
for _path in (REPO_ROOT, REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from gaia.approvals import core, store  # noqa: E402
from gaia.store import writer  # noqa: E402

SESSION = "ses-signed-script"
AGENT = "developer"
HARNESS_ID = "a" + "8" * 16
REPORT = 'import subprocess\nimport sys\n\nimport helper\n\nsubprocess.run(["gh", "api", sys.argv[1]], check=True)\n'
HELPER = 'NAME = "report"\n'


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A scratch store and a work directory holding report.py and the helper it imports."""
    from modules.core.paths import clear_path_cache
    from modules.security import mutative_verbs, tiers

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("GAIA_DATA_DIR", str(data_dir))
    monkeypatch.delenv("GAIA_DB", raising=False)
    con = sqlite3.connect(data_dir / "gaia.db")
    con.executescript(writer._SCHEMA_PATH.read_text())
    con.close()
    clear_path_cache()
    directory = tmp_path / "work"
    directory.mkdir()
    (directory / "report.py").write_text(REPORT)
    (directory / "helper.py").write_text(HELPER)
    for cache in (mutative_verbs.detect_mutative_command, mutative_verbs._detect_mutative_command,
                  tiers._classify_command_tier_cached):
        getattr(cache, "cache_clear", lambda: None)()
    return directory


def _validate(command: str, cwd: Path, tool_use_id: str):
    from modules.security import mutative_verbs

    mutative_verbs._detect_mutative_command.cache_clear()
    from modules.tools.bash_validator import BashValidator

    return BashValidator().validate(
        command, is_subagent=True, session_id=SESSION, agent_type=AGENT, cwd=str(cwd),
        hook_payload={"cwd": str(cwd), "tool_use_id": tool_use_id, "session_id": SESSION,
                      "agent_id": HARNESS_ID, "agent_type": AGENT},
    )


def _sign(command: str, cwd: Path) -> str:
    approval_id = core.request_command_set(
        [{"command": command, "cwd": str(cwd), "does": "Reads one GitHub endpoint.",
          "impact": "Nothing changes; it prints the answer."}],
        what="Read the report data.", question="Run the report?", session_id=SESSION, agent_id=AGENT,
        rollback="Nothing to undo.", verification="Read the printed answer.", shared_state="None.",
        turn=HARNESS_ID,
    )
    activation = store.activate_approval_atomically(approval_id, approver_session="ses-user", agent_id=AGENT)
    assert activation.success, activation.reason
    signed_run = _validate(command, cwd, "toolu_signed_run")
    assert signed_run.allowed and signed_run.consumed_approval_id == approval_id, signed_run.reason
    assert writer.settle_plan_command(approval_id, session_id=SESSION, tool_use_id="toolu_signed_run", success=True)
    return approval_id


def test_an_unsigned_script_run_asks(work):
    result = _validate("python3 report.py repos", work, "toolu_unsigned")
    assert not result.allowed and result.approval_id, result.reason


def test_a_signed_script_runs_again_free_while_its_bytes_are_unchanged(work):
    _sign("python3 report.py repos", work)

    again = _validate("python3 report.py repos", work, "toolu_again")
    other_arguments = _validate("python3 report.py users", work, "toolu_other_arguments")

    assert again.allowed, again.reason
    assert other_arguments.allowed, other_arguments.reason


def test_a_scratch_log_redirect_and_other_arguments_keep_the_grant(work, tmp_path):
    log = tmp_path / "data" / "scratch" / "a8888888888888888.tok.log"
    _sign(f"python3 report.py repos &> {log}", work)

    plain = _validate("python3 report.py users", work, "toolu_plain")
    logged = _validate(f"python3 report.py orgs &> {log}", work, "toolu_logged")

    assert plain.allowed, plain.reason
    assert logged.allowed, logged.reason


def test_a_redirect_outside_scratch_asks(work, tmp_path):
    _sign("python3 report.py repos", work)

    result = _validate(f"python3 report.py repos > {tmp_path / 'out.txt'}", work, "toolu_outside")
    assert not result.allowed and result.approval_id, result.reason


@pytest.mark.parametrize("edited", ["report.py", "helper.py"])
def test_editing_the_script_or_a_file_it_names_asks_again(work, edited):
    _sign("python3 report.py repos", work)
    path = work / edited
    path.write_text(path.read_text() + "\n")

    result = _validate("python3 report.py repos", work, "toolu_edited")
    assert not result.allowed and result.approval_id, result.reason


def test_another_script_with_the_same_bytes_asks(work):
    _sign("python3 report.py repos", work)
    (work / "copy.py").write_text(REPORT)

    result = _validate("python3 copy.py repos", work, "toolu_copy")
    assert not result.allowed and result.approval_id, result.reason


@pytest.mark.parametrize("form", [
    "python3 -c 'import subprocess, sys; subprocess.run([\"gh\", \"api\", sys.argv[1]])' repos",
    "python3 report.py $(cat target)",
    "GH_HOST=example.com python3 report.py repos",
    "python3 -I report.py repos",
])
def test_inline_code_computed_arguments_and_other_prefixes_still_ask(work, form):
    _sign("python3 report.py repos", work)
    (work / "target").write_text("repos\n")

    result = _validate(form, work, "toolu_form")
    assert not result.allowed, result.reason


@pytest.mark.parametrize("command,told", [("python3 report.py repos", True), ("git push origin main", False)])
def test_the_signature_says_only_a_script_run_is_signed_once(work, command, told):
    from gaia.approvals import surface

    approval_id = core.request_command_set(
        [{"command": command, "cwd": str(work), "does": "Runs it.", "impact": "Prints."}],
        what="Run it.", question="Run it?", session_id=SESSION, agent_id=AGENT,
        rollback="Nothing.", verification="Read it.", shared_state="None.",
    )
    shown = surface.render(json.loads(store.get_by_id(approval_id)["payload_json"]), approval_id)
    assert (surface.SCRIPT_GRANT_NOTE in repr(shown).lower()) is told


def test_the_script_grant_is_listed_and_revoking_it_asks_again(work):
    from bin.cli.approvals import cmd_list

    _sign("python3 report.py repos", work)
    out = io.StringIO()
    with redirect_stdout(out):
        assert cmd_list(argparse.Namespace(json=True, all_sessions=True, session=None)) == 0
    (script_grant,) = [g for g in json.loads(out.getvalue())["grants"] if g["scope"] == "SCOPE_SCRIPT"]
    assert script_grant["first_command"] == "python3 report.py repos"
    assert script_grant["grant_state"] == "PENDING"

    assert writer.revoke_approval_grant(script_grant["approval_id"])["status"] == "applied"
    result = _validate("python3 report.py repos", work, "toolu_revoked")
    assert not result.allowed and result.approval_id, result.reason
