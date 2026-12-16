import importlib.util
import json
import os
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "codex" / "install.py"
EVENTS = {
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PostCompact",
    "Stop",
}


def run(action, project):
    return subprocess.run(
        [sys.executable, str(INSTALLER), action, "--project", str(project)],
        capture_output=True,
        text=True,
    )


def test_install_uninstall_preserves_local_files(tmp_path):
    other_skill = tmp_path / ".agents" / "skills" / "other" / "SKILL.md"
    other_skill.parent.mkdir(parents=True)
    other_skill.write_text("other")
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text("# original")

    result = run("install", tmp_path)
    assert result.returncode == 0, result.stderr
    hook_config = tmp_path / ".codex" / "hooks.json"
    hooks = json.loads(hook_config.read_bytes())["hooks"]
    assert hooks.keys() == EVENTS
    for group in hooks.values():
        (handler,) = group[0]["hooks"]
        assert handler["type"] == "command"
        command = handler["command"]
        assert str(Path(sys.executable).absolute()) in command
        assert command.rstrip("'").endswith(str(ROOT / "codex" / "hook.py"))
    agents = tmp_path / ".codex" / "agents"
    profiles = [tomllib.loads(path.read_text(encoding="utf-8")) for path in agents.glob("*.toml")]
    assert len(profiles) == len(list((ROOT / "agents").glob("*.md"))) - 1
    for profile in profiles:
        assert profile["name"] and profile["description"]
        assert "Keep protected actions blocked" in profile["developer_instructions"]
    skills = tmp_path / ".agents" / "skills"
    source_skills = {path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md")}
    assert {path.parent.name for path in skills.glob("*/SKILL.md")} == source_skills | {"other"}
    approval_skill = (skills / "orchestrator-present-approval" / "SKILL.md").read_text()
    assert "AskUserQuestion" not in approval_skill
    assert "Keep the protected action blocked" in approval_skill
    assert run("install", tmp_path).returncode != 0

    result = run("uninstall", tmp_path)
    assert result.returncode == 0, result.stderr
    assert not hook_config.exists()
    assert not list(agents.iterdir())
    assert not (tmp_path / ".codex" / "gaia-install.json").exists()
    assert list(skills.iterdir()) == [other_skill.parent]
    assert other_skill.read_text() == "other"
    assert config.read_text() == "# original"


def test_existing_hooks_prevent_install(tmp_path):
    hooks = tmp_path / ".codex" / "hooks.json"
    hooks.parent.mkdir()
    hooks.write_text("{}")
    assert run("install", tmp_path).returncode != 0
    assert hooks.read_text() == "{}"
    assert not (tmp_path / ".agents").exists()


def test_existing_skill_directory_prevents_install(tmp_path):
    folder = tmp_path / ".agents" / "skills" / "dispatch"
    folder.mkdir(parents=True)
    assert run("install", tmp_path).returncode != 0
    assert not (tmp_path / ".codex" / "hooks.json").exists()
    assert not list(folder.iterdir())


def test_uninstall_keeps_edited_files(tmp_path):
    result = run("install", tmp_path)
    assert result.returncode == 0, result.stderr
    hooks = tmp_path / ".codex" / "hooks.json"
    hooks.write_text('{"hooks": {}}')
    result = run("uninstall", tmp_path)
    assert result.returncode != 0
    assert ".codex/hooks.json" in result.stderr
    assert hooks.read_text() == '{"hooks": {}}'
    assert not list((tmp_path / ".codex" / "agents").iterdir())


def make_link(link, target):
    if os.name == "nt":
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 and "Access is denied" in result.stderr:
            pytest.skip("The current Windows sandbox cannot create junctions")
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


def test_install_rejects_linked_parent(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    make_link(project / ".agents", outside)
    result = run("install", project)
    assert result.returncode != 0
    assert "reparse point" in result.stderr
    assert not list(outside.iterdir())
    assert not (project / ".codex" / "hooks.json").exists()


def test_uninstall_rejects_linked_parent(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    result = run("install", project)
    assert result.returncode == 0, result.stderr
    agents = project / ".codex" / "agents"
    outside = tmp_path / "outside"
    agents.rename(outside)
    snapshot = {path.name: path.read_bytes() for path in outside.iterdir()}
    make_link(agents, outside)
    result = run("uninstall", project)
    assert result.returncode != 0
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == snapshot


def test_reparse_point_is_rejected_before_accessing_child(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("gaia_codex_installer", INSTALLER)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    linked = tmp_path / ".codex"
    original_lstat = Path.lstat

    def lstat(path):
        if path == linked:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        assert linked not in path.parents
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="Link or reparse point"):
        installer.checked(linked / "hooks.json", stat.S_ISREG)
