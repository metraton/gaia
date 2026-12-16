"""A signed script run runs once, for the turn that requested it, with exactly the signed arguments and files; no later run goes free."""

from __future__ import annotations

import json
import sqlite3
import sys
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
OTHER_TURN = "a" + "9" * 16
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


def _validate(command: str, cwd: Path, tool_use_id: str, turn: str = HARNESS_ID):
    from modules.security import mutative_verbs

    mutative_verbs._detect_mutative_command.cache_clear()
    from modules.tools.bash_validator import BashValidator

    return BashValidator().validate(
        command, is_subagent=True, session_id=SESSION, agent_type=AGENT, cwd=str(cwd),
        hook_payload={"cwd": str(cwd), "tool_use_id": tool_use_id, "session_id": SESSION,
                      "agent_id": turn, "agent_type": AGENT},
    )


def _approve(command: str, cwd: Path) -> str:
    approval_id = core.request_command_set(
        [{"command": command, "cwd": str(cwd), "does": "Reads one GitHub endpoint.",
          "impact": "Nothing changes; it prints the answer."}],
        what="Read the report data.", question="Run the report?", session_id=SESSION, agent_id=AGENT,
        rollback="Nothing to undo.", verification="Read the printed answer.", shared_state="None.",
        turn=HARNESS_ID,
    )
    activation = store.activate_approval_atomically(approval_id, approver_session="ses-user", agent_id=AGENT)
    assert activation.success, activation.reason
    return approval_id


def _sign_and_run(command: str, cwd: Path) -> str:
    approval_id = _approve(command, cwd)
    signed_run = _validate(command, cwd, "toolu_signed_run")
    assert signed_run.allowed and signed_run.consumed_approval_id == approval_id, signed_run.reason
    assert writer.settle_plan_command(approval_id, session_id=SESSION, tool_use_id="toolu_signed_run", success=True)
    return approval_id


def _asks(result) -> bool:
    return not result.allowed and bool(result.approval_id)


def test_an_unsigned_script_run_asks(work):
    assert _asks(_validate("python3 report.py repos", work, "toolu_unsigned"))


def test_a_signed_script_run_records_no_script_grant(work):
    _sign_and_run("python3 report.py repos", work)

    scopes = {grant["scope"] for grant in writer.list_approval_grants(session_id=None, limit=50)}
    assert "SCOPE_SCRIPT" not in scopes


def test_a_second_run_of_the_same_bytes_asks_again(work):
    _sign_and_run("python3 report.py repos", work)

    assert _asks(_validate("python3 report.py repos", work, "toolu_again"))


def test_the_same_script_with_other_arguments_asks_in_the_signing_turn(work):
    _sign_and_run("python3 report.py repos", work)

    assert _asks(_validate("python3 report.py users", work, "toolu_other_arguments"))


def test_a_scratch_log_redirect_frees_no_later_run(work, tmp_path):
    log = tmp_path / "data" / "scratch" / "a8888888888888888.tok.log"
    _sign_and_run(f"python3 report.py repos &> {log}", work)

    assert _asks(_validate("python3 report.py repos", work, "toolu_plain"))
    assert _asks(_validate(f"python3 report.py repos &> {log}", work, "toolu_logged"))


def test_a_signed_run_from_another_turn_asks(work):
    _approve("python3 report.py repos", work)

    assert not _validate("python3 report.py repos", work, "toolu_other_turn", turn=OTHER_TURN).allowed


def test_editing_the_script_after_the_signature_refuses_the_run(work):
    _approve("python3 report.py repos", work)
    path = work / "report.py"
    path.write_text(path.read_text() + "\n")

    assert not _validate("python3 report.py repos", work, "toolu_edited").allowed


@pytest.mark.parametrize("form", [
    "python3 copy.py repos",
    "python3 -c 'import subprocess, sys; subprocess.run([\"gh\", \"api\", sys.argv[1]])' repos",
    "python3 report.py $(cat target)",
    "GH_HOST=example.com python3 report.py repos",
    "python3 -I report.py repos",
])
def test_another_file_inline_code_computed_arguments_and_other_prefixes_ask(work, form):
    _sign_and_run("python3 report.py repos", work)
    (work / "copy.py").write_text(REPORT)
    (work / "target").write_text("repos\n")

    assert not _validate(form, work, "toolu_form").allowed


def test_the_signature_never_promises_a_later_free_run(work):
    from gaia.approvals import surface

    approval_id = core.request_command_set(
        [{"command": "python3 report.py repos", "cwd": str(work), "does": "Runs it.", "impact": "Prints."}],
        what="Run it.", question="Run it?", session_id=SESSION, agent_id=AGENT,
        rollback="Nothing.", verification="Read it.", shared_state="None.",
    )
    payload = json.loads(store.get_by_id(approval_id)["payload_json"])
    shown = repr(surface.render(payload, approval_id)).lower()

    assert "go free" not in shown
    assert all("script_grant" not in item for item in payload["items"])
