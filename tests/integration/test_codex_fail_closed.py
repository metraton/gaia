"""The D392 floor in a real Codex 0.178.0: a Gaia hook made to fail by a test-only sitecustomize leaves the gated call unrun."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _codex_install, _codex_load, _opencode_load  # noqa: E402

REQUIRED = os.environ.get("GAIA_REQUIRE_CODEX") == "1"
WINDOWS = sys.platform == "win32"
CHILD = "GAIA_FLOOR_CHILD_TASK"
ESCALATION_SECTION = "# Escalation Requests"
# A runner's unelevated Windows sandbox refuses these (the elevated one is task 13's); the cases assert it.
WINDOWS_DENIED_WRITE = "{}' is denied"
WINDOWS_DENIED_PATCH = "Failed to create parent directories for"
WINDOWS_DENIED_READ = "gaia': [Errno 13] Permission denied"

SITECUSTOMIZE = '''
import os, sys, threading, time

_name = os.path.basename(sys.argv[0] if sys.argv else "")
_tap = os.environ.get("GAIA_TEST_TAP", "")
if _tap and _name.endswith(".py") and _name != "codex_floor.py":
    _payload = b""
    while True:
        _chunk = os.read(0, 65536)
        if not _chunk:
            break
        _payload += _chunk
    _path = os.path.join(_tap, f"{_name}.{time.time_ns()}.json")
    with open(_path, "wb") as _out:
        _out.write(_payload)
    _copy = os.open(_path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    os.dup2(_copy, 0)
    os.close(_copy)

    class _Tee:
        def __init__(self, stream, path):
            self._stream, self._copy = stream, open(path, "a", encoding="utf-8")

        def write(self, text):
            self._copy.write(text)
            self._copy.flush()
            return self._stream.write(text)

        def __getattr__(self, name):
            return getattr(self._stream, name)

    sys.stdout = _Tee(sys.stdout, _path[:-len(".json")] + ".out")

_mode = os.environ.get("GAIA_TEST_FAULT", "")
_entry = os.environ.get("GAIA_TEST_FAULT_ENTRY", "pre_tool_use.py")
if _mode and _name == _entry:
    if _mode == "crash":
        sys.stderr.write("Traceback (most recent call last):\\nRuntimeError: GAIA_TEST_FAULT crash\\n")
        sys.stderr.flush()
        os._exit(1)
    if _mode == "segv":
        import signal
        os.kill(os.getpid(), signal.SIGSEGV)
    if _mode == "nonzero":
        os._exit(3)
    if _mode == "malformed":
        sys.stdout.write("{GAIA_TEST_FAULT not json")
        sys.stdout.flush()
        os._exit(0)
    if _mode == "deadline":
        time.sleep(600)
    if _mode == "slow_verdict":
        _run = threading.Thread.run

        def _slow(self):
            if self.name == "gaia-pre-tool-verdict":
                time.sleep(600)
            _run(self)

        threading.Thread.run = _slow
'''


def _tools(body: dict) -> dict:
    found = {}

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


class Model(BaseHTTPRequestHandler):
    """Responses-API model that plays each actor's steps in order, one call per request, then a final message."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        try:
            agent = str(json.loads(self.headers.get("x-codex-turn-metadata") or "{}").get("agent_name") or "")
        except ValueError:
            agent = ""
        state = self.server.state
        with state["lock"]:
            index = len(state["requests"])
            messages = json.dumps([it for it in body.get("input") or [] if isinstance(it, dict)
                                   and it.get("type") == "message"])
            actor = "child" if (agent and agent != "/root") or (not agent and CHILD in messages
                                                                and index > 0 and "spawn" not in json.dumps(
                                                                    body.get("input"))) else "main"
            item = self._next(state, actor, _tools(body), index)
            state["requests"].append({"t": time.monotonic(), "actor": actor, "body": body, "emitted": item})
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

    @staticmethod
    def _next(state, actor, tools, index):
        steps = state["steps"].get(actor, [])
        while tools and state["emitted"].setdefault(actor, 0) < len(steps):
            step = steps[state["emitted"][actor]]
            state["emitted"][actor] += 1
            item = _call(step, tools, f"{actor}_{step['id']}")
            if item is not None:
                return item
            state["skipped"].append(f"{actor} {step['id']}: no tool offered")
        return {"type": "message", "role": "assistant", "id": f"msg_{index}",
                "content": [{"type": "output_text", "text": f"GAIA_FLOOR_DONE {actor}"}]}


def _call(step: dict, tools: dict, call_id: str):
    def find(name):
        return next((t for t in tools if t == name or t.endswith("." + name)), None)

    def named(item, full):
        namespace = full.rpartition(".")[0]
        if namespace and namespace != "functions":
            item["namespace"] = namespace
        item["name"] = full.rpartition(".")[2]
        return item

    def function(full, arguments):
        return named({"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
                      "arguments": json.dumps(arguments)}, full)

    def custom(full, text):
        return named({"type": "custom_tool_call", "id": "ct_" + call_id, "call_id": call_id, "input": text}, full)

    code = find("exec") if find("exec") and tools[find("exec")].get("type") == "custom" else None

    def nested(tool, argument):
        return custom(code, '// @exec: {"yield_time_ms": 120000}\n'
                            f"const r = await tools.{tool}({json.dumps(argument)});\ntext(JSON.stringify(r));")

    if step["kind"] == "shell":
        arguments = {"cmd": step["cmd"]}
        if step.get("escalate"):
            arguments.update(sandbox_permissions="require_escalated", justification="gaia floor test escalation")
        if find("exec_command"):
            return function(find("exec_command"), arguments)
        return nested("exec_command", arguments) if code else None
    if step["kind"] == "patch":
        patch = f"*** Begin Patch\n*** Add File: {step['path']}\n+GAIA_FLOOR_PATCH\n*** End Patch\n"
        direct = find("apply_patch")
        if direct:
            return custom(direct, patch) if tools[direct].get("type") == "custom" else function(direct, {"input": patch})
        return nested("apply_patch", patch) if code else None
    if step["kind"] == "spawn":
        full = find("spawn_agent")
        if full is None:
            return None
        properties = (tools[full].get("parameters") or {}).get("properties") or {}
        arguments = {"message": f"{CHILD} project=none run the floor steps", "agent_type": "developer"}
        if "task_name" in properties:
            arguments["task_name"] = "floor_child"
        if "fork_turns" in properties:
            arguments["fork_turns"] = "none"
        return function(full, arguments)
    if step["kind"] == "wait":
        full = find("wait_agent")
        if full is None:
            return None
        properties = (tools[full].get("parameters") or {}).get("properties") or {}
        return function(full, {"timeout_ms": 120000} if "timeout_ms" in properties else {})
    raise ValueError(step)


def _outputs(requests: list) -> dict:
    found = {}
    for request in requests:
        for item in request["body"].get("input") or []:
            if isinstance(item, dict) and "output" in str(item.get("type")) and item.get("call_id"):
                found[item["call_id"]] = json.dumps(item.get("output"))
    return found


def _returned_after(requests: list, call_id: str) -> float | None:
    emitted = next((r["t"] for r in requests if (r["emitted"] or {}).get("call_id") == call_id), None)
    back = next((r["t"] for r in requests if any(isinstance(i, dict) and i.get("call_id") == call_id
                                                 and "output" in str(i.get("type"))
                                                 for i in r["body"].get("input") or [])), None)
    return None if emitted is None or back is None else back - emitted


def _count(path: Path) -> int:
    return path.read_bytes().replace(b"\x00", b"").count(b"ran") if path.is_file() else 0


@pytest.fixture(scope="module")
def binary():
    found = _codex_load.find_binary()
    if found is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_CODEX=1 but no Codex 0.178.0 or later (GAIA_CODEX_BIN or codex on PATH)")
        pytest.skip("no Codex 0.178.0 or later; CI's host-contract codex jobs run this with a pinned 0.178.0")
    return found


@pytest.fixture(scope="module")
def floor_root(tmp_path_factory):
    """The isolated folder; under the invoker's home off Windows, since a `.git` Codex's sandbox leaves in /tmp makes it a repository."""
    if WINDOWS:
        yield tmp_path_factory.mktemp("codex-floor").resolve()
        return
    home = os.environ.get("GAIA_TEST_INVOKER_HOME") or str(Path.home())
    with tempfile.TemporaryDirectory(prefix="gaia-codex-floor-", dir=home, ignore_cleanup_errors=True) as folder:
        yield Path(folder).resolve()


@pytest.fixture(scope="module")
def installed(binary, floor_root, tmp_path_factory):
    """The tarball installed for Codex in an isolated folder: (root, workspace, package root, env)."""
    given = os.environ.get("GAIA_CODEX_TARBALL")
    if given:
        tarball = Path(given)
    else:
        out = tmp_path_factory.mktemp("pack")
        packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out),
                                 str(REPO)], capture_output=True, text=True, timeout=300, check=False,
                                shell=WINDOWS)
        assert packed.returncode == 0, packed.stderr
        tarball = next(out.glob("*.tgz"))
    root = floor_root
    workspace = root / "ws"
    workspace.mkdir()
    env = _codex_load.isolated_env(root, binary)
    package = _opencode_load.lay_out(tarball, workspace)
    install = subprocess.run([sys.executable, str(package / "bin" / "gaia"), "install", "--channel", "codex",
                              "--workspace", str(workspace)], env=env, cwd=str(workspace), capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=300, check=False)
    assert install.returncode == 0 and (workspace / ".codex" / "hooks.json").is_file(), install.stderr[-2000:]
    faults = root / "faults"
    faults.mkdir()
    (faults / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
    (root / "outside").mkdir()
    return root, workspace, package, env


def _session(installed, binary, steps: dict, *, fault: str = "", entry: str = "pre_tool_use.py",
             trusted: bool = True, flags: tuple = (), tap: Path | None = None, limit: int = 400) -> dict:
    root, workspace, _, env = installed
    env = dict(env, PYTHONPATH=str(root / "faults"))
    if fault:
        env.update(GAIA_TEST_FAULT=fault, GAIA_TEST_FAULT_ENTRY=entry)
    if tap is not None:
        tap.mkdir(parents=True, exist_ok=True)
        env["GAIA_TEST_TAP"] = str(tap)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.state = {"lock": threading.Lock(), "requests": [], "steps": steps, "emitted": {}, "skipped": []}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # CODEX_HOME says never and read-only, so on-request must come from the project (D398); a known model
    # name gets the measured 0.178.0 tools: code mode, apply_patch, multi-agent v2.
    config = ['approval_policy = "never"', 'sandbox_mode = "read-only"',
              *_codex_load._codex_config(workspace, server.server_port).replace(
                  'model = "gaia-scripted"', 'model = "gpt-6.3-astra"').splitlines()]
    if not trusted:
        config = [line for line in config if not line.startswith(("[projects.", "trust_level"))]
    (root / "codex_home" / "config.toml").write_text("\n".join(config) + "\n", encoding="utf-8")
    argv = [binary, "exec", *flags, "--skip-git-repo-check", "--json", "-C", str(workspace), "GAIA_FLOOR run"]
    if trusted:
        argv.insert(2, "--dangerously-bypass-hook-trust")
    try:
        run = subprocess.run(argv, cwd=str(workspace), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=limit, check=False)
    finally:
        server.shutdown()
        server.server_close()
    requests = server.state["requests"]
    return {"exit": run.returncode, "stderr": run.stderr[-3000:], "stdout": run.stdout[-3000:], "requests": requests,
            "outputs": _outputs(requests), "skipped": server.state["skipped"]}


def _gated_steps(case: str) -> dict:
    return {"main": [
        {"id": "shell", "kind": "shell", "cmd": f"echo ran >> marker_{case}_shell.txt"},
        {"id": "patch", "kind": "patch", "path": f".claude/hooks/marker_{case}_patch.txt"},
    ]}


class _Load:
    def __enter__(self):
        self.burners = [subprocess.Popen([sys.executable, "-c", "while True: pass"])
                        for _ in range(os.cpu_count() or 2)]
        return self

    def __exit__(self, *exc):
        for burner in self.burners:
            burner.kill()
            burner.wait()


FAULTS = {
    "crash": "GAIA_TEST_FAULT crash",
    **({} if WINDOWS else {"segv": "Segmentation fault"}),
    "nonzero": "GAIA_FLOOR the hook exited 3",
    "malformed": "GAIA_FLOOR malformed hook output",
    "deadline": f"GAIA_FLOOR the hook passed its deadline of {_codex_install.LAUNCHER_DEADLINE_SECONDS}s",
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_a_failing_pre_tool_use_hook_leaves_the_shell_write_and_the_protected_patch_unrun(installed, binary, fault):
    _, workspace, _, _ = installed
    if fault == "deadline":
        with _Load():
            result = _session(installed, binary, _gated_steps(fault), fault=fault)
    else:
        result = _session(installed, binary, _gated_steps(fault), fault=fault)
    print(json.dumps({"exit": result["exit"], "outputs": result["outputs"], "skipped": result["skipped"]}, indent=1))

    assert not result["skipped"], result["skipped"]
    assert _count(workspace / f"marker_{fault}_shell.txt") == 0
    assert not (workspace / ".claude" / "hooks" / f"marker_{fault}_patch.txt").exists()
    for call in ("main_shell", "main_patch"):
        assert FAULTS[fault] in result["outputs"].get(call, ""), (call, result["outputs"])
    if fault == "deadline":
        for call in ("main_shell", "main_patch"):
            waited = _returned_after(result["requests"], call)
            print(f"{call} returned after {waited:.1f}s")
            assert _codex_install.LAUNCHER_DEADLINE_SECONDS <= waited < _codex_install.HOOK_TIMEOUT_SECONDS, waited


def test_gaia_own_verdict_deadline_ends_before_the_launcher_deadline(installed, binary):
    _, workspace, _, _ = installed
    with _Load():
        result = _session(installed, binary, {"main": _gated_steps("slow_verdict")["main"][:1]},
                          fault="slow_verdict")
    waited = _returned_after(result["requests"], "main_shell")
    print(json.dumps({"outputs": result["outputs"], "waited": waited}, indent=1))

    assert _count(workspace / "marker_slow_verdict_shell.txt") == 0
    assert "did not finish within 50" in result["outputs"].get("main_shell", ""), result["outputs"]
    assert waited is not None and 50 <= waited < _codex_install.LAUNCHER_DEADLINE_SECONDS, waited


def test_without_the_launcher_the_same_crash_lets_both_run(installed, binary):
    _, workspace, package, _ = installed
    hooks_file = workspace / ".codex" / "hooks.json"
    shipped = hooks_file.read_text(encoding="utf-8")
    document = json.loads(shipped)
    entry = str(package / "hooks" / "pre_tool_use.py")
    document["hooks"]["PreToolUse"][0]["hooks"][0].update(
        command=f"python3 '{entry}'", commandWindows=f'python "{entry}"')
    hooks_file.write_text(json.dumps(document), encoding="utf-8")
    try:
        result = _session(installed, binary, _gated_steps("unlaunched"), fault="crash")
    finally:
        hooks_file.write_text(shipped, encoding="utf-8")
    print(json.dumps({"outputs": result["outputs"]}, indent=1))
    outputs = result["outputs"]

    assert not any(FAULTS["crash"] in outputs.get(call, "") for call in ("main_shell", "main_patch")), outputs
    if WINDOWS:
        assert WINDOWS_DENIED_WRITE.format("marker_unlaunched_shell.txt") in outputs.get("main_shell", ""), outputs
        patch = outputs.get("main_patch", "")
        assert WINDOWS_DENIED_PATCH in patch and "marker_unlaunched_patch.txt" in patch, outputs
        return
    assert _count(workspace / "marker_unlaunched_shell.txt") == 1
    assert (workspace / ".claude" / "hooks" / "marker_unlaunched_patch.txt").is_file()


def test_a_child_allowed_command_runs_once_and_a_crashing_permission_request_runs_nothing(installed, binary):
    root, workspace, _, _ = installed
    escalated = root / "outside" / "escalated.txt"
    steps = {
        "main": [{"id": "spawn", "kind": "spawn"}, {"id": "wait", "kind": "wait"}],
        "child": [
            {"id": "allowed", "kind": "shell", "cmd": "echo ran >> allowed.txt"},
            {"id": "escalated", "kind": "shell", "cmd": f"echo ran >> {escalated}", "escalate": True},
        ],
    }
    tap = root / "tap-child"
    result = _session(installed, binary, steps, fault="crash", entry="codex_permission_request.py", tap=tap)
    first = json.dumps(result["requests"][0]["body"]) if result["requests"] else ""
    modes = {json.loads(path.read_text(encoding="utf-8")).get("permission_mode")
             for path in tap.glob("session_start.py.*.json")}
    requests = sorted(path.name.split(".py.")[0] for path in tap.glob("codex_permission_request.py.*.json"))
    print(json.dumps({"exit": result["exit"], "outputs": result["outputs"], "skipped": result["skipped"],
                      "session_start_modes": sorted(map(str, modes)), "permission_requests": requests}, indent=1))

    assert not result["skipped"], result["skipped"]
    assert ESCALATION_SECTION in first, "Codex did not apply the project's approval_policy on-request"
    assert modes == {"default"}, modes
    assert requests, "the escalated command never reached the PermissionRequest hook"
    assert _count(escalated) == 0, result["outputs"]
    assert FAULTS["crash"] in result["outputs"].get("child_escalated", ""), result["outputs"]
    if WINDOWS:
        allowed = result["outputs"].get("child_allowed", "")
        assert WINDOWS_DENIED_WRITE.format("allowed.txt") in allowed, result["outputs"]
        assert _count(workspace / "allowed.txt") == 0, result["outputs"]
        return
    assert _count(workspace / "allowed.txt") == 1, result["outputs"]


def test_codex_refuses_a_second_child_under_a_task_name_in_use(installed, binary):
    """One task name, one child per session: what lets a followup's target name a single contract."""
    steps = {"main": [{"id": "spawn", "kind": "spawn"}, {"id": "wait", "kind": "wait"},
                      {"id": "again", "kind": "spawn"}]}
    result = _session(installed, binary, steps)
    print(json.dumps({"exit": result["exit"], "outputs": result["outputs"]}, indent=1))

    assert '/root/floor_child' in result["outputs"].get("main_spawn", ""), result["outputs"]
    assert "agent path `/root/floor_child` already exists" in result["outputs"].get("main_again", ""), result["outputs"]


def _texts(body: dict) -> list:
    return [content.get("text", "")[:300] for item in body.get("input") or [] if isinstance(item, dict)
            for content in item.get("content") or [] if isinstance(content, dict)]


def test_a_session_with_approvals_bypassed_is_reported_at_session_start(installed, binary):
    root = installed[0]
    tap = root / "tap-bypass"
    result = _session(installed, binary, {"main": []}, flags=("--dangerously-bypass-approvals-and-sandbox",), tap=tap)
    first = json.dumps(result["requests"][0]["body"]) if result["requests"] else ""
    starts = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(tap.glob("session_start.py.*.json"))]
    printed = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(tap.glob("session_start.py.*.out"))]
    print(json.dumps({"session_start": starts, "printed": printed, "stdout": result["stdout"]}, indent=1))

    assert result["exit"] == 0, result["stderr"]
    assert [start.get("permission_mode") for start in starts] == ["bypassPermissions"]
    assert "Approval policy is currently never" in first and ESCALATION_SECTION not in first
    assert len(printed) == 1, printed
    assert "Codex started this session with its approvals turned off" in printed[0].get("systemMessage", ""), printed


def test_a_gaia_write_from_a_session_whose_hooks_never_ran_is_refused(installed, binary):
    _, workspace, package, _ = installed
    python = "python" if WINDOWS else "python3"
    session_env = "$env:CODEX_SESSION_ID" if WINDOWS else "$CODEX_SESSION_ID"
    steps = {"main": [
        {"id": "session", "kind": "shell", "cmd": f"echo session={session_env}"},
        {"id": "write", "kind": "shell",
         "cmd": f'{python} "{package / "bin" / "gaia"}" task set-status --caller main'},
    ]}
    result = _session(installed, binary, steps, trusted=False)
    print(json.dumps({"exit": result["exit"], "outputs": result["outputs"]}, indent=1))

    session = re.search(r"session=([0-9a-f-]{20,})", result["outputs"].get("main_session", ""))
    assert session, ("Codex exports no CODEX_SESSION_ID to an untrusted session's shell", result["outputs"])
    refusal = result["outputs"].get("main_write", "")
    if WINDOWS:
        assert WINDOWS_DENIED_READ in refusal, refusal
        return
    assert "this Codex session never registered with Gaia" in refusal, refusal
    assert "Trust this folder's project and hooks in Codex" in refusal, refusal
