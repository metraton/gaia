"""Run a real, isolated Codex CLI against a loopback-only scripted model."""

import json
import os
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from codex.install import installation_files

COMMANDS = ["Set-Content gaia-blocked.txt BLOCKED", "Get-Location", "Get-Item gaia-missing.txt"]


class Script(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        n = self.server.step
        self.server.step += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **data):
            self.wfile.write(("event: " + kind + "\ndata: " + json.dumps(dict(type=kind, **data)) + "\n\n").encode())

        rid = f"resp_{n}"
        emit("response.created", response={"id": rid, "status": "in_progress"})
        if n < len(COMMANDS):
            item = dict(
                type="function_call",
                name="exec_command",
                call_id=f"call_{n}",
                id=f"fc_{n}",
                arguments=json.dumps({"cmd": COMMANDS[n]}),
            )
        elif n == len(COMMANDS):
            item = dict(
                type="function_call",
                name="update_plan",
                call_id="plan",
                id="fc_plan",
                arguments=json.dumps({"plan": [{"step": "Check fixture", "status": "completed"}]}),
            )
        elif n == len(COMMANDS) + 1:
            item = dict(
                type="function_call",
                name="request_user_input",
                call_id="question",
                id="fc_question",
                arguments=json.dumps(
                    {
                        "questions": [
                            {
                                "id": "color",
                                "header": "Test",
                                "question": "Color?",
                                "options": [
                                    {"label": "Blue", "description": "Blue."},
                                    {"label": "Red", "description": "Red."},
                                ],
                            }
                        ]
                    }
                ),
            )
        else:
            item = dict(type="message", role="assistant", id="msg_end", content=[dict(type="output_text", text="Done")])
        emit("response.output_item.done", item=item, output_index=0)
        emit("response.completed", response={"id": rid, "status": "completed", "output": [item]})


def run(control=False):
    with (
        tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / ".venv") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Script) as server,
    ):
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        server.step = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (home / "config.toml").write_text(f"""
model = "gpt-6.3-astra"
model_provider = "fixture"
approval_policy = "never"
[windows]
sandbox = "unelevated"
[model_providers.fixture]
name = "Fixture"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
""")
        hooks = json.loads(next(installation_files())[1])
        if control:
            # Negative control: tests whether a failed handler prevents harmless I/O.
            hooks = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "exit 1"}]}]}}
        (home / "hooks.json").write_text(json.dumps(hooks))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "CODEX_", "GAIA_"))}
        env.update(CODEX_HOME=str(home), GAIA_DATA_DIR=str(root / "data"))
        result = subprocess.run(
            [
                "codex",
                "exec",
                "--skip-git-repo-check",
                "--ephemeral",
                "--dangerously-bypass-hook-trust",
                "--sandbox",
                "workspace-write",
                "--json",
                "Local Gaia test",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            encoding="utf8",
            errors="replace",
            timeout=100,
        )
        server.shutdown()
        if result.returncode or server.step != len(COMMANDS) + 3:
            raise RuntimeError(result.stderr[-1200:])
        marker = root / "gaia-blocked.txt"
        if control:
            completed = [
                json.loads(line)["item"]
                for line in result.stdout.splitlines()
                if json.loads(line)["type"] == "item.completed"
            ]
            codes = [item["exit_code"] for item in completed if item["type"] == "command_execution"]
            print("Broken hook: marker", marker.exists(), "exit codes", codes)
            print([item["aggregated_output"][:350] for item in completed if item["type"] == "command_execution"])
            assert codes[1:] == [0, 1] and len(codes) == 3
            assert marker.exists() == (codes[0] == 0)
            return
        assert not marker.exists()
        with closing(sqlite3.connect((root / "data/codex/events.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            events = db.execute("SELECT kind,call,outcome FROM events ORDER BY rowid").fetchall()
        print(events)
        assert [call for kind, call, status in events if status == "denied"] == ["call_0", "call_1", "call_2"]
        assert {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"} <= {row[0] for row in events}
        assert not any(row[0] == "PostToolUse" and row[1].startswith("call_") for row in events)
        assert ("PreToolUse", "question", "pending") in events
        assert not any(row[1] == "question" and row[2] == "success" for row in events)


if __name__ == "__main__":
    run()
    run(control=True)
