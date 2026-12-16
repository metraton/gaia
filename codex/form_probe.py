"""Probe the real Codex App Server with a loopback model and a read-only Gaia form."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread

from codex.form import TOOL
from codex.probe import Script
from gaia.approvals import core, store

REPO = Path(__file__).resolve().parents[1]
COMMAND = "Write-Output 'Gaia form fixture'"
SESSION, AGENT, TURN = "test-session", "test-agent", "test-turn"
MCP = "gaia_form"


class Model(Script):
    """Return a tool call once, then complete the turn."""

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        step = self.server.step
        self.server.step += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **data):
            self.wfile.write(
                (
                    "event: "
                    + kind
                    + "\ndata: "
                    + json.dumps(
                        {"type": kind, **data},
                    )
                    + "\n\n"
                ).encode()
            )

        response_id = f"resp_gaia_{step}"
        emit("response.created", response={"id": response_id, "status": "in_progress"})
        if step == 0:
            item = self.tool_call(request)
        else:
            self.server.model_inputs.append(request["input"])
            item = {
                "type": "message",
                "id": "msg_done",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "Fixture finished."}],
            }
        emit("response.output_item.done", item=item, output_index=0)
        emit(
            "response.completed",
            response={
                "id": response_id,
                "status": "completed",
                "output": [item],
            },
        )

    def tool_call(self, request):
        for tool in request.get("tools", []):
            if tool.get("type") == "namespace":
                for function in tool.get("tools", []):
                    if function.get("name") == TOOL:
                        return self.function(TOOL, namespace=tool["name"])
            name = tool.get("name", "")
            if name == TOOL or name.endswith("__" + TOOL):
                return self.function(name)
        raise AssertionError("App Server did not advertise the fixture tool to the model")

    def function(self, name, **fields):
        return {
            "type": "function_call",
            "name": name,
            "id": "fc_form",
            "call_id": "call_form",
            "arguments": json.dumps({"approval_id": self.server.approval_id}),
            **fields,
        }


class Client:
    def __init__(self, process):
        self.process = process
        self.queue = Queue()
        self.resolved = set()
        Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.process.stdout:
            self.queue.put(json.loads(line))
        self.queue.put(None)

    def send(self, **data):
        self.process.stdin.write(json.dumps(data) + "\n")
        self.process.stdin.flush()

    def wait(self, condition):
        while True:
            message = self.queue.get(timeout=20)
            if message is None:
                raise RuntimeError("App Server closed stdout")
            if message.get("method") == "mcpServer/startupStatus/updated":
                if message["params"]["status"] == "failed":
                    raise RuntimeError(message["params"]["error"])
            method = message.get("method")
            if method == "serverRequest/resolved":
                self.resolved.add(message["params"]["requestId"])
            if method and "id" in message and method != "mcpServer/elicitation/request":
                raise RuntimeError(f"Unexpected server request: {method}")
            if method == "turn/completed" and not condition(message):
                raise RuntimeError("Turn ended before the expected form appeared")
            if message.get("method") == "error":
                raise RuntimeError(message["params"])
            if condition(message):
                return message

    def call(self, request_id, method, **params):
        self.send(id=request_id, method=method, params=params)
        response = self.wait(lambda message: message.get("id") == request_id and "method" not in message)
        if "error" in response:
            raise RuntimeError(response["error"])
        return response["result"]


def seal(root, database):
    payload = core.seal_request(
        "command",
        [{"command": COMMAND, "cwd": str(root)}],
        operation="fixture",
        what="Gaia form fixture",
        question="Show this fixture?",
        session_id=SESSION,
        agent_id=AGENT,
        turn=TURN,
    )
    with closing(sqlite3.connect(database)) as con, con:
        con.executescript((REPO / "gaia/store/schema.sql").read_text(encoding="utf-8"))
        return store.insert_requested(payload, session_id=SESSION, agent_id=AGENT, con=con)


def config(home, database, port):
    command = json.dumps(sys.executable)
    args = json.dumps(
        [
            "-m",
            "codex.form",
            "--database",
            str(database),
            "--session",
            SESSION,
            "--agent",
            AGENT,
            "--turn",
            TURN,
        ]
    )
    cwd = json.dumps(str(REPO))
    (home / "config.toml").write_text(
        f"""
model = "gpt-5.4"
model_provider = "fixture"
approval_policy = "on-request"
sandbox_mode = "read-only"
cli_auth_credentials_store = "file"
[windows]
sandbox = "unelevated"
[model_providers.fixture]
name = "Fixture"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
[mcp_servers.{MCP}]
command = {command}
args = {args}
cwd = {cwd}
startup_timeout_sec = 15
[mcp_servers.{MCP}.tools.{TOOL}]
approval_mode = "approve"
""",
        encoding="utf-8",
    )


def exercise(client, root):
    info = client.call(
        100,
        "initialize",
        clientInfo={
            "name": "gaia_form_probe",
            "title": "Gaia form test",
            "version": "0.1.0",
        },
        capabilities={"experimentalApi": True},
    )
    client.send(method="initialized")
    thread_id = client.call(101, "thread/start", cwd=str(root), ephemeral=True)["thread"]["id"]
    servers = client.call(103, "mcpServerStatus/list", threadId=thread_id)["data"]
    assert any(server["name"] == MCP and TOOL in server["tools"] for server in servers)
    turn_id = client.call(
        102,
        "turn/start",
        threadId=thread_id,
        input=[{"type": "text", "text": "Call the Gaia fixture form."}],
    )["turn"]["id"]

    form_ids = []
    for choice in ("details", "approve"):
        request = client.wait(lambda message: message.get("method") == "mcpServer/elicitation/request")
        form_ids.append(request["id"])
        params = request["params"]
        assert params["mode"] == "form"
        assert params["threadId"] == thread_id and params["turnId"] == turn_id
        assert params["serverName"] == MCP
        assert COMMAND in params["message"] and json.dumps(str(root)) in params["message"]
        assert ("How to undo" in params["message"]) == (choice == "approve")
        client.send(id=request["id"], result={"action": "accept", "content": {"choice": choice}})
    assert len(set(form_ids)) == 2
    completed = client.wait(lambda message: message.get("method") == "turn/completed")
    assert completed["params"]["turn"]["status"] == "completed"
    assert set(form_ids) <= client.resolved
    return info["userAgent"]


def run():
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("Codex executable not found in PATH")
    with (
        TemporaryDirectory(dir=Path(sys.executable).resolve().parents[1]) as folder,
        ThreadingHTTPServer(("127.0.0.1", 0), Model) as model,
    ):
        root = Path(folder)
        home = root / "home"
        home.mkdir()
        database = root / "fixture.db"
        model.approval_id = seal(root, database)
        fixture_bytes = database.read_bytes()
        model.step = 0
        model.model_inputs = []
        config(home, database, model.server_port)
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "PATHEXT",
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "SYSTEMDRIVE",
            }
        }
        temp = root / "tmp"
        temp.mkdir()
        env.update(CODEX_HOME=str(home), TEMP=str(temp), TMP=str(temp), NO_PROXY="127.0.0.1")
        Thread(target=model.serve_forever, daemon=True).start()
        with (root / "stderr").open("w+", encoding="utf-8") as errors:
            with subprocess.Popen(
                [codex, "app-server", "--stdio"],
                cwd=root,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                encoding="utf-8",
            ) as process:
                try:
                    version = exercise(Client(process), root)
                    assert model.step == 2
                    evidence = json.dumps(model.model_inputs)
                    assert "identity_unverified" in evidence and "authorized" in evidence
                    assert database.read_bytes() == fixture_bytes
                    print(f"{version}: saw two forms, rejected the unverified identity; database unchanged")
                except Exception:
                    errors.seek(0)
                    print(errors.read(), file=sys.stderr)
                    raise
                finally:
                    process.kill()
        model.shutdown()


if __name__ == "__main__":
    run()
