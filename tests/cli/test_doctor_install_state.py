"""`gaia doctor --channels` reads every Gaia channel of a throwaway machine and names where they disagree."""

import dataclasses
import json
import subprocess
import sys
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import cli._install_state as state  # noqa: E402
import cli.doctor as doctor_mod  # noqa: E402

MKT = "gaia-marketplace"
GITHUB = {"source": "github", "repo": "metraton/gaia"}
GIT_URL = {"source": "git", "url": "https://github.com/metraton/gaia.git"}


def _write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def _package(root: Path, version: str, schema: int = 75) -> Path:
    _write(root / "package.json", {"name": "@jaguilar87/gaia", "version": version})
    _write(root / "bin" / "cli" / "doctor.py", f"EXPECTED_SCHEMA_VERSION = {schema}\n")
    _write(root / "opencode" / "plugin.ts", "export const GaiaOpenCodePlugin = async () => ({})\n")
    _write(root / "opencode" / "index.ts", 'export default { id: "gaia", async setup() {} }\n')
    return root


def _tagged_clone(path: Path, tag: str) -> str:
    """A git repository at *path* whose one commit carries *tag*; returns the commit."""
    path.mkdir(parents=True)
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "release"], check=True)
    subprocess.run([*git, "tag", tag], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class Box:
    """One machine: home, Claude Code's plugin records, and a workspace."""

    def __init__(self, tmp: Path):
        self.home = tmp / "home"
        self.ws = tmp / "ws"
        self.plugins = self.home / ".claude" / "plugins"
        (self.ws / ".claude").mkdir(parents=True)
        self.settings = {"user": {}, "local": {}}
        self.known: dict = {}
        self.installed: dict = {}
        self.ledger, self.minimum = 75, 75

    def store_plan(self, db_path: str) -> dict:
        """What `gaia migrate plan --json` reports for a store at ``self.ledger``."""
        return {"database": db_path, "ledger": self.ledger, "min_code_version": self.minimum, "direction": "current",
                "chain": None, "consent_command": None, "backups": []}

    def read(self) -> dict:
        return state.read(self.machine(), store_plan=self.store_plan)

    def declare(self, source: dict, scope: str = "local", name: str = MKT) -> None:
        self.settings[scope].setdefault("extraKnownMarketplaces", {})[name] = {"source": source}

    def register(self, source: dict, name: str = MKT, location: "Path | None" = None) -> None:
        where = location or self.plugins / "marketplaces" / name
        self.known[name] = {"source": source, "installLocation": str(where)}

    def install_plugin(self, version: str, name: str = MKT, commit: str = "c" * 40, enabled: bool = True,
                       schema: int = 75) -> Path:
        root = _package(self.plugins / "cache" / name / "gaia" / version, version, schema)
        self.installed.setdefault(f"gaia@{name}", []).append({
            "scope": "local", "projectPath": str(self.ws), "installPath": str(root),
            "version": version, "gitCommitSha": commit})
        self.settings["local"].setdefault("enabledPlugins", {})[f"gaia@{name}"] = enabled
        return root

    def npm_local(self, version: str, integrity: str = "sha512-same", schema: int = 75) -> Path:
        root = _package(self.ws / "node_modules" / "@jaguilar87" / "gaia", version, schema)
        _write(self.ws / "package.json", {"dependencies": {"@jaguilar87/gaia": version}})
        lock = {"packages": {"node_modules/@jaguilar87/gaia": {
            "version": version, "integrity": integrity,
            "resolved": f"https://registry.npmjs.org/@jaguilar87/gaia/-/gaia-{version}.tgz"}}}
        _write(self.ws / "package-lock.json", lock)
        _write(self.ws / "node_modules" / ".package-lock.json", lock)
        return root

    def opencode(self, *entries) -> None:
        _write(self.ws / "opencode.json", {"plugin": [str(entry) for entry in entries]})

    def npm_entry(self) -> Path:
        return self.ws / "node_modules" / "@jaguilar87" / "gaia" / "opencode"

    def machine(self) -> "state.Machine":
        _write(self.home / ".claude" / "settings.json", self.settings["user"])
        _write(self.ws / ".claude" / "settings.local.json", self.settings["local"])
        _write(self.plugins / "known_marketplaces.json", self.known)
        _write(self.plugins / "installed_plugins.json", {"version": 2, "plugins": self.installed})
        return state.Machine(
            workspace=self.ws, user_settings=self.home / ".claude" / "settings.json",
            plugins_dir=self.plugins, opencode_global=self.home / ".config" / "opencode",
            npm_prefix=None, launcher=None, plugin_root=None, windows=False, db_path=self.home / ".gaia" / "gaia.db")


def _errors(report: dict) -> "list[str]":
    return [f["detail"] for f in report["findings"] if f["severity"] == "error"]


def _commands(plan: dict) -> "list[str]":
    return [step["command"] for step in plan["steps"] if step.get("command")]


def _snapshot(root: Path) -> dict:
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_an_aligned_machine_reads_one_version_proves_its_commit_and_changes_nothing(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.2"}
    clone = box.plugins / "marketplaces" / MKT
    commit = _tagged_clone(clone, "v5.8.0-rc.2")
    box.declare(ref)
    box.register(ref, location=clone)
    box.install_plugin("5.8.0-rc.2", commit=commit)
    box.npm_local("5.8.0-rc.2")
    box.opencode(box.npm_entry())
    machine = box.machine()
    before = _snapshot(tmp_path)

    report = state.read(machine, store_plan=box.store_plan)
    plan = state.plan(report, "5.8.0-rc.2")

    assert (report["status"], report["exit_code"], report["versions"]) == ("aligned", 0, ["5.8.0-rc.2"])
    assert _errors(report) == []
    plugin = next(c for c in report["channels"] if c["channel"] == "plugin")
    assert plugin["provenance"]["verdict"] == "match"
    assert plan["steps"] == []
    assert _snapshot(tmp_path) == before


def test_an_installed_commit_that_is_not_the_tag_commit_fails_provenance(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.2"}
    clone = box.plugins / "marketplaces" / MKT
    commit = _tagged_clone(clone, "v5.8.0-rc.2")
    box.declare(ref)
    box.register(ref, location=clone)
    box.install_plugin("5.8.0-rc.2", commit="0" * 40)

    report = box.read()

    assert report["exit_code"] == 2
    assert any("0" * 12 in e and commit[:12] in e and "v5.8.0-rc.2" in e for e in _errors(report))


def test_a_declared_git_url_against_a_registered_github_ref_is_a_split_named_on_both_sides(tmp_path):
    box = Box(tmp_path)
    box.declare({**GIT_URL, "ref": "v5.8.0-rc.2"})
    box.register({**GITHUB, "ref": "v5.8.0-rc.1"})
    box.install_plugin("5.8.0-rc.1")

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.2")

    assert report["exit_code"] == 2
    assert any("git https://github.com/metraton/gaia.git ref v5.8.0-rc.2" in e
               and "github metraton/gaia ref v5.8.0-rc.1" in e for e in _errors(report))
    commands = _commands(plan)
    assert "claude plugin marketplace add https://github.com/metraton/gaia.git#v5.8.0-rc.2 --scope local" in commands
    assert not any("metraton/gaia#" in c for c in commands)
    update = next(s for s in plan["steps"] if s.get("command") == "claude plugin update gaia@gaia-marketplace --scope local")
    assert update["cwd"] == str(box.ws)
    assert not any(s["kind"] == "edit" for s in plan["steps"])


def test_the_plugin_and_opencode_on_different_versions_is_a_split(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.npm_local("5.7.2-rc.2")
    box.opencode(box.npm_entry())

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.1")

    assert report["exit_code"] == 2
    assert report["versions"] == ["5.7.2-rc.2", "5.8.0-rc.1"]
    assert any("5.8.0-rc.1" in e and "5.7.2-rc.2" in e and "opencode" in e for e in _errors(report))
    _write(box.ws / "package.json", {"dependencies": {"@jaguilar87/gaia": "^5.7.2-rc.2"}})
    shown = state.format_report(box.read())
    assert "      declared    ^5.7.2-rc.2  package.json " + str(box.ws / "package.json") in shown
    install = next(s for s in plan["steps"] if s.get("command") == "npm install @jaguilar87/gaia@5.8.0-rc.1 --save-exact")
    assert install["cwd"] == str(box.ws)
    rewire = next(s for s in plan["steps"] if (s.get("command") or "").endswith(f"update --workspace {box.ws}"))
    assert "agent block" in rewire["detail"]
    assert not any("claude plugin" in c for c in _commands(plan))


def test_an_opencode_entry_in_a_swept_plugin_cache_folder_is_stale(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.npm_local("5.8.0-rc.1")
    stale = _package(box.plugins / "cache" / MKT / "gaia" / "5.7.0", "5.7.0")
    _write(stale / ".orphaned_at", "1762473600000")
    box.opencode(stale / "opencode" / "plugin.ts", box.npm_entry())

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.1")

    assert report["exit_code"] == 2
    assert any(str(stale) in e and "orphaned" in e for e in _errors(report))
    edit = next(s for s in plan["steps"] if s["kind"] == "edit")
    assert edit["file"] == str(box.ws / "opencode.json") and str(stale / "opencode" / "plugin.ts") in edit["detail"]


def test_a_dev_plugin_install_shows_the_source_commit_gaia_dev_recorded(tmp_path, monkeypatch):
    from gaia.install_provenance import record_install

    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia-data"))
    box = Box(tmp_path)
    dev = _package(tmp_path / "dev-plugin", "5.8.0")
    box.declare({"source": "directory", "path": str(dev)}, scope="local", name="gaia-dev")
    box.register({"source": "directory", "path": str(dev)}, name="gaia-dev", location=dev)
    box.install_plugin("5.8.0", name="gaia-dev", commit=None)
    record_install(box.ws, {"schema": 1, "commit": "d" * 40}, channel="plugin", destination=dev)

    report = box.read()

    assert report["channels"][0]["installed"][0]["commit"] == "d" * 40
    assert f"commit {'d' * 12}" in "\n".join(state.format_report(report))


@pytest.mark.parametrize("dev_enabled", [True, False])
def test_a_dev_marketplace_beside_the_real_one(tmp_path, dev_enabled):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    dev = _package(tmp_path / "dev-plugin", "5.7.2-rc.2")
    box.declare({"source": "directory", "path": str(dev)}, scope="local", name="gaia-dev")
    box.register({"source": "directory", "path": str(dev)}, name="gaia-dev", location=dev)
    box.install_plugin("5.7.2-rc.2", name="gaia-dev", enabled=dev_enabled)

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.1")

    disable = "claude plugin disable gaia@gaia-dev --scope local"
    if dev_enabled:
        assert report["exit_code"] == 2
        assert any("gaia@gaia-marketplace" in e and "gaia@gaia-dev" in e for e in _errors(report))
        assert disable in _commands(plan)
    else:
        assert (report["status"], report["exit_code"]) == ("aligned", 0)
        assert any(f["severity"] == "info" and "gaia@gaia-dev" in f["detail"] for f in report["findings"])
        assert disable not in _commands(plan)


def test_the_store_is_one_more_row_and_a_copy_it_refuses_is_a_split(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1", schema=76)
    box.npm_local("5.7.2-rc.2", schema=74)
    box.opencode(box.npm_entry())
    box.ledger, box.minimum = 76, 76

    report = box.read()
    store = next(c for c in report["channels"] if c["channel"] == "store")
    verdicts = {copy["label"]: copy["verdict"] for copy in store["copies"]}

    assert (store["schema"], verdicts["plugin gaia@gaia-marketplace"], verdicts["npm-local"]) == (76, "current", "refused")
    assert any("5.7.2-rc.2" in e and "v74" in e and "refused" in e for e in _errors(report))
    assert "gaia migrate plan" in _commands(state.plan(report, "5.8.0-rc.1"))

    box.ledger, box.minimum = 75, 70
    store = next(c for c in box.read()["channels"] if c["channel"] == "store")
    verdicts = {copy["label"]: copy["verdict"] for copy in store["copies"]}
    assert (verdicts["plugin gaia@gaia-marketplace"], verdicts["npm-local"]) == ("migrates", "writes-ahead")


def test_a_launcher_on_an_older_plugin_cache_folder_is_removed_not_moved(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0")
    old = _package(box.plugins / "cache" / MKT / "gaia" / "5.8.0-rc.3", "5.8.0-rc.3")
    link = box.home / ".local" / "bin" / "gaia"
    link.parent.mkdir(parents=True)
    link.symlink_to(_write(old / "bin" / "gaia", "#!/usr/bin/env python3\n"))

    report = state.read(dataclasses.replace(box.machine(), launcher=link), store_plan=box.store_plan)
    plan = state.plan(report, "5.8.0")

    assert any(str(old) in e and "stale" in e for e in _errors(report))
    assert f"rm {link}" in _commands(plan)
    assert not any("--path" in command for command in _commands(plan))


def test_a_launcher_at_the_target_version_is_still_out_of_rule_and_removed(tmp_path):
    box = Box(tmp_path)
    current = _package(tmp_path / "npm-global" / "lib" / "node_modules" / "@jaguilar87" / "gaia", "5.8.0")
    link = box.home / ".local" / "bin" / "gaia"
    link.parent.mkdir(parents=True)
    link.symlink_to(_write(current / "bin" / "gaia", "#!/usr/bin/env python3\n"))

    report = state.read(dataclasses.replace(box.machine(), launcher=link), store_plan=box.store_plan)

    assert f"rm {link}" in _commands(state.plan(report, "5.8.0"))


def test_the_launcher_step_on_windows_removes_each_launcher_file():
    cache = "C:\\Users\\j\\.claude\\plugins\\cache\\gaia-marketplace\\gaia\\"
    report = {"workspace": "C:\\Users\\j\\ws", "windows": True, "errors": 1, "channels": [
        {"channel": "launcher", "kind": "plugin-cache",
         "running": {"version": "5.8.0-rc.3", "path": "C:\\Users\\j\\.local\\bin\\gaia.cmd",
                     "root": cache + "5.8.0-rc.3"}}]}

    assert _commands(state.plan(report, "5.8.0")) == [
        "Remove-Item -LiteralPath 'C:\\Users\\j\\.local\\bin\\gaia.cmd'"]


def test_a_report_with_an_error_no_step_closes_never_reads_as_nothing_to_change(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.2"}
    clone = box.plugins / "marketplaces" / MKT
    _tagged_clone(clone, "v5.8.0-rc.2")
    box.declare(ref)
    box.register(ref, location=clone)
    box.install_plugin("5.8.0-rc.2", commit="0" * 40)

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.2")
    shown = "\n".join(state.format_plan(plan))

    assert (report["errors"], plan["steps"]) == (1, [])
    assert "nothing to change" not in shown and "1 error(s)" in shown


def test_windows_paths_and_sources_are_read_by_their_form():
    entry = r"C:\Users\j\.claude\plugins\cache\gaia-marketplace\gaia\5.7.0\opencode\plugin.ts"
    assert state.cache_entry(entry) == ("gaia-marketplace", "5.7.0")
    assert state.same_path(r"C:\Users\J\WS", "c:/users/j/ws/", windows=True)
    assert not state.same_path("/home/J/ws", "/home/j/ws", windows=False)
    assert state.spelled_source({**GIT_URL, "ref": "v1"}, "v2") == "https://github.com/metraton/gaia.git#v2"
    assert state.spelled_source(GITHUB, "v2") == "metraton/gaia#v2"


def _doctor(box: Box, monkeypatch, capsys, channels: bool = True, target: "str | None" = None) -> "tuple[int, dict]":
    monkeypatch.setattr(doctor_mod, "_USER_SETTINGS_PATH", box.home / ".claude" / "settings.json")
    monkeypatch.setattr(doctor_mod, "_INSTALLED_PLUGINS_PATH", box.plugins / "installed_plugins.json")
    monkeypatch.setattr(doctor_mod, "_KNOWN_MARKETPLACES_PATH", box.plugins / "known_marketplaces.json")
    for var in ("CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_PLUGIN_CACHE_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(box.home))
    monkeypatch.setenv("PATH", str(box.home / "empty-bin"))
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(box.home / "npm-global"))
    monkeypatch.delenv("GAIA_DATA_DIR", raising=False)
    monkeypatch.setenv("GAIA_DB", str(box.home / ".gaia" / "gaia.db"))
    args = Namespace(workspace=str(box.ws), json=True, fix=False, channels=channels, target=target)
    code = doctor_mod.cmd_doctor(args)
    return code, json.loads(capsys.readouterr().out)


def test_doctor_channels_exits_with_the_install_verdict_alone(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.machine()
    code, out = _doctor(box, monkeypatch, capsys)
    assert (code, out["status"]) == (0, "aligned")

    box.npm_local("5.7.2-rc.2")
    box.opencode(box.npm_entry())
    box.machine()
    code, out = _doctor(box, monkeypatch, capsys)
    assert (code, out["status"]) == (2, "split")


def test_doctor_target_prints_the_plan_and_runs_nothing(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref)
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.machine()
    before = _snapshot(tmp_path)

    code, out = _doctor(box, monkeypatch, capsys, channels=False, target="5.8.0-rc.2")
    plan = out["plan"]

    assert (code, plan["target"]) == (0, "5.8.0-rc.2")
    assert "claude plugin marketplace add metraton/gaia#v5.8.0-rc.2 --scope local" in _commands(plan)
    edit = next(s for s in plan["steps"] if s["kind"] == "edit")
    assert edit["file"] == str(box.ws / ".claude" / "settings.local.json") and "v5.8.0-rc.2" in edit["detail"]
    assert _snapshot(tmp_path) == before


def test_a_plugin_registered_for_the_user_is_moved_into_the_folder_not_upgraded(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.declare(ref, scope="user")
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.installed[f"gaia@{MKT}"][0]["scope"] = "user"
    box.settings["user"]["enabledPlugins"] = box.settings["local"].pop("enabledPlugins")

    report = box.read()
    plan = state.plan(report, "5.8.0-rc.2")
    commands = _commands(plan)

    footprint = [f["detail"] for f in report["findings"] if f["channel"] == "footprint"]
    assert len(footprint) == 3 and all("--scope local" in detail for detail in footprint)
    assert not any("--scope user" in c and ("add" in c or "update" in c) for c in commands)
    assert [c for c in commands if c.startswith("claude plugin")] == [
        "claude plugin marketplace add metraton/gaia#v5.8.0-rc.2 --scope local",
        f"claude plugin uninstall gaia@{MKT} --scope user",
        f"claude plugin install gaia@{MKT} --scope local",
        f"claude plugin disable gaia@{MKT} --scope user",
        f"claude plugin enable gaia@{MKT} --scope local",
    ]
    assert all(s["cwd"] == str(box.ws) for s in plan["steps"] if (s["command"] or "").startswith("claude plugin"))
    remove = next(s for s in plan["steps"] if s["kind"] == "edit")
    assert remove["file"] == str(box.home / ".claude" / "settings.json") and "remove" in remove["detail"]


def test_doctor_warns_on_gaia_registered_for_every_folder_and_names_the_move(tmp_path, monkeypatch):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    monkeypatch.setattr(doctor_mod, "_install_report", lambda _root: box.read())
    assert doctor_mod.check_machine_wide_registration(box.ws)["severity"] == "pass"

    box.declare(ref, scope="user")
    result = doctor_mod.check_machine_wide_registration(box.ws)

    assert result["severity"] == "warning"
    assert str(box.home / ".claude" / "settings.json") in result["detail"]
    assert "--scope local" in result["fix"]


def test_plain_doctor_flags_a_plugin_installed_and_enabled_at_project_scope_with_its_move(tmp_path):
    box = Box(tmp_path)
    ref = {**GITHUB, "ref": "v5.8.0-rc.1"}
    box.register(ref)
    box.install_plugin("5.8.0-rc.1")
    box.installed[f"gaia@{MKT}"][0]["scope"] = "project"
    project_settings = box.ws / ".claude" / "settings.json"
    _write(project_settings, {"extraKnownMarketplaces": {MKT: {"source": ref}},
                              "enabledPlugins": box.settings["local"].pop("enabledPlugins")})

    footprint = [f["detail"] for f in box.read()["findings"] if f["channel"] == "footprint"]

    assert len(footprint) == 3, footprint
    assert all("--scope local" in detail for detail in footprint)
    assert any(f"claude plugin uninstall gaia@{MKT} --scope project" in detail for detail in footprint)
    assert any(f"claude plugin disable gaia@{MKT} --scope project" in detail for detail in footprint)
    assert any(str(project_settings) in detail for detail in footprint)


def test_a_global_npm_copy_and_a_global_opencode_entry_are_flagged_with_their_move(tmp_path):
    box = Box(tmp_path)
    prefix = tmp_path / "npm-prefix"
    global_root = _package(prefix / "lib" / "node_modules" / "@jaguilar87" / "gaia", "5.8.0-rc.1")
    _write(box.home / ".config" / "opencode" / "opencode.json",
           {"plugin": [str(global_root / "opencode" / "plugin.ts")]})
    (global_root / "opencode").mkdir(exist_ok=True)
    (global_root / "opencode" / "plugin.ts").write_text("")
    machine = dataclasses.replace(box.machine(), npm_prefix=prefix)

    report = state.read(machine, store_plan=box.store_plan)
    plan = state.plan(report, "5.8.0-rc.2")

    assert {f["channel"] for f in report["findings"] if f["severity"] == "warning"} >= {"footprint"}
    assert f"npm uninstall -g {state.PACKAGE}" in _commands(plan)
    assert not any(c.startswith("npm install -g") for c in _commands(plan))
    edit = next(s for s in plan["steps"] if s["kind"] == "edit" and s["channel"] == "opencode")
    assert edit["file"] == str(box.home / ".config" / "opencode" / "opencode.json")
    assert "gaia install --channel opencode" in edit["detail"]


def _server_run(run: str, plugin_dir: Path, when: datetime, *lines: str, level: str = "info") -> "list[str]":
    """An OpenCode 2.6.1 server run as its log spells it; *lines* are (kind) loaded or failed."""
    stamp = when.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    out = [f'timestamp={stamp} level=INFO run={run} message="cli starting" version=2.6.1 channel=latest '
           f'local=false args="[\\"--log-level\\",\\"{level}\\",\\"serve\\"]" role=cli']
    for kind in lines:
        if kind == "loaded":
            out.append(f'timestamp={stamp} level=INFO run={run} msg="loading plugin" id={plugin_dir} '
                       f'entrypoint=file://{plugin_dir}/index.ts http.span=110 role=server')
        else:
            out.append(f'timestamp={stamp} level=WARN run={run} message="failed to load plugin" target={plugin_dir} '
                       'ref=err_1 cause="Cause([Die(Error: no default export)])" role=server')
    return out


def _opencode_box(tmp_path, *runs) -> "tuple[Box, state.Machine]":
    box = Box(tmp_path)
    box.npm_local("5.10.0")
    _write(box.ws / "opencode.json", {"plugins": [str(box.npm_entry())]})
    log = _write(tmp_path / "opencode.log", "\n".join(line for run in runs for line in run(box.npm_entry())) + "\n")
    return box, dataclasses.replace(box.machine(), opencode_log=log)


_LATER = datetime.now(timezone.utc) + timedelta(minutes=5)
_EARLIER = datetime.now(timezone.utc) - timedelta(days=1)


def _opencode_session(tmp_path, monkeypatch, root: Path, *, env: bool = True, pinned: "Path | None" = None) -> None:
    from gaia.hooks_build import pinned_build  # noqa: PLC0415

    _write(root / "hooks" / "pre_tool_use.py", "")
    entry = {"host": "opencode", "last_heartbeat": 0}
    if pinned is not None:
        entry["pinned_build"] = pinned_build(pinned / "hooks")
    registry = _write(tmp_path / "session_registry.json", {"sessions": {"ses_root": entry}})
    monkeypatch.setattr(doctor_mod, "_SESSION_REGISTRY_PATH", registry)
    for name, value in (("GAIA_HOST_SESSION_ID", "ses_child"), ("GAIA_HOST_ROOT_SESSION_ID", "ses_root")):
        monkeypatch.setenv(name, value) if env else monkeypatch.delenv(name, raising=False)


def test_doctor_reads_the_server_log_load_line_with_the_host_version(tmp_path, monkeypatch):
    box, machine = _opencode_box(tmp_path, lambda d: _server_run("47fbae96", d, _LATER, "loaded"))
    root = box.npm_entry().parent
    _opencode_session(tmp_path, monkeypatch, root, pinned=root)

    report = state.read(machine, store_plan=box.store_plan)

    host = next(c for c in report["channels"] if c["channel"] == "opencode")["entries"][0]["host"]
    assert host["state"] == "loaded" and host["host_version"] == "2.6.1"
    printed = "\n".join(state.format_report(report))
    assert 'msg="loading plugin"' in printed and f"entrypoint=file://{box.npm_entry()}/index.ts" in printed
    assert "not observable" not in printed
    monkeypatch.setattr(doctor_mod, "_install_report", lambda root: report)
    check = doctor_mod.check_opencode_plugin_load(box.ws)
    assert check["severity"] == "pass", check
    assert "OpenCode 2.6.1" in check["detail"] and str(tmp_path / "opencode.log") in check["detail"]
    assert "session ses_root" in check["detail"] and str(root) in check["detail"]


@pytest.mark.parametrize("session", ["no-session-in-this-shell", "session-never-pinned", "pinned-from-another-copy"])
def test_a_logged_load_is_no_pass_unless_gaias_plugin_ran_in_this_session(tmp_path, monkeypatch, session):
    """OpenCode logs loading a plugin file that runs none of Gaia (host contract A8's mute leg) as it logs Gaia's."""
    box, machine = _opencode_box(tmp_path, lambda d: _server_run("47fbae96", d, _LATER, "loaded"))
    root = box.npm_entry().parent
    other = _package(tmp_path / "other-copy", "5.9.0")
    _write(other / "hooks" / "pre_tool_use.py", "# another build\n")
    _opencode_session(tmp_path, monkeypatch, root, env=session != "no-session-in-this-shell",
                      pinned={"session-never-pinned": None, "pinned-from-another-copy": other}.get(session, root))
    report = state.read(machine, store_plan=box.store_plan)
    monkeypatch.setattr(doctor_mod, "_install_report", lambda root: report)

    check = doctor_mod.check_opencode_plugin_load(box.ws)

    assert check["severity"] != "pass", check
    assert "OpenCode 2.6.1" in check["detail"], check


def test_a_load_failure_after_the_load_line_is_an_error(tmp_path):
    box, machine = _opencode_box(tmp_path, lambda d: _server_run("2ccfe3ae", d, _LATER, "loaded", "failed"))

    report = state.read(machine, store_plan=box.store_plan)

    assert any("failed to load Gaia" in e and "run 2ccfe3ae" in e for e in _errors(report))


@pytest.mark.parametrize("runs", [
    [lambda d: _server_run("bb388a69", d, _LATER, level="warn")],
    [lambda d: _server_run("old00001", d, _EARLIER, "loaded")],
], ids=["desktop-warn-server", "line-older-than-the-copy"])
def test_no_load_line_for_this_copy_is_reported_unlogged_never_loaded(tmp_path, monkeypatch, runs):
    box, machine = _opencode_box(tmp_path, *runs)

    report = state.read(machine, store_plan=box.store_plan)

    host = next(c for c in report["channels"] if c["channel"] == "opencode")["entries"][0]["host"]
    assert host["state"] == "unlogged" and "--log-level warn" in host["detail"]
    monkeypatch.setattr(doctor_mod, "_install_report", lambda root: report)
    assert doctor_mod.check_opencode_plugin_load(box.ws)["severity"] == "info"
