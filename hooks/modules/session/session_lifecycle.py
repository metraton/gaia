"""Host-neutral session lifecycle: start maintenance and context, per-prompt notices, teardown.

A host's entry script translates its own event and environment into these
inputs and formats the result for its wire; nothing here reads either.
"""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SessionStart:
    """What a host knows about the session it is starting."""

    session_id: str
    source: str
    is_headless: bool
    pinned_build: Optional[dict]
    workspace_dir: Path
    approvals_bypassed: bool = False


BYPASS_NOTICE = (
    "Codex started this session with its approvals turned off (permission_mode bypassPermissions: "
    "approval_policy never, or --dangerously-bypass-approvals-and-sandbox). Gaia's hooks still judge every "
    "tool call, but Codex will not stop at its own sandbox boundary to ask. Gaia's install sets approval_policy "
    "on-request in this folder's .codex/config.toml; start Codex without the bypass to restore it."
)


@dataclass(frozen=True)
class StartOutcome:
    """What the host delivers: the setup message, the non-empty notices by title, the context."""

    setup_message: Optional[str]
    notices: dict
    context: str


def start_session(start: SessionStart) -> StartOutcome:
    """Run the start maintenance, then build the birth block for the start's source."""
    run_start_maintenance(start)

    from modules.core.plugin_setup import mark_data_home, run_first_time_setup

    setup_message = run_first_time_setup()
    if setup_message:
        logger.info("Session setup: %s", setup_message)
    try:
        data_home_notice = mark_data_home()
    except Exception as exc:
        logger.warning("data home marker not written (non-fatal): %s", exc)
        data_home_notice = ""

    upgrade_notice, workspace_notice = _reconcile_install()
    notices = {
        "## Database upgrade": upgrade_notice,
        "## Data home": data_home_notice,
        "## Workspace": workspace_notice,
        "## Approvals bypassed": BYPASS_NOTICE if start.approvals_bypassed else "",
        **reading_notices(start.workspace_dir),
    }
    shown = {title: text for title, text in notices.items() if text}
    # Claude Code and Codex replay a resumed conversation, its first birth block included; an update since may move cli=.
    if start.source == "resume":
        from modules.session.session_manifest import build_environment_section, build_resume_section

        sections = (build_resume_section(start.source, start.session_id), build_environment_section(start.session_id))
        context = "\n\n".join(section for section in sections if section)
    else:
        context = birth_context(start.source, start.session_id, shown)
    return StartOutcome(setup_message=setup_message, notices=shown, context=context)


def reading_notices(workspace_dir: Path) -> dict:
    """The start notices that only read the install and the disk, by title; an empty text means none."""
    return {
        "## Install integrity": _install_integrity_notice(),
        "## Shells on PATH": _path_shell_notice(workspace_dir),
        "## Temp space": _temp_space_notice(),
        "## Leftover sweep": _first_sweep_notice(),
        "## Leftovers": _leftovers_notice(workspace_dir),
    }


def birth_context(source: str, session_id: str, notices: dict) -> str:
    """The birth block for ``source`` with ``notices`` as its alarms, leftovers last as the block's room allows."""
    shown = {title: text for title, text in notices.items() if text}
    alarms = [f"{title}\n{text}" for title, text in shown.items() if title != "## Leftovers"]
    leftovers = [f"{title}\n{text}" for title, text in shown.items() if title == "## Leftovers"]
    return start_context(source, alarms, session_id, notices=leftovers)


_SAME_HOST_SOURCES = frozenset({"compact", "resume"})


def _reap_dead_turns(start: SessionStart) -> None:
    """Reap dead DISPATCHED rows, sparing every session the registry holds live and, after a compact or resume, the starting one; an unreadable registry reaps nothing."""
    from gaia.approvals.reading import live_sessions
    from gaia.store.writer import STALE_TURN_SECONDS
    from modules.agents.dispatch_lifecycle import reap_stale_turn

    spared = live_sessions()
    if spared is None:
        return
    if start.source in _SAME_HOST_SOURCES and start.session_id:
        spared.add(start.session_id)
    reaped = reap_stale_turn(older_than_seconds=STALE_TURN_SECONDS, spare_sessions=frozenset(spared))["reaped"]
    if reaped:
        logger.info("dispatch_lifecycle: reaped %d dead dispatched turn(s) at SessionStart", len(reaped))


def _watched_owner() -> Optional[dict]:
    """The Codex process a watcher unregisters when it ends, started unless a row already names it; None without one."""
    from modules.session.session_registry import owner_recorded
    from modules.session.session_watch import codex_owner, start_watch

    try:
        owner = codex_owner()
        if owner and not owner_recorded(owner):
            logger.info("session_watch: watching Codex pid %s from pid %s", owner["pid"], start_watch(owner))
        return owner
    except Exception as exc:
        logger.warning("session_watch: Codex is not watched, so its sessions end by hook or heartbeat: %s", exc)
        return None


def run_start_maintenance(start: SessionStart) -> None:
    """Registry, approval, dead-turn, backup, draft and worktree upkeep; each step fails alone.

    Safe to repeat for the same session: registration replaces its entry and
    every other step acts only on what is stale. The leftover sweep starts
    after registration so this session's entry already protects what it owns.
    """
    from modules.session.session_registry import SessionRegistryError, register_session

    if start.source == "compact":
        from modules.security.memory_skill_guard import record_skill_dropped
        from modules.session import register_skill

        record_skill_dropped(start.session_id)
        register_skill.record_dropped(start.session_id)

    try:
        if start.session_id and start.session_id != "default":
            from adapters.registry import active_host

            host = active_host()
            owner = _watched_owner() if host == "codex" else None
            register_session(
                session_id=start.session_id,
                is_headless=start.is_headless,
                pinned_build=start.pinned_build,
                host=host,
                **({"owner": owner} if owner else {}),
            )
    except SessionRegistryError as exc:
        logger.warning("session_registry register failed (non-fatal): %s", exc)

    try:
        from modules.session.session_registry import cleanup_stale_entries
        removed = cleanup_stale_entries()
        if removed:
            logger.info("session_registry: cleaned %d stale entries", removed)
    except Exception as exc:
        logger.debug("cleanup_stale_entries failed (non-fatal): %s", exc)

    try:
        from modules.security.approval_grants import cleanup_expired_grants
        cleaned = cleanup_expired_grants(force=True)
        if cleaned:
            logger.info(
                "approval_grants: cleaned %d expired/orphan files at SessionStart", cleaned,
            )
    except Exception as exc:
        logger.debug("cleanup_expired_grants failed (non-fatal): %s", exc)

    # Counted, never reaped: a pending may belong to a live session in another
    # window, and only SubagentStop knows when its agent finished without it.
    try:
        from modules.security.approval_cleanup import count_stale_db_pendings
        stale = count_stale_db_pendings()
        if stale:
            logger.info(
                "approval_cleanup: %d DB pending(s) past TTL at SessionStart "
                "(reported only; SubagentStop reaps them)",
                stale,
            )
    except Exception as exc:
        logger.debug("count_stale_db_pendings failed (non-fatal): %s", exc)

    try:
        _reap_dead_turns(start)
    except Exception as exc:
        logger.debug("reap_stale_turn failed (non-fatal): %s", exc)

    try:
        from modules.session.db_backup import maybe_backup_db
        pid = maybe_backup_db()
        if pid:
            logger.info("db_backup: SessionStart backup started detached (pid %s)", pid)
    except Exception as exc:
        logger.debug("maybe_backup_db failed (non-fatal): %s", exc)

    try:
        from modules.session.contract_drafts_gc import gc_contract_drafts
        pruned = gc_contract_drafts()
        if pruned:
            logger.info("contract_drafts_gc: pruned %d stale draft(s) at SessionStart", pruned)
    except Exception as exc:
        logger.debug("gc_contract_drafts failed (non-fatal): %s", exc)

    try:
        from gaia.retention.session_sweep import spawn
        if spawn(start.workspace_dir):
            logger.info("session_sweep: started detached at SessionStart")
    except Exception as exc:
        logger.debug("session_sweep spawn failed (non-fatal): %s", exc)

    try:
        from gaia import conclusions, signals
        if start.session_id != "default":
            signals.baseline(start.session_id)
            conclusions.baseline(start.session_id)
    except Exception as exc:
        logger.debug("signals or conclusions baseline failed (non-fatal): %s", exc)


def _install_integrity_notice() -> str:
    try:
        from gaia.install_root import installed_root
        from modules.session.install_integrity import integrity_notice
        return integrity_notice(installed_root())
    except Exception as exc:
        logger.debug("install integrity notice failed (non-fatal): %s", exc)
        return ""


def _path_shell_notice(workspace_dir: Path) -> str:
    try:
        from adapters.registry import active_host
        from gaia.path_shells import codex_path, exposure
        from gaia.paths import data_dir

        return exposure(workspace_dir, data_dir(), codex_path()) if active_host() == "codex" else ""
    except Exception as exc:
        logger.warning("shells on PATH not checked (non-fatal): %s", exc)
        return ""


def _temp_space_notice() -> str:
    try:
        from gaia.temp_volume import notice_line
        return notice_line()
    except Exception as exc:
        logger.debug("temp space notice failed (non-fatal): %s", exc)
        return ""


def _first_sweep_notice() -> str:
    try:
        from gaia.retention.session_sweep import first_run_notice
        return first_run_notice()
    except Exception as exc:
        logger.debug("first sweep notice failed (non-fatal): %s", exc)
        return ""


def _leftovers_notice(workspace_dir: Path) -> str:
    """Counts of leftover worktrees, branches and scratch across the declared workspace's repos."""
    try:
        from gaia.retention.workspace_leftovers import leftovers_notice
        return leftovers_notice(workspace_dir)
    except Exception as exc:
        logger.debug("leftovers_notice failed (non-fatal): %s", exc)
        return ""


def _reconcile_install() -> tuple[str, str]:
    """Migrate and seed the installed database; return the upgrade and workspace notices.

    The plugin channel never runs ``gaia install``, so its session start is
    where the database is reconciled. No workspace is registered here: the
    workspace notice explains how to declare one when the installed folder lies
    outside every declared root.
    """
    from gaia.install_root import NoInstallFolder, installed_root, workspace_status
    from modules.core.plugin_setup import recorded_in_manifest

    try:
        workspace_root = installed_root()
    except NoInstallFolder as exc:
        logger.info("no installed workspace: %s", exc)
        workspace_root = None
    upgrade_notice = ""
    try:
        from modules.session.plugin_upgrade import reconcile_plugin_install
        if workspace_root is not None:
            with recorded_in_manifest():
                upgrade_notice = reconcile_plugin_install(workspace_root)
    except Exception as exc:
        logger.warning("plugin upgrade check failed (non-fatal): %s", exc)
        upgrade_notice = f"Gaia could not check its database at session start: {exc}"

    workspace_notice = ""
    if workspace_root is not None:
        try:
            status = workspace_status(workspace_root)
            if status["action"] == "skipped":
                workspace_notice = status["details"]
        except Exception as exc:
            logger.warning("workspace status not read (non-fatal): %s", exc)
    return upgrade_notice, workspace_notice


def start_context(source: str, alarms: list, session_id: str = "", notices: list = ()) -> str:
    """Return ``session_id``'s birth block for ``source``, a compaction included; "" when building fails."""
    try:
        from modules.session.session_manifest import build_session_context
        return build_session_context(
            source=source, alarms=alarms, notices=notices, record_injection=True, session_id=session_id,
        )
    except Exception as exc:
        logger.debug("build_session_context failed (non-fatal): %s", exc)
        return ""


def prompt_context(session_id: str, workspace: Optional[str]) -> str:
    """Refresh the session heartbeat, then return the context a user prompt carries."""
    refresh_heartbeat(session_id)
    lines = (
        preferences_line(session_id), due_line(session_id, workspace), signals_line(session_id),
        conclusions_lines(session_id),
    )
    return "\n".join(line for line in lines if line)


def preferences_line(session_id: str) -> str:
    """Return the line naming the user's conversation preferences, with the human-register reminder until the skill is loaded; "" when none or on failure."""
    try:
        from gaia.store.reader import user_memory_rows
        from modules.context.user_sections import is_conversation_preference
        from modules.context.user_sections import preferences_line as render
        from modules.security.memory_skill_guard import skill_loads_observable
        from modules.session import register_skill

        rows = [row for row in user_memory_rows() if is_conversation_preference(row)]
        remind = skill_loads_observable() and not register_skill.loaded(session_id)
        return render(rows, remind_register=remind) if rows else ""
    except Exception as exc:
        logger.warning("preferences line failed (advisory, skipping): %s", exc)
        return ""


def refresh_heartbeat(session_id: str) -> None:
    """Mark a registered session as still alive; an unregistered one stays absent."""
    try:
        from modules.session.session_registry import touch_session
        touch_session(session_id)
    except Exception as exc:
        logger.debug("touch_session failed (non-fatal): %s", exc)


DUE_ITEMIZED_MAX = 3


def due_line(session_id: str, workspace: Optional[str]) -> str:
    """Return the due notifications line when something came due that this session was not shown yet; "" otherwise, an ack included."""
    try:
        from gaia.store.reader import due_now

        due = due_now(workspace)
    except Exception as exc:
        logger.warning("due notifications not read (advisory, skipping): %s", exc)
        return ""
    if not session_id or session_id == "default":
        return notifications_counter(workspace, due)
    shown = sorted(f"{row['id']}@{row.get('due_at') or ''}" for row in due)
    path = _due_cursor_path(session_id)
    try:
        seen = set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        seen = set()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(shown), encoding="utf-8")
    except OSError as exc:
        logger.debug("due cursor not written (non-fatal): %s", exc)
    return notifications_counter(workspace, due) if set(shown) - seen else ""


def _due_cursor_path(session_id: str) -> Path:
    from gaia.paths import state_dir

    return state_dir() / "due_cursor" / f"{re.sub(r'[^A-Za-z0-9._-]', '-', session_id)[:120]}.json"


def notifications_counter(workspace: Optional[str], due: Optional[list] = None) -> str:
    """Return what ``## Due`` shows for ``workspace`` (None: every one), or for the given ``due`` rows: up to three items in its line shape, else their count; "" when none or on failure."""
    try:
        from datetime import datetime, timezone

        from gaia.store.reader import due_now
        from modules.session.session_manifest import due_item_line

        due = due_now(workspace) if due is None else due
        if not due:
            return ""
        noun = "notification" if len(due) == 1 else "notifications"
        if len(due) <= DUE_ITEMIZED_MAX:
            now = datetime.now(timezone.utc)
            return "\n".join([f"\U0001F514 {len(due)} {noun} due:", *(f"  {due_item_line(row, now)}" for row in due)])
        return f"\U0001F514 {len(due)} {noun} due (`gaia notifications list --unread` to see them)"
    except Exception as exc:
        logger.warning("notifications counter failed (advisory, skipping): %s", exc)
        return ""


def signals_line(session_id: str) -> str:
    """Return the line naming what other sessions changed since this one last looked; "" when none or on failure."""
    if session_id == "default":
        return ""
    try:
        from gaia.signals import take_line
        return take_line(session_id)
    except Exception as exc:
        logger.warning("signals line failed (advisory, skipping): %s", exc)
        return ""


def conclusions_lines(session_id: str) -> str:
    """Return the conclusions of this session's specialists that closed undelivered; "" when none or on failure."""
    if session_id == "default":
        return ""
    try:
        from gaia.conclusions import take_lines
        from modules.agents.proposal_notices import background_notice
        return take_lines(session_id, background_notice)
    except Exception as exc:
        logger.warning("conclusions lines failed (advisory, skipping): %s", exc)
        return ""


def end_session(session_id: Optional[str]) -> None:
    """Remove the session from the registry so liveness filters stop counting it."""
    from modules.session.session_registry import SessionRegistryError, unregister_session

    try:
        if session_id:
            unregister_session(session_id=session_id)
            logger.info("SessionEnd: unregistered session %s", session_id)
    except SessionRegistryError as exc:
        logger.warning("session_registry unregister failed (non-fatal): %s", exc)

    try:
        from gaia.signals import forget
        forget(session_id)
        if session_id:
            _due_cursor_path(session_id).unlink(missing_ok=True)
    except Exception as exc:
        logger.debug("signals or due cursor not removed (non-fatal): %s", exc)
