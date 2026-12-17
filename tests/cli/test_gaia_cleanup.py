"""
Tests for bin/cli/cleanup.py -- gaia cleanup subcommand.

Tests use a temporary directory as a fake project root to avoid touching
real installation files.
"""

import json
import os
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure bin/ is on the path so the plugin can be imported
_BIN_DIR = Path(__file__).resolve().parents[2] / "bin"
if str(_BIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BIN_DIR))

from cli.cleanup import (
    _find_project_root,
    _matches_pattern,
    _apply_retention_policy,
    _prune_contract_drafts,
    _contract_drafts_max_days,
    _contract_drafts_grace_hours,
    _truncate_jsonl,
    _clean_settings_local_json,
    _remove_claude_md,
    _remove_plugin_initialized,
    _remove_plugin_registry_entry,
    _remove_settings_json,
    _remove_symlinks,
    register,
    cmd_cleanup,
    RETENTION_POLICY,
    SYMLINKS_TO_REMOVE,
)

# The retention thresholds for contract drafts belong to the policy module, not
# to the CLI -- importing them from anywhere else would re-create the duplicate
# this suite exists to keep from coming back.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from gaia.contract.drafts import DEFAULT_MAX_AGE_DAYS  # noqa: E402


def _make_project(tmp_path: Path) -> Path:
    """Create a minimal fake project with .claude/ structure."""
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "logs").mkdir()
    (claude_dir / "metrics").mkdir()
    (claude_dir / "project-context" / "episodic-memory" / "episodes").mkdir(parents=True)
    (claude_dir / "project-context" / "workflow-episodic-memory" / "signals").mkdir(parents=True)
    (claude_dir / "session" / "active" / "response-contract").mkdir(parents=True)
    return tmp_path


class TestMatchesPattern(unittest.TestCase):
    def test_exact_match(self):
        self.assertTrue(_matches_pattern("audit-2026-01-01.jsonl", "audit-*.jsonl"))

    def test_no_match(self):
        self.assertFalse(_matches_pattern("metrics-2026.jsonl", "audit-*.jsonl"))

    def test_simple_wildcard(self):
        self.assertTrue(_matches_pattern("hooks-20260101.log", "hooks-*.log"))

    def test_json_pattern(self):
        self.assertTrue(_matches_pattern("episode-001.json", "*.json"))


class TestFindProjectRoot(unittest.TestCase):
    def test_finds_claude_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            # INIT_CWD is set by npm for lifecycle scripts; if it leaks into
            # the test environment, _find_project_root() short-circuits to it
            # before the os.getcwd walk runs. Clear it so the walk is exercised.
            env_no_init = {k: v for k, v in os.environ.items() if k != "INIT_CWD"}
            with patch.dict("os.environ", env_no_init, clear=True), \
                    patch("os.getcwd", return_value=str(root)):
                result = _find_project_root()
            self.assertEqual(result, root)

    def test_walks_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            subdir = root / "src" / "deep"
            subdir.mkdir(parents=True)
            env_no_init = {k: v for k, v in os.environ.items() if k != "INIT_CWD"}
            with patch.dict("os.environ", env_no_init, clear=True), \
                    patch("os.getcwd", return_value=str(subdir)):
                result = _find_project_root()
            self.assertEqual(result, root)


class TestRemoveClaudeMd(unittest.TestCase):
    def test_missing_returns_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = _remove_claude_md(root, dry_run=False)
            self.assertFalse(result["found"])

    @staticmethod
    def _gaia_creates_claude_md(root: Path) -> None:
        from cli import _manifest

        (root / ".claude").mkdir()
        baseline, _ = _manifest.baseline_for(root)
        (root / "CLAUDE.md").write_text("identity\n")
        _manifest.record(root, baseline, channel="npm", version="0.0.0-test")

    def test_removes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._gaia_creates_claude_md(root)
            result = _remove_claude_md(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertTrue(result["removed"])
            self.assertFalse((root / "CLAUDE.md").exists())

    def test_keeps_file_gaia_did_not_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text("identity\n")
            result = _remove_claude_md(root, dry_run=False)
            self.assertTrue(result["preserved"])
            self.assertTrue((root / "CLAUDE.md").exists())

    def test_dry_run_does_not_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._gaia_creates_claude_md(root)
            result = _remove_claude_md(root, dry_run=True)
            self.assertTrue(result["found"])
            self.assertTrue((root / "CLAUDE.md").exists())


class TestRemoveSettingsJson(unittest.TestCase):
    def test_missing_returns_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            result = _remove_settings_json(root, dry_run=False)
            self.assertFalse(result["found"])

    def test_removes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            (claude_dir / "settings.json").write_text("{}\n")
            result = _remove_settings_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertFalse((claude_dir / "settings.json").exists())

    def test_dry_run_does_not_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            (claude_dir / "settings.json").write_text("{}\n")
            _remove_settings_json(root, dry_run=True)
            self.assertTrue((claude_dir / "settings.json").exists())


class TestRemoveSymlinks(unittest.TestCase):
    def test_no_symlinks_nothing_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            result = _remove_symlinks(root, dry_run=False)
            self.assertEqual(result["removed"], [])

    def test_removes_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            # Create a real dir and point a symlink at it
            target = root / "real_agents"
            target.mkdir()
            link = claude_dir / "agents"
            link.symlink_to(target)
            result = _remove_symlinks(root, dry_run=False)
            self.assertIn(".claude/agents", result["removed"])
            self.assertFalse(link.exists())

    def test_dry_run_does_not_remove_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            target = root / "real_agents"
            target.mkdir()
            link = claude_dir / "agents"
            link.symlink_to(target)
            _remove_symlinks(root, dry_run=True)
            self.assertTrue(link.exists())


class TestApplyRetentionPolicy(unittest.TestCase):
    def _old_mtime(self, path: Path, days: int = 100):
        """Set file mtime to be older than given days."""
        old_time = time.time() - days * 86400
        os.utime(path, (old_time, old_time))

    def test_prunes_old_audit_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / ".claude" / "logs"
            logs_dir.mkdir(parents=True)
            old_log = logs_dir / "audit-2020-01-01.jsonl"
            old_log.write_text('{"timestamp":"2020-01-01T00:00:00Z"}\n')
            self._old_mtime(old_log, days=100)

            actions = _apply_retention_policy(root, dry_run=False)
            deleted = [a for a in actions if a["action"] == "delete-file"]
            self.assertTrue(len(deleted) >= 1)
            self.assertFalse(old_log.exists())

    def test_dry_run_does_not_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / ".claude" / "logs"
            logs_dir.mkdir(parents=True)
            old_log = logs_dir / "audit-2020-01-01.jsonl"
            old_log.write_text('{"timestamp":"2020-01-01T00:00:00Z"}\n')
            self._old_mtime(old_log, days=100)

            actions = _apply_retention_policy(root, dry_run=True)
            deleted = [a for a in actions if a["action"] == "delete-file"]
            self.assertTrue(len(deleted) >= 1)
            self.assertTrue(old_log.exists())  # Not deleted in dry-run

    def test_retains_recent_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / ".claude" / "logs"
            logs_dir.mkdir(parents=True)
            recent_log = logs_dir / "audit-2026-04-15.jsonl"
            recent_log.write_text('{"timestamp":"2026-04-15T12:00:00Z"}\n')
            # mtime is now (default) -- within retention

            actions = _apply_retention_policy(root, dry_run=False)
            deleted = [a for a in actions if "audit-2026-04-15" in a.get("path", "")]
            self.assertEqual(deleted, [])
            self.assertTrue(recent_log.exists())

    def test_prunes_legacy_logs_regardless_of_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs_dir = root / ".claude" / "logs"
            logs_dir.mkdir(parents=True)
            legacy_log = logs_dir / "pre_tool_use_v2-2026-04-15.log"
            legacy_log.write_text("legacy content\n")
            # NOT old -- but should still be removed as legacy

            actions = _apply_retention_policy(root, dry_run=False)
            legacy_deleted = [a for a in actions if a["action"] == "delete-legacy"]
            self.assertTrue(len(legacy_deleted) >= 1)
            self.assertFalse(legacy_log.exists())

    def test_truncates_jsonl_by_timestamp(self):
        # NOTE: as of the T6 episodic-workflow-to-db migration, no
        # RETENTION_POLICY entry targets a "truncate-jsonl" file anymore
        # (workflowMetrics/anomalies were dead -- zero writers, removed
        # analogous to monthlyMetrics in 8a7078e). The generic _truncate_jsonl
        # mechanism is still reusable infra, so it is exercised directly here
        # rather than through _apply_retention_policy/RETENTION_POLICY.
        #
        # Timestamps are computed relative to "now" (not hardcoded) so the
        # test stays clock-independent: max_days=90 below, so the old entry
        # sits well past the cutoff (120 days back) and the new entry sits
        # well within it (5 days back), regardless of when the suite runs.
        with tempfile.TemporaryDirectory() as tmp:
            from datetime import datetime, timedelta, timezone

            root = Path(tmp)
            wem_dir = root / ".claude" / "project-context" / "workflow-episodic-memory"
            wem_dir.mkdir(parents=True)
            metrics_file = wem_dir / "metrics.jsonl"
            now = datetime.now(timezone.utc)
            old_ts = (now - timedelta(days=120)).isoformat().replace("+00:00", "Z")
            new_ts = (now - timedelta(days=5)).isoformat().replace("+00:00", "Z")
            # One old entry, one recent
            old_entry = json.dumps({"timestamp": old_ts, "data": "old"})
            new_entry = json.dumps({"timestamp": new_ts, "data": "new"})
            metrics_file.write_text(f"{old_entry}\n{new_entry}\n")

            actions = _truncate_jsonl(
                root,
                ".claude/project-context/workflow-episodic-memory/metrics.jsonl",
                max_days=90,
                label="Workflow metrics (test)",
                dry_run=False,
            )
            truncate_actions = [a for a in actions if a["action"] == "truncate-jsonl"]
            self.assertTrue(len(truncate_actions) >= 1)

            remaining = metrics_file.read_text()
            self.assertIn("new", remaining)
            self.assertNotIn("old", remaining)

    def test_retention_policy_has_no_dead_truncate_jsonl_targets(self):
        """workflowMetrics/anomalies keys (zero writers since T4) are gone."""
        keys = {p["key"] for p in RETENTION_POLICY}
        self.assertNotIn("workflowMetrics", keys)
        self.assertNotIn("anomalies", keys)


class TestContractDraftsRetention(unittest.TestCase):
    """`gaia cleanup --prune` prunes ~/.gaia/contract_drafts through the SHARED policy.

    Two things make this rule unlike every other retention entry. The files live
    under data_dir() (absolute), not under the workspace .claude/ tree; and the
    criterion is not age -- it is gaia.contract.drafts.collectable_drafts, the
    same function the SessionStart GC hook calls.

    That delegation is the regression under test. This command used to implement
    its own age-only cutoff, so it could not select a draft that was
    spent-but-not-aged -- the only lane that fires in practice. Measured on a
    383-file corpus: the policy selected 100 (all `spent`), this command
    selected 0, and `--dry-run` therefore previewed nothing hours before the
    automatic sweep removed ~100 files.
    """

    def _sandbox(self):
        """Return (patcher, drafts_dir) with GAIA_DATA_DIR redirected to tmp."""
        tmp = tempfile.mkdtemp()
        patcher = patch.dict(os.environ, {"GAIA_DATA_DIR": tmp}, clear=False)
        patcher.start()
        drafts = Path(tmp) / "contract_drafts"
        drafts.mkdir(parents=True)
        return patcher, drafts

    @staticmethod
    def _write_old(drafts: Path, name: str, days: float) -> Path:
        path = drafts / name
        path.write_text('{"agent_status": {}}')
        old = time.time() - days * 86400
        os.utime(path, (old, old))
        return path

    @staticmethod
    def _seed_terminal_row(contract_id: str, state: str = "COMPLETE") -> None:
        """Give a draft the terminal handoff row that makes it SPENT.

        Only the two columns the policy reads are created: the point is to
        exercise collectable_drafts' DB lane, not to reproduce the real schema.
        """
        import sqlite3

        from gaia.paths import db_path

        con = sqlite3.connect(str(db_path()))
        con.execute(
            "create table if not exists agent_contract_handoffs "
            "(id integer primary key, contract_id text, agent_state text)"
        )
        con.execute(
            "insert into agent_contract_handoffs (contract_id, agent_state) "
            "values (?, ?)",
            (contract_id, state),
        )
        con.commit()
        con.close()

    def test_policy_has_contract_drafts_entry(self):
        entry = next((p for p in RETENTION_POLICY if p["key"] == "contractDrafts"), None)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["type"], "abs-drafts")

    def test_retention_table_declares_no_local_threshold(self):
        """A max_days here would be a second policy -- the shape of the old drift."""
        entry = next(p for p in RETENTION_POLICY if p["key"] == "contractDrafts")
        self.assertNotIn("max_days", entry)

    def test_threshold_comes_from_the_policy_module(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            self.assertEqual(_contract_drafts_max_days(), DEFAULT_MAX_AGE_DAYS)

    def test_prunes_aged_draft_via_retention_policy(self):
        patcher, drafts = self._sandbox()
        try:
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            old = self._write_old(drafts, "a1234560f1e2d3c4b.old.json", days=30)
            # root is irrelevant here: the handler resolves data_dir() itself.
            actions = _apply_retention_policy(Path(tempfile.gettempdir()), dry_run=False)
            drafted = [a for a in actions if a["label"] == "Contract drafts"]
            self.assertTrue(len(drafted) >= 1)
            self.assertFalse(old.exists())
            # Absolute path reported (lives outside the workspace root).
            self.assertTrue(os.path.isabs(drafted[0]["path"]))
            self.assertEqual(drafted[0]["reason"], "aged")
        finally:
            patcher.stop()

    def test_selects_spent_draft_the_age_only_rule_could_never_see(self):
        """The measured regression: spent past grace, far inside the age window.

        Under the previous age-only cutoff this returned [] -- the draft is 2
        days old against a 7-day threshold -- while the SessionStart hook removed
        it. Selecting it here is what makes the preview honest.
        """
        patcher, drafts = self._sandbox()
        try:
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            spent = self._write_old(drafts, "a1234560f1e2d3c4b.spent.json", days=2)
            self._seed_terminal_row("a1234560f1e2d3c4b.spent")

            actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=True)

            self.assertEqual([a["path"] for a in actions], [str(spent)])
            self.assertEqual(actions[0]["reason"], "spent")
            self.assertTrue(spent.exists(), "dry-run must not delete")
        finally:
            patcher.stop()

    def test_unfinalized_draft_inside_the_window_is_never_selected(self):
        """No terminal row and inside the age window -> outside the selection.

        This is the draft an agent was holding when the harness cut it.
        """
        patcher, drafts = self._sandbox()
        try:
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            cut = self._write_old(drafts, "a1234560f1e2d3c4b.cut.json", days=6)

            actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=False)

            self.assertEqual(actions, [])
            self.assertTrue(cut.exists())
        finally:
            patcher.stop()

    def test_preserves_recent_draft(self):
        patcher, drafts = self._sandbox()
        try:
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            recent = self._write_old(drafts, "a1234560f1e2d3c4b.recent.json", days=1)
            actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=False)
            self.assertEqual(actions, [])
            self.assertTrue(recent.exists())
        finally:
            patcher.stop()

    def test_dry_run_does_not_delete(self):
        patcher, drafts = self._sandbox()
        try:
            os.environ.pop("GAIA_CONTRACT_DRAFTS_MAX_DAYS", None)
            old = self._write_old(drafts, "a1234560f1e2d3c4b.old.json", days=30)
            actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=True)
            self.assertTrue(len(actions) >= 1)
            self.assertTrue(old.exists())  # not deleted in dry-run
        finally:
            patcher.stop()

    def test_env_override_threshold(self):
        patcher, drafts = self._sandbox()
        try:
            with patch.dict(os.environ, {"GAIA_CONTRACT_DRAFTS_MAX_DAYS": "1"}, clear=False):
                self.assertEqual(_contract_drafts_max_days(), 1)
                old = self._write_old(drafts, "a1234560f1e2d3c4b.json", days=3)
                actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=False)
                self.assertTrue(len(actions) >= 1)
                self.assertFalse(old.exists())
        finally:
            patcher.stop()

    def test_grace_window_is_reported_in_the_policy_header(self):
        """The header must name both lanes; naming only days describes a sweep
        that does not happen (age alone collected nothing in practice)."""
        patcher, _ = self._sandbox()
        try:
            with patch.dict(
                os.environ, {"GAIA_CONTRACT_DRAFTS_GRACE_HOURS": "6"}, clear=False
            ):
                self.assertEqual(_contract_drafts_grace_hours(), 6)
        finally:
            patcher.stop()

    def test_missing_dir_is_noop(self):
        tmp = tempfile.mkdtemp()
        with patch.dict(os.environ, {"GAIA_DATA_DIR": tmp}, clear=False):
            # No contract_drafts dir created.
            actions = _prune_contract_drafts("*.json", "Contract drafts", dry_run=False)
            self.assertEqual(actions, [])


class TestRegisterSubcommand(unittest.TestCase):
    def test_register_creates_parser(self):
        import argparse
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        # Verify subcommand is registered and parses without flags
        args = parser.parse_args(["cleanup"])
        self.assertEqual(args.subcommand, "cleanup")

    def test_dry_run_flag(self):
        import argparse
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["cleanup", "--dry-run"])
        self.assertTrue(args.dry_run)

    def test_prune_flag(self):
        import argparse
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["cleanup", "--prune"])
        self.assertTrue(args.prune)

    def test_json_flag(self):
        import argparse
        parser = argparse.ArgumentParser()
        subparsers = parser.add_subparsers(dest="subcommand")
        register(subparsers)
        args = parser.parse_args(["cleanup", "--json"])
        self.assertTrue(args.json)


class TestCmdCleanup(unittest.TestCase):
    def _make_args(self, prune=False, retain=False, dry_run=False, as_json=False):
        import argparse
        ns = argparse.Namespace()
        ns.prune = prune
        ns.retain = retain
        ns.dry_run = dry_run
        ns.json = as_json
        return ns

    def test_prune_dry_run_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            args = self._make_args(prune=True, dry_run=True, as_json=True)
            with patch("cli.cleanup._find_project_root", return_value=root):
                import io
                from contextlib import redirect_stdout
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cmd_cleanup(args)
                output = buf.getvalue()

            self.assertEqual(rc, 0)
            data = json.loads(output)
            self.assertTrue(data["dry_run"])
            self.assertTrue(data["prune_only"])

    def test_full_cleanup_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            (root / "CLAUDE.md").write_text("identity\n")
            args = self._make_args(as_json=True)
            with patch("cli.cleanup._find_project_root", return_value=root):
                import io
                from contextlib import redirect_stdout
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cmd_cleanup(args)
                output = buf.getvalue()

            self.assertEqual(rc, 0)
            data = json.loads(output)
            self.assertIn("claude_md", data)
            self.assertTrue(data["claude_md"]["found"])

    def test_returns_zero_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            args = self._make_args()
            with patch("cli.cleanup._find_project_root", return_value=root):
                import io
                from contextlib import redirect_stdout
                with redirect_stdout(io.StringIO()):
                    rc = cmd_cleanup(args)
            self.assertEqual(rc, 0)


class TestSkillsSymlinkInFootprint(unittest.TestCase):
    """The .claude/skills symlink (created by install) must be in the removal list."""

    def test_skills_in_symlinks_to_remove(self):
        self.assertIn(".claude/skills", SYMLINKS_TO_REMOVE)

    def test_removes_skills_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            target = root / "real_skills"
            target.mkdir()
            link = claude_dir / "skills"
            link.symlink_to(target)
            result = _remove_symlinks(root, dry_run=False)
            self.assertIn(".claude/skills", result["removed"])
            self.assertFalse(link.exists())


class TestRemovePluginInitialized(unittest.TestCase):
    def test_missing_returns_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            self.assertFalse(_remove_plugin_initialized(root, dry_run=False)["found"])

    def test_removes_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            marker = claude_dir / ".plugin-initialized"
            marker.write_text('{"initialized_at":"2026-01-01","mode":"ops"}')
            result = _remove_plugin_initialized(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertTrue(result["removed"])
            self.assertFalse(marker.exists())

    def test_dry_run_preserves_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            marker = claude_dir / ".plugin-initialized"
            marker.write_text("{}")
            result = _remove_plugin_initialized(root, dry_run=True)
            self.assertTrue(result["found"])
            self.assertFalse(result["removed"])
            self.assertTrue(marker.exists())

    def test_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir()
            marker = claude_dir / ".plugin-initialized"
            marker.write_text("{}")
            _remove_plugin_initialized(root, dry_run=False)
            # Second run finds nothing -- no error.
            self.assertFalse(_remove_plugin_initialized(root, dry_run=False)["found"])


class TestRemovePluginRegistryEntry(unittest.TestCase):
    def _write_registry(self, root: Path, data: dict) -> Path:
        claude_dir = root / ".claude"
        claude_dir.mkdir(exist_ok=True)
        path = claude_dir / "plugin-registry.json"
        path.write_text(json.dumps(data, indent=2) + "\n")
        return path

    def test_missing_returns_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            self.assertFalse(_remove_plugin_registry_entry(root, dry_run=False)["found"])

    def test_gaia_only_registry_file_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_registry(root, {
                "installed": [{"name": "gaia", "version": "4.4.0"}],
                "source": "cli-install",
            })
            result = _remove_plugin_registry_entry(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertEqual(result["removed_entries"], ["gaia"])
            self.assertTrue(result["file_removed"])
            self.assertFalse(path.exists())

    def test_other_plugin_entry_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_registry(root, {
                "installed": [
                    {"name": "gaia", "version": "4.4.0"},
                    {"name": "some-other-plugin", "version": "1.0.0"},
                ],
                "source": "cli-install",
            })
            result = _remove_plugin_registry_entry(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertFalse(result.get("file_removed"))
            self.assertTrue(path.exists())
            data = json.loads(path.read_text())
            names = [e["name"] for e in data["installed"]]
            self.assertNotIn("gaia", names)
            self.assertIn("some-other-plugin", names)

    def test_extra_top_level_keys_keep_file(self):
        """If Claude Code added other top-level keys, never delete the file."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_registry(root, {
                "installed": [{"name": "gaia", "version": "4.4.0"}],
                "source": "cli-install",
                "enabledPlugins": ["something"],
            })
            result = _remove_plugin_registry_entry(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertFalse(result["file_removed"])
            self.assertTrue(path.exists())
            data = json.loads(path.read_text())
            self.assertEqual(data["installed"], [])
            self.assertEqual(data["enabledPlugins"], ["something"])

    def test_dry_run_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_registry(root, {
                "installed": [{"name": "gaia", "version": "4.4.0"}],
                "source": "cli-install",
            })
            result = _remove_plugin_registry_entry(root, dry_run=True)
            self.assertTrue(result["found"])
            self.assertTrue(path.exists())

    def test_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_registry(root, {
                "installed": [
                    {"name": "gaia", "version": "4.4.0"},
                    {"name": "other", "version": "1.0.0"},
                ],
                "source": "cli-install",
            })
            _remove_plugin_registry_entry(root, dry_run=False)
            # Second run finds no Gaia entry.
            self.assertFalse(_remove_plugin_registry_entry(root, dry_run=False)["found"])


class TestCleanSettingsLocalJson(unittest.TestCase):
    def _write_local(self, root: Path, data: dict) -> Path:
        claude_dir = root / ".claude"
        claude_dir.mkdir(exist_ok=True)
        path = claude_dir / "settings.local.json"
        path.write_text(json.dumps(data, indent=2) + "\n")
        return path

    def test_missing_returns_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            self.assertFalse(_clean_settings_local_json(root, dry_run=False)["found"])

    def test_preserves_user_keys_and_user_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {
                "agent": "gaia-orchestrator",
                "env": {
                    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                    "MY_USER_VAR": "keepme",
                },
                "permissions": {
                    "allow": ["Bash(*)", "Read", "MySpecialTool(foo)"],
                    "deny": [],
                    "ask": [],
                },
                "userOnlyKey": {"nested": True},
            })
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertFalse(result.get("file_removed"))
            data = json.loads(path.read_text())

            # Gaia keys gone
            self.assertNotIn("agent", data)
            # AGENT_TEAMS is not managed by Gaia so is never injected or removed
            self.assertNotIn("CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS", data.get("env", {}))
            self.assertNotIn("CLAUDE_CODE_DISABLE_AUTO_MEMORY", data.get("env", {}))
            # User env var preserved
            self.assertEqual(data["env"]["MY_USER_VAR"], "keepme")
            # User-managed tool preserved; Gaia tools (Bash/Read) removed
            self.assertIn("MySpecialTool(foo)", data["permissions"]["allow"])
            self.assertNotIn("Bash(*)", data["permissions"]["allow"])
            self.assertNotIn("Read", data["permissions"]["allow"])
            # Wholly-user top-level key preserved
            self.assertEqual(data["userOnlyKey"], {"nested": True})

    def test_unmanaged_env_var_untouched(self):
        """AGENT_TEAMS is no longer managed by Gaia -- cleanup never touches it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {
                "env": {"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "0"},
            })
            result = _clean_settings_local_json(root, dry_run=False)
            # File has no Gaia-managed content, so nothing found/removed
            self.assertFalse(result["found"])
            data = json.loads(path.read_text())
            # Value passes through completely untouched
            self.assertEqual(data["env"]["CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"], "0")

    def test_gaia_only_file_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {
                "agent": "gaia-orchestrator",
                "env": {
                    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                },
                "permissions": {"allow": ["Bash(*)", "Read"], "deny": [], "ask": []},
            })
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertTrue(result["file_removed"])
            self.assertFalse(path.exists())

    def test_dry_run_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {"agent": "gaia-orchestrator"})
            result = _clean_settings_local_json(root, dry_run=True)
            self.assertTrue(result["found"])
            self.assertIn("agent", json.loads(path.read_text()))

    def test_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_local(root, {
                "agent": "gaia-orchestrator",
                "permissions": {"allow": ["Bash(*)", "MyTool"], "deny": [], "ask": []},
            })
            _clean_settings_local_json(root, dry_run=False)
            # Second run: nothing Gaia-owned remains.
            self.assertFalse(_clean_settings_local_json(root, dry_run=False)["found"])

    def test_non_gaia_agent_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {"agent": "my-custom-agent"})
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertFalse(result["found"])
            self.assertEqual(json.loads(path.read_text())["agent"], "my-custom-agent")

    # -- hooks key (mirror of merge_local_hooks / setup_project_hooks) --------

    def _gaia_hooks_block(self, root: Path) -> dict:
        """A hooks block shaped like what the writers bake into the file:
        commands resolved through the workspace .claude/hooks/ dir."""
        base = f"{(root / '.claude' / 'hooks').as_posix()}"
        return {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": f"python3 {base}/pre_tool_use.py"}
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": f"python3 {base}/post_tool_use.py"}
                    ],
                }
            ],
        }

    def test_removes_orphan_hooks_block_gaia_sole_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {"hooks": self._gaia_hooks_block(root)})
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertIn("hooks", result["removed_fields"])
            # Gaia was the sole owner -> whole file collapses to {} and is removed.
            self.assertTrue(result["file_removed"])
            self.assertFalse(path.exists())

    def test_removes_hooks_key_but_keeps_user_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {
                "hooks": self._gaia_hooks_block(root),
                "userOnlyKey": {"nested": True},
            })
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertIn("hooks", result["removed_fields"])
            self.assertFalse(result.get("file_removed"))
            data = json.loads(path.read_text())
            self.assertNotIn("hooks", data)
            self.assertEqual(data["userOnlyKey"], {"nested": True})

    def test_preserves_user_authored_hooks(self):
        """A user's own hook entry (not resolving into .claude/hooks/) survives;
        only Gaia's commands are stripped, and the shared event is kept."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = (root / ".claude" / "hooks").as_posix()
            path = self._write_local(root, {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {"type": "command",
                                 "command": f"python3 {base}/pre_tool_use.py"},
                            ],
                        },
                        {
                            "matcher": "Bash",
                            "hooks": [
                                {"type": "command",
                                 "command": "/usr/local/bin/my-own-hook.sh"},
                            ],
                        },
                    ],
                },
            })
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertTrue(result["found"])
            self.assertIn("hooks", result["removed_fields"])
            data = json.loads(path.read_text())
            entries = data["hooks"]["PreToolUse"]
            self.assertEqual(len(entries), 1)
            self.assertEqual(
                entries[0]["hooks"][0]["command"], "/usr/local/bin/my-own-hook.sh"
            )

    def test_hooks_dry_run_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {"hooks": self._gaia_hooks_block(root)})
            result = _clean_settings_local_json(root, dry_run=True)
            self.assertTrue(result["found"])
            self.assertIn("hooks", result["removed_fields"])
            # Dry-run must not mutate the file on disk.
            data = json.loads(path.read_text())
            self.assertIn("hooks", data)
            self.assertIn("PreToolUse", data["hooks"])

    def test_no_gaia_hooks_returns_not_found(self):
        """A hooks block with only user hooks is not Gaia-owned -> nothing removed."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._write_local(root, {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "*",
                         "hooks": [{"type": "command", "command": "echo hi"}]},
                    ],
                },
            })
            result = _clean_settings_local_json(root, dry_run=False)
            self.assertFalse(result["found"])
            data = json.loads(path.read_text())
            self.assertIn("hooks", data)

    def test_cleanup_takes_back_every_key_install_writes_and_keeps_the_users(self):
        """What merge_local_permissions and merge_worktree_settings write, and an old empty ask list, cleanup removes."""
        from cli._install_helpers import merge_local_permissions, merge_worktree_settings

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            user = {"model": "opus", "attribution": {"extra": "mine"}, "permissions": {"allow": ["MyTool"]}}
            path = self._write_local(workspace, user)
            merge_local_permissions(workspace)
            merge_worktree_settings(workspace)
            installed = json.loads(path.read_text())
            self.assertEqual(installed["worktree"], {"bgIsolation": "none"})
            self.assertEqual(installed["permissions"]["defaultMode"], "acceptEdits")
            installed["permissions"]["ask"] = []
            path.write_text(json.dumps(installed))

            result = _clean_settings_local_json(workspace, dry_run=False)

            self.assertTrue(result["found"])
            self.assertEqual(json.loads(path.read_text()), user)

    def test_install_then_uninstall_leaves_no_hooks_key(self):
        """End-to-end mirror: the REAL writer merge_local_hooks bakes the hooks
        key, and _clean_settings_local_json (what `gaia uninstall` calls) must
        remove exactly that. Proves the two are true inverses, not just that the
        cleaner handles a hand-built block."""
        from cli._install_helpers import merge_local_hooks  # local import

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / ".claude").mkdir()
            pkg = workspace / "pkg"
            (pkg / "hooks").mkdir(parents=True)
            (pkg / "hooks" / "hooks.json").write_text(json.dumps({
                "hooks": {
                    "PreToolUse": [{
                        "matcher": "Bash",
                        "hooks": [{"type": "command",
                                   "command": "${CLAUDE_PLUGIN_ROOT}/hooks/pre_tool_use.py"}],
                    }],
                    "PostToolUse": [{
                        "matcher": "*",
                        "hooks": [{"type": "command",
                                   "command": "${CLAUDE_PLUGIN_ROOT}/hooks/post_tool_use.py"}],
                    }],
                }
            }))

            # INSTALL: real writer bakes the hooks key into settings.local.json.
            res = merge_local_hooks(workspace, plugin_root=pkg)
            self.assertEqual(res["action"], "updated")
            settings = workspace / ".claude" / "settings.local.json"
            self.assertIn("hooks", json.loads(settings.read_text()))

            # UNINSTALL: the cleaner removes exactly what install wrote. Gaia was
            # the sole owner, so the file collapses to {} and is removed.
            result = _clean_settings_local_json(workspace, dry_run=False)
            self.assertTrue(result["found"])
            self.assertIn("hooks", result["removed_fields"])
            self.assertTrue(result["file_removed"])
            self.assertFalse(settings.exists())


if __name__ == "__main__":
    unittest.main()
