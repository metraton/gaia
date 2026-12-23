"""`gaia doctor` on a folder where `gaia install` wired only Codex or only OpenCode: healthy when that wiring stands, critical when a piece of it is gone."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO / "bin") not in sys.path:
    sys.path.insert(0, str(_REPO / "bin"))

from cli import _codex_install, history, metrics, status  # noqa: E402

_HOSTS = ("codex", "opencode")
_SHIPPED = ["package.json", *(
    name.rstrip("/") for name in json.loads((_REPO / "package.json").read_text(encoding="utf-8"))["files"])]


def _gaia(folder: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("CODEX", "GAIA_", "CLAUDE", "OPENCODE", "XDG_"))}
    root = folder.parent
    env.update(HOME=str(root / "home"), USERPROFILE=str(root / "home"), CODEX_HOME=str(root / "codex_home"),
               GAIA_DATA_DIR=str(root / "data"), PATH=os.pathsep.join([str(root / "bin"), env.get("PATH", "")]))
    package = folder / "node_modules" / "@jaguilar87" / "gaia"
    return subprocess.run([sys.executable, str(package / "bin" / "gaia"), *args], cwd=str(cwd or folder), env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300, check=False)


def _doctor(folder: Path, *args: str) -> tuple[int, dict]:
    run = _gaia(folder, "doctor", "--json", *args)
    assert run.stdout.strip(), run.stderr
    report = json.loads(run.stdout)
    return run.returncode, {**report, "by_name": {check["name"]: check for check in report["checks"]}}


def _errors(report: dict) -> dict:
    return {check["name"]: check["detail"] for check in report["checks"] if check["severity"] == "error"}


@pytest.fixture(scope="module", params=_HOSTS)
def installed(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(f"only-{request.param}").resolve()
    folder = root / "ws"
    for made in (folder, root / "home", root / "codex_home", root / "bin"):
        made.mkdir()
    printed = f"echo codex-cli {'.'.join(map(str, _codex_install.MIN_VERSION))}"
    stand_in = root / "bin" / ("codex.cmd" if sys.platform == "win32" else "codex")
    stand_in.write_text(f"@{printed}\r\n" if sys.platform == "win32" else f"#!/bin/sh\n{printed}\n")
    stand_in.chmod(0o755)
    package = folder / "node_modules" / "@jaguilar87" / "gaia"
    package.mkdir(parents=True)
    for name in _SHIPPED:
        source = _REPO / name
        if source.is_dir():
            shutil.copytree(source, package / name, ignore=shutil.ignore_patterns("__pycache__"))
        elif source.is_file():
            shutil.copyfile(source, package / name)
    version = json.loads((package / "package.json").read_text(encoding="utf-8"))["version"]
    (folder / "package.json").write_text(json.dumps({"dependencies": {"@jaguilar87/gaia": version}}))
    run = _gaia(folder, "install", "--channel", request.param)
    assert run.returncode == 0, run.stderr
    assert not (folder / ".claude").exists(), "an install without Claude Code writes no .claude"
    return request.param, folder


def test_a_healthy_install_reports_no_error(installed):
    host, folder = installed

    code, report = _doctor(folder)

    assert _errors(report) == {}
    assert code == 0
    assert host in report["by_name"]["Workspace initialized"]["detail"]
    assert host in report["by_name"]["Install channel"]["detail"]
    assert report["by_name"]["Install channel"]["severity"] == "pass"


def test_a_plugin_the_user_enabled_elsewhere_does_not_make_this_a_claude_code_folder(installed):
    host, folder = installed
    settings = folder.parent / "home" / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"enabledPlugins": {"gaia@somewhere": True}}))
    try:
        _, report = _doctor(folder)
    finally:
        shutil.rmtree(settings.parent)

    assert report["by_name"]["Workspace initialized"]["severity"] == "pass"
    assert host in report["by_name"]["Workspace initialized"]["detail"]
    assert "Hook files" not in _errors(report)


def test_the_claude_code_checks_say_they_did_not_run(installed):
    _, folder = installed

    _, report = _doctor(folder)

    for name in ("Identity", "Settings", "Hook registrations", "Hook files", "Symlinks", "Plugin registered"):
        assert report["by_name"][name]["severity"] == "info"
        assert "Claude Code" in report["by_name"][name]["detail"]


def test_workspace_names_that_folder(installed, tmp_path):
    _, folder = installed

    code, report = _doctor(folder, "--workspace", str(folder))
    refused = _gaia(folder, "doctor", "--workspace", str(tmp_path))

    assert code == 0, _errors(report)
    assert refused.returncode == 2 and str(tmp_path) in refused.stderr


def test_update_and_uninstall_take_this_folder_over_one_above_it_that_has_a_claude_folder(installed):
    _, folder = installed
    above = folder.parent / ".claude"
    above.mkdir()
    try:
        update = _gaia(folder, "update")
        uninstall = _gaia(folder, "uninstall", "--dry-run", "--json")
    finally:
        shutil.rmtree(above)

    assert json.loads(uninstall.stdout)["workspace"] == str(folder)
    assert update.returncode == 0, update.stderr


@pytest.mark.parametrize("above", (None, ".claude", ".claude/project-context"))
def test_the_reports_and_the_context_scan_preview_use_this_folder(installed, above, monkeypatch):
    _, folder = installed
    inside = folder / "src"
    inside.mkdir()
    if above:
        (folder.parent / above).mkdir(parents=True)
    for name in ("INIT_CWD", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(inside)
    try:
        reports = {name: _gaia(folder, name, "--json", cwd=inside) for name in ("status", "history", "metrics")}
        roots = [module._find_project_root() for module in (status, history, metrics)]
        scan = _gaia(folder, "context", "scan", "--dry-run", "--json", cwd=inside)
    finally:
        monkeypatch.chdir(folder)
        inside.rmdir()
        if above:
            shutil.rmtree(folder.parent / ".claude")

    assert {name: run.returncode for name, run in reports.items()} == dict.fromkeys(reports, 0)
    assert roots == [folder] * 3
    assert json.loads(scan.stdout).get("project_root") == str(folder)


_BREAKS = {
    "codex": (".codex/agents/developer.toml", ".codex/config.toml", ".codex/hooks.json"),
    "opencode": ("opencode.json", ".opencode/skills"),
}


def test_a_missing_piece_of_the_wiring_is_an_error(installed):
    host, folder = installed
    for relative in _BREAKS[host]:
        kept, away = folder / relative, folder.parent / "away"
        kept.rename(away)
        try:
            code, report = _doctor(folder)
        finally:
            away.rename(kept)

        assert code == 2, relative
        assert relative in _errors(report)["Workspace initialized"]


def test_a_package_that_is_gone_from_under_the_wiring_is_an_error(installed):
    host, folder = installed
    package = folder / "node_modules" / "@jaguilar87" / "gaia"
    skills, away = package / "skills", folder.parent / "away"
    skills.rename(away)
    try:
        code, report = _doctor(folder)
    finally:
        away.rename(skills)

    assert code == 2
    assert f".{host}/skills" in _errors(report)["Workspace initialized"]


def test_a_folder_that_also_has_claude_code_is_judged_on_it(installed):
    _, folder = installed
    (folder / ".claude").mkdir()
    (folder / ".claude" / "settings.local.json").write_text(json.dumps({"agent": "gaia-orchestrator"}))
    try:
        code, report = _doctor(folder)
    finally:
        shutil.rmtree(folder / ".claude")

    assert code == 2
    assert {"Workspace initialized", "Hook registrations", "Hook files"} <= set(_errors(report))
