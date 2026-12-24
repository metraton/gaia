"""
Session Registry — track active host sessions by their session id.

Provides a user-scoped JSON registry at <Gaia data home>/session_registry.json that
records which sessions are currently alive. Liveness is heartbeat-only: the
per-prompt hook calls ``touch_session()`` to refresh
``last_heartbeat``; sessions whose heartbeat is stale beyond
``HEARTBEAT_TTL_SECONDS`` are treated as dead.

Why heartbeat-only:
    Hook processes are ephemeral — each event spawns a fresh Python
    interpreter that exits in milliseconds — so a persisted hook PID is dead
    by the time another hook reads it, and Claude Code does not expose its own
    parent PID to hooks. Heartbeat freshness is the only liveness signal hooks
    can produce that survives between events.

Storage format:
    {
        "sessions": {
            "<session_id>": {
                "started_at": "<ISO-8601 string>",
                "is_headless": <bool>,
                "last_heartbeat": <float epoch seconds>,
                "host": "<adapter host key: claude_code, opencode, codex>",  # optional
                "owner": {"pid": <int>, "created": <int>},  # Codex on Windows; session_watch.py
                "pinned_build": {              # optional; added by session_start
                    "hooks_path": "<realpath of the running .claude/hooks>",
                    "hooks_hash": "<8-hex content digest of that hooks tree>",
                    "build_hash": "<8-hex digest of hooks, skills and gaia/ beside it>"
                }
            }
        }
    }

    Entries without ``last_heartbeat`` are tolerated on read and treated as
    dead (``cleanup_stale_entries`` removes them). Unknown fields are ignored.

    ``pinned_build`` is OPTIONAL on read. Consumers (``gaia doctor``'s "Hooks
    active & fresh" check) MUST treat an absent ``pinned_build`` as UNKNOWN,
    never as a match/pass. SessionStart's matcher is
    ``startup|resume|clear|compact|fork`` and the hook always re-registers and
    re-pins, whatever the ``source``, so only a session that never re-fires
    SessionStart can be left with a stale or absent marker.

Concurrency:
    All writes are atomic via os.replace() after writing to a per-call .tmp
    file. Reads are best-effort; a corrupt or absent file reads as an empty
    registry.

Errors:
    SessionRegistryError — raised for expected failure modes (e.g., bad path).
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


#: A session whose last_heartbeat is older than this is treated as dead by
#: get_live_sessions(). 30 minutes is generous enough to absorb a long-running
#: subagent (no user prompts in flight) while still catching real crashes
#: within a typical work session.
HEARTBEAT_TTL_SECONDS = 1800

#: touch_session() rate-limit. Calling on every hook event would thrash the
#: registry file; 30 seconds is enough resolution for a 30-minute TTL.
_HEARTBEAT_THROTTLE_SECONDS = 30

_REPLACE_BUDGET_SECONDS = 10.0


class SessionRegistryError(Exception):
    """Raised for expected failure modes in session registry operations."""


_coexistence_logged = False


def _legacy_registry_path() -> Path:
    return Path.home() / ".claude" / "session_registry.json"


def coexisting_legacy_registry() -> Optional[Path]:
    """The ``~/.claude`` registry an older Gaia still writes, unseen here, when it sits beside the data-home one; None otherwise."""
    from ..core.paths import get_data_home

    legacy = _legacy_registry_path()
    return legacy if legacy.is_file() and (get_data_home() / "session_registry.json").is_file() else None


def _get_registry_path() -> Path:
    """The registry in Gaia's data home; a registry an older Gaia kept under ``~/.claude`` is moved there first, or logged once when both exist."""
    global _coexistence_logged
    from ..core.paths import get_data_home

    path = get_data_home() / "session_registry.json"
    legacy = _legacy_registry_path()
    if not path.exists() and legacy.is_file():
        try:
            os.replace(legacy, path)
        except OSError as exc:
            logger.warning("session_registry: could not move %s to %s (%s)", legacy, path, exc)
    elif legacy.is_file() and not _coexistence_logged:
        _coexistence_logged = True
        logger.warning("session_registry: %s sits beside %s; an older Gaia still running records its "
                       "sessions there, unseen by this one", legacy, path)
    return path


def _load_registry() -> dict:
    """Load the registry from disk.

    Returns:
        Registry dict with a "sessions" key. Returns {"sessions": {}} when
        the file is absent or corrupt (logs a warning on corrupt).
    """
    path = _get_registry_path()
    if not path.exists():
        return {"sessions": {}}
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if not isinstance(data, dict) or "sessions" not in data:
            raise ValueError("Missing 'sessions' key")
        if not isinstance(data["sessions"], dict):
            raise ValueError("'sessions' must be a dict")
        return data
    except Exception as exc:
        logger.warning(
            "session_registry: corrupt registry at %s (%s) — resetting to empty",
            path,
            exc,
        )
        return {"sessions": {}}


def _save_registry(data: dict) -> None:
    """A sibling .tmp file replaces the target, so readers never see a partial write; os.replace, unlike os.rename,
    overwrites on Windows, where a reader or a virus scan holding either file refuses it for seconds, so it backs off."""
    path = _get_registry_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SessionRegistryError(
            f"session_registry: cannot create directory {path.parent}: {exc}"
        ) from exc

    # Per-call tmp suffix so concurrent writers don't stomp on each other's tmp file.
    tmp_path = path.with_suffix(f".tmp.{os.getpid()}.{os.urandom(4).hex()}")
    try:
        tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        deadline, delay = time.monotonic() + _REPLACE_BUDGET_SECONDS, 0.05
        while True:
            try:
                os.replace(str(tmp_path), str(path))
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 0.5)
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise SessionRegistryError(
            f"session_registry: write failed for {path}: {exc}"
        ) from exc


def register_session(
    session_id: str,
    started_at: Optional[str] = None,
    is_headless: bool = False,
    pinned_build: Optional[dict] = None,
    host: Optional[str] = None,
    owner: Optional[dict] = None,
) -> None:
    """Register a session as active in the user-scoped registry, under the host key that started it when given.

    Heartbeat-only liveness: PID is not tracked. The new entry's
    ``last_heartbeat`` is initialised to the current time so the session is
    immediately considered live by get_live_sessions().

    Args:
        session_id: The host session id for the session to register.
            Must be a non-empty string.
        started_at: ISO-8601 timestamp for session start. Defaults to now
            (UTC) when not provided.
        is_headless: True when this session has no live human watching
            (CI, cron, ``claude --headless``). Headless sessions can be
            filtered out via ``get_live_sessions(include_headless=False)``
            so their pending approvals are not hidden as belonging to a live
            session.
        pinned_build: Optional ``{"hooks_path": str, "hooks_hash": str}``
            snapshot of the hooks tree THIS session loaded at start.
            ``gaia doctor`` compares the wired hooks' hash against it to
            report ACTIVE or STALE. Omitted -> the entry carries no marker
            (doctor reports UNKNOWN).
        owner: The watched host process whose end unregisters this session.

    Raises:
        SessionRegistryError: If session_id is empty or saving fails.
    """
    if not session_id:
        raise SessionRegistryError("register_session: session_id must be non-empty")

    if started_at is None:
        started_at = datetime.now(timezone.utc).isoformat()

    entry = {
        "started_at": started_at,
        "is_headless": bool(is_headless),
        "last_heartbeat": time.time(),
    }
    if host:
        entry["host"] = host
    if owner:
        entry["owner"] = owner
    # Only persist a well-formed marker; a malformed value must not shadow the
    # UNKNOWN-vs-match distinction doctor relies on.
    if isinstance(pinned_build, dict) and pinned_build.get("hooks_hash"):
        entry["pinned_build"] = {
            "hooks_path": str(pinned_build.get("hooks_path", "")),
            "hooks_hash": str(pinned_build["hooks_hash"]),
        }
        if pinned_build.get("build_hash"):
            entry["pinned_build"]["build_hash"] = str(pinned_build["build_hash"])

    data = _load_registry()
    data["sessions"][session_id] = entry
    _save_registry(data)
    logger.debug(
        "session_registry: registered session=%s headless=%s",
        session_id,
        is_headless,
    )


def unregister_session(session_id: str) -> None:
    """Remove a session from the registry when it stops.

    Silently ignores the case where session_id is not found — this is
    normal during shutdown (hook may fire more than once or the entry
    may already have been cleaned up).
    """
    if not session_id:
        logger.warning("unregister_session: called with empty session_id — no-op")
        return

    data = _load_registry()
    if session_id not in data["sessions"]:
        logger.debug(
            "session_registry: unregister called for unknown session=%s (no-op)",
            session_id,
        )
        return

    del data["sessions"][session_id]
    _save_registry(data)
    logger.debug("session_registry: unregistered session=%s", session_id)


def owner_recorded(owner: dict) -> bool:
    """Whether a registered session names *owner*, so a watcher already waits for it."""
    return any(isinstance(row, dict) and row.get("owner") == owner for row in _load_registry()["sessions"].values())


def unregister_owner(owner: dict) -> int:
    """Remove every session that names *owner*; one since resumed in another process names that one and stays."""
    data = _load_registry()
    ended = [key for key, row in data["sessions"].items() if isinstance(row, dict) and row.get("owner") == owner]
    for key in ended:
        del data["sessions"][key]
    if ended:
        _save_registry(data)
    return len(ended)


def is_session_alive(session_id: str) -> bool:
    """Return True if session_id is present in the registry.

    Presence-only check; does not consult heartbeat freshness. Callers
    that need liveness should use ``get_live_sessions()``.
    """
    if not session_id:
        return False
    data = _load_registry()
    return session_id in data["sessions"]


def registered_host(session_id: str) -> Optional[str]:
    """The host the registry records for *session_id*, "" for a row with none, None when it holds no row."""
    entry = _load_registry()["sessions"].get(session_id) if session_id else None
    return str(entry.get("host") or "") if isinstance(entry, dict) else None


def touch_session(session_id: str) -> None:
    """Refresh ``last_heartbeat`` for ``session_id``.

    Throttled: a no-op when the heartbeat was refreshed less than
    ``_HEARTBEAT_THROTTLE_SECONDS`` ago, to avoid thrashing the registry
    file under bursty hook traffic. Also a no-op when the session is not
    registered — touch must never create entries (only register_session
    does), because that would resurrect sessions that should have been
    cleaned up.

    Args:
        session_id: The host session id to refresh. Empty/missing is a
            no-op. Failures are swallowed and logged at debug; this is a
            best-effort liveness signal and must never break the calling
            hook.
    """
    if not session_id:
        return
    try:
        data = _load_registry()
        entry = data["sessions"].get(session_id)
        if entry is None or not isinstance(entry, dict):
            return
        now = time.time()
        last = entry.get("last_heartbeat", 0) or 0
        if now - last < _HEARTBEAT_THROTTLE_SECONDS:
            return
        entry["last_heartbeat"] = now
        _save_registry(data)
    except Exception as exc:  # noqa: BLE001 — deliberate: never break callers
        logger.debug("touch_session(%s) failed (non-fatal): %s", session_id, exc)


def get_live_sessions(include_headless: bool = True) -> set:
    """Return session IDs whose ``last_heartbeat`` is within the TTL.

    Args:
        include_headless: When False, sessions registered with
            ``is_headless=True`` are excluded from the result. ``gaia
            approvals`` passes ``include_headless=False`` when excluding live
            sessions' pendings, so a headless session's pendings still show.

    Returns:
        set[str] of session IDs considered live. Entries with no
        ``last_heartbeat`` are filtered out by the freshness check.
    """
    data = _load_registry()
    now = time.time()
    live: set = set()
    for session_id, entry in data["sessions"].items():
        if not isinstance(entry, dict):
            continue
        if not include_headless and entry.get("is_headless"):
            continue
        heartbeat = entry.get("last_heartbeat", 0) or 0
        if heartbeat and (now - heartbeat) < HEARTBEAT_TTL_SECONDS:
            live.add(session_id)
    return live


def cleanup_stale_entries(grace_seconds: int = 86400) -> int:
    """Remove registry entries whose ``last_heartbeat`` is older than ``grace_seconds``.

    Intended to be called opportunistically (e.g., from SessionStart) to
    keep the registry small. A grace window is used instead of the live-TTL
    so a session that briefly went inactive — closed laptop, suspended VM —
    isn't garbage-collected before it has a chance to send another
    heartbeat.

    Args:
        grace_seconds: Heartbeat age (seconds) beyond which an entry is
            removed. Entries with no ``last_heartbeat`` (legacy schema)
            are removed unconditionally — they cannot be live.

    Returns:
        Number of entries removed.
    """
    data = _load_registry()
    now = time.time()
    to_delete = []
    for session_id, entry in data["sessions"].items():
        if not isinstance(entry, dict):
            # Junk entry — sweep it out.
            to_delete.append(session_id)
            continue
        heartbeat = entry.get("last_heartbeat", 0) or 0
        if heartbeat == 0 or (now - heartbeat) >= grace_seconds:
            to_delete.append(session_id)

    if to_delete:
        for session_id in to_delete:
            del data["sessions"][session_id]
        _save_registry(data)
    return len(to_delete)
