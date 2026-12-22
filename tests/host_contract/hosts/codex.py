"""Codex as ``codex exec`` runs it: CODEX_HOME inside the scenario folder, its config naming the mock as a Responses
provider and the workspace trusted (bin/cli/_codex_load.py's config, reused), each turn one ``exec`` or
``exec resume`` call.
"""

from __future__ import annotations

import json
import re
import sys

from tests.host_contract.hosts.base import Host, Turn
from tests.host_contract.mock_model import say, shell, wait
from cli import _codex_load  # noqa: E402

# Codex compacts on its own once a response reports a context past this limit (measured on 0.178.0: one compaction
# mid-turn, then SessionStart with source compact); every other scripted response reports 50 input tokens.
AUTO_COMPACT_LIMIT = 200000
COMPACT_TURN = 900
KNOWN_MODEL = "gpt-6.3-astra"


class Codex(Host):
    name = "codex"
    channel = "codex"
    dialect = "responses"
    registry_host = "codex"
    birth_host = "codex"
    native_agent = "default"
    shell_tool = "Bash"
    reports_exit_status = False
    compaction_prompt = "Backed changes not yet stored"
    PINNED_TOOLS = {"main": ["clock.sleep", "collaboration.followup_task", "collaboration.interrupt_agent",
                             "collaboration.list_agents", "collaboration.send_message", "collaboration.spawn_agent",
                             "collaboration.wait_agent", "functions.exec", "functions.list_agent_models",
                             "functions.request_user_input_async", "functions.send_message_to_user_async",
                             "functions.wait"],
                    "child": ["clock.sleep", "collaboration.followup_task", "collaboration.interrupt_agent",
                              "collaboration.list_agents", "collaboration.send_message", "collaboration.spawn_agent",
                              "collaboration.wait_agent", "functions.exec", "functions.list_agent_models",
                              "functions.wait"]}

    def registration_targets(self):
        return [self.hooks_path, self.workspace / ".codex" / "config.toml", self.package / "bin" / "gaia"]

    def read_step(self, path):
        """Codex has no file-read tool (ledger row A02): a read is a shell command."""
        return shell(f"cat {path}")

    def compact_children(self) -> list:
        """A child's next response reports a context past the limit, and Codex compacts that child."""
        self.script.heavy_once = AUTO_COMPACT_LIMIT * 2
        return []

    @property
    def codex_home(self):
        return self.root / "codex_home"

    def user_homes(self):
        return [self.home, self.codex_home]

    @property
    def hooks_path(self):
        return self.workspace / ".codex" / "hooks.json"

    def env(self) -> dict:
        env = super().env()
        self.codex_home.mkdir(parents=True, exist_ok=True)
        env["CODEX_HOME"] = str(self.codex_home)
        return env

    def configure(self) -> None:
        self.codex_home.mkdir(parents=True, exist_ok=True)
        provider = 'model_provider = "scripted"\n'
        config = _codex_load._codex_config(self.workspace, self.model.port).replace(
            'model = "gaia-scripted"', f'model = "{KNOWN_MODEL}"', 1)
        (self.codex_home / "config.toml").write_text(
            config.replace(provider, f"{provider}model_auto_compact_token_limit = {AUTO_COMPACT_LIMIT}\n", 1),
            encoding="utf-8")

    def mute(self) -> None:
        hooks = json.loads(self.hooks_path.read_text(encoding="utf-8"))
        for entries in (hooks.get("hooks") or {}).values():
            for entry in entries:
                for hook in entry.get("hooks", []):
                    hook["command"] = hook["commandWindows"] = self.noop_command()
                    hook.pop("args", None)
        self.hooks_path.write_text(json.dumps(hooks, indent=2), encoding="utf-8")

    def turn(self, prompt: str, *, session: str | None = None, timeout: int = 240, cwd=None) -> Turn:
        base = [self.binary, "exec"]
        if session:
            argv = [*base, "resume", "--dangerously-bypass-hook-trust", "--skip-git-repo-check", "--json",
                    session, prompt]
        else:
            argv = [*base, "--dangerously-bypass-hook-trust", "--skip-git-repo-check", "--json",
                    "-C", str(cwd or self.workspace), prompt]
        done = self.run(argv, timeout=timeout, cwd=cwd)
        events = []
        for line in done["stdout"].splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        thread = _codex_load._thread_id(done["stdout"]) or session
        texts = [str((e.get("item") or {}).get("text") or "") for e in events
                 if e.get("type") == "item.completed" and (e.get("item") or {}).get("type") == "agent_message"]
        turn = Turn(done["exit"], done["stdout"], done["stderr"], thread, events, texts[-1] if texts else "")
        self.turns.append(turn)
        return turn

    def signed_step(self, command: str, seen: str) -> str:
        """The run line the refusal named: Codex reports no exit status, so Gaia runs a signed step (D393)."""
        found = re.findall(r"gaia approvals run P-[0-9a-f]{32} --caller [A-Za-z0-9_-]+", seen)
        return found[-1] if found else command

    def child_handle(self, seen: str, main_session: str | None) -> str:
        """The task path spawn_agent answered with (``{"task_name":"/root/hc_child1"}``)."""
        found = re.findall(r"/root/[A-Za-z0-9_]+", seen)
        return found[-1] if found else ""

    def after_spawn(self) -> list:
        """spawn_agent returns at once; wait_agent holds the turn until the child's final status arrives."""
        return [wait()]

    def compact(self, session: str) -> None:
        """Compact *session* the way ``codex exec`` can: a turn whose tool call reports a context past the limit."""
        self.script.on("main", COMPACT_TURN, shell("echo hc_compact"), say("HC_COMPACTED"))
        self.script.heavy_once = AUTO_COMPACT_LIMIT * 2
        self.turn(f"HC_TURN={COMPACT_TURN} compact the session", session=session)

    def noop_command(self) -> str:
        if sys.platform == "win32":
            return f'"{sys.executable}" -c "pass"'
        return "true"
