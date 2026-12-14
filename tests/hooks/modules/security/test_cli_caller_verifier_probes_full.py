"""The verifier's probe of gate 2265 through the full Bash validator: a write hidden behind a group option's value."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.tools.bash_validator import BashValidator  # noqa: E402

SUBAGENT = {"agent_id": "a1b2c3d4e5f60718", "agent_type": "gaia-system", "session_id": "parent"}


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


@pytest.mark.parametrize("command", [
    "gaia brief --workspace show new probe-x --headless --title T",
    "gaia task --workspace list set-status some-brief 1 done",
])
def test_probe_full_validator_denies_the_hidden_write_from_a_subagent(command):
    result = BashValidator().validate(command, is_subagent=True, agent_type="gaia-system", hook_payload=SUBAGENT)
    assert not result.allowed
