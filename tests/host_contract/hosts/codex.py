"""Codex as ``codex exec`` runs it: CODEX_HOME inside the scenario folder, its config naming the mock as a Responses
provider and the workspace trusted (bin/cli/_codex_load.py's config, reused), each turn one ``exec`` or
``exec resume`` call.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys

from tests.host_contract.hosts.base import Host, Turn
from tests.host_contract.mock_model import agent_tool, dynamic, nested, say, shell, wait
from cli import _codex_load  # noqa: E402

# Codex compacts on its own once a response reports a context past this limit (measured on 0.178.0: one compaction
# mid-turn, then SessionStart with source compact); every other scripted response reports 50 input tokens.
AUTO_COMPACT_LIMIT = 200000
COMPACT_TURN = 900
KNOWN_MODEL = "gpt-6.3-astra"
UNKNOWN_MODEL = "gaia-scripted"
WINDOWS = sys.platform == "win32"
RUN_LINE = ((r"& '[^'\n]+' -I '[^'\n]+[\\/]bin[\\/]gaia'" if WINDOWS else r"/\S+ -I /\S+/bin/gaia")
            + r" approvals run P-[0-9a-f]{32} --caller [A-Za-z0-9_-]+")


class Codex(Host):
    name = "codex"
    channel = "codex"
    dialect = "responses"
    registry_host = "codex"
    birth_host = "codex"
    native_agent = "default"
    model_id = KNOWN_MODEL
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
            'model = "gaia-scripted"', f'model = "{self.model_id}"', 1)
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

    def lose_session_end(self) -> None:
        """Wire a SessionEnd command that outlasts Codex's 3 s limit, so Codex kills it and Gaia's code never runs."""
        hooks = json.loads(self.hooks_path.read_text(encoding="utf-8"))
        hooks["hooks"]["SessionEnd"][0]["hooks"][0]["commandWindows"] = r"C:\Windows\System32\ping.exe -n 30 127.0.0.1"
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
        found = re.findall(RUN_LINE, seen)
        if not found:
            raise LookupError("the refusal named no run line")
        return found[-1].replace("\\\\", "\\")

    def hook_line(self, event: str) -> str:
        """The command the folder's hooks.json runs for *event* on this platform, or nothing."""
        try:
            return json.loads(self.hooks_path.read_text(encoding="utf-8"))["hooks"][event][0]["hooks"][0][
                "commandWindows" if WINDOWS else "command"]
        except (OSError, ValueError, KeyError, IndexError):
            return ""

    def runtime(self) -> list:
        """The Python and, off Windows, the ``timeout`` the install recorded; none when no launcher is wired."""
        line = self.hook_line("PreToolUse")
        if "codex_launch" not in line:
            return []
        return re.findall(r'"([^"]*)"', line)[-1:] if WINDOWS else shlex.split(line)[-2:]

    def record_question(self, session: str, approval_id: str) -> dict:
        """Gaia's PreToolUse for the orchestrator's call to its question tool, run through the installed launcher."""
        payload = {"hook_event_name": "PreToolUse", "session_id": session, "turn_id": "hc-question-turn",
                   "cwd": str(self.workspace), "model": KNOWN_MODEL, "permission_mode": "default",
                   "tool_name": "mcp__gaia__signature", "tool_input": {"approval_id": approval_id},
                   "tool_use_id": "hc-question-call", "transcript_path": ""}
        line = self.hook_line("PreToolUse")
        done = subprocess.run(line if WINDOWS else shlex.split(line), input=json.dumps(payload), text=True,
                              capture_output=True, cwd=str(self.workspace), env=self.env(), timeout=120, check=False)
        return json.loads(done.stdout) if done.stdout.strip() else {"exit": done.returncode, "stderr": done.stderr}

    def add_mcp(self, name: str, argv: list) -> None:
        self._append_config(f"[mcp_servers.{name}]\ncommand = {json.dumps(argv[0])}\nargs = {json.dumps(argv[1:])}\n")

    def mcp_step(self, server: str, name: str, arguments: dict):
        return nested(f"mcp__{server}__{name}", arguments)

    def offer_patch(self) -> None:
        """Nothing to do: Codex offers `apply_patch` to every model."""

    def patch_step(self, patch: str):
        return nested("apply_patch", patch)

    def deny_mcp(self, server: str, name: str) -> None:
        """A tool that asks, which ``codex exec`` refuses; ``disabled_tools`` would withhold it from the model."""
        self.rule_mcp(server, name, "prompt")

    def rule_mcp(self, server: str, name: str, mode: str) -> None:
        """Set Codex's own approval mode for one MCP tool, which asks for every tool until told otherwise."""
        self._append_config(f'[mcp_servers.{server}.tools.{name}]\napproval_mode = "{mode}"\n')

    def _append_config(self, text: str) -> None:
        path = self.codex_home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8") + "\n" + text, encoding="utf-8")

    def deny_shell(self, command: str) -> None:
        """An execpolicy rule in CODEX_HOME that forbids *command* and the run line of any signed step."""
        rules = self.codex_home / "rules"
        rules.mkdir(parents=True, exist_ok=True)
        patterns = [shlex.split(command), *([self._run_line_prefix()] if self.runtime() else [])]
        (rules / "hc.rules").write_text("".join(f"prefix_rule(pattern={json.dumps(p)}, decision=\"forbidden\")\n"
                                                for p in patterns), encoding="utf-8")

    def _run_line_prefix(self) -> list:
        """What execpolicy matches a run line by; it cannot read PowerShell's ``&``, so there it sees only the shell."""
        if not WINDOWS:
            return [self.runtime()[0], "-I"]
        found = [shutil.which(name, path=self.env()["PATH"]) for name in ("pwsh.exe", "powershell.exe")]
        return [[re.sub(r"(?i)\.exe$", ".exe", shell) for shell in found if shell], ["-NoProfile", "-Command"]]

    def child_handle(self, seen: str, main_session: str | None) -> str:
        """The task path spawn_agent answered with (``{"task_name":"/root/hc_child1"}``)."""
        found = re.findall(r"/root/[A-Za-z0-9_]+", seen)
        return found[-1] if found else ""

    def after_spawn(self) -> list:
        """spawn_agent returns at once; wait_agent holds the turn until the child's final status arrives."""
        return [wait() if self.model_id == KNOWN_MODEL else self.v1("wait_agent", timeout_ms=180000)]

    def offer_v1(self) -> None:
        """Point Codex at a model id its catalog lacks, which it offers multi_agent_v1 in place of collaboration."""
        self.model_id = UNKNOWN_MODEL
        self.configure()

    def v1(self, name: str, **fields):
        """A call to multi_agent_v1's *name* on the child spawn_agent last answered with."""
        def make(seen: str):
            child = re.findall(r'"agent_id":"([0-9a-f-]{36})"', seen)[-1]
            named = {"wait_agent": {"targets": [child]}, "resume_agent": {"id": child}}.get(name, {"target": child})
            return agent_tool(name, {**named, **fields})
        return dynamic(make)

    def compact(self, session: str) -> None:
        """Compact *session* the way ``codex exec`` can: a turn whose tool call reports a context past the limit."""
        self.script.on("main", COMPACT_TURN, shell("echo hc_compact"), say("HC_COMPACTED"))
        self.script.heavy_once = AUTO_COMPACT_LIMIT * 2
        self.turn(f"HC_TURN={COMPACT_TURN} compact the session", session=session)

    def noop_command(self) -> str:
        if sys.platform == "win32":
            return f'"{sys.executable}" -c "pass"'
        return "true"
