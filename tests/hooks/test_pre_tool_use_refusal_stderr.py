"""A refusal pre_tool_use.py exits 2 with reaches stderr whole, the only stream Claude Code shows the agent then."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRY_POINT = REPO_ROOT / "hooks" / "pre_tool_use.py"

CORRECTABLE = [
    ("nohup", "nohup date", "date"),
    ("trailing-ampersand", "sleep 30 &", "sleep 30"),
    (
        "co-authored-by-footer",
        'git commit -m "feat: add x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"',
        'git commit -m "feat: add x"',
    ),
]


def _run_bash(command: str, tmp_path: Path) -> subprocess.CompletedProcess:
    payload = {
        "hook_event_name": "PreToolUse", "session_id": "stderr-probe", "cwd": str(tmp_path),
        "agent_id": "a0123456789abcdef0", "agent_type": "gaia:gaia-system",
        "tool_name": "Bash", "tool_use_id": "toolu_stderr_probe", "tool_input": {"command": command},
    }
    env = {
        "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
        "GAIA_DATA_DIR": str(tmp_path / "data"), "GAIA_HOOK_STDIN_TIMEOUT": "5",
    }
    return subprocess.run(
        [sys.executable, str(ENTRY_POINT)], cwd=tmp_path, env=env,
        input=json.dumps(payload), capture_output=True, text=True, timeout=120,
    )


@pytest.mark.parametrize("case,submitted,corrected", CORRECTABLE, ids=[c for c, _, _ in CORRECTABLE])
def test_a_correctable_form_denial_shows_the_corrected_command_on_stderr(case, submitted, corrected, tmp_path):
    result = _run_bash(submitted, tmp_path)

    assert result.returncode == 2, (case, result.stdout[-600:], result.stderr[-600:])
    assert "[CORRECTABLE_FORM]" in result.stderr, (case, result.stderr)
    assert f"Run instead exactly the command below:\n{corrected}\n" in result.stderr, (case, result.stderr)


def test_stderr_carries_the_whole_refusal_stdout_carries(tmp_path):
    result = _run_bash("rm -rf /", tmp_path)

    assert result.returncode == 2, (result.stdout[-600:], result.stderr[-600:])
    refusal = result.stdout.rstrip()
    assert "\n" in refusal
    assert result.stderr.rstrip() == f"BLOCKED: {refusal}"
