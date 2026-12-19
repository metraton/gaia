"""
Tests for bin/cli/dev.py -- `gaia dev` subcommand.

Smoke tests + orchestration tests (mocked), plus one isolated real
end-to-end pack -> install -> wire run.

Hygiene (per prior-session incident): every test that touches install/pack
state uses a `tempfile.TemporaryDirectory()` workspace and, for anything
that could bootstrap a DB, monkeypatches `GAIA_DATA_DIR`/`GAIA_DB` to a tmp
path. Nothing here ever writes to the real `~/.gaia` or the repo's own
`.claude/`.
"""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

_BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

from cli import dev as dev_mod  # noqa: E402
from cli.dev import (  # noqa: E402
    register,
    cmd_dev,
    default_pack_dest,
    detect_package_manager,
    install_tarball,
    wire_workspace_via_installed_gaia,
    content_address_tarball,
    prune_sibling_tarballs,
    rewrite_workspace_dep_spec,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def isolated_provenance(monkeypatch):
    """Keep mocked install tests independent of the separately exercised recorder."""
    monkeypatch.setattr(dev_mod.install_provenance, "capture_source", lambda *a, **k: {})
    monkeypatch.setattr(dev_mod.install_provenance, "record_install", lambda *a, **k: None)


@pytest.fixture
def isolated_dev_policy(tmp_path, monkeypatch, _isolate_gaia_data_dir):
    """Keep policy tests off personal state and reject unmocked runners."""
    from gaia import project

    monkeypatch.setattr(project, "git_common_dir", lambda *a, **k: None)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GAIA_DB", str(tmp_path / "data" / "gaia.db"))
    monkeypatch.setattr(dev_mod.subprocess, "run", lambda *a, **k: pytest.fail("unexpected external runner"))
    monkeypatch.setattr(dev_mod, "record_dev_build", lambda *a: None)
    monkeypatch.setattr(dev_mod, "_print_convergence_report", lambda *a, **k: {})
    monkeypatch.setattr(dev_mod, "rewrite_workspace_dep_spec", lambda *a: {
        "action": "noop", "path": "package.json", "details": "mock spec matches",
    })


from tests.conftest import copy_package_tree, require_tool


@pytest.mark.usefixtures("isolated_dev_policy")
class TestSimpleDevPolicy:
    @pytest.mark.parametrize("host", ["unknown", "all"])
    def test_internal_helpers_validate_host_before_effects(self, tmp_path, host):
        with patch.object(dev_mod._pack_helpers, "pack_tarball") as pack:
            with pytest.raises(ValueError):
                dev_mod._run_pack_mode(tmp_path, quiet=True, verbose=False,
                                       host=host, keep_tarball=False, pack_dest=None)
            with pytest.raises(ValueError):
                wire_workspace_via_installed_gaia(tmp_path, host=host)
        pack.assert_not_called()

    @pytest.mark.parametrize("overrides", [{"host": "all"}, {"host": "unknown"}, {"host": None}])
    def test_invalid_host_has_no_pack_effects(self, tmp_path, overrides):
        args = argparse.Namespace(workspace=str(tmp_path), **overrides)
        with patch.object(dev_mod, "_run_pack_mode") as pack:
            assert cmd_dev(args) == 1
        pack.assert_not_called()

    @pytest.mark.parametrize("kind", ["missing", "file"])
    def test_workspace_validation_precedes_pack(self, tmp_path, kind):
        target = tmp_path / kind
        if kind == "file":
            target.write_text("sentinel")
        with patch.object(dev_mod, "_run_pack_mode") as pack:
            assert cmd_dev(argparse.Namespace(channel="npm", workspace=str(target))) == 1
        pack.assert_not_called()

    @pytest.mark.parametrize("host", ["claude_code", "opencode"])
    def test_explicit_host_and_workspace_fallback(self, tmp_path, monkeypatch, host):
        cwd = tmp_path / "ws"
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        monkeypatch.delenv("INIT_CWD", raising=False)
        for use_init in (False, True):
            target = cwd
            if use_init:
                target = tmp_path / "init"
                target.mkdir()
                monkeypatch.setenv("INIT_CWD", str(target))
            with patch.object(dev_mod, "_run_pack_mode", return_value=0) as pack:
                assert cmd_dev(argparse.Namespace(host=host)) == 0
            assert pack.call_args.args[0] == target
            assert pack.call_args.kwargs["host"] == host

# ---------------------------------------------------------------------------
# register() / argparse
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures("isolated_dev_policy")
class TestRecoveryPrerequisites:
    @pytest.mark.parametrize("pm", ["npm", "pnpm"])
    def test_anchor_failure_stops_package_manager(self, tmp_path, pm):
        with patch.object(dev_mod.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 2, "", "init failed")) as runner:
            res = install_tarball(tmp_path, tmp_path / "pkg.tgz", package_manager=pm)
        assert res["action"] == "error"
        assert runner.call_count == 1
        assert runner.call_args.args[0] == ["npm", "init", "-y"]

    @pytest.mark.parametrize("pm", ["npm", "pnpm"])
    def test_runner_failure_is_not_reported_as_recovery(self, tmp_path, pm):
        manifest = tmp_path / "package.json"
        manifest.write_text('{"dependencies":{"foreign":"1"}}')
        lock = tmp_path / ("pnpm-lock.yaml" if pm == "pnpm" else "package-lock.json")
        lock.write_text("old lock")

        def failed_runner(command, **kwargs):
            assert command[0] == pm
            assert Path(kwargs["cwd"]) == tmp_path
            lock.write_text("package manager partial effect")
            return subprocess.CompletedProcess(command, 1, "", "injected failure")

        with patch.object(dev_mod.subprocess, "run", side_effect=failed_runner):
            res = install_tarball(tmp_path, tmp_path / "pkg.tgz", package_manager=pm)
        assert res["action"] == "error"
        assert manifest.read_text() == '{"dependencies":{"foreign":"1"}}'
        assert lock.read_text() == "package manager partial effect"

    def test_fresh_pack_attempt_cannot_overwrite_foreign_basename(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        custom = tmp_path / "custom"
        custom.mkdir()
        foreign = custom / "jaguilar87-gaia-1.tgz"
        foreign.write_bytes(b"foreign")

        def pack(source, dest_dir):
            assert dest_dir.parent == custom
            assert dest_dir != custom
            output = dest_dir / foreign.name
            output.write_bytes(b"new")
            return {"action": "created", "path": str(output), "details": "mock",
                    "tarball": output, "name": "gaia", "version": "1"}

        with patch.object(dev_mod._pack_helpers, "pack_tarball", side_effect=pack), \
             patch.object(dev_mod, "install_tarball", return_value={
                 "action": "error", "path": "x", "details": "injected",
             }):
            assert cmd_dev(argparse.Namespace(channel="npm", workspace=str(workspace), pack_dest=str(custom))) == 1
        assert foreign.read_bytes() == b"foreign"
        assert len(list(custom.glob("attempt-*/*.tgz"))) == 1

    @pytest.mark.parametrize("kind", ["npm-directory", "source-link", "pnpm-store-link", "broken-link"])
    def test_existing_package_requires_provenance_before_pack(self, tmp_path, kind):
        package = tmp_path / "node_modules" / "@jaguilar87" / "gaia"
        package.parent.mkdir(parents=True)
        if kind == "npm-directory":
            package.mkdir()
            (package / "package.json").write_text('{"name":"@jaguilar87/gaia"}')
        else:
            source = tmp_path / ("node_modules/.pnpm/gaia/node_modules/@jaguilar87/gaia"
                                 if kind == "pnpm-store-link" else "source")
            if kind != "broken-link":
                source.mkdir(parents=True)
            package.symlink_to(source)
        manifest = tmp_path / "package.json"
        manifest.write_text('{"dependencies":{"foreign":"1"}}')
        lock = tmp_path / "pnpm-lock.yaml"
        lock.write_text("foreign lock sentinel")
        with patch.object(dev_mod._pack_helpers, "pack_tarball") as pack, \
             patch.object(dev_mod, "install_tarball") as install, \
             patch.object(dev_mod, "wire_workspace_via_installed_gaia") as wire:
            assert cmd_dev(argparse.Namespace(channel="npm", workspace=str(tmp_path))) == 1
        pack.assert_not_called()
        install.assert_not_called()
        wire.assert_not_called()
        assert package.exists() or package.is_symlink()
        assert manifest.read_text() == '{"dependencies":{"foreign":"1"}}'
        assert lock.read_text() == "foreign lock sentinel"

    @pytest.mark.parametrize("pm", ["npm", "pnpm"])
    @pytest.mark.parametrize("stage", ["install", "spec", "wire"])
    @pytest.mark.parametrize("action", ["skipped", "error"])
    def test_failed_stage_retains_artifacts_without_success(self, tmp_path, pm, stage, action, capsys):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        dest = tmp_path / "custom-pack"
        dest.mkdir()
        old = dest / "jaguilar87-gaia-previous.tgz"
        foreign = dest / "foreign.tgz"
        old.write_bytes(b"rollback package")
        foreign.write_bytes(b"foreign package")
        tarball = dest / "new.tgz"
        tarball.write_bytes(b"new package")
        calls = []

        def result(name):
            def run(*args, **kwargs):
                calls.append(name)
                return {"action": action if stage == name else "created",
                        "path": "x", "details": name, "package_manager": pm}
            return run

        with patch.object(dev_mod._pack_helpers, "pack_tarball", return_value={
            "action": "created", "path": str(tarball), "details": "mock pack",
            "tarball": tarball, "name": "@jaguilar87/gaia", "version": "1",
        }), patch.object(dev_mod, "install_tarball", side_effect=result("install")), \
             patch.object(dev_mod, "rewrite_workspace_dep_spec", side_effect=result("spec")), \
             patch.object(dev_mod, "wire_workspace_via_installed_gaia", side_effect=result("wire")), \
             patch.object(dev_mod, "record_dev_build") as build:
            assert cmd_dev(argparse.Namespace(channel="npm", workspace=str(workspace), pack_dest=str(dest))) == 1
        assert calls == ["install", "spec", "wire"][:["install", "spec", "wire"].index(stage) + 1]
        assert old.read_bytes() == b"rollback package"
        assert foreign.read_bytes() == b"foreign package"
        build.assert_not_called()
        assert "Restart" not in capsys.readouterr().out

    def test_cleanup_retains_foreign_symlink_and_rollback_artifact(self, tmp_path):
        keep = tmp_path / "new.tgz"
        old = tmp_path / "gaia-old.tgz"
        foreign = tmp_path / "foreign.tgz"
        keep.write_bytes(b"new")
        old.write_bytes(b"old")
        foreign.symlink_to(old)
        assert prune_sibling_tarballs(keep) == []
        assert old.read_bytes() == b"old"
        assert foreign.is_symlink()


class TestRegisterSubcommand(unittest.TestCase):
    def test_register_creates_dev_parser(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["dev"])
        self.assertEqual(args.subcommand, "dev")
        self.assertIsNone(args.channel)
        self.assertIsNone(args.host)

    def test_invalid_host_rejected_at_parse_time(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        with self.assertRaises(SystemExit):
            parser.parse_args(["dev", "--host", "bogus"])

    def test_workspace_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["dev", "--workspace", "/tmp/ws"])
        self.assertEqual(args.workspace, "/tmp/ws")

    def test_opencode_host_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["dev", "--host", "opencode"])
        self.assertEqual(args.host, "opencode")

    def test_keep_tarball_and_pack_dest_flags(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["dev", "--keep-tarball", "--pack-dest", "/tmp/dest"])
        self.assertTrue(args.keep_tarball)
        self.assertEqual(args.pack_dest, "/tmp/dest")


class TestHelpOutput(unittest.TestCase):
    def test_help_lists_dev_subcommand(self):
        parser = argparse.ArgumentParser(prog="gaia")
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        buf = io.StringIO()
        with redirect_stdout(buf):
            parser.print_help()
        self.assertIn("dev", buf.getvalue())

    def test_dev_help_exits_zero_without_side_effects(self):
        parser = argparse.ArgumentParser(prog="gaia")
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        with patch("cli.dev._pack_helpers.pack_tarball") as mock_pack:
            with self.assertRaises(SystemExit) as cm:
                parser.parse_args(["dev", "--help"])
            self.assertEqual(cm.exception.code, 0)
            mock_pack.assert_not_called()


# ---------------------------------------------------------------------------
# detect_package_manager
# ---------------------------------------------------------------------------

class TestDetectPackageManager(unittest.TestCase):
    def test_defaults_to_npm(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(detect_package_manager(Path(tmp)), "npm")

    def test_pnpm_lockfile_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pnpm-lock.yaml").write_text("")
            self.assertEqual(detect_package_manager(Path(tmp)), "pnpm")

    def test_pnpm_workspace_yaml_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pnpm-workspace.yaml").write_text("")
            self.assertEqual(detect_package_manager(Path(tmp)), "pnpm")


# ---------------------------------------------------------------------------
# default_pack_dest -- stable, persistent per-workspace pack destination
# ---------------------------------------------------------------------------

class TestDefaultPackDest(unittest.TestCase):
    """Regression coverage for the tempfile.TemporaryDirectory() incident:

    the old default deleted the pack destination before `gaia dev` even
    returned, but that same path is recorded as a `file:` dependency in the
    consumer workspace's package.json/pnpm-lock.yaml -- so the next
    `pnpm install` failed with ENOENT. `default_pack_dest` must be a pure
    function of (workspace, GAIA_DATA_DIR) so the same workspace always
    resolves to the same stable path.
    """

    def test_pure_function_same_input_same_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            gaia_data_dir = Path(tmp) / "gaia-data"
            workspace = Path(tmp) / "ws"
            workspace.mkdir()

            with patch.dict(os.environ, {"GAIA_DATA_DIR": str(gaia_data_dir)}):
                first = default_pack_dest(workspace)
                second = default_pack_dest(workspace)

            self.assertEqual(first, second)

    def test_result_is_under_cache_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            gaia_data_dir = Path(tmp) / "gaia-data"
            workspace = Path(tmp) / "ws"
            workspace.mkdir()

            with patch.dict(os.environ, {"GAIA_DATA_DIR": str(gaia_data_dir)}):
                result = default_pack_dest(workspace)

            self.assertTrue(
                str(result).startswith(str(gaia_data_dir / "cache")),
                f"{result} is not under {gaia_data_dir / 'cache'}",
            )

    def test_different_gaia_data_dir_changes_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            dir_a = Path(tmp) / "data-a"
            dir_b = Path(tmp) / "data-b"

            with patch.dict(os.environ, {"GAIA_DATA_DIR": str(dir_a)}):
                result_a = default_pack_dest(workspace)
            with patch.dict(os.environ, {"GAIA_DATA_DIR": str(dir_b)}):
                result_b = default_pack_dest(workspace)

            self.assertNotEqual(result_a, result_b)


# ---------------------------------------------------------------------------
# install_tarball (mocked subprocess)
# ---------------------------------------------------------------------------

class TestInstallTarball(unittest.TestCase):
    def test_npm_install_invoked_with_expected_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "package.json").write_text("{}")
            tarball = Path(tmp) / "pkg.tgz"
            tarball.write_bytes(b"x")

            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["cwd"] = kwargs.get("cwd")
                return subprocess.CompletedProcess(cmd, 0, "added 1 package", "")

            with patch("cli.dev.subprocess.run", side_effect=fake_run):
                res = install_tarball(workspace, tarball, package_manager="npm")

            self.assertEqual(res["action"], "created")
            self.assertEqual(res["package_manager"], "npm")
            self.assertEqual(captured["cwd"], str(workspace))
            self.assertIn("install", captured["cmd"])
            self.assertIn(str(tarball), captured["cmd"])

    def test_pnpm_add_invoked_when_pnpm(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "package.json").write_text("{}")
            tarball = Path(tmp) / "pkg.tgz"
            tarball.write_bytes(b"x")

            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch("cli.dev.subprocess.run", side_effect=fake_run):
                res = install_tarball(workspace, tarball, package_manager="pnpm")

            self.assertEqual(res["package_manager"], "pnpm")
            self.assertEqual(captured["cmd"][0], "pnpm")
            self.assertEqual(captured["cmd"][1], "add")

    def test_creates_anchor_package_json_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            tarball = Path(tmp) / "pkg.tgz"
            tarball.write_bytes(b"x")
            self.assertFalse((workspace / "package.json").exists())

            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                if cmd[:2] == ["npm", "init"]:
                    (workspace / "package.json").write_text("{}")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch("cli.dev.subprocess.run", side_effect=fake_run):
                install_tarball(workspace, tarball, package_manager="npm")

            self.assertEqual(calls[0][:2], ["npm", "init"])

    def test_nonzero_exit_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "package.json").write_text("{}")
            tarball = Path(tmp) / "pkg.tgz"
            tarball.write_bytes(b"x")

            with patch(
                "cli.dev.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1, "", "npm ERR! failure"),
            ):
                res = install_tarball(workspace, tarball, package_manager="npm")

            self.assertEqual(res["action"], "error")
            self.assertIn("npm ERR! failure", res["details"])


# ---------------------------------------------------------------------------
# wire_workspace_via_installed_gaia (mocked subprocess)
# ---------------------------------------------------------------------------

class TestWireWorkspaceViaInstalledGaia(unittest.TestCase):
    def test_errors_when_installed_entrypoint_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = wire_workspace_via_installed_gaia(Path(tmp), host="claude_code")
            self.assertEqual(res["action"], "error")
            self.assertIn("not found", res["details"])

    def test_invokes_installed_gaia_install_with_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            entrypoint = workspace / "node_modules" / "@jaguilar87" / "gaia" / "bin" / "gaia"
            entrypoint.parent.mkdir(parents=True)
            entrypoint.write_text("#!/usr/bin/env python3\n")

            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                return subprocess.CompletedProcess(cmd, 0, "Gaia ready.", "")

            with patch("cli.dev.subprocess.run", side_effect=fake_run):
                res = wire_workspace_via_installed_gaia(workspace, quiet=True, host="claude_code")

            self.assertEqual(res["action"], "created")
            self.assertIn(str(entrypoint), captured["cmd"])
            self.assertIn("install", captured["cmd"])
            self.assertIn("--workspace", captured["cmd"])
            self.assertIn(str(workspace), captured["cmd"])
            self.assertIn("--quiet", captured["cmd"])
            self.assertIn("--no-path", captured["cmd"])
            self.assertIn("--strict-wiring", captured["cmd"])
            self.assertEqual(captured["cmd"][captured["cmd"].index("--host") + 1], "claude_code")

    def test_the_bound_caller_reaches_the_installed_copy_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            entrypoint = workspace / "node_modules" / "@jaguilar87" / "gaia" / "bin" / "gaia"
            entrypoint.parent.mkdir(parents=True)
            entrypoint.write_text("#!/usr/bin/env python3\n")
            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                return subprocess.CompletedProcess(cmd, 0, "Gaia ready.", "")

            with patch("gaia.agent_identity._bound_caller", "a1b2c3d4e5f60718"), \
                    patch("cli.dev.subprocess.run", side_effect=fake_run):
                wire_workspace_via_installed_gaia(workspace, host="opencode")

            cmd = captured["cmd"]
            self.assertEqual(cmd[cmd.index("--caller") + 1], "a1b2c3d4e5f60718")

    def test_nonzero_exit_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            entrypoint = workspace / "node_modules" / "@jaguilar87" / "gaia" / "bin" / "gaia"
            entrypoint.parent.mkdir(parents=True)
            entrypoint.write_text("#!/usr/bin/env python3\n")

            with patch(
                "cli.dev.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1, "", "boom"),
            ):
                res = wire_workspace_via_installed_gaia(workspace, host="claude_code")

            self.assertEqual(res["action"], "error")
            self.assertIn("boom", res["details"])


# ---------------------------------------------------------------------------
# cmd_dev fail-loud guard: refuse to run from a non-source-checkout copy
# ---------------------------------------------------------------------------

class TestCmdDevRefusesNonSourceCheckout(unittest.TestCase):
    def _make_args(self, workspace) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.workspace = str(workspace)
        ns.mode = "pack"
        ns.quiet = True
        ns.verbose = False
        ns.keep_tarball = False
        ns.pack_dest = None
        ns.host = "claude_code"
        return ns

    def test_refuses_when_package_root_is_not_a_source_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            slim = Path(tmp) / "slim-install"
            slim.mkdir()
            (slim / "package.json").write_text("{}")  # no build/gaia.manifest.json, no tests/
            workspace = Path(tmp) / "ws"
            workspace.mkdir()

            with patch("cli.dev._PACKAGE_ROOT", slim), \
                 patch("cli.dev._pack_helpers.pack_tarball") as mock_pack:
                stderr = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 1)
            mock_pack.assert_not_called()
            self.assertIn("not a Gaia SOURCE checkout", stderr.getvalue())
            self.assertIn("python3 <checkout>/bin/gaia dev", stderr.getvalue())

    def test_proceeds_when_package_root_is_a_real_source_checkout(self):
        # The real _PACKAGE_ROOT (this repo's checkout) IS a source checkout,
        # so the guard must not block the mocked orchestration below it.
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_tarball = workspace / "pkg.tgz"
            fake_tarball.write_bytes(b"x")

            with patch("cli.dev._pack_helpers.pack_tarball", return_value={
                "action": "created", "path": str(fake_tarball), "details": "ok",
                "tarball": fake_tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
            }), patch("cli.dev.install_tarball", return_value={
                "action": "created", "path": str(workspace), "details": "ok", "package_manager": "npm",
            }), patch("cli.dev.rewrite_workspace_dep_spec", return_value={
                "action": "noop", "path": "package.json", "details": "mock manager saved spec",
            }), patch("cli.dev.wire_workspace_via_installed_gaia", return_value={
                "action": "created", "path": str(workspace), "details": "ok",
            }):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 0)


# ---------------------------------------------------------------------------
# cmd_dev orchestration (mocked pack/install/wire steps)
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures("isolated_dev_policy")
class TestCmdDevOrchestrationPackMode(unittest.TestCase):
    """Every test here pins GAIA_DATA_DIR to an isolated tmp dir in setUp:
    the default (pack_dest=None) path now resolves through
    `default_pack_dest` -> `gaia.paths.cache_dir()`, which falls back to the
    real `~/.gaia` when GAIA_DATA_DIR is unset. Pinning keeps every test in
    this class from ever touching the real `~/.gaia`.
    """

    def setUp(self):
        self._data_dir_ctx = tempfile.TemporaryDirectory()
        self._gaia_data_dir = Path(self._data_dir_ctx.name) / "gaia-data"
        self._gaia_data_dir.mkdir()
        self._env_patcher = patch.dict(os.environ, {
            "HOME": self._data_dir_ctx.name,
            "GAIA_DATA_DIR": str(self._gaia_data_dir),
            "GAIA_DB": str(self._gaia_data_dir / "gaia.db"),
        })
        self._env_patcher.start()

    def tearDown(self):
        self._env_patcher.stop()
        self._data_dir_ctx.cleanup()

    def _make_args(self, workspace, **overrides) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.workspace = str(workspace)
        ns.mode = overrides.get("mode", "pack")
        ns.quiet = overrides.get("quiet", True)
        ns.verbose = overrides.get("verbose", False)
        ns.keep_tarball = overrides.get("keep_tarball", False)
        ns.pack_dest = overrides.get("pack_dest", None)
        ns.no_global_link = overrides.get("no_global_link", True)
        return ns

    def test_invokes_pack_install_wire_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_tarball = Path(tmp) / "pkg.tgz"
            fake_tarball.write_bytes(b"x")

            call_order = []

            def fake_pack(source_root, dest_dir=None, **kwargs):
                call_order.append("pack")
                return {
                    "action": "created", "path": str(fake_tarball), "details": "ok",
                    "tarball": fake_tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
                }

            def fake_install(ws, tb, **kwargs):
                call_order.append("install")
                return {"action": "created", "path": str(ws), "details": "ok", "package_manager": "npm"}

            def fake_wire(ws, **kwargs):
                call_order.append("wire")
                return {"action": "created", "path": str(ws), "details": "ok"}

            with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
                 patch("cli.dev.install_tarball", side_effect=fake_install), \
                 patch("cli.dev.wire_workspace_via_installed_gaia", side_effect=fake_wire):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 0)
            self.assertEqual(call_order, ["pack", "install", "wire"])

    def test_pack_failure_short_circuits(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            calls = []

            with patch(
                "cli.dev._pack_helpers.pack_tarball",
                return_value={"action": "error", "path": "", "details": "npm pack failed"},
            ), patch("cli.dev.install_tarball", side_effect=lambda *a, **k: calls.append("install")), \
               patch("cli.dev.wire_workspace_via_installed_gaia", side_effect=lambda *a, **k: calls.append("wire")):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 1)
            self.assertEqual(calls, [])

    def test_install_failure_short_circuits_before_wire(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_tarball = Path(tmp) / "pkg.tgz"
            fake_tarball.write_bytes(b"x")
            wire_calls = []

            with patch(
                "cli.dev._pack_helpers.pack_tarball",
                return_value={
                    "action": "created", "path": str(fake_tarball), "details": "ok",
                    "tarball": fake_tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
                },
            ), patch(
                "cli.dev.install_tarball",
                return_value={"action": "error", "path": "", "details": "npm install failed", "package_manager": "npm"},
            ), patch(
                "cli.dev.wire_workspace_via_installed_gaia",
                side_effect=lambda *a, **k: wire_calls.append("wire"),
            ):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 1)
            self.assertEqual(wire_calls, [])

    def test_workspace_missing_returns_error_without_packing(self):
        pack_calls = []
        with patch("cli.dev._pack_helpers.pack_tarball", side_effect=lambda *a, **k: pack_calls.append(1)):
            with redirect_stdout(io.StringIO()):
                rc = cmd_dev(self._make_args(Path("/nonexistent/gaia-dev-test-path")))
        self.assertEqual(rc, 1)
        self.assertEqual(pack_calls, [])

    def test_default_pack_dest_persists_and_does_not_pollute_workspace(self):
        # Prior to the fix, the default pack destination was a
        # tempfile.TemporaryDirectory() that cmd_dev deleted after a
        # successful run. Now the default is the stable, persistent
        # `default_pack_dest(workspace)` path, which is never deleted --
        # this test asserts both halves: the tarball survives (regression
        # guard) AND it never lands inside the target workspace itself.
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            captured = {}

            # pack_tarball creates dest_dir itself (mirroring the real
            # implementation's `dest.mkdir(parents=True, exist_ok=True)`)
            # since default_pack_dest's directory does not exist yet.
            def fake_pack(source_root, dest_dir=None, **kwargs):
                Path(dest_dir).mkdir(parents=True, exist_ok=True)
                tb = Path(dest_dir) / "pkg.tgz"
                tb.write_bytes(b"x")
                captured["dest_dir"] = Path(dest_dir)
                captured["tarball"] = tb
                return {
                    "action": "created", "path": str(tb), "details": "ok",
                    "tarball": tb, "name": "@jaguilar87/gaia", "version": "9.9.9",
                }

            with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
                 patch("cli.dev.install_tarball", return_value={"action": "created", "path": "x", "details": "ok", "package_manager": "npm"}), \
                 patch("cli.dev.wire_workspace_via_installed_gaia", return_value={"action": "created", "path": "x", "details": "ok"}):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc, 0)
            # Never leaks into the workspace itself.
            self.assertFalse(any(workspace.glob("*.tgz")))
            # Persists -- this is the regression guard: the old default
            # deleted this directory before cmd_dev returned. The packed
            # tarball now survives under its content-addressed name (gaia dev
            # renames it in place before install), so assert the dest dir
            # still holds a tarball rather than the pre-rename filename.
            self.assertTrue(any(captured["dest_dir"].glob("*.tgz")))
            self.assertEqual(captured["dest_dir"].parent, default_pack_dest(workspace))

    def test_second_consecutive_pack_run_succeeds_no_enoent(self):
        # Regression test for the incident: a fresh tempfile.TemporaryDirectory()
        # per run meant the tarball backing the workspace's `file:` dependency
        # was deleted before the run even returned, so a *second* `gaia dev`
        # (or any pnpm install touching the lockfile) failed with ENOENT
        # because the previous pack destination no longer existed. With a
        # stable, persistent default_pack_dest, two consecutive runs against
        # the same workspace must both succeed and resolve to the same dest.
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            captured_dests = []

            def fake_pack(source_root, dest_dir=None, **kwargs):
                dest = Path(dest_dir)
                dest.mkdir(parents=True, exist_ok=True)
                captured_dests.append(dest)
                tb = dest / "pkg.tgz"
                tb.write_bytes(b"x")
                return {
                    "action": "created", "path": str(tb), "details": "ok",
                    "tarball": tb, "name": "@jaguilar87/gaia", "version": "9.9.9",
                }

            with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
                 patch("cli.dev.install_tarball", return_value={"action": "created", "path": "x", "details": "ok", "package_manager": "npm"}), \
                 patch("cli.dev.wire_workspace_via_installed_gaia", return_value={"action": "created", "path": "x", "details": "ok"}):
                with redirect_stdout(io.StringIO()):
                    rc1 = cmd_dev(self._make_args(workspace))
                # The destination from run 1 must still be on disk before run
                # 2 starts -- exactly the state a real `pnpm install` (or a
                # second `gaia dev`) depends on.
                self.assertTrue(captured_dests[0].exists())

                with redirect_stdout(io.StringIO()):
                    rc2 = cmd_dev(self._make_args(workspace))

            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            self.assertEqual(len(captured_dests), 2)
            self.assertEqual(captured_dests[0].parent, captured_dests[1].parent)
            self.assertNotEqual(captured_dests[0], captured_dests[1])

    def test_keep_tarball_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            pack_dest = Path(tmp) / "pack-dest"

            def fake_pack(source_root, dest_dir=None, **kwargs):
                tb = Path(dest_dir) / "pkg.tgz"
                Path(dest_dir).mkdir(parents=True, exist_ok=True)
                tb.write_bytes(b"x")
                return {
                    "action": "created", "path": str(tb), "details": "ok",
                    "tarball": tb, "name": "@jaguilar87/gaia", "version": "9.9.9",
                }

            with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
                 patch("cli.dev.install_tarball", return_value={"action": "created", "path": "x", "details": "ok", "package_manager": "npm"}), \
                 patch("cli.dev.wire_workspace_via_installed_gaia", return_value={"action": "created", "path": "x", "details": "ok"}):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._make_args(
                        workspace, keep_tarball=True, pack_dest=str(pack_dest),
                    ))

            self.assertEqual(rc, 0)
            # Content-addressed in place: the pre-rename `pkg.tgz` becomes
            # `pkg+<sha8>.tgz`, so assert a tarball survives in pack_dest.
            self.assertTrue(any(pack_dest.glob("attempt-*/*.tgz")))

    def _mock_pack_steps(self, tarball: Path):
        """Context-manager stack of the pack/install/wire mocks shared below."""
        return (
            patch("cli.dev._pack_helpers.pack_tarball", side_effect=lambda *a, **k: {
                "action": "created", "path": str(tarball), "details": "ok",
                "tarball": tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
            }),
            patch("cli.dev.install_tarball", side_effect=lambda ws, tb, **k: {
                "action": "created", "path": str(ws), "details": "ok", "package_manager": "npm",
            }),
            patch("cli.dev.wire_workspace_via_installed_gaia", side_effect=lambda ws, **k: {
                "action": "created", "path": str(ws), "details": "ok",
            }),
        )

    def test_pack_mode_emits_restart_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            fake_tarball = Path(tmp) / "pkg.tgz"; fake_tarball.write_bytes(b"x")
            buf = io.StringIO()
            p_pack, p_install, p_wire = self._mock_pack_steps(fake_tarball)
            with p_pack, p_install, p_wire:
                with redirect_stdout(buf):
                    rc = cmd_dev(self._make_args(workspace, quiet=False))

            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("Restart your Claude Code session", out)
            self.assertIn("hooks", out)
            self.assertIn("⚠", out)  # the warning glyph


# ---------------------------------------------------------------------------
# Real end-to-end: pack -> install -> wire against an isolated tmp workspace.
#
# GAIA_DATA_DIR / GAIA_DB are pinned to a tmp path for the entire test so the
# DB bootstrap triggered by the freshly-installed copy's own `gaia install`
# never touches ~/.gaia. The tmp workspace is unrelated to the repo's own
# .claude/ -- nothing here can leak into either.
# ---------------------------------------------------------------------------

class TestDevPackModeRealEndToEnd(unittest.TestCase):
    def setUp(self):
        require_tool("npm")

    def test_pack_install_wire_produces_healthy_workspace(self):
        with tempfile.TemporaryDirectory(prefix="gaia-dev-e2e-") as tmp:
            tmp_path = Path(tmp)
            workspace = tmp_path / "consumer-ws"
            workspace.mkdir()
            data_dir = tmp_path / ".gaia-data"
            data_dir.mkdir()

            env_patch = {
                "GAIA_DATA_DIR": str(data_dir),
                "GAIA_DB": str(data_dir / "gaia.db"),
                "INIT_CWD": str(workspace),
            }

            args = argparse.Namespace(
                channel="npm",
                workspace=str(workspace),
                quiet=True,
                verbose=False,
                keep_tarball=False,
                pack_dest=None,
                # Opt out of the real global `npm link` -- this e2e asserts the
                # workspace wiring, not the machine's global npm store.
                no_global_link=True,
            )

            source = copy_package_tree(tmp_path / "source")
            with patch.dict(os.environ, env_patch), patch("cli.dev._PACKAGE_ROOT", source):
                with redirect_stdout(io.StringIO()) as out:
                    rc = cmd_dev(args)

            self.assertEqual(rc, 0, out.getvalue())

            # The workspace must now be a healthy, wired Gaia install.
            claude_dir = workspace / ".claude"
            self.assertTrue(claude_dir.is_dir())
            installed_root_link = workspace / "node_modules" / "@jaguilar87" / "gaia"
            installed_root = installed_root_link.resolve()
            for name in ("agents", "hooks", "config", "skills", "tools"):
                link = claude_dir / name
                self.assertTrue(link.is_symlink(), f".claude/{name} is not a symlink")
                # Must resolve into the INSTALLED tarball copy, not this dev
                # source tree -- the safeguard the module docstring documents.
                resolved = link.resolve()
                self.assertTrue(
                    str(resolved).startswith(str(installed_root)),
                    f".claude/{name} -> {resolved} does not resolve under {installed_root}",
                )

            registry = json.loads((claude_dir / "plugin-registry.json").read_text())
            self.assertEqual(registry["installed"][0]["name"], "gaia")

            # DB must exist ONLY at the isolated tmp path.
            self.assertTrue((data_dir / "gaia.db").exists())

            # The install must leave no reference to this dev source
            # checkout: `node_modules/@jaguilar87/gaia` (what every
            # `.claude/*` symlink above resolves under) is a real extracted
            # copy from the tarball, never a symlink back at _REPO_ROOT --
            # the property the removal of link mode exists to guarantee.
            self.assertFalse(
                installed_root_link.is_symlink(),
                f"{installed_root_link} is a symlink, not a materialized tarball install",
            )
            self.assertFalse(
                str(installed_root).startswith(str(_REPO_ROOT)),
                f"installed package {installed_root} resolves under the source checkout {_REPO_ROOT}",
            )


# ---------------------------------------------------------------------------
# content_address_tarball -- content-hashed filename for pnpm store freshness
# ---------------------------------------------------------------------------

class TestContentAddressTarball(unittest.TestCase):
    def test_renames_with_content_hash_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            tb = Path(tmp) / "jaguilar87-gaia-5.1.1.tgz"
            tb.write_bytes(b"payload-A")
            new_path = content_address_tarball(tb)
            # Original name is gone; new name carries +<sha8> before .tgz.
            self.assertFalse(tb.exists())
            self.assertTrue(new_path.exists())
            self.assertTrue(new_path.name.startswith("jaguilar87-gaia-5.1.1+"))
            self.assertTrue(new_path.name.endswith(".tgz"))
            suffix = new_path.name[len("jaguilar87-gaia-5.1.1+"):-len(".tgz")]
            self.assertEqual(len(suffix), 8)
            int(suffix, 16)  # must be hex

    def test_same_content_yields_same_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            t1 = Path(tmp) / "jaguilar87-gaia-5.1.1.tgz"
            t1.write_bytes(b"identical-bytes")
            n1 = content_address_tarball(t1)
            t2 = Path(tmp) / "again" / "jaguilar87-gaia-5.1.1.tgz"
            t2.parent.mkdir()
            t2.write_bytes(b"identical-bytes")
            n2 = content_address_tarball(t2)
            self.assertEqual(n1.name, n2.name)

    def test_changed_content_yields_different_name(self):
        # The core cache-bust property: a same-version repack with CHANGED
        # content must produce a different filename (-> new pnpm store key).
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a" / "jaguilar87-gaia-5.1.1.tgz"
            b = Path(tmp) / "b" / "jaguilar87-gaia-5.1.1.tgz"
            a.parent.mkdir()
            b.parent.mkdir()
            a.write_bytes(b"content-one")
            b.write_bytes(b"content-two")
            na = content_address_tarball(a)
            nb = content_address_tarball(b)
            self.assertNotEqual(na.name, nb.name)

    def test_no_double_suffix_when_rehashed(self):
        # Feeding an already-hashed name back in re-hashes the base version,
        # never stacks a second +<sha8>.
        with tempfile.TemporaryDirectory() as tmp:
            tb = Path(tmp) / "jaguilar87-gaia-5.1.1+deadbeef.tgz"
            tb.write_bytes(b"x")
            new_path = content_address_tarball(tb)
            self.assertEqual(new_path.name.count("+"), 1)
            self.assertTrue(new_path.name.startswith("jaguilar87-gaia-5.1.1+"))


# ---------------------------------------------------------------------------
# prune_sibling_tarballs -- reclaim stale content-addressed siblings
# ---------------------------------------------------------------------------

class TestPruneSiblingTarballs(unittest.TestCase):
    def test_removes_siblings_except_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            keep = d / "jaguilar87-gaia-5.1.1+aaaaaaaa.tgz"
            old1 = d / "jaguilar87-gaia-5.1.1+bbbbbbbb.tgz"
            old2 = d / "jaguilar87-gaia-5.1.0.tgz"  # legacy un-suffixed
            for p in (keep, old1, old2):
                p.write_bytes(b"x")

            removed = prune_sibling_tarballs(keep)

            self.assertTrue(keep.exists())
            self.assertTrue(old1.exists())
            self.assertTrue(old2.exists())
            self.assertEqual(removed, [])

    def test_noop_when_only_kept_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "jaguilar87-gaia-5.1.1+aaaaaaaa.tgz"
            keep.write_bytes(b"x")
            removed = prune_sibling_tarballs(keep)
            self.assertEqual(removed, [])
            self.assertTrue(keep.exists())


# ---------------------------------------------------------------------------
# rewrite_workspace_dep_spec -- keep package.json in lockstep with install
# ---------------------------------------------------------------------------

class TestRewriteWorkspaceDepSpec(unittest.TestCase):
    def test_refuses_stale_spec_without_rewriting_manager_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            (ws / "package.json").write_text(json.dumps({
                "name": "consumer",
                "dependencies": {"@jaguilar87/gaia": "file:gaia/jaguilar87-gaia-5.1.0.tgz"},
            }) + "\n")
            tarball = Path(tmp) / "cache" / "jaguilar87-gaia-5.1.1+abcd1234.tgz"
            tarball.parent.mkdir()
            tarball.write_bytes(b"x")

            res = rewrite_workspace_dep_spec(ws, tarball)

            self.assertEqual(res["action"], "error")
            data = json.loads((ws / "package.json").read_text())
            spec = data["dependencies"]["@jaguilar87/gaia"]
            self.assertEqual(spec, "file:gaia/jaguilar87-gaia-5.1.0.tgz")

    def test_noop_when_spec_already_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            tarball = Path(tmp) / "jaguilar87-gaia-5.1.1+abcd1234.tgz"
            tarball.write_bytes(b"x")
            rel = os.path.relpath(tarball, ws)
            (ws / "package.json").write_text(json.dumps({
                "dependencies": {"@jaguilar87/gaia": f"file:{rel}"},
            }) + "\n")

            res = rewrite_workspace_dep_spec(ws, tarball)
            self.assertEqual(res["action"], "noop")

    def test_skipped_when_no_package_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            tarball = Path(tmp) / "x.tgz"
            tarball.write_bytes(b"x")
            res = rewrite_workspace_dep_spec(ws, tarball)
            self.assertEqual(res["action"], "error")


# ---------------------------------------------------------------------------
# The dev-pack workspace marker was REMOVED alongside `gaia release sync-local`
# (its only reader). Guard against reintroduction.
# ---------------------------------------------------------------------------

class TestWorkspaceMarkerRemoved(unittest.TestCase):
    def test_marker_symbols_are_gone(self):
        self.assertFalse(hasattr(dev_mod, "write_workspace_marker"))
        self.assertFalse(hasattr(dev_mod, "read_workspace_marker"))
        self.assertFalse(hasattr(dev_mod, "_WORKSPACE_MARKER"))


# ---------------------------------------------------------------------------
# record_dev_build -- the dev-iteration counter advanced by pack mode
# ---------------------------------------------------------------------------

class TestRecordDevBuild(unittest.TestCase):
    """`gaia dev` is the only writer of the counter.

    The digest it records comes from THIS source tree's `hooks/`, which is
    exactly what was packed, so a repack whose packaged bytes did not change
    yields the identical digest and must not advance the count.
    """

    def setUp(self):
        self._data_dir_ctx = tempfile.TemporaryDirectory()
        self._gaia_data_dir = Path(self._data_dir_ctx.name) / "gaia-data"
        self._gaia_data_dir.mkdir()
        self._env_patcher = patch.dict(os.environ, {"GAIA_DATA_DIR": str(self._gaia_data_dir)})
        self._env_patcher.start()

    def tearDown(self):
        self._env_patcher.stop()
        self._data_dir_ctx.cleanup()

    def test_records_the_real_source_hooks_digest(self):
        from gaia.dev_builds import read_record
        from gaia.hooks_build import build_content_hash

        label = dev_mod.record_dev_build("9.9.9")

        expected = build_content_hash(_REPO_ROOT)
        self.assertTrue(expected)
        self.assertEqual(read_record("9.9.9")["hooks_hash"], expected)
        self.assertEqual(label, f"9.9.9 (dev.1, build {expected})")

    def test_repeated_calls_without_a_hooks_change_do_not_advance(self):
        from gaia.dev_builds import read_record

        first = dev_mod.record_dev_build("9.9.9")
        second = dev_mod.record_dev_build("9.9.9")

        self.assertEqual(first, second)
        self.assertEqual(read_record("9.9.9")["count"], 1)

    def test_a_hooks_change_advances_by_one(self):
        digests = iter(["aaaaaaaa", "bbbbbbbb"])
        with patch("gaia.hooks_build.build_content_hash", lambda _d: next(digests)):
            self.assertEqual(dev_mod.record_dev_build("9.9.9"), "9.9.9 (dev.1, build aaaaaaaa)")
            self.assertEqual(dev_mod.record_dev_build("9.9.9"), "9.9.9 (dev.2, build bbbbbbbb)")

    def test_a_new_base_version_starts_its_own_count(self):
        digests = iter(["aaaaaaaa", "bbbbbbbb", "cccccccc"])
        with patch("gaia.hooks_build.build_content_hash", lambda _d: next(digests)):
            dev_mod.record_dev_build("9.9.9")
            dev_mod.record_dev_build("9.9.9")
            self.assertEqual(dev_mod.record_dev_build("9.9.10"), "9.9.10 (dev.1, build cccccccc)")

    def test_no_version_records_nothing(self):
        self.assertIsNone(dev_mod.record_dev_build(None))
        self.assertIsNone(dev_mod.record_dev_build(""))

    def test_returns_none_when_the_counter_module_raises(self):
        with patch("gaia.dev_builds.record_build", side_effect=RuntimeError("boom")):
            self.assertIsNone(dev_mod.record_dev_build("9.9.9"))


class TestPackModeReportsTheDevIteration(unittest.TestCase):
    """The closing line is the third display surface (with the SessionStart
    manifest and `gaia doctor`), and it must degrade to the bare version."""

    def setUp(self):
        self._data_dir_ctx = tempfile.TemporaryDirectory()
        self._gaia_data_dir = Path(self._data_dir_ctx.name) / "gaia-data"
        self._gaia_data_dir.mkdir()
        self._env_patcher = patch.dict(os.environ, {"GAIA_DATA_DIR": str(self._gaia_data_dir)})
        self._env_patcher.start()

    def tearDown(self):
        self._env_patcher.stop()
        self._data_dir_ctx.cleanup()

    def _args(self, workspace) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.workspace = str(workspace)
        ns.mode = "pack"
        ns.quiet = False
        ns.verbose = False
        ns.keep_tarball = False
        ns.pack_dest = None
        ns.no_global_link = True
        return ns

    def _run(self, workspace):
        tarball = workspace / "pkg.tgz"
        tarball.write_bytes(b"x")

        def fake_pack(source_root, dest_dir=None, **kwargs):
            Path(dest_dir).mkdir(parents=True, exist_ok=True)
            return {
                "action": "created", "path": str(tarball), "details": "ok",
                "tarball": tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
            }

        buf = io.StringIO()
        with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
             patch("cli.dev.install_tarball", return_value={"action": "created", "path": "x", "details": "ok", "package_manager": "npm"}), \
             patch("cli.dev.rewrite_workspace_dep_spec", return_value={"action": "noop", "path": "package.json", "details": "mock manager saved spec"}), \
             patch("cli.dev.wire_workspace_via_installed_gaia", return_value={"action": "created", "path": "x", "details": "ok"}), \
             patch("cli.dev._print_convergence_report", return_value={}):
            with redirect_stdout(buf):
                rc = cmd_dev(self._args(workspace))
        return rc, buf.getvalue()

    def test_closing_line_carries_the_iteration_and_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gaia.hooks_build.build_content_hash", lambda _d: "aaaaaaaa"):
                rc, out = self._run(Path(tmp))
        self.assertEqual(rc, 0)
        self.assertIn("packed @jaguilar87/gaia@9.9.9 (dev.1, build aaaaaaaa)", out)

    def test_second_identical_run_reports_the_same_iteration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("gaia.hooks_build.build_content_hash", lambda _d: "aaaaaaaa"):
                self._run(Path(tmp))
                rc, out = self._run(Path(tmp))
        self.assertEqual(rc, 0)
        self.assertIn("(dev.1, build aaaaaaaa)", out)
        self.assertNotIn("dev.2", out)

    def test_closing_line_degrades_to_the_bare_version_when_the_counter_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("cli.dev.record_dev_build", return_value=None):
                rc, out = self._run(Path(tmp))
        self.assertEqual(rc, 0)
        self.assertIn("packed @jaguilar87/gaia@9.9.9 into", out)
        self.assertNotIn("dev.", out)

    def test_a_failed_run_never_advances_the_counter(self):
        from gaia.dev_builds import read_record

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            tarball = workspace / "pkg.tgz"
            tarball.write_bytes(b"x")

            def fake_pack(source_root, dest_dir=None, **kwargs):
                Path(dest_dir).mkdir(parents=True, exist_ok=True)
                return {
                    "action": "created", "path": str(tarball), "details": "ok",
                    "tarball": tarball, "name": "@jaguilar87/gaia", "version": "9.9.9",
                }

            with patch("cli.dev._pack_helpers.pack_tarball", side_effect=fake_pack), \
                 patch("cli.dev.install_tarball", return_value={"action": "error", "path": "", "details": "boom", "package_manager": "npm"}):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_dev(self._args(workspace))

        self.assertEqual(rc, 1)
        self.assertIsNone(read_record("9.9.9"))


# ---------------------------------------------------------------------------
# --channel: npm, plugin, opencode, all; --host kept as its alias
# ---------------------------------------------------------------------------

_FAKE_CLAUDE = """#!{python}
import json, os, sys
from pathlib import Path
state_path = Path(__file__).with_name("state.json")
state = json.loads(state_path.read_text())
args = sys.argv[1:]
state["calls"].append(args)
if args[:3] == ["plugin", "marketplace", "list"]:
    print(json.dumps(state["marketplaces"]))
elif args[:2] == ["plugin", "list"]:
    print(json.dumps(state["plugins"]))
elif args[:3] == ["plugin", "marketplace", "add"]:
    state["marketplaces"].append({{"name": "gaia-dev", "source": "directory", "installLocation": args[3]}})
elif args[:2] == ["plugin", "install"]:
    state["plugins"].append({{"id": args[2], "scope": "local", "projectPath": os.getcwd()}})
state_path.write_text(json.dumps(state))
"""


def _fake_claude_in(directory: Path) -> tuple[Path, Path]:
    directory.mkdir()
    script = directory / "claude"
    script.write_text(_FAKE_CLAUDE.format(python=sys.executable))
    script.chmod(0o755)
    state = directory / "state.json"
    state.write_text(json.dumps({"marketplaces": [], "plugins": [], "calls": []}))
    return script, state


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """A `claude` on PATH that records its calls and keeps its registry in a file, never in HOME."""
    bin_dir = tmp_path / "bin"
    _, state = _fake_claude_in(bin_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return {"state": state}


def _channel_args(workspace, **overrides):
    values = {"workspace": str(workspace), "channel": None, "host": None, "quiet": True,
              "verbose": False, "keep_tarball": False, "pack_dest": None,
              "no_global_link": False, "from_worktree": None, "ref": None}
    values.update(overrides)
    return argparse.Namespace(**values)


def test_channel_plugin_builds_the_directory_claude_code_loads(tmp_path, monkeypatch, fake_claude, package_copy):
    require_tool("npm")
    monkeypatch.setattr(dev_mod, "_PACKAGE_ROOT", package_copy)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_CACHE_DIR", str(tmp_path / "plugins"))
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "npm-cache"))
    workspace = tmp_path / "ws"
    (workspace / ".claude").mkdir(parents=True)
    (workspace / ".claude" / "settings.local.json").write_text(json.dumps({
        "enabledPlugins": {"other@elsewhere": True},
        "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "echo mine"},
        ]}]},
    }))

    with redirect_stdout(io.StringIO()) as out:
        rc = cmd_dev(_channel_args(workspace, channel="plugin", quiet=False))
    assert rc == 0, out.getvalue()

    directory = dev_mod._dev_plugin.plugin_dir(workspace)
    assert directory.is_dir() and not directory.is_symlink()
    assert "/reload-plugins" in out.getvalue() and str(directory) in out.getvalue()
    marketplace = json.loads((directory / ".claude-plugin" / "marketplace.json").read_text())
    assert marketplace["name"] == "gaia-dev"
    assert [(p["name"], p["source"], "version" in p) for p in marketplace["plugins"]] == [("gaia", ".", False)]
    manifest = json.loads((directory / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == "gaia"
    hooks_text = (directory / "hooks" / "hooks.json").read_text()
    assert "${CLAUDE_PLUGIN_ROOT}/" in hooks_text
    assert str(workspace) not in hooks_text and ".claude/hooks" not in hooks_text
    gaia_bin = directory / "bin" / "gaia"
    assert os.access(gaia_bin, os.X_OK) and not (directory / "node_modules").exists()
    version = subprocess.run([str(gaia_bin), "--version"], capture_output=True, text=True, timeout=60)
    assert version.returncode == 0 and manifest["version"] in version.stdout, version.stderr
    assert any((directory / "skills").iterdir()) and any((directory / "agents").iterdir())

    local = json.loads((workspace / ".claude" / "settings.local.json").read_text())
    assert local["enabledPlugins"] == {
        "other@elsewhere": True, "gaia@gaia-dev": True, "gaia@gaia-marketplace": False}
    assert [h["command"] for e in local["hooks"]["PreToolUse"] for h in e["hooks"]] == ["echo mine"]
    calls = json.loads(fake_claude["state"].read_text())["calls"]
    assert ["plugin", "marketplace", "add", str(directory), "--scope", "local"] in calls
    assert ["plugin", "install", "gaia@gaia-dev", "--scope", "local"] in calls
    assert not (home / ".claude").exists()
    conftest_data_dir = "_gaia_isolated_data"
    written = {p.name for p in tmp_path.iterdir()} - {conftest_data_dir}
    assert written <= {"bin", "data", "home", "npm-cache", "ws"}


def test_channel_plugin_registration_is_skipped_when_already_local(tmp_path, fake_claude):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    directory = tmp_path / "plugin"
    directory.mkdir()
    fake_claude["state"].write_text(json.dumps({
        "marketplaces": [{"name": "gaia-dev", "installLocation": str(directory)}],
        "plugins": [{"id": "gaia@gaia-dev", "scope": "local", "projectPath": str(workspace)}],
        "calls": [],
    }))
    result = dev_mod._dev_plugin.register_plugin(workspace, directory)
    assert result["action"] == "noop"
    calls = json.loads(fake_claude["state"].read_text())["calls"]
    assert [c[:3] for c in calls] == [["plugin", "marketplace", "list"], ["plugin", "list", "--json"]]


@pytest.mark.parametrize("host_executable", [True, False])
def test_channel_plugin_registers_through_the_running_host_cli_before_the_one_on_path(
        tmp_path, monkeypatch, fake_claude, host_executable):
    host, host_state = _fake_claude_in(tmp_path / "host")
    if not host_executable:
        host.chmod(0o644)
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    monkeypatch.setenv("CLAUDE_CODE_EXECPATH", str(host))
    workspace = tmp_path / "ws"
    workspace.mkdir()

    result = dev_mod._dev_plugin.register_plugin(workspace, tmp_path / "plugin")

    assert result["action"] == "updated", result
    used, unused = (host_state, fake_claude["state"]) if host_executable else (fake_claude["state"], host_state)
    assert ["plugin", "install", "gaia@gaia-dev", "--scope", "local"] in json.loads(used.read_text())["calls"]
    assert json.loads(unused.read_text())["calls"] == []


def test_channel_plugin_refuses_a_gaia_dev_marketplace_elsewhere(tmp_path, fake_claude):
    fake_claude["state"].write_text(json.dumps({
        "marketplaces": [{"name": "gaia-dev", "installLocation": str(tmp_path / "other")}],
        "plugins": [], "calls": [],
    }))
    result = dev_mod._dev_plugin.register_plugin(tmp_path, tmp_path / "plugin")
    assert result["action"] == "error" and "already points at" in result["details"]
    assert all(c[:3] != ["plugin", "marketplace", "add"]
               for c in json.loads(fake_claude["state"].read_text())["calls"])


@pytest.mark.parametrize("alias,channel", [("claude_code", "npm"), ("opencode", "opencode")])
def test_channel_host_alias_installs_the_same_package(tmp_path, monkeypatch, alias, channel):
    calls = []
    monkeypatch.setattr(dev_mod, "_run_pack_mode", lambda ws, **kw: calls.append(("pack", kw["host"])) or 0)
    monkeypatch.setattr(dev_mod, "_run_plugin_channel", lambda ws, **kw: calls.append(("plugin",)) or 0)
    assert cmd_dev(_channel_args(tmp_path, host=alias)) == 0
    assert cmd_dev(_channel_args(tmp_path, channel=channel)) == 0
    assert calls[0] == calls[1] and len(calls) == 2


@pytest.mark.parametrize("channel,expected", [
    ("npm", [("pack", "claude_code")]),
    ("opencode", [("pack", "opencode")]),
    ("plugin", [("plugin",)]),
])
def test_channel_selection_serves_exactly_the_named_channel(tmp_path, monkeypatch, channel, expected):
    calls = []
    monkeypatch.setattr(dev_mod, "_run_pack_mode", lambda ws, **kw: calls.append(("pack", kw["host"])) or 0)
    monkeypatch.setattr(dev_mod, "_run_plugin_channel", lambda ws, **kw: calls.append(("plugin",)) or 0)
    assert cmd_dev(_channel_args(tmp_path, channel=channel)) == 0
    assert calls == expected


@pytest.mark.parametrize("channel", [None, "all"])
def test_channel_is_required_and_all_is_not_one(tmp_path, monkeypatch, channel, capsys):
    monkeypatch.setattr(dev_mod, "_run_pack_mode", lambda ws, **kw: pytest.fail("packed without a channel"))
    monkeypatch.setattr(dev_mod, "_run_plugin_channel", lambda ws, **kw: pytest.fail("served without a channel"))
    assert cmd_dev(_channel_args(tmp_path, channel=channel)) == 1
    expected = "name a channel with --channel" if channel is None else "unsupported channel 'all'"
    assert expected in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["dev", "--channel", "plugin", "--host", "opencode"],
                                  ["dev", "--channel", "bogus"]])
def test_channel_parse_rejects_conflicts_and_unknown_values(argv):
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(dest="command"))
    with redirect_stderr(io.StringIO()), pytest.raises(SystemExit):
        parser.parse_args(argv)


def test_channel_help_documents_channel_and_host_alias():
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(dest="command"))
    with redirect_stdout(io.StringIO()) as out, pytest.raises(SystemExit):
        parser.parse_args(["dev", "--help"])
    text = out.getvalue()
    assert "--channel {npm,plugin,opencode,codex}" in text and "no `all`" in text
    assert "/reload-plugins" in text and "Alias kept for compatibility" in text


if __name__ == "__main__":
    unittest.main()
