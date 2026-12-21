"""A real Codex main-session shell carries CODEX_THREAD_ID equal to CODEX_SESSION_ID and to the exec thread id, which
gaia.agent_identity.codex_thread_turn reads as "this shell runs the main session"."""

from __future__ import annotations

import re
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _codex_load  # noqa: E402
from tests.integration.test_codex_load import binary  # noqa: E402,F401

STEP = "echo HC_IDS thread=$CODEX_THREAD_ID session=$CODEX_SESSION_ID"


def test_the_main_thread_is_the_session(binary, tmp_path):  # noqa: F811
    root = tmp_path.resolve()
    workspace = root / "ws"
    workspace.mkdir()
    env = _codex_load.isolated_env(root, binary)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _codex_load.ScriptedModel)
    server.state = {"lock": threading.Lock(), "requests": [], "shell_sent": False,
                    "registry": root / "data" / "session_registry.json", "live_sessions": {}, "shell_step": STEP}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (root / "codex_home" / "config.toml").write_text(_codex_load._codex_config(workspace, server.server_port),
                                                          encoding="utf-8")
        run = _codex_load._run([binary, "exec", "--skip-git-repo-check", "--json", "-C", str(workspace),
                                "run the step"], env, workspace, 240)
    finally:
        server.shutdown()
        server.server_close()

    ids = re.search(r"HC_IDS thread=(\S*) session=(\S*)", " ".join(_codex_load._shell_outputs(server.state["requests"])))
    assert ids, (run["exit"], run["stderr"][-2000:])
    thread, session = ids.groups()
    assert thread and thread == session == _codex_load._thread_id(run["stdout"]), ids.group(0)
