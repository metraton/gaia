"""A turn that names a live memory row as wrong closes with a correction the orchestrator decides, not an open gap alone."""

from __future__ import annotations

import argparse
import json
import shlex
import sqlite3
import sys
import uuid
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "bin")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

GAIA = "github.com/org/gaia"
DISPATCH_PROJECT = "gaia (/repos/gaia)"
ROW = "atom_correction_model_route"
WRONG = f"{ROW} is wrong: the model is chosen in router.py, not in config/models.yaml."


def _gaia(*argv: str) -> int:
    from cli import contract, memory

    parser = argparse.ArgumentParser(prog="gaia")
    groups = parser.add_subparsers(dest="subcommand")
    contract.register(groups)
    memory.register(groups)
    args = parser.parse_args(list(argv))
    return args.func(args)


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_WORKSPACE", "me")
    for key in ("GAIA_DB", "GAIA_DISPATCH_AGENT", "GAIA_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("gaia.store.writer.is_harness_session_bound", lambda _session: True)
    from gaia.store.writer import _connect

    con = _connect()
    try:
        con.execute("INSERT OR IGNORE INTO workspaces (name, identity) VALUES ('me', 'me')")
        con.execute("INSERT INTO projects (workspace, name, path, project_identity) "
                    "VALUES ('me', 'gaia', '/repos/gaia', ?)", (GAIA,))
        con.commit()
    finally:
        con.close()
    assert _gaia("memory", "add", "--name", ROW, "--type", "atom", "--kind", "fact",
                 "--description", "Models are chosen in config/models.yaml.",
                 "--body", "Read in the config loader.", "--project-ref", GAIA, "--workspace", "me") == 0


def _turn(gap: str) -> str:
    from gaia.contract.drafts import save_draft
    from gaia.store import writer

    agent = "a" + uuid.uuid4().hex[:16]
    contract_id = f"{agent}.{uuid.uuid4().hex[:12]}"
    dispatch = f"toolu-dispatch-{uuid.uuid4().hex[:8]}"
    writer.insert_dispatched_handoff(contract_id, agent, "me", agent_name="developer",
                                     dispatch_tool_use_id=dispatch, dispatch_prompt="project=gaia",
                                     dispatch_project="gaia")
    writer.bind_harness_child_session(dispatch, agent)
    save_draft(contract_id, {
        "agent_status": {"agent_state": "BLOCKED", "agent_id": agent, "pending_steps": [],
                         "next_action": "decide"},
        "evidence_report": {"patterns_checked": [], "files_checked": [], "commands_run": [],
                            "key_outputs": [], "verbatim_outputs": [], "cross_layer_impacts": [],
                            "open_gaps": [gap], "verification": {"type": "none"}},
        "conclusion": "read the model router",
    })
    return contract_id


def _finalize(capsys, contract_id: str) -> tuple:
    capsys.readouterr()
    code = _gaia("contract", "finalize", "--draft-id", contract_id, "--json")
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def _body(name: str) -> str:
    from gaia.store.writer import _connect

    con = _connect()
    try:
        con.row_factory = sqlite3.Row
        return con.execute("SELECT body FROM memory WHERE name = ? AND deleted_at IS NULL",
                           (name,)).fetchone()["body"]
    finally:
        con.close()


def test_a_row_named_wrong_closes_as_a_correction_the_orchestrator_lands(store, capsys):
    from gaia.store.proposals import list_proposals
    from modules.agents.proposal_notices import proposal_notice

    contract_id = _turn(WRONG)

    code, refused = _finalize(capsys, contract_id)
    assert (code, refused["status"]) == (1, "rejected")
    (entry,) = refused["entries"]
    assert entry["operation"] != "create"
    assert (entry["append"]["slug"], entry["append"]["correction"]) == (ROW, True)
    command = shlex.join(["gaia", "contract", "add", "--draft-id", contract_id,
                          "memory_delta.proposals", json.dumps(entry)])
    assert command in refused["error"]

    assert _gaia(*shlex.split(command)[1:]) == 0
    code, closed = _finalize(capsys, contract_id)
    assert (code, closed["status"], closed.get("warnings")) == (0, "finalized", None)

    (proposal,) = list_proposals(contract_id=contract_id)
    notice = proposal_notice({}, contract_id=contract_id, dispatch_project=DISPATCH_PROJECT)
    (line,) = [text for text in notice.splitlines() if text.lstrip().startswith(f"#{proposal['id']} ")]
    assert f"correction to {ROW}" in line

    assert _gaia("contract", "proposals", "accept", str(proposal["id"])) == 0
    assert _body(ROW) == f"Read in the config loader.\n\nCorrection: {WRONG}"


@pytest.mark.parametrize("gap", [
    "the model cache under config/ is stale and was not refreshed",
    f"{ROW} was read and matches the router",
], ids=["no-memory-row", "row-named-not-wrong"])
def test_a_gap_that_names_no_row_as_wrong_triggers_nothing(store, capsys, gap):
    code, closed = _finalize(capsys, _turn(gap))

    assert (code, closed["status"]) == (0, "finalized")
