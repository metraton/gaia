"""`gaia install --channel codex`: one real `.codex/` in the installed folder, recorded in the manifest and taken back whole."""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

_REPO = Path(__file__).resolve().parents[2]
for _path in (_REPO / "bin", _REPO / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from cli import _codex_install, _manifest  # noqa: E402
from cli import install as install_mod  # noqa: E402

_CONTEXT_EVENTS = {"SessionStart", "UserPromptSubmit", "SubagentStart", "PreToolUse", "PostToolUse"}
_GAIA_VERDICT_DEADLINE = 50.0  # hooks/pre_tool_use.py::_JUDGE_SECONDS_DEFAULT
_SHIPPED = ("hooks/codex_launch.sh", "hooks/codex_launch.ps1", "hooks/codex_floor.py",
            "hooks/codex_permission_request.py", "hooks/codex_mcp.py")
_REAL_PYTHON = os.path.realpath(sys.executable)
_REAL_TIMEOUT = str(_REPO / "tests" / "fixtures" / "timeout_without_deadline")
_RUNTIME = [_REAL_PYTHON, _REAL_TIMEOUT]


def _package(workspace: Path) -> Path:
    """The package as npm leaves it in the workspace: the shipped Codex files, two agents and one skill."""
    package = workspace / "node_modules" / "@jaguilar87" / "gaia"
    for relative in _SHIPPED:
        (package / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / relative, package / relative)
    (package / "package.json").write_text('{"name": "@jaguilar87/gaia", "version": "6.0.0"}\n')
    agents = package / "agents"
    agents.mkdir()
    (agents / "gaia-orchestrator.md").write_text("---\nname: gaia-orchestrator\ndescription: Routes work\n---\nRoute.\n")
    (agents / "developer.md").write_text("---\nname: developer\ndescription: Writes code\n---\nBuild \"it\".\n")
    (package / "opencode").mkdir()
    (package / "opencode" / "agent-inventory.json").write_text(
        '{"version": 1, "agents": ["agents/gaia-orchestrator.md", "agents/developer.md"]}\n')
    skill = package / "skills" / "sample" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: sample\ndescription: Sample\n---\n")
    return package


def _tree(root: Path) -> dict[str, object]:
    """Every path under *root* with what it holds: file bytes, a link target, or a directory."""
    if not root.exists():
        return {}
    states: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        key = path.relative_to(root).as_posix()
        if path.is_symlink():
            states[key] = ("link", os.readlink(path))
        elif path.is_file():
            states[key] = path.read_bytes()
        else:
            states[key] = "dir"
    return states


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A folder with the user's own Claude Code and OpenCode files, a fake HOME, CODEX_HOME and data folder."""
    workspace, home, codex_home = tmp_path / "ws", tmp_path / "home", tmp_path / "codex-home"
    workspace.mkdir()
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text('model = "mine"\n')
    (home / ".agents" / "skills").mkdir(parents=True)
    codex_home.mkdir()
    (codex_home / "config.toml").write_text('approval_policy = "never"\n')
    (workspace / ".claude").mkdir()
    (workspace / ".claude" / "settings.local.json").write_text('{"permissions": {"allow": ["Read"]}}\n')
    (workspace / "opencode.json").write_text('{"agent": {"mine": {"mode": "primary"}}}\n')
    (workspace / ".opencode" / "notes").mkdir(parents=True)
    package = _package(workspace)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GAIA_DB", str(tmp_path / "data" / "gaia.db"))
    monkeypatch.setattr(_codex_install, "codex_version", lambda: (0, 178, 0))
    monkeypatch.setattr(_codex_install, "_PACKAGE_ROOT", package.resolve())
    return {"workspace": workspace, "home": home, "codex_home": codex_home, "package": package,
            "data": tmp_path / "data"}


def _install(workspace: Path) -> tuple[int, str, str]:
    """`gaia install --channel codex --workspace <workspace>`, with the database steps mocked."""
    ns = argparse.Namespace(channel="codex", host=None, workspace=str(workspace), postinstall=False, quiet=False,
                            verbose=False, db_path=None, skip_workspace=False, no_path=True, strict_wiring=True,
                            accept_stranding=False)
    out, err = io.StringIO(), io.StringIO()
    with patch.object(install_mod, "_run_bootstrap", return_value={"rc": 0}), \
         patch.object(install_mod, "_seed_contract_permissions", return_value={"action": "noop", "details": ""}), \
         patch.object(install_mod, "_seed_surface_routing", return_value={"action": "noop", "details": ""}), \
         redirect_stdout(out), redirect_stderr(err):
        rc = install_mod.cmd_install(ns)
    return rc, out.getvalue(), err.getvalue()


def _outside_codex(machine: dict) -> dict[str, object]:
    workspace = machine["workspace"]
    return {
        "home": _tree(machine["home"]),
        "codex_home": _tree(machine["codex_home"]),
        "claude": _tree(workspace / ".claude"),
        "opencode.json": (workspace / "opencode.json").read_bytes(),
        "opencode": _tree(workspace / ".opencode"),
    }


def _written_paths(workspace: Path) -> set[str]:
    return {entry["path"] for entry in _manifest.load(workspace)["entries"] if entry["written"]["type"] != "absent"}


def test_install_writes_one_real_codex_folder_and_the_manifest_lists_exactly_it(machine):
    workspace = machine["workspace"]

    rc, out, err = _install(workspace)

    assert rc == 0, err
    codex = workspace / ".codex"
    assert codex.is_dir() and not codex.is_symlink()
    on_disk = {".codex", *(f".codex/{key}" for key in _tree(codex) if key != _manifest.MANIFEST_NAME)}
    assert _written_paths(workspace) == on_disk
    for key in on_disk:
        assert not Path(key).is_absolute()
        assert (workspace / key).absolute().is_relative_to(workspace)
    assert "codex" in _manifest.load(workspace)["package_channels"]


def test_nothing_lands_under_home_codex_home_agents_or_the_other_hosts(machine):
    before = _outside_codex(machine)

    rc, _, err = _install(machine["workspace"])

    assert rc == 0, err
    assert _outside_codex(machine) == before
    assert (machine["workspace"] / ".codex" / _manifest.MANIFEST_NAME).is_file()


def test_a_codex_only_install_into_a_bare_folder_writes_no_claude_folder(machine):
    workspace = machine["workspace"]
    shutil.rmtree(workspace / ".claude")

    rc, _, err = _install(workspace)

    assert rc == 0, err
    assert not (workspace / ".claude").exists()
    assert _manifest.load(workspace)["package_channels"] == ["codex"]
    _manifest.uninstall(workspace, channel="codex", package_manager_owns_package=True)
    assert not (workspace / ".codex").exists() and not (workspace / ".claude").exists()


def test_every_hook_runs_behind_the_launcher_with_a_windows_form_and_deadlines_in_order(machine):
    workspace = machine["workspace"]
    _install(workspace)

    hooks = json.loads((workspace / ".codex" / "hooks.json").read_text())["hooks"]

    assert set(hooks) >= _CONTEXT_EVENTS | {"Stop", "SessionEnd"}
    for event, groups in hooks.items():
        (handler,) = [h for group in groups for h in group["hooks"]]
        assert "codex_launch.sh" in handler["command"]
        assert "codex_launch.ps1" in handler["commandWindows"]
        if event == "SessionEnd":
            assert handler["timeout"] == 3
        else:
            assert handler["timeout"] > _codex_install.LAUNCHER_DEADLINE_SECONDS > _GAIA_VERDICT_DEADLINE
        if event in _CONTEXT_EVENTS:
            assert handler["additionalContextLimit"] == 0
        else:
            assert "additionalContextLimit" not in handler
        assert str(machine["package"].absolute()) in handler["command"]


def test_the_project_config_holds_the_decided_pair_the_server_and_the_summary_brief(machine):
    workspace = machine["workspace"]
    _install(workspace)

    config = tomllib.loads((workspace / ".codex" / "config.toml").read_text(encoding="utf-8"))

    assert config["approval_policy"] == "on-request"
    assert config["sandbox_mode"] == "workspace-write"
    assert config["sandbox_workspace_write"] == {
        "writable_roots": [str(machine["data"].resolve())], "network_access": True}
    args = config["mcp_servers"]["gaia"]["args"]
    assert args[0] == "-I" and Path(args[1]).as_posix().endswith("bin/gaia")
    assert args[2:] == ["approvals", "mcp-question", "--caller", "main"]
    assert config["mcp_servers"]["gaia"]["env"] == {"GAIA_DATA_DIR": str(machine["data"].resolve())}
    assert "Compaction Instructions" in config["compact_prompt"]
    assert config["web_search"] == "disabled"
    assert "windows" not in config


def test_agents_are_generated_and_skills_reach_the_codex_folder(machine):
    workspace = machine["workspace"]
    _install(workspace)

    agents = sorted(p.name for p in (workspace / ".codex" / "agents").iterdir())
    developer = tomllib.loads((workspace / ".codex" / "agents" / "developer.toml").read_text(encoding="utf-8"))

    assert agents == ["developer.toml"]
    assert developer == {"name": "developer", "description": "Writes code", "developer_instructions": 'Build "it".\n'}
    assert (workspace / ".codex" / "skills" / "sample" / "SKILL.md").is_file()


def test_uninstall_takes_back_exactly_what_install_wrote(machine):
    workspace = machine["workspace"]
    before = {"workspace": _tree(workspace), **_outside_codex(machine)}
    assert _install(workspace)[0] == 0

    _manifest.uninstall(workspace, channel="codex", package_manager_owns_package=True)

    assert not (workspace / ".codex").exists()
    assert {"workspace": _tree(workspace), **_outside_codex(machine)} == before


def test_a_reinstall_changes_nothing(machine):
    workspace = machine["workspace"]
    _install(workspace)
    first = _tree(workspace / ".codex")

    assert _codex_install.configure_codex(workspace)["action"] == "noop"
    assert _tree(workspace / ".codex") == first


def test_a_codex_below_the_minimum_is_refused_and_writes_nothing(machine, monkeypatch):
    monkeypatch.setattr(_codex_install, "codex_version", lambda: (0, 153, 4))

    rc, out, err = _install(machine["workspace"])

    assert rc == 1
    assert "Codex 0.153.4 is installed; Gaia needs Codex 0.178.0 or later" in out
    assert "channel configuration failed: codex" in err
    assert not (machine["workspace"] / ".codex").exists()


@pytest.mark.parametrize("planted", ["config.toml", "hooks.json", "agents/developer.toml"])
def test_a_codex_file_gaia_did_not_write_is_refused_untouched(machine, planted):
    target = machine["workspace"] / ".codex" / planted
    target.parent.mkdir(parents=True)
    target.write_text('{"hooks": {}}\n' if planted.endswith(".json") else 'model = "mine"\n')

    result = _codex_install.configure_codex(machine["workspace"])

    assert result["action"] == "error"
    assert planted in result["details"]
    assert target.read_text() in ('{"hooks": {}}\n', 'model = "mine"\n')


def test_a_linked_codex_folder_is_refused(machine, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (machine["workspace"] / ".codex").symlink_to(elsewhere, target_is_directory=True)

    result = _codex_install.configure_codex(machine["workspace"])

    assert result["action"] == "error"
    assert list(elsewhere.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the fake codex is a POSIX shell script")
def test_the_version_probe_leaves_the_users_codex_home_untouched(tmp_path, monkeypatch):
    bin_dir, codex_home = tmp_path / "bin", tmp_path / "codex_home"
    bin_dir.mkdir()
    codex_home.mkdir()
    fake = bin_dir / "codex"
    fake.write_text('#!/bin/sh\nmkdir -p "$CODEX_HOME/tmp/arg0" && echo "codex-cli 0.178.0"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    assert _codex_install.codex_version() == (0, 178, 0)
    assert list(codex_home.iterdir()) == []


_POWERSHELL = (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -NonInteractive "
               "-ExecutionPolicy Bypass -File ")


@pytest.mark.parametrize("root,runtime,posix,windows", [
    ("/home/u/ws/node_modules/@jaguilar87/gaia", ("/usr/bin/python3.12", "/usr/bin/timeout"),
     "/bin/sh '/home/u/ws/node_modules/@jaguilar87/gaia/hooks/codex_launch.sh' PreToolUse hooks/pre_tool_use.py "
     "'/usr/bin/python3.12' '/usr/bin/timeout'",
     _POWERSHELL + '"/home/u/ws/node_modules/@jaguilar87/gaia/hooks/codex_launch.ps1" PreToolUse '
     'hooks/pre_tool_use.py "/usr/bin/python3.12"'),
    (r"C:\Users\Jo Ann\ws\node_modules\@jaguilar87\gaia", (r"C:\Program Files\Python312\python.exe", ""),
     "/bin/sh 'C:/Users/Jo Ann/ws/node_modules/@jaguilar87/gaia/hooks/codex_launch.sh' PreToolUse "
     r"hooks/pre_tool_use.py 'C:\Program Files\Python312\python.exe' ''",
     _POWERSHELL + r'"C:\Users\Jo Ann\ws\node_modules\@jaguilar87\gaia\hooks\codex_launch.ps1" PreToolUse '
     r'hooks/pre_tool_use.py "C:\Program Files\Python312\python.exe"'),
], ids=["posix-root", "windows-root"])
def test_hook_commands_name_the_shell_python_and_timeout_by_absolute_path(monkeypatch, root, runtime, posix, windows):
    monkeypatch.setattr(_codex_install, "_POWERSHELL", _POWERSHELL.rstrip())
    commands = _codex_install.hook_commands(root, "PreToolUse", "hooks/pre_tool_use.py", _codex_install.Runtime(*runtime))

    assert commands == (posix, windows)


def _program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / name
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    return program


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX program files")
@pytest.mark.parametrize("folder", [".venv/bin", "node_modules/.bin"])
def test_the_install_records_no_python_or_timeout_a_sandboxed_process_could_replace(tmp_path, monkeypatch, folder):
    workspace, data = tmp_path / "ws", tmp_path / "data"
    planted = {name: _program(workspace / folder, name) for name in ("python3", "timeout")}
    monkeypatch.setattr(sys, "executable", str(planted["python3"]))
    monkeypatch.setattr(_codex_install, "_PYTHON_CANDIDATES", (_REAL_PYTHON,))
    monkeypatch.setattr(_codex_install, "_TIMEOUT_CANDIDATES", (_REAL_TIMEOUT,))

    runtime = _codex_install.runtime_for(workspace, data, platform="linux", which=lambda name: str(planted[name]))

    assert runtime == _codex_install.Runtime(_REAL_PYTHON, os.path.abspath(_REAL_TIMEOUT)), runtime


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX program files")
def test_an_install_that_finds_only_a_python_the_sandbox_can_write_says_so_and_writes_nothing(machine, monkeypatch):
    workspace = machine["workspace"]
    planted = _program(workspace / ".venv" / "bin", "python3")
    monkeypatch.setattr(sys, "executable", str(planted))
    monkeypatch.setattr(_codex_install, "_PYTHON_CANDIDATES", ())
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: str(planted) if name == "python3" else None)

    result = _codex_install.configure_codex(workspace)

    assert result["action"] == "error"
    assert "no Python outside the folders Codex's sandbox can write" in result["details"]
    assert str(planted) in result["details"]
    assert not (workspace / ".codex").exists()


def test_a_reinstall_with_another_python_rewrites_every_hook_and_the_server_to_it(machine, monkeypatch):
    workspace = machine["workspace"]
    _install(workspace)
    other = "/opt/another/bin/python3.13"
    monkeypatch.setattr(_codex_install, "runtime_for", lambda *a, **k: _codex_install.Runtime(other, "/usr/bin/timeout"))

    assert _codex_install.configure_codex(workspace)["action"] == "updated"

    hooks = json.loads((workspace / ".codex" / "hooks.json").read_text())["hooks"]
    config = tomllib.loads((workspace / ".codex" / "config.toml").read_text(encoding="utf-8"))
    assert all(f"'{other}' '/usr/bin/timeout'" in h["command"] for g in hooks.values() for x in g for h in x["hooks"])
    assert config["mcp_servers"]["gaia"]["command"] == other


@pytest.mark.parametrize("platform,tools,supported", [
    ("linux", {"sh", "timeout"}, True),
    ("linux", {"sh"}, False),
    ("win32", {"powershell.exe"}, True),
])
def test_a_missing_sh_or_timeout_is_what_stops_codex_off_windows(platform, tools, supported):
    finding = _codex_install.support_finding(platform, lambda name: name in tools)

    assert (finding is None) is supported


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_the_install_tells_the_user_to_open_codex_and_on_windows_what_is_unconfirmed(platform, monkeypatch, capsys):
    from cli import install  # noqa: PLC0415

    notice = _codex_install.unconfirmed_notice(platform)
    monkeypatch.setattr(_codex_install, "support_finding", lambda: None)
    monkeypatch.setattr(_codex_install, "unconfirmed_notice", lambda: notice)

    install._print_next_steps(quiet=False, postinstall=False, hosts=("codex",))

    out = capsys.readouterr().out
    assert "Open Codex in this folder and trust its project and its hooks" in out
    assert ("nobody has confirmed it on a user's machine yet" in out) is (platform == "win32")


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher")
@pytest.mark.parametrize("body,expected", [
    ("import sys; sys.stdin.read()", None),
    ("print('{\"hookSpecificOutput\": {\"hookEventName\": \"PreToolUse\", \"permissionDecision\": \"allow\", "
     "\"permissionDecisionReason\": \"ok\"}}')", "allow"),
    ("print('null')", "deny:GAIA_FLOOR malformed hook output"),
    ("import json, sys; print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', "
     "'permissionDecisionReason': 'gaia says no'}})); sys.exit(2)", "deny:gaia says no"),
    ("raise SystemExit('boom')", "deny:boom"),
    ("print('not json')", "deny:GAIA_FLOOR"),
    ("import sys; sys.exit(3)", "deny:GAIA_FLOOR"),
], ids=["silent-pass", "json-passes", "json-null", "exit-2-becomes-json", "crash", "malformed", "other-exit"])
def test_the_launcher_turns_every_failure_of_the_gate_into_a_json_deny(tmp_path, body, expected):
    root = tmp_path / "pkg"
    for relative in _SHIPPED:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / relative, root / relative)
    (root / "hooks" / "probe.py").write_text(body + "\n")

    run = subprocess.run(["/bin/sh", str(root / "hooks" / "codex_launch.sh"), "PreToolUse", "hooks/probe.py",
                          *_RUNTIME], input=b'{"tool_name": "Bash"}', capture_output=True, timeout=60)

    assert run.returncode == 0, run.stderr
    if expected is None:
        assert run.stdout == b""
        return
    decision = json.loads(run.stdout)["hookSpecificOutput"]
    verdict, _, reason = expected.partition(":")
    assert decision["permissionDecision"] == verdict
    assert reason in decision.get("permissionDecisionReason", "")


def _pre_tool_use(**fields) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}})


_GAIA_ALLOW = {"permissionDecision": "allow", "permissionDecisionReason": "ok"}


@pytest.mark.parametrize("out", [
    _pre_tool_use(additionalContext="ctx"),
    _pre_tool_use(**_GAIA_ALLOW),
    _pre_tool_use(**_GAIA_ALLOW, additionalContext="ctx"),
    _pre_tool_use(permissionDecision="deny", permissionDecisionReason="gaia says no"),
    _pre_tool_use(permissionDecision="deny", permissionDecisionReason="gaia says no", additionalContext="ctx"),
], ids=["context", "allow", "allow-with-context", "deny", "deny-with-context"])
def test_a_pre_tool_use_object_gaia_prints_passes_unchanged(out):
    import codex_floor

    assert codex_floor.verdict(0, out, "", 55) == out


@pytest.mark.parametrize("tool_name,tool_input,decision", [
    ("Bash", {"command": "echo b07"}, None),
    ("Bash", {"command": "rm -rf /"}, "deny"),
    ("apply_patch", {"command": "*** Begin Patch\n*** End Patch\n"}, "deny"),
], ids=["allowed-shell", "floored-shell", "patch"])
def test_what_gaia_pre_tool_use_prints_on_codex_passes_the_floor_unchanged(tmp_path, tool_name, tool_input, decision):
    import codex_floor

    fixture = json.loads((_REPO / "tests/hooks/adapters/fixtures/codex/linux/0.178.0/PreToolUse.child.json")
                         .read_text(encoding="utf-8"))
    payload = {**fixture["payload"], "cwd": str(tmp_path), "tool_name": tool_name, "tool_input": tool_input}
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GAIA_", "CLAUDE", "CODEX"))}
    run = subprocess.run([sys.executable, str(_REPO / "hooks" / "pre_tool_use.py")], input=json.dumps(payload),
                         capture_output=True, text=True, timeout=60, cwd=str(tmp_path),
                         env={**env, "GAIA_HOST": "codex", "GAIA_DATA_DIR": str(tmp_path), "HOME": str(tmp_path)})

    floored = codex_floor.verdict(run.returncode, run.stdout, run.stderr, 55)

    assert run.returncode in (0, 2), run.stderr
    assert (json.loads(floored)["hookSpecificOutput"]["permissionDecision"] if floored else None) == decision
    if run.returncode == 0:
        assert floored == (run.stdout if run.stdout.strip() else None)


@pytest.mark.parametrize("out,reason", [
    ("null", "GAIA_FLOOR malformed hook output"),
    ("true", "GAIA_FLOOR malformed hook output"),
    ("false", "GAIA_FLOOR malformed hook output"),
    ("0", "GAIA_FLOOR malformed hook output"),
    ('"allow"', "GAIA_FLOOR malformed hook output"),
    ("[]", "GAIA_FLOOR malformed hook output"),
    (f"[{_pre_tool_use(**_GAIA_ALLOW)}]", "GAIA_FLOOR malformed hook output"),
    ("{}", "GAIA_FLOOR malformed hook output"),
    ('{"hookSpecificOutput": null}', "GAIA_FLOOR malformed hook output"),
    ('{"hookSpecificOutput": "allow"}', "GAIA_FLOOR malformed hook output"),
    ('{"hookSpecificOutput": {}}', "GAIA_FLOOR malformed hook output"),
    (_pre_tool_use(), "GAIA_FLOOR malformed hook output"),
    ('{"hookSpecificOutput": {"permissionDecision": "allow"}}', "GAIA_FLOOR malformed hook output"),
    (json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", **_GAIA_ALLOW}}),
     "GAIA_FLOOR malformed hook output"),
    (_pre_tool_use(permissionDecision="ask", permissionDecisionReason="sign first"), "sign first"),
    (_pre_tool_use(permissionDecision="approve"), "GAIA_FLOOR malformed hook output"),
    (_pre_tool_use(**_GAIA_ALLOW, updatedInput={"command": "ls"}), "GAIA_FLOOR malformed hook output"),
    (_pre_tool_use(additionalContext=["ctx"]), "GAIA_FLOOR malformed hook output"),
    (json.dumps({"hookSpecificOutput": json.loads(_pre_tool_use(**_GAIA_ALLOW))["hookSpecificOutput"],
                 "systemMessage": "m"}), "GAIA_FLOOR malformed hook output"),
    ('{"continue": false, "stopReason": "stop"}', "GAIA_FLOOR malformed hook output"),
    ('{"decision": "block", "reason": "legacy no"}', "legacy no"),
    ('{"decision": "approve"}', "GAIA_FLOOR malformed hook output"),
    ("allow", "GAIA_FLOOR malformed hook output"),
], ids=["null", "true", "false", "zero", "string", "empty-array", "array-of-allow", "empty-object",
        "null-specific", "string-specific", "empty-specific", "no-decision", "no-event-name", "other-event",
        "ask", "approve", "updated-input", "non-string-context", "system-message", "continue", "legacy-block",
        "legacy-approve", "plain-text"])
def test_any_other_exit_0_pre_tool_use_output_is_denied(out, reason):
    import codex_floor

    decision = json.loads(codex_floor.verdict(0, out, "", 55))["hookSpecificOutput"]

    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert reason in decision["permissionDecisionReason"]


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher")
@pytest.mark.parametrize("body,expected", [
    ("import json; print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PermissionRequest', "
     "'decision': {'behavior': 'allow'}}}))", "allow:"),
    ("import sys; sys.stdin.read()", "deny:GAIA_FLOOR the hook made no decision"),
    ("print('{\"hookSpecificOutput\": {}}')", "deny:GAIA_FLOOR malformed hook output"),
    ("raise SystemExit('boom')", "deny:boom"),
    ("import sys; sys.exit(3)", "deny:GAIA_FLOOR the hook exited 3"),
], ids=["decision-passes", "silence-denies", "undecided-object-denies", "crash", "other-exit"])
def test_a_permission_request_passes_only_a_decision(tmp_path, body, expected):
    root = tmp_path / "pkg"
    for relative in _SHIPPED:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / relative, root / relative)
    (root / "hooks" / "probe.py").write_text(body + "\n")

    run = subprocess.run(["/bin/sh", str(root / "hooks" / "codex_launch.sh"), "PermissionRequest", "hooks/probe.py",
                          *_RUNTIME], input=b'{"tool_name": "Bash"}', capture_output=True, timeout=60)

    assert run.returncode == 0, run.stderr
    output = json.loads(run.stdout)["hookSpecificOutput"]
    behavior, _, message = expected.partition(":")
    assert output["hookEventName"] == "PermissionRequest"
    assert output["decision"]["behavior"] == behavior
    assert message in output["decision"].get("message", "")


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX launcher")
@pytest.mark.parametrize("recorded", [[], ["python3", _REAL_TIMEOUT],
                                      ["/gone/bin/python3", _REAL_TIMEOUT],
                                      [_REAL_PYTHON, "/gone/bin/timeout"]],
                         ids=["an-install-before-the-record", "a-bare-name", "a-python-gone", "a-timeout-gone"])
def test_a_recorded_program_that_cannot_run_denies_with_the_repair_and_never_searches_path(tmp_path, recorded):
    root = tmp_path / "pkg"
    for relative in _SHIPPED:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / relative, root / relative)
    (root / "hooks" / "probe.py").write_text("print('{}')\n")
    ahead = tmp_path / "ws" / ".venv" / "bin"
    marker = tmp_path / "ran"
    for name in ("python3", "timeout", "gaia"):
        _program(ahead, name).write_text(f"#!/bin/sh\ntouch {marker}\n")
    env = {**os.environ, "PATH": f"{ahead}{os.pathsep}{os.environ.get('PATH', '')}"}
    launcher = ["/bin/sh", str(root / "hooks" / "codex_launch.sh")]

    for event in ("PreToolUse", "PermissionRequest"):
        run = subprocess.run([*launcher, event, "hooks/probe.py", *recorded], input=b'{"tool_name": "Bash"}',
                             capture_output=True, timeout=60, env=env)
        output = json.loads(run.stdout)["hookSpecificOutput"]
        reason = output.get("permissionDecisionReason") or output["decision"]["message"]
        assert (output.get("permissionDecision") or output["decision"]["behavior"]) == "deny"
        assert "re-run gaia install --channel codex in this folder" in reason, reason
    started = subprocess.run([*launcher, "SessionStart", "hooks/probe.py", *recorded], input=b"{}",
                             capture_output=True, timeout=60, env=env)
    assert started.returncode == (0 if recorded and recorded[0] == _REAL_PYTHON else 1), started.stderr
    assert not marker.exists()


def test_the_permission_request_entry_denies_every_escalation_with_the_reason(tmp_path):
    fixture = json.loads((_REPO / "tests/hooks/adapters/fixtures/codex/linux/0.178.0/PermissionRequest.main.json")
                         .read_text(encoding="utf-8"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GAIA_", "CLAUDE", "CODEX"))}
    run = subprocess.run([sys.executable, str(_REPO / "hooks" / "codex_permission_request.py")],
                         input=json.dumps(fixture["payload"]), capture_output=True, text=True, timeout=60,
                         env={**env, "GAIA_HOST": "codex", "GAIA_DATA_DIR": str(tmp_path), "HOME": str(tmp_path)})

    assert run.returncode == 0, run.stderr
    decision = json.loads(run.stdout)["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == "deny"
    assert "mcp__gaia_probe__probe_echo" in decision["message"]
