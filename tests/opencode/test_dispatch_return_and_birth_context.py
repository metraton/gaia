"""What a Task dispatch's result carries back to the orchestrator in OpenCode: the contract summary line."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(_ROOT), str(_ROOT / "hooks")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from adapters.opencode import OpenCodeAdapter
from adapters.tool_policy import ToolPolicy
from gaia.store.writer import (
    bind_harness_child_session,
    claim_dispatch_row,
    insert_dispatched_handoff,
)
from tests.fixtures.agent_ids import valid_agent_id

PARENT_SESSION = "ses-parent-t8"
CHILD_SESSION = "ses-child-t8"


@pytest.fixture(autouse=True)
def _isolated_gaia_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    return tmp_path


def _bound_dispatch(db: Path, call_id: str) -> None:
    agent_id = valid_agent_id("at8return")
    insert_dispatched_handoff(
        f"{agent_id}.t8cafe0001", agent_id, "me",
        session_id=PARENT_SESSION, db_path=db,
        agent_name="gaia-system", kind="investigation",
        dispatch_tool_use_id=call_id,
    )
    claim_dispatch_row(dispatch_tool_use_id=call_id, db_path=db)
    bind_harness_child_session(
        dispatch_tool_use_id=call_id, harness_agent_id=CHILD_SESSION, db_path=db,
    )


def _task_after(call_id: str, metadata: dict | None = None):
    return OpenCodeAdapter().parse_event(json.dumps({
        "event": "tool.execute.after",
        "sessionID": PARENT_SESSION,
        "callID": call_id,
        "tool": "task",
        "args": {"description": "d", "prompt": "p", "subagent_type": "gaia-system"},
        "result": {
            "output": "child finished",
            "metadata": {"sessionId": CHILD_SESSION} if metadata is None else metadata,
            "exit_code": 0,
            "is_error": False,
        },
    }))


def test_contract_summary_is_the_shared_policy_line_beside_the_task_result(tmp_path):
    _bound_dispatch(tmp_path / "gaia.db", "call-t8-summary")

    response = OpenCodeAdapter().adapt_post_tool_use(_task_after("call-t8-summary"))

    expected = ToolPolicy._build_contract_summary_context(
        {"tool_response": {"agentId": CHILD_SESSION}, "session_id": PARENT_SESSION}
    )
    assert expected
    assert response.output == {"action": "allow", "additional_context": expected}


def test_contract_summary_of_a_background_launch_records_no_cut(tmp_path, monkeypatch):
    import modules.agents.task_result_observer as observer

    _bound_dispatch(tmp_path / "gaia.db", "call-t8-background")
    cuts = []
    real_observe = observer.observe_task_result

    def recording_observe(hook_data):
        cut = real_observe(hook_data)
        cuts.append(cut)
        return cut

    monkeypatch.setattr(observer, "observe_task_result", recording_observe)

    response = OpenCodeAdapter().adapt_post_tool_use(_task_after(
        "call-t8-background",
        metadata={"sessionID": CHILD_SESSION, "status": "running"},
    ))

    assert cuts == [None]
    assert "launched, not finalized yet" in response.output["additional_context"]


def test_contract_summary_is_absent_when_the_task_result_names_no_child():
    response = OpenCodeAdapter().adapt_post_tool_use(_task_after("call-t8-orphan", metadata={}))

    assert response.output == {"action": "allow"}
