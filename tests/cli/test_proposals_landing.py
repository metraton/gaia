"""Every proposal of a closed contract lands or is dismissed by the orchestrator alone, one command each or one per contract."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks"), str(_ROOT / "bin")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

AGENT = "a" + "5" * 16
GAIA = "github.com/org/gaia"
DISPATCH_PROJECT = "gaia (/repos/gaia)"
HOST_WORKSPACE = "_gaia_host"
EXISTING = "thread_landing_existing"
GAP = "the release smoke on a marketplace install was never run"
MEASURED = {"operation": "create", "create": {
    "slug": "atom_landing_latency", "type": "atom", "kind": "fact",
    "description": "Measured: the hook answers in 40 ms.", "body": "Sampled over 20 calls.",
    "measured_at": "2026-12-10", "method": "time gaia doctor, 20 runs"}}
APPEND = {"operation": "append",
          "append": {"slug": EXISTING, "body": "2026-12-11: seen again on the dev build."}}
OWNER_GAIA = {"operation": "create", "create": {
    "slug": "feedback_landing_gate_defect", "type": "feedback", "kind": "defect",
    "initiative": "gaia_system", "description": "Defect: the gate misreads a quoted command.",
    "body": "Seen once while landing proposals."}}


def _gaia(*argv: str) -> int:
    from cli import contract, memory

    parser = argparse.ArgumentParser(prog="gaia")
    groups = parser.add_subparsers(dest="subcommand")
    contract.register(groups)
    memory.register(groups)
    args = parser.parse_args(list(argv))
    return args.func(args)


def _rows(sql: str, *params) -> list:
    from gaia.store.writer import _connect

    con = _connect()
    try:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute(sql, params)]
    finally:
        con.close()


def _memory(name: str):
    rows = _rows("SELECT * FROM memory WHERE name = ? AND deleted_at IS NULL", name)
    return rows[0] if rows else None


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for key in ("GAIA_DB", "GAIA_DISPATCH_AGENT", "GAIA_WORKSPACE", "GAIA_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    from gaia.store.writer import _connect

    con = _connect()
    try:
        con.execute("INSERT OR IGNORE INTO workspaces (name, identity) VALUES ('me', 'me')")
        con.execute("INSERT INTO projects (workspace, name, path, project_identity) "
                    "VALUES ('me', 'gaia', '/repos/gaia', ?)", (GAIA,))
        con.commit()
    finally:
        con.close()
    assert _gaia("memory", "add", "--name", EXISTING, "--type", "project", "--kind", "pending",
                 "--class", "thread", "--status", "open", "--description", "Pending: the landing thread.",
                 "--body", "First sighting.", "--project-ref", GAIA, "--workspace", "me") == 0


def _close(token: str, *, proposals=(), gaps=(), project=DISPATCH_PROJECT) -> str:
    from gaia.store.writer import finalize_agent_contract_handoff, insert_dispatched_handoff

    contract_id = f"{AGENT}.{token}"
    envelope = {
        "agent_status": {"agent_state": "COMPLETE", "agent_id": AGENT,
                         "pending_steps": [], "next_action": "done"},
        "evidence_report": {"open_gaps": list(gaps)},
        "memory_delta": {"version": 1, "proposals": list(proposals)},
    }
    insert_dispatched_handoff(contract_id, AGENT, "me", dispatch_project=project)
    finalize_agent_contract_handoff(
        contract_id=contract_id, agent_id=AGENT, workspace="me", agent_state="COMPLETE",
        raw_handoff_json=json.dumps(envelope))
    return contract_id


def _carrier() -> str:
    _close("00000000000a", gaps=[GAP])
    return _close("00000000000b", proposals=[MEASURED, APPEND, OWNER_GAIA], gaps=[GAP])


def _proposals(contract_id: str) -> list:
    from gaia.store.proposals import list_proposals

    return list_proposals(status=None, contract_id=contract_id)


def _statuses(contract_id: str) -> list:
    return [proposal["status"] for proposal in _proposals(contract_id)]


@pytest.mark.parametrize("one_command", [True, False], ids=["per-contract", "per-proposal"])
def test_every_proposal_of_a_closed_contract_lands(store, one_command):
    contract = _carrier()
    proposals = _proposals(contract)
    assert [p["kind"] for p in proposals] == ["memory", "memory", "memory", "thread"]

    if one_command:
        assert _gaia("contract", "proposals", "accept", "--contract-id", contract) == 0
    else:
        for proposal in proposals:
            assert _gaia("contract", "proposals", "accept", str(proposal["id"])) == 0

    assert _statuses(contract) == ["accepted"] * 4
    fact = _memory("atom_landing_latency")
    assert (fact["measured_at"], fact["method"], fact["project_ref"]) == (
        "2026-12-10", "time gaia doctor, 20 runs", GAIA)
    assert _memory(EXISTING)["body"].endswith(APPEND["append"]["body"])
    defect = _memory("feedback_landing_gate_defect")
    assert (defect["workspace"], defect["project_ref"]) == (HOST_WORKSPACE, None)
    threads = _rows("SELECT kind, status, project_ref FROM memory WHERE class = 'thread' "
                    "AND name != ? AND instr(body, ?) > 0", EXISTING, GAP)
    assert threads == [{"kind": "pending", "status": "open", "project_ref": GAIA}]


OWED = {"operation": "create", "create": {
    "slug": "project_landing_owed_smoke", "type": "project", "kind": "pending",
    "description": "Pending: run the marketplace smoke.", "body": "Owed since the landing test."}}


def _write_owed_work(via: str, class_: str | None) -> None:
    rows = [{**p, "create": {**p["create"], **({"class": class_} if class_ else {})}}
            for p in (OWNER_GAIA, OWED)]
    if via == "proposals accept":
        contract = _close("0000000000e0", proposals=rows)
        assert _gaia("contract", "proposals", "accept", "--contract-id", contract) == 0
        return
    for row in (p["create"] for p in rows):
        scope = (["--initiative", row["initiative"]] if row.get("initiative")
                 else ["--project-ref", GAIA])
        assert _gaia("memory", "add", "--name", row["slug"], "--type", row["type"],
                     "--kind", row["kind"], "--description", row["description"],
                     "--body", row["body"], *(["--class", class_] if class_ else []),
                     *scope, "--workspace", "me") == 0


def _worklist(capsys, initiative: str) -> set:
    capsys.readouterr()
    assert _gaia("memory", "get-relevant", "--initiative", initiative, "--json") == 0
    return {item["name"] for item in json.loads(capsys.readouterr().out)["items"]}


@pytest.mark.parametrize("via", ["memory add", "proposals accept"])
def test_a_defect_and_a_pending_written_with_no_class_are_born_open_threads(store, capsys, via):
    _write_owed_work(via, class_=None)

    for name, initiative in (("feedback_landing_gate_defect", "gaia_system"),
                             ("project_landing_owed_smoke", "gaia")):
        row = _memory(name)
        assert (row["class"], row["status"]) == ("thread", "open")
        assert name in _worklist(capsys, initiative)


@pytest.mark.parametrize("via", ["memory add", "proposals accept"])
def test_an_explicit_class_on_owed_work_still_wins(store, capsys, via):
    _write_owed_work(via, class_="log")

    for name, initiative in (("feedback_landing_gate_defect", "gaia_system"),
                             ("project_landing_owed_smoke", "gaia")):
        row = _memory(name)
        assert (row["class"], row["status"]) == ("log", None)
        assert name not in _worklist(capsys, initiative)


def test_an_owner_gaia_proposal_of_a_projectless_contract_lands_with_no_scope(store):
    contract = _close("0000000000c0", proposals=[OWNER_GAIA], project=None)
    (proposal,) = _proposals(contract)
    assert proposal["project"] is None

    assert _gaia("contract", "proposals", "accept", str(proposal["id"])) == 0

    assert _memory("feedback_landing_gate_defect")["workspace"] == HOST_WORKSPACE


def test_a_reclassify_and_a_link_land_on_the_row_they_name(store):
    assert _gaia("memory", "add", "--name", "decision_landing_done", "--type", "decision",
                 "--kind", "decision", "--description", "Decision: the landing is done.",
                 "--body", "Closed in the landing test.", "--project-ref", GAIA,
                 "--workspace", "me") == 0
    contract = _close("0000000000d0", proposals=[
        {"operation": "link", "link": {
            "slug": EXISTING, "to_slug": "decision_landing_done", "kind": "graduated_to"}},
        {"operation": "reclassify", "target": {"slug": EXISTING},
         "reclassify": {"status": "graduated"}},
    ])

    assert _gaia("contract", "proposals", "accept", "--contract-id", contract) == 0

    assert _memory(EXISTING)["status"] == "graduated"
    assert _rows("SELECT src_name, dst_name, kind FROM memory_links") == [
        {"src_name": EXISTING, "dst_name": "decision_landing_done", "kind": "graduated_to"}]


def test_one_dismiss_per_contract_decides_every_proposal_and_writes_nothing(store):
    contract = _carrier()

    assert _gaia("contract", "proposals", "dismiss", "--contract-id", contract,
                 "--reason", "already in the release notes") == 0

    assert {(p["status"], p["decision_note"]) for p in _proposals(contract)} == {
        ("dismissed", "already in the release notes")}
    assert _memory("atom_landing_latency") is None
    assert _memory(EXISTING)["body"] == "First sighting."


def test_the_notice_names_each_proposal_with_its_kind_and_the_verbs_that_decide_it(store):
    from modules.agents.proposal_notices import proposal_notice

    contract = _carrier()
    notice = proposal_notice({}, contract_id=contract, dispatch_project=DISPATCH_PROJECT)

    for proposal in _proposals(contract):
        (line,) = [text for text in notice.splitlines()
                   if text.lstrip().startswith(f"#{proposal['id']} {proposal['kind']} ")]
        assert f"`gaia contract proposals accept {proposal['id']}`" in line
    assert "atom_landing_latency" in notice and f"append {EXISTING}" in notice
    assert f"`gaia contract proposals accept --contract-id {contract}`" in notice
    assert "`gaia contract proposals dismiss <id>" in notice
    assert f"`gaia contract proposals dismiss --contract-id {contract}" in notice

    assert _gaia("contract", "proposals", "accept", "--contract-id", contract) == 0
    assert proposal_notice({}, contract_id=contract, dispatch_project=DISPATCH_PROJECT) == ""


@pytest.mark.parametrize("verb", ["accept", "dismiss"])
def test_a_subagent_is_refused_both_verbs_and_nothing_is_decided(store, monkeypatch, verb):
    from modules.security.subagent_memory_write_guard import is_proposal_decision_attempt

    contract = _carrier()
    first = _proposals(contract)[0]["id"]
    monkeypatch.setenv("GAIA_DISPATCH_AGENT", "developer")

    assert _gaia("contract", "proposals", verb, str(first)) == 1
    assert _gaia("contract", "proposals", verb, "--contract-id", contract) == 1

    assert _statuses(contract) == ["pending"] * 4
    assert _memory("atom_landing_latency") is None
    assert is_proposal_decision_attempt(f"gaia contract proposals {verb} --contract-id {contract}")
