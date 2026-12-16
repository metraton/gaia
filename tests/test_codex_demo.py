"""The installed demo only exposes one inert fixture."""

import tomllib

import pytest

from codex.demo import DemoServer
from codex.form import TOOL
from codex.install import demo_config, install, uninstall


def test_local_config(tmp_path):
    install(tmp_path, demo=True)
    path = tmp_path / ".codex/config.toml"
    assert path.read_bytes() == demo_config()
    config = tomllib.loads(path.read_text(encoding="utf8"))
    assert set(config) == {"mcp_servers"}
    assert config["mcp_servers"]["gaia"]["args"] == ["-m", "codex.demo"]
    assert uninstall(tmp_path) == []
    assert not path.exists()


def test_respect_existing_config(tmp_path):
    path = tmp_path / ".codex/config.toml"
    path.parent.mkdir()
    path.write_text("# keep")
    with pytest.raises(FileExistsError):
        install(tmp_path, demo=True)
    assert path.read_text() == "# keep"
    assert not (tmp_path / ".codex/hooks.json").exists()


@pytest.mark.parametrize("choice", ["approve", "reject", "details", "cancel"])
def test_fixture_no_permission(tmp_path, choice):
    server = DemoServer(tmp_path)
    before = server.database.read_bytes()
    server.receive(
        dict(jsonrpc="2.0", method="initialize", id=0, params={"capabilities": {"elicitation": {"form": {}}}})
    )

    def call(args):
        return server.receive(dict(jsonrpc="2.0", method="tools/call", id=1, params=dict(name=TOOL, arguments=args)))[0]

    assert "request_unavailable" in str(call({"approval_id": "another"}))
    assert "invalid_arguments" in str(call({"approval_id": "demo", "choice": "approve"}))
    request = call({"approval_id": "demo"})
    assert request["method"] == "elicitation/create"
    result = {"action": "cancel"} if choice == "cancel" else {"action": "accept", "content": {"choice": choice}}
    response = server.receive(dict(jsonrpc="2.0", id=request["id"], result=result))[0]
    if choice == "details":
        assert response["method"] == "elicitation/create" and response["id"] != request["id"]
        response = server.receive(dict(jsonrpc="2.0", id=response["id"], result={"action": "cancel"}))[0]
    assert '"authorized": false' in response["result"]["content"][0]["text"]
    assert not server.receive(dict(jsonrpc="2.0", id=request["id"], result=result))
    assert server.database.read_bytes() == before
