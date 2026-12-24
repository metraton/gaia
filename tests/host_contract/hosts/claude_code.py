"""Claude Code in print mode against the loopback mock, with a dummy key and its config inside the folder."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.host_contract.hosts.base import Host, Turn
from tests.host_contract.mock_model import tool

MODEL = "hc-model"


class ClaudeCode(Host):
    name = "claude_code"
    channel = "npm"
    dialect = "anthropic"
    registry_host = "claude_code"
    birth_host = "claude-code"
    native_agent = "general-purpose"
    result_is_a_turn = True
    shell_tool = "Bash"

    PINNED_TOOLS = {"main": ["Agent", "Bash", "DeferredToolPlaceholder", "Read", "Skill", "ToolSearch"],
                    "child": ["Bash", "Edit", "Read", "Skill", "TaskStop", "WebFetch", "WebSearch", "Write"]}

    def registration_targets(self) -> list[Path]:
        return [self.settings, self.workspace / ".claude" / "agents" / "hc-rogue.md", self.package / "bin" / "gaia"]

    @property
    def config_dir(self) -> Path:
        return self.home / ".claude"

    @property
    def settings(self) -> Path:
        return self.workspace / ".claude" / "settings.local.json"

    def deny_shell(self, command: str) -> None:
        settings = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.is_file() else {}
        settings.setdefault("permissions", {}).setdefault("deny", []).append(f"Bash({command})")
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def env(self) -> dict:
        env = super().env()
        env.update(CLAUDE_CONFIG_DIR=str(self.config_dir), ANTHROPIC_BASE_URL=f"http://127.0.0.1:{self.model.port}",
                   ANTHROPIC_API_KEY="hc-dummy-key", ANTHROPIC_MODEL=MODEL, ANTHROPIC_SMALL_FAST_MODEL=MODEL,
                   ANTHROPIC_DEFAULT_HAIKU_MODEL=MODEL, ANTHROPIC_DEFAULT_SONNET_MODEL=MODEL,
                   ANTHROPIC_DEFAULT_OPUS_MODEL=MODEL, DISABLE_TELEMETRY="1", DISABLE_AUTOUPDATER="1",
                   DISABLE_ERROR_REPORTING="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        return env

    def prepare(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)

    def configure(self) -> None:
        """Gaia absent: the folder still grants the permissions Gaia's install grants, so only Gaia's gate is missing."""
        if self.leg != "absent":
            return
        from cli import _install_helpers  # noqa: PLC0415

        permissions = _install_helpers.merge_gaia_permissions({})
        permissions.setdefault("defaultMode", _install_helpers._DEFAULT_PERMISSION_MODE)
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps({"permissions": permissions}, indent=2), encoding="utf-8")

    def _hooks(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def mute(self) -> None:
        settings = self._hooks()
        for entries in (settings.get("hooks") or {}).values():
            for entry in entries:
                for hook in entry.get("hooks", []):
                    hook["command"] = self.noop_command()
        self.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def child_handle(self, seen: str, main_session: str | None) -> str:
        found = re.findall(r"agentId:\s*([A-Za-z0-9]+)", seen)
        return found[-1] if found else ""

    def resume_prelude(self) -> list:
        return [tool("ToolSearch", {"query": "select:SendMessage", "max_results": 1})]

    def compact(self, session: str) -> None:
        self.turn("/compact", session=session)

    def add_mcp(self, name: str, argv: list) -> None:
        """A stdio MCP server for every later turn, its tools allowed as a user would allow them."""
        self.mcp_config = self.root / "mcp.json"
        self.mcp_config.write_text(json.dumps({"mcpServers": {name: {"command": argv[0], "args": argv[1:]}}}),
                                   encoding="utf-8")
        settings = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.is_file() else {}
        settings.setdefault("permissions", {}).setdefault("allow", []).append(f"mcp__{name}")
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def mcp_agent(self, server: str, names: tuple) -> str:
        """The scenario's own developer definition, listing the tools: Gaia dispatches no agent it does not know by name."""
        definition = self.workspace / ".claude" / "agents" / "developer.md"
        definition.parent.mkdir(parents=True, exist_ok=True)
        tools = ", ".join(f"mcp__{server}__{name}" for name in names)
        shipped = definition.read_text(encoding="utf-8") if definition.is_file() else \
            "---\nname: developer\ndescription: Host contract specialist.\ntools: Bash\n---\nRun the steps.\n"
        definition.write_text(shipped.replace("\ntools: ", f"\ntools: {tools}, ", 1), encoding="utf-8")
        return "developer"

    def deny_mcp(self, server: str, name: str) -> None:
        """An ``ask`` rule, which print mode refuses; a ``deny`` rule would withhold the tool from the model."""
        settings = json.loads(self.settings.read_text(encoding="utf-8"))
        settings["permissions"].setdefault("ask", []).append(f"mcp__{server}__{name}")
        self.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def turn(self, prompt: str, *, session: str | None = None, timeout: int = 240, cwd: Path | None = None) -> Turn:
        argv = [self.binary, "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", MODEL]
        if getattr(self, "mcp_config", None):
            argv += ["--mcp-config", str(self.mcp_config)]
        if session:
            argv += ["--resume", session]
        done = self.run(argv, timeout=timeout, cwd=cwd)
        events = []
        for line in done["stdout"].splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        started = next((e.get("session_id") for e in events if e.get("type") == "system"), None)
        result = next((e for e in reversed(events) if e.get("type") == "result"), {})
        turn = Turn(done["exit"], done["stdout"], done["stderr"], started or session, events,
                    str(result.get("result") or ""))
        self.turns.append(turn)
        return turn
