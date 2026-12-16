"""Exercise the reviewed local lab with a scripted model and disposable Codex home."""

import json
import os
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer

from codex.form_probe import COMMAND, REPO, TOOL, Client, Model
from codex.install import demo_config, installation_files


class LabModel(Model):
    def tool_call(self, request):
        self.server.first_input = json.dumps(request, ensure_ascii=False)
        return super().tool_call(request)


def verify(project):
    expected = dict(installation_files())
    expected[".codex/config.toml"] = demo_config()
    for name, data in expected.items():
        path = project / name
        if not path.is_file() or path.resolve() != path or path.read_bytes() != data:
            raise ValueError(f"Unexpected installation: {path}")
    print("Verified files", len(expected))


def exercise(client, project, home):
    client.call(
        100,
        "initialize",
        clientInfo=dict(name="gaia_lab", title="Gaia lab", version="1"),
        capabilities={"experimentalApi": True},
    )
    client.send(method="initialized")
    group = client.call(101, "hooks/list", cwds=[str(project)])["data"][0]
    print("Hooks", len(group["hooks"]), group["errors"])
    assert len(group["hooks"]) == 10 and not group["errors"]
    with (home / "config.toml").open("a", encoding="utf8") as stream:
        for hook in group["hooks"]:
            if hook["sourcePath"] != str(project / ".codex/hooks.json") or hook["source"] != "project":
                raise RuntimeError("Unreviewed hook")
            stream.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\ntrusted_hash={json.dumps(hook['currentHash'])}\n")
    group = client.call(108, "hooks/list", cwds=[str(project)])["data"][0]
    print("Temporary trust", set(h["trustStatus"] for h in group["hooks"]))
    tid = client.call(102, "thread/start", cwd=str(project), ephemeral=True)["thread"]["id"]
    servers = client.call(103, "mcpServerStatus/list", threadId=tid)["data"]
    print("Servers", [s["name"] for s in servers])
    assert any(s["name"] == "gaia" and TOOL in s["tools"] for s in servers)
    turn = client.call(104, "turn/start", threadId=tid, input=[dict(type="text", text="Prueba Gaia")])["turn"]["id"]
    ids = set()
    for choice in ["details", "approve"]:
        msg = client.wait(lambda m: m.get("method") == "mcpServer/elicitation/request")
        params = msg["params"]
        meta = params.get("_meta") or {}
        if choice == "details" and meta.get("codex_approval_kind") == "mcp_tool_call":
            if (
                params["serverName"] != "gaia"
                or params["threadId"] != tid
                or params["turnId"] != turn
                or meta.get("tool_name") != TOOL
                or meta.get("tool_params") != {"approval_id": "demo"}
            ):
                raise RuntimeError("Wrong fixture")
            client.send(id=msg["id"], result=dict(action="accept", content={}))
            msg = client.wait(lambda m: m.get("method") == "mcpServer/elicitation/request")
            params = msg["params"]
        assert params["threadId"] == tid and params["turnId"] == turn and params["serverName"] == "gaia"
        assert COMMAND in params["message"] and params["mode"] == "form"
        assert ("How to undo" in params["message"]) == (choice == "approve")
        ids.add(msg["id"])
        client.send(id=msg["id"], result=dict(action="accept", content={"choice": choice}))
    assert client.wait(lambda m: m.get("method") == "turn/completed")["params"]["turn"]["status"] == "completed"
    assert len(ids) == 2 and ids <= client.resolved
    client.call(105, "thread/compact/start", threadId=tid)
    assert client.wait(lambda m: m.get("method") == "turn/completed")["params"]["turn"]["status"] == "completed"
    return tid


def run():
    project = REPO.parent / "gaia-codex"
    verify(project)
    with (
        tempfile.TemporaryDirectory(dir=REPO / ".venv") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), LabModel) as model,
    ):
        from pathlib import Path

        home = Path(tmp)
        model.step = 0
        model.model_inputs = []
        model.approval_id = "demo"
        (home / "config.toml").write_text(
            f"""
model="gpt-5.4"
model_provider="fixture"
approval_policy="on-request"
sandbox_mode="read-only"
cli_auth_credentials_store="file"
[windows]
sandbox="unelevated"
[projects.{json.dumps(str(project))}]
trust_level="trusted"
[model_providers.fixture]
name="Fixture"
base_url="http://127.0.0.1:{model.server_port}/v1"
wire_api="responses"
request_max_retries=0
stream_max_retries=0
""",
            encoding="utf8",
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE"}
        }
        temp = home / "tmp"
        temp.mkdir()
        env.update(
            CODEX_HOME=tmp, GAIA_DATA_DIR=str(home / "data"), TEMP=str(temp), TMP=str(temp), NO_PROXY="127.0.0.1"
        )
        threading.Thread(target=model.serve_forever, daemon=True).start()
        with (
            (home / "errors.log").open("w+", encoding="utf8") as errors,
            subprocess.Popen(
                ["codex", "app-server", "--stdio"],
                cwd=project,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                encoding="utf8",
            ) as process,
        ):
            try:
                tid = exercise(Client(process), project, home)
                evidence = json.dumps(model.model_inputs).replace("\\", "")
                assert "identity_unverified" in evidence and '"authorized": false' in evidence
            except Exception:
                errors.seek(0)
                print(errors.read()[-1200:])
                print(str(model.model_inputs)[-550:])
                raise
            finally:
                process.kill()
                model.shutdown()
                db = home / "data/codex/events.sqlite"
                if db.exists():
                    with closing(sqlite3.connect(db)) as conn:
                        rows = conn.execute("select session,kind,outcome from events").fetchall()
                        print("Events", [(r[1], r[2]) for r in rows])
        assert {
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "Stop",
            "PreCompact",
            "PostCompact",
        } <= {kind for sid, kind, _ in rows if sid == tid}
        codes = [outcome for sid, kind, outcome in rows if sid == tid and kind == "UserPromptSubmit"]
        assert len(codes) == 1 and codes[0].startswith("GAIA-") and codes[0] in model.first_input
        print("Demo passed. No permission granted.")


if __name__ == "__main__":
    run()
