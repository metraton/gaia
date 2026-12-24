"""Gate 2435: Claude Code and OpenCode approve and spend in a hardened container, whose processes carry
no_new_privs and a seccomp filter in the initial user namespace, as they do in an unmarked one."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hooks.adapters.test_codex import codex  # noqa: F401
from tests.hooks.adapters.test_codex_consent import (  # noqa: F401
    GAIA, no_new_privs, requested, sandbox, status, target)

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's sandbox marks")

HOSTS = {
    "claude-code-question": "tests/hooks/adapters/test_ask_user_question_binding.py"
                            "::test_post_approve_label_carries_no_id_and_activates_a_bound_grant",
    "claude-code-spend": "tests/hooks/test_signed_set_runs_whole.py"
                         "::test_signed_single_command_denied_by_the_host_is_not_consumed",
    "opencode-spend": "tests/integration/test_question_lane_consent_parity.py"
                      "::test_question_lane_grant_executes_under_opencode_without_a_proof",
}


@pytest.mark.parametrize("mark", [no_new_privs, sandbox], ids=["no-new-privs", "hardened-container"])
@pytest.mark.parametrize("host", HOSTS)
def test_claude_code_and_opencode_approve_and_spend_under_both_marks(host, mark):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST", "GAIA_"))}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--rootdir", str(ROOT), "-c", str(ROOT / "pyproject.toml"),
         "-p", "no:cacheprovider", "-n", "0", "-q", "--no-header", str(ROOT / HOSTS[host])],
        text=True, capture_output=True, cwd=ROOT, env={**env, "PYTHONPATH": str(ROOT)}, preexec_fn=mark,
        timeout=300, check=False)

    assert done.returncode == 0 and "1 passed" in done.stdout, done.stdout[-3000:]


def test_a_hardened_containers_terminal_approves_when_no_codex_session_is_recorded(codex, target):
    approval_id = requested(codex, "rm -r hc_target")
    registry = codex.data / "session_registry.json"
    sessions = json.loads(registry.read_text(encoding="utf-8"))["sessions"]
    registry.write_text(json.dumps({"sessions": {key: {**row, "host": "claude-code"}
                                                 for key, row in sessions.items()}}), encoding="utf-8")
    done = subprocess.run([sys.executable, GAIA, "approvals", "approve", approval_id, "--yes"], text=True,
                          capture_output=True, cwd=codex.workspace, env=codex.env, timeout=120, preexec_fn=sandbox,
                          check=False)

    assert status(codex, approval_id) == "approved", done.stderr[-2000:]
