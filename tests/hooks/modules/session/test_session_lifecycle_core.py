#!/usr/bin/env python3
"""The host-neutral session lifecycle runs on the inputs a host hands it.

Every side effect is stubbed at its source module, so these tests pin what the
core decides -- order, arguments, branch -- from explicit inputs alone, with
Claude Code's own environment variables set to contradict them.
"""

import contextlib
import sys
from pathlib import Path

import pytest


HOOKS_DIR = Path(__file__).parent.parent.parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.session import session_lifecycle
from modules.session.session_lifecycle import SessionStart


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Stub every start dependency and return the ordered list of calls made."""
    made = []

    def stub(target, name, result=None):
        def recorder(*args, **kwargs):
            made.append((name, args, kwargs))
            return result
        monkeypatch.setattr(target + "." + name, recorder)

    stub("modules.session.session_registry", "register_session")
    stub("modules.session.session_registry", "cleanup_stale_entries", 0)
    stub("modules.security.approval_grants", "cleanup_expired_grants", 0)
    stub("modules.security.approval_cleanup", "count_stale_db_pendings", 0)
    stub("modules.session.db_backup", "maybe_backup_db")
    stub("modules.session.contract_drafts_gc", "gc_contract_drafts", 0)
    stub("gaia.retention.session_sweep", "spawn", False)
    stub("gaia.temp_volume", "notice_line", "")
    stub("modules.core.plugin_setup", "run_first_time_setup", "setup done")
    stub("modules.core.plugin_setup", "mark_data_home", "home moved")
    stub("gaia.install_root", "installed_root", tmp_path / "root")
    stub("gaia.install_root", "workspace_status", {"action": "noop", "details": ""})
    stub("modules.session.plugin_upgrade", "reconcile_plugin_install", "")
    monkeypatch.setattr("modules.core.plugin_setup.recorded_in_manifest", contextlib.nullcontext)
    stub("modules.session.session_manifest", "build_session_context", "BIRTH")

    monkeypatch.setenv("CLAUDE_SESSION_ID", "from-the-environment")
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path / "plugin"))
    return made


def _start(tmp_path, **overrides):
    fields = dict(
        session_id="explicit-sid",
        source="startup",
        is_headless=True,
        pinned_build={"hooks_path": "/h", "hooks_hash": "abc"},
        workspace_dir=tmp_path / "ws",
    )
    fields.update(overrides)
    return SessionStart(**fields)


def _names(calls):
    return [name for name, _, _ in calls]


def test_start_maintenance_runs_in_order_on_the_explicit_inputs(calls, tmp_path):
    session_lifecycle.start_session(_start(tmp_path))

    assert _names(calls) == [
        "register_session",
        "cleanup_stale_entries",
        "cleanup_expired_grants",
        "count_stale_db_pendings",
        "maybe_backup_db",
        "gc_contract_drafts",
        "spawn",
        "run_first_time_setup",
        "mark_data_home",
        "installed_root",
        "reconcile_plugin_install",
        "workspace_status",
        "installed_root",
        "notice_line",
        "build_session_context",
    ]
    by_name = {name: (args, kwargs) for name, args, kwargs in calls}
    assert by_name["cleanup_expired_grants"] == ((), {"force": True})
    assert by_name["spawn"] == ((tmp_path / "ws",), {})
    assert by_name["reconcile_plugin_install"] == ((tmp_path / "root",), {})


@pytest.mark.parametrize("host_env, host", [(None, "claude_code"), ("codex", "codex")])
def test_registration_uses_the_given_session_under_the_active_host(calls, tmp_path, monkeypatch, host_env, host):
    if host_env is None:
        monkeypatch.delenv("GAIA_HOST", raising=False)
    else:
        monkeypatch.setenv("GAIA_HOST", host_env)

    session_lifecycle.start_session(_start(tmp_path))

    register = [kwargs for name, _, kwargs in calls if name == "register_session"]
    assert register == [{
        "session_id": "explicit-sid",
        "is_headless": True,
        "pinned_build": {"hooks_path": "/h", "hooks_hash": "abc"},
        "host": host,
    }]


def test_the_default_session_is_never_registered(calls, tmp_path):
    session_lifecycle.start_session(_start(tmp_path, session_id="default"))

    assert "register_session" not in _names(calls)


def test_birth_builds_the_manifest_with_the_notices_as_alarms(calls, tmp_path):
    outcome = session_lifecycle.start_session(_start(tmp_path))

    birth = [kwargs for name, _, kwargs in calls if name == "build_session_context"]
    assert birth == [{
        "source": "startup", "alarms": ["## Data home\nhome moved"], "notices": [],
        "record_injection": True, "session_id": "explicit-sid",
    }]
    assert outcome.context == "BIRTH"
    assert outcome.notices == {"## Data home": "home moved"}
    assert outcome.setup_message == "setup done"


def test_a_resume_adds_its_resume_point_and_a_fresh_environment_to_the_replayed_birth(calls, monkeypatch, tmp_path):
    monkeypatch.setattr("modules.session.session_manifest.build_resume_section",
                        lambda source, sid: f"## Resume point\n{source} {sid}")
    monkeypatch.setattr("modules.session.session_manifest.build_environment_section",
                        lambda sid: f"## Environment\ngaia=9.9.9 session={sid}")

    outcome = session_lifecycle.start_session(_start(tmp_path, source="resume"))

    assert "build_session_context" not in _names(calls)
    assert outcome.context == "## Resume point\nresume explicit-sid\n\n## Environment\ngaia=9.9.9 session=explicit-sid"


def test_compaction_is_a_birth_whose_leftovers_the_block_may_drop(calls, monkeypatch, tmp_path):
    monkeypatch.setattr(session_lifecycle, "_leftovers_notice", lambda d: "2 worktrees")

    outcome = session_lifecycle.start_session(_start(tmp_path, source="compact"))

    birth = [kwargs for name, _, kwargs in calls if name == "build_session_context"]
    assert [(b["source"], b["alarms"], b["notices"]) for b in birth] == [
        ("compact", ["## Data home\nhome moved"], ["## Leftovers\n2 worktrees"]),
    ]
    assert outcome.notices["## Leftovers"] == "2 worktrees"


def test_an_undeclared_root_becomes_a_workspace_alarm(calls, monkeypatch, tmp_path):
    monkeypatch.setattr(
        "gaia.install_root.workspace_status",
        lambda root: {"action": "skipped", "details": f"{root} is not inside a declared workspace."},
    )

    outcome = session_lifecycle.start_session(_start(tmp_path))

    assert outcome.notices["## Workspace"] == f"{tmp_path / 'root'} is not inside a declared workspace."


def test_a_prompt_beats_the_given_session_then_counts_the_given_workspace(monkeypatch):
    made = []
    monkeypatch.setattr(
        "modules.session.session_registry.touch_session",
        lambda sid: made.append(("touch", sid)),
    )

    def due(ws):
        made.append(("count", ws))
        return [{"id": i, "kind": "reminder", "headline": f"due-{i}"} for i in range(4)]
    monkeypatch.setattr("gaia.store.reader.due_now", due)
    monkeypatch.setenv("CLAUDE_SESSION_ID", "from-the-environment")

    context = session_lifecycle.prompt_context("explicit-sid", "me")

    assert made == [("touch", "explicit-sid"), ("count", "me")]
    assert context == (
        "\U0001F514 4 notifications due (`gaia notifications list --unread` to see them)"
    )


def test_the_due_line_shows_once_per_session_and_again_only_for_something_new(monkeypatch):
    monkeypatch.setattr("modules.session.session_registry.touch_session", lambda sid: None)
    due = [{"id": 1, "kind": "reminder", "headline": "a", "due_at": "2026-10-01T12:00:00+00:00"}]
    monkeypatch.setattr("gaia.store.reader.due_now", lambda ws: list(due))

    first = session_lifecycle.prompt_context("sid-a", None)
    repeated = session_lifecycle.prompt_context("sid-a", None)
    other_session = session_lifecycle.prompt_context("sid-b", None)
    due.append({"id": 2, "kind": "reminder", "headline": "b", "due_at": "2026-10-01T13:00:00+00:00"})
    with_new = session_lifecycle.prompt_context("sid-a", None)
    del due[0]
    after_ack = session_lifecycle.prompt_context("sid-a", None)

    assert first.startswith("\U0001F514 1 notification due:")
    assert repeated == ""
    assert other_session == first
    assert with_new.startswith("\U0001F514 2 notifications due:")
    assert after_ack == ""


def test_a_prompt_with_nothing_due_adds_nothing(monkeypatch):
    monkeypatch.setattr("modules.session.session_registry.touch_session", lambda sid: None)
    monkeypatch.setattr("gaia.store.reader.due_now", lambda ws: [])

    assert session_lifecycle.prompt_context("explicit-sid", None) == ""


def test_the_end_unregisters_the_given_session_and_survives_a_registry_error(monkeypatch):
    from modules.session import session_registry

    ended = []
    monkeypatch.setattr(
        session_registry, "unregister_session", lambda session_id: ended.append(session_id)
    )
    session_lifecycle.end_session("explicit-sid")
    session_lifecycle.end_session("")
    assert ended == ["explicit-sid"]

    def boom(session_id):
        raise session_registry.SessionRegistryError("simulated I/O")
    monkeypatch.setattr(session_registry, "unregister_session", boom)
    session_lifecycle.end_session("explicit-sid")
