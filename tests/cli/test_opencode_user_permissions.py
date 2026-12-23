"""OpenCode's agent map offers the MCP tools a Gaia definition lists, and a reinstall or uninstall keeps the rules the user wrote there."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
for path in (REPO / "bin", REPO / "hooks"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from cli import _install_helpers, _manifest  # noqa: E402

from tests.cli.test_opencode2_install import _workspace_package  # noqa: E402
from tests.conftest import IsolatedRuntimeEnv  # noqa: E402

DEFINITION = (
    "---\nname: gaia-operator\ndescription: Operates\n"
    "tools: Read, Bash, mcp__mail__search_mail, mcp__odd srv.x__get.me, mcp__mail\n---\n"
)


class Folder:
    """A workspace `gaia install --channel opencode` wires, with its manifest."""

    def __init__(self, workspace: Path):
        self.path, self.config_path = workspace, workspace / "opencode.json"
        self.package = _workspace_package(workspace)
        self.define(DEFINITION)
        inventory = {"agents": ["agents/gaia-operator.md"]}
        (self.package / "opencode" / "agent-inventory.json").write_text(json.dumps(inventory))

    def define(self, text: str) -> None:
        (self.package / "agents" / "gaia-operator.md").write_text(text)

    def install(self, *, manifest: bool = True) -> str:
        baseline, _ = _manifest.baseline_for(self.path)
        action = _install_helpers.configure_opencode_plugin(self.path, self.package)["action"]
        if manifest:
            _manifest.record(self.path, baseline, channel=_manifest.OPENCODE_CHANNEL, version="test",
                             package_channels=[_manifest.OPENCODE_CHANNEL])
        return action

    def config(self) -> dict:
        return json.loads(self.config_path.read_text())

    def rules(self) -> dict:
        return self.config()["agent"]["gaia-operator"]["permission"]

    def edit(self, change) -> None:
        config = self.config()
        change(config["agent"]["gaia-operator"])
        self.config_path.write_text(json.dumps(config))


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(_install_helpers, "opencode_version", lambda: (2, 6, 1))
    return Folder(tmp_path / "ws")


def test_a_listed_mcp_tool_is_allowed_by_the_id_opencode_gives_it_and_nothing_else_is(folder):
    folder.install()

    rules = folder.rules()
    assert {name for name, rule in rules.items() if rule == "allow"} == {
        "read", "bash", "mail_search_mail", "odd_srv_x_get_me"}
    assert rules["*"] == "deny" and next(iter(rules)) == "*"


def test_every_mcp_tool_the_shipped_specialists_list_is_allowed_and_only_to_them():
    policy = json.loads((REPO / "opencode" / "agent-policy.json").read_text())
    for name, agent in _install_helpers._opencode_agents(REPO, policy, None).items():
        listed = _install_helpers._agent_frontmatter(REPO / "agents" / f"{name}.md")["tools"]
        expected = {tool[len("mcp__"):].replace("__", "_", 1) for tool in listed if tool.startswith("mcp__")}
        assert {rule for rule in agent["permission"] if "Microsoft_365" in rule or rule.startswith("8743b937")} == {
            tool for tool in expected if name != "gaia-orchestrator"}
        assert name == "gaia-operator" or expected <= {"gaia_compact_when_idle"}


@pytest.mark.parametrize("manifest", [True, False], ids=["recorded", "before-manifests"])
def test_a_rule_the_user_added_survives_every_reinstall_and_the_uninstall(folder, manifest):
    if not manifest:
        folder.define(DEFINITION.replace(", mcp__mail__search_mail, mcp__odd srv.x__get.me", ""))
    folder.install(manifest=manifest)
    folder.define(DEFINITION)
    folder.edit(lambda agent: agent["permission"].update({"tracker_get_issue": "allow", "mail_*": "deny"}))

    for _ in range(3):
        folder.install()
        assert list(folder.rules().items())[-2:] == [("tracker_get_issue", "allow"), ("mail_*", "deny")]
    assert folder.install() == "noop"

    _manifest.uninstall(folder.path)
    assert folder.config() == {"agent": {"gaia-operator": {
        "permission": {"tracker_get_issue": "allow", "mail_*": "deny"}}}}


def test_a_stricter_user_rule_stays_and_a_looser_one_is_rewired(folder):
    folder.install()
    folder.edit(lambda agent: agent["permission"].update(
        {"*": "allow", "mail_search_mail": "deny", "bash": {"*": "allow", "rm *": "ask"}}))

    for _ in range(2):
        folder.install()
        rules = folder.rules()
        assert rules["*"] == "deny"
        assert rules["mail_search_mail"] == "deny"
        assert rules["bash"] == {"*": "allow", "rm *": "ask"}


def test_an_agent_key_the_user_added_stays_and_one_gaia_writes_is_rewired(folder):
    folder.install()
    folder.edit(lambda agent: agent.update(temperature=0.2, prompt="mine"))

    folder.install()

    agent = folder.config()["agent"]["gaia-operator"]
    assert agent["temperature"] == 0.2 and agent["prompt"].startswith("{file:")


@pytest.mark.parametrize("manifest", [True, False], ids=["recorded", "before-manifests"])
def test_a_rule_gaia_stops_writing_leaves_with_the_reinstall(folder, manifest):
    folder.install(manifest=manifest)
    folder.define(DEFINITION.replace("Bash, ", ""))

    for _ in range(2):
        folder.install()
        assert "bash" not in folder.rules()


def test_the_users_own_opencode_folder_config_is_never_touched(folder):
    own = folder.path / ".opencode" / "opencode.json"
    own.parent.mkdir(exist_ok=True)
    own.write_text('{"agent": {"gaia-operator": {"permission": {"tracker_get_issue": "allow"}}}}')
    before = own.read_bytes()

    folder.install()
    folder.install()
    _manifest.uninstall(folder.path)

    assert own.read_bytes() == before


def test_gaia_dev_from_a_real_pack_keeps_the_users_rules_and_uninstall_leaves_only_them(tmp_path, package_copy):
    env = dict(IsolatedRuntimeEnv(tmp_path / "private"))
    workspace = tmp_path / "ws"
    config_path, own = workspace / "opencode.json", workspace / ".opencode" / "opencode.json"
    own.parent.mkdir(parents=True)
    own.write_text('{"agent": {"developer": {"permission": {"tracker_get_issue": "allow"}}}}')
    (workspace / "package.json").write_text('{"name": "consumer", "version": "1.0.0", "private": true}')
    before = {"theme": "mine", "agent": {"mine": {"mode": "primary"}}}
    config_path.write_text(json.dumps(before))
    own_before = own.read_bytes()

    def gaia(*argv: str) -> dict:
        command = [sys.executable, str(package_copy / "bin" / "gaia"), *argv, "--workspace", str(workspace)]
        done = subprocess.run(command, cwd=workspace, env=env, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        return json.loads(config_path.read_text())

    config = gaia("dev", "--channel", "opencode")
    rules = config["agent"]["gaia-operator"]["permission"]
    assert rules["claude_ai_Microsoft_365_get_me"] == "allow"
    kept = {"claude_ai_Microsoft_365_get_me": "deny", "tracker_get_issue": "allow"}
    loosened = {"*": "allow"}
    rules.update({**kept, **loosened})
    config_path.write_text(json.dumps(config))

    rules = gaia("dev", "--channel", "opencode")["agent"]["gaia-operator"]["permission"]
    assert kept.items() <= rules.items()
    assert rules["*"] == "deny"

    before["agent"]["gaia-operator"] = {"permission": {**loosened, **kept}}
    assert gaia("uninstall") == before
    assert own.read_bytes() == own_before
