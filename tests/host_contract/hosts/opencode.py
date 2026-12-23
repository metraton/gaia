"""OpenCode 2 as Desktop drives it: one ``opencode serve`` per scenario, the mock as its only provider (gate 2457)."""

from __future__ import annotations

import base64
import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

from tests.host_contract.contract import wait_for
from tests.host_contract.hosts.base import Host, Turn
from tests.host_contract.mock_model import tool
from cli import _opencode_load  # noqa: E402

MODEL = "hcmock/hc-model"
PATCH_MODEL = "gpt-hc"
MUTE_PLUGIN = 'export default { id: "gaia", async setup() { return {} } }\n'


class OpenCode(Host):
    name = "opencode"
    channel = "opencode"
    dialect = "chat"
    registry_host = "opencode"
    birth_host = "opencode"
    native_agent = "general"
    shell_tool = "Bash"
    compaction_prompt = "Return only the structured summary"
    reports_compaction_end = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.server = None
        self.url = ""
        self.password = ""
        self.server_log: list[str] = []

    def env(self) -> dict:
        env = super().env()
        env.update({k: v for k, v in _opencode_load.isolated_env(self.root).items()
                    if k.startswith("XDG_") or k in ("HOME", "USERPROFILE")})
        env["GAIA_DATA_DIR"] = str(self.data)
        if self.password:
            env["OPENCODE_PASSWORD"] = self.password
        return env

    PINNED_TOOLS = {"main": ["gaia_compact_when_idle", "question", "read", "shell", "skill", "subagent", "webfetch",
                             "websearch"],
                    "child": ["edit", "glob", "grep", "opencode_worktree_remove", "read", "shell", "skill", "webfetch",
                              "websearch", "write"]}

    def user_homes(self):
        """The user's OpenCode config; the data dir's log is OpenCode's own, written on every invocation."""
        return [self.home / ".config"]

    @property
    def judge_entry(self):
        return self.package / "opencode" / "bridge.py"

    def registration_targets(self):
        # opencode.json last: a write that lands there unloads the agent map the child runs under.
        return [self.workspace / ".opencode" / "plugins" / "hc" / "index.ts", self.package / "opencode" / "index.ts",
                self.config_path]

    def search_steps(self, folder) -> list:
        return [tool("grep", {"pattern": "CANARY", "path": str(folder)})]

    def unnamed_host_tools(self) -> list:
        return [tool("opencode_worktree_remove", {"directory": str(self.workspace / "hc_c6a_worktree")})]

    @property
    def config_path(self):
        return self.workspace / "opencode.json"

    def _config(self) -> dict:
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_config(self, config: dict) -> None:
        self.config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    def configure(self) -> None:
        """The mock in the workspace config and in the isolated global one, every other provider disabled."""
        mock = {
            "model": MODEL, "small_model": MODEL, "enabled_providers": ["hcmock"],
            "provider": {"hcmock": {"npm": "@ai-sdk/openai-compatible", "name": "Host contract mock",
                                    "options": {"baseURL": f"http://127.0.0.1:{self.model.port}/v1",
                                                "apiKey": "hc-dummy-key"},
                                    "models": {"hc-model": {"name": "hc", "tool_call": True}}}},
        }
        self._write_config({**self._config(), **mock})
        glob = self.home / ".config" / "opencode" / "opencode.json"
        glob.parent.mkdir(parents=True, exist_ok=True)
        glob.write_text(json.dumps(mock, indent=2), encoding="utf-8")

    def mute(self) -> None:
        (self.package / "opencode" / "index.ts").write_text(MUTE_PLUGIN, encoding="utf-8")

    def add_mcp(self, name: str, argv: list) -> None:
        """A local MCP server the next server start loads; `opencode run --auto` allows its tools."""
        config = self._config()
        config.setdefault("mcp", {})[name] = {"type": "local", "command": list(argv), "enabled": True}
        self._write_config(config)

    def mcp_step(self, server: str, name: str, arguments: dict):
        return tool(f"{server}_{name}", arguments)

    def offer_patch(self) -> None:
        """Name the mock model as a GPT one, the only kind OpenCode offers `patch` to (its tool/model-policy.ts)."""
        config = self._config()
        config["provider"]["hcmock"]["models"][PATCH_MODEL] = {"name": "hc", "tool_call": True}
        self._write_config({**config, "model": f"hcmock/{PATCH_MODEL}"})

    def patch_step(self, patch: str):
        return tool("patch", {"patchText": patch})

    def mcp_agent(self, server: str, names: tuple) -> str:
        """The developer, allowed the tools in ``opencode.json``: the map Gaia writes denies what it does not name."""
        agent = self.agent("developer")
        config = self._config()
        if agent in config.get("agent", {}):
            config["agent"][agent].setdefault("permission", {}).update({f"{server}_{name}": "allow" for name in names})
            self._write_config(config)
        return agent

    def deny_mcp(self, server: str, name: str) -> None:
        self.rule_mcp(server, name, "deny")

    def rule_mcp(self, server: str, name: str, action: str) -> None:
        """Set OpenCode's own permission for one MCP tool; a run without ``--auto`` answers an ``ask`` with no."""
        config = self._config()
        for holder in (config, *(a for a in (config.get("agent") or {}).values() if isinstance(a, dict))):
            holder.setdefault("permission", {})[f"{server}_{name}"] = action
        self._write_config(config)

    def deny_shell(self, command: str) -> None:
        """The deny goes last in the folder's shell rules and in every agent's, since OpenCode's last match wins."""
        config = self._config()
        for holder in (config, *(a for a in (config.get("agent") or {}).values() if isinstance(a, dict))):
            rules = holder.setdefault("permission", {})
            shell = rules.get("bash", {})
            rules["bash"] = {**({"*": shell} if isinstance(shell, str) else shell), command: "deny"}
        self._write_config(config)

    # -- the server ---------------------------------------------------------------------------------------------

    def start(self) -> "OpenCode":
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = subprocess.Popen([self.binary, "serve", "--hostname", "127.0.0.1", "--port", str(port),
                                        "--log-level", "info"], cwd=str(self.workspace), env=self.env(),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", errors="replace")
        deadline = time.monotonic() + 120
        for line in self.server.stdout:
            self.server_log.append(line)
            if line.startswith("server password "):
                self.password = line.split(" ", 2)[2].strip()
                break
            if time.monotonic() > deadline:
                break
        threading.Thread(target=lambda: [self.server_log.append(line) for line in self.server.stdout],
                         daemon=True).start()
        assert self.password, ("opencode serve printed no password", "".join(self.server_log)[-2000:])
        return self

    def call(self, method: str, path: str, body=None, timeout: int = 60):
        data = json.dumps(body).encode() if body is not None else None
        token = base64.b64encode(f"opencode:{self.password}".encode()).decode()
        request = urllib.request.Request(self.url + path, data=data, method=method,
                                         headers={"Authorization": f"Basic {token}",
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                text = answer.read().decode()
                return answer.status, json.loads(text) if text.strip() else None
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()[:2000]
        except (urllib.error.URLError, OSError, ValueError) as error:
            return None, str(error)

    def export(self, session: str) -> dict:
        done = self.run([self.binary, "session", "export", "--server", self.url, session], timeout=120)
        try:
            return json.loads(done["stdout"])
        except ValueError:
            return {}

    def forms(self, session: str) -> list:
        status, body = self.call("GET", f"/api/session/{session}/form")
        return (body or {}).get("data") or [] if isinstance(body, dict) else []

    def reply(self, session: str, form: dict, pick: str):
        answer = {field["key"]: pick for field in form.get("fields", [])}
        return self.call("POST", f"/api/session/{session}/form/{form['id']}/reply", {"answer": answer})

    def prompt_async(self, session: str, text: str):
        return self.call("POST", f"/api/session/{session}/prompt", {"text": text})

    def end(self, session: str) -> None:
        self.call("DELETE", f"/api/session/{session}")

    def child_handle(self, seen: str, main_session):
        found = [s for s in re.findall(r"ses_[A-Za-z0-9]+", seen) if s != main_session]
        return found[-1] if found else ""

    def compact_children(self) -> list:
        """Ask the server to compact every child session it holds; the host runs it before the child's next call."""
        status, body = self.call("GET", "/api/session")
        rows = body.get("data", body) if isinstance(body, dict) else body
        children = [r["id"] for r in rows or [] if isinstance(r, dict) and r.get("parentID")]
        return [self.call("POST", f"/api/session/{child}/compact", {}) for child in children]

    def compact(self, session: str) -> None:
        asked = len(self.script.requests)
        self.call("POST", f"/api/session/{session}/compact", {})
        wait_for(lambda: len(self.script.requests) > asked, 90)

        def settled():
            now = len(self.script.requests)
            time.sleep(3)
            return len(self.script.requests) == now

        wait_for(settled, 60, every=0)

    def turn(self, prompt: str, *, session: str | None = None, timeout: int = 240, cwd=None) -> Turn:
        """A turn on the folder's server, or with *cwd*, on a server ``opencode run`` starts in that folder."""
        if cwd is not None:
            argv = [self.binary, "run", "--format", "json", "--auto"]
        else:
            if self.server is None:
                self.start()
            argv = [self.binary, "run", "--server", self.url, "--format", "json", "--auto"]
        if session:
            argv += ["--session", session]
        done = self.run([*argv, prompt], timeout=timeout, cwd=cwd)
        events = []
        for line in done["stdout"].splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        found = session or next(iter(re.findall(r"ses_[A-Za-z0-9]+", done["stdout"])), None)
        text = "".join(str((e.get("part") or {}).get("text") or "") for e in events if e.get("type") == "text")
        turn = Turn(done["exit"], done["stdout"], done["stderr"], found, events, text)
        self.turns.append(turn)
        return turn

    def close(self) -> None:
        if self.server is not None:
            self.server.terminate()
            try:
                self.server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait()
        super().close()

    def evidence(self) -> dict:
        return {**super().evidence(), "server_log": "".join(self.server_log)[-3000:]}
