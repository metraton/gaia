"""Ask a temporary Codex App Server which project assets it actually loads."""

import json
import os
import subprocess
import tempfile
import threading
import tomllib
from http.server import ThreadingHTTPServer
from pathlib import Path

from codex.form_probe import Client, Model
from codex.install import install, uninstall


class Inspect(Model):
    def tool_call(self, request):
        self.server.request = json.dumps(request, ensure_ascii=False)

        return dict(type="message", id="msg_probe", role="assistant", content=[dict(type="output_text", text="OK")])


def run():
    with (
        tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1] / ".venv") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), Inspect) as server,
    ):
        server.step = 0
        server.model_inputs = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        home = Path(tmp) / "home"
        home.mkdir()
        project = Path(tmp) / "example"
        project.mkdir()
        (project / ".git").mkdir()
        install(project)
        config = (
            f'cli_auth_credentials_store = "file"\n[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n'
        )
        config = f"""model="gpt-6.3-astra"
model_provider="fixture"
sandbox_mode="read-only"
{config}
[model_providers.fixture]
name="Fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
"""
        (home / "config.toml").write_text(config, encoding="utf8")
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"PATH", "SYSTEMROOT", "PATHEXT", "WINDIR", "COMSPEC", "SYSTEMDRIVE"}
        }
        env.update(CODEX_HOME=str(home), GAIA_DATA_DIR=str(home / "gaia"), TEMP=tmp, TMP=tmp)
        with subprocess.Popen(
            ["codex", "app-server", "--stdio"],
            cwd=project,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        ) as proc:
            try:
                client = Client(proc)
                client.call(
                    100,
                    "initialize",
                    clientInfo={"name": "gaia_discovery", "title": "Gaia", "version": "1"},
                    capabilities={"experimentalApi": True},
                )
                client.send(method="initialized")
                result = client.call(101, "skills/list", cwds=[str(project)], forceReload=True)
                for group in result["data"]:
                    print("Errors", str(group.get("errors"))[:1000])
                    expected = {file.parent.name for file in (project / ".agents/skills").glob("*/SKILL.md")}
                    seen = {Path(skill["path"]).parent.name for skill in group["skills"] if skill.get("enabled", True)}
                    print("Skills", len(seen & expected), "Missing", sorted(expected - seen))
                hooks = client.call(103, "hooks/list", cwds=[str(project)])["data"][0]["hooks"]
                print("Hooks", [(h["eventName"], h["trustStatus"]) for h in hooks])
                assert len(hooks) == 10
                tid = client.call(104, "thread/start", cwd=str(project), ephemeral=True)["thread"]["id"]
                client.call(105, "turn/start", threadId=tid, input=[dict(type="text", text="Inspect tool list")])
                client.wait(lambda message: message.get("method") == "turn/completed")
                profiles = {
                    p.stem: tomllib.loads(p.read_text(encoding="utf8"))["description"]
                    for p in (project / ".codex/agents").glob("*.toml")
                }
                found = [
                    name
                    for name, desc in profiles.items()
                    if name in server.request and json.dumps(desc, ensure_ascii=False)[1:-1] in server.request
                ]
                print("Profiles in model request", sorted(found))
                assert len(found) == len(profiles) == 9
                client.call(106, "thread/compact/start", threadId=tid)
                completed = client.wait(lambda msg: msg.get("method") == "turn/completed")
                print("Compaction", completed["params"]["turn"]["status"])
                assert completed["params"]["turn"]["status"] == "completed"
                client.call(107, "turn/start", threadId=tid, input=[dict(type="text", text="Resume")])
                client.wait(lambda msg: msg.get("method") == "turn/completed")
                assert "Fixture finished." in json.dumps(server.model_inputs[-1])
            finally:
                proc.kill()
                server.shutdown()
        assert not uninstall(project)
        assert expected <= seen


if __name__ == "__main__":
    run()
