"""A live memory row named in open_gaps closes with a correction or a confirmation the orchestrator decides."""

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
BODY = "Read in the config loader."

NAMED_IN_A_GAP = {
    "positive-control": f"{ROW} is wrong: the model is chosen in router.py.",
    "negation-not-stale": f"{ROW} is not stale.",
    "negation-not-wrong": f"{ROW} is not wrong; it matches router.py.",
    "slug-only-quote": f"Read {ROW} first. The model cache under config/ is stale and was not refreshed.",
    "slug-quoted-no-judgment": f"Searched memory for {ROW}; the router file is outdated in the docs folder.",
    "confirmed-correct": f"{ROW} was re-read against router.py and is confirmed correct; nothing in it is outdated.",
    "no-contradiction": f"No contradiction found between {ROW} and the code.",
    "real-42831": (f"Memory row {ROW} says all calls go through LiteLLM; the Claude Agent SDK flows "
                   "(agent-flow authoring assistant, diagnostics assistant, incident RCA) do not: "
                   "packages/backend/claude-agent/src/agent-env.ts:9-16. Row should be corrected."),
    "real-42834": (f"Memory row {ROW} says three flows run on the SDK; the code shows four call sites "
                   "(drafter.ts:219). Correction left to the orchestrator; no memory_delta written."),
    "real-a758-premise": (f"The premise row {ROW} states three things these reads refute: "
                          "context project not opened until day 3; pool c4-standard-16 only in contracts."),
    "slug-quoted-same-sentence": f"Searched memory for {ROW} and found the router file outdated in the docs folder.",
    "confirmed-correct-same-sentence": f"{ROW} was re-read against router.py, confirmed correct and not outdated.",
    "confirmed-correct-no-wrongword": f"{ROW} was re-read against router.py and is confirmed correct.",
    "slug-in-command-quote": f"Ran `gaia memory show {ROW}`; the cache it points at is stale.",
    "negation-no-longer-true-not": f"{ROW} is still accurate and was not contradicted by the router.",
    "hedged-possible": f"{ROW} may be wrong but I could not check.",
    "ref-form": f"memory:me/{ROW} names a config file that no longer exists.",
}
CLOSE_CLEAN = {
    "description-only-no-slug": ("The row about model selection is wrong: router.py decides.", None),
    "prose-negation": (None, f"I checked {ROW} against router.py and it is not stale."),
    "prose-calls-it-wrong": (None, f"{ROW} is wrong: router.py decides."),
    "unknown-slug": ("atom_no_such_row_anywhere is wrong.", None),
}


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
                 "--body", BODY, "--project-ref", GAIA, "--workspace", "me") == 0


def _turn(gap, prose=None) -> str:
    from gaia.contract.drafts import save_draft
    from gaia.store import writer

    agent = "a" + uuid.uuid4().hex[:16]
    contract_id = f"{agent}.{uuid.uuid4().hex[:12]}"
    dispatch = f"toolu-dispatch-{uuid.uuid4().hex[:8]}"
    writer.insert_dispatched_handoff(contract_id, agent, "me", agent_name="developer",
                                     dispatch_tool_use_id=dispatch, dispatch_prompt="project=gaia",
                                     dispatch_project="gaia")
    writer.bind_harness_child_session(dispatch, agent)
    draft = {
        "agent_status": {"agent_state": "BLOCKED", "agent_id": agent, "pending_steps": [],
                         "next_action": "decide"},
        "evidence_report": {"patterns_checked": [], "files_checked": [], "commands_run": [],
                            "key_outputs": [], "verbatim_outputs": [], "cross_layer_impacts": [],
                            "open_gaps": [gap] if gap else [], "verification": {"type": "none"}},
        "conclusion": "read the model router",
    }
    if prose:
        draft["report_prose"] = prose
    save_draft(contract_id, draft)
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


def _refused_row(capsys, contract_id: str) -> dict:
    code, refused = _finalize(capsys, contract_id)
    assert (code, refused["status"], refused["reason"]) == (1, "rejected", "memory_row_unanswered")
    (row,) = refused["rows"]
    for command in row["commands"].values():
        assert command in refused["error"]
    return row


@pytest.mark.parametrize("gap", NAMED_IN_A_GAP.values(), ids=NAMED_IN_A_GAP.keys())
def test_a_live_row_named_in_a_gap_needs_an_answer_whatever_the_wording(store, capsys, gap):
    row = _refused_row(capsys, _turn(gap))

    assert (row["slug"], row["workspace"]) == (ROW, "me")
    correction, confirmation = row["entries"]["correction"], row["entries"]["confirmation"]
    assert (correction["operation"], correction["append"]["correction"]) == ("append", True)
    assert confirmation["operation"] == "confirm"
    assert {correction["append"]["slug"], confirmation["confirm"]["slug"]} == {ROW}


@pytest.mark.parametrize("gap, prose", CLOSE_CLEAN.values(), ids=CLOSE_CLEAN.keys())
def test_no_live_row_named_in_a_gap_triggers_nothing(store, capsys, gap, prose):
    code, closed = _finalize(capsys, _turn(gap, prose))

    assert (code, closed["status"]) == (0, "finalized")


def _answer(contract_id: str, row: dict, kind: str, body: str) -> int:
    entry = row["entries"][kind]
    entry[entry["operation"]]["body"] = body
    return _gaia("contract", "add", "--draft-id", contract_id, "memory_delta.proposals", json.dumps(entry))


@pytest.mark.parametrize("kind, body, after", [
    ("correction", "Models are chosen in router.py; config/models.yaml is gone.",
     f"{BODY}\n\nCorrection: Models are chosen in router.py; config/models.yaml is gone."),
    ("confirmation", "Re-read against router.py: it still loads config/models.yaml.", BODY),
], ids=["correction", "confirmation"])
def test_each_answer_closes_clean_and_waits_for_the_orchestrator(store, capsys, kind, body, after):
    from gaia.store.proposals import list_proposals
    from modules.agents.proposal_notices import proposal_notice

    contract_id = _turn(NAMED_IN_A_GAP["real-42831"])
    row = _refused_row(capsys, contract_id)
    assert _gaia(*shlex.split(row["commands"][kind])[1:]) == 1
    assert _answer(contract_id, row, kind, body) == 0

    code, closed = _finalize(capsys, contract_id)
    assert (code, closed["status"], closed.get("warnings")) == (0, "finalized", None)
    (proposal,) = list_proposals(contract_id=contract_id)
    notice = proposal_notice({}, contract_id=contract_id, dispatch_project=DISPATCH_PROJECT)
    (line,) = [text for text in notice.splitlines() if text.lstrip().startswith(f"#{proposal['id']} ")]
    assert (f"correction to {ROW}" if kind == "correction" else f"{ROW} holds") in line
    assert _body(ROW) == BODY

    assert _gaia("contract", "proposals", "accept", str(proposal["id"])) == 0
    assert _body(ROW) == after
    assert list_proposals(contract_id=contract_id) == []
