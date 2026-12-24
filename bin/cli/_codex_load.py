"""Codex's load of Gaia, observed: a packed tarball installed with `gaia install --channel codex` into an isolated folder,
one `codex exec` turn against a loopback scripted model, the session row the registry held while the turn called that
model, the birth block the model received, and the hook trace lines the hooks left in that folder's own Gaia store. Used by tests/integration/test_codex_load.py and release check's codex:load gate.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cli import _codex_install, _opencode_load  # type: ignore

PROMPT = "GAIA_CODEX_LOAD run one shell step"
SHELL_STEP = "echo gaia_codex_load"
DONE = "GAIA_CODEX_LOAD_DONE"
_ISOLATED_PREFIXES = ("CODEX", "GAIA_", "CLAUDE", "OPENCODE", "XDG_")


def find_binary(env: "dict | None" = None) -> "str | None":
    """``GAIA_CODEX_BIN`` when set, else ``codex`` on PATH, or None when it is missing or below Gaia's minimum."""
    env = os.environ if env is None else env
    binary = (env.get("GAIA_CODEX_BIN") or "").strip() or shutil.which("codex")
    if not binary:
        return None
    version = _codex_install.codex_version(binary)
    return binary if version is not None and version >= _codex_install.MIN_VERSION else None


def _tools(body: dict) -> dict:
    """Every tool the request offers by name, namespaced tools flattened, as the model sees them."""
    found: dict = {}

    def walk(tools, prefix=""):
        for tool in tools or []:
            if isinstance(tool, dict) and isinstance(tool.get("tools"), list):
                walk(tool["tools"], prefix + str(tool.get("name", "")) + ".")
            elif isinstance(tool, dict) and tool.get("name"):
                found[prefix + tool["name"]] = tool

    walk(body.get("tools"))
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            walk(item.get("tools"))
    return found


class ScriptedModel(BaseHTTPRequestHandler):
    """A Responses-API model that answers the first turn with one shell step through code mode, then a final message."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        state = self.server.state
        with state["lock"]:
            state["live_sessions"].update(_registry_sessions(state["registry"]))
            state["requests"].append(body)
            index = len(state["requests"])
            tools = _tools(body)
            code_mode = any((name == "exec" or name.endswith(".exec")) and tool.get("type") == "custom"
                            for name, tool in tools.items())
            arguments = {"cmd": state["shell_step"]}
            if state["shell_sent"] or not (code_mode or "exec_command" in tools):
                item = None
            elif code_mode:
                code = f"const r = await tools.exec_command({json.dumps(arguments)});\ntext(JSON.stringify(r));"
                item = {"type": "custom_tool_call", "id": f"ct_{index}", "call_id": f"call_{index}",
                        "name": "exec", "input": code}
            else:
                item = {"type": "function_call", "id": f"fc_{index}", "call_id": f"call_{index}",
                        "name": "exec_command", "arguments": json.dumps(arguments)}
            if item is not None:
                state["shell_sent"] = True
            else:
                item = {"type": "message", "role": "assistant", "id": f"msg_{index}",
                        "content": [{"type": "output_text", "text": DONE}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        response = f"resp_{index}"
        usage = {"input_tokens": 50, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 60}
        for kind, data in (
            ("response.created", {"response": {"id": response, "status": "in_progress"}}),
            ("response.output_item.done", {"item": item, "output_index": 0}),
            ("response.completed", {"response": {"id": response, "status": "completed", "output": [item],
                                                 "usage": usage}}),
        ):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(dict(type=kind, **data))}\n\n".encode())
        self.wfile.flush()


def isolated_env(root: Path, binary: str) -> dict:
    """An environment whose home, CODEX_HOME, Gaia data folder and temp folder sit under *root*, with *binary* first on PATH."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(_ISOLATED_PREFIXES)}
    home, temp = root / "home", root / "tmp"
    for folder in (home, temp, root / "codex_home", root / "data"):
        folder.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(root / "codex_home"),
               GAIA_DATA_DIR=str(root / "data"), TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp),
               NO_PROXY="127.0.0.1,localhost", PATH=os.pathsep.join([str(Path(binary).parent), env.get("PATH", "")]))
    return env


def _codex_config(workspace: Path, port: int) -> str:
    """CODEX_HOME's config: the scripted model as provider and *workspace* trusted; the project's own config wins the rest."""
    lines = [
        'model = "gaia-scripted"', 'model_provider = "scripted"', "",
        "[features]", "enable_request_compression = false", "",
        f"[projects.{json.dumps(str(workspace))}]", 'trust_level = "trusted"', "",
        "[model_providers.scripted]", 'name = "Scripted"', f'base_url = "http://127.0.0.1:{port}/v1"',
        'wire_api = "responses"', "request_max_retries = 0", "stream_max_retries = 0", "",
    ]
    if sys.platform == "win32":
        lines += ["[windows]", 'sandbox = "unelevated"', ""]
    return "\n".join(lines)


def _run(argv: list, env: dict, cwd: Path, timeout: int) -> dict:
    try:
        done = subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"exit": None, "stdout": "", "stderr": str(exc)}
    return {"exit": done.returncode, "stdout": done.stdout, "stderr": done.stderr}


def _lines(path: Path) -> list:
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def _thread_id(stdout: str) -> "str | None":
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "thread.started":
            return event.get("thread_id")
    return None


def _reminder_headlines(db: Path) -> list:
    if not db.is_file():
        return []
    try:
        with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True) as con:
            return [row[0] for row in con.execute("SELECT headline FROM task_notifications")]
    except sqlite3.Error:
        return []


def _registry_sessions(path: Path) -> dict:
    try:
        sessions = json.loads(path.read_text(encoding="utf-8")).get("sessions", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return sessions if isinstance(sessions, dict) else {}


def verdict(thread: "str | None", live_sessions: dict, requests: list, trace: list) -> dict:
    """``loaded`` when the live session had a host-codex row, its first request a host-codex birth, and a SessionStart trace."""
    problems = []
    row = live_sessions.get(thread) if thread else None
    if thread is None:
        problems.append("codex exec printed no thread.started event")
    elif not isinstance(row, dict) or row.get("host") != "codex":
        problems.append(f"the session registry held no host-codex row for session {thread} while it ran: {row!r}")
    elif not requests or "host=codex" not in json.dumps(requests[0]):
        problems.append(f"the first model request of session {thread} carries no birth block naming host=codex")
    starts = [line for line in trace if line.get("hook") == "session_start" and line.get("session") == thread]
    if thread is not None and not starts:
        problems.append(f"the hook trace holds no session_start line for session {thread}")
    return {"loaded": not problems, "problems": problems}


def _shell_outputs(requests: list) -> list:
    return [str(item.get("output")) for body in requests for item in body.get("input") or []
            if isinstance(item, dict) and item.get("type") in ("function_call_output", "custom_tool_call_output")]


def check_tarball(tarball: Path, *, binary: "str | None" = None, prepare=None, timeout: int = 240,
                  shell_step=None) -> dict:
    """Install *tarball* for Codex in an isolated folder, run one turn whose shell step is *shell_step(package)*, judge the folder's Gaia store; *prepare(workspace)* runs between."""
    binary = binary or find_binary()
    if not binary:
        minimum = ".".join(map(str, _codex_install.MIN_VERSION))
        return {"loaded": False, "problems": [f"no Codex {minimum} or later: set GAIA_CODEX_BIN or put codex on PATH"]}
    # A codex helper can still be filling CODEX_HOME/plugins when exec returns; removal then races it.
    with tempfile.TemporaryDirectory(prefix="gaia-codex-load-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp).resolve()
        workspace = root / "ws"
        workspace.mkdir()
        env = isolated_env(root, binary)
        package = _opencode_load.lay_out(Path(tarball), workspace)
        install = _run([sys.executable, str(package / "bin" / "gaia"), "install", "--channel", "codex",
                        "--workspace", str(workspace)], env, workspace, timeout)
        if install["exit"] != 0 or not (workspace / ".codex" / "hooks.json").is_file():
            return {"loaded": False, "install": install,
                    "problems": [f"gaia install --channel codex exited {install['exit']}: {install['stderr'][-1500:]}"]}
        if prepare is not None:
            prepare(workspace)
        server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
        registry = root / "data" / "session_registry.json"
        # SessionEnd unregisters the session as exec returns, so the row is read while the session calls the model.
        server.state = {"lock": threading.Lock(), "requests": [], "shell_sent": False,
                        "registry": registry, "live_sessions": {},
                        "shell_step": shell_step(package) if shell_step else SHELL_STEP}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            (root / "codex_home" / "config.toml").write_text(_codex_config(workspace, server.server_port),
                                                              encoding="utf-8")
            run = _run([binary, "exec", "--dangerously-bypass-hook-trust", "--skip-git-repo-check", "--json",
                        "-C", str(workspace), PROMPT], env, workspace, timeout)
        finally:
            server.shutdown()
            server.server_close()
        sessions = _registry_sessions(registry)
        live_sessions = server.state["live_sessions"]
        trace = _lines(root / "data" / "logs" / "hook-trace.jsonl")
        reminders = _reminder_headlines(root / "data" / "gaia.db")
        thread = _thread_id(run["stdout"])
        requests = server.state["requests"]
        result = verdict(thread, live_sessions, requests, trace)
        if run["exit"] != 0:
            result["problems"].append(f"codex exec exited {run['exit']}: {run['stderr'][-1500:]}")
            result["loaded"] = False
        return {**result, "thread": thread, "sessions": sessions, "live_sessions": live_sessions, "trace": trace,
                "run": run,
                "requests": len(requests), "tools": sorted(_tools(requests[0])) if requests else [],
                "shell_sent": server.state["shell_sent"], "shell_outputs": _shell_outputs(requests),
                "reminders": reminders}
