"""Every caller is told the exact value its gaia writes must name.

A subagent's caller is the host's id for its turn, which differs from its
contract's agent_id, so it can only learn it from the kernel: the Claude Code
start stamps it as the harness id, and an OpenCode child is the Task call id
the plugin exports. The orchestrator learns its fixed value from its own text.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.conftest import copy_bootstrapped_db

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from gaia.agent_identity import MAIN_SESSION_CALLER  # noqa: E402
from modules.agents.dispatch_lifecycle import claim_dispatch_kernel  # noqa: E402
from modules.context.kernel_builder import build_cli_block, build_kernel_context  # noqa: E402
from tests.fixtures.agent_ids import valid_agent_id  # noqa: E402

HOST_TURN = "a0123456789abcdef"


@pytest.fixture()
def db(tmp_path, monkeypatch, bootstrapped_db_template):
    data = tmp_path / "data"
    db = copy_bootstrapped_db(bootstrapped_db_template, data / "gaia.db")
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    monkeypatch.setenv("GAIA_DB", str(db))
    return db


def _born(db: Path, call_id: str) -> dict:
    from gaia.store.writer import insert_dispatched_handoff, list_agent_contract_handoffs

    agent_id = valid_agent_id(f"caller-{call_id}")
    contract_id = f"{agent_id}.caller"
    insert_dispatched_handoff(
        contract_id=contract_id, agent_id=agent_id, workspace="me",
        session_id="parent-session", kind="task_execution", agent_name="gaia-system",
        dispatch_prompt_id=f"p-{call_id}", dispatch_tool_use_id=call_id, db_path=db,
    )
    return dict(list_agent_contract_handoffs(contract_id=contract_id, limit=1)[0])


def test_the_claude_code_start_names_the_host_turn_as_the_caller(db):
    _born(db, "toolu_caller")
    kernel = claim_dispatch_kernel(
        agent_name="gaia-system", dispatch_prompt_id=None, dispatch_description=None,
        host_agent_id=HOST_TURN, dispatch_tool_use_id="toolu_caller",
    )
    assert f"--caller {HOST_TURN}" in kernel


def test_an_opencode_child_names_its_task_call_as_the_caller(db):
    from adapters.opencode import OpenCodeAdapter

    row = _born(db, "call_child")
    assert "--caller call_child" in OpenCodeAdapter._child_kernel(row, "gaia-system")
    assert "--caller" not in build_kernel_context(row, agent_name="gaia-system")


def test_the_caller_survives_the_contract_only_cli_block():
    block = build_cli_block(contract_id="c.1", caller=HOST_TURN, contract_only=True)
    assert f"--caller {HOST_TURN}" in block


def test_a_block_with_no_known_caller_names_none():
    assert "--caller" not in build_cli_block(contract_id="c.1")


def test_the_orchestrator_text_names_the_value_the_hook_accepts():
    text = (_REPO_ROOT / "agents" / "gaia-orchestrator.md").read_text(encoding="utf-8")
    assert f"--caller {MAIN_SESSION_CALLER}" in text
