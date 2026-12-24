"""`gaia doctor` reports a folder's Codex wiring: the codex version, the hook events registered, and Codex's own trust records."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
for _path in (_REPO / "bin", _REPO / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from cli import _codex_install, doctor  # noqa: E402

_UNPATCHED_SUPPORT_FINDING = _codex_install.support_finding
_UNPATCHED_UNCONFIRMED_NOTICE = _codex_install.unconfirmed_notice


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A folder whose .codex/hooks.json is Gaia's, an isolated CODEX_HOME, and a codex at the minimum version."""
    folder = tmp_path / "ws"
    (folder / ".codex").mkdir(parents=True)
    runtime = _codex_install.Runtime("/usr/bin/python3", "/usr/bin/timeout")
    (folder / ".codex" / "hooks.json").write_text(json.dumps(_codex_install.hooks_document(tmp_path / "pkg", runtime)))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex_home"))
    (tmp_path / "codex_home").mkdir()
    monkeypatch.setattr(_codex_install, "codex_version", lambda binary=None: _codex_install.MIN_VERSION)
    monkeypatch.setattr(_codex_install, "support_finding", lambda: None)
    monkeypatch.setattr(_codex_install, "unconfirmed_notice", lambda: None)
    return folder


def _trust(workspace: Path, *, project: bool, hooks: bool) -> None:
    lines = []
    if project:
        lines += [f"[projects.{json.dumps(str(workspace))}]", 'trust_level = "trusted"', ""]
    if hooks:
        key = json.dumps(f"{workspace / '.codex' / 'hooks.json'}:pre_tool_use:0:0")
        lines += [f"[hooks.state.{key}]", 'trusted_hash = "sha256:abc"', ""]
    (Path(os.environ["CODEX_HOME"]) / "config.toml").write_text("\n".join(lines))


def test_a_folder_without_codex_reports_nothing_wired(tmp_path):
    result = doctor.check_codex(tmp_path)

    assert result["severity"] == "info"
    assert "no .codex folder" in result["detail"]


def test_a_trusted_folder_reports_version_hooks_and_trust(workspace):
    _trust(workspace, project=True, hooks=True)

    result = doctor.check_codex(workspace)

    assert result["severity"] == "pass", result
    assert "codex 0.178.0" in result["detail"]
    assert f"hooks registered for {len(_codex_install.HOOK_ENTRIES)} events" in result["detail"]
    assert "project trust trusted" in result["detail"]
    assert "1 hook trust entries name this folder" in result["detail"]


def test_an_untrusted_folder_warns_that_no_hook_runs(workspace):
    _trust(workspace, project=False, hooks=False)

    result = doctor.check_codex(workspace)

    assert result["severity"] == "warning"
    assert "project trust not recorded" in result["detail"]
    assert "no Gaia hook runs" in result["fix"]


def test_a_hooks_file_missing_an_event_is_an_error(workspace):
    document = json.loads((workspace / ".codex" / "hooks.json").read_text())
    del document["hooks"]["PreToolUse"]
    (workspace / ".codex" / "hooks.json").write_text(json.dumps(document))

    result = doctor.check_codex(workspace)

    assert result["severity"] == "error"
    assert "PreToolUse missing" in result["detail"]


def test_the_rewire_hint_is_a_bare_install_that_picks_codex_up_from_the_folder(workspace, monkeypatch):
    from cli import install  # noqa: PLC0415

    document = json.loads((workspace / ".codex" / "hooks.json").read_text())
    del document["hooks"]["PreToolUse"]
    (workspace / ".codex" / "hooks.json").write_text(json.dumps(document))
    monkeypatch.setattr(install, "recorded_channels", lambda _ws: ("npm",))

    result = doctor.check_codex(workspace)

    assert result["fix"].startswith(f"`gaia install --workspace {workspace}`"), result["fix"]
    assert "codex" in install.detect_channels(workspace)


def test_a_trusted_folder_where_the_floor_does_not_hold_is_not_called_supported(workspace, monkeypatch):
    _trust(workspace, project=True, hooks=True)
    finding = _UNPATCHED_SUPPORT_FINDING("linux", lambda name: name != "timeout")
    monkeypatch.setattr(_codex_install, "support_finding", lambda: finding)

    result = doctor.check_codex(workspace)

    assert result["severity"] == "warning", result
    assert "Codex does not work with Gaia here: no timeout on PATH" in result["detail"]


def test_a_trusted_folder_on_windows_says_what_nobody_confirmed_and_asks_for_nothing(workspace, monkeypatch):
    _trust(workspace, project=True, hooks=True)
    notice = _UNPATCHED_UNCONFIRMED_NOTICE("win32")
    monkeypatch.setattr(_codex_install, "unconfirmed_notice", lambda: notice)

    result = doctor.check_codex(workspace)

    assert result["severity"] == "info", result
    assert "nobody has confirmed it on a user's machine yet" in result["detail"]


def test_an_untrusted_folder_on_windows_still_asks_for_the_trust(workspace, monkeypatch):
    _trust(workspace, project=False, hooks=False)
    monkeypatch.setattr(_codex_install, "unconfirmed_notice", lambda: "unconfirmed")

    result = doctor.check_codex(workspace)

    assert result["severity"] == "warning" and "no Gaia hook runs" in result["fix"]


def test_a_codex_below_the_minimum_warns(workspace, monkeypatch):
    _trust(workspace, project=True, hooks=True)
    monkeypatch.setattr(_codex_install, "codex_version", lambda binary=None: (0, 149, 1))

    result = doctor.check_codex(workspace)

    assert result["severity"] == "warning"
    assert "codex 0.149.1" in result["detail"]


@pytest.fixture
def system(tmp_path, monkeypatch):
    """A folder that holds the real shells, with the workspace as the only folder Codex can write."""
    folder = tmp_path / "system"
    folder.mkdir()
    for name in ("bash", "sh", "pwsh.exe", "powershell.exe", "cmd.exe"):
        (folder / name).write_text("x", encoding="utf-8")
    monkeypatch.setattr("gaia.path_shells.sandbox_writable", lambda workspace, data_folder: [workspace.resolve()])
    monkeypatch.delenv("npm_lifecycle_script", raising=False)
    return folder


@pytest.mark.parametrize(("script", "user_added_it", "severity"), [
    ('"gaia"', False, "pass"),
    ("gaia doctor", False, "pass"),
    ('"gaia"', True, "warning"),
    ('"bash"', False, "warning"),
    (None, False, "warning"),
])
def test_only_the_folders_npm_puts_on_path_to_run_gaia_are_ignored(
        workspace, tmp_path, system, monkeypatch, script, user_added_it, severity):
    packages = workspace / "node_modules" / ".bin"
    packages.mkdir(parents=True)
    npm_adds = [packages, tmp_path / "npm" / "node-gyp-bin"]
    terminal = [packages, system] if user_added_it else [system]
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [*npm_adds, *terminal])))
    if script:
        monkeypatch.setenv("npm_lifecycle_script", script)

    result = doctor.check_codex_shells(workspace)

    assert result["severity"] == severity, result
    assert (str(packages) in result["detail"]) == (severity == "warning")


def test_a_workspace_folder_ahead_of_the_shells_warns_and_a_normal_path_passes(workspace, system, monkeypatch):
    ahead = workspace / ".venv" / "bin"
    ahead.mkdir(parents=True)

    monkeypatch.setenv("PATH", str(system))
    assert doctor.check_codex_shells(workspace)["severity"] == "pass"
    monkeypatch.setenv("PATH", os.pathsep.join([str(ahead), str(system)]))
    result = doctor.check_codex_shells(workspace)

    assert result["severity"] == "warning" and str(ahead) in result["detail"], result


def test_the_shell_check_says_nothing_where_codex_is_not_wired(tmp_path):
    assert doctor.check_codex_shells(tmp_path)["severity"] == "info"
