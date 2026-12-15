"""A dispatched agent's tool temporaries land under Gaia's tmp root, not /tmp.

Origin: a full-suite pytest run inside a dispatched agent wrote its basetemp to
/tmp (a 2 GB tmpfs), filled it, and the harness lost every shell's output. On
Claude Code the TMPDIR comes from the session's env file, which the host sources
before every shell of the session, subagents included; the hook leaves the
command as the agent wrote it. The OpenCode half runs through the real plugin in
tests/integration/test_opencode_shell_env.py.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
HOOKS_DIR = REPO_ROOT / "hooks"
for _p in [str(HOOKS_DIR), str(REPO_ROOT)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters.claude_code import ClaudeCodeAdapter
from modules.session.session_tmpdir import export_session_tmpdir

PROBE = "python3 -c \"import os, tempfile; print(os.environ.get('TMPDIR', '<unset>')); print(tempfile.gettempdir())\""


def test_dispatch_tmpdir_claude_subagent_shell_uses_the_session_tmp_folder(tmp_path, monkeypatch):
    from gaia.paths import session_tmp_dir, tmp_dir

    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    hook_data = {"session_id": "sess-tmpdir", "agent_id": "a1b2c3d0f1e2d3c4b", "agent_type": "developer"}
    response = ClaudeCodeAdapter()._adapt_bash("Bash", {"command": PROBE}, hook_data=hook_data)
    assert "updatedInput" not in str(response.output)

    env_file = tmp_path / "claude-env.sh"
    assert export_session_tmpdir(str(env_file), "sess-tmpdir") == session_tmp_dir("sess-tmpdir")
    run = subprocess.run(["bash", "-c", f". {env_file}; {PROBE}"], capture_output=True, text=True,
                         env={**os.environ, "TMPDIR": "/tmp"})
    assert run.returncode == 0, run.stderr
    exported, used = run.stdout.strip().splitlines()
    assert exported == used == str(session_tmp_dir("sess-tmpdir"))
    assert Path(exported).parent == tmp_dir()
