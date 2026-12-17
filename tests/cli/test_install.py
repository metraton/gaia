"""
Tests for bin/cli/install.py -- gaia install subcommand.

Smoke tests + orchestration tests only -- never invoke
bootstrap_database.py against a real DB; the helper modules are mocked or
exercised against tmp dirs.

Parity coverage (cmd_install vs gaia-update.js fresh-install path):
  - bootstrap_database.py         -- mocked
  - merge_local_permissions       -- exercised + verified call order
  - merge_local_hooks             -- exercised + verified call order
  - manage_symlinks               -- exercised + verified call order
  - register_plugin               -- exercised + verified call order

The first scan install runs (gaia.install_root.first_scan) is covered by
tests/cli/test_install_first_scan.py.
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
from unittest.mock import patch, MagicMock

_BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

from cli.install import (  # noqa: E402
    register,
    cmd_install,
    _write_install_error_marker,
    _clear_install_error_marker,
    _npm_global_prefix,
    _npm_config_prefix_posix,
)
import cli.install as install_mod  # noqa: E402  # for monkeypatching the marker path
from tests.conftest import require_tool  # noqa: E402


class TestRegisterSubcommand(unittest.TestCase):
    def test_register_creates_install_parser(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)

        # Subcommand parses without error
        args = parser.parse_args(["install"])
        self.assertEqual(args.subcommand, "install")

    def test_postinstall_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["install", "--postinstall"])
        self.assertTrue(args.postinstall)

    def test_quiet_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["install", "--quiet"])
        self.assertTrue(args.quiet)

    def test_verbose_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["install", "--verbose"])
        self.assertTrue(args.verbose)

    def test_db_path_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["install", "--db-path", "/tmp/test.db"])
        self.assertEqual(args.db_path, "/tmp/test.db")

    def test_opencode_host_flag(self):
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)

        args = parser.parse_args(["install", "--host", "opencode"])

        self.assertEqual(args.host, "opencode")


class TestHelpOutput(unittest.TestCase):
    def test_help_lists_install_subcommand(self):
        """`gaia --help` (top-level parser with install registered) lists install."""
        parser = argparse.ArgumentParser(prog="gaia")
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)

        buf = io.StringIO()
        with redirect_stdout(buf):
            parser.print_help()
        output = buf.getvalue()

        self.assertIn("install", output)

    def test_install_help_does_not_run_bootstrap(self):
        """`gaia install --help` exits via SystemExit without invoking bootstrap."""
        parser = argparse.ArgumentParser(prog="gaia")
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)

        with patch("cli.install._run_bootstrap") as mock_bootstrap:
            with self.assertRaises(SystemExit) as cm:
                parser.parse_args(["install", "--help"])
            self.assertEqual(cm.exception.code, 0)
            mock_bootstrap.assert_not_called()


class TestCmdInstallDispatch(unittest.TestCase):
    """Verify cmd_install delegates to bootstrap and respects flags.

    Bootstrap is mocked out -- these tests never touch the real DB.
    """

    def _make_args(self, **overrides) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.postinstall = overrides.get("postinstall", False)
        ns.quiet = overrides.get("quiet", False)
        ns.verbose = overrides.get("verbose", False)
        ns.db_path = overrides.get("db_path", None)
        ns.workspace = overrides.get("workspace", None)
        ns.skip_workspace = overrides.get("skip_workspace", True)  # default tests skip workspace
        return ns

    def test_returns_bootstrap_exit_code_on_success(self):
        with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}) as mock_bs:
            with redirect_stdout(io.StringIO()):
                rc = cmd_install(self._make_args(quiet=True))
        self.assertEqual(rc, 0)
        mock_bs.assert_called_once()

    def test_postinstall_swallows_failure(self):
        """Postinstall mode never returns non-zero -- npm install must not abort."""
        with patch("cli.install._run_bootstrap", return_value={"rc": 1, "detail": "bootstrap rc=1: simulated"}):
            with redirect_stdout(io.StringIO()):
                rc = cmd_install(self._make_args(postinstall=True, quiet=True))
        self.assertEqual(rc, 0)

    def test_manual_mode_propagates_failure(self):
        with patch("cli.install._run_bootstrap", return_value={"rc": 1, "detail": "bootstrap rc=1: simulated"}):
            with redirect_stdout(io.StringIO()):
                rc = cmd_install(self._make_args(quiet=True))
        self.assertEqual(rc, 1)

    def test_db_path_forwarded(self):
        captured = {}

        def fake_bootstrap(db_path, verbose, quiet):
            captured["db_path"] = db_path
            return {"rc": 0, "detail": ""}

        with patch("cli.install._run_bootstrap", side_effect=fake_bootstrap):
            with redirect_stdout(io.StringIO()):
                cmd_install(self._make_args(quiet=True, db_path="/tmp/x.db"))
        self.assertEqual(captured["db_path"], "/tmp/x.db")


class TestCmdInstallBootstrapMarker(unittest.TestCase):
    """Bootstrap failures under --postinstall MUST write the install-error marker.

    Before Pass 6 the marker was only written for gaia-scan failures (the last
    step). A bootstrap failure (e.g. sqlite3 parse error in the seed SQL) would
    return 0 silently, leaving `gaia doctor` without any signal of the real
    root cause -- it could only report vague "missing file" symptoms downstream.
    """

    def _make_args(self, workspace, **overrides) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.postinstall = overrides.get("postinstall", True)
        ns.quiet = overrides.get("quiet", True)
        ns.verbose = overrides.get("verbose", False)
        ns.db_path = overrides.get("db_path", None)
        ns.workspace = str(workspace) if workspace else None
        ns.skip_workspace = overrides.get("skip_workspace", False)
        ns.no_path = overrides.get("no_path", True)
        return ns

    def test_postinstall_bootstrap_failure_writes_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            marker_path = Path(tmp) / "last-install-error.json"

            bootstrap_detail = (
                "bootstrap rc=1: Parse error near line 1: "
                "table projects has no column named identity"
            )

            with patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker_path):
                with patch(
                    "cli.install._run_bootstrap",
                    return_value={"rc": 1, "detail": bootstrap_detail},
                ):
                    with redirect_stdout(io.StringIO()):
                        rc = cmd_install(self._make_args(workspace, postinstall=True))

            # Postinstall must NOT propagate failure to npm.
            self.assertEqual(rc, 0)
            # The marker MUST exist with the bootstrap detail.
            self.assertTrue(
                marker_path.exists(),
                "bootstrap failure under --postinstall must write the install-error marker",
            )
            payload = json.loads(marker_path.read_text())
            self.assertEqual(payload["step"], "bootstrap")
            self.assertIn("Parse error", payload["detail"])
            self.assertEqual(payload["workspace"], str(workspace))

    def test_manual_bootstrap_failure_does_not_write_marker(self):
        """Interactive `gaia install` (no --postinstall) propagates rc -- no marker needed."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            marker_path = Path(tmp) / "last-install-error.json"

            with patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker_path):
                with patch(
                    "cli.install._run_bootstrap",
                    return_value={"rc": 1, "detail": "bootstrap rc=1: synthetic"},
                ):
                    with redirect_stdout(io.StringIO()):
                        rc = cmd_install(self._make_args(workspace, postinstall=False))

            # Manual mode propagates failure -- the user sees the rc directly.
            self.assertEqual(rc, 1)
            self.assertFalse(
                marker_path.exists(),
                "manual install must NOT write the marker (user gets rc + stderr directly)",
            )


class TestBootstrapScriptIntegration(unittest.TestCase):
    """Run the real bootstrap_database.py against a tmp sqlite DB.

    This is the test that would have caught the rc.4 regression: the seed SQL
    referenced `projects.identity` (a column dropped in the workspaces/projects
    rename, commit be9698f). Without an integration test that actually executes
    the bootstrap against the schema, drift between bootstrap seed and schema
    goes undetected until npm install. The Python engine is the one `gaia
    install` runs, and it needs neither `bash` nor the `sqlite3` CLI.
    """

    _BOOTSTRAP_PY = (
        Path(__file__).resolve().parents[2] / "scripts" / "bootstrap_database.py"
    )
    _SCHEMA_SQL = (
        Path(__file__).resolve().parents[2] / "gaia" / "store" / "schema.sql"
    )

    def setUp(self):
        if not self._BOOTSTRAP_PY.is_file():
            self.skipTest(f"bootstrap script not found at {self._BOOTSTRAP_PY}")
        if not self._SCHEMA_SQL.is_file():
            self.skipTest(f"schema.sql not found at {self._SCHEMA_SQL}")

    def _run_bootstrap_against_tmp_db(self, workspace: Path) -> subprocess.CompletedProcess:
        """Invoke bootstrap_database.py with GAIA_DB pointed at a tmp file."""
        tmp_db = workspace / "tmp_gaia.db"
        env = os.environ.copy()
        env["GAIA_DB"] = str(tmp_db)
        env["GAIA_DATA_DIR"] = str(workspace)
        env["HOME"] = str(workspace)
        env["WORKSPACE"] = str(workspace)
        return subprocess.run(
            [sys.executable, str(self._BOOTSTRAP_PY)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def test_bootstrap_keeps_permission_rows_of_a_live_agent(self):
        """gaia-operator is a live agent (agents/gaia-operator.md): a bootstrap
        must never delete its agent_permissions rows, and must leave every
        other agent's rows as they were."""
        import sqlite3
        select_rows = (
            "SELECT table_name, agent_name, allow_write FROM agent_permissions "
            "ORDER BY table_name, agent_name"
        )
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            first = self._run_bootstrap_against_tmp_db(workspace)
            self.assertEqual(first.returncode, 0, first.stderr)

            con = sqlite3.connect(str(workspace / "tmp_gaia.db"))
            try:
                con.execute(
                    "INSERT INTO agent_permissions (table_name, agent_name, allow_write) "
                    "VALUES ('integrations', 'gaia-operator', 1)"
                )
                con.commit()
                rows_before = con.execute(select_rows).fetchall()
            finally:
                con.close()

            second = self._run_bootstrap_against_tmp_db(workspace)
            self.assertEqual(second.returncode, 0, second.stderr)

            con = sqlite3.connect(str(workspace / "tmp_gaia.db"))
            try:
                rows_after = con.execute(select_rows).fetchall()
            finally:
                con.close()

            self.assertIn(("integrations", "gaia-operator", 1), rows_after)
            self.assertEqual(rows_after, rows_before)


class TestCmdInstallOrchestration(unittest.TestCase):
    """Verify cmd_install invokes every helper in the documented order.

    These tests exercise the parity contract: install must invoke each of
    the 4 workspace helpers (merge_local_permissions,
    merge_local_hooks, manage_symlinks, register_plugin) in the documented
    order. Bootstrap is mocked.
    """

    def _make_args(self, workspace, **overrides) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.postinstall = overrides.get("postinstall", False)
        ns.quiet = overrides.get("quiet", True)  # quiet by default for tests
        ns.verbose = overrides.get("verbose", False)
        ns.db_path = overrides.get("db_path", None)
        ns.workspace = str(workspace) if workspace else None
        ns.skip_workspace = overrides.get("skip_workspace", False)
        return ns

    def test_invokes_all_four_helpers_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".claude").mkdir()

            call_order = []

            def make_tracker(name):
                def fn(*args, **kwargs):
                    call_order.append(name)
                    return {"action": "noop", "path": str(workspace), "details": "mock"}
                return fn

            with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}):
                with patch(
                    "cli.install._install_helpers.merge_local_permissions",
                    side_effect=make_tracker("permissions"),
                ), patch(
                    "cli.install._install_helpers.merge_local_hooks",
                    side_effect=make_tracker("hooks"),
                ), patch(
                    "cli.install._install_helpers.manage_symlinks",
                    side_effect=make_tracker("symlinks"),
                ), patch(
                    "cli.install._install_helpers.register_plugin",
                    side_effect=make_tracker("registry"),
                ):
                    with redirect_stdout(io.StringIO()):
                        rc = cmd_install(self._make_args(workspace))

            self.assertEqual(rc, 0)
            self.assertEqual(
                call_order,
                ["permissions", "hooks", "symlinks", "registry"],
            )

    def test_install_never_triggers_scan(self):
        """Scanning is decoupled from install. cmd_install must complete
        without ever invoking a scan, and the scan-trigger functions must no
        longer exist on the install module."""
        # The install-coupled scan helpers are retired.
        self.assertFalse(hasattr(install_mod, "_maybe_run_fresh_scan"))
        self.assertFalse(hasattr(install_mod, "_workspace_already_scanned"))
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".claude").mkdir()
            with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_install(self._make_args(workspace, postinstall=True))
            self.assertEqual(rc, 0)

    def test_skip_workspace_only_runs_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".claude").mkdir()
            calls = []

            def tracker(*args, **kwargs):
                calls.append("called")
                return {"action": "noop", "path": "x", "details": ""}

            with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}):
                with patch(
                    "cli.install._install_helpers.merge_local_permissions",
                    side_effect=tracker,
                ):
                    with redirect_stdout(io.StringIO()):
                        rc = cmd_install(self._make_args(workspace, skip_workspace=True))

            self.assertEqual(rc, 0)
            self.assertEqual(calls, [])  # helpers never called

    def test_workspace_default_falls_back_to_init_cwd(self):
        """If --workspace not given, defaults to INIT_CWD or cwd."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".claude").mkdir()
            captured = {}

            def fake_settings(ws, **kwargs):
                captured["ws"] = ws
                return {"action": "noop", "path": "x", "details": ""}

            ns = argparse.Namespace(
                channel="npm", postinstall=False, quiet=True, verbose=False,
                db_path=None, workspace=None, skip_workspace=False,
            )
            with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}):
                with patch.dict("os.environ", {"INIT_CWD": str(workspace)}):
                    with patch(
                        "cli.install._install_helpers.merge_local_permissions",
                        side_effect=fake_settings,
                    ), patch(
                        "cli.install._install_helpers.merge_local_hooks",
                        return_value={"action": "noop", "path": "x", "details": ""},
                    ), patch(
                        "cli.install._install_helpers.manage_symlinks",
                        return_value={"action": "noop", "path": "x", "details": ""},
                    ), patch(
                        "cli.install._install_helpers.register_plugin",
                        return_value={"action": "noop", "path": "x", "details": ""},
                    ):
                        with redirect_stdout(io.StringIO()):
                            cmd_install(ns)

            self.assertEqual(captured.get("ws"), workspace)


class TestCmdInstallCreatesClaudeDir(unittest.TestCase):
    """Fix 2 regression coverage.

    Before this fix, cmd_install invoked the early helpers
    (merge_local_permissions, merge_local_hooks, manage_symlinks) before any
    code path created `.claude/`. Each helper early-returned "skipped" on a
    fresh workspace; only register_plugin (the last helper) mkdir'd .claude/ -- too late. cmd_install must now
    create .claude/ between bootstrap and the helpers so each helper sees a
    real directory to write into.
    """

    def _make_args(self, workspace, **overrides) -> argparse.Namespace:
        ns = argparse.Namespace(channel="npm")
        ns.postinstall = overrides.get("postinstall", False)
        ns.quiet = overrides.get("quiet", True)
        ns.verbose = overrides.get("verbose", False)
        ns.db_path = overrides.get("db_path", None)
        ns.workspace = str(workspace) if workspace else None
        ns.skip_workspace = overrides.get("skip_workspace", False)
        return ns

    def test_creates_claude_dir_before_helpers_run(self):
        """When workspace has no .claude/, cmd_install creates it BEFORE any
        helper is called -- so each helper sees the directory it needs."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "fresh-ws"
            workspace.mkdir()
            # NOTE: no `.claude` directory created. This is the precondition.
            self.assertFalse((workspace / ".claude").exists())

            claude_seen = []

            def make_tracker(name):
                def fn(ws, *args, **kwargs):
                    # Record whether .claude/ exists at the moment this
                    # helper is invoked.
                    claude_seen.append((name, (ws / ".claude").exists()))
                    return {"action": "noop", "path": str(ws), "details": ""}
                return fn

            with patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}):
                with patch(
                    "cli.install._install_helpers.merge_local_permissions",
                    side_effect=make_tracker("permissions"),
                ), patch(
                    "cli.install._install_helpers.merge_local_hooks",
                    side_effect=make_tracker("hooks"),
                ), patch(
                    "cli.install._install_helpers.manage_symlinks",
                    side_effect=make_tracker("symlinks"),
                ), patch(
                    "cli.install._install_helpers.register_plugin",
                    side_effect=make_tracker("registry"),
                ):
                    with redirect_stdout(io.StringIO()):
                        rc = cmd_install(self._make_args(workspace))

            self.assertEqual(rc, 0)
            # Every helper must have seen .claude/ already present.
            self.assertEqual(len(claude_seen), 4)
            for name, present in claude_seen:
                self.assertTrue(
                    present,
                    msg=f"helper {name} ran with .claude/ missing -- regression of fix 2",
                )
            # And the directory must persist after cmd_install returns.
            self.assertTrue((workspace / ".claude").exists())
            self.assertTrue((workspace / ".claude").is_dir())

    def test_claude_dir_creation_is_idempotent(self):
        """Pre-existing .claude/ must not be disturbed."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "existing-ws"
            workspace.mkdir()
            (workspace / ".claude").mkdir()
            sentinel = workspace / ".claude" / "sentinel.txt"
            sentinel.write_text("pre-existing user content\n")

            noop = {"action": "noop", "path": "x", "details": ""}
            patches = [
                patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}),
                patch("cli.install._install_helpers.merge_local_permissions",
                      return_value=noop),
                patch("cli.install._install_helpers.merge_local_hooks",
                      return_value=noop),
                patch("cli.install._install_helpers.manage_symlinks",
                      return_value=noop),
                patch("cli.install._install_helpers.register_plugin",
                      return_value=noop),
            ]
            for p in patches:
                p.start()
            try:
                with redirect_stdout(io.StringIO()):
                    rc = cmd_install(self._make_args(workspace))
            finally:
                for p in patches:
                    p.stop()

            self.assertEqual(rc, 0)
            # Pre-existing content untouched.
            self.assertTrue(sentinel.exists())
            self.assertEqual(sentinel.read_text(), "pre-existing user content\n")

    def test_claude_dir_creation_runs_after_bootstrap(self):
        """If bootstrap fails (non-zero), .claude/ must not be created --
        partial wire-up is a worse outcome than no wire-up."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "fresh-ws"
            workspace.mkdir()

            # Bootstrap returns failure; manual mode (no --postinstall) so
            # cmd_install propagates the failure.
            with patch("cli.install._run_bootstrap", return_value={"rc": 1, "detail": "bootstrap rc=1: simulated"}):
                with redirect_stdout(io.StringIO()):
                    rc = cmd_install(self._make_args(workspace))

            self.assertEqual(rc, 1)
            # .claude/ must not have been created when bootstrap failed.
            self.assertFalse((workspace / ".claude").exists())


class TestNpmGlobalPrefixResolution(unittest.TestCase):
    """`_npm_global_prefix` is cross-platform: it returns the dir where npm
    writes the global `gaia` shim so the precedence check can find a shadowing
    global."""

    def test_posix_prefix_from_env_var(self):
        with patch.object(install_mod.sys, "platform", "linux"):
            with patch.dict(os.environ, {"NPM_CONFIG_PREFIX": "/opt/npm-global"}, clear=False):
                prefix = _npm_config_prefix_posix()
                self.assertEqual(prefix, Path("/opt/npm-global"))
                # _npm_global_prefix appends /bin (where npm writes shims).
                self.assertEqual(_npm_global_prefix(), Path("/opt/npm-global/bin"))

    def test_windows_prefix_from_appdata(self):
        with patch.object(install_mod.sys, "platform", "win32"):
            with patch.dict(os.environ, {"APPDATA": "C:/Users/u/AppData/Roaming"}, clear=False), \
                    patch.object(install_mod, "_npm_config_prefix_posix", return_value=None):
                self.assertEqual(
                    _npm_global_prefix(), Path("C:/Users/u/AppData/Roaming") / "npm"
                )


class TestCmdInstallWritesNoLauncher(unittest.TestCase):
    """install writes no machine-wide `gaia` launcher and sets no user variable on any platform."""

    def _make_args(self, workspace) -> argparse.Namespace:
        return argparse.Namespace(
            channel="npm", postinstall=False, quiet=True, verbose=False, db_path=None,
            workspace=str(workspace), skip_workspace=False,
        )

    def _patch_helpers_noop(self):
        noop = {"action": "noop", "path": "x", "details": ""}
        return [
            patch("cli.install._install_helpers.merge_local_permissions",
                  return_value=noop),
            patch("cli.install._install_helpers.merge_local_hooks",
                  return_value=noop),
            patch("cli.install._install_helpers.manage_symlinks",
                  return_value=noop),
            patch("cli.install._install_helpers.register_plugin",
                  return_value=noop),
        ]

    def _install(self, workspace: Path, home: Path, *platform_patches) -> tuple[int, MagicMock]:
        run = MagicMock(return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""))
        patches = self._patch_helpers_noop() + [
            patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}),
            patch("cli.install.subprocess.run", run),
            patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}),
            *platform_patches,
        ]
        for p in patches:
            p.start()
        try:
            with redirect_stdout(io.StringIO()):
                rc = cmd_install(self._make_args(workspace))
        finally:
            for p in reversed(patches):
                p.stop()
        return rc, run

    def _folders(self, tmp: str) -> tuple[Path, Path]:
        workspace, home = Path(tmp) / "ws", Path(tmp) / "home"
        (workspace / ".claude").mkdir(parents=True)
        home.mkdir()
        return workspace, home

    def test_posix_install_writes_nothing_under_home_bin(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace, home = self._folders(tmp)
            rc, _ = self._install(workspace, home)
            self.assertEqual(rc, 0)
            self.assertFalse((home / ".local").exists())

    def test_windows_install_writes_no_launcher_and_runs_no_setx(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace, home = self._folders(tmp)
            rc, run = self._install(
                workspace, home,
                patch("gaia.hook_shell.missing_hook_shell", return_value=None),
                patch("gaia.hook_shell.claude_code_version_finding", return_value=None),
                patch.object(install_mod.sys, "platform", "win32"),
            )
            self.assertEqual(rc, 0)
            self.assertFalse((home / ".local").exists())
            self.assertEqual([c for c in run.call_args_list if c.args and c.args[0][:1] == ["setx"]], [])

    def test_a_launcher_an_earlier_install_wrote_is_left_for_doctor_to_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace, home = self._folders(tmp)
            link = home / ".local" / "bin" / "gaia"
            link.parent.mkdir(parents=True)
            body = ("#!/bin/bash\n# gaia -- workspace-bound launcher (workspace path hardcoded at install time)\n"
                    "# Generated by `gaia install`. Re-run install from another workspace to retarget.\n"
                    f'exec python3 "{workspace.resolve()}/node_modules/@jaguilar87/gaia/bin/gaia" "$@"\n')
            link.write_text(body)
            rc, _ = self._install(workspace, home)
            self.assertEqual(rc, 0)
            self.assertFalse(link.is_symlink())
            self.assertEqual(link.read_text(), body)

    def test_the_path_flag_is_gone_and_no_path_still_parses(self):
        parser = argparse.ArgumentParser()
        register(parser.add_subparsers(dest="subcommand"))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["install", "--path"])
        self.assertTrue(parser.parse_args(["install", "--no-path"]).no_path)


class TestInstallErrorMarker(unittest.TestCase):
    """Install-error marker semantics.

    Scanning is decoupled from install, so the marker now tracks bootstrap
    failures only (see cmd_install). A clean install -- postinstall or
    interactive -- clears any stale marker from a prior failed bootstrap.

    Contract:
      - clean install (any mode) -> stale marker cleared
      - the marker helper persists/clears a JSON payload for `gaia doctor`
    """

    def _make_args(self, workspace, **overrides):
        ns = argparse.Namespace(channel="npm")
        ns.postinstall = overrides.get("postinstall", False)
        ns.quiet = overrides.get("quiet", True)
        ns.verbose = overrides.get("verbose", False)
        ns.db_path = None
        ns.workspace = str(workspace)
        ns.skip_workspace = False
        return ns

    def _patch_helpers_noop(self):
        noop = {"action": "noop", "path": "x", "details": ""}
        return [
            patch("cli.install._install_helpers.merge_local_permissions", return_value=noop),
            patch("cli.install._install_helpers.merge_local_hooks", return_value=noop),
            patch("cli.install._install_helpers.manage_symlinks", return_value=noop),
            patch("cli.install._install_helpers.register_plugin", return_value=noop),
        ]

    def test_write_marker_helper_persists_payload(self):
        """_write_install_error_marker writes a JSON file with the expected
        keys. Direct test of the helper, isolated from cmd_install."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.json"
            with patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker):
                _write_install_error_marker(
                    workspace=Path("/tmp/fakews"),
                    step="project scan",
                    detail="boom",
                )
            self.assertTrue(marker.is_file())
            data = json.loads(marker.read_text())
            self.assertEqual(data["step"], "project scan")
            self.assertEqual(data["detail"], "boom")
            self.assertEqual(data["workspace"], "/tmp/fakews")
            self.assertIn("timestamp", data)  # ISO8601 string

    def test_clear_marker_helper_removes_file(self):
        """_clear_install_error_marker removes the marker if present and
        is a no-op when the marker does not exist."""
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.json"
            marker.write_text('{"existing": true}')
            with patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker):
                _clear_install_error_marker()
                self.assertFalse(marker.exists())
                # Idempotent -- second call must not raise.
                _clear_install_error_marker()

    def test_postinstall_clean_install_clears_stale_marker(self):
        """A clean postinstall run (no scan involved) clears a stale marker
        left by a prior failed bootstrap attempt."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            (workspace / ".claude").mkdir()
            marker = Path(tmp) / "marker.json"
            # Seed stale marker
            marker.write_text('{"step": "previous failure"}')

            patches = self._patch_helpers_noop()
            patches.append(patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}))
            patches.append(patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker))

            for p in patches:
                p.start()
            try:
                with redirect_stdout(io.StringIO()):
                    rc = cmd_install(self._make_args(workspace, postinstall=True))
            finally:
                for p in patches:
                    p.stop()

            self.assertEqual(rc, 0)
            self.assertFalse(marker.exists(), "stale marker should have been cleared")

    def test_interactive_install_clears_stale_marker(self):
        """Interactive `gaia install` (no --postinstall) means the user is
        repairing things by hand; any prior postinstall marker is no longer
        authoritative and must be cleared."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            (workspace / ".claude").mkdir()
            marker = Path(tmp) / "marker.json"
            marker.write_text('{"step": "old failure"}')

            patches = self._patch_helpers_noop()
            patches.append(patch("cli.install._run_bootstrap", return_value={"rc": 0, "detail": ""}))
            patches.append(patch.object(install_mod, "_INSTALL_ERROR_MARKER", marker))

            for p in patches:
                p.start()
            try:
                with redirect_stdout(io.StringIO()):
                    # postinstall=False is the interactive path
                    rc = cmd_install(self._make_args(workspace, postinstall=False))
            finally:
                for p in patches:
                    p.stop()

            self.assertEqual(rc, 0)
            self.assertFalse(marker.exists(), "interactive install must clear stale marker")


if __name__ == "__main__":
    unittest.main()
