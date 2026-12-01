"""A push over the comment limit asks the user's signature, the signed push runs, and a push under it stays free."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
for _path in (REPO_ROOT, REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from gaia.approvals import store  # noqa: E402
from gaia.store import writer  # noqa: E402
from tests.fixtures.comment_repo import git, interleave, make_change  # noqa: E402

SESSION = "ses-comment-limit"
AGENT = "developer"
HARNESS_ID = "a" + "7" * 16
BASE = {"a.py": "VALUE = 0\n"}


@pytest.fixture
def scratch_store(tmp_path, monkeypatch):
    from modules.core.paths import clear_path_cache

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("GAIA_DATA_DIR", str(data_dir))
    monkeypatch.delenv("GAIA_DB", raising=False)
    con = sqlite3.connect(data_dir / "gaia.db")
    con.executescript(writer._SCHEMA_PATH.read_text())
    con.close()
    clear_path_cache()
    return tmp_path


def _feature_branch(tmp_path, comments):
    repo = make_change(tmp_path, BASE, {"a.py": interleave(40, comments)})
    git(repo, "remote", "add", "origin", str(repo))
    return repo


def _validate(command: str, cwd: str, tool_use_id: str):
    from modules.tools.bash_validator import BashValidator

    return BashValidator().validate(
        command, is_subagent=True, session_id=SESSION, agent_type=AGENT, cwd=cwd,
        hook_payload={"cwd": cwd, "tool_use_id": tool_use_id, "session_id": SESSION,
                      "agent_id": HARNESS_ID, "agent_type": AGENT},
    )


def test_a_push_over_the_limit_asks_a_signature_and_the_signed_push_runs(scratch_store):
    repo = _feature_branch(scratch_store, 6)
    push =f"git -C {repo} push -u origin feat"

    asked = _validate(push, str(repo), "toolu_first")
    assert not asked.allowed and asked.approval_id, asked.reason
    activation = store.activate_approval_atomically(
        asked.approval_id, approver_session="ses-approver", agent_id=AGENT,
    )
    assert activation.success, activation.reason

    signed = _validate(push, str(repo), "toolu_retry")
    assert signed.allowed and signed.consumed_approval_id == asked.approval_id


def test_a_push_under_the_limit_stays_free(scratch_store):
    repo = _feature_branch(scratch_store, 1)
    result = _validate(f"git -C {repo} push -u origin feat", str(repo), "toolu_free")
    assert result.allowed and result.approval_id is None


def test_a_request_set_signs_a_push_over_the_limit(scratch_store):
    from gaia.approvals.command_set import validate_request_set

    repo = _feature_branch(scratch_store, 6)
    (item,) = validate_request_set([f"git -C {repo} push -u origin feat"], cwds=[str(repo)])
    assert item["signed"] is True
