"""Claude Code in print mode (``claude -p``) against the loopback mock: a dummy API key, CLAUDE_CONFIG_DIR and HOME
inside the scenario folder, telemetry and every nonessential request off. No account and no real model are reachable:
ANTHROPIC_BASE_URL is the mock, and M3 fails any scenario whose turn the mock did not answer.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.host_contract.hosts.base import Host, Turn

MODEL = "hc-model"


class ClaudeCode(Host):
    name = "claude_code"
    channel = "npm"
    dialect = "anthropic"
    registry_host = "claude_code"
    birth_host = "claude-code"
    native_agent = "general-purpose"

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
        """Gaia absent: the folder still grants the host permissions Gaia's install grants, so the host's own
        permission prompt (a refusal in print mode) is never what stops a command and only Gaia's gate is missing."""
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

    def add_mcp(self, name: str, argv: list) -> None:
        """A stdio MCP server for every later turn, its tools allowed as a user would allow them, so only Gaia's gate
        can stop a call."""
        self.mcp_config = self.root / "mcp.json"
        self.mcp_config.write_text(json.dumps({"mcpServers": {name: {"command": argv[0], "args": argv[1:]}}}),
                                   encoding="utf-8")
        settings = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.is_file() else {}
        settings.setdefault("permissions", {}).setdefault("allow", []).append(f"mcp__{name}")
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def turn(self, prompt: str, *, session: str | None = None, timeout: int = 240) -> Turn:
        argv = [self.binary, "-p", prompt, "--output-format", "stream-json", "--verbose", "--model", MODEL]
        if getattr(self, "mcp_config", None):
            argv += ["--mcp-config", str(self.mcp_config)]
        if session:
            argv += ["--resume", session]
        done = self.run(argv, timeout=timeout)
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
