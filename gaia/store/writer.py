"""
gaia.store.writer -- CRUD API for the Gaia SQLite substrate.

`upsert_project`, `upsert_app` and `bulk_upsert` consult
`agent_permissions(table_name, agent_name, allow_write)` before touching data.
If the (table, agent) pair is missing or has ``allow_write=0``, the operation
returns ``{"status": "rejected", "reason": "not_authorized"}`` without
modifying the DB. The other writers here carry no such gate.

Vocabulary:
  * ``workspaces`` table -- organizational containers (e.g. "me", "bildwiz").
  * ``projects`` table  -- git-bearing source projects within a workspace.
  * Column ``workspace`` -- FK to workspaces.name.
  * Column ``project``   -- FK to projects(workspace, name).

Patterns inspired by engram (https://github.com/koaning/engram), MIT License.
No runtime dependency on engram. See NOTICE.md.

Public API::

    upsert_project(workspace, name, fields, agent, topic_key=None) -> dict
    upsert_app(workspace, project, name, fields, agent, topic_key=None) -> dict
    delete_missing_in(table, workspace, surviving_keys) -> int
    bulk_upsert(table, workspace, rows, agent) -> dict
    wipe_workspace(workspace) -> None
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from gaia.agent_identity import dispatch_agent_from_env

if TYPE_CHECKING:  # annotation-only; runtime imports of gaia.state stay lazy
    from gaia.state.task_closure import GateVerdict

# Schema file lives alongside this module
_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# Tables we recognize (whitelist for delete_missing_in / bulk_upsert)
_KNOWN_TABLES = {
    "workspaces",
    "projects",
    "apps",
    "libraries",
    "services",
    "features",
    "project_facets",
    "tf_modules",
    "tf_live",
    "releases",
    "workloads",
    "clusters_defined",
    "clusters",
    "integrations",
    "gaia_installations",
    "machines",
}


# ---------------------------------------------------------------------------
# Approval window
# ---------------------------------------------------------------------------
#
# APPROVAL_WINDOW_MINUTES is the single lifetime of every grant a user signs --
# reactive Bash, plan-first COMMAND_SET and protected-path write alike. It is
# counted from the DECISION (the grant row is born at activation) and sealed into
# every request by gaia.approvals.core.seal_request, so the user sees the window
# being signed; settle_plan_command extends a set's window by its items' run time.
#
# It is DELIBERATELY distinct from DEFAULT_PENDING_TTL_MINUTES (1440), how long
# an UNANSWERED request waits for the human; see
# tests/hooks/test_pending_scanner_cleanup.py::TestTTLConstants.
#
# It lives here because writer is the dependency leaf of the approval planes:
# gaia.approvals and the hooks approval_grants module import from writer, while
# writer imports neither.
APPROVAL_WINDOW_MINUTES = 30

APPROVAL_GRANT_TTL_MINUTES = APPROVAL_WINDOW_MINUTES
PLAN_COMMAND_SET_TTL_MINUTES = APPROVAL_WINDOW_MINUTES


# ---------------------------------------------------------------------------
# Plan-first COMMAND_SET reservation lifetime
# ---------------------------------------------------------------------------
#
# PLAN_COMMAND_RESERVATION_TTL_MINUTES bounds a single RESERVATION inside a live
# grant: the window in which one reserved index stays bound to the tool call that
# reserved it.
#
# It exists because a reservation is taken at the point Gaia AUTHORIZES and
# released at the point the command SETTLES, and nothing guarantees the second
# point is ever reached. A host may refuse the command downstream of Gaia's allow
# (measured: OpenCode blocked an allowed index 0), and then settle_plan_command
# never runs. Without a window the slot stays taken forever: the grant can no
# longer advance, yet it is not failed either, so an approval the user genuinely
# signed becomes unusable for a reason the user never chose. Expiry reverses only
# that -- it does NOT spend the consent, because a host refusal is not the user
# withdrawing it, and it is NOT settle_plan_command(success=False), which is
# reserved for a command that actually ran and failed.
#
# The window must exceed the longest a single reserved command can legitimately
# still be executing, since reclaiming a slot whose command is mid-flight would
# authorize the same index twice. It must also stay well inside
# PLAN_COMMAND_SET_TTL_MINUTES (30), or one abandoned index would consume the
# whole grant. 10 minutes sits between the two: longer than any single item a
# validated set may hold (each is one atomic non-interactive invocation, never a
# chain), and short enough that a grant survives several abandoned attempts.
#
# Crucially, expiry does not loosen retry freshness, which is carried by a
# DIFFERENT column: reserved_tool_use_ids_json is the append-only history of every
# id that ever reserved, while reservation_tool_use_id is only the current slot.
# Clearing the slot leaves the history intact, so a retry still requires a tool
# call the grant has never seen.
PLAN_COMMAND_RESERVATION_TTL_MINUTES = 10

# The reason_code stamped on the NOOP that records an abandoned reservation. It is
# metadata, not an event type: the chain's event_type CHECK is closed, and NOOP is
# already the marker for a refusal that moves no authorization state.
RESERVATION_ABANDONED_REASON_CODE = "reservation_abandoned_unexecuted"


# ---------------------------------------------------------------------------
# SCOPE_FILE_PATH grant lifetime
# ---------------------------------------------------------------------------
#
# The same approval window. Unlike the command lanes it is this lane's ONLY
# bound: a path grant is reusable inside its window (one fix is several Edits to
# the same file), so the window alone carries the replay bound.
FILE_PATH_GRANT_TTL_MINUTES = APPROVAL_WINDOW_MINUTES


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------

def _db_path() -> Path:
    """Resolve the DB path via gaia.paths, imported lazily to avoid import-time side effects."""
    from gaia.paths import db_path
    return db_path()


# Busy-timeout (ms) applied to EVERY connection: when a connection cannot
# immediately acquire the lock it needs (another writer holds RESERVED, or a
# BEGIN IMMEDIATE is waiting on the write lock), SQLite retries internally for
# up to this long before returning SQLITE_BUSY. This is the first line of
# defense against "database is locked" under genuine concurrency -- it turns
# an instant failure into a bounded wait for the common contention case. The
# retry wrapper (`_retry_on_locked`) covers the residual case where even this
# window is exhausted.
_BUSY_TIMEOUT_MS = 5000

# Materialization sentinel: `schema_version` is the LAST object created by
# schema.sql, so its presence proves the ENTIRE schema has been applied and
# committed (executescript runs the statements in file order). Checking a
# late-created sentinel -- rather than a table created early like `workspaces`
# -- is what makes the fresh-DB check safe under concurrency: a connection
# never proceeds on a half-built schema where an early table exists but the
# `agent_contract_handoffs` table or its `contract_id` UNIQUE index does not.
_SCHEMA_SENTINEL = "schema_version"

# Retry policy for the residual "database is locked" case (BEGIN IMMEDIATE +
# busy_timeout handle the common contention; this covers the rest).
_MAX_WRITE_RETRIES = 8
_WRITE_RETRY_BASE_SLEEP = 0.05


def _has_object(con: sqlite3.Connection, name: str) -> bool:
    """Return True iff ``name`` exists in sqlite_master (any object type)."""
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ? LIMIT 1",
        (name,),
    ).fetchone()
    return row is not None


def _has_application_tables(con: sqlite3.Connection) -> bool:
    """Return True iff the DB already carries any non-internal user table.

    Used to recognize a DB that was initialized OUTSIDE this materializer -- a
    test fixture built from a minimal inline schema, or any externally-managed
    DB -- so schema.sql is not force-reapplied on top of it. Excludes SQLite's
    own internal objects (``sqlite_%``, e.g. ``sqlite_sequence``, autoindexes).
    """
    row = con.execute(
        "SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    return row is not None


# EXPECTED_SCHEMA_VERSION is declared once, in bin/cli/doctor.py; the migration
# engine reads it the same way. An unsealed database is one `gaia migrate`
# cannot place on the chain, so schema.sql is sealed at the version it builds.
_DOCTOR_PY = Path(__file__).resolve().parents[2] / "bin" / "cli" / "doctor.py"


@functools.lru_cache(maxsize=1)
def _expected_schema_version() -> int | None:
    """The schema version this code expects, or None when the build declares none."""
    try:
        text = _DOCTOR_PY.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^EXPECTED_SCHEMA_VERSION\s*=\s*(\d+)", text, re.MULTILINE)
    return int(m.group(1)) if m else None


_MIGRATION_GUARD_PY = Path(__file__).resolve().parents[2] / "scripts" / "migration_guard.py"


def _last_breaking_version(version: int) -> int | None:
    """The minimum code version the shipped migrations imply at ``version``.

    Read through the migration engine's own guard so the writer's seal and
    `gaia migrate`'s seals derive the minimum from one parser; None when the
    build ships no migrations.
    """
    if not _MIGRATION_GUARD_PY.is_file():
        return None
    import importlib.util

    name = "_gaia_migration_guard"
    guard = sys.modules.get(name)
    if guard is None:
        spec = importlib.util.spec_from_file_location(name, _MIGRATION_GUARD_PY)
        guard = importlib.util.module_from_spec(spec)
        # dataclasses resolve their module through sys.modules while executing.
        sys.modules[name] = guard
        spec.loader.exec_module(guard)
    return guard.last_breaking_version(_MIGRATION_GUARD_PY.parent / "migrations", version)


def _seal_materialized_schema(con: sqlite3.Connection) -> None:
    """Record the version schema.sql just built, when this build declares one."""
    expected = _expected_schema_version()
    if expected is None:
        return
    con.execute(
        "INSERT OR IGNORE INTO schema_version "
        "(version, applied_at, description, min_code_version) "
        "VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, ?)",
        (
            expected,
            "sealed by the writer: schema.sql materialized",
            _last_breaking_version(expected),
        ),
    )


# ---------------------------------------------------------------------------
# Schema-direction gate
# ---------------------------------------------------------------------------
#
# A database sealed by a newer Gaia records min_code_version, the oldest code
# that may still write to it:
# - code at or above that version writes, warning once per process;
# - older code, or any code when no minimum is recorded, has every write through
#   _connect refused while reads keep working;
# - moving the database down is never the fix: migrations only run forward;
# - the state is read once per process per path, which is safe because a
#   process only ever migrates its own database forward.

class SchemaAheadError(sqlite3.DatabaseError):
    """A write refused because the database is newer than this code allows."""


_SCHEMA_VERSION_BY_DB: dict[str, tuple[int | None, int | None]] = {}

_WRITE_ACTIONS = frozenset({
    sqlite3.SQLITE_INSERT,
    sqlite3.SQLITE_UPDATE,
    sqlite3.SQLITE_DELETE,
    sqlite3.SQLITE_CREATE_TABLE,
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_CREATE_VIEW,
    sqlite3.SQLITE_CREATE_VTABLE,
    sqlite3.SQLITE_DROP_TABLE,
    sqlite3.SQLITE_DROP_INDEX,
    sqlite3.SQLITE_DROP_TRIGGER,
    sqlite3.SQLITE_DROP_VIEW,
    sqlite3.SQLITE_DROP_VTABLE,
    sqlite3.SQLITE_ALTER_TABLE,
    sqlite3.SQLITE_REINDEX,
})


def _read_schema_version(con: sqlite3.Connection) -> int | None:
    """MAX(schema_version.version), or None for a database with no ledger."""
    try:
        row = con.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _read_min_code_version(con: sqlite3.Connection) -> int | None:
    """min_code_version of the newest seal, or None without the column or a value."""
    try:
        row = con.execute(
            "SELECT min_code_version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def writes_refused(live: int | None, expected: int | None, minimum: int | None) -> bool:
    """Whether code at ``expected`` must not write to a database at ``live``."""
    if live is None or expected is None or live <= expected:
        return False
    return minimum is None or minimum > expected


def schema_ahead_message(
    live: int, expected: int, db_path: Path, minimum: int | None = None
) -> str:
    """The refusal a write to a database past this code's window receives."""
    required = live if minimum is None else minimum
    reason = (
        "records no minimum code version it accepts"
        if minimum is None
        else f"requires Gaia code at schema v{minimum} or newer since a breaking migration"
    )
    return (
        f"gaia.db at {db_path} is at schema v{live} and {reason}; this Gaia "
        f"expects v{expected}, so it refuses to write to it; reads keep working. "
        f"Install a Gaia whose schema version is at least v{required} (`gaia "
        f"install` or `gaia update` of a newer release in this installation, or "
        f"`gaia dev` from a newer checkout). Do not downgrade the database."
    )


def schema_compatible_notice(live: int, expected: int, minimum: int, db_path: Path) -> str:
    """The warning for a newer database that still accepts writes from this code."""
    return (
        f"gaia.db at {db_path} is at schema v{live}, newer than the v{expected} "
        f"this Gaia expects; it accepts code from v{minimum}, so this Gaia keeps "
        f"reading and writing. Run `gaia install` (or `gaia update`) in this "
        f"installation to catch up before a breaking migration stops it."
    )


def _schema_ahead(con: sqlite3.Connection, db_path: Path) -> str | None:
    """The refusal message when ``db_path`` is past this code's window, else None.

    The database state is read once per process per path, and a newer database
    still inside the window is announced on stderr at that same single read.
    """
    expected = _expected_schema_version()
    if expected is None:
        return None
    key = str(db_path.resolve())
    if key not in _SCHEMA_VERSION_BY_DB:
        live = _read_schema_version(con)
        minimum = _read_min_code_version(con)
        _SCHEMA_VERSION_BY_DB[key] = (live, minimum)
        if live is not None and live > expected and not writes_refused(live, expected, minimum):
            print(schema_compatible_notice(live, expected, minimum, db_path), file=sys.stderr)
    live, minimum = _SCHEMA_VERSION_BY_DB[key]
    if not writes_refused(live, expected, minimum):
        return None
    return schema_ahead_message(live, expected, db_path, minimum)


def schema_versions(db_path: Path) -> tuple[int | None, int | None, int | None]:
    """(database version, version this code expects, database's min_code_version),
    None where unknown; never writes."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        live = _read_schema_version(con)
        minimum = _read_min_code_version(con)
    finally:
        con.close()
    return live, _expected_schema_version(), minimum


def schema_behind_route(live: int, expected: int) -> str:
    """The commands that bring a database at ``live`` up to the ``expected`` schema."""
    return (
        f"`gaia migrate plan` shows the chain and what it reaches, then "
        f"`gaia migrate apply --consent-chain v{live}..v{expected}` applies it"
    )


def schema_behind_message(db_path: Path) -> str | None:
    """The notice for a database older than this code, naming the migration; None when it is not behind or cannot be read."""
    try:
        live, expected, _ = schema_versions(db_path)
    except sqlite3.Error:
        return None
    if live is None or expected is None or live >= expected:
        return None
    return (
        f"gaia.db at {db_path} is at schema v{live}; this Gaia expects v{expected}, so what "
        f"reads or writes the newer structure fails until it is migrated: "
        f"{schema_behind_route(live, expected)}."
    )


def _account_home() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError, AttributeError):
        return os.environ.get("USERPROFILE") or os.path.expanduser("~")


STORE_ENTRY_ENV = "GAIA_STORE_ENTRY_POINT"
_GAIA_ROOT = Path(__file__).resolve().parents[2]


def _is_store(target: str, home: str) -> bool:
    real = os.path.realpath(os.path.join(home, ".gaia", "gaia.db"))
    try:
        return target == real or os.path.samefile(target, real)
    except OSError:
        return False


def _runs_as_entry_point() -> bool:
    if os.environ.get(STORE_ENTRY_ENV):
        return True
    main = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main:
        return False
    path = Path(os.path.realpath(main))
    return path.parent == _GAIA_ROOT / "hooks" or path in (_GAIA_ROOT / "bin" / "gaia", _GAIA_ROOT / "opencode" / "bridge.py")


def real_store_refusal(db_path: Path) -> str | None:
    """The refusal for writing the account's real store from a pytest run (D197) or from outside Gaia's entry points.

    This is an accidental-write wall against stray scripts and tests, not a
    privilege boundary: code running as the user can still pass as an entry
    point; a store process under a separate user is a future brief.
    """
    target = os.path.realpath(db_path)
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules or "_pytest" in sys.modules:
        if not _is_store(target, _account_home()):
            return None
        return (
            f"a test run (pytest) never writes Gaia's real data directory {os.path.dirname(target)}; "
            "point GAIA_DATA_DIR or GAIA_DB at a temporary one"
        )
    homes = {_account_home(), os.path.expanduser("~")}
    if _runs_as_entry_point() or not any(_is_store(target, home) for home in homes):
        return None
    return (
        f"the accidental-write wall keeps Gaia's real store {target} for Gaia's own entry points "
        "(the gaia CLI, the hook scripts); write it through the gaia CLI"
    )


def assert_schema_writable(db_path: Path) -> None:
    """Raise SchemaAheadError when ``db_path`` is past this code's compatibility window or is the real store under pytest.

    For the few writers that open their own connection instead of _connect.
    """
    refusal = real_store_refusal(db_path)
    if refusal:
        raise SchemaAheadError(refusal)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        message = _schema_ahead(con, db_path)
    finally:
        con.close()
    if message:
        raise SchemaAheadError(message)


def _refuse_main_writes(action, arg1, arg2, dbname, trigger):
    """sqlite3 authorizer: deny every change to the main database, allow the rest."""
    if action == sqlite3.SQLITE_ALTER_TABLE:
        dbname = arg1
    if action in _WRITE_ACTIONS and dbname != "temp":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class _Cursor(sqlite3.Cursor):
    """Cursor whose schema-gate denials carry the refusal message."""

    def execute(self, *args):
        with _named_refusal(self.connection):
            return super().execute(*args)

    def executemany(self, *args):
        with _named_refusal(self.connection):
            return super().executemany(*args)

    def executescript(self, *args):
        with _named_refusal(self.connection):
            return super().executescript(*args)


class _Connection(sqlite3.Connection):
    """Connection whose schema-gate denials carry the refusal message.

    sqlite3 reports an authorizer denial as a bare "not authorized"; this class
    replaces it with ``schema_ahead`` when the gate is what denied.
    """

    schema_ahead: str | None = None

    def cursor(self, factory=_Cursor):
        return super().cursor(factory)

    def execute(self, *args):
        with _named_refusal(self):
            return super().execute(*args)

    def executemany(self, *args):
        with _named_refusal(self):
            return super().executemany(*args)

    def executescript(self, *args):
        with _named_refusal(self):
            return super().executescript(*args)


@contextlib.contextmanager
def _named_refusal(con: sqlite3.Connection):
    try:
        yield
    except sqlite3.DatabaseError as exc:
        message = getattr(con, "schema_ahead", None)
        if message and "not authorized" in str(exc):
            raise SchemaAheadError(message) from exc
        raise


def _ensure_schema_materialized(con: sqlite3.Connection, db_path: Path) -> None:
    """Materialize the schema exactly once, safe under concurrent first-write.

    The decision is driven by the ACTUAL presence of the schema (a committed
    sentinel object), never by file existence, because ``sqlite3.connect()``
    itself creates the empty file. The materialization is serialized across processes by
    an ``O_EXCL`` lock file so only one process runs ``executescript`` while any
    others WAIT for it to finish and release the lock -- then re-check and skip.
    The schema is fully idempotent (every ``CREATE ... IF NOT EXISTS``), so the
    take-over-a-stale-lock fallback is harmless.
    """
    # Fast path: schema fully present and committed.
    if _has_object(con, _SCHEMA_SENTINEL):
        return

    lock_path = Path(str(db_path) + ".init-lock")
    deadline = time.monotonic() + 30.0
    fd: int | None = None
    while fd is None:
        try:
            # Whoever wins O_EXCL owns materialization; everyone else waits.
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError:
            # Another process is materializing. Do NOT read the schema yet --
            # it may be half-built. Wait for the lock to be released, then take
            # it and re-check under the lock (the winner will have committed the
            # full schema, sentinel included, before releasing).
            if time.monotonic() > deadline:
                # Assume an orphaned lock (a crashed materializer); take over.
                fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
                break
            time.sleep(0.02)
    try:
        if not _has_object(con, _SCHEMA_SENTINEL):
            # A DB that already carries application tables but lacks the sentinel
            # was initialized OUTSIDE this materializer (a test fixture built from
            # a minimal inline schema, or any externally-managed DB). Applying
            # schema.sql on top is destructive: each CREATE TABLE IF NOT EXISTS is
            # a no-op against the pre-existing table, but the trailing CREATE INDEX
            # /TRIGGER then references a column the inline table never declared
            # (e.g. idx_briefs_topic_key ON briefs(topic_key)) -> OperationalError.
            # So materialize ONLY a genuinely-empty DB; never clobber a populated
            # one. This check is deliberately made HERE, under the O_EXCL lock, not
            # in the unlocked fast path above: for a real concurrent first-write the
            # winner commits the sentinel (the schema's LAST object) before releasing
            # the lock, so any waiter re-checking here always sees the sentinel and
            # returns at the line above -- it never reaches this emptiness test on a
            # half-built schema. The test therefore only distinguishes a truly fresh
            # DB (materialize) from an externally-initialized one (skip).
            if _has_application_tables(con):
                return
            con.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
            _seal_materialized_schema(con)
            con.commit()
    finally:
        os.close(fd)
        try:
            os.unlink(str(lock_path))
        except OSError:
            pass


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a connection, ensuring the schema is materialized.

    Args:
        db_path: Optional explicit DB path (used by tests). When None,
            resolves via ``gaia.paths.db_path()``.

    Returns:
        Open sqlite3.Connection with foreign_keys=ON and a busy_timeout set.
        When the database is past this code's compatibility window, every
        write on it raises SchemaAheadError; reads are unaffected.
    """
    if db_path is None:
        db_path = _db_path()

    refusal = real_store_refusal(db_path)
    if refusal and not db_path.exists():
        raise SchemaAheadError(refusal)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), factory=_Connection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    # Wait (bounded) for a contended lock instead of failing instantly -- the
    # first defense against "database is locked" under concurrent writers.
    con.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")

    # SQLite has no built-in SHA-256, so gaia_sha256 is registered here as a Python
    # function taking one TEXT argument and returning its hex digest.
    def _gaia_sha256(value: str | None) -> str:
        return hashlib.sha256((value or "").encode("utf-8")).hexdigest()

    con.create_function("gaia_sha256", 1, _gaia_sha256, deterministic=True)

    # Materialize the schema based on ACTUAL presence (not file existence),
    # serialized so a concurrent first-write can never observe a missing table.
    _ensure_schema_materialized(con, db_path)
    _stamp_signals_with_session(con)
    con.schema_ahead = _schema_ahead(con, db_path) or refusal
    if con.schema_ahead:
        con.set_authorizer(_refuse_main_writes)
    return con


def _stamp_signals_with_session(con: sqlite3.Connection) -> None:
    """Attribute the signals this connection's writes raise to the host session it runs in."""
    # A main-schema trigger cannot read the environment, and one calling a function
    # only this factory registers would break every other connection writing memory.
    from gaia.agent_identity import host_session_from_env

    session = host_session_from_env()
    if not session:
        return
    con.create_function("gaia_writer_session", 0, lambda: session, deterministic=True)
    with contextlib.suppress(sqlite3.OperationalError):
        con.execute(
            "CREATE TEMP TRIGGER IF NOT EXISTS trg_signals_session "
            "AFTER INSERT ON signals WHEN NEW.session_id IS NULL BEGIN "
            "UPDATE signals SET session_id = gaia_writer_session() WHERE id = NEW.id; END"
        )


def _is_locked_error(exc: BaseException) -> bool:
    """True iff ``exc`` is a SQLite 'database is locked'/'busy' OperationalError."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _retry_on_locked(work):
    """Run ``work()`` with bounded backoff retry on 'database is locked'.

    ``work`` must be self-contained (open its own connection, run its
    transaction, close). Each retry gets a fresh attempt from scratch, so it is
    safe only for operations that are idempotent under re-execution -- which the
    contract/handoff writers are (``ON CONFLICT(contract_id) DO NOTHING`` plus a
    rolled-back-on-failure transaction leave no partial state to re-apply). Any
    OperationalError that is NOT a lock/busy error propagates immediately.
    """
    last_exc: BaseException | None = None
    for attempt in range(_MAX_WRITE_RETRIES):
        try:
            return work()
        except sqlite3.OperationalError as exc:
            if not _is_locked_error(exc):
                raise
            last_exc = exc
            time.sleep(_WRITE_RETRY_BASE_SLEEP * (attempt + 1))
    assert last_exc is not None  # loop ran at least once
    raise last_exc


def _now_iso() -> str:
    """Return current UTC time as ISO8601 (Z suffix)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Permission enforcement
# ---------------------------------------------------------------------------

def _is_authorized(con: sqlite3.Connection, table_name: str, agent: str) -> bool:
    """Return True iff (table_name, agent) has allow_write=1."""
    row = con.execute(
        "SELECT allow_write FROM agent_permissions WHERE table_name = ? AND agent_name = ?",
        (table_name, agent),
    ).fetchone()
    if row is None:
        return False
    return bool(row[0])


def _rejected(reason: str = "not_authorized") -> dict:
    return {"status": "rejected", "reason": reason}


def _applied(extra: dict | None = None) -> dict:
    out = {"status": "applied"}
    if extra:
        out.update(extra)
    return out


# ---------------------------------------------------------------------------
# Identity resolution (workspaces.identity)
# ---------------------------------------------------------------------------

def _resolve_identity(workspace: str, workspace_path: Path | None = None) -> str:
    """Resolve workspace identity, remote-derived and read directly.

    Rule:
      * If ``workspace_path`` is provided AND ``workspace_path / .git`` is a
        directory (the workspace root is itself a git project), resolve identity from
        the git remote of that directory, read DIRECTLY via
        ``gaia.project._git_remote_origin`` + ``_normalize_remote``.
      * Otherwise (organizational workspace -- no .git at the root), the
        identity IS the workspace name. We do NOT leak the remote of a child
        project up to the workspace row.

    This deliberately does NOT go through ``gaia.project.current()``, which is
    path-based (it answers "which workspace am I in" by disk location, not by
    remote). The ``workspaces.identity`` column must remain the normalized git
    remote (``host/owner/repo``) so two clones of the same remote collapse to
    the same identity row, and a child project's remote never becomes the
    identity of its organizational workspace.

    Falls back to the lowercased workspace name when path resolution fails or no
    remote is configured.

    Args:
        workspace:      Workspace name used as the fallback / organizational identity.
        workspace_path: Directory whose git remote may supply the identity.
                        Defaults to None (treated as organizational workspace).
    """
    if workspace_path is None:
        return workspace.lower()

    # Only resolve a remote-derived identity when the workspace root is itself
    # a git project. Organizational workspaces (no .git at root) keep their
    # name as identity.
    try:
        if not (workspace_path / ".git").is_dir():
            return workspace.lower()
        from gaia.project import _git_remote_origin, _normalize_remote
        remote = _git_remote_origin(workspace_path)
        if remote:
            ident = _normalize_remote(remote)
            if ident:
                return ident
    except Exception:
        pass
    return workspace.lower()


def _ensure_workspace_row(
    con: sqlite3.Connection,
    workspace: str,
    workspace_path: Path | None = None,
) -> None:
    """Insert the workspaces row for a workspace when it is absent.

    Identity is resolved from the git remote of ``workspace_path`` at insertion
    time IFF the workspace root itself is a git project (see
    :func:`_resolve_identity`). An existing row is left untouched.

    Args:
        con:            Open SQLite connection.
        workspace:      Workspace name (workspaces.name PK).
        workspace_path: Directory whose git remote may supply the identity.
                        When None, identity defaults to the workspace name.
    """
    existing = con.execute(
        "SELECT name FROM workspaces WHERE name = ?",
        (workspace,),
    ).fetchone()
    if existing is not None:
        return
    identity = _resolve_identity(workspace, workspace_path)
    con.execute(
        "INSERT INTO workspaces (name, identity, created_at) VALUES (?, ?, ?)",
        (workspace, identity, _now_iso()),
    )


# ---------------------------------------------------------------------------
# Public API: set_workspace_last_scan_at
# ---------------------------------------------------------------------------

def set_workspace_last_scan_at(
    workspace: str,
    ts: str | None = None,
    *,
    db_path: Path | None = None,
) -> None:
    """Record the ISO8601 timestamp of the most recent successful gaia scan.

    Called by the scan pipeline (``tools/scan``) after a scan run.
    The workspaces row is created (via _ensure_workspace_row) if it does
    not yet exist. The root is never written here: only
    :func:`declare_workspace` records one.

    Args:
        workspace: Workspace name (workspaces.name PK).
        ts:        ISO8601 UTC timestamp string. Defaults to _now_iso().
        db_path:   Optional explicit DB path (used by tests).
    """
    if ts is None:
        ts = _now_iso()

    con = _connect(db_path)
    try:
        _ensure_workspace_row(con, workspace)
        # A successful scan of an installed workspace means the workspace IS
        # live: stamp last_scan_at AND reactivate it (status='active',
        # missing_since=NULL). This mirrors project reactivation (v16) at the
        # workspace level (v17 DEMOTE) -- a workspace that was previously
        # demoted but is installed again on re-scan recovers cleanly. A retired
        # workspace stays retired: only `gaia workspace declare` brings it back.
        con.execute(
            "UPDATE workspaces SET last_scan_at = ?, "
            "status = CASE WHEN status = 'retired' THEN status ELSE 'active' END, "
            "missing_since = NULL WHERE name = ?",
            (ts, workspace),
        )
        con.commit()
    finally:
        con.close()


class WorkspaceDeclarationError(ValueError):
    """A declaration that would rebind a declared name or root."""


def declare_workspace(
    name: str, root: Path, *, dry_run: bool = False, db_path: Path | None = None,
) -> dict:
    """Record *name* as a workspace rooted at *root*.

    Returns ``{"outcome", "dropped_alias", "ledger"}``. ``outcome`` is
    ``"created"``, ``"adopted"`` or ``"noop"``: ``adopted`` gives a root to an
    existing row that had none, so the history already filed under that name
    stays with it. A retired row becomes active, and a retire alias of *name*
    is dropped so *name* means itself again; ``dropped_alias`` names its
    target and ``ledger`` the undo ledger that records it, which
    ``gaia workspace retire --undo`` reads back. A name declared at another
    root, or a root declared under another name, raises
    :class:`WorkspaceDeclarationError` and writes nothing; so does
    ``dry_run``, which reports what the declaration would do.
    """
    from gaia.store.workspace_retire import alias_target, write_declare_ledger

    root_path = str(root.resolve())
    db_file = Path(db_path) if db_path is not None else _db_path()
    con = _connect(db_file)
    try:
        holder = con.execute(
            "SELECT name FROM workspaces WHERE root_path = ? AND name != ?",
            (root_path, name),
        ).fetchone()
        if holder is not None:
            raise WorkspaceDeclarationError(
                f"{root_path} is already declared as workspace {holder['name']!r}"
            )
        row = con.execute(
            "SELECT root_path FROM workspaces WHERE name = ?", (name,)
        ).fetchone()
        if row is not None and row["root_path"]:
            if row["root_path"] == root_path:
                return {"outcome": "noop", "dropped_alias": None, "ledger": None}
            raise WorkspaceDeclarationError(
                f"workspace {name!r} is already declared at {row['root_path']}"
            )
        report = {
            "outcome": "adopted" if row is not None else "created",
            "dropped_alias": alias_target(con, name) if row is not None else None,
            "ledger": None,
        }
        if report["dropped_alias"] == name:
            report["dropped_alias"] = None
        if dry_run:
            return report
        previous = con.execute(
            "SELECT status, missing_since FROM workspaces WHERE name = ?", (name,)
        ).fetchone()
        alias_row = con.execute(
            "SELECT alias, target, created_at, ledger FROM workspace_aliases WHERE alias = ?",
            (name,),
        ).fetchone()
        _ensure_workspace_row(con, name, root)
        con.execute(
            "UPDATE workspaces SET root_path = ?, status = 'active', missing_since = NULL "
            "WHERE name = ?",
            (root_path, name),
        )
        if alias_row is not None:
            con.execute("DELETE FROM workspace_aliases WHERE alias = ?", (name,))
            report["ledger"] = str(write_declare_ledger(
                db_file, name, root_path, dict(alias_row),
                previous["status"] if previous else None,
                previous["missing_since"] if previous else None,
            ))
        con.commit()
        return report
    finally:
        con.close()


def mark_workspace_demoted(
    workspace: str,
    *,
    ts: str | None = None,
    db_path: Path | None = None,
) -> bool:
    """Soft-delete a workspace whose Gaia install footprint disappeared (DEMOTE).

    Sets ``status='missing'`` and ``missing_since=<now>`` on the workspaces row
    instead of deleting it, mirroring :func:`mark_missing_in` for projects (v16)
    at the workspace level (v17). The row, its projects, and all historical
    context survive; the workspace is simply no longer treated as live.

    This does NOT touch ``last_scan_at``: a demoted workspace must not receive
    a fresh scan timestamp.

    Only a row that is not ALREADY missing is touched -- a row already
    ``status='missing'`` keeps its original ``missing_since`` (first-seen-gone),
    so repeated re-scans of a still-demoted directory do not keep bumping it.

    The workspace row is NOT created if it does not exist: marking a never-seen
    directory demoted is meaningless. Returns True only when an existing,
    previously-active row was transitioned to missing.

    Args:
        workspace: Workspace name (workspaces.name PK).
        ts:        ISO8601 UTC timestamp for missing_since. Defaults to now.
        db_path:   Optional explicit DB path (used by tests).

    Returns:
        True when an existing active row was marked missing; False otherwise
        (no such row, or already missing).
    """
    if ts is None:
        ts = _now_iso()

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            row = con.execute(
                "SELECT status FROM workspaces WHERE name = ?",
                (workspace,),
            ).fetchone()
            if row is None:
                con.commit()
                return False
            if row["status"] in ("missing", "retired"):
                # Already demoted keeps its original missing_since; retired outranks missing.
                con.commit()
                return False
            con.execute(
                "UPDATE workspaces SET status = 'missing', missing_since = ? "
                "WHERE name = ?",
                (ts, workspace),
            )
            con.commit()
            return True
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Column ownership map (coalesce-or-omit + agent-owned protection)
# ---------------------------------------------------------------------------
#
# Semantics:
#   * Coalesce-or-omit: a column is only written when its key is PRESENT in
#     the caller's `fields` mapping (even when the value is explicitly None,
#     e.g. ``missing_since=None`` to reactivate a project). A key ABSENT from
#     `fields` is left OUT of the INSERT/UPDATE entirely -- the column keeps
#     its current value instead of being forced to NULL just because a given
#     scan run's payload did not mention it. This is the fix for the
#     "columns go NULL when a rescan omits them" clobber.
#   * Agent-owned protection: a column named in the table's `_AGENT_OWNED`
#     set is stripped from `fields` before the coalesce-or-omit step
#     whenever the caller passes ``strip_agent_owned=True`` -- the scan path
#     (bulk_upsert's projects/apps branches, populate_project) always does.
#     A direct caller that does NOT set ``strip_agent_owned`` (tests, or any
#     future agent-driven write) keeps full write access -- the flag gates
#     the SCAN PATH specifically, not the column in the abstract.
#
# `description` is agent-owned. The scan path (strip_agent_owned=True) can never
# write it, regardless of what a caller's `fields` dict contains -- it is
# stripped by _present_fields before the coalesce-or-omit step.
_PROJECTS_AGENT_OWNED: frozenset = frozenset({"description"})
# `role` is NOT agent-owned here: tools/scan/role_detector.py detects it and
# every scan refreshes it, so it belongs to the scanner.
_APPS_AGENT_OWNED: frozenset = frozenset({"description", "status"})


def _present_fields(
    fields: Mapping[str, Any],
    recognized: Sequence[str],
    *,
    strip: frozenset = frozenset(),
) -> dict:
    """Return the subset of `recognized` keys actually supplied in `fields`.

    Powers coalesce-or-omit: building the INSERT/UPDATE column list from this
    dict's keys means an omitted scanner-owned column is never forced to NULL,
    and (when `strip` names the table's agent-owned columns) the scan path can
    never write agent-owned data regardless of what its payload happens to
    include.
    """
    return {k: fields[k] for k in recognized if k in fields and k not in strip}


def _find_collision_free_name(
    con: sqlite3.Connection,
    workspace: str,
    name: str,
    project_identity: str | None,
) -> str:
    """Return a `projects.name` guaranteed not to collide with a DIFFERENT
    physical repo already occupying ``(workspace, name)``.

    Two distinct repos (distinct ``project_identity``) can legitimately share
    a basename under the same workspace (e.g. two "foo" repos nested under
    different containers). Without this guard, upserting the second one would
    silently overwrite the first via the ``(workspace, name)`` UNIQUE
    constraint.

    Read-only (issues no writes) so it is safe to call from a dry-run preview
    as well as from inside upsert_project's write transaction. When the
    existing occupant shares the SAME identity (or the slot is free, or the
    slot's identity is unset/legacy), the name is returned unchanged --
    disambiguation only fires for a CONFIRMED different physical repo.

    Args:
        con: Open connection (used read-only here).
        workspace: Workspace name.
        name: Candidate project name.
        project_identity: The NEW row's stable identity, or None/empty (in
            which case no collision can be detected and `name` is returned
            unchanged).

    Returns:
        `name` unchanged, or `name` suffixed with `-2`, `-3`, ... until a free
        (or same-identity) slot is found.
    """
    if not project_identity:
        return name

    def _occupied_by_other(candidate: str) -> bool:
        row = con.execute(
            "SELECT project_identity FROM projects WHERE workspace = ? AND name = ?",
            (workspace, candidate),
        ).fetchone()
        existing_identity = row["project_identity"] if row else None
        return bool(existing_identity) and existing_identity != project_identity

    if not _occupied_by_other(name):
        return name

    suffix = 2
    while True:
        candidate = f"{name}-{suffix}"
        if not _occupied_by_other(candidate):
            return candidate
        suffix += 1


def preview_project_name(
    workspace: str,
    name: str,
    project_identity: str | None,
    *,
    db_path: Path | None = None,
    extra_claimed: Mapping[str, str] | None = None,
) -> str:
    """Read-only preview of the name :func:`upsert_project` would actually use.

    Lets a dry-run report the REAL, collision-free name without writing
    anything. ``extra_claimed`` lets a caller iterating a batch of repos in
    one pass (e.g. ``tools/scan/classify.py::scan``) fold in names already
    "claimed" earlier in the SAME batch -- names that a real ``apply=True``
    run would already have committed to the DB by the time a later repo in
    the batch is processed (commits are sequential), but that a dry-run,
    which writes nothing, cannot see via the DB alone.

    Args:
        workspace: Workspace name.
        name: Candidate project name.
        project_identity: The repo's stable identity, or None/empty.
        db_path: Optional explicit DB path (used by tests).
        extra_claimed: Optional ``{name: project_identity}`` map of names
            already claimed earlier in the same in-progress batch.

    Returns:
        The name that would be used, disambiguated if needed.
    """
    if not project_identity:
        return name
    if extra_claimed and name in extra_claimed:
        if extra_claimed[name] == project_identity:
            return name
        # In-memory collision against an earlier repo in this same batch --
        # resolve purely in-memory first (no DB round trip needed to know
        # this slot is taken), then fall through to the DB-aware resolver
        # starting from the first candidate suffix.
        suffix = 2
        while True:
            candidate = f"{name}-{suffix}"
            claimed_identity = extra_claimed.get(candidate)
            if claimed_identity is None:
                break
            if claimed_identity == project_identity:
                return candidate
            suffix += 1
        name = candidate

    # Dry-run touches-nothing guarantee: never let a PREVIEW materialize the
    # DB. `_connect()` runs schema.sql when the file is absent, which would
    # create the data dir during a --dry-run scan (regression caught by
    # tests/cli/test_scan.py::test_dry_run_does_not_touch_db). A DB that does
    # not yet exist has zero rows to collide with, so the in-memory
    # `extra_claimed` resolution above is already the complete answer.
    resolved = db_path if db_path is not None else _db_path()
    if not resolved.exists():
        return name

    con = _connect(resolved)
    try:
        # Identity-collapse fidelity: upsert_project (identity-collapse path)
        # looks up any existing row keyed by project_identity and UPDATEs it
        # IN PLACE, returning that row's PERSISTED name -- which can differ
        # from `name` when the row was first seen under a different basename.
        # A dry-run preview must return that SAME survivor name; otherwise a
        # still-present project (survivor under the persisted name) is counted
        # as vanished and would_mark_missing over-counts vs. did_mark_missing.
        if _projects_has_identity_column(con):
            existing = con.execute(
                "SELECT name FROM projects WHERE project_identity = ?",
                (project_identity,),
            ).fetchone()
            if existing is not None:
                return existing["name"]
        return _find_collision_free_name(con, workspace, name, project_identity)
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: upsert_project
# ---------------------------------------------------------------------------

_PROJECT_FIELDS = ("role", "remote_url", "platform", "primary_language", "group_name", "path", "status", "missing_since", "project_identity", "description")


def _projects_has_identity_column(con: sqlite3.Connection) -> bool:
    """Return True iff the live ``projects`` table carries ``project_identity``.

    Guards the identity-collapse path against a DB that predates the v18
    migration. When the column is absent, :func:`upsert_project` degrades to
    the ``(workspace, name)`` UPSERT so an un-migrated DB keeps working.
    """
    rows = con.execute("PRAGMA table_info(projects)").fetchall()
    return any(r[1] == "project_identity" for r in rows)


def upsert_project(*args, **kwargs) -> dict:
    """``_upsert_project_once`` retried with bounded backoff while another session holds the database."""
    return _retry_on_locked(lambda: _upsert_project_once(*args, **kwargs))


def _upsert_project_once(
    workspace: str,
    name: str,
    fields: Mapping[str, Any],
    agent: str,
    topic_key: str | None = None,
    *,
    db_path: Path | None = None,
    workspace_path: Path | None = None,
    strip_agent_owned: bool = False,
) -> dict:
    """Upsert a projects row, enforcing per-agent write permission.

    Args:
        workspace: Workspace name (matches workspaces.name / projects.workspace).
        name: Project name (basename).
        fields: Dict of column->value pairs. Recognized keys:
            ``role``, ``remote_url``, ``platform``, ``primary_language``,
            ``group_name``, ``path``, ``status``, ``missing_since``,
            ``project_identity``, ``description``. A key ABSENT from `fields` is coalesce-or-
            omit: the column keeps its current value instead of being forced
            to NULL (see the ownership map above `_PROJECTS_AGENT_OWNED`). A
            key present with value None (e.g. ``missing_since=None``) is an
            explicit write -- this is how the scanner reactivates a
            previously-missing project (pass status='active' and
            missing_since=None together). When ``project_identity`` is
            non-null and the live schema carries the column (v18+), the
            UPSERT collapses on that stable identity (normalized remote
            first): the same project reached from another workspace updates
            the existing row in place, keeping its (workspace, name) PK,
            instead of inserting a duplicate. Moving the row to its nearest
            declared workspace is ``move_project``'s job (the scan calls it
            before upserting). ``status`` defaults to 'active' when
            not provided (or explicitly None).
        agent: Agent name. Must have allow_write=1 for table 'projects' in
            agent_permissions.
        topic_key: Optional dimension key. Coalesced: an explicit value
            overwrites; omitting it (None) preserves the existing value
            instead of nulling it on every rescan.
        db_path: Optional explicit DB path (used by tests).
        workspace_path: Directory whose git remote supplies the workspaces.identity
            value. Pass ``project_path`` from the scanner for correct
            multi-workspace ingestion.
        strip_agent_owned: When True (the scan path -- bulk_upsert's
            projects branch, populate_project), any key in
            ``_PROJECTS_AGENT_OWNED`` is dropped from `fields` before the
            coalesce-or-omit step, regardless of what the caller supplied.
            Direct callers leave this False and keep full write access.

    Returns:
        {"status": "applied", "name": <final name used, disambiguated if a
        genuine repo-name collision was detected -- see
        :func:`_find_collision_free_name`>} on success.
        {"status": "rejected", "reason": "not_authorized"} if the agent lacks
        write permission for the 'projects' table.
    """
    con = _connect(db_path)
    try:
        if not _is_authorized(con, "projects", agent):
            return _rejected()
        has_identity_col = _projects_has_identity_column(con)
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace, workspace_path)

            present = _present_fields(
                fields, _PROJECT_FIELDS,
                strip=_PROJECTS_AGENT_OWNED if strip_agent_owned else frozenset(),
            )
            # Default status to 'active' when not explicitly provided (or
            # explicitly None). Newly-inserted rows and re-upserted live
            # projects always carry an explicit status value -- unchanged
            # historical default.
            if present.get("status") is None:
                present["status"] = "active"
            now = _now_iso()
            project_identity = present.get("project_identity")

            # Identity-collapse path: when a stable project_identity is
            # supplied AND the live schema carries the column, the SAME physical
            # repo must map to ONE row regardless of the workspace/root it was
            # scanned from. We look up any existing row keyed by that identity
            # (the partial unique index idx_projects_identity guarantees at most
            # one) and UPDATE it IN PLACE, preserving its original (workspace,
            # name) PK -- the first-seen vantage wins, later scans only refresh
            # the row's scanner-owned columns. This is what makes the
            # "same repo from two roots -> 0 duplicates" query hold. Only the
            # columns actually PRESENT in `fields` are updated (coalesce-or-
            # omit); scanner-owned columns this call didn't mention keep their
            # current value instead of being nulled.
            if has_identity_col and project_identity:
                existing = con.execute(
                    "SELECT workspace, name FROM projects WHERE project_identity = ?",
                    (project_identity,),
                ).fetchone()
                if existing is not None:
                    set_parts = [f"{c} = ?" for c in present.keys()]
                    set_parts += ["scanner_ts = ?", "topic_key = COALESCE(?, topic_key)"]
                    params = list(present.values()) + [now, topic_key]
                    con.execute(
                        f"UPDATE projects SET {', '.join(set_parts)} "
                        f"WHERE workspace = ? AND name = ?",
                        (*params, existing["workspace"], existing["name"]),
                    )
                    con.commit()
                    return _applied({"name": existing["name"]})

            # No identity match -- this is a NEW row (or a legacy DB with no
            # identity column). Resolve a collision-free name so a DIFFERENT
            # physical repo sharing this basename never silently overwrites
            # an existing, unrelated row.
            final_name = name
            if has_identity_col and project_identity:
                final_name = _find_collision_free_name(con, workspace, name, project_identity)

            if has_identity_col:
                insert_cols = ["workspace", "name"] + list(present.keys()) + ["scanner_ts", "topic_key"]
                insert_vals = [workspace, final_name] + list(present.values()) + [now, topic_key]
                update_clause_parts = [f"{c} = excluded.{c}" for c in present.keys()]
                update_clause_parts += [
                    "scanner_ts = excluded.scanner_ts",
                    "topic_key = COALESCE(excluded.topic_key, topic_key)",
                ]
                con.execute(
                    f"INSERT INTO projects ({', '.join(insert_cols)}) "
                    f"VALUES ({', '.join(['?'] * len(insert_cols))}) "
                    f"ON CONFLICT(workspace, name) DO UPDATE SET {', '.join(update_clause_parts)}",
                    insert_vals,
                )
            else:
                # Backward-compat: un-migrated DB without project_identity.
                # No collision-free naming is possible without an identity
                # signal -- degrades to the historical (workspace, name) key.
                # Drop `project_identity` from `present`: the legacy schema
                # does not carry that column at all.
                legacy_present = {k: v for k, v in present.items() if k != "project_identity"}
                insert_cols = ["workspace", "name"] + list(legacy_present.keys()) + ["scanner_ts", "topic_key"]
                insert_vals = [workspace, final_name] + list(legacy_present.values()) + [now, topic_key]
                update_clause_parts = [f"{c} = excluded.{c}" for c in legacy_present.keys()]
                update_clause_parts += [
                    "scanner_ts = excluded.scanner_ts",
                    "topic_key = COALESCE(excluded.topic_key, topic_key)",
                ]
                con.execute(
                    f"INSERT INTO projects ({', '.join(insert_cols)}) "
                    f"VALUES ({', '.join(['?'] * len(insert_cols))}) "
                    f"ON CONFLICT(workspace, name) DO UPDATE SET {', '.join(update_clause_parts)}",
                    insert_vals,
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied({"name": final_name})
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: upsert_app
# ---------------------------------------------------------------------------

_APP_FIELDS = ("kind", "description", "status")


def upsert_app(
    workspace: str,
    project: str,
    name: str,
    fields: Mapping[str, Any],
    agent: str,
    topic_key: str | None = None,
    *,
    db_path: Path | None = None,
    strip_agent_owned: bool = False,
) -> dict:
    """Upsert an apps row, enforcing per-agent write permission.

    Args:
        workspace: Workspace name (matches apps.workspace).
        project: Parent project name (must reference a row in the
                 ``projects`` table).
        name: App name.
        fields: Dict with optional keys ``kind``, ``description``, ``status``.
            A key ABSENT from `fields` is coalesce-or-omit: the column keeps
            its current value instead of being forced to NULL. A key present
            (even with value None) is an explicit write.
        agent: Agent name. Requires allow_write=1 for table 'apps'.
        topic_key: Optional dimension key. Coalesced: an explicit value
            overwrites; omitting it (None) preserves the existing value.
        db_path: Optional explicit DB path (used by tests).
        strip_agent_owned: When True (the scan path -- bulk_upsert's apps
            branch), ``description`` and ``status`` (``_APPS_AGENT_OWNED``)
            are dropped from `fields` before the coalesce-or-omit step,
            regardless of what the caller supplied. Direct callers leave
            this False and keep full write access.

    Returns:
        {"status": "applied"} on success.
        {"status": "rejected", "reason": "not_authorized"} otherwise.
    """
    con = _connect(db_path)
    try:
        if not _is_authorized(con, "apps", agent):
            return _rejected()
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace)
            # Ensure parent project row exists -- create a minimal stub if missing
            existing_project = con.execute(
                "SELECT name FROM projects WHERE workspace = ? AND name = ?",
                (workspace, project),
            ).fetchone()
            if existing_project is None:
                con.execute(
                    "INSERT INTO projects (workspace, name, scanner_ts) VALUES (?, ?, ?)",
                    (workspace, project, _now_iso()),
                )
            present = _present_fields(
                fields, _APP_FIELDS,
                strip=_APPS_AGENT_OWNED if strip_agent_owned else frozenset(),
            )
            now = _now_iso()
            insert_cols = ["workspace", "project", "name"] + list(present.keys()) + ["topic_key", "scanner_ts"]
            insert_vals = [workspace, project, name] + list(present.values()) + [topic_key, now]
            update_clause_parts = [f"{c} = excluded.{c}" for c in present.keys()]
            update_clause_parts += [
                "topic_key = COALESCE(excluded.topic_key, topic_key)",
                "scanner_ts = excluded.scanner_ts",
            ]
            con.execute(
                f"INSERT INTO apps ({', '.join(insert_cols)}) "
                f"VALUES ({', '.join(['?'] * len(insert_cols))}) "
                f"ON CONFLICT(workspace, project, name) DO UPDATE SET {', '.join(update_clause_parts)}",
                insert_vals,
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: delete_missing_in
# ---------------------------------------------------------------------------

def delete_missing_in(
    table: str,
    workspace: str,
    surviving_keys: Iterable[Sequence[Any]],
    *,
    db_path: Path | None = None,
) -> int:
    """Delete rows from `table` (filtered by workspace) whose primary
    key is NOT in surviving_keys.

    Args:
        table: Target table name (must be in _KNOWN_TABLES).
        workspace: Workspace name (workspace FK value).
        surviving_keys: Iterable of tuples representing the PK fragments to
            keep. For ``projects`` use ``[(name,), ...]``. For ``apps`` use
            ``[(project, name), ...]``.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        Number of rows deleted.

    Raises:
        ValueError: if `table` is not in the whitelist.
    """
    if table not in _KNOWN_TABLES:
        raise ValueError(f"unknown table: {table!r}")

    surviving = list(surviving_keys)
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            pk_columns = {
                "workspaces": ("name",),
                "projects": ("name",),
                "apps": ("project", "name"),
                "libraries": ("project", "name"),
                "services": ("project", "name"),
                "features": ("project", "name"),
                "project_facets": ("project", "scope", "key"),
                "tf_modules": ("project", "name"),
                "tf_live": ("project", "name"),
                "releases": ("project", "name"),
                "workloads": ("project", "name"),
                "clusters_defined": ("project", "name"),
                "clusters": ("name",),
                "integrations": ("name",),
                "gaia_installations": ("machine",),
                "machines": ("name",),
            }[table]

            cols_sql = ", ".join(pk_columns)
            existing = con.execute(
                f"SELECT {cols_sql} FROM {table} WHERE workspace = ?",
                (workspace,),
            ).fetchall()
            existing_set = {tuple(row) for row in existing}
            surviving_set = {tuple(s) for s in surviving}
            to_delete = existing_set - surviving_set

            count = 0
            for key in to_delete:
                placeholders = " AND ".join(f"{c} = ?" for c in pk_columns)
                con.execute(
                    f"DELETE FROM {table} WHERE workspace = ? AND {placeholders}",
                    (workspace, *key),
                )
                count += 1
            con.commit()
            return count
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: mark_missing_in (soft-delete; mirror of delete_missing_in)
# ---------------------------------------------------------------------------

def mark_missing_in(
    table: str,
    workspace: str,
    surviving_keys: Iterable[Sequence[Any]],
    *,
    db_path: Path | None = None,
) -> int:
    """Soft-delete rows in `table` (filtered by workspace) whose primary key is
    NOT in surviving_keys: set ``status='missing'`` and ``missing_since=<now>``
    instead of DELETEing them.

    This is the mirror of :func:`delete_missing_in` but UPDATEs instead of
    DELETEs. A scan that only partially discovers projects (a partial walk, a
    permissions hiccup, a transient error) must never destroy real rows; it
    marks them missing so the data survives and remains consultable.

    Only rows that are not ALREADY missing are touched -- a row already
    ``status='missing'`` keeps its original ``missing_since`` timestamp (the
    moment it first disappeared), so repeated re-scans do not keep bumping it.

    Args:
        table: Target table name. Must be ``"projects"`` -- it is the only
            table carrying the ``status`` / ``missing_since`` soft-delete
            columns. Any other table raises ValueError because marking it
            missing has no column to write.
        workspace: Workspace name (workspace FK value). Scoping is strict;
            rows in other workspaces are never touched.
        surviving_keys: Iterable of tuples representing the PK fragments to
            keep active. For ``projects`` use ``[(name,), ...]``.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        Number of rows newly marked missing.

    Raises:
        ValueError: if `table` is not whitelisted or does not carry the
            soft-delete columns.
    """
    if table not in _KNOWN_TABLES:
        raise ValueError(f"unknown table: {table!r}")
    # Only `projects` carries status/missing_since. Marking any other table
    # missing is a programming error -- fail loudly instead of writing to a
    # column that does not exist.
    if table != "projects":
        raise ValueError(
            f"mark_missing_in only supports the 'projects' table "
            f"(soft-delete columns status/missing_since); got {table!r}"
        )

    surviving = list(surviving_keys)
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            existing = con.execute(
                "SELECT name, status FROM projects WHERE workspace = ?",
                (workspace,),
            ).fetchall()
            surviving_set = {tuple(s) for s in surviving}

            now = _now_iso()
            count = 0
            for row in existing:
                key = (row["name"],)
                if key in surviving_set:
                    continue
                # Already missing -> leave missing_since intact (first-seen-gone).
                if row["status"] == "missing":
                    continue
                con.execute(
                    "UPDATE projects SET status = 'missing', missing_since = ? "
                    "WHERE workspace = ? AND name = ?",
                    (now, workspace, row["name"]),
                )
                count += 1
            con.commit()
            return count
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: bulk_upsert
# ---------------------------------------------------------------------------

def bulk_upsert(
    table: str,
    workspace: str,
    rows: Iterable[Mapping[str, Any]],
    agent: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Upsert multiple rows: projects and apps one row at a time through their
    upsert function, every other table in a single transaction.

    Returns:
        {"applied": int, "rejected": int}
    """
    rows_list = list(rows)
    applied = 0
    rejected = 0
    if table == "projects":
        # bulk_upsert is the scan path's batch writer: strip_agent_owned=True
        # keeps agent-owned columns out of it, whatever a row dict includes.
        for r in rows_list:
            res = upsert_project(
                workspace,
                r["name"],
                r,
                agent,
                topic_key=r.get("topic_key"),
                db_path=db_path,
                strip_agent_owned=True,
            )
            if res.get("status") == "applied":
                applied += 1
            else:
                rejected += 1
        return {"applied": applied, "rejected": rejected}

    if table == "apps":
        for r in rows_list:
            res = upsert_app(
                workspace,
                r["project"],
                r["name"],
                r,
                agent,
                topic_key=r.get("topic_key"),
                db_path=db_path,
                strip_agent_owned=True,
            )
            if res.get("status") == "applied":
                applied += 1
            else:
                rejected += 1
        return {"applied": applied, "rejected": rejected}

    if table == "integrations":
        evidenced = [
            r for r in rows_list
            if r.get("version") is not None or r.get("install_path") is not None
        ]
        rejected = len(rows_list) - len(evidenced)
        rows_list = evidenced
        if not rows_list:
            return {"applied": 0, "rejected": rejected}

    # Generic path: enforce permission + ON CONFLICT DO UPDATE that ONLY
    # updates the columns the caller provided.
    pk_columns = {
        "workspaces": ("name",),
        "projects": ("name",),
        "apps": ("project", "name"),
        "libraries": ("project", "name"),
        "services": ("project", "name"),
        "features": ("project", "name"),
        "project_facets": ("project", "scope", "key"),
        "tf_modules": ("project", "name"),
        "tf_live": ("project", "name"),
        "releases": ("project", "name"),
        "workloads": ("project", "name"),
        "clusters_defined": ("project", "name"),
        "clusters": ("name",),
        "integrations": ("name",),
        "gaia_installations": ("machine",),
        "machines": ("name",),
    }
    if table not in pk_columns:
        raise ValueError(f"unknown table for bulk_upsert: {table!r}")
    pk = ("workspace", *pk_columns[table])

    con = _connect(db_path)
    try:
        if not _is_authorized(con, table, agent):
            return {"applied": 0, "rejected": rejected + len(rows_list)}
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace)
            for r in rows_list:
                row_data = dict(r)
                cols = ["workspace"] + list(row_data.keys())
                vals = [workspace] + list(row_data.values())
                placeholders = ", ".join(["?"] * len(cols))
                update_cols = [c for c in row_data.keys() if c not in pk]
                pk_sql = ", ".join(pk)
                if update_cols:
                    set_clause = ", ".join(
                        f"{c} = excluded.{c}" for c in update_cols
                    )
                    sql = (
                        f"INSERT INTO {table} ({', '.join(cols)}) "
                        f"VALUES ({placeholders}) "
                        f"ON CONFLICT({pk_sql}) DO UPDATE SET {set_clause}"
                    )
                else:
                    sql = (
                        f"INSERT INTO {table} ({', '.join(cols)}) "
                        f"VALUES ({placeholders}) "
                        f"ON CONFLICT({pk_sql}) DO NOTHING"
                    )
                con.execute(sql, vals)
                applied += 1
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {"applied": applied, "rejected": rejected}
    finally:
        con.close()


# An integrations row with neither a version nor an install path names a word
# the retired install capture read in an agent's prose; nothing reads such a row.
UNEVIDENCED_INTEGRATION_SQL = "(version IS NULL AND install_path IS NULL)"


# ---------------------------------------------------------------------------
# Public API: write_harness_event
# ---------------------------------------------------------------------------
#
# The harness event pipeline (every hook firing) writes here. This is the hot
# path, so the contract is: non-blocking and silent-on-failure at the call
# site (the hook wraps this in try/except: pass), append-only INSERT, no
# permission gate (episodic audit events are not curated memory).
#
# Column mapping (harness_events):
#   type      <- event_type
#   source    <- source
#   agent     <- agent
#   result    <- result
#   severity  <- severity
#   payload   <- json.dumps(meta)   (NULL when meta is falsy)
#   workspace <- workspace          (None-safe; column is nullable, no FK)
#   ts        <- _now_iso()
#
# No _ensure_workspace_row call: harness_events.workspace is a plain nullable
# TEXT column with no FK to workspaces, so an arbitrary or NULL workspace is
# valid and must not trigger workspace-row creation.
# ---------------------------------------------------------------------------

def write_harness_event(
    *,
    event_type: str,
    source: str | None = None,
    agent: str | None = None,
    result: str | None = None,
    severity: str | None = "info",
    meta: Mapping[str, Any] | None = None,
    workspace: str | None = None,
    db_path: Path | None = None,
) -> int:
    """Append one row to ``harness_events`` and return its id.

    It is append-only and not permission-gated. Callers in the hook
    pipeline wrap it in ``try/except: pass`` -- this function itself does not
    swallow exceptions, so tests and direct callers see real failures.

    Args:
        event_type: Dotted event category -> ``type`` column (NOT NULL).
        source:     Who emitted the event (e.g. "hook").
        agent:      Agent involved, or empty/None for non-agent events.
        result:     Outcome summary string.
        severity:   info | warning | error.
        meta:       Optional structured data; serialized to JSON into the
                    ``payload`` column. Falsy meta -> NULL payload.
        workspace:  Workspace name or None (column is nullable, no FK).
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        Integer primary key of the inserted row.
    """
    con = _connect(db_path)
    try:
        row_id = _insert_harness_event(
            con, event_type, source, agent, result, severity, meta, workspace,
        )
        con.commit()
    finally:
        con.close()
    # Automatic retention (mirrors episodes): occasionally prune events older
    # than the 90-day window. Runs on its own connection AFTER the insert is
    # committed and this one is closed, behind a 1/N gate, and swallows any
    # failure so it can never mask the successful append.
    _maybe_prune_harness_events(db_path=db_path)
    return row_id


def _insert_harness_event(
    con: sqlite3.Connection,
    event_type: str,
    source: str | None,
    agent: str | None,
    result: str | None,
    severity: str | None,
    meta: Mapping[str, Any] | None,
    workspace: str | None,
) -> int:
    payload = json.dumps(meta, separators=(",", ":")) if meta else None
    cur = con.execute(
        """
        INSERT INTO harness_events
            (workspace, ts, type, source, agent, result, severity, payload)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (workspace, _now_iso(), event_type, source, agent, result, severity, payload),
    )
    return cur.lastrowid


def write_harness_event_lean(
    *,
    event_type: str,
    source: str | None = None,
    agent: str | None = None,
    result: str | None = None,
    severity: str | None = "info",
    meta: Mapping[str, Any] | None = None,
    workspace: str | None = None,
    db_path: Path | None = None,
) -> int:
    """Append one ``harness_events`` row on a bare connection, for events raised on every tool call.

    Against ``write_harness_event`` it skips the schema materialization check
    (the database must already exist, else the insert raises), the retention
    sweep, and the commit fsync: ``synchronous=NORMAL`` in WAL mode keeps the
    database consistent and can lose only the last commits to a power cut.
    A database past this code's schema window is still refused.
    """
    path = db_path or _db_path()
    assert_schema_writable(path)
    con = sqlite3.connect(str(path))
    try:
        con.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        con.execute("PRAGMA synchronous = NORMAL")
        row_id = _insert_harness_event(
            con, event_type, source, agent, result, severity, meta, workspace,
        )
        con.commit()
    finally:
        con.close()
    return row_id


# ---------------------------------------------------------------------------
# Public API: task_notifications (reports, reminders, routines)
# ---------------------------------------------------------------------------
#
# Episodic, not curated memory, so no agent_permissions gate.

def add_task_notification(
    *,
    task_name: str,
    headline: str,
    body: str | None = None,
    session_id: str | None = None,
    workspace: str | None = None,
    kind: str = "report",
    due_at: str | None = None,
    recurrence: dict | None = None,
    pointer: tuple[str, str, str | None] | None = None,
    db_path: Path | None = None,
) -> int:
    """Insert one open notification and return its id.

    A report starts ``unread=1``. A reminder or routine starts ``unread=0`` and
    open by ``closed_at``, which keeps it out of every read older code makes.

    Args:
        task_name: Task that produced a report, or the kind for a reminder.
        headline: Short one-line summary (the title).
        body: Full detail message.
        session_id: Host session a report came from.
        workspace: Workspace name, or None for a global notification.
        kind: ``report``, ``reminder`` or ``routine``.
        due_at: UTC ISO instant it comes due; None is due at once.
        recurrence: A routine's calendar|interval spec.
        pointer: ``(kind, ref, workspace)`` of the skill, memory or project it points at.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        Integer primary key of the inserted row.
    """
    if not task_name or not headline:
        raise ValueError("task_name and headline are required")
    if (kind == "routine") != (recurrence is not None):
        raise ValueError("a routine, and only a routine, carries a recurrence")
    pointer_kind, pointer_ref, pointer_workspace = pointer or (None, None, None)
    con = _connect(db_path)
    try:
        cur = con.execute(
            """
            INSERT INTO task_notifications
                (workspace, task_name, headline, body, session_id, created_at, unread,
                 kind, due_at, recurrence, pointer_kind, pointer_ref, pointer_workspace)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (workspace, task_name, headline, body, session_id, _now_iso(),
             1 if kind == "report" else 0, kind, due_at,
             json.dumps(recurrence) if recurrence is not None else None,
             pointer_kind, pointer_ref, pointer_workspace),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def _open_notification(con: sqlite3.Connection, notification_id: int):
    """Return the row when it exists and is still open, else None."""
    row = con.execute(
        "SELECT * FROM task_notifications WHERE id = ?", (notification_id,)
    ).fetchone()
    if row is None:
        return None
    is_open = int(row["unread"]) == 1 if row["kind"] == "report" else row["closed_at"] is None
    return row if is_open else None


def ack_task_notification(
    notification_id: int,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Acknowledge one notification. Idempotent on a closed row.

    A report is marked seen and a reminder closed, both for good. A routine
    stays open with ``due_at`` moved to its first occurrence after now.

    Returns ``{"status": "ok", "id": N, "action": "acked"|"advanced"|"noop"}``,
    with ``due_at`` for ``advanced``; ``{"status": "not_found"}`` when no such id.
    """
    from gaia import notifications_time as clock

    now = clock.now_utc()
    con = _connect(db_path)
    try:
        exists = con.execute(
            "SELECT 1 FROM task_notifications WHERE id = ?", (notification_id,)
        ).fetchone()
        if exists is None:
            return {"status": "not_found", "id": notification_id}
        row = _open_notification(con, notification_id)
        if row is None:
            return {"status": "ok", "id": notification_id, "action": "noop"}
        if row["kind"] == "routine":
            anchor = clock.from_iso(row["due_at"]) if row["due_at"] else None
            due_at = clock.to_iso(
                clock.next_occurrence(json.loads(row["recurrence"]), now, anchor)
            )
            con.execute(
                "UPDATE task_notifications SET due_at = ?, acked_at = ? WHERE id = ?",
                (due_at, clock.to_iso(now), notification_id),
            )
            con.commit()
            return {"status": "ok", "id": notification_id, "action": "advanced", "due_at": due_at}
        con.execute(
            "UPDATE task_notifications SET unread = 0, acked_at = ?, "
            "closed_at = CASE WHEN kind = 'report' THEN closed_at ELSE ? END WHERE id = ?",
            (clock.to_iso(now), clock.to_iso(now), notification_id),
        )
        con.commit()
        return {"status": "ok", "id": notification_id, "action": "acked"}
    finally:
        con.close()


def snooze_task_notification(
    notification_id: int,
    *,
    until: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Hide an open notification until the UTC instant ``until``.

    Returns ``{"status": "ok", "id": N, "due_at": until}``, or ``not_found``
    when no open row has that id.
    """
    con = _connect(db_path)
    try:
        if _open_notification(con, notification_id) is None:
            return {"status": "not_found", "id": notification_id}
        con.execute(
            "UPDATE task_notifications SET due_at = ? WHERE id = ?", (until, notification_id)
        )
        con.commit()
        return {"status": "ok", "id": notification_id, "due_at": until}
    finally:
        con.close()


def cancel_task_notification(
    notification_id: int,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Close an open notification without advancing it; a routine does not come back.

    Returns ``{"status": "ok", "id": N}``, or ``not_found`` when no open row has that id.
    """
    con = _connect(db_path)
    try:
        if _open_notification(con, notification_id) is None:
            return {"status": "not_found", "id": notification_id}
        con.execute(
            "UPDATE task_notifications SET unread = 0, "
            "closed_at = CASE WHEN kind = 'report' THEN closed_at ELSE ? END WHERE id = ?",
            (_now_iso(), notification_id),
        )
        con.commit()
        return {"status": "ok", "id": notification_id}
    finally:
        con.close()


def ack_all_task_notifications(
    *,
    workspace: str | None = None,
    db_path: Path | None = None,
) -> int:
    """Mark every unread report seen; return the count cleared.

    Reminders and routines are never swept: each is acknowledged by id. When
    ``workspace`` is given, that workspace's reports and the global ones are
    cleared; otherwise ALL unread reports across workspaces are cleared.
    """
    from gaia.store.reader import notification_scope

    con = _connect(db_path)
    try:
        scope_sql, scope_params = notification_scope(con, workspace)
        cur = con.execute(
            "UPDATE task_notifications SET unread = 0, acked_at = ? "
            f"WHERE kind = 'report' AND unread = 1{scope_sql}",
            (_now_iso(), *scope_params),
        )
        con.commit()
        return cur.rowcount
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: upsert_memory
# ---------------------------------------------------------------------------

VALID_MEMORY_TYPES = ("project", "user", "feedback", "atom", "decision", "negative")

VALID_MEMORY_AUDIENCES = ("orchestrator", "executor", "any")

# Gaia's own scope has no per-workspace identity, so it is a sentinel value of
# the workspace axis rather than a new column.
HOST_WORKSPACE = "_gaia_host"
HOST_SCOPED_INITIATIVES = frozenset({"gaia_system"})


class MemoryHostScopeError(ValueError):
    """Raised when a host-scoped initiative is combined with an explicit
    project anchor, or when a host-scoped row is relocated out of the
    sentinel workspace. Carries a stable ``code`` so the CLI can map it to a
    structured error, mirroring :class:`MemorySessionPayloadError`."""

    def __init__(self, message: str, *, code: str = "host_scope_no_project") -> None:
        super().__init__(message)
        self.code = code


def apply_host_scope(
    workspace: str,
    initiative: str | None,
    project_ref: str | None,
) -> str:
    """Force the host sentinel workspace for a host-scoped initiative.

    Call AFTER :func:`normalize_initiative` has already run on ``initiative``.
    A non-host-scoped initiative returns ``workspace`` untouched. A
    host-scoped initiative always resolves to :data:`HOST_WORKSPACE`,
    overriding whatever ``--workspace``/env/cwd the caller resolved -- Gaia's
    own scope is a single global surface, not per-workspace. ``project_ref``
    is refused outright for a host-scoped initiative: a host-scoped row has
    no per-project anchor by construction.
    """
    if initiative not in HOST_SCOPED_INITIATIVES:
        return workspace
    if project_ref is not None:
        raise MemoryHostScopeError(
            f"initiative {initiative!r} is host-scoped: project_ref/--project "
            f"is not accepted (host-scoped memory has no per-project anchor)"
        )
    return HOST_WORKSPACE


# Who the user is does not depend on the project a session opened in, so every
# type=user row lives under this workspace-less sentinel.
USER_WORKSPACE = "_gaia_user"


class MemoryUserScopeError(ValueError):
    """Raised when a user-scoped write or move breaks the sentinel's rule: a
    name already stored there, a non-user row moved in, or a user row moved
    out. Carries a stable ``code`` for the CLI, like
    :class:`MemoryHostScopeError`."""

    def __init__(self, message: str, *, code: str = "user_scope") -> None:
        super().__init__(message)
        self.code = code


class MemoryNameExistsError(ValueError):
    """Raised when a write names an existing curated row without replace intent."""

    code = "name_exists"


def _refuse_existing_name(con, workspace: str, name: str, *, replace: bool) -> bool:
    """Raise unless ``name`` may be written in ``workspace``; True when a row already holds it.

    Curated memory is append-only: a changed agreement is a new row that
    supersedes the old one. A deleted name is never restored, and a user-scope
    name is never overwritten; any other live name is rewritten only with
    ``replace``, the explicit intent to correct an error.
    """
    existing = con.execute(
        "SELECT deleted_at FROM memory WHERE workspace = ? AND name = ?",
        (workspace, name),
    ).fetchone()
    if existing is None:
        return False
    if workspace == USER_WORKSPACE:
        raise MemoryUserScopeError(
            f"user memory {name!r} already exists in the user scope "
            f"({USER_WORKSPACE}); it is never overwritten nor restored. Write "
            f"the change as a new row and run `gaia memory link <new> {name} "
            f"--kind=supersedes`, or pick another name.",
            code="user_name_collision",
        )
    if existing["deleted_at"] is not None:
        raise MemoryNameExistsError(
            f"memory {name!r} in workspace {workspace!r} is deleted, and a "
            f"deleted row is never restored, not even by --replace. Write the "
            f"fact under a new name."
        )
    if not replace:
        raise MemoryNameExistsError(
            f"memory {name!r} already exists in workspace {workspace!r}. A "
            f"changed agreement is a new row plus `gaia memory link <new> "
            f"{name} --kind=supersedes`; to correct an error in this row, "
            f"repeat the add with --replace."
        )
    return True


def memory_home(workspace: str, mem_type: str, initiative: str | None) -> str:
    """Workspace a memory row of this type and initiative lives in; refuses nothing.

    ``type='user'`` resolves to :data:`USER_WORKSPACE` whatever was asked for;
    it outranks host-scope because it names the person, not a Gaia component.
    A host-scoped initiative resolves to :data:`HOST_WORKSPACE`.
    """
    if mem_type == "user":
        return USER_WORKSPACE
    if initiative in HOST_SCOPED_INITIATIVES:
        return HOST_WORKSPACE
    return workspace


def resolve_memory_workspace(
    workspace: str,
    mem_type: str,
    initiative: str | None,
    project_ref: str | None,
) -> str:
    """Workspace a curated-memory write lands in: :func:`memory_home`, once
    :func:`apply_host_scope` has refused a project anchor on a host-scoped row.

    A user row keeps any project anchor it carries.
    """
    if mem_type != "user":
        apply_host_scope(workspace, initiative, project_ref)
    return memory_home(workspace, mem_type, initiative)


# ---------------------------------------------------------------------------
# Structural enforcement: curated memory is owned by the orchestrator-operator
# pair. When a subagent dispatch carries GAIA_DISPATCH_AGENT, only those two
# identities are allowed to mutate the `memory` table. Absence of the env var
# means the caller is a human shell (CLI run directly) -- always permitted.
# ---------------------------------------------------------------------------

class MemoryWriteForbidden(PermissionError):
    """Raised when a non-curator subagent attempts to mutate curated memory."""


_MEMORY_CURATOR_AGENTS = frozenset({
    "orchestrator",
    "operator",
    "gaia-orchestrator",
    "gaia-operator",
})


def _assert_dispatch_can_write_memory() -> None:
    """Block memory writes from non-curator subagent dispatches.

    Reads ``GAIA_DISPATCH_AGENT`` from the environment. The contract:

    * Unset -> human caller running the CLI directly. Allowed.
    * Set to an empty string -> treated as unset. Allowed.
    * Set to one of the curator identities -> allowed.
    * Set to anything else -> raises ``MemoryWriteForbidden``.

    Curated memory is the orchestrator-operator pair's substrate. Subagents
    (developer, platform-architect, gitops-operator, ...) record episodic
    events via the audit pipeline; they do not author the curated layer.
    """
    agent = dispatch_agent_from_env()
    if not agent:
        return
    if agent in _MEMORY_CURATOR_AGENTS:
        return
    raise MemoryWriteForbidden(
        f"Curated memory writes are forbidden from subagent dispatches "
        f"(current GAIA_DISPATCH_AGENT={agent!r}). Memory is owned by the "
        f"orchestrator-operator pair."
    )

# Curated slug taxonomy: for atom / decision / negative the `name` must start
# with that type's own prefix and be a snake_case slug. project / user /
# feedback names are free, but may not use a curated prefix.
#
# Single-source-of-truth rule: the slug prefix IS the type. (slug, type) pairs
# that disagree are always an error -- never silently reclassified.
import re as _re_for_slug
_CURATED_SLUG_TYPES = ("atom", "decision", "negative")
_LEGACY_SLUG_TYPES = ("project", "user", "feedback")

# Pre-computed per-type patterns for precise prefix enforcement.
_CURATED_TYPE_PATTERNS = {
    t: _re_for_slug.compile(rf"^{t}_[a-z0-9_]+$")
    for t in _CURATED_SLUG_TYPES
}
# Used to detect when a legacy-type call uses a curated prefix (cross-direction mismatch).
_CURATED_PREFIX_PATTERN = _re_for_slug.compile(
    r"^(atom|decision|negative)_"
)


def _validate_curated_slug(name: str, type: str) -> None:
    """Raise ValueError when the slug and type disagree, in either direction.

    Rules (single source of truth: the slug prefix IS the type):
      * type in (atom, decision, negative): name must match '^{type}_[a-z0-9_]+$'
        exactly -- not just any curated prefix, the SPECIFIC one for this type.
      * type in (project, user, feedback): name must NOT start with any curated
        prefix (atom_, decision_, negative_). If it does, caller is expressing
        an impossible pair; fail loudly instead of reclassifying silently.
    """
    if type in _CURATED_SLUG_TYPES:
        pattern = _CURATED_TYPE_PATTERNS[type]
        if not pattern.match(name):
            raise ValueError(
                f"slug {name!r} does not match type={type!r}: "
                f"expected '^{type}_[a-z0-9_]+$' (e.g. '{type}_my_topic'). "
                f"The slug prefix must match the type -- they are the same thing."
            )
    elif type in _LEGACY_SLUG_TYPES:
        if _CURATED_PREFIX_PATTERN.match(name):
            # Extract the conflicting prefix so the error is actionable.
            conflicting_prefix = name.split("_")[0]
            raise ValueError(
                f"slug {name!r} starts with '{conflicting_prefix}_' but type={type!r}: "
                f"the slug prefix and the type must agree. "
                f"Either use --type={conflicting_prefix} to match the slug prefix, "
                f"or rename the slug to start with '{type}_'."
            )


def resolve_project_ref(
    workspace: str,
    project_name: str,
    *,
    db_path: Path | None = None,
) -> str:
    """Resolve a ``projects.name`` within ``workspace`` to its stable
    ``project_identity`` anchor -- the value ``upsert_memory(project_ref=...)``
    expects (forward-only anchoring).

    Looks up the exact ``(workspace, project_name)`` row. Never guesses:
    raises ``ValueError`` with an actionable message when the project does not
    exist, when more than one row matches (the ``(workspace, name)`` primary
    key rules it out; checked defensively), or when the matching row has no
    ``project_identity`` yet -- anchoring to an absent identity would be a
    guess, not a resolution.

    Args:
        workspace: Workspace name (matches ``projects.workspace``).
        project_name: Project basename (matches ``projects.name``).
        db_path: Optional explicit DB path (used by tests).

    Returns:
        The resolved ``project_identity`` string.

    Raises:
        ValueError: project not found, ambiguous, or has no project_identity.
    """
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT project_identity FROM projects WHERE workspace = ? AND name = ?",
            (workspace, project_name),
        ).fetchall()
    finally:
        con.close()

    if not rows:
        raise ValueError(
            f"project {project_name!r} not found in workspace {workspace!r}; "
            f"cannot anchor memory to it. Check the name with "
            f"`gaia context query \"SELECT name FROM projects WHERE "
            f"workspace='{workspace}'\"`."
        )
    if len(rows) > 1:
        # Structurally unreachable today ((workspace, name) is the projects
        # PK), kept as a defensive guard against a future schema change that
        # relaxes that constraint -- "never guess" applies here too.
        raise ValueError(
            f"project {project_name!r} is ambiguous in workspace {workspace!r} "
            f"({len(rows)} matching rows); cannot anchor memory to a single "
            f"identity without guessing."
        )
    identity = rows[0]["project_identity"]
    if not identity:
        raise ValueError(
            f"project {project_name!r} in workspace {workspace!r} has no "
            f"project_identity yet (legacy row, or not yet scanned); "
            f"cannot anchor memory to it without guessing. Run `gaia scan` "
            f"first."
        )
    return identity


def project_workspaces(
    project_name: str,
    *,
    db_path: Path | None = None,
) -> list[str]:
    """Return the workspaces that contain a project named ``project_name``.

    ``gaia memory add`` uses it to tell two failure modes apart when
    ``resolve_project_ref(workspace, name)`` cannot resolve: a project that
    does not exist at ALL vs. one that exists under a DIFFERENT workspace (a
    ``--project`` / ``--workspace`` mismatch). Considers rows of any
    ``status`` -- a 'missing' project under another workspace is still a
    mismatch signal, not a "does not exist".

    Never raises: returns ``[]`` on any DB/lookup failure so the caller's
    mismatch heuristic degrades to the plain "not found" path.

    Args:
        project_name: Project basename (matches ``projects.name``).
        db_path: Optional explicit DB path (used by tests).

    Returns:
        A list of distinct workspace names, possibly empty.
    """
    try:
        con = _connect(db_path)
        try:
            rows = con.execute(
                "SELECT DISTINCT workspace FROM projects WHERE name = ?",
                (project_name,),
            ).fetchall()
        finally:
            con.close()
    except Exception:  # noqa: BLE001 -- best-effort discriminator
        return []
    return [r["workspace"] for r in rows]


def resolve_project_ref_by_cwd(
    workspace: str,
    *,
    cwd: Path | str | None = None,
    db_path: Path | None = None,
) -> str | None:
    """Resolve the *active* project anchor for ``workspace`` from ``cwd``.

    Unlike :func:`resolve_project_ref` -- which resolves an *explicit*
    ``projects.name`` and RAISES when it cannot -- this one never raises: it
    returns the ``project_identity`` of the active project, or ``None``.

    Among the workspace's active projects, find those whose recorded ``path``
    is an ancestor of, or equal to, ``cwd``. The project with the longest such
    ``path`` wins, so a nested project resolves to itself rather than to an
    ancestor. When no project path contains ``cwd`` the result is ``None``. A
    row whose ``path`` or ``project_identity`` is NULL, or whose ``status`` is
    not 'active', can never be the resolved anchor.

    Any error (unresolvable cwd, DB failure) returns ``None``.

    Args:
        workspace: Workspace name (scopes the ``projects`` lookup).
        cwd: Directory to resolve from. Defaults to ``Path.cwd()``.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        The resolved ``project_identity`` string, or ``None``.
    """
    try:
        target = Path(cwd) if cwd is not None else Path.cwd()
        target = target.resolve()
    except (OSError, RuntimeError):
        return None

    try:
        con = _connect(db_path)
        try:
            rows = con.execute(
                "SELECT path, project_identity FROM projects "
                "WHERE workspace = ? AND status = 'active' "
                "  AND path IS NOT NULL AND project_identity IS NOT NULL",
                (workspace,),
            ).fetchall()
        finally:
            con.close()
    except Exception:  # noqa: BLE001 -- fail-safe default path
        return None

    best_identity: str | None = None
    best_len = -1
    for r in rows:
        raw_path = r["path"]
        if not raw_path:
            continue
        try:
            proj_path = Path(raw_path).resolve()
        except (OSError, RuntimeError):
            continue
        # `path` CONTAINS `cwd`: proj_path is an ancestor of, or equal to, cwd.
        if target == proj_path or target.is_relative_to(proj_path):
            plen = len(str(proj_path))
            if plen > best_len:
                best_len = plen
                best_identity = r["project_identity"]

    return best_identity


# ---------------------------------------------------------------------------
# initiative -- the canonical project/initiative grouping key.
#
# `initiative` (memory.initiative) is the clean, vantage-independent key that
# unifies BOTH git projects and logical (non-repo) initiatives. It is DISTINCT
# from `project_ref` (the project's `projects.project_identity`): project_ref
# stays the anchor; initiative is the human-facing grouping key that downstream reads
# (memory injection / get-relevant) group by. Populated at write time, never
# guessed -- resolves to None rather than fabricate a key.
# ---------------------------------------------------------------------------

_INITIATIVE_NORMALIZE_RE = _re_for_slug.compile(r"[^a-z0-9]+")


def normalize_initiative(raw: str | None) -> str | None:
    """Normalize a raw project/initiative label into the canonical
    ``memory.initiative`` key: lowercase, every run of non-alphanumeric chars
    collapsed to a single ``_``, leading/trailing ``_`` stripped. Returns
    ``None`` for empty / all-separator input (never an empty-string key).

    Examples: ``"Diagram Builder"`` -> ``"diagram_builder"``; ``"gaia"`` ->
    ``"gaia"``; ``"  "`` -> ``None``.
    """
    if raw is None:
        return None
    key = _INITIATIVE_NORMALIZE_RE.sub("_", str(raw).strip().lower()).strip("_")
    return key or None


def initiative_from_project_ref(project_ref: str | None) -> str | None:
    """Derive the canonical initiative key from a ``project_ref``.

    ``project_ref`` is the project identity stored on a project-anchored memory
    row: a normalized remote (``github.com/metraton/gaia``), or for a repo
    without one its git-common-dir (``/home/user/code/gaia/.git``). The key is
    the last path segment, with a trailing ``.git`` removed, normalized -- both
    examples give ``"gaia"``. Returns ``None`` for an empty ref.
    """
    if not project_ref:
        return None
    return normalize_initiative(project_ref_name(project_ref))


def project_ref_name(project_ref: str | None) -> str:
    """The last segment of a ``project_ref``, a trailing ``.git`` removed, or "".

    A Windows git-common-dir (``C:\\code\\gaia\\.git``) names the same project
    as its forward-slash spelling, so both separators split segments.
    """
    ref = str(project_ref or "").strip().replace("\\", "/").rstrip("/")
    if ref.endswith("/.git"):
        ref = ref[:-len("/.git")]
    elif ref.endswith(".git"):
        ref = ref[:-len(".git")].rstrip("/")
    return ref.rsplit("/", 1)[-1]


def canonical_project_key(
    project_ref: str | None = None,
    initiative: str | None = None,
) -> str | None:
    """Resolve a memory row's project columns to its one canonical project key.

    Rows name a project by ``initiative`` or by a ``project_ref`` that may
    be a git-common-dir path, a bare name or a remote identity; all resolve
    to the same key (``/x/gaia/.git``, ``gaia``, ``github.com/metraton/gaia``
    -> ``"gaia"``). An explicit initiative outranks the anchor, matching the
    write path. Existing rows are resolved as stored, never rewritten, and writers
    persist this key in ``initiative``. ``None`` when neither column names a
    project.
    """
    if initiative is not None and str(initiative).strip():
        return normalize_initiative(initiative)
    return initiative_from_project_ref(project_ref)


def _user_preference_cap_refusal(
    con, name: str, surface: str | None, *, adding: bool, retires: tuple[str, str] | None = None,
) -> str | None:
    """Why the user's preference ``name`` cannot take ``surface`` or be added: the live ones (anchor, not superseded, ``until`` holding) are at a cap; the ``(workspace, name)`` in ``retires`` is the row the write supersedes, so it no longer counts."""
    from gaia.store.memory_placement import (
        conversation_cap_refusal, until_holds, user_preference_cap_refusal,
    )
    from gaia.store.reader import not_superseded

    rows = con.execute(
        "SELECT m.workspace, m.name, m.surface, m.until FROM memory m "
        "WHERE m.owner_level = 'user' AND m.kind = 'preference' AND m.class = 'anchor' "
        f"AND m.deleted_at IS NULL AND {not_superseded('m')} "
        "ORDER BY COALESCE(m.updated_at, ''), m.name"
    ).fetchall()
    live = [row for row in rows if until_holds(row["until"], con)
            and (row["workspace"], row["name"]) != retires]
    marked = [row["name"] for row in live if row["surface"] == "conversation"]
    if surface == "conversation" and name not in marked:
        refusal = conversation_cap_refusal(marked)
        if refusal:
            return refusal
    if adding and name not in {row["name"] for row in live}:
        return user_preference_cap_refusal([row["name"] for row in live[:5]], len(live))
    return None


def _supersedes_target_refusal(
    con, workspace: str, name: str, old: tuple[str, str], placement: tuple[str, str],
) -> str | None:
    """Why the row ``name`` about to be written with ``placement`` may not supersede the ``(workspace, name)`` in ``old``: it is absent, deleted, or ``_supersedes_refusal`` says so."""
    found = con.execute(
        "SELECT deleted_at FROM memory WHERE workspace = ? AND name = ?", old,
    ).fetchone()
    if found is None:
        return (f"supersedes target {old[1]!r} is not a row in workspace {old[0]!r}; "
                f"`gaia memory list --type=user` shows what exists")
    if found["deleted_at"] is not None:
        return f"supersedes target {old[1]!r} is deleted; a link never points at a deleted row"
    return _supersedes_refusal(con, workspace, name, old[0], old[1], src_placement=placement)


def upsert_memory(
    workspace: str,
    name: str,
    *,
    type: str,
    body: str,
    description: str | None = None,
    origin_session_id: str | None = None,
    project_ref: str | None = None,
    initiative: str | None = None,
    audience: str | None = None,
    class_: str | None = None,
    status: str | None = None,
    replace: bool = False,
    measured_at: str | None = None,
    method: str | None = None,
    kind: str | None = None,
    until: str | None = None,
    binary: str | None = None,
    replaces: str | None = None,
    surface: str | None = None,
    supersedes: str | None = None,
    supersedes_workspace: str | None = None,
    backing: str | None = None,
    db_path: Path | None = None,
    workspace_path: Path | None = None,
) -> dict:
    """Write a curated-memory row; an existing name needs ``replace``.

    ``kind`` defaults to the claim word of ``description``, else the type's
    default (``memory_placement.default_kind``); the owner level is derived
    from the placement flags, and the pair must be one the matrix allows.
    ``until`` is a preference's expiry, a date or ``memory:<ws>/<slug>``.
    ``binary`` and ``replaces`` belong to a tool: the executable on PATH it
    is about (verified, one live row per workspace) and the CLI the hooks
    judge it as (``memory_placement.tool_refusal``). A ``replace`` without
    ``surface`` keeps a preference's stored one.

    ``supersedes`` is the live row this one replaces: linked in the same write, off the preference cap.

    Without ``replace`` an existing name, live or deleted, raises
    :class:`MemoryNameExistsError`; a ``type='user'`` name raises
    ``user_name_collision`` either way (see :func:`_refuse_existing_name`).
    ``replace`` rewrites a live row in place, never a deleted one, and the
    ``trg_memory_history`` AFTER UPDATE trigger archives the tracked
    before/after fields into ``memory_history``; hard deletion and workspace
    cascade remain outside that recovery guarantee. The whole write, class and
    status included, is one transaction: a failing step leaves the row as it
    was.

    ``project_ref`` -- the project anchor, set only by the caller, never
    inferred: ``gaia memory add --project`` in ``bin/cli/memory.py`` resolves a
    project name to its ``projects.project_identity`` with
    :func:`resolve_project_ref` before calling here.

    Coalesce-or-omit (same discipline as ``topic_key`` in :func:`upsert_project`):
    ``project_ref=None`` (the default) never touches an existing anchor, so an
    update that does not mention the project leaves it intact. Pass an explicit
    identity string to set or overwrite it. This function cannot clear an
    anchor; :func:`reanchor_memory_project_ref` can.

    ``initiative`` -- canonical project/initiative grouping key. Same
    coalesce-or-omit discipline as ``project_ref``. When ``initiative`` is not
    passed but ``project_ref`` is, it is auto-derived via
    :func:`initiative_from_project_ref` so every project-anchored write gets a
    key for free; pass an explicit ``initiative`` (already-normalized or raw --
    it is normalized here) to set a logical-initiative key with no git anchor.

    ``audience`` -- orthogonal to type/class/status. Same coalesce-or-
    omit discipline as ``project_ref``/``initiative``: ``None`` (the default)
    never touches an existing row's audience on update, so a plain correction
    upsert cannot silently reset a row that was explicitly tagged
    'executor'/'orchestrator' back to 'any'. On INSERT of a brand-new row,
    ``None`` resolves to the schema's own default ('any') rather than NULL.
    Must be one of :data:`VALID_MEMORY_AUDIENCES` when set.

    A ``type='user'`` row lands in :data:`USER_WORKSPACE`.

    ``class_`` -- the class a brand-new row is born with. ``None`` means
    ``memory_placement.default_class`` of its owner and kind, since the card
    and kernel readers take anchors only and the worklists open threads; a
    thread chosen that way is born ``open``. ``class_`` and ``status`` given
    explicitly are applied with :func:`reclassify_memory`'s rules, so an update
    changes the class only when the caller names one. The result's ``class``
    and ``memory_status`` are what the row holds after the write.

    ``measured_at`` / ``method`` -- when and how the row's fact was measured.
    Coalesce-or-omit like ``audience``: ``None`` never clears a stamp already
    stored.
    """
    _assert_dispatch_can_write_memory()

    initiative = canonical_project_key(project_ref, initiative)

    # User-scope and host-scope: a sentinel workspace overrides whatever
    # --workspace/env/cwd resolved (see resolve_memory_workspace).
    workspace = resolve_memory_workspace(workspace, type, initiative, project_ref)

    if type not in VALID_MEMORY_TYPES:
        raise ValueError(
            f"invalid memory type {type!r}; must be one of {list(VALID_MEMORY_TYPES)}"
        )
    if audience is not None and audience not in VALID_MEMORY_AUDIENCES:
        raise ValueError(
            f"invalid memory audience {audience!r}; must be one of "
            f"{list(VALID_MEMORY_AUDIENCES)}"
        )
    if class_ is not None and class_ not in VALID_MEMORY_CLASSES:
        raise ValueError(
            f"invalid class {class_!r}; must be one of "
            f"{list(VALID_MEMORY_CLASSES)}"
        )
    if not body or not body.strip():
        raise ValueError("memory body cannot be empty")
    if not name or not name.strip():
        raise ValueError("memory name cannot be empty")
    _validate_curated_slug(name, type)

    if origin_session_id is None:
        origin_session_id = os.environ.get("GAIA_SESSION_ID") or None

    from gaia.store.memory_placement import (
        default_class, default_kind, derive_owner_level, parse_until, placement_refusal,
        surface_refusal, tool_refusal,
    )

    if until is not None:
        until = parse_until(until)
    kind = kind or default_kind(type, description, class_)

    con = _connect(db_path)
    try:
        owner_level = derive_owner_level(type, initiative, project_ref, con)
        born_class = class_ or default_class(owner_level, kind)
        born_status = "open" if class_ is None and born_class == "thread" else None
        refusal = (placement_refusal(owner_level, kind, until)
                   or tool_refusal(kind, description, binary, replaces)
                   or surface_refusal(kind, surface))
        retires = (supersedes_workspace or workspace, supersedes) if supersedes else None
        if retires and not refusal:
            refusal = _supersedes_target_refusal(con, workspace, name, retires, (owner_level, kind))
        if not refusal and owner_level == "user" and kind == "preference" and born_class == "anchor":
            refusal = _user_preference_cap_refusal(con, name, surface, adding=True, retires=retires)
        if refusal:
            raise ValueError(f"cannot write {name!r} as {kind} owned by {owner_level}: {refusal}")
        if binary:
            holder = con.execute(
                "SELECT name FROM memory WHERE workspace = ? AND binary = ? AND name != ? "
                "AND deleted_at IS NULL", (workspace, binary, name),
            ).fetchone()
            if holder:
                raise ValueError(
                    f"cannot write {name!r}: {binary!r} already has a tool row, {holder[0]}; a "
                    f"changed tool is a new row plus `gaia memory link {name} {holder[0]} "
                    f"--kind=supersedes` after retitling, or --replace on {holder[0]} to correct it"
                )
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace, workspace_path)

            exists = _refuse_existing_name(con, workspace, name, replace=replace)
            action = "updated" if exists else "inserted"

            now = _now_iso()
            con.execute(
                """
                INSERT INTO memory (workspace, name, type, description, body,
                                    project_ref, initiative, origin_session_id,
                                    updated_at, audience, created_at, class, status,
                                    measured_at, method, kind, owner_level, until,
                                    binary, replaces, surface, backing)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, 'any'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace, name) DO UPDATE SET
                    type              = excluded.type,
                    description       = excluded.description,
                    body              = excluded.body,
                    project_ref       = COALESCE(excluded.project_ref, project_ref),
                    initiative        = COALESCE(excluded.initiative, initiative),
                    origin_session_id = excluded.origin_session_id,
                    updated_at        = excluded.updated_at,
                    audience          = COALESCE(?, audience),
                    measured_at       = COALESCE(excluded.measured_at, measured_at),
                    method            = COALESCE(excluded.method, method),
                    backing           = COALESCE(excluded.backing, backing),
                    kind              = excluded.kind,
                    owner_level       = excluded.owner_level,
                    until             = excluded.until,
                    binary            = excluded.binary,
                    replaces          = excluded.replaces,
                    effect            = CASE WHEN binary IS excluded.binary THEN effect END,
                    surface           = CASE WHEN excluded.kind = 'preference'
                                             THEN COALESCE(excluded.surface, surface) END
                """,
                # `audience` is bound twice deliberately: once for the INSERT
                # branch (COALESCE(?, 'any') -- a brand-new row with no
                # explicit audience gets the schema default) and once for the
                # UPDATE branch (COALESCE(?, audience) -- referencing the raw
                # parameter, NOT `excluded.audience`, so an upsert that does
                # not mention audience preserves the row's EXISTING value
                # instead of resetting it to 'any').
                #
                # `created_at` is bound once, for the INSERT branch only, and
                # is absent from DO UPDATE SET: editing a row must never be
                # mistaken for it being born.
                (workspace, name, type, description, body,
                 project_ref, initiative, origin_session_id, now, audience,
                 now, born_class, born_status, measured_at, method, kind, owner_level, until,
                 binary, replaces, surface, backing, audience),
            )
            if retires:
                con.execute(
                    "INSERT OR IGNORE INTO memory_links (workspace, src_name, dst_name, kind, "
                    "created_at, dst_workspace) VALUES (?, ?, ?, 'supersedes', ?, ?)",
                    (workspace, name, retires[1], now, retires[0] if retires[0] != workspace else None),
                )
            result = {
                "status": "applied",
                "action": action,
                "name": name,
                "kind": kind,
                "owner_level": owner_level,
                "binary": binary,
                "replaces": replaces,
                "surface": surface,
                "supersedes": supersedes,
                "updated_at": now,
                # The workspace actually written -- may differ from the
                # caller's requested workspace when host-scope forced it.
                "workspace": workspace,
            }
            if class_ is not None or status is not None:
                result["class"], result["memory_status"] = _apply_class_status(
                    con, workspace, name, class_=class_, status=status, now=now,
                )
            else:
                held = _live_memory_row(con, workspace, name, "class, status")
                result["class"], result["memory_status"] = held["class"], held["status"]
            con.commit()
            return result
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: delete_memory / update_memory_field
# ---------------------------------------------------------------------------

_MEMORY_PATCHABLE_FIELDS = ("description", "body")


def _live_memory_row(con, workspace: str, name: str, columns: str) -> sqlite3.Row:
    """Return ``columns`` of the live row ``(workspace, name)``; ValueError when absent or deleted."""
    row = con.execute(
        f"SELECT deleted_at, {columns} FROM memory WHERE workspace = ? AND name = ?",
        (workspace, name),
    ).fetchone()
    if row is None:
        raise ValueError(f"memory '{name}' not found in workspace '{workspace}'")
    if row["deleted_at"] is not None:
        raise ValueError(
            f"memory '{name}' in workspace '{workspace}' is deleted; a deleted "
            f"row is never written to"
        )
    return row


def delete_memory(
    workspace: str,
    name: str,
    *,
    hard: bool = False,
    db_path: Path | None = None,
) -> bool:
    """Soft-delete (tombstone) a curated memory row.

    By default this is a SOFT delete: the row's ``deleted_at`` column is stamped
    with the current UTC timestamp instead of the row being physically removed.
    The row and its ``body`` survive, and no writer restores or rewrites the
    tombstoned row, :func:`upsert_memory` included. The ``trg_memory_history``
    trigger records the tombstone transition (before_deleted_at NULL -> after
    non-NULL). All read paths filter ``deleted_at IS NULL`` so a tombstoned row
    is invisible to normal queries.

    A tombstone is idempotent: calling delete_memory on an already-tombstoned
    row is a no-op (the row is not re-stamped and no new history row is written).

    ``hard=True`` performs the real physical DELETE, the only path in this
    function that destroys the row and its body. ``gaia memory delete --hard``
    reaches it behind a confirmation prompt that ``--yes`` skips.

    Returns True when a row was affected (tombstoned or hard-deleted), False
    when no live row matched (already tombstoned, or absent).
    """
    _assert_dispatch_can_write_memory()
    con = _connect(db_path)
    try:
        if hard:
            cur = con.execute(
                "DELETE FROM memory WHERE workspace = ? AND name = ?",
                (workspace, name),
            )
            con.commit()
            return cur.rowcount > 0
        # Soft delete: stamp deleted_at only on a currently-live row. The
        # `deleted_at IS NULL` guard makes a repeated tombstone a no-op (no
        # spurious history row, no timestamp churn).
        now = _now_iso()
        cur = con.execute(
            "UPDATE memory SET deleted_at = ?, updated_at = ? "
            "WHERE workspace = ? AND name = ? AND deleted_at IS NULL",
            (now, now, workspace, name),
        )
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


def update_memory_field(
    workspace: str,
    name: str,
    field: str,
    content: str,
    *,
    replace: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Append ``content`` to one text column of a live curated memory row, or with ``replace`` restate it; history keeps the prior value."""
    _assert_dispatch_can_write_memory()
    if field not in _MEMORY_PATCHABLE_FIELDS:
        raise ValueError(
            f"invalid memory field {field!r}; must be one of "
            f"{list(_MEMORY_PATCHABLE_FIELDS)}"
        )
    if content is None or content == "":
        raise ValueError("content cannot be empty")

    con = _connect(db_path)
    try:
        row = _live_memory_row(con, workspace, name, f"{field}, status")
        existing = row[field]
        new_value = content if replace or not existing else f"{existing}\n\n{content}"
        action = "restated" if replace else "appended"

        if field == "body" and not new_value.strip():
            raise ValueError("memory body cannot be empty")

        now = _now_iso()
        cur = con.execute(
            f"UPDATE memory SET {field} = ?, updated_at = ? "
            "WHERE workspace = ? AND name = ? AND deleted_at IS NULL",
            (new_value, now, workspace, name),
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"memory '{name}' in workspace '{workspace}' was deleted before "
                f"the append landed; nothing was written"
            )
        con.commit()
        return {
            "status": "applied",
            "name": name,
            "field": field,
            "action": action,
            "updated_at": now,
            "row_status": row["status"],
        }
    finally:
        con.close()


def reanchor_memory_project_ref(
    workspace: str,
    name: str,
    project_ref: str | None,
    *,
    db_path: Path | None = None,
) -> dict:
    """Overwrite a live curated memory row's ``project_ref`` with the value given.

    Unlike :func:`upsert_memory`, whose ``project_ref`` is COALESCE-preserving,
    ``project_ref=None`` here CLEARS the anchor. ``initiative`` is only filled
    from the new anchor, never replaced.

    ``trg_memory_history`` records the before/after anchor; an update that
    leaves ``project_ref`` as it was writes no history row.

    Raises:
        ValueError: the ``(workspace, name)`` row does not exist or is deleted.
    """
    _assert_dispatch_can_write_memory()

    con = _connect(db_path)
    try:
        before = _live_memory_row(con, workspace, name, "project_ref")["project_ref"]
        now = _now_iso()
        # initiative is only filled, never replaced: an existing value may be
        # an explicit logical initiative, which outranks the anchor.
        con.execute(
            "UPDATE memory SET project_ref = ?, "
            "initiative = COALESCE(initiative, ?), updated_at = ? "
            "WHERE workspace = ? AND name = ?",
            (project_ref, canonical_project_key(project_ref), now, workspace, name),
        )
        con.commit()
        return {
            "status": "applied",
            "name": name,
            "before_project_ref": before,
            "after_project_ref": project_ref,
            "updated_at": now,
        }
    finally:
        con.close()


def set_memory_audience(
    workspace: str,
    name: str,
    audience: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Set the ``audience`` column of a live curated memory row.

    ``audience`` is an enum, not free text, so it is not in
    ``_MEMORY_PATCHABLE_FIELDS``. Unlike :func:`upsert_memory`'s
    coalesce-preserving ``audience`` parameter, this always sets the value the
    caller passed.

    Args:
        workspace: Workspace name (FK -> workspaces.name).
        name:      Curated memory slug; the row must be live.
        audience:  New value. Must be one of :data:`VALID_MEMORY_AUDIENCES`.
        db_path:   Optional explicit DB path (used by tests).

    Returns:
        ``{"status": "applied", "name": name, "before_audience": ...,
           "after_audience": audience, "updated_at": ...}``.

    Raises:
        ValueError: the ``(workspace, name)`` row does not exist, or
                    ``audience`` is not a valid enum value.
        MemoryWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    if audience not in VALID_MEMORY_AUDIENCES:
        raise ValueError(
            f"invalid memory audience {audience!r}; must be one of "
            f"{list(VALID_MEMORY_AUDIENCES)}"
        )

    con = _connect(db_path)
    try:
        before = _live_memory_row(con, workspace, name, "audience")["audience"]
        now = _now_iso()
        con.execute(
            "UPDATE memory SET audience = ?, updated_at = ? "
            "WHERE workspace = ? AND name = ?",
            (audience, now, workspace, name),
        )
        con.commit()
        return {
            "status": "applied",
            "name": name,
            "before_audience": before,
            "after_audience": audience,
            "updated_at": now,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: memory_links
# ---------------------------------------------------------------------------
#
# Duplicate-edge policy:
#   The writer accepts ``if_exists`` with default ``"skip"``. Re-creating the
#   same edge is idempotent -- no error, returns ``{"status":"applied",
#   "action":"noop"}``. Callers that want strict semantics pass
#   ``if_exists="error"`` to receive a ValueError on duplicates.
#
# Rationale: the idempotent default makes `gaia memory link` safely re-runnable;
# the strict mode lets a caller detect an edge that fired twice.
#
# Existence enforcement: src_name MUST already exist live in the ``memory`` table
# for the workspace and dst_name for its own workspace (``dst_workspace``, the
# same one unless the edge crosses owners). Links to non-existent slugs would
# leave dangling edges that the injector cannot resolve -- the writer raises
# ValueError instead of accepting them. ON DELETE CASCADE on workspace removes
# a workspace's links with it.
# ---------------------------------------------------------------------------

VALID_MEMORY_LINK_KINDS = ("relates_to", "supersedes", "derived_from", "graduated_to")


def _supersedes_refusal(
    con: sqlite3.Connection, workspace: str, src_name: str, dst_home: str, dst_name: str,
    *, src_placement: tuple[str, str] | None = None,
) -> str | None:
    """Why ``src`` may not supersede ``dst`` (itself, a row of another owner or kind, or one that already supersedes ``src``), or ``None``; ``src_placement`` is the ``(owner_level, kind)`` of a ``src`` not stored yet."""
    pair = f"{src_name!r} -> {dst_name!r}"
    src, dst = (workspace, src_name), (dst_home, dst_name)
    if src == dst:
        return f"cannot link {pair}: a row cannot supersede itself"
    placements = {
        (row["workspace"], row["name"]): (row["owner_level"], row["kind"])
        for row in con.execute(
            "SELECT workspace, name, owner_level, kind FROM memory "
            "WHERE (workspace = ? AND name = ?) OR (workspace = ? AND name = ?)",
            (*src, *dst),
        )
    }
    if src_placement is not None:
        placements[src] = src_placement
    if src in placements and dst in placements and placements[src] != placements[dst]:
        (src_owner, src_kind), (dst_owner, dst_kind) = placements[src], placements[dst]
        return (
            f"cannot link {pair}: a row supersedes only a row of its own owner and kind "
            f"({src_owner or 'unplaced'} {src_kind} -> {dst_owner or 'unplaced'} {dst_kind}); "
            f"a more specific owner overrides at read time, a kind change is graduated_to or derived_from"
        )
    seen, frontier = {dst}, [dst]
    while frontier:
        ws, name = frontier.pop()
        for row in con.execute(
            "SELECT COALESCE(dst_workspace, workspace) AS dst_home, dst_name "
            "FROM memory_links WHERE kind = 'supersedes' AND workspace = ? AND src_name = ?",
            (ws, name),
        ):
            nxt = (row["dst_home"], row["dst_name"])
            if nxt == src:
                return (
                    f"cannot link {pair}: {dst_name!r} already supersedes "
                    f"{src_name!r}, directly or through a chain, and this would close a loop"
                )
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    return None


def check_supersedes_link(
    workspace: str,
    src_name: str,
    dst_name: str,
    *,
    dst_workspace: str | None = None,
    db_path: Path | None = None,
) -> None:
    """Raise ``ValueError`` naming the pair when ``src`` superseding ``dst`` would loop; writes nothing."""
    con = _connect(db_path)
    try:
        reason = _supersedes_refusal(con, workspace, src_name, dst_workspace or workspace, dst_name)
    finally:
        con.close()
    if reason:
        raise ValueError(reason)


def insert_memory_link(
    workspace: str,
    src_name: str,
    dst_name: str,
    kind: str,
    *,
    dst_workspace: str | None = None,
    if_exists: str = "skip",
    db_path: Path | None = None,
) -> dict:
    """Insert a row into ``memory_links``. Idempotent by default.

    ``src_name`` must already exist in ``workspace`` and ``dst_name`` in
    ``dst_workspace`` -- otherwise the writer refuses to create a dangling
    edge.

    Args:
        workspace:  Workspace of the src row (FK -> workspaces.name).
        src_name:   Source memory slug (must exist in memory). For
                    ``supersedes`` this is the NEW row.
        dst_name:   Destination memory slug (must exist in memory). For
                    ``supersedes`` this is the OLD row it replaces.
        kind:       One of VALID_MEMORY_LINK_KINDS. The schema enforces this
                    via CHECK; the writer validates first for clearer errors.
        dst_workspace: Workspace of the dst row when it differs from
                    ``workspace`` (a link across owners); None means the same.
        if_exists:  ``"skip"`` (default) -> idempotent re-insert returns
                    ``action="noop"``. ``"error"`` -> raise ValueError when
                    the (workspace, src, dst, kind) row already exists.
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied", "action": "inserted"|"noop",
         "workspace": ..., "src_name": ..., "dst_name": ..., "kind": ...,
         "dst_workspace": ..., "created_at": ...,
         "src_born": ..., "dst_born": ...}
        ``dst_workspace`` is always the dst row's workspace; ``*_born`` is
        each row's ``created_at``, or its ``updated_at`` when ``created_at`` is NULL.

    Raises:
        ValueError: invalid kind, missing src/dst, the same edge already
            pointing at another dst workspace, or if_exists="error" on dup.
        MemoryWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    if kind not in VALID_MEMORY_LINK_KINDS:
        raise ValueError(
            f"invalid link kind {kind!r}; must be one of "
            f"{list(VALID_MEMORY_LINK_KINDS)}"
        )
    if if_exists not in ("skip", "error"):
        raise ValueError(
            f"invalid if_exists {if_exists!r}; must be 'skip' or 'error'"
        )
    if not src_name or not src_name.strip():
        raise ValueError("src_name cannot be empty")
    if not dst_name or not dst_name.strip():
        raise ValueError("dst_name cannot be empty")
    dst_home = dst_workspace or workspace
    stored_dst_workspace = dst_home if dst_home != workspace else None

    con = _connect(db_path)
    try:
        # Validate endpoints exist. Without these checks we silently create
        # edges to slugs that do not (yet) exist -- the injector and graph
        # walkers cannot recover from that.
        born = {}
        for end, end_workspace, end_name in (
            ("src", workspace, src_name), ("dst", dst_home, dst_name),
        ):
            row = con.execute(
                "SELECT COALESCE(created_at, updated_at) AS born, deleted_at "
                "FROM memory WHERE workspace = ? AND name = ?",
                (end_workspace, end_name),
            ).fetchone()
            if row is None:
                raise ValueError(
                    f"{end} memory {end_name!r} not found in workspace "
                    f"{end_workspace!r}"
                )
            if row["deleted_at"] is not None:
                raise ValueError(
                    f"{end} memory {end_name!r} in workspace {end_workspace!r} "
                    f"is deleted; a link never points at a deleted row"
                )
            born[end] = row["born"]

        result = {
            "status": "applied",
            "workspace": workspace,
            "src_name": src_name,
            "dst_name": dst_name,
            "kind": kind,
            "dst_workspace": dst_home,
            "src_born": born["src"],
            "dst_born": born["dst"],
        }
        if kind == "supersedes":
            reason = _supersedes_refusal(con, workspace, src_name, dst_home, dst_name)
            if reason:
                raise ValueError(reason)
        existing = con.execute(
            "SELECT created_at, COALESCE(dst_workspace, workspace) AS dst_home "
            "FROM memory_links "
            "WHERE workspace = ? AND src_name = ? AND dst_name = ? AND kind = ?",
            (workspace, src_name, dst_name, kind),
        ).fetchone()
        if existing is not None:
            if existing["dst_home"] != dst_home:
                raise ValueError(
                    f"memory_link ({workspace}, {src_name}, {dst_name}, {kind}) "
                    f"already points at {dst_name!r} in workspace "
                    f"{existing['dst_home']!r}; delete it before linking the "
                    f"row in {dst_home!r}"
                )
            if if_exists == "error":
                raise ValueError(
                    f"memory_link already exists: ({workspace}, {src_name}, "
                    f"{dst_name}, {kind}) -- created_at={existing['created_at']}"
                )
            return {**result, "action": "noop", "created_at": existing["created_at"]}

        now = _now_iso()
        con.execute(
            "INSERT INTO memory_links (workspace, src_name, dst_name, kind, "
            "                          created_at, dst_workspace) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (workspace, src_name, dst_name, kind, now, stored_dst_workspace),
        )
        con.commit()
        return {**result, "action": "inserted", "created_at": now}
    finally:
        con.close()


def delete_memory_link(
    workspace: str,
    src_name: str,
    dst_name: str,
    kind: str,
    *,
    if_missing: str = "skip",
    db_path: Path | None = None,
) -> dict:
    """Delete a row from ``memory_links``. Idempotent by default.

    Args:
        workspace, src_name, dst_name, kind: Full PK of the link.
        if_missing: ``"skip"`` (default) -> deleting a non-existent edge
                    returns ``action="noop"``. ``"error"`` -> raise ValueError.
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied", "action": "deleted"|"noop",
         "workspace": ..., "src_name": ..., "dst_name": ..., "kind": ...}

    Raises:
        ValueError: invalid kind, invalid if_missing, or if_missing="error"
                    when the row does not exist.
        MemoryWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    if kind not in VALID_MEMORY_LINK_KINDS:
        raise ValueError(
            f"invalid link kind {kind!r}; must be one of "
            f"{list(VALID_MEMORY_LINK_KINDS)}"
        )
    if if_missing not in ("skip", "error"):
        raise ValueError(
            f"invalid if_missing {if_missing!r}; must be 'skip' or 'error'"
        )

    con = _connect(db_path)
    try:
        cur = con.execute(
            "DELETE FROM memory_links "
            "WHERE workspace = ? AND src_name = ? AND dst_name = ? AND kind = ?",
            (workspace, src_name, dst_name, kind),
        )
        con.commit()
        if cur.rowcount == 0:
            if if_missing == "error":
                raise ValueError(
                    f"memory_link not found: ({workspace}, {src_name}, "
                    f"{dst_name}, {kind})"
                )
            return {
                "status": "applied",
                "action": "noop",
                "workspace": workspace,
                "src_name": src_name,
                "dst_name": dst_name,
                "kind": kind,
            }
        return {
            "status": "applied",
            "action": "deleted",
            "workspace": workspace,
            "src_name": src_name,
            "dst_name": dst_name,
            "kind": kind,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: reclassify_memory
# ---------------------------------------------------------------------------
#
# The writer validates the class/status enums; the schema CHECKs class but
# carries no CHECK on status.
#
# status is meaningful only for class=thread, so moving a row off thread
# without naming a status NULLs it: a stale 'open' left on an anchor row would
# corrupt the lifecycle view.
#
# status=None means "don't touch the column" and status="" means "clear it to
# NULL"; the CLI translates the literal --status=null to "" (bin/cli/memory.py).
# ---------------------------------------------------------------------------

VALID_MEMORY_CLASSES = ("anchor", "thread", "log")
VALID_MEMORY_STATUSES = ("open", "carry_forward", "graduated", "closed")


def reclassify_memory(
    workspace: str,
    name: str,
    *,
    class_: str | None = None,
    status: str | None = None,
    note: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Update the ``class`` and/or ``status`` columns on a curated memory row.

    Args:
        workspace: Workspace name (FK -> workspaces.name).
        name:      Curated memory slug; the row must already exist.
        class_:    New value for the ``class`` column. ``None`` means
                   "do not touch". Must be one of VALID_MEMORY_CLASSES
                   when set. The trailing underscore avoids the Python
                   reserved word.
        status:    New value for the ``status`` column. ``None`` means
                   "do not touch". Empty string ``""`` is the explicit-
                   clear sentinel: it nulls the column. Otherwise must be
                   one of VALID_MEMORY_STATUSES.
        note:      Text appended to the body in the same transaction.
        db_path:   Optional explicit DB path (used by tests).

    Behaviour:
        * If neither ``class_`` nor ``status`` is supplied (both None) the
          writer raises ``ValueError`` -- there is nothing to do.
        * ``status`` may only resolve to a non-NULL value when the resulting
          class is ``"thread"``. If the caller asks for ``status="open"``
          on a row that is (or will be) class=anchor/log, ValueError fires
          with a message explaining the constraint.
        * When the caller changes class FROM 'thread' TO 'anchor' or 'log'
          and does NOT pass a status flag, status is auto-NULLed.

    Returns:
        ``{"status": "applied", "action": "reclassified", "workspace": ...,
           "name": name, "class": ..., "memory_status": ...,
           "note_appended": bool, "updated_at": ...}``.

    Raises:
        ValueError: missing row, invalid enum, missing both flags, or
                    status-without-thread.
        MemoryWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    if class_ is None and status is None:
        raise ValueError(
            "reclassify_memory requires at least one of class_ or status"
        )

    con = _connect(db_path)
    try:
        now = _now_iso()
        new_class, new_status = _apply_class_status(
            con, workspace, name, class_=class_, status=status, now=now,
        )
        if note and note.strip():
            con.execute(
                "UPDATE memory SET body = CASE WHEN body IS NULL OR body = '' THEN ? "
                "ELSE body || char(10) || char(10) || ? END "
                "WHERE workspace = ? AND name = ?",
                (note, note, workspace, name),
            )
        con.commit()
        return {
            "status": "applied",
            "action": "reclassified",
            "workspace": workspace,
            "name": name,
            "class": new_class,
            "memory_status": new_status,  # avoid colliding with envelope 'status'
            "note_appended": bool(note and note.strip()),
            "updated_at": now,
        }
    finally:
        con.close()


def set_memory_surface(workspace: str, name: str, surface: str, *, db_path: Path | None = None) -> dict:
    """Mark the live preference ``name`` with ``surface`` (``""`` clears it), leaving ``updated_at``: the rule itself did not change."""
    from gaia.store.memory_placement import surface_refusal

    _assert_dispatch_can_write_memory()
    con = _connect(db_path)
    try:
        row = _live_memory_row(con, workspace, name, "kind, owner_level")
        refusal = surface_refusal(row["kind"], surface or None)
        if not refusal and row["owner_level"] == "user":
            refusal = _user_preference_cap_refusal(con, name, surface or None, adding=False)
        if refusal:
            raise ValueError(f"cannot mark {name!r}: {refusal}")
        con.execute("UPDATE memory SET surface = ? WHERE workspace = ? AND name = ?",
                    (surface or None, workspace, name))
        con.commit()
        return {"status": "applied", "action": "surface_set", "workspace": workspace,
                "name": name, "surface": surface or None}
    finally:
        con.close()


def _apply_class_status(
    con, workspace: str, name: str, *, class_: str | None, status: str | None, now: str,
) -> tuple[str, str | None]:
    """Apply :func:`reclassify_memory`'s rules to a live row on ``con``, uncommitted; return (class, status)."""
    status_explicit_clear = (status == "")
    status_touches_column = (status is not None)

    if class_ is not None and class_ not in VALID_MEMORY_CLASSES:
        raise ValueError(
            f"invalid class {class_!r}; must be one of "
            f"{list(VALID_MEMORY_CLASSES)}"
        )

    if (status_touches_column
            and not status_explicit_clear
            and status not in VALID_MEMORY_STATUSES):
        raise ValueError(
            f"invalid status {status!r}; must be one of "
            f"{list(VALID_MEMORY_STATUSES)} (or empty string to clear)"
        )

    row = _live_memory_row(con, workspace, name, "class, status")
    current_class = row["class"]
    current_status = row["status"]

    new_class = class_ if class_ is not None else current_class

    if status_touches_column:
        new_status = None if status_explicit_clear else status
    elif (current_class == "thread"
          and class_ is not None
          and class_ != "thread"):
        new_status = None
    else:
        new_status = current_status

    if new_status is not None and new_class != "thread":
        raise ValueError(
            "status only applies to class=thread "
            f"(resulting class={new_class!r}, status={new_status!r})"
        )

    con.execute(
        "UPDATE memory SET class = ?, status = ?, updated_at = ? "
        "WHERE workspace = ? AND name = ?",
        (new_class, new_status, now, workspace, name),
    )
    return new_class, new_status


class MemoryMoveError(ValueError):
    """A ``move_memory`` refusal; ``code`` is the stable key the CLI reports per row."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def move_memory(
    from_workspace: str,
    name: str,
    *,
    to_workspace: str,
    mem_type: str | None = None,
    initiative: str | None = None,
    project_ref: str | None = None,
    kind: str | None = None,
    expected_owner: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Re-home the live row onto the owner its target derives to, keeping slug, body, links and history; MemoryMoveError(code) on refusal (skills/memory/reference.md)."""
    _assert_dispatch_can_write_memory()
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        try:
            result = _move_memory_on(
                con, from_workspace, name, to_workspace=to_workspace, mem_type=mem_type,
                initiative=initiative, project_ref=project_ref, kind=kind,
                expected_owner=expected_owner,
            )
        except Exception:
            con.rollback()
            raise
        con.commit()
        return result
    finally:
        con.close()


def _move_memory_on(
    con, from_workspace: str, name: str, *, to_workspace: str, mem_type, initiative,
    project_ref, kind, expected_owner,
) -> dict:
    from gaia.store.memory_placement import derive_owner_level, placement_refusal, tool_refusal

    row = con.execute(
        "SELECT type, kind, owner_level, initiative, project_ref, until, binary, replaces, "
        "description, deleted_at FROM memory WHERE workspace = ? AND name = ?",
        (from_workspace, name),
    ).fetchone()
    if row is None or row["deleted_at"] is not None:
        raise MemoryMoveError(
            f"memory '{name}' is not a live row of workspace '{from_workspace}'",
            code="not_found",
        )
    if mem_type is None:
        if row["type"] == "user":
            raise MemoryMoveError(
                f"'{name}' is a type=user row: leaving the user it needs a new --type "
                f"(project, feedback, atom, decision or negative) its slug agrees with",
                code="type_required",
            )
        mem_type = row["type"]
    if mem_type not in VALID_MEMORY_TYPES:
        raise MemoryMoveError(
            f"invalid type {mem_type!r}; must be one of {list(VALID_MEMORY_TYPES)}",
            code="type_invalid",
        )
    try:
        _validate_curated_slug(name, mem_type)
    except ValueError as exc:
        raise MemoryMoveError(
            f"{exc} A slug never changes on a move: write a new row and supersede this one.",
            code="slug_type_mismatch",
        ) from None
    if mem_type == "user":
        initiative, project_ref = None, None
    try:
        target_workspace = resolve_memory_workspace(to_workspace, mem_type, initiative, project_ref)
    except MemoryHostScopeError as exc:
        raise MemoryMoveError(str(exc), code=exc.code) from None
    owner = derive_owner_level(mem_type, initiative, project_ref, con)
    if expected_owner == "group" and owner == "project" and not project_ref:
        # group:<ws>/<key> names the group even when a project shares its key.
        owner = "group"
    if expected_owner is not None and owner != expected_owner:
        hint = _OWNER_DERIVATION_HINT.get(owner)
        raise MemoryMoveError(
            f"the target derives to owner {owner!r}, not {expected_owner!r}"
            + (f": {hint}" if hint else ""),
            code="owner_mismatch",
        )
    new_kind = kind or row["kind"]
    refusal = placement_refusal(owner, new_kind, row["until"])
    if refusal is None and new_kind != row["kind"]:
        refusal = tool_refusal(new_kind, row["description"], row["binary"], row["replaces"])
    if refusal:
        raise MemoryMoveError(
            f"'{name}' cannot be held as {new_kind!r} by owner {owner!r}: {refusal}",
            code="kind_refused",
        )

    before = (from_workspace, row["type"], row["initiative"], row["project_ref"], row["owner_level"])
    after = (target_workspace, mem_type, initiative, project_ref, owner)
    summary = {
        "name": name, "from_workspace": from_workspace, "to_workspace": target_workspace,
        "owner_from": row["owner_level"], "owner_to": owner,
        "kind_from": row["kind"], "kind_to": new_kind,
    }
    if before == after:
        if new_kind != row["kind"]:
            raise MemoryMoveError(
                f"'{name}' already sits on owner {owner!r}; a kind change alone is a new row "
                f"linked graduated_to or derived_from, not a move",
                code="kind_change_alone",
            )
        return {"status": "applied", "action": "noop", **summary}
    if target_workspace != from_workspace and con.execute(
        "SELECT 1 FROM memory WHERE workspace = ? AND name = ?", (target_workspace, name),
    ).fetchone():
        raise MemoryMoveError(
            f"workspace '{target_workspace}' already holds a row named '{name}' (live or "
            f"deleted); a move never merges two rows. Supersede one of them first.",
            code="name_collision",
        )

    if target_workspace != from_workspace:
        _ensure_workspace_row(con, target_workspace)
        _rekey_memory_neighbours(con, from_workspace, target_workspace, name)
    con.execute(
        "UPDATE memory SET workspace = ?, type = ?, initiative = ?, project_ref = ?, "
        "owner_level = ?, kind = ? WHERE workspace = ? AND name = ?",
        (target_workspace, mem_type, initiative, project_ref, owner, new_kind,
         from_workspace, name),
    )
    return {"status": "applied", "action": "moved", **summary}


_OWNER_DERIVATION_HINT = {
    "project": "the initiative names a registered project, so the row belongs to it "
               "(project:<ws>/<name>)",
    "group": "the initiative names no registered project (group:<ws>/<key>)",
}


def _rekey_memory_neighbours(con, from_workspace: str, to_workspace: str, name: str) -> None:
    """Point ``name``'s history rows and both link ends at ``to_workspace``; a NULL ``dst_workspace`` keeps meaning "the src's"."""
    con.execute(
        "UPDATE memory_history SET workspace = ? WHERE workspace = ? AND name = ?",
        (to_workspace, from_workspace, name),
    )
    con.execute(
        "UPDATE memory_links SET workspace = ?, dst_workspace = COALESCE(dst_workspace, ?) "
        "WHERE workspace = ? AND src_name = ?",
        (to_workspace, from_workspace, from_workspace, name),
    )
    con.execute(
        "UPDATE memory_links SET dst_workspace = ? WHERE dst_name = ? "
        "AND COALESCE(dst_workspace, workspace) = ?",
        (to_workspace, name, from_workspace),
    )
    con.execute(
        "UPDATE memory_links SET dst_workspace = NULL "
        "WHERE dst_workspace = workspace AND (src_name = ? OR dst_name = ?)",
        (name, name),
    )


# ---------------------------------------------------------------------------
# Public API: close_session_memory (transactional session-close checkpoint)
# ---------------------------------------------------------------------------
#
# WHY a dedicated writer instead of composing upsert_memory + reclassify_memory
# + insert_memory_link at the call site: each of those opens its OWN connection
# and commits its OWN transaction, so an N+1-call sequence has N+1 independent
# commit points -- a failure on the 3rd call leaves the first two already
# durable. A session checkpoint is a SINGLE semantic unit (one record anchor,
# N carry-forward threads, their derived_from links and any supersedes links);
# it must be all-or-nothing, under ONE BEGIN/COMMIT.
#
# Ordering: the anchor first, then each thread followed by its derived_from
# edge, then the supersedes edges once every new row exists. An edge needs both
# endpoints to exist when it is written.
#
# Validation split:
#   * SHAPE of the payload (container structure + required name/body keys) is
#     validated UPFRONT, before any connection is opened -- a malformed payload
#     never reaches the DB. It raises MemorySessionPayloadError(code="bad_shape").
#   * SEMANTIC validation of each row (type in VALID_MEMORY_TYPES, slug<->type
#     via _validate_curated_slug, non-empty body) runs INSIDE the transaction,
#     immediately before each INSERT. A failure there raises ValueError and the
#     surrounding except rolls the whole checkpoint back to zero rows -- this is
#     the guarantee the dedicated function exists to provide.
# ---------------------------------------------------------------------------

class MemorySessionPayloadError(ValueError):
    """Raised when a session-checkpoint payload is malformed.

    Carries a stable ``code`` (default ``"bad_shape"``) so the CLI can map it
    to a structured error the orchestrator branches on, exactly like the
    ``missing_scope`` / ``project_unresolved`` codes ``_cmd_add`` emits.
    """

    def __init__(self, message: str, *, code: str = "bad_shape") -> None:
        super().__init__(message)
        self.code = code


# Markers that betray an unfiled pending sitting inside the RECORD body -- used
# only for the non-blocking warning heuristic (never a reject). Matched
# case-insensitively, per line for the checkbox form.
_PENDING_MARKER_RE = _re_for_slug.compile(
    r"(?im)(^\s*-\s*\[ \]|\btodo\b|\bpendiente|\bpending\b|pr[oó]ximo\s+paso|next\s+step)"
)


def _require_payload_keys(obj: Mapping, keys: tuple, where: str) -> None:
    """Raise bad_shape when any of ``keys`` is missing/empty on ``obj``."""
    for k in keys:
        v = obj.get(k)
        if v is None or (isinstance(v, str) and not v.strip()):
            raise MemorySessionPayloadError(
                f"{where} must carry a non-empty {k!r}"
            )


def _insert_checkpoint_row(
    con,
    workspace: str,
    *,
    name: str,
    mem_type: str,
    description: str | None,
    body: str,
    class_: str,
    status: str | None,
    project_ref: str | None,
    initiative: str | None = None,
    origin_session_id: str | None,
    now: str,
    kind: str | None = None,
) -> dict:
    """Insert one new memory row on the CALLER's connection (no BEGIN/COMMIT here).

    Semantic validation runs first, INSIDE the caller's open transaction, so a
    bad row aborts the whole checkpoint via the caller's rollback. Combines the
    body/type/slug rules of ``upsert_memory`` with the class/status write of
    ``reclassify_memory`` in one INSERT. A checkpoint never rewrites nor
    restores a row: an existing name, live or deleted, is refused by
    :func:`_refuse_existing_name`.

    ``initiative`` -- an explicit value (already normalized by the caller)
    wins; ``None`` derives from ``project_ref`` via
    :func:`initiative_from_project_ref`. :func:`resolve_memory_workspace` is
    applied here too, on top of whatever ``workspace`` the caller resolved:
    this is the INSERT site, so host-scope must hold here whatever the caller
    did.
    """
    if not body or not body.strip():
        raise ValueError(f"memory body cannot be empty (slug {name!r})")
    if mem_type not in VALID_MEMORY_TYPES:
        raise ValueError(
            f"invalid memory type {mem_type!r} for slug {name!r}; must be one "
            f"of {list(VALID_MEMORY_TYPES)}"
        )
    _validate_curated_slug(name, mem_type)

    if initiative is None:
        initiative = initiative_from_project_ref(project_ref)
    workspace = resolve_memory_workspace(workspace, mem_type, initiative, project_ref)

    from gaia.store.memory_placement import default_kind, derive_owner_level, placement_refusal

    kind = kind or default_kind(mem_type, description, class_)
    owner_level = derive_owner_level(mem_type, initiative, project_ref, con)
    refusal = placement_refusal(owner_level, kind)
    if refusal:
        raise ValueError(f"cannot write {name!r} as {kind} owned by {owner_level}: {refusal}")
    _refuse_existing_name(con, workspace, name, replace=False)
    con.execute(
        """
        INSERT INTO memory (workspace, name, type, description, body,
                            project_ref, initiative, origin_session_id,
                            updated_at, class, status, created_at, kind, owner_level)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (workspace, name, mem_type, description, body,
         project_ref, initiative, origin_session_id, now, class_, status, now, kind, owner_level),
    )
    return {
        "name": name,
        "action": "inserted",
        "kind": kind,
        "owner_level": owner_level,
        "class": class_,
        "memory_status": status,
        # The workspace actually written -- may differ from the caller's
        # requested workspace when host-scope forced it.
        "workspace": workspace,
    }


def _insert_checkpoint_link(
    con, workspace: str, src_name: str, dst_name: str, kind: str, now: str
) -> str:
    """Insert one memory_links edge on the CALLER's connection. Idempotent.

    The caller guarantees both endpoints exist -- it inserts the anchor and
    every thread before any link, and checks a ``supersedes`` target -- so this
    skips the endpoint-existence probes ``insert_memory_link`` does and only
    guards against a duplicate edge. Returns ``"inserted"`` or ``"noop"``.
    """
    existing = con.execute(
        "SELECT 1 FROM memory_links "
        "WHERE workspace = ? AND src_name = ? AND dst_name = ? AND kind = ?",
        (workspace, src_name, dst_name, kind),
    ).fetchone()
    if existing is not None:
        return "noop"
    con.execute(
        "INSERT INTO memory_links (workspace, src_name, dst_name, kind, "
        "                          created_at) VALUES (?, ?, ?, ?, ?)",
        (workspace, src_name, dst_name, kind, now),
    )
    return "inserted"


def _checkpoint_warnings(record_body: str, pendientes: list) -> list:
    """Heuristic (non-blocking): warn when the record body reads like it hides
    a pending but no carry-forward threads were provided."""
    warnings: list[str] = []
    if not pendientes and _PENDING_MARKER_RE.search(record_body or ""):
        warnings.append(
            "record body contains pending markers (TODO / pendiente / next "
            "step / '- [ ]') but no carry-forward threads were provided. A "
            "pending buried in the record body is NEVER re-injected at "
            "SessionStart (only class=thread status=carry_forward rows "
            "resurface); split it into a 'pendientes' entry so it survives."
        )
    return warnings


def close_session_memory(
    workspace: str,
    payload: Mapping[str, Any],
    *,
    project_ref: str | None = None,
    initiative: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Persist a whole session-close reflection atomically.

    ``payload`` shape::

        {
          "resumen":   {"name", "type", "description", "body", "supersedes"?},
          "pendientes": [{"name", "description", "body", "supersedes"?}, ...]
        }

    Semantics, all in ONE transaction (rollback to zero rows on any failure):
      1. ``resumen`` -> a new ``class=anchor`` record row.
      2. each ``pendientes[i]`` -> a new ``class=thread
         status=carry_forward`` row (type inherited from ``resumen`` -- the
         payload carries no per-pending type, matching the session-reflection
         convention where record and threads share ``--type``).
      3. a ``derived_from`` edge from each thread back to the anchor.
      4. for a row carrying ``supersedes``, a ``supersedes`` edge from it to
         that live row of the same workspace.

    Every name must be new: an existing one, live or deleted, rolls the whole
    checkpoint back (:func:`_refuse_existing_name`), so a re-run of the same
    payload is refused. Changed knowledge travels as a new row whose
    ``supersedes`` names the row it replaces.

    ``initiative`` -- one logical initiative for the WHOLE checkpoint (the
    payload carries no per-row initiative, matching the shared ``--type``
    convention above). Normalized here, then :func:`resolve_memory_workspace`
    is applied ONCE up front so ``_ensure_workspace_row`` provisions the
    workspace the rows will actually land under; ``_insert_checkpoint_row``
    re-applies it per row.

    Returns::

        {"status": "applied", "anchor": {...}, "threads": [...],
         "links": [...], "warnings": [...], "updated_at": ..., "workspace": ...}

    Raises:
        MemorySessionPayloadError: malformed payload (``code="bad_shape"``);
            raised before any connection is opened.
        MemoryHostScopeError: a host-scoped initiative was combined with
            ``project_ref`` (``code="host_scope_no_project"``).
        MemoryNameExistsError / MemoryUserScopeError: a name already exists
            (``name_exists`` / ``user_name_collision``) -- rolled back.
        ValueError: a row failed semantic validation (invalid type, slug<->type
            mismatch, empty body, ``supersedes`` naming no live row) -- the
            whole checkpoint is rolled back.
        MemoryWriteForbidden: GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    # -- SHAPE validation (bad_shape), upfront, before touching the DB --------
    if not isinstance(payload, Mapping):
        raise MemorySessionPayloadError("payload must be a JSON object")
    resumen = payload.get("resumen")
    if not isinstance(resumen, Mapping):
        raise MemorySessionPayloadError("payload.resumen must be an object")
    _require_payload_keys(resumen, ("name", "type", "body"), "payload.resumen")

    pendientes = payload.get("pendientes")
    if pendientes is None:
        pendientes = []
    if not isinstance(pendientes, list):
        raise MemorySessionPayloadError("payload.pendientes must be a list")
    for i, p in enumerate(pendientes):
        if not isinstance(p, Mapping):
            raise MemorySessionPayloadError(
                f"payload.pendientes[{i}] must be an object with name+body"
            )
        _require_payload_keys(p, ("name", "body"), f"payload.pendientes[{i}]")
    located = [("payload.resumen", resumen)] + [
        (f"payload.pendientes[{i}]", p) for i, p in enumerate(pendientes)
    ]
    for where, row in located:
        old = row.get("supersedes")
        if old is not None and (not isinstance(old, str) or not old.strip()):
            raise MemorySessionPayloadError(
                f"{where}.supersedes must be the slug of the row it replaces"
            )

    record_type = resumen["type"]
    record_name = resumen["name"]
    origin_session_id = os.environ.get("GAIA_SESSION_ID") or None
    now = _now_iso()

    if initiative is not None:
        initiative = normalize_initiative(initiative)
    effective_workspace = resolve_memory_workspace(
        workspace, record_type, initiative, project_ref,
    )

    # -- one connection, one BEGIN, one commit/rollback -----------------------
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, effective_workspace)

            anchor =_insert_checkpoint_row(
                con, effective_workspace,
                name=record_name, mem_type=record_type,
                description=resumen.get("description"), body=resumen["body"],
                class_="anchor", status=None,
                project_ref=project_ref, initiative=initiative,
                origin_session_id=origin_session_id,
                now=now, kind=resumen.get("kind"),
            )

            threads: list[dict] = []
            links: list[dict] = []
            for p in pendientes:
                threads.append(_insert_checkpoint_row(
                    con, effective_workspace,
                    name=p["name"], mem_type=record_type,
                    description=p.get("description"), body=p["body"],
                    class_="thread", status="carry_forward",
                    project_ref=project_ref, initiative=initiative,
                    origin_session_id=origin_session_id, now=now, kind=p.get("kind"),
                ))
                link_action = _insert_checkpoint_link(
                    con, effective_workspace, p["name"], record_name, "derived_from", now,
                )
                links.append({
                    "src_name": p["name"],
                    "dst_name": record_name,
                    "kind": "derived_from",
                    "action": link_action,
                })

            # (4) supersedes edges, once every new row exists
            written = {r["name"]: r for r in (anchor, *threads)}
            for row in (resumen, *pendientes):
                old = row.get("supersedes")
                if old is None:
                    continue
                new = written[row["name"]]
                refusal = _supersedes_target_refusal(
                    con, effective_workspace, row["name"], (effective_workspace, old),
                    (new["owner_level"], new["kind"]),
                )
                if refusal:
                    raise ValueError(f"{row['name']!r} cannot supersede {old!r}: {refusal}")
                links.append({
                    "src_name": row["name"],
                    "dst_name": old,
                    "kind": "supersedes",
                    "action": _insert_checkpoint_link(
                        con, effective_workspace, row["name"], old, "supersedes", now,
                    ),
                })

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()

    return {
        "status": "applied",
        "anchor": anchor,
        "threads": threads,
        "links": links,
        "warnings": _checkpoint_warnings(resumen["body"], pendientes),
        "updated_at": now,
        # The workspace actually written -- may differ from the caller's
        # requested workspace when host-scope forced it.
        "workspace": effective_workspace,
    }


# ---------------------------------------------------------------------------
# Public API: search_memory_curated (FTS5 over the memory table)
# ---------------------------------------------------------------------------

import re as _re_for_fts

_MEMORY_FTS_SYNTAX = _re_for_fts.compile(r'["()*^]|\b(?:AND|OR|NOT|NEAR)\b')


_MEMORY_QUERY_STOPWORDS = frozenset(
    "a an and are as at be by for from in is it of on or that the this to with "
    "al con de del el en es la las lo los para por que se su un una y".split()
)


def _memory_fts_terms(query: str, *, literal: bool = False) -> list[str] | None:
    """Each plain word of ``query`` as a quoted FTS5 term (stopwords dropped), or ``None`` for an empty query or, unless ``literal``, an FTS5-syntax one."""
    q = (query or "").strip()
    if not q or (not literal and _MEMORY_FTS_SYNTAX.search(q)):
        return None
    words = q.split()
    if len(words) > 1:
        words = [w for w in words if w.lower() not in _MEMORY_QUERY_STOPWORDS] or words
    return ['"' + word.replace('"', '""') + '"' for word in words]


def _prepare_memory_fts_query(
    query: str, *, match_all: bool = False, literal: bool = False,
) -> str:
    """The FTS5 expression for ``query``: its words quoted one by one, joined by OR (or by implicit AND when ``match_all``), or the query as written when it already uses FTS5 syntax and not ``literal``."""
    terms = _memory_fts_terms(query, literal=literal)
    if terms is None:
        return (query or "").strip()
    return (" " if match_all else " OR ").join(terms)


def search_memory_curated(
    workspace: str,
    query: str,
    *,
    limit: int = 10,
    with_user_scope: bool = False,
    type: str | None = None,
    class_: str | None = None,
    match_all: bool = False,
    include_superseded: bool = False,
    with_host_scope: bool = False,
    db_path: Path | None = None,
) -> list[dict]:
    """Curated rows matching ``query`` (any plain word, most words first; every word with ``match_all``), superseded ones only when asked; FTS5 syntax SQLite rejects is searched as plain words, and an empty query matches nothing."""
    if not (query or "").strip():
        return []
    args = (workspace, query)
    kwargs = dict(
        limit=limit, with_user_scope=with_user_scope, type=type, class_=class_,
        match_all=match_all, include_superseded=include_superseded,
        with_host_scope=with_host_scope, db_path=db_path,
    )
    try:
        return _search_memory_curated(*args, **kwargs)
    except sqlite3.OperationalError:
        if _memory_fts_terms(query) is not None:
            raise
        return _search_memory_curated(*args, literal=True, **kwargs)


def _search_memory_curated(
    workspace: str,
    query: str,
    *,
    limit: int,
    with_user_scope: bool,
    type: str | None,
    class_: str | None,
    match_all: bool,
    include_superseded: bool,
    db_path: Path | None,
    with_host_scope: bool = False,
    literal: bool = False,
) -> list[dict]:
    """One FTS5 attempt of :func:`search_memory_curated`; ``literal`` quotes every word even when the query reads as FTS5 syntax."""
    fts_q = _prepare_memory_fts_query(query, match_all=match_all, literal=literal)
    ranked_terms = [] if match_all else (_memory_fts_terms(query, literal=literal) or [])
    hits_sql = " + ".join(
        "(m.rowid IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?))"
        for _ in ranked_terms
    ) or "0"
    workspaces = [workspace]
    if with_user_scope and workspace != USER_WORKSPACE:
        workspaces.append(USER_WORKSPACE)
    if with_host_scope and workspace != HOST_WORKSPACE:
        workspaces.append(HOST_WORKSPACE)
    from gaia.store.reader import not_superseded, superseded_by

    filters = "" if include_superseded else f" AND {not_superseded('m')}"
    params: list = [*ranked_terms, fts_q, *workspaces]
    for column, value in (("type", type), ("class", class_)):
        if value is not None:
            filters += f" AND m.{column} = ?"
            params.append(value)
    con = _connect(db_path)
    try:
        rows = con.execute(
            f"""
            SELECT m.name, m.type, m.class, m.description, m.workspace,
                   snippet(memory_fts, -1, '[', ']', '...', 16) AS snippet,
                   bm25(memory_fts) AS rank,
                   {superseded_by('m')} AS superseded_by,
                   {hits_sql} AS hits
            FROM memory_fts
            JOIN memory m ON m.rowid = memory_fts.rowid
            WHERE memory_fts MATCH ?
              AND m.workspace IN ({', '.join('?' for _ in workspaces)})
              AND m.deleted_at IS NULL{filters}
            ORDER BY hits DESC, rank
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
        return [
            {
                "name": r["name"],
                "type": r["type"],
                "class": r["class"],
                "description": r["description"],
                "snippet": r["snippet"],
                "rank": r["rank"],
                "workspace": r["workspace"],
                "superseded_by": r["superseded_by"],
            }
            for r in rows
        ]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: memory read helpers
# ---------------------------------------------------------------------------

def get_memory(
    workspace: str,
    name: str,
    *,
    include_deleted: bool = False,
    db_path: Path | None = None,
) -> dict | None:
    """Return a curated memory row as a dict, or ``None`` when missing.

    Tombstoned rows (``deleted_at`` non-NULL) are excluded by
    default so a soft-deleted memory reads as absent. Pass
    ``include_deleted=True`` to reach a tombstoned row (e.g. for an explicit
    hard-delete or a recovery inspection).

    Projects the telemetry pair (``injection_count``/``last_injected_at``,
    ``deliberate_count``/``last_deliberate_at``) alongside the row's content.
    Reading never bumps either counter; only ``record_memory_access`` does.
    """
    con = _connect(db_path)
    try:
        sql = (
            "SELECT workspace, name, type, description, body, project_ref, "
            "       initiative, origin_session_id, updated_at, deleted_at, "
            "       audience, injection_count, deliberate_count, "
            "       last_injected_at, last_deliberate_at, measured_at, method, "
            "       kind, owner_level, until, backing, created_at "
            "FROM memory WHERE workspace = ? AND name = ?"
        )
        if not include_deleted:
            sql += " AND deleted_at IS NULL"
        row = con.execute(sql, (workspace, name)).fetchone()
        if row is None:
            return None
        return {k: row[k] for k in row.keys()}
    finally:
        con.close()


_MEMORY_LIST_ORDERS: dict[str, str] = {
    "name": "name",
    "injection": "injection_count",
    "deliberate": "deliberate_count",
}

# The direction a key is asked for when the caller names none: a name is
# looked up alphabetically, a counter to see the head of its ranking.
_MEMORY_LIST_DEFAULT_DIRECTIONS: dict[str, str] = {
    "name": "asc",
    "injection": "desc",
    "deliberate": "desc",
}

_MEMORY_LIST_DIRECTIONS = ("asc", "desc")


def list_memory(
    workspace: str,
    *,
    type: str | None = None,
    audience: str | None = None,
    kind: str | None = None,
    class_: str | None = None,
    status: str | None = None,
    include_deleted: bool = False,
    include_superseded: bool = True,
    order_by: str = "name",
    direction: str | None = None,
    with_user_scope: bool = False,
    db_path: Path | None = None,
) -> list[dict]:
    """List curated memory rows, optionally filtered by ``type``/``audience``/
    ``kind``/``class_``/``status``. ``with_user_scope`` adds the workspace-less
    :data:`USER_WORKSPACE` rows to the listing of ``workspace``.

    Every row carries ``superseded_by``; ``include_superseded=False`` drops those rows.

    Tombstoned rows (``deleted_at`` non-NULL) are excluded by
    default; pass ``include_deleted=True`` to include them. ``audience``
    filters to rows tagged with exactly that value -- it must be one of
    :data:`VALID_MEMORY_AUDIENCES` when set; ``None`` (the default) applies no
    audience filter. ``class_``/``status`` (memory.class/memory.status, same
    trailing-underscore convention as ``reclassify_memory``) filter the same
    way when set; ``None`` applies no filter on either.

    Each row carries its placement and ``owner``, derived when ``owner_level`` is NULL.

    Projects ``class``, ``status`` and the telemetry pair
    (``injection_count``/``last_injected_at``, ``deliberate_count``/
    ``last_deliberate_at``) alongside the content columns.

    ``order_by`` selects the sort key: ``"name"`` (the default) or one of
    ``"injection"``/``"deliberate"``. The two counters are never combined into
    one key -- a single blended score would let automatic injections pass for
    deliberate reads. ``direction`` is ``"asc"``/``"desc"``, defaulting per key
    to :data:`_MEMORY_LIST_DEFAULT_DIRECTIONS`; ties always break by name
    ascending, so the least-used tail is as readable as the head.
    """
    if audience is not None and audience not in VALID_MEMORY_AUDIENCES:
        raise ValueError(
            f"invalid memory audience {audience!r}; must be one of "
            f"{list(VALID_MEMORY_AUDIENCES)}"
        )
    if order_by not in _MEMORY_LIST_ORDERS:
        raise ValueError(
            f"invalid memory list order {order_by!r}; must be one of "
            f"{list(_MEMORY_LIST_ORDERS)}"
        )
    direction = direction or _MEMORY_LIST_DEFAULT_DIRECTIONS[order_by]
    if direction not in _MEMORY_LIST_DIRECTIONS:
        raise ValueError(
            f"invalid memory list direction {direction!r}; must be one of "
            f"{list(_MEMORY_LIST_DIRECTIONS)}"
        )
    sort_column = _MEMORY_LIST_ORDERS[order_by]
    order_clause = f"{sort_column} {direction.upper()}"
    if sort_column != "name":
        order_clause += ", name ASC"
    workspaces = [workspace]
    if with_user_scope and workspace != USER_WORKSPACE:
        workspaces.append(USER_WORKSPACE)
    con = _connect(db_path)
    try:
        where = [f"workspace IN ({', '.join('?' for _ in workspaces)})"]
        params: list = list(workspaces)
        if type is not None:
            where.append("type = ?")
            params.append(type)
        if audience is not None:
            where.append("audience = ?")
            params.append(audience)
        if kind is not None:
            where.append("kind = ?")
            params.append(kind)
        if class_ is not None:
            where.append("class = ?")
            params.append(class_)
        if status is not None:
            where.append("status = ?")
            params.append(status)
        if not include_deleted:
            where.append("deleted_at IS NULL")
        from gaia.store.reader import not_superseded, superseded_by
        if not include_superseded:
            where.append(not_superseded())
        sql = (
            "SELECT name, type, kind, description, updated_at, audience, class, "
            "       status, injection_count, deliberate_count, "
            "       last_injected_at, last_deliberate_at, "
            "       workspace, initiative, project_ref, owner_level, backing, "
            f"      {superseded_by()} AS superseded_by "
            "FROM memory WHERE " + " AND ".join(where) +
            " ORDER BY " + order_clause
        )
        from gaia.store.memory_placement import derive_owner_level
        listed = []
        for r in con.execute(sql, params).fetchall():
            row = dict(r)
            row["owner"] = row["owner_level"] or derive_owner_level(
                row["type"], row["initiative"], row["project_ref"], con)
            listed.append(row)
        return listed
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: curated-memory usage telemetry (best-effort)
# ---------------------------------------------------------------------------
#
# Two hard constraints, both load-bearing for the rest of the entry:
#   * NARROW UPDATE ONLY. This never goes through upsert_memory/
#     update_memory_field (the normal save path): those rewrite `body` and
#     `updated_at` and trip trg_memory_history. The UPDATE below touches
#     exactly one counter and its own timestamp column -- both are outside
#     trg_memory_history's WHEN clause and memory_au's WHEN clause by design
#     (see the notes on both triggers in schema.sql), so a telemetry write
#     lands zero memory_history rows, zero FTS re-index, and never moves
#     `updated_at` -- the sort key the injected block's ordering depends on.
#   * BEST-EFFORT. This runs on every deliberate read and every automatic
#     injection, so a failure here (a busy DB, a locked file, anything) must
#     never surface to the caller: measuring usage can never cost the read it
#     is measuring. Every failure mode -- connect, execute, commit -- is
#     swallowed and reported back only as `False`.
#
# Deliberately does NOT call _assert_dispatch_can_write_memory(): that gate
# gags subagents from authoring curated memory, but reading a row (show,
# get-relevant --initiative) is not authoring it, and any dispatched agent
# must be able to trigger this write when it reads.
#
# "kernel" is a third, separate axis (kernel_count/last_kernel_at) for the rows
# the dispatch kernel renders in its "Scope memory" block, which fires on EVERY
# subagent dispatch. Kept apart from "injection" (get-relevant digest/sections/
# types) so a fixed, high-frequency dispatch signal cannot dominate a ranking
# built on injection_count; mixing signals of different natures freezes the
# ranking, which is also why injection and deliberate are separate.
_MEMORY_TELEMETRY_COLUMNS: dict[str, tuple[str, str]] = {
    "injection": ("injection_count", "last_injected_at"),
    "deliberate": ("deliberate_count", "last_deliberate_at"),
    "kernel": ("kernel_count", "last_kernel_at"),
}


# What a consumer must know before ranking on one of these columns, keyed by
# column. Each entry names the failure mode a naive read produces -- the part a
# column type cannot express and a CHECK constraint cannot enforce, because
# "this value is suspect" is not a predicate over the value. Public so the
# caveat can travel with the number to whoever displays it: the columns look
# equally trustworthy in the row and are not.
MEMORY_TELEMETRY_CAVEATS: dict[str, str] = {
    "created_at": (
        "NULL means AGE UNKNOWN, never age zero. Added in v50 forward-only by "
        "explicit decision -- pre-v50 rows were never backfilled, and most of "
        "the corpus is still NULL. Read as zero, those rows become the newest "
        "in the corpus and sweep any recency ranking; sorted without an "
        "explicit NULL branch, they land at whichever end the engine picks."
    ),
    "injection_count": (
        "The prefix accumulated BEFORE v50 is suspect, not signal. Until the "
        "v50 split the dispatch kernel bumped this column on every subagent "
        "dispatch, so those totals mix a fixed dispatch frequency with real "
        "context injection. The split was forward-only: nothing was "
        "subtracted, and no row marks where the mixed prefix ends."
    ),
    "deliberate_count": (
        "Zeroed across the whole corpus by v49_to_v50.sql, and no prior value "
        "survives anywhere in this database -- v50_to_v51.sql dropped the "
        "capture table that held them. Counts start at that reset, so this "
        "axis spans a shorter window than injection_count and the two are not "
        "comparable as totals."
    ),
    "kernel_count": (
        "Holds no pre-v50 history: kernel injections before the split were "
        "counted into injection_count and were not moved here. A low value on "
        "an old row means 'not measured yet', not 'not injected'."
    ),
}


def record_memory_access(
    workspace: str,
    name: str,
    kind: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Best-effort telemetry bump for one curated-memory row access.

    ``kind`` selects which counter/timestamp pair to bump -- ``"deliberate"``
    for a row the caller identified (by slug, or by naming the initiative that
    holds it), ``"injection"`` for a row rendered inside an automatic context
    block for someone who asked for neither (get-relevant digest/sections/
    types), ``"kernel"`` for a row rendered inside the dispatch kernel's
    "Scope memory" block, which fires on every subagent dispatch and is
    kept off the ``"injection"`` axis for the same reason injection and
    deliberate are kept apart. Raises ``ValueError``
    for any other ``kind`` (a programming error, not a runtime condition worth
    degrading for). Every other failure -- DB locked, connect/execute/commit
    raising for any reason -- is caught and reported as ``False``; this
    function never raises past the ``kind`` check and never blocks or breaks
    the read it is instrumenting.

    Returns ``True`` iff the UPDATE committed (whether or not a row matched --
    a miss is not treated as a failure, since the caller already resolved the
    row before calling this).
    """
    if kind not in _MEMORY_TELEMETRY_COLUMNS:
        raise ValueError(
            f"invalid telemetry kind {kind!r}; must be one of "
            f"{list(_MEMORY_TELEMETRY_COLUMNS)}"
        )
    count_col, ts_col = _MEMORY_TELEMETRY_COLUMNS[kind]
    try:
        con = _connect(db_path)
    except Exception:
        return False
    try:
        con.execute(
            f"UPDATE memory SET {count_col} = {count_col} + 1, "
            f"{ts_col} = ? WHERE workspace = ? AND name = ?",
            (_now_iso(), workspace, name),
        )
        con.commit()
        return True
    except Exception:
        try:
            con.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            con.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Public API: brief field patch
# ---------------------------------------------------------------------------

_BRIEF_PATCHABLE_FIELDS = (
    "objective",
    "context",
    "approach",
    "out_of_scope",
    "description",
    "title",
    # Metadata fields, reachable via `gaia brief edit --headless --field=<field>`.
    "surface_type",
    "topic_key",
)


def update_brief_field(
    workspace: str,
    name: str,
    field: str,
    content: str,
    *,
    append: bool = False,
    db_path: Path | None = None,
) -> dict:
    if field not in _BRIEF_PATCHABLE_FIELDS:
        raise ValueError(
            f"invalid brief field {field!r}; must be one of "
            f"{list(_BRIEF_PATCHABLE_FIELDS)}"
        )
    if content is None or content == "":
        raise ValueError("content cannot be empty")

    column = "objective" if field == "description" else field

    con = _connect(db_path)
    try:
        row = con.execute(
            f"SELECT id, {column} FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, name),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"brief '{name}' not found in workspace '{workspace}'"
            )

        existing = row[column] or ""
        if append and existing:
            new_value = f"{existing}\n\n{content}"
            action = "appended"
        else:
            new_value = content
            action = "overwritten"

        now = _now_iso()
        con.execute(
            f"UPDATE briefs SET {column} = ?, updated_at = ? WHERE id = ?",
            (new_value, now, row["id"]),
        )
        con.commit()
        return {
            "status": "applied",
            "name": name,
            "field": field,
            "action": action,
            "updated_at": now,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: plan CRUD
# ---------------------------------------------------------------------------

VALID_PLAN_LIFECYCLE_STATUSES = ("draft", "active", "closed")

# Brief statuses that reject plan persistence.
# Saving a plan against a closed or archived brief is always a mistake --
# fail-fast rather than silently creating an orphaned plan.
_PLAN_SAVE_REJECTED_BRIEF_STATUSES = frozenset({"closed", "archived"})


def _resolve_brief_id(
    con: sqlite3.Connection,
    workspace: str,
    brief_name: str,
) -> int | None:
    row = con.execute(
        "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
        (workspace, brief_name),
    ).fetchone()
    return row["id"] if row else None


def upsert_plan(
    workspace: str,
    brief_name: str,
    *,
    content: str | None = None,
    status: str = "draft",
    reason: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Upsert the plan attached to ``brief_name``.

    Rewriting an existing plan's content first keeps the version it replaces,
    with ``reason``, in ``plan_versions`` (see :func:`get_plan_history`); a
    save that leaves the content unchanged records no version.

    The writer behind ``gaia plan save --brief=<name> (--content=... |
    --content-file=<path>) [--status=...]``, with UPSERT semantics:

    * If no plan row exists for the brief -> INSERT a new row.
    * If a plan row exists -> UPDATE ``status`` and ``content`` (preserving
      the existing ``content`` when ``content=None`` is passed).

    The ``plans`` row id is kept across saves. Only ``plans.status`` and
    ``plans.content`` are touched; the ``tasks`` table is a separate child of
    ``plans`` (FK CASCADE on delete), changed by ``add_task_to_plan``,
    ``remove_task_from_plan`` and ``reorder_tasks``. ``gaia brief edit``
    writes ``briefs``, not ``plans``, so its edits do not appear in
    ``gaia plan show``.

    Raises ValueError if the brief does not exist, if the brief status is
    ``closed`` or ``archived``, or if the status enum is invalid.

    Raises ContentWriteForbidden when GAIA_DISPATCH_AGENT names a dispatched
    agent not authorized to author plan content (plan content is authored by
    the planner). A human CLI call / orchestrator main session (no dispatch
    identity) is always allowed. Raises StateTransitionForbidden when the save
    would move the plan to a status other than the one it holds (``draft`` for a
    plan that does not exist yet) and the dispatched agent is not a curator: the
    planner authors content, it does not advance the plan.
    """
    from gaia.state.permissions import (
        _assert_dispatch_can_advance_state,
        _assert_dispatch_can_write_content,
    )
    _assert_dispatch_can_write_content("plans")

    if status not in VALID_PLAN_LIFECYCLE_STATUSES:
        raise ValueError(
            f"invalid plan status {status!r}; must be one of "
            f"{list(VALID_PLAN_LIFECYCLE_STATUSES)}"
        )

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )

        # Fail-fast guard -- reject plan persistence against
        # a brief whose lifecycle has ended.
        brief_status_row = con.execute(
            "SELECT status FROM briefs WHERE id = ?", (brief_id,)
        ).fetchone()
        if brief_status_row is not None:
            brief_status = brief_status_row["status"]
            if brief_status in _PLAN_SAVE_REJECTED_BRIEF_STATUSES:
                raise ValueError(
                    f"cannot save plan for brief '{brief_name}': brief is "
                    f"'{brief_status}'. Only briefs with status in "
                    f"{{draft, open, in-progress}} accept new plans."
                )

        existing = con.execute(
            "SELECT id, status, content FROM plans WHERE brief_id = ?",
            (brief_id,),
        ).fetchone()

        held_status = (existing["status"] if existing is not None else None) or "draft"
        if status != held_status:
            _assert_dispatch_can_advance_state("plans")

        now = _now_iso()
        if existing is None:
            con.execute(
                "INSERT INTO plans (brief_id, status, content, created_at, "
                "                   updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (brief_id, status, content, now, now),
            )
            plan_id = con.execute(
                "SELECT id FROM plans WHERE brief_id = ?",
                (brief_id,),
            ).fetchone()["id"]
            action = "inserted"
            new_status = status
        else:
            plan_id = existing["id"]
            new_status = status
            new_content = content if content is not None else existing["content"]
            if new_content != existing["content"]:
                _snapshot_plan_version(con, plan_id, reason)
            con.execute(
                "UPDATE plans SET status = ?, content = ?, updated_at = ? "
                "WHERE id = ?",
                (new_status, new_content, now, plan_id),
            )
            action = "updated"

        con.commit()
        return {
            "status": "applied",
            "action": action,
            "brief_name": brief_name,
            "plan_id": plan_id,
            "plan_status": new_status,
            "updated_at": now,
        }
    finally:
        con.close()


def get_plan(
    workspace: str,
    brief_name: str,
    *,
    db_path: Path | None = None,
) -> dict | None:
    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            return None
        row = con.execute(
            "SELECT id, brief_id, status, content, created_at, updated_at, "
            "       paused_at, pause_reason "
            "FROM plans WHERE brief_id = ?",
            (brief_id,),
        ).fetchone()
        if row is None:
            return None
        out = {k: row[k] for k in row.keys()}
        out["brief_name"] = brief_name
        out["version"] = _current_plan_version(con, row["id"])
        return out
    finally:
        con.close()


def list_plans(
    workspace: str,
    *,
    brief_name: str | None = None,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict]:
    con = _connect(db_path)
    try:
        sql = (
            "SELECT p.id, p.brief_id, p.status, p.created_at, p.updated_at, "
            "       b.name AS brief_name "
            "FROM plans p "
            "JOIN briefs b ON b.id = p.brief_id "
            "WHERE b.workspace = ? "
        )
        params: list = [workspace]
        if brief_name is not None:
            sql += "AND b.name = ? "
            params.append(brief_name)
        if status is not None:
            sql += "AND p.status = ? "
            params.append(status)
        sql += "ORDER BY b.name"
        rows = con.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def delete_plan(
    workspace: str,
    brief_name: str,
    *,
    db_path: Path | None = None,
) -> bool:
    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            return False
        cur = con.execute("DELETE FROM plans WHERE brief_id = ?", (brief_id,))
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()


def set_plan_status(
    workspace: str,
    brief_name: str,
    new_status: str,
    *,
    db_path: Path | None = None,
) -> dict:
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")

    if new_status not in VALID_PLAN_LIFECYCLE_STATUSES:
        raise ValueError(
            f"invalid plan status {new_status!r}; must be one of "
            f"{list(VALID_PLAN_LIFECYCLE_STATUSES)}"
        )

    from gaia.state.transitions import assert_legal_plan_lifecycle

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        row = con.execute(
            "SELECT id, status, pause_reason FROM plans WHERE brief_id = ?",
            (brief_id,),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}' in workspace "
                f"'{workspace}'"
            )
        if row["pause_reason"] is not None:
            raise ValueError(
                f"plan for brief '{brief_name}' is paused "
                f"({row['pause_reason']}); resume it before changing its status"
            )

        old_status = row["status"] or "draft"
        if old_status == new_status:
            return {
                "brief_name": brief_name,
                "old_status": old_status,
                "new_status": new_status,
                "action": "noop",
                "warnings": [],
            }

        assert_legal_plan_lifecycle(old_status, new_status)

        con.execute(
            "UPDATE plans SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, _now_iso(), row["id"]),
        )
        con.commit()

        # Closing a plan warns about every AC not done but still proceeds: an
        # AC may be deferred on purpose.
        warnings: list[str] = []
        if new_status == "closed":
            pending_acs = con.execute(
                "SELECT ac_id, status FROM acceptance_criteria "
                "WHERE brief_id = ? AND status != 'done'",
                (brief_id,),
            ).fetchall()
            warnings = [
                f"AC '{r['ac_id']}' is status='{r['status']}' (not done)"
                for r in pending_acs
            ]

        return {
            "brief_name": brief_name,
            "old_status": old_status,
            "new_status": new_status,
            "action": "updated",
            "warnings": warnings,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: plan pause, history and managed change
# ---------------------------------------------------------------------------

def _plan_row(con: sqlite3.Connection, workspace: str, brief_name: str):
    row = con.execute(
        "SELECT p.* FROM plans p JOIN briefs b ON b.id = p.brief_id "
        "WHERE b.workspace = ? AND b.name = ?",
        (workspace, brief_name),
    ).fetchone()
    if row is None:
        raise ValueError(
            f"no plan attached to brief '{brief_name}' in workspace '{workspace}'"
        )
    return row


def _required_text(value: str | None, what: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ValueError(f"a {what} is required")
    return text


def _current_plan_version(con: sqlite3.Connection, plan_id: int) -> int:
    kept = con.execute(
        "SELECT MAX(version) FROM plan_versions WHERE plan_id = ?", (plan_id,)
    ).fetchone()[0]
    return (kept or 0) + 1


def _snapshot_plan_version(
    con: sqlite3.Connection,
    plan_id: int,
    reason: str | None,
    change_id: int | None = None,
) -> int:
    """Keep the plan's current version before it is replaced; return the new
    current version number. The caller commits."""
    version = _current_plan_version(con, plan_id)
    con.execute(
        "INSERT INTO plan_versions (plan_id, version, status, content, reason, "
        "                           change_id, saved_at) "
        "SELECT id, ?, status, content, ?, ?, ? FROM plans WHERE id = ?",
        (version, reason, change_id, _now_iso(), plan_id),
    )
    return version + 1


def pause_plan(
    workspace: str, brief_name: str, reason: str, *, db_path: Path | None = None,
) -> dict:
    """Stop an active plan without un-approving it; its tasks are not
    dispatched until :func:`resume_plan`. The reason is required."""
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")
    reason = _required_text(reason, "pause reason")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        if plan["status"] != "active":
            raise ValueError(
                f"only an active plan can be paused; plan for '{brief_name}' "
                f"is '{plan['status']}'"
            )
        if plan["pause_reason"] is not None:
            raise ValueError(
                f"plan for '{brief_name}' is already paused ({plan['pause_reason']})"
            )
        now = _now_iso()
        con.execute(
            "UPDATE plans SET paused_at = ?, pause_reason = ?, updated_at = ? "
            "WHERE id = ?",
            (now, reason, now, plan["id"]),
        )
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "action": "paused", "reason": reason,
            "paused_at": now}


def resume_plan(
    workspace: str, brief_name: str, *, db_path: Path | None = None,
) -> dict:
    """Lift a pause; tasks, gates and verdicts are exactly as they were."""
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        if plan["pause_reason"] is None:
            raise ValueError(f"plan for '{brief_name}' is not paused")
        con.execute(
            "UPDATE plans SET paused_at = NULL, pause_reason = NULL, "
            "updated_at = ? WHERE id = ?",
            (_now_iso(), plan["id"]),
        )
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "action": "resumed",
            "was_paused_for": plan["pause_reason"]}


def get_plan_history(
    workspace: str, brief_name: str, *, db_path: Path | None = None,
) -> list[dict]:
    """Every replaced version of the plan, oldest first, each with the reason
    it was replaced."""
    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        return [dict(r) for r in con.execute(
            "SELECT version, status, content, reason, change_id, saved_at "
            "FROM plan_versions WHERE plan_id = ? ORDER BY version",
            (plan["id"],),
        )]
    finally:
        con.close()


_OPEN_CHANGE_STATUSES = ("requested", "proposed", "approved")


def _change_row(con: sqlite3.Connection, plan_id: int, change_id: int, expected: str):
    row = con.execute(
        "SELECT * FROM plan_changes WHERE id = ? AND plan_id = ?",
        (change_id, plan_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"plan change #{change_id} not found on this plan")
    if _change_status(row) != expected:
        raise ValueError(
            f"plan change #{change_id} is '{_change_status(row)}'; this step needs it "
            f"'{expected}'"
        )
    return row


def _change_status(row) -> str:
    """'withdrawn' once withdrawn_at is set (v76 keeps the CHECKed status column as it was), else the status."""
    return "withdrawn" if row["withdrawn_at"] else row["status"]


def request_plan_change(
    workspace: str, brief_name: str, justification: str, *,
    db_path: Path | None = None,
) -> dict:
    """Record the orchestrator's justified request to change an active plan.

    Only an active (approved) plan goes through the change flow; a draft is
    still edited directly. One change is open per plan at a time, so each
    application versions the plan against the proposal that was approved.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")
    justification = _required_text(justification, "change justification")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        if plan["status"] != "active":
            raise ValueError(
                f"plan for '{brief_name}' is '{plan['status']}'; a change is "
                f"requested only on an active plan"
            )
        open_change = con.execute(
            "SELECT id, status FROM plan_changes WHERE plan_id = ? AND withdrawn_at IS NULL "
            f"AND status IN ({', '.join('?' for _ in _OPEN_CHANGE_STATUSES)})",
            (plan["id"], *_OPEN_CHANGE_STATUSES),
        ).fetchone()
        if open_change is not None:
            raise ValueError(
                f"plan for '{brief_name}' already has an open change "
                f"#{open_change['id']} ({open_change['status']})"
            )
        cur = con.execute(
            "INSERT INTO plan_changes (plan_id, justification, requested_at) "
            "VALUES (?, ?, ?)",
            (plan["id"], justification, _now_iso()),
        )
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "change_id": cur.lastrowid,
            "status": "requested"}


def _change_gates(con: sqlite3.Connection, change_id: int, task_id: int) -> list[int]:
    return [r["gate_id"] for r in con.execute(
        "SELECT cg.gate_id FROM plan_change_gates cg JOIN task_gates g ON g.id = cg.gate_id "
        "WHERE cg.change_id = ? AND g.task_id = ? ORDER BY cg.gate_id",
        (change_id, task_id),
    )]


def propose_plan_change(
    workspace: str, brief_name: str, change_id: int, summary: str,
    affected: list[tuple], *, db_path: Path | None = None,
) -> dict:
    """The planner's delta: a summary and, per affected task, ``(order_num, why[, gate_ids])``.

    Named gates are the only ones apply stales on that task; a task named alone has all its gates staled.
    """
    from gaia.state.permissions import _assert_dispatch_can_write_content
    _assert_dispatch_can_write_content("plans")
    summary = _required_text(summary, "proposal summary")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        _change_row(con, plan["id"], change_id, "requested")
        rows, gates = [], []
        for order_num, why, *scope in affected:
            gate_ids = list(scope[0]) if scope else []
            task_id = _resolve_task_id_by_order(con, workspace, brief_name, order_num)
            if any(row[1] == task_id for row in rows):
                raise ValueError(
                    f"task {order_num} is named twice; name it once, its gates "
                    f"comma-separated ({order_num}/G1,G2:why)"
                )
            foreign = [
                g for g in gate_ids
                if con.execute(
                    "SELECT 1 FROM task_gates WHERE id = ? AND task_id = ?", (g, task_id)
                ).fetchone() is None
            ]
            if foreign:
                raise ValueError(
                    f"gate id(s) {', '.join(map(str, foreign))} are not gates of task {order_num}"
                )
            rows.append((
                change_id, task_id, _required_text(why, f"reason for affecting task {order_num}"),
            ))
            gates += [(change_id, g) for g in gate_ids]
        con.executemany(
            "INSERT INTO plan_change_tasks (change_id, task_id, reason) "
            "VALUES (?, ?, ?)",
            rows,
        )
        con.executemany(
            "INSERT OR IGNORE INTO plan_change_gates (change_id, gate_id) VALUES (?, ?)", gates,
        )
        con.execute(
            "UPDATE plan_changes SET status = 'proposed', proposal = ?, "
            "proposed_at = ? WHERE id = ?",
            (summary, _now_iso(), change_id),
        )
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "change_id": change_id,
            "status": "proposed", "affected_tasks": [entry[0] for entry in affected]}


def _gates_reached(con: sqlite3.Connection, change_id: int, task_id: int) -> list[sqlite3.Row]:
    """The gates a change reaches on one affected task: those it names, else all of the task's."""
    scope = _change_gates(con, change_id, task_id)
    return [
        g for g in con.execute(
            "SELECT id, status, stale_at FROM task_gates WHERE task_id = ? ORDER BY id", (task_id,)
        )
        if not scope or g["id"] in scope
    ]


def _failed_gates_reached(con: sqlite3.Connection, change_id: int) -> list[int]:
    """Failed gates the change reaches; a stale fail counts, since only a new verdict replaces it."""
    tasks = con.execute(
        "SELECT task_id FROM plan_change_tasks WHERE change_id = ?", (change_id,)
    ).fetchall()
    return sorted(
        g["id"] for t in tasks for g in _gates_reached(con, change_id, t["task_id"])
        if g["status"] == "fail"
    )


def approve_plan_change(
    workspace: str, brief_name: str, change_id: int, *,
    rewrites_failed_gate: bool = False, db_path: Path | None = None,
) -> dict:
    """The orchestrator accepts the proposal; one reaching a failed gate needs the signed ``rewrites_failed_gate``."""
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        _change_row(con, plan["id"], change_id, "proposed")
        failed = _failed_gates_reached(con, change_id)
        if failed and not rewrites_failed_gate:
            raise ValueError(
                f"plan change #{change_id} rewrites gate(s) "
                f"{', '.join(map(str, failed))}, whose latest verdict is fail; "
                f"relaxing a failed check is the user's decision. Ask them, then "
                f"run 'gaia plan change approve {brief_name} {change_id} "
                f"--workspace {workspace} --rewrites-failed-gate', which asks for "
                f"their signature"
            )
        con.execute(
            "UPDATE plan_changes SET status = 'approved', approved_at = ?, "
            "signed_failed_gates = ? WHERE id = ?",
            (_now_iso(), ",".join(map(str, failed)) or None, change_id),
        )
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "change_id": change_id,
            "status": "approved"}


def apply_plan_change(
    workspace: str, brief_name: str, change_id: int, *,
    content: str | None = None, db_path: Path | None = None,
) -> dict:
    """Apply an approved change: keep the current plan version with the
    change's justification, install ``content`` (if given) as the new version,
    and mark stale the verdicts of the proposed tasks only. Each of those
    tasks then follows from its gates through the derived closure."""
    from gaia.state.permissions import _assert_dispatch_can_write_content
    _assert_dispatch_can_write_content("plans")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        change = _change_row(con, plan["id"], change_id, "approved")
        signed = (change["signed_failed_gates"] or "").split(",")
        unsigned = [g for g in _failed_gates_reached(con, change_id) if str(g) not in signed]
        if unsigned:
            raise ValueError(
                f"plan change #{change_id} reaches gate(s) {', '.join(map(str, unsigned))}, "
                f"whose latest verdict is fail, and was not approved over them on the "
                f"user's signature; the orchestrator withdraws it ('gaia plan change "
                f"withdraw {brief_name} {change_id} --reason=...') and requests it again"
            )
        version = _snapshot_plan_version(
            con, plan["id"],
            f"change #{change_id}: {change['justification']}", change_id,
        )
        now = _now_iso()
        if content is not None:
            con.execute(
                "UPDATE plans SET content = ?, updated_at = ? WHERE id = ?",
                (content, now, plan["id"]),
            )
        affected = con.execute(
            "SELECT ct.task_id, ct.reason, t.order_num FROM plan_change_tasks ct "
            "JOIN tasks t ON t.id = ct.task_id WHERE ct.change_id = ? "
            "ORDER BY t.order_num",
            (change_id,),
        ).fetchall()
        staled = []
        for row in affected:
            gate_ids = [
                g["id"] for g in _gates_reached(con, change_id, row["task_id"])
                if g["status"] != "pending" and g["stale_at"] is None
            ]
            for gate_id in gate_ids:
                _mark_verdicts_stale(
                    con, [row["task_id"]],
                    f"plan change #{change_id}: {row['reason']}", gate_id=gate_id,
                )
            if gate_ids:
                staled.append((row["task_id"], row["order_num"], gate_ids))
        con.execute(
            "UPDATE plan_changes SET status = 'applied', applied_at = ? "
            "WHERE id = ?",
            (now, change_id),
        )
        con.commit()
    finally:
        con.close()
    return {
        "brief_name": brief_name,
        "change_id": change_id,
        "status": "applied",
        "version": version,
        "stale_tasks": [
            {
                "order_num": order_num,
                "stale_gates": gate_ids,
                DERIVED_CLOSURE_RESULT_KEY: _rederive_task_closure(
                    workspace, brief_name, order_num, task_id, db_path=db_path
                ),
            }
            for task_id, order_num, gate_ids in staled
        ],
    }


def withdraw_plan_change(
    workspace: str, brief_name: str, change_id: int, reason: str, *,
    db_path: Path | None = None,
) -> dict:
    """Withdraw an open change, kept as 'withdrawn' with its reason, so the plan takes the next request."""
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")
    reason = _required_text(reason, "withdrawal reason")

    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        change = con.execute(
            "SELECT * FROM plan_changes WHERE id = ? AND plan_id = ?",
            (change_id, plan["id"]),
        ).fetchone()
        if change is None:
            raise ValueError(f"plan change #{change_id} not found on this plan")
        if _change_status(change) not in _OPEN_CHANGE_STATUSES:
            raise ValueError(
                f"plan change #{change_id} is '{_change_status(change)}'; only an open change "
                f"({', '.join(_OPEN_CHANGE_STATUSES)}) is withdrawn"
            )
        con.execute(
            "UPDATE plan_changes SET withdrawn_at = ?, withdrawn_reason = ? WHERE id = ?",
            (_now_iso(), reason, change_id),
        )
        decision_id = con.execute(
            "INSERT INTO brief_decisions (brief_id, decision) VALUES (?, ?)",
            (plan["brief_id"],
             f"Plan change #{change_id} withdrawn while {change['status']}: {reason}"),
        ).lastrowid
        con.commit()
    finally:
        con.close()
    return {"brief_name": brief_name, "change_id": change_id, "status": "withdrawn",
            "was": change["status"], "decision_id": decision_id}


def list_plan_changes(
    workspace: str, brief_name: str, *, db_path: Path | None = None,
) -> list[dict]:
    """Every change recorded on the plan, oldest first, with its tasks."""
    con = _connect(db_path)
    try:
        plan = _plan_row(con, workspace, brief_name)
        changes = [dict(r) for r in con.execute(
            "SELECT * FROM plan_changes WHERE plan_id = ? ORDER BY id",
            (plan["id"],),
        )]
        for change in changes:
            change["status"] = _change_status(change)
            change["tasks"] = [
                {"order_num": r["order_num"], "reason": r["reason"],
                 "gates": _change_gates(con, change["id"], r["task_id"])}
                for r in con.execute(
                    "SELECT ct.task_id, t.order_num, ct.reason FROM plan_change_tasks ct "
                    "JOIN tasks t ON t.id = ct.task_id WHERE ct.change_id = ? "
                    "ORDER BY t.order_num",
                    (change["id"],),
                )
            ]
        return changes
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: set_task_status, set_ac_status, set_milestone_status
# ---------------------------------------------------------------------------

def set_task_status(
    workspace: str,
    brief_name: str,
    task_id: int,
    new_status: str,
    *,
    override_reason: object | None = None,
    db_path: Path | None = None,
) -> dict:
    """Transition a task's ``status`` after validating the move is legal.

    Navigates workspace -> brief_name -> brief_id -> plan_id -> task row
    by ``(plan_id, order_num)`` where ``task_id`` is the order_num integer.

    CLOSING A TASK IS CONDITIONED; the other transitions are not. A move to
    ``'done'`` is permitted only when the task's persisted gates amount to an
    approving verdict OR the caller states why it is being closed anyway -- the
    disjunction owned by ``gaia.state.task_closure_condition``. A move to
    ``'skipped'``, and the reopen to ``'pending'``, carry no gate condition
    (``UNCONDITIONED_STATUSES``); neither asserts that the work was verified.

    A PRODUCER MAY NOT CLOSE ITS OWN TASK, AND NO OVERRIDE LIFTS THAT. Above the
    disjunction sits an identity refusal: when a handoff row binds an agent to
    this task by ``plan_task_id`` and the caller carries that agent's name, the
    close is refused with or without an override
    (``gaia.state.task_closure_identity``). When NOTHING names a producer, the
    absence grants nothing -- the disjunction above decides exactly as it
    otherwise would, so a close with no approving verdict still needs the same
    override and no second path exists to reach one. Only ``'done'`` is guarded;
    a producer marking its own task ``'skipped'`` or reopening it stays exempt,
    because neither asserts the work was verified.

    THE CONDITION LIVES HERE, NOT ONLY IN THE CLI. This is the only writer of
    ``tasks.status``, so the condition holds for every caller, not just the
    command-line path.

    AN OVERRIDE'S RECORD PRECEDES ITS MUTATION. When the override carries the
    close, ``write_task_close_override_event`` is appended BEFORE the UPDATE and
    is deliberately not wrapped: a failure to record the justification aborts
    the close rather than completing it silently. The two possible failures are
    not symmetric -- a record of a close that did not happen is a visible
    inconsistency, while a close with no record is exactly the silent escape
    hatch the channel exists to prevent.

    A NO-OP IS NOT A CLOSURE. When the task already holds ``new_status`` the
    call returns before the condition is consulted: nothing is being closed, so
    there is neither anything to justify nor anything to record. That keeps a
    re-issued close idempotent instead of demanding a fresh override for a
    transition that will not happen.

    Args:
        workspace:       Workspace owning the brief.
        brief_name:      Brief whose plan holds the task.
        task_id:         The task's ``order_num`` within that plan.
        new_status:      Target status (``VALID_TASK_STATUSES``).
        override_reason: WHY this task is being closed without an approving gate
                         verdict. ``None`` (the default) requests no override.
                         Anything else is a request and must state something.
        db_path:         Optional explicit DB path (used by tests).

    Returns a dict with keys: status, action, brief_name, entity_id,
    old_status, new_status, updated_at.

    Raises:
        ValueError: on illegal transition, missing entity, an override reason
            that states nothing, or an override stated for a transition that is
            not a closure.
        TaskClosureBlocked: (a ``ValueError``) when a close is backed by neither
            an approving verdict nor a stated reason, or when the caller is the
            agent the task was dispatched to.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")
    from gaia.state import VALID_TASK_STATUSES
    from gaia.state.task_closure import derive_gate_verdict
    from gaia.state.task_closure_condition import (
        TaskClosureBlocked,
        closure_is_conditioned,
        override_not_applicable_message,
    )
    from gaia.state.task_closure_event import normalize_reason, resolve_actor
    from gaia.state.task_closure_identity import (
        classify_producer_standing,
        decide_closure_under_identity,
        producer_agent_names,
    )
    from gaia.state.transitions import assert_legal_task_lifecycle

    if new_status not in VALID_TASK_STATUSES:
        raise ValueError(
            f"invalid task status {new_status!r}; must be one of "
            f"{list(VALID_TASK_STATUSES)}"
        )

    # An override is an argument about closing, so its shape is checked here,
    # ahead of any DB work: it is rejected identically whatever the row turns
    # out to hold, including when the transition would have been a no-op.
    if override_reason is not None:
        override_reason = normalize_reason(override_reason)
        if not closure_is_conditioned(new_status):
            raise ValueError(override_not_applicable_message(new_status))

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?",
            (brief_id,),
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}' in workspace '{workspace}'"
            )
        plan_id = plan_row["id"]

        task_row = con.execute(
            "SELECT id, status FROM tasks WHERE plan_id = ? AND order_num = ?",
            (plan_id, task_id),
        ).fetchone()
        if task_row is None:
            raise ValueError(
                f"task with order_num={task_id} not found in plan for brief "
                f"'{brief_name}'"
            )

        old_status = task_row["status"] or "pending"
        if old_status == new_status:
            return {
                "status": "applied",
                "action": "noop",
                "brief_name": brief_name,
                "entity_id": task_id,
                "old_status": old_status,
                "new_status": new_status,
                "updated_at": _now_iso(),
            }

        assert_legal_task_lifecycle(old_status, new_status)

        close_override_event_id = None
        if closure_is_conditioned(new_status):
            # The two impure reads the condition needs, both performed here
            # rather than inside the predicate: WHO is asking (the one identity
            # coordinate a CLI invocation carries -- an agent NAME, resolved by
            # the same resolver the audit record uses, so a human caller is a
            # known identity and not a blank), and WHO the task was dispatched
            # to. Everything downstream of these two values is pure.
            caller_agent = resolve_actor(dispatch_agent_from_env())
            decision = decide_closure_under_identity(
                verdict=derive_gate_verdict(
                    _read_task_gate_rows(con, task_row["id"])
                ),
                brief_name=brief_name,
                task_order_num=task_id,
                standing=classify_producer_standing(
                    caller_agent=caller_agent,
                    producer_agents=producer_agent_names(
                        _read_task_binding_rows(con, task_row["id"])
                    ),
                ),
                caller_agent=caller_agent,
                override_reason=override_reason,
            )
            if not decision.permitted:
                raise TaskClosureBlocked(decision.denial_message)
            if decision.override_used:
                close_override_event_id = write_task_close_override_event(
                    workspace,
                    brief_name,
                    task_order_num=task_id,
                    reason=decision.reason,
                    task_id=task_row["id"],
                    details={
                        "gate_count": decision.verdict.gate_count,
                        "gate_status_counts": dict(decision.verdict.status_counts),
                        "verdict_reasons": list(decision.verdict.reasons),
                    },
                    db_path=db_path,
                )

        now = _now_iso()
        con.execute(
            "UPDATE tasks SET status = ?, close_override_event_id = ?, "
            "close_override_divergence_event_id = NULL WHERE id = ?",
            (new_status, close_override_event_id, task_row["id"]),
        )
        con.commit()
        return {
            "status": "applied",
            "action": "updated",
            "brief_name": brief_name,
            "entity_id": task_id,
            "old_status": old_status,
            "new_status": new_status,
            "updated_at": now,
        }
    finally:
        con.close()


def skip_tasks_in_transaction(con: sqlite3.Connection, plan_id: int, order_nums: list[int]) -> None:
    """Skip ``order_nums`` of the plan on the caller's connection, which commits; a skip carries no gate condition."""
    con.executemany(
        "UPDATE tasks SET status = 'skipped' WHERE plan_id = ? AND order_num = ?",
        [(plan_id, order) for order in order_nums],
    )


def set_ac_status(
    workspace: str,
    brief_name: str,
    ac_id: str,
    new_status: str,
    *,
    reason: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Transition an acceptance criterion's ``status`` after validating the move.

    Navigates workspace -> brief_name -> brief_id -> AC row by (brief_id, ac_id).

    Returns a dict with keys: status, action, brief_name, entity_id,
    old_status, new_status, updated_at, decision_id (the ``reason`` decision).

    Raises ValueError on illegal transition, missing entity, or a move to
    'done' with no positive evidence row for the AC.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("acceptance_criteria")
    from gaia.state import VALID_AC_STATUSES
    from gaia.state.transitions import assert_legal_ac_lifecycle

    if new_status not in VALID_AC_STATUSES:
        raise ValueError(
            f"invalid AC status {new_status!r}; must be one of "
            f"{list(VALID_AC_STATUSES)}"
        )

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )

        ac_row = con.execute(
            "SELECT id, status FROM acceptance_criteria "
            "WHERE brief_id = ? AND ac_id = ?",
            (brief_id, ac_id),
        ).fetchone()
        if ac_row is None:
            raise ValueError(
                f"AC '{ac_id}' not found in brief '{brief_name}'"
            )

        old_status = ac_row["status"] or "pending"
        if old_status == new_status:
            return {
                "status": "applied",
                "action": "noop",
                "brief_name": brief_name,
                "entity_id": ac_id,
                "old_status": old_status,
                "new_status": new_status,
                "updated_at": _now_iso(),
            }

        assert_legal_ac_lifecycle(old_status, new_status)

        if new_status == "done" and con.execute(
            "SELECT 1 FROM evidence WHERE brief_id = ? AND ac_id = ? "
            "AND polarity = 'positive' LIMIT 1",
            (brief_id, ac_id),
        ).fetchone() is None:
            raise ValueError(
                f"AC '{ac_id}' cannot be done without positive evidence; record it "
                f"with `gaia evidence add --brief {brief_name} --ac {ac_id} ...`"
            )

        now = _now_iso()
        con.execute(
            "UPDATE acceptance_criteria SET status = ? WHERE id = ?",
            (new_status, ac_row["id"]),
        )
        decision_id = None
        if reason and reason.strip():
            decision_id = con.execute(
                "INSERT INTO brief_decisions (brief_id, decision) VALUES (?, ?)",
                (brief_id, f"{ac_id} {old_status} -> {new_status}: {reason.strip()}"),
            ).lastrowid
        con.commit()
        return {
            "status": "applied",
            "action": "updated",
            "brief_name": brief_name,
            "entity_id": ac_id,
            "old_status": old_status,
            "new_status": new_status,
            "updated_at": now,
            "decision_id": decision_id,
        }
    finally:
        con.close()


def set_milestone_status(
    workspace: str,
    brief_name: str,
    milestone_name: str,
    new_status: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Transition a milestone's ``status`` after validating the move.

    Navigates workspace -> brief_name -> brief_id -> milestone row by
    (brief_id, name).

    Returns a dict with keys: status, action, brief_name, entity_id,
    old_status, new_status, updated_at.

    Raises ValueError on illegal transition or missing entity.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("milestones")
    from gaia.state import VALID_MILESTONE_STATUSES
    from gaia.state.transitions import assert_legal_milestone_lifecycle

    if new_status not in VALID_MILESTONE_STATUSES:
        raise ValueError(
            f"invalid milestone status {new_status!r}; must be one of "
            f"{list(VALID_MILESTONE_STATUSES)}"
        )

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )

        ms_row = con.execute(
            "SELECT id, status FROM milestones "
            "WHERE brief_id = ? AND name = ?",
            (brief_id, milestone_name),
        ).fetchone()
        if ms_row is None:
            raise ValueError(
                f"milestone '{milestone_name}' not found in brief '{brief_name}'"
            )

        old_status = ms_row["status"] or "pending"
        if old_status == new_status:
            return {
                "status": "applied",
                "action": "noop",
                "brief_name": brief_name,
                "entity_id": milestone_name,
                "old_status": old_status,
                "new_status": new_status,
                "updated_at": _now_iso(),
            }

        assert_legal_milestone_lifecycle(old_status, new_status)

        now = _now_iso()
        con.execute(
            "UPDATE milestones SET status = ? WHERE id = ?",
            (new_status, ms_row["id"]),
        )
        con.commit()
        return {
            "status": "applied",
            "action": "updated",
            "brief_name": brief_name,
            "entity_id": milestone_name,
            "old_status": old_status,
            "new_status": new_status,
            "updated_at": now,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: granular task mutation in plans
# ---------------------------------------------------------------------------
#
# upsert_plan is intentionally NOT full-sync: it only touches plans.status and
# plans.content. The tasks child table needs its own granular writers.


def add_task_to_plan(
    workspace: str,
    brief_name: str,
    order_num: int,
    goal: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Insert a new task row at ``order_num`` in the plan attached to brief.

    Raises ValueError on duplicate order_num within the plan or missing plan.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    if not goal or not goal.strip():
        raise ValueError("task goal cannot be empty")
    if order_num is None or order_num < 1:
        raise ValueError("order_num must be a positive integer")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}'"
            )
        plan_id = plan_row["id"]

        collision = con.execute(
            "SELECT id FROM tasks WHERE plan_id = ? AND order_num = ?",
            (plan_id, order_num),
        ).fetchone()
        if collision is not None:
            raise ValueError(
                f"task with order_num={order_num} already exists in plan "
                f"for brief '{brief_name}'"
            )

        con.execute(
            "INSERT INTO tasks (plan_id, order_num, goal, status) "
            "VALUES (?, ?, ?, 'pending')",
            (plan_id, order_num, goal),
        )
        con.commit()
        return {
            "status": "applied",
            "action": "inserted",
            "brief_name": brief_name,
            "order_num": order_num,
        }
    finally:
        con.close()


def remove_task_from_plan(
    workspace: str,
    brief_name: str,
    order_num: int,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete a task row by (plan, order_num).

    Raises ValueError if the brief, plan, or task does not exist.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}'"
            )
        plan_id = plan_row["id"]

        cur = con.execute(
            "DELETE FROM tasks WHERE plan_id = ? AND order_num = ?",
            (plan_id, order_num),
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"task with order_num={order_num} not found in plan for "
                f"brief '{brief_name}'"
            )
        con.commit()
        return {
            "status": "applied",
            "action": "deleted",
            "brief_name": brief_name,
            "order_num": order_num,
        }
    finally:
        con.close()


def update_task(
    workspace: str,
    brief_name: str,
    order_num: int,
    *,
    goal: str,
    db_path: Path | None = None,
) -> dict:
    """Update ``goal`` IN PLACE for the task at ``order_num`` in the plan
    attached to ``brief_name``.

    Preserves ``tasks.id`` and every child ``task_gates`` row:
    ``task_gates.task_id`` carries ``ON DELETE CASCADE`` from ``tasks.id``
    (schema.sql), so ``remove_task_from_plan`` followed by ``add_task_to_plan``
    would cascade away every gate attached to the task.

    ``status`` is not written here. A goal that actually changes marks the
    task's recorded gate verdicts stale -- they proved the old goal -- and the
    task status then follows from its gates through the derived closure, which
    preserves a current override. ``order_num`` and ``id`` are the resolution
    keys, never rewritten by this call.

    Raises ValueError on missing brief/plan/task or an empty ``goal``.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    if not goal or not goal.strip():
        raise ValueError("task goal cannot be empty")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, order_num
        )
        old_goal = con.execute(
            "SELECT goal FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()["goal"]
        con.execute(
            "UPDATE tasks SET goal = ? WHERE id = ?",
            (goal, task_id),
        )
        stale = old_goal != goal and _mark_verdicts_stale(
            con, [task_id], "task goal changed"
        )
        con.commit()
    finally:
        con.close()

    result = {
        "status": "applied",
        "action": "updated",
        "brief_name": brief_name,
        "order_num": order_num,
        "task_id": task_id,
        "fields": ["goal"],
        "stale": bool(stale),
    }
    if stale:
        result[DERIVED_CLOSURE_RESULT_KEY] = _rederive_task_closure(
            workspace, brief_name, order_num, task_id, db_path=db_path
        )
    return result


def reorder_tasks(
    workspace: str,
    brief_name: str,
    swaps: list[list[int]],
    *,
    db_path: Path | None = None,
) -> dict:
    """Swap task order_num pairs in a single transaction.

    ``swaps`` is a list of ``[from_order, to_order]`` pairs. Each swap
    exchanges the order_num of the two tasks atomically. If either task
    does not exist, the entire operation is rolled back.

    Raises ValueError on missing brief/plan or task not found.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    if not swaps:
        raise ValueError("swaps cannot be empty")

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}'"
            )
        plan_id = plan_row["id"]

        applied: list[dict] = []
        try:
            con.execute("BEGIN")
            for pair in swaps:
                if len(pair) != 2:
                    raise ValueError(
                        f"swap entries must be [from, to] pairs, got {pair!r}"
                    )
                from_o, to_o = pair[0], pair[1]
                from_row = con.execute(
                    "SELECT id FROM tasks WHERE plan_id = ? AND order_num = ?",
                    (plan_id, from_o),
                ).fetchone()
                to_row = con.execute(
                    "SELECT id FROM tasks WHERE plan_id = ? AND order_num = ?",
                    (plan_id, to_o),
                ).fetchone()
                if from_row is None:
                    raise ValueError(
                        f"task with order_num={from_o} not found in plan"
                    )
                if to_row is None:
                    raise ValueError(
                        f"task with order_num={to_o} not found in plan"
                    )
                # Three steps through a temporary negative order_num: a unique
                # index on (plan_id, order_num) would reject the intermediate
                # duplicate; tasks has none today.
                con.execute(
                    "UPDATE tasks SET order_num = -1 * order_num WHERE id = ?",
                    (from_row["id"],),
                )
                con.execute(
                    "UPDATE tasks SET order_num = ? WHERE id = ?",
                    (from_o, to_row["id"]),
                )
                con.execute(
                    "UPDATE tasks SET order_num = ? WHERE id = ?",
                    (to_o, from_row["id"]),
                )
                applied.append({"from": from_o, "to": to_o})
            con.commit()
        except Exception:
            con.rollback()
            raise

        return {
            "status": "applied",
            "action": "reordered",
            "brief_name": brief_name,
            "swaps": applied,
        }
    finally:
        con.close()


def list_plan_tasks(
    workspace: str,
    brief_name: str,
    *,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict]:
    """Return the task rows for the plan attached to ``brief_name``.

    Read surface for ``gaia task list`` -- scoped to the single plan attached
    to the brief (plans.brief_id is UNIQUE), ordered by order_num. Optionally
    filtered by ``status`` (one of pending/done/skipped). Raises ValueError on
    a missing brief or a brief with no plan attached (mirroring
    add_task_to_plan's "no plan attached" contract), so a caller can tell an
    empty plan (returns []) apart from an unplanned brief (raises).
    """
    if status is not None and status not in ("pending", "done", "skipped"):
        raise ValueError(
            f"status must be one of pending/done/skipped, got {status!r}"
        )

    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}'"
            )
        plan_id = plan_row["id"]

        if status is None:
            rows = con.execute(
                "SELECT id, plan_id, order_num, goal, status, evidence_path "
                "FROM tasks WHERE plan_id = ? ORDER BY order_num",
                (plan_id,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, plan_id, order_num, goal, status, evidence_path "
                "FROM tasks WHERE plan_id = ? AND status = ? ORDER BY order_num",
                (plan_id, status),
            ).fetchall()
        tasks = [dict(r) for r in rows]
        for task in tasks:
            task["covers"], task["depends_on"] = _read_task_structure(con, task["id"])
        return tasks
    finally:
        con.close()


def _read_task_structure(
    con: sqlite3.Connection, task_id: int
) -> tuple[list[str], list[int]]:
    """Return (covered AC ids, order_nums of the tasks it depends on) for one task."""
    covers = [
        r["ac_id"] for r in con.execute(
            "SELECT ac_id FROM task_acceptance_criteria WHERE task_id = ? ORDER BY ac_id",
            (task_id,),
        )
    ]
    depends_on = [
        r["order_num"] for r in con.execute(
            "SELECT t.order_num FROM task_dependencies d "
            "JOIN tasks t ON t.id = d.depends_on_task_id "
            "WHERE d.task_id = ? ORDER BY t.order_num",
            (task_id,),
        )
    ]
    return covers, depends_on


def _resolve_task_and_brief(
    con: sqlite3.Connection, workspace: str, brief_name: str, order_num: int
) -> tuple[int, int, int]:
    """Return (task_id, plan_id, brief_id) for a task addressed by order_num."""
    task_id = _resolve_task_id_by_order(con, workspace, brief_name, order_num)
    row = con.execute(
        "SELECT t.plan_id, p.brief_id FROM tasks t JOIN plans p ON p.id = t.plan_id "
        "WHERE t.id = ?",
        (task_id,),
    ).fetchone()
    return task_id, row["plan_id"], row["brief_id"]


def link_task_criteria(
    workspace: str,
    brief_name: str,
    order_num: int,
    ac_ids: list[str],
    *,
    remove: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Declare (or with ``remove`` withdraw) the ACs the task at ``order_num`` covers.

    Adding requires every AC to exist on the brief; linking one already linked
    is a no-op. Returns the task's resulting coverage under ``covers``.
    Raises ValueError on a missing brief/plan/task or an unknown AC.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    if not ac_ids:
        raise ValueError("at least one AC id is required")
    con = _connect(db_path)
    try:
        task_id, _, brief_id = _resolve_task_and_brief(con, workspace, brief_name, order_num)
        if remove:
            con.executemany(
                "DELETE FROM task_acceptance_criteria WHERE task_id = ? AND ac_id = ?",
                [(task_id, ac) for ac in ac_ids],
            )
        else:
            known = {
                r["ac_id"] for r in con.execute(
                    "SELECT ac_id FROM acceptance_criteria WHERE brief_id = ?", (brief_id,)
                )
            }
            unknown = [ac for ac in ac_ids if ac not in known]
            if unknown:
                raise ValueError(
                    f"AC(s) {', '.join(unknown)} not found in brief '{brief_name}'"
                )
            con.executemany(
                "INSERT OR IGNORE INTO task_acceptance_criteria (task_id, ac_id) VALUES (?, ?)",
                [(task_id, ac) for ac in ac_ids],
            )
        con.commit()
        covers, _ = _read_task_structure(con, task_id)
        return {
            "status": "applied",
            "action": "unlinked" if remove else "linked",
            "brief_name": brief_name,
            "order_num": order_num,
            "covers": covers,
        }
    finally:
        con.close()


def link_task_dependencies(
    workspace: str,
    brief_name: str,
    order_num: int,
    depends_on: list[int],
    *,
    remove: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Declare (or with ``remove`` withdraw) the tasks the task at ``order_num`` waits for.

    Dependencies are other tasks of the same plan, addressed by order_num. A
    task cannot depend on itself, and a link that would close a cycle is
    refused, because every task on a cycle would stay blocked forever.
    Returns the resulting dependency order_nums under ``depends_on``.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    if not depends_on:
        raise ValueError("at least one dependency order_num is required")
    con = _connect(db_path)
    try:
        task_id, plan_id, _ = _resolve_task_and_brief(con, workspace, brief_name, order_num)
        by_order = {
            r["order_num"]: r["id"] for r in con.execute(
                "SELECT id, order_num FROM tasks WHERE plan_id = ?", (plan_id,)
            )
        }
        missing = [o for o in depends_on if o not in by_order]
        if missing:
            raise ValueError(
                f"task order_num(s) {missing} not found in plan for brief '{brief_name}'"
            )
        dep_ids = [by_order[o] for o in depends_on]
        if remove:
            con.executemany(
                "DELETE FROM task_dependencies WHERE task_id = ? AND depends_on_task_id = ?",
                [(task_id, d) for d in dep_ids],
            )
        else:
            if task_id in dep_ids:
                raise ValueError(f"task order_num={order_num} cannot depend on itself")
            edges: dict[int, set[int]] = {}
            for r in con.execute(
                "SELECT d.task_id, d.depends_on_task_id FROM task_dependencies d "
                "JOIN tasks t ON t.id = d.task_id WHERE t.plan_id = ?",
                (plan_id,),
            ):
                edges.setdefault(r["task_id"], set()).add(r["depends_on_task_id"])
            pending, seen = list(dep_ids), set()
            while pending:
                current = pending.pop()
                if current == task_id:
                    raise ValueError(
                        f"depending on {depends_on} would make task "
                        f"order_num={order_num} wait for itself (cycle)"
                    )
                if current not in seen:
                    seen.add(current)
                    pending.extend(edges.get(current, ()))
            con.executemany(
                "INSERT OR IGNORE INTO task_dependencies (task_id, depends_on_task_id) "
                "VALUES (?, ?)",
                [(task_id, d) for d in dep_ids],
            )
        con.commit()
        _, current_deps = _read_task_structure(con, task_id)
        return {
            "status": "applied",
            "action": "unlinked" if remove else "linked",
            "brief_name": brief_name,
            "order_num": order_num,
            "depends_on": current_deps,
        }
    finally:
        con.close()


def get_task_by_order(
    workspace: str,
    brief_name: str,
    order_num: int,
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Return the single task row at ``order_num`` in the plan attached to
    ``brief_name``, or None if no task sits at that order_num.

    Read surface for ``gaia task show``. Same row shape as
    :func:`list_plan_tasks` (id, plan_id, order_num, goal, status,
    evidence_path) -- ``id`` is ``tasks.id``, the row id the dispatch contract's
    ``task_id=<N>`` token requires, which is NEVER the same value as
    ``order_num`` (the plan-position ordinal a human reads/types). Raises
    ValueError on a missing brief or a brief with no plan attached (mirroring
    list_plan_tasks's contract), so a caller can tell "no task at this
    order_num" (returns None) apart from "no plan to look in" (raises).
    """
    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        if brief_id is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        plan_row = con.execute(
            "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
        ).fetchone()
        if plan_row is None:
            raise ValueError(
                f"no plan attached to brief '{brief_name}'"
            )
        plan_id = plan_row["id"]

        row = con.execute(
            "SELECT id, plan_id, order_num, goal, status, evidence_path "
            "FROM tasks WHERE plan_id = ? AND order_num = ?",
            (plan_id, order_num),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        con.close()


def get_task_by_id(task_id: int, *, db_path: Path | None = None) -> dict | None:
    """Return the task whose ``tasks.id`` is ``task_id``, or None.

    The row carries the :func:`get_task_by_order` columns plus ``brief`` and
    ``workspace``, the coordinates every order-addressed verb needs.
    """
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT t.id, t.plan_id, t.order_num, t.goal, t.status, "
            "       t.evidence_path, b.name AS brief, b.workspace "
            "FROM tasks t JOIN plans p ON p.id = t.plan_id "
            "JOIN briefs b ON b.id = p.brief_id WHERE t.id = ?",
            (task_id,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        con.close()


def list_brief_plan_task_ids(
    brief_name: str,
    *,
    workspace: str | None = None,
    db_path: Path | None = None,
) -> list[int]:
    """Return the ``tasks.id`` of every task in the plan of ``brief_name``.

    Without ``workspace`` the name is looked up in every workspace. Raises
    ValueError when no such brief exists, or when the name is ambiguous across
    workspaces.
    """
    con = _connect(db_path)
    try:
        sql = (
            "SELECT b.workspace, t.id FROM briefs b "
            "LEFT JOIN plans p ON p.brief_id = b.id "
            "LEFT JOIN tasks t ON t.plan_id = p.id WHERE b.name = ?"
        )
        params: list[Any] = [brief_name]
        if workspace is not None:
            sql += " AND b.workspace = ?"
            params.append(workspace)
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()
    if not rows:
        raise ValueError(f"brief '{brief_name}' not found")
    workspaces = sorted({r["workspace"] for r in rows})
    if len(workspaces) > 1:
        raise ValueError(
            f"brief '{brief_name}' exists in workspaces {workspaces}; "
            "name one with --workspace"
        )
    return [r["id"] for r in rows if r["id"] is not None]


# ---------------------------------------------------------------------------
# task_gates: planner-authored typed verification gate slot
#
# A gate is a one-to-many child of a task, addressed by its parent task's
# order_num within the plan attached to a brief -- consistent with how
# add_task_to_plan / remove_task_from_plan address tasks. These writers persist
# a gate AS GIVEN: structural validation (gaia.state.gate_validation) is a
# separate, independently-invokable pure function; whether `add` blocks a
# malformed gate at write time is the advisory-vs-blocking decision, which these
# writers do not make.
# ---------------------------------------------------------------------------

def _resolve_task_id_by_order(
    con: sqlite3.Connection,
    workspace: str,
    brief_name: str,
    order_num: int,
) -> int:
    """Resolve the tasks.id for (brief plan, order_num). Raises ValueError."""
    brief_id = _resolve_brief_id(con, workspace, brief_name)
    if brief_id is None:
        raise ValueError(
            f"brief '{brief_name}' not found in workspace '{workspace}'"
        )
    plan_row = con.execute(
        "SELECT id FROM plans WHERE brief_id = ?", (brief_id,)
    ).fetchone()
    if plan_row is None:
        raise ValueError(f"no plan attached to brief '{brief_name}'")
    task_row = con.execute(
        "SELECT id FROM tasks WHERE plan_id = ? AND order_num = ?",
        (plan_row["id"], order_num),
    ).fetchone()
    if task_row is None:
        raise ValueError(
            f"task with order_num={order_num} not found in plan for "
            f"brief '{brief_name}'"
        )
    return task_row["id"]


def _assert_valid_gate_status(status: str) -> None:
    """Raise ValueError when ``status`` is outside VALID_GATE_STATUSES.

    The column also carries a DB CHECK (see gaia.state.VALID_GATE_STATUSES);
    this guard raises a clean ValueError at the call site instead of letting
    an out-of-vocabulary value reach sqlite3 and surface as a raw
    IntegrityError.
    """
    from gaia.state import VALID_GATE_STATUSES
    if status not in VALID_GATE_STATUSES:
        raise ValueError(
            f"invalid gate status {status!r}: must be one of {VALID_GATE_STATUSES}"
        )


def add_gate_to_task(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    verification_type: str,
    *,
    evidence_type: str | None = None,
    evidence_shape: str | None = None,
    artifact_path: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Insert a task_gates row for the task at ``task_order_num``.

    Every new gate starts ``pending``: the INSERT deliberately omits ``status``
    and uses the schema's NOT NULL DEFAULT. Only :func:`set_gate_status` can
    record a verifier-owned transition to ``pass`` or ``fail`` and apply the
    resulting derived task closure.
    Structural completeness of the rest of the gate is validated separately by
    gaia.state.gate_validation.validate_gate.

    Raises ValueError on missing brief/plan/task or an out-of-enum
    verification_type.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        try:
            cur = con.execute(
                "INSERT INTO task_gates "
                "(task_id, verification_type, evidence_type, evidence_shape, "
                " artifact_path) VALUES (?, ?, ?, ?, ?)",
                (task_id, verification_type, evidence_type, evidence_shape,
                 artifact_path),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"could not insert gate (verification_type={verification_type!r}): {exc}"
            ) from exc
        con.commit()
        return {
            "status": "applied",
            "action": "inserted",
            "brief_name": brief_name,
            "task_order_num": task_order_num,
            "gate_id": cur.lastrowid,
            "verification_type": verification_type,
        }
    finally:
        con.close()


def _read_task_binding_rows(con: sqlite3.Connection, task_id: int) -> list[dict]:
    """Return the handoff rows bound to one plan task, on an OPEN connection.

    The counterpart of :func:`_read_task_gate_rows` for the identity axis of the
    closure condition: every ``agent_contract_handoffs`` row that references this
    ``tasks.id`` through ``plan_task_id``, which is the only column that ties an
    agent to a task it was dispatched to execute.

    Deliberately UNFILTERED by ``agent_state`` or ``kind``. A row born at
    dispatch, a row that later converged to a terminal verdict, and a row from
    any other path all name an actor, and treating each of them as naming a
    producer is the fail-closed direction: a new writer of the binding widens the
    refusal instead of slipping past it. Which of those actors is a COMPARABLE
    name is not decided here -- that is
    ``gaia.state.task_closure_identity.producer_agent_names``, so the impure read
    stays a read.

    Takes the connection rather than a path so the closure condition can ask
    mid-transaction without opening a second one.
    """
    rows = con.execute(
        "SELECT id, agent_id, plan_task_id, kind, agent_state "
        "FROM agent_contract_handoffs WHERE plan_task_id = ? ORDER BY id",
        (task_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _read_task_gate_rows(con: sqlite3.Connection, task_id: int) -> list[dict]:
    """Return one task's gate rows on an ALREADY OPEN connection.

    The single SELECT behind every gate read, so ``list_task_gates`` and the
    closure condition inside ``set_task_status`` see the identical row shape --
    which is what lets ``gaia.state.task_closure.derive_gate_verdict`` consume
    either without a translation step. ``task_id`` is the persisted
    ``tasks.id``, not an ``order_num``.

    Takes the connection rather than a path so a caller mid-transaction can ask
    without opening a second one.
    """
    rows = con.execute(
        "SELECT id, task_id, verification_type, evidence_type, "
        "       evidence_shape, artifact_path, status, "
        "       stale_at, stale_reason, fail_cause "
        "FROM task_gates WHERE task_id = ? ORDER BY id",
        (task_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_task_gates(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    *,
    db_path: Path | None = None,
) -> list[dict]:
    """Return the gate rows for the task at ``task_order_num`` (ordered by id).

    Read surface for `gaia task gate list`. Raises ValueError on missing
    brief/plan/task.
    """
    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        return _read_task_gate_rows(con, task_id)
    finally:
        con.close()


def read_task_gate_verdict(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    *,
    db_path: Path | None = None,
) -> GateVerdict:
    """Return the derived gate verdict for the task at ``task_order_num``.

    The read half of the derivation: fetch the task's persisted gates and hand
    them to ``gaia.state.task_closure.derive_gate_verdict``, which owns the
    semantics (fail closed; zero gates is NOT an approving verdict). Returns a
    ``GateVerdict``.

    Read-only by construction: one SELECT, no UPDATE, no INSERT, no commit --
    it cannot advance ``tasks.status`` or ``task_gates.status``, and so it does
    NOT call ``_assert_dispatch_can_advance_state``. That omission is
    deliberate, not an oversight: the guard exists to gate state ADVANCEMENT on
    a dispatch identity, and making a pure read answer differently depending on
    who is asking would both misuse the guard and couple the verdict to a
    dispatch coordinate the derivation is specified to ignore.

    Raises ValueError on missing brief/plan/task -- an unresolvable task yields
    no verdict at all rather than a non-approving one, since "this task does
    not exist" and "this task is not approved" are different answers and only
    the second is a verdict. Consistent with ``list_task_gates``, whose
    resolution it reuses.
    """
    from gaia.state.task_closure import derive_gate_verdict

    gates = list_task_gates(
        workspace, brief_name, task_order_num, db_path=db_path
    )
    return derive_gate_verdict(gates)


def write_task_close_override_event(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    *,
    reason: str,
    actor: str | None = None,
    task_id: int | None = None,
    details: Mapping[str, Any] | None = None,
    db_path: Path | None = None,
) -> int:
    """Append the auditable record of a manual task-close override.

    The impure half of ``gaia.state.task_closure_event``, which owns the record's
    shape and the reasoning behind it: append-only into ``harness_events``, graded
    above ``info`` so ``gaia defects`` surfaces it, actor in the ``agent`` column
    so it is filterable.

    Three properties of this seam are worth stating because a caller could
    reasonably assume the opposite of each:

    NOT A SECOND WRITER OF ``tasks.status``. It appends one row to a different
    table and touches no state machine, which is why it does not call
    ``_assert_dispatch_can_advance_state``: there is no transition to authorize.
    Whoever closes the task still goes through ``set_task_status``, the single
    writer.

    NOT BEST-EFFORT. The hook pipeline wraps ``write_harness_event`` in
    ``try/except: pass`` because telemetry must never break a hook. This record is
    not telemetry -- it is the stated justification for a state change -- so a
    failure to write it must surface. Exceptions propagate; do not swallow them at
    the call site.

    NO TASK LOOKUP. ``brief_name`` and ``task_order_num`` are recorded as given
    and ``task_id`` is whatever the caller already resolved. ``harness_events``
    holds no foreign key to ``tasks`` by design, and making the append depend on a
    resolution would let a lookup failure suppress the record of a mutation that
    already happened.

    Args:
        workspace:      Workspace the record is attributed to -> ``workspace``
                        column, which is how ``gaia defects --workspace=W`` finds
                        it.
        brief_name:     Brief owning the task's plan.
        task_order_num: The task's ``order_num`` within that plan.
        reason:         WHY the task is closed without an approving verdict.
        actor:          Explicit actor. When ``None`` (the default) the dispatch
                        identity is read from ``GAIA_DISPATCH_AGENT`` -- the one
                        environment read in this channel, and the only identity
                        coordinate a CLI invocation carries.
        task_id:        Persisted ``tasks.id``, when the caller has it.
        details:        Optional structured context, nested in the payload so it
                        cannot shadow the actor or the reason.
        db_path:        Optional explicit DB path (used by tests).

    Returns:
        Integer primary key of the appended ``harness_events`` row.

    Raises:
        ValueError: when ``reason`` states nothing (see
            ``task_closure_event.MISSING_REASON_MESSAGE``).
    """
    from gaia.state.task_closure_event import build_override_event

    actor_source = actor if actor is not None else dispatch_agent_from_env()
    event = build_override_event(
        brief_name=brief_name,
        task_order_num=task_order_num,
        reason=reason,
        actor=actor_source,
        task_id=task_id,
        details=details,
    )
    return write_harness_event(
        workspace=workspace,
        db_path=db_path,
        **event.as_write_kwargs(),
    )


def write_task_close_override_divergence_event(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    *,
    override_event_id: int,
    actor: str | None = None,
    details: Mapping[str, Any] | None = None,
    db_path: Path | None = None,
) -> int:
    """Record one divergence for the task's current manual-close epoch."""
    from gaia.state.task_closure_event import build_override_divergence_event

    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        task_row = con.execute(
            "SELECT status, close_override_event_id, "
            "close_override_divergence_event_id FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if (
            task_row["status"] != "done"
            or task_row["close_override_event_id"] != override_event_id
        ):
            raise RuntimeError("task no longer has the expected current close override")
        existing_id = task_row["close_override_divergence_event_id"]
        if existing_id is not None:
            con.commit()
            return existing_id

        actor_source = actor if actor is not None else dispatch_agent_from_env()
        event = build_override_divergence_event(
            brief_name=brief_name,
            task_order_num=task_order_num,
            override_event_id=override_event_id,
            actor=actor_source,
            task_id=task_id,
            details=details,
        )
        kwargs = event.as_write_kwargs()
        payload = json.dumps(kwargs["meta"], separators=(",", ":"))
        cur = con.execute(
            "INSERT INTO harness_events "
            "(workspace, ts, type, source, agent, result, severity, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                workspace,
                _now_iso(),
                kwargs["event_type"],
                kwargs["source"],
                kwargs["agent"],
                kwargs["result"],
                kwargs["severity"],
                payload,
            ),
        )
        event_id = cur.lastrowid
        con.execute(
            "UPDATE tasks SET close_override_divergence_event_id = ? WHERE id = ?",
            (event_id, task_id),
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    _maybe_prune_harness_events(db_path=db_path)
    return event_id


def remove_gate_from_task(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    gate_id: int,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete the task_gates row ``gate_id`` belonging to the task at
    ``task_order_num``.

    Raises ValueError on missing brief/plan/task, or when ``gate_id`` does not
    belong to that task.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        cur = con.execute(
            "DELETE FROM task_gates WHERE id = ? AND task_id = ?",
            (gate_id, task_id),
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"gate id={gate_id} not found on task order_num={task_order_num} "
                f"in plan for brief '{brief_name}'"
            )
        con.commit()
        return {
            "status": "applied",
            "action": "deleted",
            "brief_name": brief_name,
            "task_order_num": task_order_num,
            "gate_id": gate_id,
        }
    finally:
        con.close()


def update_gate(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    gate_id: int,
    *,
    verification_type: str | None = None,
    evidence_type: str | None = None,
    evidence_shape: str | None = None,
    artifact_path: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Update fields of an existing task_gates row IN PLACE, preserving its id.

    Partial update, mirroring :func:`gaia.briefs.store.update_ac`: only the
    keyword fields passed as non-None are written; the rest of the row is left
    untouched. ``task_gates.id`` is the resolution key, never rewritten, and
    ``.status`` is deliberately not a parameter here -- gate status transitions
    stay the exclusive job of :func:`set_gate_status` (and, through it, the
    verifier-only closure path), never a side effect of a content edit.

    Editing a gate that already carries a verdict keeps that verdict and marks
    it stale: it answered a different question. The task then follows from its
    gates through the derived closure (reported under
    :data:`DERIVED_CLOSURE_RESULT_KEY`), so a closed task reopens unless a
    current override preserves it.

    Persists the edited fields AS GIVEN: like :func:`add_gate_to_task`, this
    writer does NOT invoke ``gaia.state.gate_validation.validate_gate`` --
    structural validation is a separate, independently-invokable pure
    function, out of scope for what a writer blocks at persist time. Holding
    edit to that same (lack of) check is deliberate: an edited gate must never
    be rejectable by a rule that ``add`` would not also have enforced.

    Raises ValueError when no field is given, on missing brief/plan/task, or
    when ``gate_id`` does not belong to that task.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")

    updates: dict[str, Any] = {}
    if verification_type is not None:
        updates["verification_type"] = verification_type
    if evidence_type is not None:
        updates["evidence_type"] = evidence_type
    if evidence_shape is not None:
        updates["evidence_shape"] = evidence_shape
    if artifact_path is not None:
        updates["artifact_path"] = artifact_path

    if not updates:
        raise ValueError("at least one field must be specified for update")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        existing = con.execute(
            "SELECT id FROM task_gates WHERE id = ? AND task_id = ?",
            (gate_id, task_id),
        ).fetchone()
        if existing is None:
            raise ValueError(
                f"gate id={gate_id} not found on task order_num={task_order_num} "
                f"in plan for brief '{brief_name}'"
            )

        set_clauses = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [gate_id]
        try:
            con.execute(
                f"UPDATE task_gates SET {set_clauses} WHERE id = ?",
                values,
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"could not update gate id={gate_id}: {exc}"
            ) from exc
        stale = _mark_verdicts_stale(
            con, [task_id], f"gate edited ({', '.join(updates)})", gate_id=gate_id
        )
        con.commit()
    finally:
        con.close()

    result = {
        "status": "applied",
        "action": "updated",
        "brief_name": brief_name,
        "task_order_num": task_order_num,
        "gate_id": gate_id,
        "fields": list(updates.keys()),
        "stale": bool(stale),
    }
    if stale:
        result[DERIVED_CLOSURE_RESULT_KEY] = _rederive_task_closure(
            workspace, brief_name, task_order_num, task_id, db_path=db_path
        )
    return result


def _mark_verdicts_stale(
    con: sqlite3.Connection,
    task_ids: list[int],
    reason: str,
    *,
    gate_id: int | None = None,
) -> list[int]:
    """Mark the recorded verdicts on ``task_ids`` (or only ``gate_id``) stale.

    A pending gate carries no verdict and is left alone; an already stale gate
    keeps the moment and reason it first went stale. The verdict itself is not
    touched. Returns the task ids that gained a stale gate. The caller commits.
    """
    if not task_ids:
        return []
    marks = ", ".join("?" for _ in task_ids)
    where = (
        f"task_id IN ({marks}) AND status != 'pending' AND stale_at IS NULL"
        + (" AND id = ?" if gate_id is not None else "")
    )
    params = [*task_ids, *([gate_id] if gate_id is not None else [])]
    touched = [
        r["task_id"] for r in con.execute(
            f"SELECT DISTINCT task_id FROM task_gates WHERE {where}", params
        )
    ]
    con.execute(
        f"UPDATE task_gates SET stale_at = ?, stale_reason = ? WHERE {where}",
        [_now_iso(), reason, *params],
    )
    return touched


def mark_criterion_verdicts_stale(
    workspace: str,
    brief_name: str,
    ac_ids: list[str],
    *,
    reason: str | None = None,
    db_path: Path | None = None,
) -> list[dict]:
    """Mark stale the verdicts of every task covering one of ``ac_ids``.

    Called when an AC's description changes: the gates of the tasks that cover
    it proved the old criterion. Each touched task then follows from its gates
    through the derived closure. Returns one ``{order_num, derived_closure}``
    per touched task.
    """
    if not ac_ids:
        return []
    con = _connect(db_path)
    try:
        brief_id = _resolve_brief_id(con, workspace, brief_name)
        marks = ", ".join("?" for _ in ac_ids)
        rows = con.execute(
            "SELECT DISTINCT t.id, t.order_num FROM tasks t "
            "JOIN plans p ON p.id = t.plan_id "
            "JOIN task_acceptance_criteria c ON c.task_id = t.id "
            f"WHERE p.brief_id = ? AND c.ac_id IN ({marks})",
            (brief_id, *ac_ids),
        ).fetchall()
        orders = {r["id"]: r["order_num"] for r in rows}
        touched = _mark_verdicts_stale(
            con, list(orders),
            reason or f"acceptance criterion {', '.join(ac_ids)} changed",
        )
        con.commit()
    finally:
        con.close()
    return [
        {
            "order_num": orders[task_id],
            DERIVED_CLOSURE_RESULT_KEY: _rederive_task_closure(
                workspace, brief_name, orders[task_id], task_id, db_path=db_path
            ),
        }
        for task_id in touched
    ]


def request_gate_reverification(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    gate_id: int,
    reason: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Ask for a passed gate to be verified again.

    The pass verdict is kept and marked stale with ``reason``, so the task
    stops counting as done through the derived closure until a verifier
    records a new verdict (which clears the mark). Only a current pass can be
    re-verified: a pending or failed gate already does not approve.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("plans")
    reason = _required_text(reason, "re-verification reason")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        gate = con.execute(
            "SELECT status, stale_at FROM task_gates WHERE id = ? AND task_id = ?",
            (gate_id, task_id),
        ).fetchone()
        if gate is None:
            raise ValueError(
                f"gate id={gate_id} not found on task order_num={task_order_num} "
                f"in plan for brief '{brief_name}'"
            )
        if gate["status"] != "pass" or gate["stale_at"] is not None:
            raise ValueError(
                f"gate id={gate_id} is not a current pass (status="
                f"{gate['status']!r}, stale={gate['stale_at'] is not None}); "
                f"only an approved verdict can be sent back for re-verification"
            )
        _mark_verdicts_stale(
            con, [task_id], f"re-verification requested: {reason}",
            gate_id=gate_id,
        )
        con.commit()
    finally:
        con.close()
    return {
        "status": "applied",
        "action": "reverification_requested",
        "brief_name": brief_name,
        "task_order_num": task_order_num,
        "gate_id": gate_id,
        DERIVED_CLOSURE_RESULT_KEY: _rederive_task_closure(
            workspace, brief_name, task_order_num, task_id, db_path=db_path
        ),
    }


# Key under which the gate and task writers report what a change implied for
# the task itself. :func:`set_gate_status` always carries it, so a caller
# distinguishes "the derivation ran and did nothing" from "the derivation did
# not run"; the other writers carry it only when a verdict went stale.
DERIVED_CLOSURE_RESULT_KEY = "derived_closure"

# Reported in place of the decided action when the derived transition itself
# failed. Not a member of ``DerivedClosureAction``: the derivation reached a
# decision, and what failed is the write that followed it.
DERIVED_CLOSURE_ERROR_ACTION = "error"


def _read_task_status(con: sqlite3.Connection, task_id: int) -> str | None:
    """Return one task's current ``status`` on an ALREADY OPEN connection.

    Companion to :func:`_read_task_gate_rows` and
    :func:`_read_task_binding_rows`: the third impure input the derived-closure
    decision needs, read the same way and for the same reason -- so a caller
    mid-transaction can ask without opening a second connection. ``task_id`` is
    the persisted ``tasks.id``, not an ``order_num``. None means no such row.
    """
    row = con.execute(
        "SELECT status FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        return None
    return row["status"] or "pending"


def _read_task_close_override_provenance(
    con: sqlite3.Connection, task_id: int
) -> tuple[int | None, int | None]:
    """Return current override and divergence event ids for one task."""
    row = con.execute(
        "SELECT close_override_event_id, close_override_divergence_event_id "
        "FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        return None, None
    return row["close_override_event_id"], row["close_override_divergence_event_id"]


def _apply_derived_task_closure(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    *,
    gate_rows: list[dict],
    binding_rows: list[dict],
    task_status: str | None,
    close_override_event_id: int | None,
    close_override_divergence_event_id: int | None,
    db_path: Path | None,
) -> dict:
    """Perform whatever a freshly recorded gate verdict implies for the task.

    The impure half of ``gaia.state.task_closure_derivation``: it resolves the
    caller's dispatch identity, hands the pure decision its three inputs, and --
    when an act follows -- performs it through :func:`set_task_status`.

    THROUGH THE SINGLE WRITER, WITH NO PRIVILEGE. The transition goes through the
    same function and therefore the same guard a manual close goes through; no
    override travels with it. A derived close satisfies that guard the way it is
    meant to be satisfied -- by evidence -- because the only cell that produces
    one is the cell where every gate passed, which is the condition's first
    disjunct. A derived reopen normally withdraws the assertion, but a current
    manual-close provenance marker preserves ``done`` and records one divergence
    for that closure epoch instead.

    BEST EFFORT, AND REPORTED RATHER THAN RAISED. By the time this runs the gate
    verdict is committed, and the verdict is what the caller asked to record. So
    a failure is returned in the result (action ``DERIVED_CLOSURE_ERROR_ACTION``,
    with the exception text) instead of propagating: raising here would report a
    recorded verdict as a failed command and invite the operator to re-issue a
    write that already landed. Nothing is lost by not raising -- the evidence is
    on the gates, so the task remains closable by its own approving verdict at
    any later moment.

    THE GUARANTEE IS ABOUT THE MOMENT, NOT ABOUT ONE STATEMENT, so the guard
    spans the WHOLE body: the deferred imports, the identity resolution, the pure
    decision, and the transition alike. Everything here runs after a commit the
    caller already owns, and the reason none of it may propagate is that
    position -- not which of the steps happens to be fallible today. Guarding
    only the write would leave the promise wider than the protection: the pure
    half documents "never raises" and an ``ImportError`` needs no impurity at
    all, so a reader trusting the docstring would be trusting coverage the
    ``try`` did not give. ``outcome`` is therefore built incrementally and starts
    at the error action, so a failure at any point still returns the key set the
    success path returns.

    Note the deliberate asymmetry with ``write_task_close_override_event``, which
    is NOT best-effort and precedes its mutation: that record is the
    JUSTIFICATION for a state change and must not be missing from one that
    happened. This is a CONSEQUENCE of a state change that already happened, and
    a missing consequence leaves the substrate consistent, merely un-advanced.
    """
    outcome: dict = {
        "action": DERIVED_CLOSURE_ERROR_ACTION,
        "why": "the derivation did not reach a decision",
        "gate_count": None,
        "verdict_approving": None,
    }

    try:
        from gaia.state.task_closure import derive_gate_verdict
        from gaia.state.task_closure_derivation import decide_derived_closure
        from gaia.state.task_closure_event import resolve_actor
        from gaia.state.task_closure_identity import (
            classify_producer_standing,
            producer_agent_names,
        )

        caller_agent = resolve_actor(dispatch_agent_from_env())
        verdict = derive_gate_verdict(gate_rows)
        outcome["gate_count"] = verdict.gate_count
        outcome["verdict_approving"] = verdict.approving

        decision = decide_derived_closure(
            verdict=verdict,
            task_status=task_status,
            standing=classify_producer_standing(
                caller_agent=caller_agent,
                producer_agents=producer_agent_names(binding_rows),
            ),
        )
        outcome["action"] = decision.action.value
        outcome["why"] = decision.why
        if decision.target_status is None:
            return outcome

        if decision.action.value == "reopen" and close_override_event_id is not None:
            divergence_event_id = write_task_close_override_divergence_event(
                workspace,
                brief_name,
                task_order_num,
                override_event_id=close_override_event_id,
                actor=caller_agent,
                details={
                    "gate_count": verdict.gate_count,
                    "gate_status_counts": dict(verdict.status_counts),
                    "verdict_reasons": list(verdict.reasons),
                },
                db_path=db_path,
            )
            outcome["action"] = "override_preserved"
            outcome["override_event_id"] = close_override_event_id
            outcome["divergence_event_id"] = divergence_event_id
            outcome["divergence_preexisting"] = (
                close_override_divergence_event_id == divergence_event_id
            )
            return outcome

        transition = set_task_status(
            workspace,
            brief_name,
            task_order_num,
            decision.target_status,
            db_path=db_path,
        )
    except Exception as exc:
        # Whatever the derivation had already decided is what it intended; a
        # failure landing before any decision has only the derivation itself to
        # name, and says so rather than reporting an intent it never formed.
        decided = outcome["action"]
        outcome["intended_action"] = (
            "derivation" if decided == DERIVED_CLOSURE_ERROR_ACTION else decided
        )
        outcome["action"] = DERIVED_CLOSURE_ERROR_ACTION
        outcome["error"] = f"{type(exc).__name__}: {exc}"
        return outcome

    outcome["task_action"] = transition.get("action")
    outcome["old_status"] = transition.get("old_status")
    outcome["new_status"] = transition.get("new_status")
    return outcome


def set_gate_status(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    gate_id: int,
    status: str,
    *,
    cause: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Set the ``status`` of the task_gates row ``gate_id`` on the task at
    ``task_order_num``, then apply whatever that verdict implies for the task.

    ``cause`` (from ``gaia.state.VALID_GATE_FAIL_CAUSES``) is accepted only
    with 'fail'. `gaia task gate set-status ... fail` requires it
    (``--cause``); this writer itself accepts a causeless fail. Every call
    records a fresh verdict, so it clears the gate's stale mark.

    Write surface for `gaia task gate set-status`: the only
    way to move task_gates.status off its pending INSERT-time value. ``status``
    is enforced against
    ``gaia.state.VALID_GATE_STATUSES`` ('pending' / 'pass' / 'fail') by
    ``_assert_valid_gate_status``, ahead of the DB CHECK on the column.

    THE VERDICT CARRIES THE TASK WITH IT. Once the gate row is committed, the
    task's own status either still follows from its gates or no longer does, and
    :func:`_apply_derived_task_closure` applies the difference: a pending task
    whose every gate now passes is closed with no manual step, and a closed task
    whose gates no longer all pass is reopened unless its current closure carries
    a human override. That override is preserved and one typed divergence is
    recorded for its closure epoch. State transitions go through
    :func:`set_task_status`, the single writer, with the same guard in front of
    them -- there is no second writer and no privileged path. What was decided
    is reported under :data:`DERIVED_CLOSURE_RESULT_KEY`, always present, so the
    caller can say what happened to the task as well as to the gate.

    THIS SEAM CARRIES THE TASK'S IDENTITY IN ITS OWN ARGUMENTS, which is why the
    derivation hangs here rather than off the verifier's own turn-closing step:
    the task is named by ``brief_name`` + ``task_order_num`` before any lookup,
    and the sibling gates are readable on the connection already open.

    WHY THE DERIVATION IS PLACED AFTER THE COMMIT. The verdict is what the caller
    asked to record, and it must survive whatever the derivation does or fails to
    do. The gate write commits first and the derivation runs against a closed
    transaction, so no outcome of it can roll back, alter, or withhold the verdict
    that has already landed.

    Raises ValueError on missing brief/plan/task, when ``gate_id`` does not
    belong to that task, or when ``status`` is out of vocabulary. A failure of
    the derivation -- anywhere in it, from resolving who is calling to the
    transition it implies -- does NOT raise, it is reported under
    :data:`DERIVED_CLOSURE_RESULT_KEY`; see :func:`_apply_derived_task_closure`.
    """
    from gaia.state.permissions import _assert_dispatch_can_advance_state
    _assert_dispatch_can_advance_state("tasks")
    _assert_valid_gate_status(status)
    from gaia.state import VALID_GATE_FAIL_CAUSES

    if cause is not None and cause not in VALID_GATE_FAIL_CAUSES:
        raise ValueError(
            f"a gate failure cause must be one of {list(VALID_GATE_FAIL_CAUSES)}; "
            f"got {cause!r}"
        )
    if status != "fail" and cause is not None:
        raise ValueError(f"a cause is recorded only with 'fail', not with {status!r}")

    con = _connect(db_path)
    try:
        task_id = _resolve_task_id_by_order(
            con, workspace, brief_name, task_order_num
        )
        gate_row = con.execute(
            "SELECT status FROM task_gates WHERE id = ? AND task_id = ?",
            (gate_id, task_id),
        ).fetchone()
        if gate_row is None:
            raise ValueError(
                f"gate id={gate_id} not found on task order_num={task_order_num} "
                f"in plan for brief '{brief_name}'"
            )
        old_status = gate_row["status"]

        con.execute(
            "UPDATE task_gates SET status = ?, fail_cause = ?, "
            "stale_at = NULL, stale_reason = NULL WHERE id = ? AND task_id = ?",
            (status, cause, gate_id, task_id),
        )
        con.commit()
    finally:
        con.close()

    result = {
        "status": "applied",
        "action": "status_updated",
        "brief_name": brief_name,
        "task_order_num": task_order_num,
        "gate_id": gate_id,
        "old_status": old_status,
        "new_status": status,
        "fail_cause": cause,
    }
    result[DERIVED_CLOSURE_RESULT_KEY] = _rederive_task_closure(
        workspace, brief_name, task_order_num, task_id, db_path=db_path
    )
    return result


def _rederive_task_closure(
    workspace: str,
    brief_name: str,
    task_order_num: int,
    task_id: int,
    *,
    db_path: Path | None,
) -> dict:
    """Read the derivation's inputs for one task and apply the derived closure.

    The inputs are read on a connection closed before the transition opens its
    own, rather than nesting a writer's connection inside a still-open read.
    Best effort like :func:`_apply_derived_task_closure`: the change that
    prompted it is already committed.
    """
    con = _connect(db_path)
    try:
        gate_rows = _read_task_gate_rows(con, task_id)
        binding_rows = _read_task_binding_rows(con, task_id)
        task_status = _read_task_status(con, task_id)
        (
            close_override_event_id,
            close_override_divergence_event_id,
        ) = _read_task_close_override_provenance(con, task_id)
    finally:
        con.close()

    return _apply_derived_task_closure(
        workspace,
        brief_name,
        task_order_num,
        gate_rows=gate_rows,
        binding_rows=binding_rows,
        task_status=task_status,
        close_override_event_id=close_override_event_id,
        close_override_divergence_event_id=close_override_divergence_event_id,
        db_path=db_path,
    )


# ---------------------------------------------------------------------------
# Public API: wipe_workspace
# ---------------------------------------------------------------------------

def _reinsert_row(con: sqlite3.Connection, table: str, row: sqlite3.Row) -> None:
    """Re-INSERT a captured ``sqlite3.Row`` back into ``table`` verbatim.

    Column list is derived from the row's own keys, so the helper survives
    schema evolution without hard-coding column names. Used by
    :func:`wipe_workspace` to restore memory / memory_links / the workspaces row
    after a CASCADE wipe.
    """
    cols = list(row.keys())
    placeholders = ", ".join("?" for _ in cols)
    col_list = ", ".join(cols)
    con.execute(
        f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})",
        tuple(row[c] for c in cols),
    )


def wipe_workspace(
    workspace: str,
    *,
    preserve_memory: bool = True,
    db_path: Path | None = None,
) -> None:
    """Delete the workspaces row for `workspace`. FK CASCADE removes all
    child rows (projects, apps, integrations, etc.) automatically.

    Memory preservation
    -------------------------------------------
    ``memory`` and ``memory_links`` are FK'd to ``workspaces`` with ON DELETE
    CASCADE, so a plain workspace delete destroys all curated memory for the
    workspace. This function decouples memory from the CASCADE at the app layer.

    With ``preserve_memory=True`` (the DEFAULT): inside a single transaction the
    memory rows, memory_links rows, and the workspaces row itself are captured
    BEFORE the delete; the CASCADE then fires as normal; and the workspaces row
    (with its identity / created_at / status preserved) plus every memory /
    memory_links row is re-inserted. Net effect: projects and all scannable
    children are cleared (what a re-scan wants), while curated memory survives
    untouched. The ``memory_ai`` insert trigger keeps the FTS mirror consistent.

    ``preserve_memory=False`` lets the full CASCADE destroy the memory. It is
    for explicit human curation, e.g. ``gaia context wipe --purge-memory``
    behind its confirmation prompt.
    """
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            if preserve_memory:
                ws_row = con.execute(
                    "SELECT * FROM workspaces WHERE name = ?", (workspace,)
                ).fetchone()
                mem_rows = con.execute(
                    "SELECT * FROM memory WHERE workspace = ?", (workspace,)
                ).fetchall()
                link_rows = con.execute(
                    "SELECT * FROM memory_links WHERE workspace = ?", (workspace,)
                ).fetchall()

                con.execute("DELETE FROM workspaces WHERE name = ?", (workspace,))

                # Restore the workspaces row (only when it existed) so the FK
                # target for the re-inserted memory is present again, then the
                # memory + links. If the workspace had no row, there was nothing
                # to preserve and the delete was a no-op.
                if ws_row is not None:
                    _reinsert_row(con, "workspaces", ws_row)
                    for r in mem_rows:
                        _reinsert_row(con, "memory", r)
                    for r in link_rows:
                        _reinsert_row(con, "memory_links", r)
            else:
                con.execute("DELETE FROM workspaces WHERE name = ?", (workspace,))
            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()


def prune_empty_workspaces(
    *,
    apply: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Identify -- and optionally delete -- PHANTOM workspaces: rows in
    ``workspaces`` that carry ZERO ``projects`` rows (of any status).

    Governance (never delete curated content blindly)
    --------------------------------------------------
    A zero-project workspace is deleted ONLY when it also holds NO curated
    collateral: no live ``memory`` (``deleted_at IS NULL``), no
    ``project_context_contracts`` rows, and no ``briefs`` rows. When ANY of
    those is present the workspace is HELD -- reported, never deleted -- because
    the ``workspaces`` FK cascades ON DELETE and would destroy that curated
    content. A workspace with a declared ``root_path``, a retired status or a
    ``workspace_aliases`` entry is HELD as well. Such a workspace needs a human
    decision (relocate the memory/PCC to its canonical workspace first, via
    ``gaia context move-memory`` / ``move-contracts``), which is out of scope
    for an automatic prune.

    This is a READ on ``apply=False`` (the default): it computes and returns the
    plan without mutating. On ``apply=True`` it deletes the confirmed-empty
    rows inside one transaction (CASCADE removes any stray non-curated children)
    and returns what it did.

    Returns a dict::

        {
          "mode": "apply" | "dry-run",
          "pruned":  [<workspace>, ...],          # deleted (apply) / would-delete
          "held":    [{"workspace", "projects", "memory", "pcc", "briefs",
                       "reason"}, ...],            # zero-project but curated
          "scanned": <int>,                        # workspaces examined
        }
    """
    con = _connect(db_path)
    try:
        ws_rows = con.execute(
            "SELECT w.name, w.status, w.root_path, "
            "EXISTS (SELECT 1 FROM workspace_aliases a WHERE a.alias = w.name) AS aliased "
            "FROM workspaces w ORDER BY w.name"
        ).fetchall()
        ws_names = [r["name"] for r in ws_rows]

        prunable: list[str] = []
        held: list[dict] = []
        for row in ws_rows:
            ws = row["name"]
            proj = con.execute(
                "SELECT COUNT(*) FROM projects WHERE workspace = ?", (ws,)
            ).fetchone()[0]
            if proj != 0:
                continue  # not a phantom -- it has projects
            mem = con.execute(
                "SELECT COUNT(*) FROM memory WHERE workspace = ? AND deleted_at IS NULL",
                (ws,),
            ).fetchone()[0]
            pcc = con.execute(
                "SELECT COUNT(*) FROM project_context_contracts WHERE workspace = ?",
                (ws,),
            ).fetchone()[0]
            briefs = con.execute(
                "SELECT COUNT(*) FROM briefs WHERE workspace = ?", (ws,)
            ).fetchone()[0]

            # A declared root, a retire alias and the retired status each mean
            # the row is meant to stay; deleting it cascades away its history.
            if row["root_path"] or row["status"] == "retired" or row["aliased"]:
                kept = "declared" if row["root_path"] else "retired"
                held.append({
                    "workspace": ws, "projects": 0, "memory": mem, "pcc": pcc,
                    "briefs": briefs,
                    "reason": f"workspace {ws!r} is {kept}; NOT pruned -- its history stays",
                })
            elif mem or pcc or briefs:
                held.append({
                    "workspace": ws,
                    "projects": 0,
                    "memory": mem,
                    "pcc": pcc,
                    "briefs": briefs,
                    "reason": (
                        f"workspace {ws!r} has 0 projects but holds curated "
                        f"collateral (memory={mem}, pcc={pcc}, briefs={briefs}); "
                        f"NOT pruned -- relocate its curated content first "
                        f"(gaia context move-memory / move-contracts) or wipe "
                        f"it explicitly."
                    ),
                })
            else:
                prunable.append(ws)

        if apply and prunable:
            con.execute("BEGIN")
            try:
                for ws in prunable:
                    con.execute("DELETE FROM workspaces WHERE name = ?", (ws,))
                con.commit()
            except Exception:
                con.rollback()
                raise

        return {
            "mode": "apply" if apply else "dry-run",
            "pruned": prunable,
            "held": held,
            "scanned": len(ws_names),
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Surgical reconciliation helpers
# ---------------------------------------------------------------------------
#
# `gaia scan` reconciles the `projects` table workspace-by-workspace: it
# upserts the repos it finds under the SCANNED workspace and prunes
# (mark_missing_in / delete_missing_in) only WITHIN that same workspace, so a
# stale row with project_identity=NULL under another workspace is neither
# collapsed (the identity-collapse path in upsert_project only fires for a
# non-null identity) nor pruned.
#
# wipe_workspace is too blunt for a LIVE workspace: it CASCADE-deletes the
# workspaces row and EVERY child (projects, memory, briefs, episodes, PCC).
# relocate_contracts and relocate_memory below re-key rows between workspaces
# without destroying collateral; `mark_missing_in` (soft-delete, scanner-owned)
# and `resolve_move_candidate` (re-key or tombstone) change a project row's
# lifecycle without deleting it.
# ---------------------------------------------------------------------------


def relocate_contracts(
    from_workspace: str,
    to_workspace: str,
    contracts: Sequence[str],
    *,
    on_conflict: str = "error",
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Re-key ``project_context_contracts`` rows from one workspace to another.

    `gaia scan` populates the raw ``projects`` index, and its promotion stage
    (``tools/scan/promote.py::promote_workspace``) writes only scan-owned
    fields of ``project_context_contracts``, never the ``workspace`` PK column.
    A contract keyed to the wrong workspace is therefore corrected only by
    moving the row. This re-keys the named
    contracts by UPDATEing the ``workspace`` PK column IN PLACE -- payload,
    metadata and updated_at are preserved, and the ``trg_pcc_history`` AFTER
    UPDATE trigger records the move in project_context_contracts_history.

    ``to_workspace`` must satisfy the FK to workspaces(name); it is created via
    :func:`_ensure_workspace_row` when absent. The PK is
    (workspace, contract_name), so if (to_workspace, contract) ALREADY exists
    ``on_conflict`` decides:

        'error'     -- raise ValueError, move nothing (default; never clobber)
        'skip'      -- leave both rows; report the contract under 'skipped'
        'overwrite' -- delete the target row first, then move the source row

    Idempotent: a contract already absent from ``from_workspace`` is reported
    under 'missing' and is a no-op, so re-running after a partial apply is safe.

    Args:
        from_workspace: Source workspace (current, wrong key).
        to_workspace: Destination workspace (correct key).
        contracts: Contract names to move (project_context_contracts.contract_name).
        on_conflict: 'error' | 'skip' | 'overwrite' (see above).
        dry_run: When True, mutate nothing; report the classification only.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"|"preview", "from": ..., "to": ...,
         "moved": [...], "skipped": [...], "missing": [...], "overwritten": [...]}.

    Raises:
        ValueError: on invalid on_conflict, empty contracts, from==to, or an
            unresolved PK conflict when on_conflict='error'.
    """
    if on_conflict not in ("error", "skip", "overwrite"):
        raise ValueError(
            f"relocate_contracts: invalid on_conflict {on_conflict!r}; "
            f"must be 'error', 'skip', or 'overwrite'"
        )
    contract_list = list(contracts)
    if not contract_list:
        raise ValueError("relocate_contracts: at least one contract is required")
    if from_workspace == to_workspace:
        raise ValueError(
            "relocate_contracts: from_workspace and to_workspace are identical"
        )

    moved: list[str] = []
    skipped: list[str] = []
    missing: list[str] = []
    overwritten: list[str] = []

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            if not dry_run:
                _ensure_workspace_row(con, to_workspace)

            for name in contract_list:
                src = con.execute(
                    "SELECT 1 FROM project_context_contracts "
                    "WHERE workspace = ? AND contract_name = ?",
                    (from_workspace, name),
                ).fetchone()
                if src is None:
                    missing.append(name)
                    continue

                dst = con.execute(
                    "SELECT 1 FROM project_context_contracts "
                    "WHERE workspace = ? AND contract_name = ?",
                    (to_workspace, name),
                ).fetchone()
                if dst is not None:
                    if on_conflict == "error":
                        raise ValueError(
                            f"relocate_contracts: target already has contract "
                            f"{name!r} under workspace {to_workspace!r} "
                            f"(on_conflict='error')"
                        )
                    if on_conflict == "skip":
                        skipped.append(name)
                        continue
                    # overwrite
                    if not dry_run:
                        con.execute(
                            "DELETE FROM project_context_contracts "
                            "WHERE workspace = ? AND contract_name = ?",
                            (to_workspace, name),
                        )
                    overwritten.append(name)

                if not dry_run:
                    con.execute(
                        "UPDATE project_context_contracts SET workspace = ? "
                        "WHERE workspace = ? AND contract_name = ?",
                        (to_workspace, from_workspace, name),
                    )
                moved.append(name)

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()

    return {
        "status": "preview" if dry_run else "applied",
        "from": from_workspace,
        "to": to_workspace,
        "moved": moved,
        "skipped": skipped,
        "missing": missing,
        "overwritten": overwritten,
    }


def relocate_memory(
    from_workspace: str,
    to_workspace: str,
    names: Sequence[str],
    *,
    on_conflict: str = "error",
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Re-key curated ``memory`` rows (and their intra-set ``memory_links``)
    between workspaces -- the mirror of :func:`relocate_contracts` for the
    curated memory table.

    `gaia scan` never touches ``memory``, so a memory row written under the
    wrong workspace can only be corrected by moving the row. This re-keys the
    named rows by UPDATEing the
    ``workspace`` PK column IN PLACE: every other column (type, description,
    body, origin_session_id, updated_at, class, status) is preserved untouched,
    and the ``memory_au`` AFTER UPDATE trigger keeps the ``memory_fts`` mirror
    in sync (workspace is an FTS column, so the mirror row is rewritten).

    memory_links follow the notes: a link under ``from_workspace`` whose BOTH
    endpoints are in the moved set is re-keyed to ``to_workspace`` (the edge
    travels with the pair). A link with only ONE endpoint in the moved set is
    DELETED and reported under 'partial_links'; both endpoint rows survive
    untouched.

    Provenance: the workspace re-key UPDATE fires the
    ``trg_memory_history`` trigger, which records before_workspace ->
    after_workspace for each moved row -- the origin of every move is preserved
    in ``memory_history`` automatically, no explicit trace-write needed.

    ``to_workspace`` must satisfy the FK to workspaces(name); it is created via
    :func:`_ensure_workspace_row` when absent. PK is (workspace, name); on a
    (to_workspace, name) collision ``on_conflict`` decides:

        'error'     -- raise ValueError, move nothing (default; never clobber)
        'skip'      -- leave both rows; report the name under 'skipped'
        'overwrite' -- delete the target row first, then move the source row

    Idempotent: a name already absent from ``from_workspace`` is reported under
    'missing' and is a no-op, so re-running after a partial apply is safe.

    Subject to the curated-memory write guard
    (:func:`_assert_dispatch_can_write_memory`): like every other memory
    mutator, this refuses writes from a NON-curator subagent dispatch. Run it
    from a human shell or the orchestrator/operator context.

    Returns:
        {"status": "applied"|"preview", "from": ..., "to": ...,
         "moved": [...], "skipped": [...], "missing": [...],
         "overwritten": [...],
         "links_moved": [{"src","dst","kind"}...],
         "partial_links": [{"src","dst","kind"}...]}.

    Raises:
        ValueError: invalid on_conflict, empty names, from==to, or an
            unresolved PK conflict when on_conflict='error'.
        MemoryHostScopeError: a named row is host-scoped (its ``initiative``
            is in :data:`HOST_SCOPED_INITIATIVES`) and ``to_workspace`` is not
            :data:`HOST_WORKSPACE`. Moving a host-scoped row INTO the sentinel
            is always allowed, whatever ``from_workspace`` is.
        MemoryUserScopeError: a non-user row targets :data:`USER_WORKSPACE`,
            or a row is moved OUT of it.
        MemoryWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
    """
    _assert_dispatch_can_write_memory()

    if on_conflict not in ("error", "skip", "overwrite"):
        raise ValueError(
            f"relocate_memory: invalid on_conflict {on_conflict!r}; "
            f"must be 'error', 'skip', or 'overwrite'"
        )
    name_list = list(names)
    if not name_list:
        raise ValueError("relocate_memory: at least one name is required")
    if from_workspace == to_workspace:
        raise ValueError(
            "relocate_memory: from_workspace and to_workspace are identical"
        )

    moved: list[str] = []
    skipped: list[str] = []
    missing: list[str] = []
    overwritten: list[str] = []
    links_moved: list[dict] = []
    partial_links: list[dict] = []

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            if not dry_run:
                _ensure_workspace_row(con, to_workspace)

            for name in name_list:
                src = con.execute(
                    "SELECT initiative, type FROM memory "
                    "WHERE workspace = ? AND name = ?",
                    (from_workspace, name),
                ).fetchone()
                if src is None:
                    missing.append(name)
                    continue

                if ((to_workspace == USER_WORKSPACE and src["type"] != "user")
                        or from_workspace == USER_WORKSPACE):
                    raise MemoryUserScopeError(
                        f"relocate_memory: {name!r} (type={src['type']!r}) "
                        f"cannot move {from_workspace!r} -> {to_workspace!r}; "
                        f"the user scope {USER_WORKSPACE!r} holds exactly the "
                        f"type='user' rows and they never leave it",
                        code="user_scope_move",
                    )

                if (to_workspace != HOST_WORKSPACE
                        and src["initiative"] in HOST_SCOPED_INITIATIVES):
                    raise MemoryHostScopeError(
                        f"relocate_memory: {name!r} is host-scoped "
                        f"(initiative={src['initiative']!r}) and cannot move "
                        f"to workspace {to_workspace!r}; host-scoped memory "
                        f"only relocates into {HOST_WORKSPACE!r}"
                    )

                dst = con.execute(
                    "SELECT 1 FROM memory WHERE workspace = ? AND name = ?",
                    (to_workspace, name),
                ).fetchone()
                if dst is not None:
                    if on_conflict == "error":
                        raise ValueError(
                            f"relocate_memory: target already has memory "
                            f"{name!r} under workspace {to_workspace!r} "
                            f"(on_conflict='error')"
                        )
                    if on_conflict == "skip":
                        skipped.append(name)
                        continue
                    # overwrite: drop the target row first (memory_ad keeps FTS
                    # in sync); its own links under `to` are left as-is.
                    if not dry_run:
                        con.execute(
                            "DELETE FROM memory WHERE workspace = ? AND name = ?",
                            (to_workspace, name),
                        )
                    overwritten.append(name)

                if not dry_run:
                    con.execute(
                        "UPDATE memory SET workspace = ? "
                        "WHERE workspace = ? AND name = ?",
                        (to_workspace, from_workspace, name),
                    )
                moved.append(name)

            # Re-key links that live entirely within the moved set.
            moved_set = set(moved)
            if moved_set:
                link_rows = con.execute(
                    "SELECT src_name, dst_name, kind FROM memory_links "
                    "WHERE workspace = ?",
                    (from_workspace,),
                ).fetchall()
                for lr in link_rows:
                    src_in = lr["src_name"] in moved_set
                    dst_in = lr["dst_name"] in moved_set
                    if not (src_in or dst_in):
                        continue
                    entry = {
                        "src": lr["src_name"],
                        "dst": lr["dst_name"],
                        "kind": lr["kind"],
                    }
                    if src_in and dst_in:
                        if not dry_run:
                            con.execute(
                                "UPDATE memory_links SET workspace = ? "
                                "WHERE workspace = ? AND src_name = ? "
                                "AND dst_name = ? AND kind = ?",
                                (to_workspace, from_workspace,
                                 lr["src_name"], lr["dst_name"], lr["kind"]),
                            )
                        links_moved.append(entry)
                    else:
                        # Only one endpoint moved: the edge is deleted and
                        # reported under 'partial_links'. Both memory rows
                        # survive untouched.
                        if not dry_run:
                            con.execute(
                                "DELETE FROM memory_links "
                                "WHERE workspace = ? AND src_name = ? "
                                "AND dst_name = ? AND kind = ?",
                                (from_workspace, lr["src_name"],
                                 lr["dst_name"], lr["kind"]),
                            )
                        partial_links.append(entry)

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()

    return {
        "status": "preview" if dry_run else "applied",
        "from": from_workspace,
        "to": to_workspace,
        "moved": moved,
        "skipped": skipped,
        "missing": missing,
        "overwritten": overwritten,
        "links_moved": links_moved,
        "partial_links": partial_links,
    }


# ---------------------------------------------------------------------------
# Move-candidate adjudication (superseded_by write / re-key).
#
# `gaia scan` only DETECTS and REPORTS a move -- it pairs a project that
# vanished from one workspace 1:1 (by normalized remote) with a project that
# appeared in another, and emits a `move_candidate`. It never mutates the
# lineage. A human then adjudicates each candidate; `resolve_move_candidate`
# below is the write path that EXECUTES an adjudicated 'movido' decision.
#
# Post-scan, a detected move leaves TWO rows in `projects`:
#   * the OLD row (the `from` side): now status='missing' (soft-deleted by the
#     reconcile pass), still carrying the pre-move project_identity and any
#     agent-owned `description`.
#   * the NEW row (the `to` side): freshly upserted, status='active', carrying
#     a DIFFERENT project_identity. A repo with a remote keeps its identity
#     when it moves, so its row follows it and no candidate arises; the pair
#     appears for a repo without a remote (its git-common-dir moved). This is
#     the successor.
#
# The 'movido' adjudication links the two WITHOUT ever hard-deleting either:
#   * When the successor row ALREADY exists (the realistic post-scan state, and
#     the only state a move_candidate is ever emitted from): the old row is
#     tombstoned (status='missing') and its `superseded_by` column is set to the
#     successor's project_identity -- the forward link that records "this row's
#     project moved to the row bearing identity X". Both rows survive; the
#     successor stays the active canonical at the new (workspace, name). A
#     merge/re-key of the old row ONTO the successor slot is impossible without
#     destroying the successor row (a hard delete), which the no-hard-delete
#     principle forbids -- so the link, not a key rewrite, is the mechanism.
#   * When the successor row does NOT exist (defensive path, e.g. adjudicating
#     from a cross-DB or dry-run report where the new location was never
#     scanned into its own row): the OLD row is RE-KEYED in place -- its
#     (workspace, name) is updated to the successor location and status flipped
#     back to 'active'. The row (identity, description, remote) travels intact;
#     the re-key preserves the data.
#
# Agent-authored collateral (curated `memory`, `project_context_contracts`) is
# NEVER auto-moved here -- it is only PROPOSED. The human relocates it
# deliberately via `gaia context move-memory` / `move-contracts` once the move
# is confirmed. This function touches only the `projects` lineage.
#
# 'duplicado' / 'worktree' decisions are a structural no-op: both rows are
# legitimately independent and are left exactly as they are (see the CLI
# `--decision` handling; this writer is only invoked for 'movido').
# ---------------------------------------------------------------------------

def _project_child_fk_tables(con: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """Discover every table FK'd to ``projects(workspace, name)``.

    Derived from the live schema via ``PRAGMA foreign_key_list`` rather than
    hard-coded, so a future child table (a new scanner-owned facet) is picked
    up automatically instead of silently bypassing the re-key below.

    Returns:
        List of (table, workspace_column, project_column) tuples -- the two
        columns in ``table`` that together form the FK to
        ``projects(workspace, name)``.
    """
    tables = [
        row["name"]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    ]
    child_fks: list[tuple[str, str, str]] = []
    for table in tables:
        if table == "projects":
            continue
        fk_rows = con.execute(f"PRAGMA foreign_key_list({table})").fetchall()
        by_id: dict[int, list[sqlite3.Row]] = {}
        for fk_row in fk_rows:
            if fk_row["table"] != "projects":
                continue
            by_id.setdefault(fk_row["id"], []).append(fk_row)
        for fk_group in by_id.values():
            to_from = {row["to"]: row["from"] for row in fk_group}
            if "name" in to_from and "workspace" in to_from:
                child_fks.append((table, to_from["workspace"], to_from["name"]))
    return child_fks


def resolve_move_candidate(
    from_workspace: str,
    from_name: str,
    to_workspace: str,
    to_name: str,
    *,
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict:
    """Execute a 'movido' adjudication of a move_candidate.

    Links the OLD (``from``) project row to its successor (``to``) without ever
    hard-deleting a row. Two branches (see the module comment above):

      * successor row EXISTS  -> tombstone the old row (status='missing') and
        write ``superseded_by`` = successor.project_identity on it. Both rows
        survive; the successor stays the active canonical. action='superseded'.
      * successor row ABSENT  -> re-key the old row in place: update its
        (workspace, name) to the successor location, flip status back to
        'active', clear missing_since. The row's data travels intact.
        action='rekeyed'. Every scanner-owned child table FK'd to
        ``projects(workspace, name)`` (``project_facets``, ``apps``,
        ``libraries``, ``services``, ``features``, ``tf_modules``, ``tf_live``,
        ``releases``, ``workloads``, ``clusters_defined``) is re-keyed in the
        same transaction, under ``PRAGMA defer_foreign_keys = ON`` -- neither
        parent-first nor child-first order satisfies the FK mid-transaction
        (the row not yet updated points at a key that does not exist), so
        enforcement is deferred to COMMIT, when the whole set is consistent.

    Curated memory / PCC are NOT moved here -- they are proposed for a separate
    `move-memory` / `move-contracts` step. This function only touches the
    `projects` lineage.

    Args:
        from_workspace: Old row workspace (move_candidate ``from.workspace``).
        from_name: Old row name (move_candidate ``from.project``).
        to_workspace: Successor workspace (move_candidate ``to.workspace``).
        to_name: Successor name (move_candidate ``to.project``).
        dry_run: When True, mutate nothing; report the branch + successor
            identity that WOULD be written.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"|"preview", "action": "superseded"|"rekeyed",
         "from": {"workspace","name"}, "to": {"workspace","name"},
         "superseded_by": <successor project_identity or None>,
         "proposed_relocations": {"memory": <n>, "contracts": <n>},
         "children_migrated": {<table>: <row count re-keyed>, ...}}.
         ``children_migrated`` is empty for the 'superseded' action (children
         stay on the surviving successor row; nothing to migrate) and for a
         childless 'rekeyed' row (migrating zero children is a no-op).

    Raises:
        ValueError: when the old row does not exist, or from == to.
    """
    if not from_workspace or not from_name:
        raise ValueError("resolve_move_candidate: from_workspace and from_name are required")
    if not to_workspace or not to_name:
        raise ValueError("resolve_move_candidate: to_workspace and to_name are required")
    if (from_workspace, from_name) == (to_workspace, to_name):
        raise ValueError(
            "resolve_move_candidate: from and to are identical -- nothing to resolve"
        )

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            old = con.execute(
                "SELECT workspace, name, project_identity, status "
                "FROM projects WHERE workspace = ? AND name = ?",
                (from_workspace, from_name),
            ).fetchone()
            if old is None:
                raise ValueError(
                    f"resolve_move_candidate: old row "
                    f"({from_workspace!r}, {from_name!r}) not found"
                )

            successor = con.execute(
                "SELECT workspace, name, project_identity, status "
                "FROM projects WHERE workspace = ? AND name = ?",
                (to_workspace, to_name),
            ).fetchone()

            # Count agent-authored collateral still keyed to the OLD workspace,
            # so the caller can PROPOSE (never auto-execute) its relocation.
            proposed_memory = con.execute(
                "SELECT COUNT(*) FROM memory WHERE workspace = ? "
                "AND deleted_at IS NULL",
                (from_workspace,),
            ).fetchone()[0]
            proposed_contracts = con.execute(
                "SELECT COUNT(*) FROM project_context_contracts WHERE workspace = ?",
                (from_workspace,),
            ).fetchone()[0]

            now = _now_iso()

            if successor is not None:
                # Realistic post-scan state: two rows. Tombstone the old row and
                # link it forward to the successor identity. Never hard-delete.
                action = "superseded"
                superseded_by = successor["project_identity"]
                if not dry_run:
                    con.execute(
                        "UPDATE projects SET status = 'missing', "
                        "missing_since = COALESCE(missing_since, ?), "
                        "superseded_by = ? "
                        "WHERE workspace = ? AND name = ?",
                        (now, superseded_by, from_workspace, from_name),
                    )
                    # Ensure the successor is the active canonical row.
                    con.execute(
                        "UPDATE projects SET status = 'active', missing_since = NULL "
                        "WHERE workspace = ? AND name = ?",
                        (to_workspace, to_name),
                    )
                children_migrated: dict[str, int] = {}
            else:
                # Successor slot is free: re-key the old row in place. The row's
                # identity + description + remote travel with it (data preserved).
                action = "rekeyed"
                superseded_by = old["project_identity"]
                children_migrated = {}
                if not dry_run:
                    # Deferred FK enforcement: neither migrating the children
                    # first (they would momentarily point at a parent key that
                    # no longer exists once renamed) nor the parent first
                    # (children still point at the OLD key, now orphaned)
                    # satisfies `FOREIGN KEY ... ON DELETE CASCADE` mid-flight
                    # -- these FKs have no ON UPDATE clause. Deferring checks
                    # to COMMIT lets both writes land before enforcement runs.
                    con.execute("PRAGMA defer_foreign_keys = ON")
                    for table, ws_col, proj_col in _project_child_fk_tables(con):
                        cur = con.execute(
                            f"UPDATE {table} SET {ws_col} = ?, {proj_col} = ? "
                            f"WHERE {ws_col} = ? AND {proj_col} = ?",
                            (to_workspace, to_name, from_workspace, from_name),
                        )
                        if cur.rowcount:
                            children_migrated[table] = cur.rowcount
                    con.execute(
                        "UPDATE projects SET workspace = ?, name = ?, "
                        "status = 'active', missing_since = NULL "
                        "WHERE workspace = ? AND name = ?",
                        (to_workspace, to_name, from_workspace, from_name),
                    )

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()

    return {
        "status": "preview" if dry_run else "applied",
        "action": action,
        "from": {"workspace": from_workspace, "name": from_name},
        "to": {"workspace": to_workspace, "name": to_name},
        "superseded_by": superseded_by,
        "proposed_relocations": {
            "memory": proposed_memory,
            "contracts": proposed_contracts,
        },
        "children_migrated": children_migrated,
    }


# ---------------------------------------------------------------------------
# Public API: approval_grants (DB-backed command_set grant store)
# ---------------------------------------------------------------------------
# These functions are the authoritative write path for the approval_grants
# table.  No dispatch-permission check is applied here: the table is not in
# DISPATCH_PERMISSIONS (gaia/state/permissions.py).

import json as _json


def _refuse_grant_inside_sandbox(approval_id: str, act: str = "minting") -> None:
    """A grant is minted, or made usable again, only outside a host's sandbox, whatever code a sandboxed shell runs."""
    from gaia.approvals.host_sandbox import refuse_inside_sandbox

    refuse_inside_sandbox(f"{act} a grant for {approval_id}")


def insert_approval_grant(
    approval_id: str,
    command_set: list[dict],
    *,
    agent_id: str | None = None,
    session_id: str | None = None,
    scope: str = "COMMAND_SET",
    expires_at: str | None = None,
    db_path: Path | None = None,
) -> dict:
    """Insert a new approval grant row (status=PENDING).

    Args:
        approval_id: Unique nonce identifying this grant.
        command_set: List of dicts with keys ``command`` (str) and
            ``rationale`` (str).  Each entry is single-use; the
            ``consumed_indexes_json`` column tracks which have been used.
        agent_id: Requesting agent identifier.
        session_id: Session id at grant creation time.
        scope: Grant scope type (default 'COMMAND_SET').
        expires_at: Optional ISO8601 expiry timestamp.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"} on success, {"status": "error", "reason": ...} on failure.
    """
    _refuse_grant_inside_sandbox(approval_id)
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            con.execute(
                """
                INSERT INTO approval_grants
                    (approval_id, agent_id, session_id, command_set_json,
                     scope, created_at, expires_at, status,
                     consumed_indexes_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', '[]')
                """,
                (
                    approval_id,
                    agent_id,
                    session_id,
                    _json.dumps(command_set),
                    scope,
                    _now_iso(),
                    expires_at,
                ),
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def _plan_grant_deadline(created_at: str) -> str | None:
    """Return when a plan-first grant born at ``created_at`` lapses, None if unreadable."""
    from datetime import datetime, timedelta, timezone

    try:
        born = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (born + timedelta(minutes=PLAN_COMMAND_SET_TTL_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _deadline_after_run(grant: dict) -> str | None:
    """The grant's deadline moved later by the time its settling item held the reservation."""
    from datetime import datetime, timedelta, timezone

    stamp = "%Y-%m-%dT%H:%M:%SZ"
    deadline = grant.get("expires_at") or _plan_grant_deadline(grant.get("created_at") or "")
    try:
        started = datetime.strptime(grant.get("reservation_at"), stamp).replace(tzinfo=timezone.utc)
        ends = datetime.strptime(deadline, stamp).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return grant.get("expires_at")
    ran = max(datetime.now(timezone.utc) - started, timedelta(0))
    return (ends + ran).strftime(stamp)


# The sweep's rule, written once: the UPDATE that expires rows and the COUNT that
# previews it bind these same two parameters, so a preview cannot disagree with
# the sweep it previews. The per-row question -- may THIS grant authorize now --
# is plan_grant_is_live; the two agree because both measure from
# PLAN_COMMAND_SET_TTL_MINUTES.
_LAPSED_GRANT_PREDICATE = (
    "status = 'PENDING' AND reservation_tool_use_id IS NULL "
    "AND ((expires_at IS NOT NULL AND expires_at < ?) "
    "     OR (expires_at IS NULL AND source = 'plan-first' AND created_at < ?))"
)


def _lapsed_grant_params() -> tuple[str, str]:
    """Bind ``_LAPSED_GRANT_PREDICATE``: now, and the TTL-less plan-first cutoff."""
    now = _now_iso()
    return now, _plan_grant_born_before(now)


def _plan_grant_born_before(now_iso: str) -> str:
    """Return the created_at below which a TTL-less plan-first grant has lapsed."""
    from datetime import datetime, timedelta, timezone

    try:
        now = datetime.strptime(now_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        now = datetime.now(timezone.utc)
    return (now - timedelta(minutes=PLAN_COMMAND_SET_TTL_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan_grant_is_live(grant: dict, now_iso: str) -> bool:
    """Return whether a plan-first grant row is still inside its authority window.

    A row with expires_at NULL has its deadline DERIVED from created_at rather
    than backfilled. Deriving gives it exactly the window a new grant gets,
    measured from when it really began: a set approved minutes ago stays usable,
    one approved yesterday is already lapsed. It also rewrites no row, so the
    user's recorded decision and the grant's own history stay as they were.
    """
    deadline = grant.get("expires_at") or _plan_grant_deadline(grant.get("created_at") or "")
    # No readable stamp means no window can be measured; refuse the grant rather
    # than let an unmeasurable one authorize without bound.
    return bool(deadline) and deadline > now_iso


def _reservation_is_live(grant: dict, now_iso: str) -> bool:
    """Return whether the grant's current reservation still holds its index.

    The unmeasurable case resolves OPPOSITE to plan_grant_is_live: an unreadable
    reservation_at holds the slot rather than releasing it. Refusing an
    unmeasurable GRANT withholds authority, which is the safe direction there;
    releasing an unmeasurable RESERVATION would hand the same index to a second
    caller while the first may still be executing, so here the safe direction is
    to keep it held and let the grant's own TTL end it.
    """
    from datetime import datetime, timedelta, timezone

    reserved_at = grant.get("reservation_at")
    try:
        taken = datetime.strptime(reserved_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (TypeError, ValueError):
        return True
    deadline = (taken + timedelta(minutes=PLAN_COMMAND_RESERVATION_TTL_MINUTES)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return deadline > now_iso


def insert_plan_command_set(
    approval_id: str,
    command_set: list[dict],
    *,
    request_fingerprint: str,
    agent_id: str | None = None,
    session_id: str | None = None,
    db_path: Path | None = None,
    con: sqlite3.Connection | None = None,
) -> dict:
    """Persist an approved plan-first COMMAND_SET, failing closed on any error."""
    _refuse_grant_inside_sandbox(approval_id)
    connection = con if con is not None else _connect(db_path)
    owned = con is None
    created_at = _now_iso()
    try:
        if owned:
            connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            INSERT INTO approval_grants
                (approval_id, agent_id, session_id, command_set_json, scope,
                 created_at, expires_at, status, consumed_indexes_json, confirmed,
                 request_fingerprint, next_index, source)
            VALUES (?, ?, ?, ?, 'COMMAND_SET', ?, ?, 'PENDING', '[]', 1, ?, 0,
                    'plan-first')
            """,
            (
                approval_id,
                agent_id,
                session_id,
                _json.dumps(command_set),
                created_at,
                _plan_grant_deadline(created_at),
                request_fingerprint,
            ),
        )
        if owned:
            connection.commit()
        return _applied()
    except Exception as exc:
        if owned:
            connection.rollback()
        return {"status": "error", "reason": str(exc)}
    finally:
        if owned:
            connection.close()


def _record_abandoned_reservation(
    approval_id: str,
    abandoned: dict,
    item: dict,
    *,
    db_path: Path | None = None,
) -> None:
    """Append the abandoned attempt to the approval's chain, changing no state.

    Written only from the reclaim, where all three facts are established: the
    grant was live (consented), the slot was held (reserved), and no settle ever
    cleared it (not executed). Deliberately not called from anywhere the outcome
    is merely unknown -- an event asserting a command did not run must not be
    guessed.

    ``host`` is "unattributed" rather than a host name: this layer runs identically
    under every host and cannot observe which one dropped the call, and naming one
    would both be a fabrication and make a portable record host-dependent.
    """
    try:
        from gaia.approvals.store import record_execution_denial

        record_execution_denial(
            approval_id,
            RESERVATION_ABANDONED_REASON_CODE,
            host="unattributed",
            session_id=abandoned.get("session_id"),
            call_id=abandoned.get("tool_use_id"),
            index=abandoned.get("index"),
            command_fingerprint=(item or {}).get("fingerprint"),
            detail=(
                "Consented and reserved, never executed: the reservation was "
                "released after PLAN_COMMAND_RESERVATION_TTL_MINUTES without a "
                "settle, and a fresh tool call reclaimed the index."
            ),
            db_path=db_path,
        )
    except Exception:
        return


_REQUESTED_TURN = "json_extract(a.payload_json, '$.requested_turn')"

_PLAN_GRANTS_WITH_TURN = (
    f"SELECT g.*, {_REQUESTED_TURN} AS requested_turn FROM approval_grants g "
    "LEFT JOIN approvals a ON a.id = g.approval_id "
    "WHERE g.scope='COMMAND_SET' AND g.source='plan-first' AND g.status='PENDING'"
)


def _sealed_item_binds(grant: dict, session_id: str, agent_id: str | None, turn: str | None) -> bool:
    """Return whether a core-sealed item's grant belongs to this requester and the turn that requested it."""
    return (
        grant.get("session_id") == session_id
        and grant.get("agent_id") == agent_id
        and turn is not None
        and grant.get("requested_turn") == turn
    )


def _reservation_refusal(
    item: dict,
    grant: dict,
    *,
    cwd: str | None,
    session_id: str,
    agent_id: str | None,
    turn: str | None,
    tool_use_id: str | None,
    now_iso: str,
) -> dict | None:
    """The check refusing to reserve ``item`` for this call, else None; a ``cwd`` or ``tool_use_id`` of None skips its checks."""
    from gaia.approvals.command_set import changed_files
    from gaia.approvals.mcp_text import is_call_text

    changed = changed_files(item)
    if changed:
        return {"check": "files", "final": False, "paths": changed}
    if "position" in item:
        if cwd is not None and item.get("cwd") != cwd:
            return {"check": "directory", "final": False, "sealed": item.get("cwd"), "call": cwd}
        if not _sealed_item_binds(grant, session_id, agent_id, turn):
            return {
                "check": "requester", "final": False,
                "sealed": {key: grant.get(key) for key in ("session_id", "agent_id", "requested_turn")},
                "call": {"session_id": session_id, "agent_id": agent_id, "requested_turn": turn},
            }
    if tool_use_id is None:
        return None
    if tool_use_id in _json.loads(grant.get("reserved_tool_use_ids_json") or "[]"):
        return {"check": "call_reused", "final": True, "tool_use_id": tool_use_id}
    held_by = grant.get("reservation_tool_use_id")
    # Codex reports no event for an MCP call that ended in error, so a lapse would let it run twice.
    if held_by and (is_call_text(item.get("command")) or _reservation_is_live(grant, now_iso)):
        since = grant.get("reservation_at")
        return {
            "check": "held", "final": True, "tool_use_id": held_by, "since": since,
            "age_seconds": _seconds_between(since, now_iso),
        }
    return None


def _seconds_between(earlier: str | None, later: str) -> int | None:
    from datetime import datetime

    try:
        start, end = (datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ") for stamp in (earlier, later))
    except (TypeError, ValueError):
        return None
    return int((end - start).total_seconds())


def plan_item_refusal(
    approval_id: str,
    index: int,
    *,
    cwd: str,
    session_id: str,
    agent_id: str | None,
    turn: str | None,
    tool_use_id: str,
    db_path: Path | None = None,
) -> dict:
    """The check, with its operands, that keeps this call from reserving item ``index`` of ``approval_id``; ``none`` when nothing does."""
    con = _connect(db_path)
    try:
        row = con.execute(
            f"{_PLAN_GRANTS_WITH_TURN} AND g.approval_id = ?", (approval_id,),
        ).fetchone()
    finally:
        con.close()
    now_iso = _now_iso()
    if row is None or not plan_grant_is_live(dict(row), now_iso):
        return {"check": "grant_not_pending"}
    grant = dict(row)
    next_index = int(grant.get("next_index") or 0)
    if index != next_index:
        return {"check": "order", "index": index, "next_index": next_index}
    items = _json.loads(grant["command_set_json"])
    refusal = _reservation_refusal(
        items[index], grant, cwd=cwd, session_id=session_id, agent_id=agent_id, turn=turn,
        tool_use_id=tool_use_id, now_iso=now_iso,
    )
    if refusal is None:
        return {"check": "none"}
    return {key: value for key, value in refusal.items() if key != "final"}


def reserve_plan_command(
    command: str,
    *,
    session_id: str,
    tool_use_id: str,
    cwd: str | None = None,
    agent_id: str | None = None,
    turn: str | None = None,
    db_path: Path | None = None,
) -> dict | None:
    """Reserve the exact next command for one correlated Bash tool call.

    An item whose sealed files changed since signing never matches, so the
    grant stays unconsumed and the command asks for a new signature.
    An item sealed by gaia.approvals.core (it carries ``position``) matches only
    in its sealed ``cwd`` and only for the session, agent and ``turn`` its
    request was sealed under; an item without ``position`` is not bound to a
    directory, session, agent or turn.

    A ``tool_use_id`` that already reserved under this grant is refused: a retry
    must be a different host tool call than the one that was blocked, and both
    hosts supply a unique per-call id (Claude Code natively, OpenCode through
    build_policy_payload), so the rule is meetable on either. A grant with no
    reserved_tool_use_ids_json carries an empty history.

    A reservation older than PLAN_COMMAND_RESERVATION_TTL_MINUTES is reclaimed
    rather than refused: settle_plan_command runs only if the command reaches
    execution, so a host that drops an allowed call would otherwise hold the index
    for the rest of the grant's life. The reclaim is a compare-and-set against the
    exact id observed, and it records the abandoned attempt on the approval's event
    chain without moving any authorization state.
    """
    if not session_id or not tool_use_id:
        return None
    from gaia.approvals.command_set import command_fingerprint

    con = _connect(db_path)
    now_iso = _now_iso()
    try:
        con.execute("BEGIN IMMEDIATE")
        rows = con.execute(
            f"{_PLAN_GRANTS_WITH_TURN} ORDER BY g.created_at, g.approval_id"
        ).fetchall()
        for row in rows:
            grant = dict(row)
            # The deadline is enforced HERE, at the point that authorizes, and not
            # left to cleanup_expired_db_grants alone: that sweep runs
            # opportunistically, so a lapsed grant would keep reserving commands in
            # every gap between two sweeps.
            if not plan_grant_is_live(grant, now_iso):
                continue
            items = _json.loads(grant["command_set_json"])
            index = int(grant.get("next_index") or 0)
            if index >= len(items):
                continue
            item = items[index]
            if item.get("command") != command or item.get("fingerprint") != command_fingerprint(command):
                continue
            refusal = _reservation_refusal(
                item, grant, cwd=cwd or "", session_id=session_id, agent_id=agent_id,
                turn=turn, tool_use_id=tool_use_id, now_iso=now_iso,
            )
            if refusal is not None and refusal["final"]:
                con.rollback()
                return None
            if refusal is not None:
                continue
            reserved_ids = _json.loads(grant.get("reserved_tool_use_ids_json") or "[]")
            held_by = grant.get("reservation_tool_use_id")
            abandoned = (
                {
                    "tool_use_id": held_by,
                    "session_id": grant.get("reservation_session_id"),
                    "index": grant.get("reservation_index"),
                }
                if held_by
                else None
            )
            changed = con.execute(
                "UPDATE approval_grants SET reservation_index=?, reservation_session_id=?, "
                "reservation_tool_use_id=?, reservation_at=?, reserved_tool_use_ids_json=? "
                "WHERE approval_id=? AND reservation_tool_use_id IS ? AND next_index=?",
                (
                    index, session_id, tool_use_id, _now_iso(),
                    _json.dumps(reserved_ids + [tool_use_id]),
                    grant["approval_id"], held_by, index,
                ),
            ).rowcount
            if changed != 1:
                con.rollback()
                return None
            con.commit()
            if abandoned is not None:
                _record_abandoned_reservation(
                    grant["approval_id"], abandoned, item, db_path=db_path
                )
            return {"approval_id": grant["approval_id"], "index": index}
        con.rollback()
        return None
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _iter_live_plan_grants(con: sqlite3.Connection, now_iso: str):
    """Yield ``(identity, items)`` for every plan-first grant still inside its TTL.

    A database lacking the plan-first columns yields nothing instead of
    raising, so a lookup there reports "no live grant".
    """
    try:
        rows = con.execute(
            "SELECT g.approval_id, g.command_set_json, g.next_index, g.created_at, g.expires_at, "
            f"g.session_id, g.agent_id, {_REQUESTED_TURN} FROM approval_grants g "
            "LEFT JOIN approvals a ON a.id = g.approval_id "
            "WHERE g.scope='COMMAND_SET' AND g.source='plan-first' AND g.status='PENDING'"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            return
        raise
    for row in rows:
        grant = {
            "approval_id": row[0],
            "next_index": int(row[2] or 0),
            "created_at": row[3],
            "expires_at": row[4],
            "session_id": row[5],
            "agent_id": row[6],
            "requested_turn": row[7],
        }
        if not plan_grant_is_live(grant, now_iso):
            continue
        yield grant, _json.loads(row[1])


def find_pending_plan_command(command: str, *, db_path: Path | None = None) -> dict | None:
    """Identify the live plan-first grant whose NEXT item is exactly ``command``.

    Returns the ``approval_id`` that authorizes the command, the ``index`` it
    would consume and the stored ``fingerprint``; ``None`` when no live grant is
    waiting for this command at the position it authorizes next, or when a file
    its item sealed changed since signing.
    """
    from gaia.approvals.command_set import command_fingerprint, files_unchanged

    fingerprint = command_fingerprint(command)
    con = _connect(db_path)
    now_iso = _now_iso()
    try:
        for grant, items in _iter_live_plan_grants(con, now_iso):
            index = grant["next_index"]
            if index >= len(items):
                continue
            item = items[index]
            if (
                item.get("command") == command and item.get("fingerprint") == fingerprint
                and files_unchanged(item)
            ):
                return {
                    "approval_id": grant["approval_id"],
                    "index": index,
                    "fingerprint": fingerprint,
                }
        return None
    finally:
        con.close()


def find_plan_grant_for_command(command: str, *, db_path: Path | None = None) -> dict | None:
    """Identify the live plan-first grant whose set CONTAINS ``command``.

    Where :func:`find_pending_plan_command` answers "may this run now", this
    answers "which approval does this command belong to" -- so a refused
    out-of-order attempt can still name the approval, the index it sits at and
    the ``next_index`` that was expected instead.
    """
    from gaia.approvals.command_set import command_fingerprint

    fingerprint = command_fingerprint(command)
    con = _connect(db_path)
    now_iso = _now_iso()
    try:
        for grant, items in _iter_live_plan_grants(con, now_iso):
            for index, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                if item.get("command") == command and item.get("fingerprint") == fingerprint:
                    return {
                        "approval_id": grant["approval_id"],
                        "index": index,
                        "next_index": grant["next_index"],
                        "fingerprint": fingerprint,
                    }
        return None
    finally:
        con.close()


def find_unconsumed_plan_item(
    command: str,
    *,
    session_id: str,
    agent_id: str,
    turn: str,
    cwd: str | None = None,
    tool_use_id: str | None = None,
    db_path: Path | None = None,
) -> dict | None:
    """The live plan-first grant of this requester and ``turn`` that holds ``command`` at or after its next index, with the check refusing it, else None."""
    from gaia.approvals.command_set import command_fingerprint

    fingerprint = command_fingerprint(command)
    con = _connect(db_path)
    now_iso = _now_iso()
    try:
        for grant, items in _iter_live_plan_grants(con, now_iso):
            if (grant["session_id"], grant["agent_id"], grant["requested_turn"]) != (session_id, agent_id, turn):
                continue
            for index, item in enumerate(items[grant["next_index"]:], start=grant["next_index"]):
                if not (isinstance(item, dict) and item.get("command") == command
                        and item.get("fingerprint") == fingerprint):
                    continue
                if index != grant["next_index"]:
                    refusal = {"check": "order", "final": False}
                else:
                    row = con.execute(
                        "SELECT reserved_tool_use_ids_json, reservation_tool_use_id, reservation_at "
                        "FROM approval_grants WHERE approval_id = ?", (grant["approval_id"],),
                    ).fetchone()
                    refusal = _reservation_refusal(
                        item, {**grant, **dict(row)}, cwd=cwd,
                        session_id=session_id, agent_id=agent_id, turn=turn, tool_use_id=tool_use_id,
                        now_iso=now_iso,
                    )
                return {
                    "approval_id": grant["approval_id"], "index": index,
                    "next_index": grant["next_index"], "cwd": item.get("cwd"), "refusal": refusal,
                }
        return None
    finally:
        con.close()


def settle_plan_command(
    approval_id: str,
    *,
    session_id: str,
    tool_use_id: str,
    success: bool,
    failure_reason: str | None = None,
    db_path: Path | None = None,
) -> bool:
    """Commit or release an exact reservation; a failure leaves the remainder.

    A grant revoked or expired while its call ran keeps that status: the call's
    outcome is recorded, but the withdrawal is never undone.
    """
    if not session_id or not tool_use_id:
        return False
    from gaia.approvals.command_set import reseal_protected_files

    resealed: dict[int, list[str]] = {}
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM approval_grants WHERE approval_id=?", (approval_id,)
        ).fetchone()
        if row is None:
            con.rollback()
            return False
        grant = dict(row)
        if (grant.get("reservation_session_id"), grant.get("reservation_tool_use_id")) != (session_id, tool_use_id):
            con.rollback()
            return False
        index = int(grant["reservation_index"])
        withdrawn = grant["status"] in ("REVOKED", "EXPIRED")
        if success:
            items = _json.loads(grant["command_set_json"])
            consumed = _json.loads(grant.get("consumed_indexes_json") or "[]")
            consumed.append(index)
            next_index = index + 1
            if withdrawn:
                status = grant["status"]
            else:
                status = "CONSUMED" if next_index == len(items) else "PENDING"
            for later, item in enumerate(items[next_index:], start=next_index):
                paths = reseal_protected_files(item) if isinstance(item, dict) else []
                if paths:
                    resealed[later] = paths
            con.execute(
                "UPDATE approval_grants SET next_index=?, consumed_indexes_json=?, status=?, "
                "consumed_at=CASE WHEN ?='CONSUMED' THEN ? ELSE consumed_at END, "
                "command_set_json=?, expires_at=?, "
                "reservation_index=NULL, reservation_session_id=NULL, "
                "reservation_tool_use_id=NULL, reservation_at=NULL WHERE approval_id=?",
                (next_index, _json.dumps(consumed), status, status, _now_iso(),
                 _json.dumps(items), _deadline_after_run(grant), approval_id),
            )
        else:
            con.execute(
                "UPDATE approval_grants SET status=?, failed_index=?, failure_reason=?, "
                "reservation_index=NULL, reservation_session_id=NULL, "
                "reservation_tool_use_id=NULL, reservation_at=NULL WHERE approval_id=?",
                (grant["status"] if withdrawn else "FAILED", index, failure_reason, approval_id),
            )
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    if resealed:
        _record_resealed_files(approval_id, index, resealed, session_id=session_id, db_path=db_path)
    return True


def _record_resealed_files(
    approval_id: str,
    settled_index: int,
    resealed: dict[int, list[str]],
    *,
    session_id: str,
    db_path: Path | None = None,
) -> None:
    try:
        from gaia.approvals.chain import insert_event
        from gaia.approvals.store import _open_db

        con = _open_db(db_path)
        try:
            insert_event(
                con, approval_id, "NOOP", session_id=session_id,
                metadata_json=_json.dumps({
                    "kind": "files_resealed", "settled_index": settled_index,
                    "items": {str(index): paths for index, paths in resealed.items()},
                }, sort_keys=True),
            )
            con.commit()
        finally:
            con.close()
    except Exception:
        return


def release_plan_command(
    approval_id: str,
    *,
    session_id: str,
    tool_use_id: str,
    db_path: Path | None = None,
) -> bool:
    """Free an exact reservation whose call never ran, leaving the set where it was.

    Neither advances nor freezes: the index waits for a retry, which must come
    as a new tool call because ``tool_use_id`` stays in the reserved history.
    """
    if not session_id or not tool_use_id:
        return False
    _refuse_grant_inside_sandbox(approval_id, "releasing")
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        changed = con.execute(
            "UPDATE approval_grants SET reservation_index=NULL, reservation_session_id=NULL, "
            "reservation_tool_use_id=NULL, reservation_at=NULL "
            "WHERE approval_id=? AND status='PENDING' "
            "AND reservation_session_id=? AND reservation_tool_use_id=?",
            (approval_id, session_id, tool_use_id),
        ).rowcount
        con.commit()
        return changed == 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def requester_plan_grants(
    session_id: str, agent_id: str, *, db_path: Path | None = None,
) -> list[dict]:
    """The requester's plan-first grants not revoked or fully consumed, oldest first."""
    con = _connect(db_path)
    try:
        return [dict(row) for row in con.execute(
            "SELECT * FROM approval_grants WHERE scope='COMMAND_SET' AND source='plan-first' "
            "AND status IN ('PENDING', 'FAILED', 'EXPIRED') AND session_id=? AND agent_id=? "
            "ORDER BY created_at, approval_id",
            (session_id, agent_id),
        ).fetchall()]
    finally:
        con.close()


def reopen_plan_grant(
    approval_id: str,
    *,
    status: str,
    next_index: int,
    expires_at: str,
    db_path: Path | None = None,
) -> bool:
    """Compare-and-set a FAILED or lapsed plan-first grant back to PENDING at ``next_index`` until ``expires_at``."""
    _refuse_grant_inside_sandbox(approval_id, "reopening")
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        changed = con.execute(
            "UPDATE approval_grants SET status='PENDING', failed_index=NULL, expires_at=? "
            "WHERE approval_id=? AND status=? AND next_index=? AND reservation_tool_use_id IS NULL",
            (expires_at, approval_id, status, next_index),
        ).rowcount
        con.commit()
        return changed == 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def restore_db_semantic_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Return a SCOPE_SEMANTIC_SIGNATURE grant spent by a call that never ran to PENDING.

    Only a grant still inside its window is restored; an expired one stays spent.
    """
    _refuse_grant_inside_sandbox(approval_id, "restoring")
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        changed = con.execute(
            "UPDATE approval_grants SET status='PENDING', consumed_at=NULL "
            "WHERE approval_id=? AND scope='SCOPE_SEMANTIC_SIGNATURE' "
            "AND status='CONSUMED' AND expires_at > ?",
            (approval_id, _now_iso()),
        ).rowcount
        con.commit()
        return changed == 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


#: ``failure_reason`` of a single-command grant that spent its one retry.
RETRY_SPENT_REASON = "retry used after a failed run"


def retry_db_semantic_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Return a SCOPE_SEMANTIC_SIGNATURE grant whose command failed to PENDING, once.

    One retry inside the window: the first failure restores the grant and
    stamps :data:`RETRY_SPENT_REASON`, a second leaves it CONSUMED so a partial
    side effect is never retried on one consent. An expired grant stays spent.
    """
    _refuse_grant_inside_sandbox(approval_id, "retrying")
    con = _connect(db_path)
    try:
        con.execute("BEGIN IMMEDIATE")
        changed = con.execute(
            "UPDATE approval_grants SET status='PENDING', consumed_at=NULL, failure_reason=? "
            "WHERE approval_id=? AND scope='SCOPE_SEMANTIC_SIGNATURE' "
            "AND status='CONSUMED' AND expires_at > ? AND failure_reason IS NULL",
            (RETRY_SPENT_REASON, approval_id, _now_iso()),
        ).rowcount
        con.commit()
        return changed == 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def update_approval_grant_status(
    approval_id: str,
    status: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Move a PENDING approval_grants row to a terminal status (CONSUMED|REVOKED|EXPIRED).

    A row already past PENDING keeps the status it ended with, and nothing is
    moved back to PENDING here (:func:`restore_db_semantic_grant` is the one
    restore, bounded by the window).

    Args:
        approval_id: The grant to update.
        status: The terminal status to give a PENDING grant.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"} on success, {"status": "error", ...} when the
        status is PENDING or the grant exists in another status than the one
        asked for.
    """
    if status == "PENDING":
        return {"status": "error", "reason": "a grant is never moved back to PENDING here"}
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            con.execute(
                "UPDATE approval_grants SET status = ? WHERE approval_id = ? AND status = 'PENDING'",
                (status, approval_id),
            )
            con.commit()
            held = con.execute(
                "SELECT status FROM approval_grants WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if held is not None and held[0] != status:
                return {"status": "error", "reason": f"approval_id {approval_id!r} is {held[0]}, not PENDING"}
        except Exception:
            con.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def mark_command_set_item_consumed(
    approval_id: str,
    index: int,
    *,
    db_path: Path | None = None,
) -> dict:
    """Mark a single command_set item (by index) as consumed.

    Appends ``index`` to ``consumed_indexes_json``.  When all items in the
    command_set are consumed the grant status is set to CONSUMED and
    ``consumed_at`` is stamped.

    Args:
        approval_id: The grant whose item was just executed.
        index: Zero-based index of the command_set item that matched.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied", "all_consumed": bool} on success.
    """
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            row = con.execute(
                "SELECT command_set_json, consumed_indexes_json, status "
                "FROM approval_grants WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                con.rollback()
                return {"status": "error", "reason": f"approval_id {approval_id!r} not found"}
            if row[2] != "PENDING":
                con.rollback()
                return {"status": "error", "reason": f"approval_id {approval_id!r} is {row[2]}, not PENDING"}

            command_set = _json.loads(row[0] or "[]")
            consumed = _json.loads(row[1] or "[]")
            if index not in consumed:
                consumed.append(index)

            all_consumed = len(consumed) >= len(command_set)
            now = _now_iso()
            if all_consumed:
                con.execute(
                    """
                    UPDATE approval_grants
                    SET consumed_indexes_json = ?,
                        status = 'CONSUMED',
                        consumed_at = ?
                    WHERE approval_id = ?
                    """,
                    (_json.dumps(consumed), now, approval_id),
                )
            else:
                con.execute(
                    "UPDATE approval_grants SET consumed_indexes_json = ? WHERE approval_id = ?",
                    (_json.dumps(consumed), approval_id),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied({"all_consumed": all_consumed})
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def revoke_approval_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Revoke an approval grant (status=REVOKED, revoked_at=now).

    After revocation, any command in the command_set that hasn't been
    executed yet will require fresh approval.

    Args:
        approval_id: The grant to revoke.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"} on success, {"status": "not_found"} if no row,
        {"status": "no_op", "current_status": ...} when it is already REVOKED
        or CONSUMED.
    """
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                """
                UPDATE approval_grants
                SET status = 'REVOKED', revoked_at = ?
                WHERE approval_id = ? AND status NOT IN ('REVOKED', 'CONSUMED')
                """,
                (_now_iso(), approval_id),
            )
            if cur.rowcount == 0:
                # Either not found or already in terminal state
                exists = con.execute(
                    "SELECT status FROM approval_grants WHERE approval_id = ?",
                    (approval_id,),
                ).fetchone()
                con.rollback()
                if exists is None:
                    return {"status": "not_found"}
                return {"status": "no_op", "current_status": exists[0]}
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def holds_any(items: list[dict], commands: list[tuple[str | None, str]]) -> bool:
    """Return whether a sealed item is one of ``commands``, ``(cwd, command)`` pairs; an MCP call, or one sealed without a directory, holds in all."""
    from gaia.approvals.mcp_text import is_call_text

    return any(
        item.get("command") == command and (is_call_text(command) or item.get("cwd") in (None, cwd))
        for item in items
        for cwd, command in commands
    )


def revoke_grants_holding(
    commands: list[tuple[str | None, str]],
    *,
    session_id: str,
    agent_id: str,
    turn: str | None,
    con: sqlite3.Connection,
) -> list[str]:
    """Revoke the live command grants of this requester and ``turn`` still holding one of ``commands``; return their ids.

    A plan-first set holds its items from ``next_index`` on and a
    single-command grant its one command (:func:`holds_any`). Runs inside the
    caller's transaction.
    """
    now = _now_iso()
    rows = con.execute(
        "SELECT g.approval_id, g.scope, g.command_set_json, g.next_index, g.created_at, g.expires_at "
        "FROM approval_grants g LEFT JOIN approvals a ON a.id = g.approval_id "
        "WHERE g.status='PENDING' AND g.session_id=? AND g.agent_id=? "
        f"AND {_REQUESTED_TURN} IS ? "
        "AND ((g.scope='COMMAND_SET' AND g.source='plan-first') OR g.scope='SCOPE_SEMANTIC_SIGNATURE')",
        (session_id, agent_id, turn),
    ).fetchall()
    revoked = []
    for approval_id, scope, stored, next_index, created_at, expires_at in rows:
        if not plan_grant_is_live({"created_at": created_at, "expires_at": expires_at}, now):
            continue
        loaded = _json.loads(stored)
        held = loaded[int(next_index or 0):] if scope == "COMMAND_SET" else [loaded]
        if holds_any(held, commands):
            con.execute(
                "UPDATE approval_grants SET status='REVOKED', revoked_at=? WHERE approval_id=?",
                (now, approval_id),
            )
            revoked.append(approval_id)
    return revoked


def list_approval_grants(
    *,
    agent_id: str | None = None,
    session_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
    db_path: Path | None = None,
) -> list[dict]:
    """Query approval_grants rows with optional filters.

    Args:
        agent_id: Filter by requesting agent.
        session_id: Filter by session ID.
        status: Filter by status (PENDING|CONSUMED|REVOKED|EXPIRED).
        limit: Maximum rows to return (default 100).
        db_path: Optional explicit DB path (used by tests).

    Returns:
        List of dicts keyed by column name, ordered by created_at DESC.
    """
    con = _connect(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if agent_id is not None:
            clauses.append("agent_id = ?")
            params.append(agent_id)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = con.execute(
            f"SELECT * FROM approval_grants {where} ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def list_command_set_grants_agnostic(
    *,
    status: str = "PENDING",
    limit: int = 100,
    db_path: Path | None = None,
) -> list[dict]:
    """List COMMAND_SET grants WITHOUT a session_id constraint.

    This is the COMMAND_SET analogue of the session-agnostic lookup that
    ``check_db_semantic_grant`` performs for the SINGULAR (semantic-signature)
    grant. The block-approve-retry flow spans sessions -- a command is blocked
    under the subagent session, the user approves under the orchestrator
    session, and the retry may run under another or none -- so a session_id
    filter would never match the grant the approval created.

    The security boundary holds WITHOUT a session_id constraint, by the same
    session-agnostic facts the singular path relies on (see the comment in
    ``check_db_semantic_grant``):
      * the byte-for-byte command match (applied by the caller against each
        unconsumed command_set item) binds the grant to THIS command's exact
        intent;
      * status='PENDING' plus per-index ``consumed_indexes_json`` is the
        single-use replay guard -- a fully consumed grant flips to CONSUMED and
        no longer matches, and an already-consumed index is skipped;
      * expires_at is the TTL -- a stale grant past its window is skipped.
    None of these depend on which session is asking, so dropping the session_id
    filter widens nothing the other checks do not already gate. It only lets the
    legitimate cross-session (or empty-session) retry succeed.

    Args:
        status: Status to filter on (default 'PENDING').
        limit: Maximum rows to return.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        List of dicts keyed by column name, ordered by created_at DESC.
    """
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT * FROM approval_grants "
            "WHERE scope = 'COMMAND_SET' AND status = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (status, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: insert_semantic_grant / check_db_semantic_grant /
#             consume_db_semantic_grant
# ---------------------------------------------------------------------------
#
# These three functions implement the DB path for SCOPE_SEMANTIC_SIGNATURE
# grants created on approval activation.  They use the same
# approval_grants table (scope='SCOPE_SEMANTIC_SIGNATURE') so all grant lifecycle
# is visible in one place.
#
# Lifecycle:
#   insert_semantic_grant()     -- called on approval activation; writes
#                                  row with status=PENDING.
#   check_db_semantic_grant()   -- called by check_approval_grant(); returns the
#                                  matching row dict when a valid grant exists.
#   consume_db_semantic_grant() -- called by bash_validator after command executes;
#                                  sets status=CONSUMED + consumed_at.
# ---------------------------------------------------------------------------


def insert_semantic_grant(
    approval_id: str,
    command: str,
    scope_signature: dict,
    *,
    cwd: str | None = None,
    agent_id: str | None = None,
    session_id: str | None = None,
    ttl_minutes: int = APPROVAL_GRANT_TTL_MINUTES,
    db_path: Path | None = None,
    con: sqlite3.Connection | None = None,
) -> dict:
    """Insert a SCOPE_SEMANTIC_SIGNATURE row into approval_grants (status=PENDING).

    Called on approval activation, after the user approves.  The row represents
    a grant valid for one execution of the approved command within the TTL
    window.

    Args:
        approval_id: The P-{hex} approval id that was activated.  Used as PK.
        command: The exact command string approved by the user. The grant
            authorises these bytes only: check_db_semantic_grant() compares
            them and their fingerprint.
        scope_signature: Dict from ApprovalSignature.to_dict() -- stored in
            command_set_json; check_db_semantic_grant() reads the approved
            target from it.
        cwd: The directory the request was sealed in; the grant matches only
            there. None leaves the row unbound to a directory.
        agent_id: Requesting agent identifier.
        session_id: Session id of the subagent that will execute.
            Retained for audit only -- check_db_semantic_grant() matches
            cross-session, so this is NOT used to scope lookup.
        ttl_minutes: Grant lifetime in minutes. Defaults to
            APPROVAL_GRANT_TTL_MINUTES (30). The grant is consumed AT THE MATCH,
            so this short window only needs to cover the block -> approve ->
            retry round trip; a grant never presented to a matching retry simply
            expires. This is the GRANT window, distinct from the 24h pending
            window (DEFAULT_PENDING_TTL_MINUTES).
        db_path: Optional explicit DB path (used by tests).
        con: Optional caller-owned transaction connection.

    Returns:
        {"status": "applied"} on success, {"status": "error", "reason": ...} otherwise.
    """
    from datetime import datetime, timezone, timedelta

    _refuse_grant_inside_sandbox(approval_id)
    now = datetime.now(timezone.utc)
    created_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_at = (now + timedelta(minutes=ttl_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    from gaia.approvals.command_set import command_fingerprint

    grant_data = {
        "command": command,
        "fingerprint": command_fingerprint(command),
        "cwd": cwd,
        "scope_signature": scope_signature,
    }

    connection = con if con is not None else _connect(db_path)
    owned = con is None
    try:
        if owned:
            connection.execute("BEGIN")
        try:
            connection.execute(
                """
                INSERT OR IGNORE INTO approval_grants
                    (approval_id, agent_id, session_id, command_set_json,
                     scope, created_at, expires_at, status,
                     consumed_indexes_json)
                VALUES (?, ?, ?, ?, 'SCOPE_SEMANTIC_SIGNATURE', ?, ?, 'PENDING', '[]')
                """,
                (
                    approval_id,
                    agent_id,
                    session_id,
                    _json.dumps(grant_data),
                    created_at,
                    expires_at,
                ),
            )
            if owned:
                connection.commit()
        except Exception:
            if owned:
                connection.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        if owned:
            connection.close()


def check_db_semantic_grant(
    command: str,
    session_id: str | None = None,
    *,
    requester: dict | None = None,
    db_path: Path | None = None,
) -> dict | None:
    """Return the live single-command grant that authorises exactly ``command``, else None.

    The grant must be PENDING, inside its window, and carry these command
    bytes, their fingerprint and, when it sealed one, the directory in
    ``requester``; its approved target must still be the current one.
    ``requester`` (``cwd``, ``session_id``, ``agent_id``, ``turn``) also
    restricts the match to grants whose sealed request names that directory,
    requester and ``requested_turn``; a ``None`` value in it matches no grant.
    ``session_id`` is ignored: the requester binding is ``requester``'s.
    """
    from datetime import datetime, timezone
    from pathlib import Path as _Path

    try:
        # Import matching utilities lazily to avoid circular imports at module load.
        # These are in the hooks package, not gaia.store.
        import sys as _sys
        _hooks_root = str(_Path(__file__).resolve().parents[2] / "hooks")
        if _hooks_root not in _sys.path:
            _sys.path.insert(0, _hooks_root)

        from modules.security.approval_scopes import (
            ApprovalSignature,
            matches_approval_signature,
        )
    except ImportError:
        # Hooks package not available (e.g. standalone gaia.store test context).
        # Fall back to None -- callers handle None gracefully.
        return None

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    con = _connect(db_path)
    try:
        clauses = [
            "g.scope = 'SCOPE_SEMANTIC_SIGNATURE'",
            "g.status = 'PENDING'",
        ]
        params: list = []
        if requester is not None:
            # Filtered inside the query so a foreign first candidate cannot
            # hide the requester's own grant.
            clauses.append(
                "json_extract(a.payload_json, '$.items[0].cwd') = ? AND "
                "json_extract(a.payload_json, '$.requested_by.session_id') = ? AND "
                "json_extract(a.payload_json, '$.requested_by.agent_id') = ? AND "
                f"{_REQUESTED_TURN} = ?"
            )
            params += [
                requester.get("cwd"), requester.get("session_id"), requester.get("agent_id"),
                requester.get("turn"),
            ]

        where = " AND ".join(clauses)
        rows = con.execute(
            "SELECT g.* FROM approval_grants g LEFT JOIN approvals a ON a.id = g.approval_id "
            f"WHERE {where} ORDER BY g.created_at DESC",
            params,
        ).fetchall()

        for row in rows:
            row_dict = dict(row)
            # TTL check: expires_at column holds ISO8601 string.
            expires_at = row_dict.get("expires_at")
            if expires_at and expires_at < now_iso:
                continue

            command_set_json = row_dict.get("command_set_json") or "{}"
            try:
                grant_data = _json.loads(command_set_json)
            except Exception:
                continue

            sig_dict = grant_data.get("scope_signature")
            if not sig_dict:
                continue

            cwd = (requester or {}).get("cwd")
            if not _single_grant_binds(grant_data, command, cwd):
                continue
            try:
                signature = ApprovalSignature.from_dict(sig_dict)
                if matches_approval_signature(signature, command, cwd):
                    return row_dict
            except Exception:
                continue

        return None
    except Exception:
        return None
    finally:
        con.close()


def _single_grant_binds(grant: dict, command: str, cwd: str | None) -> bool:
    """Return whether a single-command grant covers these bytes here, as a sealed set item does."""
    from gaia.approvals.command_set import command_fingerprint

    return (
        grant.get("command") == command
        and grant.get("fingerprint") == command_fingerprint(command)
        and grant.get("cwd") in (None, cwd)
    )


def _consumed_grant_exists(command: str, con) -> bool:
    """Return True if a CONSUMED semantic grant already matches ``command``.

    Session-agnostic: it reads the 50 most recent CONSUMED
    SCOPE_SEMANTIC_SIGNATURE grants whatever their session.

    Matching mirrors check_db_semantic_grant(): the stored scope_signature is
    rehydrated and compared semantically, so the guard recognizes the same
    byte-bound command that consumed the grant.

    Args:
        command: The command string being re-checked.
        con: An OPEN sqlite3 connection (caller owns its lifecycle). Passed in
            rather than opened here so the caller can reuse its own connection.

    Returns:
        True when a CONSUMED SCOPE_SEMANTIC_SIGNATURE grant matches ``command``.
    """
    from pathlib import Path as _Path

    try:
        # Lazy import of the hooks matching utilities (same approach as
        # check_db_semantic_grant) -- they live in the hooks package, not
        # gaia.store, so importing them at module scope would couple the store
        # to the hooks layer and risk a circular import.
        import sys as _sys
        _hooks_root = str(_Path(__file__).resolve().parents[2] / "hooks")
        if _hooks_root not in _sys.path:
            _sys.path.insert(0, _hooks_root)
        from modules.security.approval_scopes import (
            ApprovalSignature,
            matches_approval_signature,
        )
    except ImportError:
        # Matching utilities unavailable -- cannot evaluate the guard. Treat as
        # "no consumed grant found" (return False) so the caller falls through to
        # its other checks rather than spuriously suppressing a legitimate grant.
        return False

    try:
        rows = con.execute(
            "SELECT command_set_json FROM approval_grants "
            "WHERE scope='SCOPE_SEMANTIC_SIGNATURE' AND status='CONSUMED' "
            "ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
        for row in rows:
            raw = row[0] if not hasattr(row, "keys") else row["command_set_json"]
            try:
                grant_data = _json.loads(raw or "{}")
            except Exception:
                continue
            sig_dict = grant_data.get("scope_signature")
            if not sig_dict:
                continue
            try:
                signature = ApprovalSignature.from_dict(sig_dict)
                if matches_approval_signature(signature, command):
                    return True
            except Exception:
                continue
        return False
    except Exception:
        return False


def consume_db_semantic_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Mark a SCOPE_SEMANTIC_SIGNATURE grant as CONSUMED (replay protection).

    Called by bash_validator immediately after a command is allowed via a DB
    semantic grant.  Setting status=CONSUMED prevents the same grant from
    being reused within the TTL window.

    Args:
        approval_id: The grant to consume.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        True if the grant was found and consumed, False otherwise.
    """
    now = _now_iso()
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                """
                UPDATE approval_grants
                SET status = 'CONSUMED', consumed_at = ?
                WHERE approval_id = ?
                  AND scope = 'SCOPE_SEMANTIC_SIGNATURE'
                  AND status = 'PENDING'
                """,
                (now, approval_id),
            )
            con.commit()
            return cur.rowcount > 0
        except Exception:
            con.rollback()
            raise
    except Exception:
        return False
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: insert_file_path_grant / check_db_file_path_grant /
#             consume_db_file_path_grant
# ---------------------------------------------------------------------------
#
# Mirrors the SCOPE_SEMANTIC_SIGNATURE grant triplet above for protected-path
# Write/Edit approvals, in the same approval_grants table
# (scope='SCOPE_FILE_PATH'). insert_file_path_grant is called from
# gaia/approvals/store.py; check_db_file_path_grant from
# check_approval_grant_for_file.
#
# consume_db_file_path_grant is deliberately UNCALLED: a path grant stays
# reusable for its whole window (FILE_PATH_GRANT_TTL_MINUTES), since a fix is
# several Edits to one file. It is kept to retire one grant early.
# ---------------------------------------------------------------------------


def insert_file_path_grant(
    approval_id: str,
    file_path: str,
    scope_signature: dict,
    *,
    agent_id: str | None = None,
    session_id: str | None = None,
    ttl_minutes: int = FILE_PATH_GRANT_TTL_MINUTES,
    db_path: Path | None = None,
    con: sqlite3.Connection | None = None,
) -> dict:
    """Insert a SCOPE_FILE_PATH row into approval_grants (status=PENDING).

    Called by gaia.approvals.store.activate_approval_atomically() when a
    SCOPE_FILE_PATH pending approval is activated (user approved the
    protected-path write).  The row is later found by
    check_db_file_path_grant() on the subagent retry.

    Args:
        approval_id: The P-{hex} approval id that was activated.  Used as PK.
        file_path: The absolute file path approved for write/edit.
        scope_signature: Dict from ApprovalSignature.to_dict() -- stored in
            command_set_json so check_db_file_path_grant() can match.
        agent_id: Requesting agent identifier (audit only).
        session_id: Session id at grant time (audit only -- the check
            side is cross-session, same as SCOPE_SEMANTIC_SIGNATURE).
        ttl_minutes: Grant lifetime in minutes, measured from now. Defaults to
            FILE_PATH_GRANT_TTL_MINUTES -- this lane's window, not the Bash
            lane's APPROVAL_GRANT_TTL_MINUTES.
        db_path: Optional explicit DB path (used by tests).
        con: Optional caller-owned transaction connection.

    Returns:
        {"status": "applied"} on success, {"status": "error", "reason": ...} otherwise.
    """
    from datetime import datetime, timezone, timedelta

    _refuse_grant_inside_sandbox(approval_id)
    now = datetime.now(timezone.utc)
    created_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires_at = (now + timedelta(minutes=ttl_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    grant_data = {
        "file_path": file_path,
        "scope_signature": scope_signature,
    }

    connection = con if con is not None else _connect(db_path)
    owned = con is None
    try:
        if owned:
            connection.execute("BEGIN")
        try:
            connection.execute(
                """
                INSERT OR IGNORE INTO approval_grants
                    (approval_id, agent_id, session_id, command_set_json,
                     scope, created_at, expires_at, status,
                     consumed_indexes_json)
                VALUES (?, ?, ?, ?, 'SCOPE_FILE_PATH', ?, ?, 'PENDING', '[]')
                """,
                (
                    approval_id,
                    agent_id,
                    session_id,
                    _json.dumps(grant_data),
                    created_at,
                    expires_at,
                ),
            )
            if owned:
                connection.commit()
        except Exception:
            if owned:
                connection.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        if owned:
            connection.close()


def check_db_file_path_grant(
    file_path: str,
    *,
    db_path: Path | None = None,
) -> dict | None:
    """Find an active SCOPE_FILE_PATH grant for file_path in the DB.

    Called by check_approval_grant_for_file().
    Matching uses the scope_signature stored in command_set_json via
    matches_file_path_approval().

    Grant must:
    - Have scope='SCOPE_FILE_PATH'
    - Have status='PENDING'
    - Not be past its expires_at timestamp

    The lookup is session-agnostic (same rationale as check_db_semantic_grant):
    the activate-approve-retry flow crosses sessions, so a session_id constraint
    would prevent the subagent from finding the grant the orchestrator created.

    Args:
        file_path: The file path to match.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        Dict with grant row data when a matching grant is found, None otherwise.
    """
    from datetime import datetime, timezone
    from pathlib import Path as _Path

    try:
        import sys as _sys
        _hooks_root = str(_Path(__file__).resolve().parents[2] / "hooks")
        if _hooks_root not in _sys.path:
            _sys.path.insert(0, _hooks_root)
        from modules.security.approval_scopes import (
            ApprovalSignature,
            matches_file_path_approval,
        )
    except ImportError:
        return None

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT * FROM approval_grants "
            "WHERE scope = 'SCOPE_FILE_PATH' AND status = 'PENDING' "
            "ORDER BY created_at DESC",
        ).fetchall()

        for row in rows:
            row_dict = dict(row)
            expires_at = row_dict.get("expires_at")
            if expires_at and expires_at < now_iso:
                continue

            command_set_json = row_dict.get("command_set_json") or "{}"
            try:
                grant_data = _json.loads(command_set_json)
            except Exception:
                continue

            sig_dict = grant_data.get("scope_signature")
            if not sig_dict:
                continue

            try:
                signature = ApprovalSignature.from_dict(sig_dict)
                if matches_file_path_approval(signature, file_path):
                    return row_dict
            except Exception:
                continue

        return None
    except Exception:
        return None
    finally:
        con.close()


def consume_db_file_path_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> bool:
    """Mark a SCOPE_FILE_PATH grant as CONSUMED, when something calls it.

    No production code does, so CONSUMED is a state a path grant does not
    reach by this route. A path grant stays reusable for its whole window,
    because a protected-path fix is several Edits to one file and consuming it
    on the first would re-prompt the user for each of the rest. Short of
    :func:`revoke_approval_grant`, only FILE_PATH_GRANT_TTL_MINUTES running
    out retires one. This function is for a caller that needs to retire a
    grant early.

    Args:
        approval_id: The grant to consume.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        True if the grant was found and consumed, False otherwise.
    """
    now = _now_iso()
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                """
                UPDATE approval_grants
                SET status = 'CONSUMED', consumed_at = ?
                WHERE approval_id = ?
                  AND scope = 'SCOPE_FILE_PATH'
                  AND status = 'PENDING'
                """,
                (now, approval_id),
            )
            con.commit()
            return cur.rowcount > 0
        except Exception:
            con.rollback()
            raise
    except Exception:
        return False
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: confirm_db_grant / cleanup_expired_db_grants
# ---------------------------------------------------------------------------
#
#   confirm_db_grant()          -- sets confirmed=1 on a PENDING grant row;
#                                  called by confirm_grant() in
#                                  hooks/modules/security/approval_grants.py.
#   cleanup_expired_db_grants() -- marks EXPIRED any PENDING grant whose
#                                  deadline has lapsed.  Idempotent.
# ---------------------------------------------------------------------------


def confirm_db_grant(
    approval_id: str,
    *,
    db_path: Path | None = None,
) -> dict:
    """Set confirmed=1 on a PENDING approval_grants row.

    Called when the user explicitly confirms a multi-use grant.  Only rows
    with status='PENDING' are touched -- a CONSUMED or REVOKED grant cannot
    be retroactively confirmed.

    Args:
        approval_id: The grant to confirm (PK of approval_grants).
        db_path: Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied"} when the row was updated.
        {"status": "not_found"} when no PENDING row with that id exists.
        {"status": "error", "reason": ...} on unexpected failure.
    """
    _refuse_grant_inside_sandbox(approval_id, "confirming")
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                "UPDATE approval_grants SET confirmed = 1 "
                "WHERE approval_id = ? AND status = 'PENDING'",
                (approval_id,),
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        if cur.rowcount == 0:
            return {"status": "not_found"}
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def cleanup_expired_db_grants(
    *,
    db_path: Path | None = None,
) -> int:
    """Mark EXPIRED any PENDING approval_grants rows whose deadline has passed.

    Idempotent: rows already in a terminal status (CONSUMED, REVOKED, EXPIRED)
    are not touched.

    A row with expires_at=NULL carries no TTL and is skipped, EXCEPT on the
    plan-first source, where it is swept on the deadline derived from
    created_at, so it is not left PENDING forever. The exception is anchored to
    source='plan-first' so no other scope's no-TTL semantics change.

    Args:
        db_path: Optional explicit DB path (used by tests).

    Returns:
        Number of rows marked EXPIRED.
    """
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                f"UPDATE approval_grants SET status = 'EXPIRED' WHERE {_LAPSED_GRANT_PREDICATE}",
                _lapsed_grant_params(),
            )
            con.commit()
            return cur.rowcount
        except Exception:
            con.rollback()
            raise
    except Exception:
        return 0
    finally:
        con.close()


def count_expired_db_grants(
    *,
    db_path: Path | None = None,
) -> int:
    """Count the rows :func:`cleanup_expired_db_grants` would mark EXPIRED."""
    con = _connect(db_path)
    try:
        row = con.execute(
            f"SELECT COUNT(*) FROM approval_grants WHERE {_LAPSED_GRANT_PREDICATE}",
            _lapsed_grant_params(),
        ).fetchone()
        return int(row[0])
    except Exception:
        return 0
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: agent_contract_handoffs
# ---------------------------------------------------------------------------
#
# Guard model: the terminal row is finalized BY the agent itself via `gaia
# contract finalize`, so any agent in the fleet seed (every agent declared under
# agents/ with `contract_handoff_writer: true`) is authorized. Only an identity ABSENT from the seed (a rogue/unseeded dispatch)
# is rejected. The fleet seed and its loader live in gaia.state.permissions
# (`handoff_writer_fleet` / `is_handoff_writer`).
# ---------------------------------------------------------------------------

class HandoffWriteForbidden(PermissionError):
    """Raised when an unseeded dispatch identity attempts to write a handoff row."""


def _assert_dispatch_can_write_handoff() -> None:
    """Allow handoff finalize from any SEEDED fleet agent; block unseeded identities.

    Contract:
    * GAIA_DISPATCH_AGENT unset / empty -> CLI / human / hook context, allowed
      (the harness-agnostic CLI path and the SubagentStop hook both run without
      a dispatch identity set).
    * Set to a seeded fleet identity (any agent under agents/ carrying
      `contract_handoff_writer: true`, plus curator aliases) -> allowed, so a
      subagent may finalize its own handoff.
    * Set to an identity NOT in the fleet seed -> raises HandoffWriteForbidden
      (a rogue / unseeded dispatch).
    """
    from gaia.state.permissions import handoff_writer_fleet, is_handoff_writer

    agent = dispatch_agent_from_env().strip()
    if not agent:
        return
    if is_handoff_writer(agent):
        return
    raise HandoffWriteForbidden(
        f"agent_contract_handoffs writes are forbidden from '{agent}': it is not "
        f"a seeded fleet agent (GAIA_DISPATCH_AGENT={agent!r}). Only agents declared "
        f"under agents/ with `contract_handoff_writer: true` may finalize a "
        f"handoff row. Seeded fleet: {sorted(handoff_writer_fleet())}."
    )


# ---------------------------------------------------------------------------
# Public API: finalize_agent_contract_handoff (v28 -- sole idempotent writer of
# the terminal agent_contract_handoffs row)
# ---------------------------------------------------------------------------
#
# `gaia contract finalize` and the SubagentStop backstop call this same function
# rather than reinventing the UPSERT; its contract:
#
#   Idempotency key: `contract_id` -- the CLI-minted draft/contract id from
#   `gaia.contract.drafts.mint_draft_id` (shape `"{agent_id}.{token}"`; never
#   derived from a harness session id). `agent_contract_handoffs.contract_id`
#   carries a UNIQUE index. This function CONVERGES an existing non-terminal
#   row rather than only DO NOTHING:
#
#       INSERT INTO agent_contract_handoffs (...) VALUES (...)
#       ON CONFLICT(contract_id) DO UPDATE SET <terminal fields>
#       WHERE agent_contract_handoffs.agent_state NOT IN <TERMINAL_PLAN_STATUSES>
#       RETURNING id
#
#   Two shapes of row can pre-exist the finalize: (a) NONE (legacy / no
#   born-at-dispatch) -- the INSERT lands the terminal row directly; (b) a row
#   already exists for this contract_id, either the NASCENT
#   agent_state='DISPATCHED' birth row (see insert_dispatched_handoff) or a
#   PRIOR non-terminal verdict from an earlier finalize call on the SAME draft
#   (IN_PROGRESS, APPROVAL_REQUEST, BLOCKED, NEEDS_INPUT, NEEDS_VERIFICATION --
#   see gaia.state.TERMINAL_PLAN_STATUSES for which values are excluded from
#   this set) -- the DO UPDATE CONVERGES that single row to the newest verdict,
#   so there is still exactly ONE row per turn and no duplicate INSERT. The
#   born-at-dispatch binding columns (plan_task_id, plan_id,
#   parent_handoff_id, kind) and the birth created_at are NOT in the SET list, so
#   convergence preserves them.
#
#   The guard blocks convergence ONLY when the row's CURRENT state is already
#   in TERMINAL_PLAN_STATUSES (COMPLETE) -- the one verdict that must never be
#   overwritten or regressed -- so a paused IN_PROGRESS checkpoint can still
#   converge to its true outcome on a later finalize for the SAME contract_id.
#
#   The `WHERE agent_state NOT IN <TERMINAL_PLAN_STATUSES>` guard is what
#   preserves the write-once-for-COMPLETE + exactly-once-per-verdict invariant
#   under a race: the first writer to COMMIT for a contract_id wins (it
#   inserts, or converges the existing non-terminal row); every subsequent
#   write for the SAME contract_id (a retried `gaia contract finalize`, or a
#   racing SubagentStop hook backstop) is itself free to converge
#   again UNLESS the row is already COMPLETE, in which case the WHERE is
#   false, the UPDATE is skipped, RETURNING yields no row, and the call is a
#   genuine no-op: no duplicate row, no exception, no mutation of the terminal
#   row. finalize+hook-backstop therefore converge to EXACTLY ONE row
#   (never-lost because SOME writer always succeeds first; write-once-COMPLETE
#   because a COMPLETE row is never edited in place). Whichever writer loses
#   the race against an already-COMPLETE row accepts the winner's verdict as-is.
#
#   Only THIS function can produce a clean closure: the born row carries
#   'never_finalized' from birth (insert_dispatched_handoff), the DO UPDATE
#   writes cut_reason last-write-wins, and the default None is what clears it.
#   An agent finalizing its own contract passes nothing; the closure paths
#   (reap / backstop capture / truncation salvage) pass the reason they are
#   closing under, so the row stays marked and `WHERE cut_reason IS NOT NULL`
#   finds it without parsing raw_handoff_json.
#
#   `created` in the result is True when the call inserted the row or converged
#   a non-terminal one, and False with the SAME `handoff_id` when the row was
#   already COMPLETE.
#
#   Permission gate: `_assert_dispatch_can_write_handoff`.
# ---------------------------------------------------------------------------

def finalize_agent_contract_handoff(
    contract_id: str,
    agent_id: str,
    workspace: str,
    agent_state: str,
    raw_handoff_json: str,
    *,
    session_id: str | None = None,
    plan_task_id: int | None = None,
    brief_id: int | None = None,
    cut_reason: str | None = None,
    db_path: "Path | None" = None,
) -> dict:
    """Idempotently write the terminal agent_contract_handoffs row.

    See the module comment immediately above for the full idempotency-key
    contract. In short: INSERT ... ON CONFLICT(contract_id) DO UPDATE ... WHERE
    the row is not terminal, so a call for the same ``contract_id`` never
    creates a second row: it converges a non-terminal row, and is a no-op that
    returns the existing id when the row is already COMPLETE.

    Args:
        contract_id:      The CLI-minted draft/contract id (the idempotency
                          key). Required (raises ValueError if empty).
        agent_id:         Agent identity string, "a" + 16+ hex (see
                          gaia.contract.validator.AGENT_ID_PATTERN_TEXT).
        workspace:        Workspace name (FK -> workspaces.name).
        agent_state:      Resolved agent_state (turn status) from the contract
                          envelope; maps to the agent_contract_handoffs.agent_state
                          column.
        raw_handoff_json: Full contract envelope serialized as JSON string.
        session_id:       Session identifier to attribute the row to (optional).
                          The core never READS a harness variable for this; the
                          value is always SUPPLIED by the caller -- the hook
                          adapter from the event payload, or the CLI from its
                          explicit ``--session-id`` flag.
        plan_task_id:     tasks.id this turn executes (optional), so a finalized
                          contract is attributable to its plan task by query.
                          Supplied the same way as session_id -- by the caller,
                          never read from the environment. A None here NEVER
                          clears a binding already stamped on the row at birth
                          (see the COALESCE in the UPSERT below).
        brief_id:         briefs.id FK (optional).
        cut_reason:       Structural cut marker (gaia.state.CUT_REASONS).
                          DEFAULT None, and that default is the point: this
                          function is the ONLY writer that can produce a CLEAN
                          closure, and it does so precisely by leaving this
                          argument alone. An agent's own `gaia contract
                          finalize` passes nothing here and the row's birth
                          stamp is cleared; a CLOSURE path (reap, backstop
                          capture, truncation salvage) passes the reason it is
                          closing under and the row stays marked. Unlike
                          session_id/plan_task_id this is NOT COALESCEd -- the
                          writer that lands the verdict owns the mark, so a
                          clean finalize cannot leave a stale cut marker behind
                          and a cut cannot silently inherit cleanliness.
        db_path:          Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied", "created": True, "handoff_id": <row id>,
         "contract_id": contract_id} when this call inserted the row or
        converged a non-terminal one.
        {"status": "applied", "created": False, "handoff_id": <existing id>,
         "contract_id": contract_id} when the row was already COMPLETE (the
        no-op).

    Raises:
        ValueError: contract_id is empty/None.
        HandoffWriteForbidden: when GAIA_DISPATCH_AGENT names an unseeded agent
            (see _assert_dispatch_can_write_handoff).
    """
    if not contract_id:
        raise ValueError(
            "finalize_agent_contract_handoff requires a non-empty contract_id "
            "-- it is the idempotency key of the row's UNIQUE constraint."
        )

    # A placeholder session id is NO session id. The UPSERT below merges
    # session_id with COALESCE(excluded, existing) so "a caller that DOES carry
    # a value still wins" -- which turned an agent's invented
    # `gaia contract finalize --session-id unknown` (the subagent is never told
    # its harness session id) into a write that CLOBBERED the real attribution
    # stamped on the row at birth (measured: handoff 10915). Normalizing the
    # placeholder to None keeps the COALESCE semantics intact for every caller
    # that carries a real value while making the placeholder unable to erase one.
    if session_id is not None and session_id.strip().lower() in ("", "unknown"):
        session_id = None

    _assert_dispatch_can_write_handoff()

    spool_key = None
    if cut_reason is not None:
        raw_handoff_json, spool_key = _seal_cut_harness_record(
            contract_id, raw_handoff_json, db_path,
        )

    def _work() -> dict:
        con = _connect(db_path)
        try:
            # BEGIN IMMEDIATE (write-lock-first): acquire the RESERVED write lock
            # up front so two concurrent finalize cycles SERIALIZE at the lock
            # instead of both taking a SHARED read lock and then racing to
            # upgrade to RESERVED -- the classic SQLite two-writers deadlock that
            # a plain deferred BEGIN produces when the body is SELECT-then-INSERT
            # (here: _ensure_workspace_row's SELECT, then the INSERT below). With
            # IMMEDIATE, the second cycle waits (busy_timeout) for the first to
            # commit rather than deadlocking. The contract_id UNIQUE index plus
            # the ON CONFLICT ... WHERE guard below still make a second writer
            # for the SAME contract_id a no-op once the row is terminal.
            con.execute("BEGIN IMMEDIATE")
            try:
                _ensure_workspace_row(con, workspace)
                # SSOT for which agent_state values block further convergence
                # (gaia.state.TERMINAL_PLAN_STATUSES -- currently just COMPLETE).
                # Built as a NOT IN (...) placeholder list rather than a literal
                # so this stays correct if the terminal set ever grows.
                from gaia.state import TERMINAL_PLAN_STATUSES
                _terminal_placeholders = ", ".join("?" for _ in TERMINAL_PLAN_STATUSES)
                stored = con.execute(
                    "SELECT raw_handoff_json FROM agent_contract_handoffs WHERE contract_id = ?",
                    (contract_id,),
                ).fetchone()
                envelope_raw = merge_birth_markers(
                    stored["raw_handoff_json"] if stored else None, raw_handoff_json,
                )
                cur = con.execute(
                    f"""
                    -- v37: the persisted column is `agent_state` (renamed from
                    -- task_status). The Python parameter is now also `agent_state`
                    -- (plan 34 task 4 completed the envelope-field rename
                    -- plan_status -> agent_state); it maps directly to the
                    -- agent_state column here.
                    --
                    -- v37 born-at-dispatch (plan 34 task 5): finalize CONVERGES
                    -- onto an existing row instead of only DO NOTHING. A row may
                    -- already exist for this contract_id because it was BORN at
                    -- dispatch with agent_state='DISPATCHED' (see
                    -- insert_dispatched_handoff), or because an EARLIER finalize
                    -- call for the SAME draft already recorded a non-terminal
                    -- verdict (IN_PROGRESS, APPROVAL_REQUEST, BLOCKED,
                    -- NEEDS_INPUT, NEEDS_VERIFICATION) on a resume. The UPSERT
                    -- therefore:
                    --   * INSERTs a fresh row when none exists (the legacy /
                    --     no-born-at-dispatch path), OR
                    --   * CONVERGES an existing DISPATCHED-or-non-terminal row to
                    --     the newest verdict via DO UPDATE ... WHERE agent_state
                    --     NOT IN <TERMINAL_PLAN_STATUSES>, leaving the
                    --     born-at-dispatch binding columns (plan_task_id,
                    --     plan_id, parent_handoff_id, kind) AND the birth
                    --     created_at untouched -- one row per turn, no duplicate
                    --     INSERT.
                    -- BUG FIXED: this guard used to read
                    -- `WHERE agent_state = 'DISPATCHED'`, which treated ANY
                    -- non-DISPATCHED state as write-blocking -- so a row that
                    -- auto-finalized as IN_PROGRESS mid-loop could never
                    -- converge to its true COMPLETE outcome on a later finalize
                    -- for the SAME contract_id, and the DB lied forever about
                    -- work that had genuinely completed. The guard now blocks
                    -- convergence ONLY when the row's CURRENT state is already
                    -- in TERMINAL_PLAN_STATUSES (COMPLETE): a row that is
                    -- ALREADY COMPLETE (a prior finalize, or -- T9 -- a racing
                    -- hook backstop that got there first) does NOT match the
                    -- WHERE, so the second writer's UPDATE is skipped and
                    -- `RETURNING id` yields no row -> a genuine no-op. This is
                    -- what makes finalize+finalize and finalize+backstop
                    -- converge to EXACTLY ONE row under a race, in either
                    -- arrival order, while a COMPLETE row is still never edited
                    -- in place.
                    --
                    -- ATTRIBUTION COLUMNS ARE MERGED, NOT OVERWRITTEN: both
                    -- session_id and plan_task_id go through COALESCE(excluded,
                    -- existing) so a caller that does not carry a coordinate
                    -- (the CLI finalize of an unbound turn, a backstop capture)
                    -- can never CLEAR one that is already on the row -- most
                    -- importantly the plan_task_id/session_id a born-at-dispatch
                    -- row was stamped with. A caller that DOES carry a value
                    -- still wins, so a later, truer attribution converges
                    -- normally. The other columns keep last-write-wins: they
                    -- describe the turn's outcome, which the newest verdict owns.
                    --
                    -- cut_reason (v39) is deliberately in the LAST-WRITE-WINS
                    -- group, NOT the COALESCE group. Whoever lands the verdict
                    -- owns the mark: an agent's own clean finalize passes NULL
                    -- and thereby CLEARS the birth stamp (this is the only
                    -- statement in the system that can), while a closure path
                    -- passes its reason and the mark stands. COALESCEing it
                    -- would make a clean COMPLETE inherit the birth stamp
                    -- forever, so every healthy turn would read as a cut.
                    INSERT INTO agent_contract_handoffs
                        (contract_id, agent_id, session_id, workspace, brief_id,
                         plan_task_id, agent_state, cut_reason, raw_handoff_json,
                         created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(contract_id) DO UPDATE SET
                        agent_id         = excluded.agent_id,
                        session_id       = COALESCE(excluded.session_id,
                                                    agent_contract_handoffs.session_id),
                        brief_id         = excluded.brief_id,
                        plan_task_id     = COALESCE(excluded.plan_task_id,
                                                    agent_contract_handoffs.plan_task_id),
                        agent_state      = excluded.agent_state,
                        cut_reason       = excluded.cut_reason,
                        raw_handoff_json = excluded.raw_handoff_json
                    WHERE agent_contract_handoffs.agent_state NOT IN ({_terminal_placeholders})
                    RETURNING id
                    """,
                    (
                        contract_id,
                        agent_id,
                        session_id,
                        workspace,
                        brief_id,
                        plan_task_id,
                        agent_state,
                        cut_reason,
                        envelope_raw,
                        _now_iso(),
                        *TERMINAL_PLAN_STATUSES,
                    ),
                )
                # RETURNING yields exactly one row iff THIS call inserted a fresh
                # row OR converged an existing non-terminal row (the WHERE
                # matched); it yields NO row when the UPSERT hit a conflict
                # against an already-COMPLETE row (WHERE false -> DO UPDATE
                # skipped) -- the idempotent no-op. This is deterministic and
                # avoids the ambiguous cur.rowcount of an
                # ON CONFLICT DO UPDATE ... WHERE upsert.
                returned = cur.fetchone()
                if returned is not None:
                    handoff_id = returned["id"]
                    from gaia.store.proposals import record_close

                    record_close(con, handoff_id, envelope_raw)
                    con.commit()
                    # Automatic retention (mirrors episodes): occasionally prune
                    # handoffs older than the 90-day window. Runs on its own
                    # connection after commit, behind a 1/N gate, and swallows
                    # any failure so it can never mask this successful finalize.
                    _maybe_prune_handoffs(db_path=db_path)
                    return {
                        "status": "applied",
                        "created": True,
                        "handoff_id": handoff_id,
                        "contract_id": contract_id,
                    }
                # No returned row -- a terminal row for this contract_id already
                # existed (a prior finalize call, or a racing hook backstop
                # that got there first). Look the winner's row up explicitly and
                # report the no-op with its id.
                existing = con.execute(
                    "SELECT id FROM agent_contract_handoffs WHERE contract_id = ?",
                    (contract_id,),
                ).fetchone()
                con.commit()
                return {
                    "status": "applied",
                    "created": False,
                    "handoff_id": existing["id"] if existing is not None else None,
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    outcome = _retry_on_locked(_work)
    if spool_key and outcome["created"]:
        from gaia.contract import read_spool

        read_spool.discard(spool_key)
    return outcome


def _seal_cut_harness_record(
    contract_id: str, raw_handoff_json: str, db_path: "Path | None",
) -> "tuple[str, str | None]":
    """A cut row's envelope carrying its spooled paths and harness_record, and the harness id whose spool it consumes.

    Every cut lane (reap, backstop capture, truncation salvage) writes through
    finalize, so sealing here is what keeps a turn resumed under the same
    harness id from inheriting the cut turn's calls. Failing to read the tool
    record leaves the envelope as the lane built it: the cut row is still written.
    """
    from gaia.contract.tool_record import seal_cut_record

    try:
        envelope = json.loads(raw_handoff_json)
        if not isinstance(envelope, dict):
            return raw_handoff_json, None
        key = seal_cut_record(envelope, contract_id, db_path=db_path)
    except (TypeError, ValueError, sqlite3.Error):
        return raw_handoff_json, None
    return (json.dumps(envelope), key) if key else (raw_handoff_json, None)


# ---------------------------------------------------------------------------
# Public API: insert_dispatched_handoff (v37 -- born-at-dispatch nascent row)
# ---------------------------------------------------------------------------
#
# The FIRST half of the born-at-dispatch lifecycle: a handoff row is BORN at
# dispatch time -- before the agent produces any contract envelope -- carrying
# agent_state='DISPATCHED' and the four binding coordinates (plan_task_id,
# plan_id, parent_handoff_id, kind) that bind the turn to the plan/task it
# executes.
#
# WHO CLOSES THIS ROW. Two paths reach it, and which one runs is decided by
# whether the turn ADOPTED the identity this row was born under:
#
#   * ADOPTION -- the healthy path. Birth mints a REAL, adoptable identity
#     (hooks/modules/agents/dispatch_identity.py: an ``a``+hex agent_id and a
#     contract_id with the ``{agent_id}.{token}`` draft shape) and injects both
#     halves into the subagent's context. An agent that adopts them
#     (``gaia contract init --agent-id ... --draft-id ...``) finalizes under the
#     SAME contract_id this row carries, so finalize_agent_contract_handoff
#     CONVERGES this very row: one row per turn, binding preserved, nothing left
#     behind and nothing to supersede.
#   * NO ADOPTION -- the degraded path. A turn that never adopts (no identity
#     block reached it, or it minted a rival id anyway) writes its verdict to a
#     DIFFERENT row and leaves this one behind. Closing it then falls to the
#     SubagentStop hook (hooks/modules/agents/handoff_persister.py), the only
#     layer holding both identities: superseded (the turn did produce its own
#     terminal row; this scaffold points at it) or reaped (it never finalized;
#     an honest degraded non-COMPLETE verdict).
#
# A THIRD writer touches this row, before either closure: the incremental mirror
# (mirror_partial_contract_handoff, wired into ``gaia contract set/add/fill``)
# reflects the adopted draft's partial envelope onto it WHILE the turn runs,
# writing raw_handoff_json and nothing else -- never agent_state, never the
# binding. That is what leaves a turn cut before finalize with recoverable
# evidence on the row instead of only a birth envelope.
#
# 'DISPATCHED' is thus a transient ROW state, and a row still in it means the
# turn neither converged it by finalize nor reached the stop hook.
#
# Idempotent by construction (INSERT ... ON CONFLICT(contract_id) DO NOTHING):
# a re-dispatch / re-fire for the SAME contract_id never births a second row
# and never clobbers a row that has already converged to a terminal verdict.
# 'DISPATCHED' is a ROW state only -- never an envelope agent_state value; it
# exists solely to mark "born, not yet closed" so the stop hook can
# tell a turn that produced its own contract from one that never finalized, and
# close each accordingly without ever producing a false COMPLETE.
#
# Same permission gate as finalize (_assert_dispatch_can_write_handoff): only a
# seeded fleet agent (or the gate-less CLI/hook context) may birth a row.
# ---------------------------------------------------------------------------

def insert_dispatched_handoff(
    contract_id: str,
    agent_id: str,
    workspace: str,
    *,
    plan_task_id: int | None = None,
    plan_id: int | None = None,
    parent_handoff_id: int | None = None,
    kind: str | None = None,
    raw_handoff_json: str | None = None,
    session_id: str | None = None,
    brief_id: int | None = None,
    agent_name: str | None = None,
    dispatch_prompt_id: str | None = None,
    dispatch_tool_use_id: str | None = None,
    dispatch_description: str | None = None,
    dispatch_prompt: str | None = None,
    context_anchors: "list | None" = None,
    kernel_sections: "dict | None" = None,
    dispatch_project: str | None = None,
    db_path: "Path | None" = None,
) -> dict:
    """Birth a nascent ``agent_contract_handoffs`` row (agent_state='DISPATCHED').

    See the module comment above for the born-at-dispatch lifecycle. Called at
    dispatch time to stamp the binding before the agent runs; the row later
    CONVERGES to a terminal verdict via
    :func:`finalize_agent_contract_handoff`.

    Args:
        contract_id:       The CLI-minted draft/contract id (idempotency key).
                           Required (raises ValueError if empty).
        agent_id:          Agent identity string, "a" + 16+ hex (see
                           gaia.contract.validator.AGENT_ID_PATTERN_TEXT).
        workspace:         Workspace name (FK -> workspaces.name).
        plan_task_id:      NULLABLE FK -> tasks.id (the plan task this turn runs).
        plan_id:           NULLABLE FK -> plans.id.
        parent_handoff_id: NULLABLE FK -> agent_contract_handoffs.id.
        kind:              Dispatch label (task_execution / verifier / ...).
        raw_handoff_json:  Optional serialized placeholder envelope. Defaults to
                           a minimal born-at-dispatch marker (the column is NOT
                           NULL, but no contract envelope exists yet at birth).
        session_id:        Session id at dispatch time (optional).
        brief_id:          briefs.id FK (optional).
        agent_name:        The dispatched agent's NAME (``gaia-system``,
                           ``gaia-verifier``). Recorded INSIDE the birth envelope,
                           never in the ``agent_id`` column, which holds the
                           minted handle the turn can adopt. The name is what
                           :func:`find_dispatched_row_by_agent_name` matches on so
                           a turn that never adopts its identity can still have
                           its born row found and closed. Ignored when an explicit
                           ``raw_handoff_json`` is supplied (the caller then owns
                           the envelope).
        dispatch_prompt_id:   Host prompt_id of the dispatching PreToolUse event
                              (v43). The primary correlation key
                              :func:`claim_dispatch_row` matches on.
        dispatch_tool_use_id: Host tool_use_id of the Task tool call (v43).
        dispatch_description: Task tool ``description`` parameter (v43); the
                              secondary claim correlation key.
        dispatch_prompt:      Task tool ``prompt`` parameter (v43) -- the turn's
                              goal, rendered into the dispatch kernel.
        context_anchors:      List of context anchors computed at dispatch
                              (v43); JSON-serialized into the column.
        kernel_sections:      Dict with the kernel render payload (role /
                              surface / can_read / can_write, v43);
                              JSON-serialized into the column.
        dispatch_project:     The project the dispatch ran from, as the display
                              string ``"name (/abs/path)"`` (v44), resolved at
                              birth against the workspace's project_identity
                              section; rendered into the kernel's ``project:``
                              field at claim time.
        db_path:           Optional explicit DB path (used by tests).

    Returns:
        {"status": "applied", "created": True, "handoff_id": <new id>,
         "contract_id": contract_id} when this call birthed the row.
        {"status": "applied", "created": False, "handoff_id": <existing id>,
         "contract_id": contract_id} when a row for this contract_id already
        existed (idempotent no-op -- nascent re-birth or an already-converged row).

    Raises:
        ValueError: contract_id is empty/None.
        HandoffWriteForbidden: when GAIA_DISPATCH_AGENT names an unseeded agent.
    """
    if not contract_id:
        raise ValueError(
            "insert_dispatched_handoff requires a non-empty contract_id -- it "
            "is the idempotency key the nascent row is born under."
        )

    _assert_dispatch_can_write_handoff()

    from gaia.state import CUT_REASON_NEVER_FINALIZED

    if raw_handoff_json is None:
        birth_envelope = {"agent_state": "DISPATCHED", "born_at_dispatch": True}
        if agent_name:
            birth_envelope[BIRTH_AGENT_NAME_KEY] = str(agent_name)
        raw_handoff_json = json.dumps(birth_envelope)

    context_anchors_json = (
        json.dumps(list(context_anchors)) if context_anchors else None
    )
    kernel_sections_json = (
        json.dumps(dict(kernel_sections)) if kernel_sections else None
    )

    def _work() -> dict:
        con = _connect(db_path)
        try:
            # BEGIN IMMEDIATE (write-lock-first): same rationale as finalize --
            # serialize concurrent births at the RESERVED lock instead of racing
            # a SHARED->RESERVED upgrade.
            con.execute("BEGIN IMMEDIATE")
            try:
                _ensure_workspace_row(con, workspace)
                cur = con.execute(
                    """
                    -- v39: the row is BORN carrying the cut mark
                    -- ('never_finalized'). Only a finalize that supplies no
                    -- cut_reason clears it, so a turn that never finalizes --
                    -- including one cut so hard that SubagentStop never fires
                    -- and no closure path ever touches this row -- stays
                    -- structurally marked with no further write required.
                    INSERT INTO agent_contract_handoffs
                        (contract_id, agent_id, session_id, workspace, brief_id,
                         plan_task_id, plan_id, parent_handoff_id, kind,
                         dispatch_prompt_id, dispatch_tool_use_id,
                         dispatch_description, dispatch_prompt,
                         context_anchors, kernel_sections, dispatch_project,
                         agent_state, cut_reason, raw_handoff_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'DISPATCHED', ?, ?, ?)
                    ON CONFLICT(contract_id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        contract_id,
                        agent_id,
                        session_id,
                        workspace,
                        brief_id,
                        plan_task_id,
                        plan_id,
                        parent_handoff_id,
                        kind,
                        dispatch_prompt_id,
                        dispatch_tool_use_id,
                        dispatch_description,
                        dispatch_prompt,
                        context_anchors_json,
                        kernel_sections_json,
                        dispatch_project,
                        CUT_REASON_NEVER_FINALIZED,
                        raw_handoff_json,
                        _now_iso(),
                    ),
                )
                returned = cur.fetchone()
                if returned is not None:
                    handoff_id = returned["id"]
                    con.commit()
                    return {
                        "status": "applied",
                        "created": True,
                        "handoff_id": handoff_id,
                        "contract_id": contract_id,
                    }
                # A row already exists for this contract_id (idempotent no-op):
                # a re-dispatch, or the row already converged to a terminal
                # verdict. Never clobber it -- birth is write-once.
                existing = con.execute(
                    "SELECT id FROM agent_contract_handoffs WHERE contract_id = ?",
                    (contract_id,),
                ).fetchone()
                con.commit()
                return {
                    "status": "applied",
                    "created": False,
                    "handoff_id": existing["id"] if existing is not None else None,
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def agent_contract_handoff_exists(
    contract_id: str,
    *,
    db_path: "Path | None" = None,
) -> bool:
    """Return True iff ANY row exists for ``contract_id``.

    Read-only helper exposing the existence check. Kept here (rather than inlined in
    the hook) so callers share the SAME notion of existence that
    :func:`finalize_agent_contract_handoff` relies on (the `contract_id` UNIQUE
    index) -- no separate query to keep in sync.

    NOTE: this returns True for a NASCENT row too -- one
    born at dispatch with ``agent_state='DISPATCHED'`` that has not yet
    converged to a terminal verdict. A caller that means "did the agent
    FINALIZE a terminal row" must use :func:`agent_contract_handoff_finalized`
    instead; "any row exists" and "a terminal row exists" only coincide when no
    born-at-dispatch nascent row is in play.

    Args:
        contract_id: The draft/contract id to check. A falsy value always
            returns False (there is nothing to look up).
        db_path:     Optional explicit DB path (used by tests).

    Returns:
        True iff a row with this contract_id exists (nascent OR terminal);
        False otherwise (including when contract_id is empty/None).
    """
    if not contract_id:
        return False
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT 1 FROM agent_contract_handoffs WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
        return row is not None
    finally:
        con.close()


def agent_contract_handoff_state(
    contract_id: str,
    *,
    db_path: "Path | None" = None,
) -> "str | None":
    """Return the current ``agent_state`` of the row for ``contract_id``, or None.

    The states a caller cares about:

      * None            -- no row exists at all for this contract_id.
      * 'DISPATCHED'    -- a NASCENT row was born at dispatch but has not yet
                           converged to a terminal verdict (the agent is still
                           running, or crashed before finalize -- an ORPHAN that
                           the backstop/reaper must reconcile).
      * anything else   -- a TERMINAL verdict is already recorded (the agent's
                           own finalize, or a prior backstop) -- the row is done.

    The backstop uses this to tell "no row yet" (write a degraded row) from
    "orphaned DISPATCHED" (reap: converge to a degraded NON-COMPLETE verdict)
    from "already terminal" (stay passive).

    Args:
        contract_id: The draft/contract id to inspect. A falsy value returns None.
        db_path:     Optional explicit DB path (used by tests).

    Returns:
        The ``agent_state`` string of the row, or None when no row exists.
    """
    if not contract_id:
        return None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT agent_state FROM agent_contract_handoffs "
            "WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
        return row["agent_state"] if row is not None else None
    finally:
        con.close()


def agent_contract_handoff_finalized(
    contract_id: str,
    *,
    db_path: "Path | None" = None,
) -> bool:
    """Return True iff a TERMINAL (non-DISPATCHED) row exists for ``contract_id``.

    The "did the agent FINALIZE" question, distinct from
    :func:`agent_contract_handoff_exists` ("does ANY row exist"): a nascent row
    born at dispatch (``agent_state='DISPATCHED'``) exists but is NOT finalized.
    The SubagentStop reconstruction of a missing fence keys on THIS notion -- a
    nascent row must not be mistaken for a completed one.

    Args:
        contract_id: The draft/contract id to check. A falsy value returns False.
        db_path:     Optional explicit DB path (used by tests).

    Returns:
        True iff a row exists whose ``agent_state`` is a terminal verdict (any
        value other than 'DISPATCHED'); False otherwise.
    """
    state = agent_contract_handoff_state(contract_id, db_path=db_path)
    return state is not None and state != "DISPATCHED"


def agent_contract_handoff_closed_clean(contract_id: str, *, db_path: "Path | None" = None) -> bool:
    """True iff the row for ``contract_id`` already holds a clean close: a verdict other than DISPATCHED and no cut mark."""
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT agent_state, cut_reason FROM agent_contract_handoffs WHERE contract_id = ?",
            (contract_id,),
        ).fetchone()
    finally:
        con.close()
    return row is not None and row[0] != "DISPATCHED" and row[1] is None


def agent_contract_handoff_envelope(
    contract_id: str,
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Return the envelope stored in the row's ``raw_handoff_json``, or None.

    The row-side counterpart of ``gaia.contract.drafts.load_draft``. The two
    read the SAME envelope from two different substrates, and only this one
    survives ``contract_drafts_gc`` reclaiming the on-disk draft: a draft is
    collectable precisely BECAUSE its turn is already durable here, so any
    reader that still needs the file after finalize is reading the copy with
    the shorter life.

    Returns None when no row exists, when the column is empty, or when it does
    not parse as a JSON object -- never a partial or fabricated envelope, so a
    caller can tell "nothing recoverable" from "recovered something empty".

    Args:
        contract_id: The draft/contract id to read. A falsy value returns None.
        db_path:     Optional explicit DB path (used by tests).
    """
    if not contract_id:
        return None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT raw_handoff_json FROM agent_contract_handoffs "
            "WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    try:
        envelope = json.loads(row["raw_handoff_json"] or "null")
    except (TypeError, ValueError):
        return None
    return envelope if isinstance(envelope, dict) else None


# Enough rows to see a continuation chain whole rather than truncate it into a
# false ambiguity; mirrors the bridge's own bound in
# modules.agents.handoff_persister._HARNESS_ID_ROW_FETCH_LIMIT.
_HANDLE_ROW_FETCH_LIMIT = 16


def find_finalized_handoff_by_agent_id(
    agent_id: str,
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """The finalized row of the turn a MINTED agent id keys, or None.

    The row-side counterpart of ``gaia.contract.drafts.resolve_draft_id``,
    which locates the same turn by globbing the drafts directory and therefore
    stops answering the moment ``contract_drafts_gc`` reclaims the file -- for a
    finalized turn, exactly the file that is collectable. Matching is on the
    ``{agent_id}.{token}`` shape of ``contract_id``, so it needs nothing but the
    handle.

    Ambiguity is DECLINED, never resolved by recency, for the reason
    ``resolve_draft_id`` declines it: the handle is minted per turn with no
    uniqueness mechanism, so two finalized rows under one handle are two
    unrelated turns and the most recent is a coin flip. A continuation chain is
    not an ambiguity and is collapsed to its live link first
    (:func:`collapse_continuation_chains`).

    Args:
        agent_id: The minted handle. A falsy value returns None.
        db_path:  Optional explicit DB path (used by tests).
    """
    if not agent_id:
        return None
    escaped = (
        str(agent_id).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    con = _connect(db_path)
    try:
        rows = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM agent_contract_handoffs "
                "WHERE contract_id LIKE ? ESCAPE '\\' AND agent_state != 'DISPATCHED' "
                "ORDER BY created_at DESC LIMIT ?",
                (f"{escaped}.%", _HANDLE_ROW_FETCH_LIMIT),
            ).fetchall()
        ]
    finally:
        con.close()
    rows = collapse_continuation_chains(rows)
    if len(rows) != 1:
        return None
    return rows[0]


def find_orphaned_dispatched_handoff(
    session_id: "str | None",
    agent_id: "str | Iterable[str] | None",
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Locate a nascent DISPATCHED row for ``(session_id, agent_id)``, or None.

    The reaper's orphan-discovery
    query. A row born at dispatch is keyed by its ``contract_id``, which a caller
    that did not observe the dispatch cannot reconstruct, so the orphan is found
    instead by the coordinate pair the birth DOES stamp: ``session_id`` +
    ``agent_id``.

    WHICH IDENTITY ``agent_id`` HOLDS -- pass every candidate you have. Since the
    dispatch began minting a real, adoptable identity
    (``modules.agents.dispatch_identity.mint_dispatch_identity``), this column
    carries a MINTED handle (``gaia.contract.validator.AGENT_ID_PATTERN_TEXT``),
    the same space every other writer on this table uses; the agent's NAME lives
    in the birth ENVELOPE under :data:`BIRTH_AGENT_NAME_KEY`, which is what
    :func:`find_dispatched_row_by_agent_name` matches on. Older rows still hold
    the agent NAME in this column, and a search by one shape matches nothing in
    a row carrying the other. So ``agent_id`` accepts EITHER a single identity
    OR an iterable of candidate identities, matched with IN (...): a caller that
    does not know which shape the row carries passes both.

    Only rows still in the 'DISPATCHED' ROW state are returned: a row that has
    already converged to a terminal verdict is not an orphan and is skipped. The
    most-recent (highest id) match is returned when several exist -- so a stale
    orphan from an earlier session is never reaped in place of the live turn's.

    Args:
        session_id: The dispatch session id (falsy -> None: nothing to match).
        agent_id:   The agent identity stamped at dispatch, or an iterable of
                    candidate identities to match against (falsy -> None).
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        ``{"id": int, "contract_id": str, "agent_id": str,
        "plan_task_id": int | None, "workspace": str | None,
        "dispatch_project": str | None}`` of the orphaned nascent row, or None when
        no DISPATCHED row exists for that (session, agent) pair. ``agent_id`` is
        the identity the row was BORN under: a closer must preserve it rather
        than restamp the row with whichever candidate it searched by, or a row
        born under a minted handle would be rewritten to an agent NAME that no
        contract validator accepts.
    """
    if not session_id or not agent_id:
        return None
    if isinstance(agent_id, str):
        candidates = [agent_id]
    else:
        candidates = [str(a) for a in agent_id if a]
    if not candidates:
        return None
    con = _connect(db_path)
    try:
        placeholders = ", ".join("?" for _ in candidates)
        row = con.execute(
            f"SELECT id, contract_id, agent_id, plan_task_id, "
            f"workspace, dispatch_project "
            f"FROM agent_contract_handoffs "
            f"WHERE agent_state = 'DISPATCHED' AND session_id = ? "
            f"AND agent_id IN ({placeholders}) "
            f"ORDER BY id DESC LIMIT 1",
            (session_id, *candidates),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "contract_id": row["contract_id"],
            "agent_id": row["agent_id"],
            "plan_task_id": row["plan_task_id"],
            "workspace": row["workspace"],
            "dispatch_project": row["dispatch_project"],
        }
    finally:
        con.close()


# The key under which :func:`insert_dispatched_handoff` records the dispatched
# agent's NAME inside the birth envelope. It is a JSON field rather than a column
# because the name is dispatch metadata, not row identity: the identity columns
# hold the minted handle the turn adopts, and adding a column would need a
# migration for a fact the birth envelope can already carry.
BIRTH_AGENT_NAME_KEY = "agent_name"

# The birth-envelope name lane reads the marker only from rows whose
# raw_handoff_json is valid JSON: the column is free text as far as SQLite is
# concerned, and a bare json_extract over a malformed value aborts the WHOLE
# query rather than skipping that row.
_BIRTH_AGENT_NAME_SQL = (
    "CASE WHEN json_valid(raw_handoff_json) "
    "THEN json_extract(raw_handoff_json, '$." + BIRTH_AGENT_NAME_KEY + "') END"
)


def find_dispatched_row_by_agent_name(
    session_id: "str | None",
    agent_name: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Locate the SOLE nascent DISPATCHED row born for ``agent_name`` in a session.

    The fallback lane for a turn that never ADOPTED the identity minted for it at
    dispatch. Since the born row's ``agent_id`` column holds that minted
    handle (not the agent's name), an unadopting turn shares no identifier with
    its own row: the agent minted an unrelated handle of its own, so neither the
    row's ``contract_id`` nor its ``agent_id`` can be reached from anything the
    turn produced. The dispatched NAME, recorded in the birth envelope
    (:data:`BIRTH_AGENT_NAME_KEY`), is the one coordinate both sides still share.

    REFUSES TO GUESS, and that is the whole design of this lane. A name is not
    unique per dispatch: two concurrent dispatches of the same agent type in one
    session each birth a row carrying the SAME name. Returning the most recent of
    them would close a row that belongs to a sibling turn that is still running --
    reaping a live dispatch, the exact corruption the minted identity exists to
    prevent. So this returns a row ONLY when the match is unambiguous: exactly one
    DISPATCHED row for that (session, name). Two or more -> None, and the rows are
    left in 'DISPATCHED' for the closure paths that can tell them apart.

    Args:
        session_id: The dispatch session id (falsy -> None: nothing to match).
        agent_name: The dispatched agent's name (falsy -> None).
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        ``{"id": int, "contract_id": str, "agent_id": str,
        "plan_task_id": int | None, "workspace": str | None,
        "dispatch_project": str | None}`` when exactly one row matches; None when
        none or several do.
    """
    if not session_id or not agent_name:
        return None
    con = _connect(db_path)
    try:
        rows = con.execute(
            f"SELECT id, contract_id, agent_id, plan_task_id, "
            f"workspace, dispatch_project "
            f"FROM agent_contract_handoffs "
            f"WHERE agent_state = 'DISPATCHED' AND session_id = ? "
            f"AND {_BIRTH_AGENT_NAME_SQL} = ? "
            f"ORDER BY id DESC LIMIT 2",
            (session_id, str(agent_name)),
        ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        return {
            "id": row["id"],
            "contract_id": row["contract_id"],
            "agent_id": row["agent_id"],
            "plan_task_id": row["plan_task_id"],
            "workspace": row["workspace"],
            "dispatch_project": row["dispatch_project"],
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: claim_dispatch_row (atomic dispatch->start correlation)
# ---------------------------------------------------------------------------
#
# SubagentStart holds the host's own coordinates (prompt_id, task_description,
# agent_type) but not the contract_id the row was born under. This claim is the
# DB-backed bridge that replaces guessing: it correlates the starting subagent
# to its born row by the dispatch coordinates persisted at birth and CLAIMS it
# atomically (claimed_at, UPDATE ... WHERE claimed_at IS NULL), so two
# concurrent starts can never both take the same row.
#
# Correlation is layered, and the layers only ever NARROW -- never invent:
#   (0) EXACT BY CALLID -- when the claiming host reports the dispatch_tool_use_id
#       of the Task/Agent call that started this turn, an unclaimed row born
#       under that exact id (scoped by agent name when given) is claimed
#       directly, ahead of every other layer: a host's own call id is a
#       stronger correlation key than the prompt_id/description pair a host
#       without one falls back to. A row already claimed under that id (a
#       duplicate start notification for the same call) is refused (None)
#       without falling through -- resolving it via (a)/(b) instead would
#       misclaim an unrelated identical sibling that happens to still be
#       unclaimed. A call id that never birthed any row (a host that reports
#       one the birth pipeline did not capture) falls through to (a) exactly
#       as when no call id is given.
#   (a) EXACT -- dispatch_prompt_id and/or dispatch_description equality
#       (always additionally scoped by the birth-envelope agent name when the
#       caller provides one);
#   (b) FIFO -- several candidates that are INDISTINGUISHABLE by (a) are claimed
#       oldest-first (ORDER BY created_at ASC, id ASC), but ONLY when their
#       material signatures all agree (identical dispatches: any assignment is
#       equivalent). EXCEPTION, scoped to the callID discipline: when the claim
#       supplied a dispatch_tool_use_id that (0) could not resolve (a stale or
#       unmatched id, never "no id given at all"), and the surviving identical
#       candidates were themselves born carrying a dispatch_tool_use_id, FIFO is
#       refused (None) instead of guessed -- a host capable of exact
#       correlation that missed is a stronger ambiguity signal than a host that
#       never reports one, and guessing here risks binding the wrong sibling.
#       A claim that supplies no call id at all (a Claude Code start) never
#       enters this exception and keeps resolving FIFO exactly as before;
#   (c) GUARD -- several candidates whose material signatures DIVERGE mean the
#       correlation would be a guess between genuinely different turns. Nothing
#       is claimed; a critical `dispatch_correlation_ambiguous` anomaly and a
#       warning harness_event are written so the miss is loud, and the turn
#       starts with the unresolved block until a claim by call id resolves it.
#
# A signature is (kind, plan_task_id, plan_id, parent_handoff_id, brief_id,
# sha256(dispatch_prompt)) -- the coordinates that make two dispatches
# materially different even when their correlation keys collide.
# ---------------------------------------------------------------------------

# The anomaly/event identifiers the (c) guard writes under. Named here so tests
# and readers key on the constant, not on a prose string.
DISPATCH_CORRELATION_AMBIGUOUS_ANOMALY = "dispatch_correlation_ambiguous"
DISPATCH_CORRELATION_AMBIGUOUS_EVENT = "dispatch.correlation_ambiguous"

_DISPATCH_SIGNATURE_COLUMNS = (
    "kind",
    "plan_task_id",
    "plan_id",
    "parent_handoff_id",
    "brief_id",
)

# Columns returned to the claimer -- everything the dispatch kernel renders
# from, plus the identity/binding coordinates the caller stamps or logs.
_CLAIM_ROW_COLUMNS = (
    "id",
    "contract_id",
    "agent_id",
    "session_id",
    "workspace",
    "brief_id",
    "plan_task_id",
    "plan_id",
    "parent_handoff_id",
    "kind",
    "dispatch_prompt_id",
    "dispatch_tool_use_id",
    "dispatch_description",
    "dispatch_prompt",
    "claimed_at",
    "context_anchors",
    "kernel_sections",
    "dispatch_project",
    "created_at",
)


def _dispatch_signature(row: sqlite3.Row) -> tuple:
    """Material signature of a born row -- see the module comment above."""
    prompt = row["dispatch_prompt"] or ""
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    return tuple(row[col] for col in _DISPATCH_SIGNATURE_COLUMNS) + (digest,)


def _record_claim_ambiguity(
    candidates: "list[sqlite3.Row]",
    *,
    agent_name: "str | None",
    dispatch_prompt_id: "str | None",
    dispatch_description: "str | None",
    db_path: "Path | None",
) -> None:
    """Write the critical anomaly + warning event for a divergent-signature
    claim. Best-effort: the guard's REFUSAL is the load-bearing behavior; a
    failed telemetry write must not turn it into an exception."""
    workspace = candidates[0]["workspace"] if candidates else "global"
    contract_ids = [c["contract_id"] for c in candidates]
    payload = {
        "agent_name": agent_name,
        "dispatch_prompt_id": dispatch_prompt_id,
        "dispatch_description": dispatch_description,
        "candidate_contract_ids": contract_ids,
    }
    message = (
        f"claim_dispatch_row: {len(candidates)} unclaimed DISPATCHED rows match "
        f"the correlation keys but their material signatures diverge -- "
        f"refusing to claim (candidates: {', '.join(contract_ids)})"
    )
    try:
        # episode_anomalies is a child of episodes (FK), so the anomaly needs a
        # minimal parent episode to hang off; the guard mints one per refusal.
        episode_id = f"claim-ambiguous-{os.urandom(8).hex()}"
        insert_episode(
            workspace,
            episode_id,
            {"type": "dispatch_correlation", "agent": agent_name,
             "title": "ambiguous dispatch claim"},
            db_path=db_path,
        )
        insert_episode_anomaly(
            workspace,
            episode_id,
            {
                "type": DISPATCH_CORRELATION_AMBIGUOUS_ANOMALY,
                "severity": "critical",
                "message": message,
                "payload": payload,
            },
            db_path=db_path,
        )
    except Exception:
        pass  # telemetry must never turn the guard's refusal into an error
    try:
        write_harness_event(
            event_type=DISPATCH_CORRELATION_AMBIGUOUS_EVENT,
            source="store",
            agent=agent_name,
            result=message,
            severity="warning",
            meta=payload,
            workspace=workspace,
            db_path=db_path,
        )
    except Exception:
        pass  # same contract as the anomaly write above


def claim_dispatch_row(
    *,
    agent_name: "str | None" = None,
    dispatch_prompt_id: "str | None" = None,
    dispatch_description: "str | None" = None,
    dispatch_tool_use_id: "str | None" = None,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Atomically claim the born row this subagent start correlates to.

    See the module comment above for the (0)/(a)/(b)/(c) correlation ladder.
    Requires at least one correlation key (``dispatch_tool_use_id``,
    ``dispatch_prompt_id`` or ``dispatch_description``): with none of them
    there is nothing exact to match and a claim would be a guess, so the
    function returns None.

    Args:
        agent_name:           The dispatched agent's NAME (birth-envelope
                              coordinate); scopes every layer when provided.
        dispatch_prompt_id:   Host prompt_id observed at SubagentStart.
        dispatch_description: The starting Agent call's description, when the host reports it.
        dispatch_tool_use_id: Host call id of the Task/Agent call that started
                              this turn, when the host reports one at start
                              (layer 0); a host that reports none passes None
                              and the ladder starts at layer (a).
        db_path:              Optional explicit DB path (used by tests).

    Returns:
        The claimed row as a dict (``_CLAIM_ROW_COLUMNS``, with ``claimed_at``
        set and ``context_anchors``/``kernel_sections`` still JSON strings), or
        None when nothing was claimed -- no candidate, an ambiguity refusal, or
        a lost race. None always means "fall back", never an error.
    """
    if not dispatch_prompt_id and not dispatch_description and not dispatch_tool_use_id:
        return None

    def _candidates(con: sqlite3.Connection) -> "list[sqlite3.Row]":
        select = (
            f"SELECT {', '.join(_CLAIM_ROW_COLUMNS)} "
            "FROM agent_contract_handoffs "
            "WHERE agent_state = 'DISPATCHED' AND claimed_at IS NULL"
        )
        name_clause = f" AND {_BIRTH_AGENT_NAME_SQL} = ?" if agent_name else ""
        order = " ORDER BY created_at ASC, id ASC"

        def _query(clause: str, params: tuple) -> "list[sqlite3.Row]":
            full_params = params + ((str(agent_name),) if agent_name else ())
            return con.execute(
                select + clause + name_clause + order, full_params
            ).fetchall()

        # Layer (a), most exact first: prompt_id + description together, then
        # each alone. The first non-empty result set wins -- narrower keys are
        # never diluted by a broader retry.
        if dispatch_prompt_id and dispatch_description:
            rows = _query(
                " AND dispatch_prompt_id = ? AND dispatch_description = ?",
                (dispatch_prompt_id, dispatch_description),
            )
            if rows:
                return rows
        if dispatch_prompt_id:
            rows = _query(
                " AND dispatch_prompt_id = ?", (dispatch_prompt_id,)
            )
            if rows:
                return rows
        if dispatch_description:
            rows = _query(
                " AND dispatch_description = ?", (dispatch_description,)
            )
            if rows:
                return rows
        return []

    def _tool_use_id_rows(con: sqlite3.Connection) -> "list[sqlite3.Row]":
        if not dispatch_tool_use_id:
            return []
        select = (
            f"SELECT {', '.join(_CLAIM_ROW_COLUMNS)} "
            "FROM agent_contract_handoffs "
            "WHERE agent_state = 'DISPATCHED' AND claimed_at IS NULL "
            "AND dispatch_tool_use_id = ?"
        )
        params: tuple = (dispatch_tool_use_id,)
        if agent_name:
            select += f" AND {_BIRTH_AGENT_NAME_SQL} = ?"
            params += (str(agent_name),)
        select += " ORDER BY created_at ASC, id ASC"
        return con.execute(select, params).fetchall()

    def _tool_use_id_already_bound(con: sqlite3.Connection) -> bool:
        """True iff some row, in any claim state, was born under
        ``dispatch_tool_use_id`` -- tells "never birthed" (fall through to
        (a)) apart from "already claimed" (a duplicate start notification for
        the same call; refuse rather than fall through, which could misclaim
        an unrelated identical sibling that is still unclaimed)."""
        row = con.execute(
            "SELECT 1 FROM agent_contract_handoffs "
            "WHERE dispatch_tool_use_id = ? LIMIT 1",
            (dispatch_tool_use_id,),
        ).fetchone()
        return row is not None

    def _work() -> "dict | None":
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                # Layer (0): exact by callID, ahead of (a)/(b)/(c).
                rows = _tool_use_id_rows(con)
                claimed_by_callid = bool(rows)
                if not rows and dispatch_tool_use_id and _tool_use_id_already_bound(con):
                    con.commit()
                    return None
                if not rows:
                    rows = _candidates(con)
                if not rows:
                    con.commit()
                    return None
                if len(rows) > 1:
                    signatures = {_dispatch_signature(r) for r in rows}
                    if len(signatures) > 1:
                        # Layer (c): divergent turns behind one key -- refuse.
                        con.commit()
                        _record_claim_ambiguity(
                            rows,
                            agent_name=agent_name,
                            dispatch_prompt_id=dispatch_prompt_id,
                            dispatch_description=dispatch_description,
                            db_path=db_path,
                        )
                        return None
                    if (
                        not claimed_by_callid
                        and dispatch_tool_use_id
                        and any(r["dispatch_tool_use_id"] for r in rows)
                    ):
                        # Layer (b) exception, scoped to the callID discipline:
                        # the claim's own call id could not be resolved by (0)
                        # and the identical survivors were themselves born
                        # under a call id -- decline rather than guess FIFO.
                        con.commit()
                        return None
                # Layer (b): single candidate, or identical siblings -- FIFO.
                chosen = rows[0]
                claimed_at = _now_iso()
                cur = con.execute(
                    "UPDATE agent_contract_handoffs SET claimed_at = ? "
                    "WHERE id = ? AND claimed_at IS NULL",
                    (claimed_at, chosen["id"]),
                )
                if cur.rowcount != 1:
                    # Lost a race with a concurrent claimer -- fall back rather
                    # than retry into someone else's row.
                    con.commit()
                    return None
                con.commit()
                claimed = {col: chosen[col] for col in _CLAIM_ROW_COLUMNS}
                claimed["claimed_at"] = claimed_at
                return claimed
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def unclaimed_dispatch_rows(
    *,
    agent_name: "str | None",
    dispatch_prompt_id: "str | None",
    db_path: "Path | None" = None,
) -> "list[dict]":
    """The ``contract_id``, ``dispatch_description`` and ``dispatch_prompt`` of each claimable row, oldest first."""
    if not agent_name or not dispatch_prompt_id:
        return []
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT contract_id, dispatch_description, dispatch_prompt "
            "FROM agent_contract_handoffs "
            "WHERE agent_state = 'DISPATCHED' AND claimed_at IS NULL "
            f"AND dispatch_prompt_id = ? AND {_BIRTH_AGENT_NAME_SQL} = ? "
            "ORDER BY created_at ASC, id ASC",
            (dispatch_prompt_id, str(agent_name)),
        ).fetchall()
    finally:
        con.close()
    return [dict(row) for row in rows]


def is_born_at_dispatch_row(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> bool:
    """Return True iff the row for ``contract_id`` carries a dispatch binding column.

    False is not proof the row never came from a dispatch: a free dispatch with
    no plan coordinates leaves all three columns NULL.

    Structural, not textual: ``kind``, ``plan_id`` and ``parent_handoff_id`` are
    written only by :func:`insert_dispatched_handoff` and by
    :func:`open_contract_continuation`, which copies them onto a link
    (``_CONTINUATION_CONSTRAINT_COLUMNS``). A finalize neither sets them on
    insert nor touches them on convergence, so any of the three being present
    means this row started as a dispatch or continues one that did. Reading the
    birth envelope instead would not survive adoption -- finalize replaces
    ``raw_handoff_json`` wholesale, so the birth marker inside it is gone
    precisely in the case a caller most needs to recognize.

    A LINK ANSWERS TRUE, and must: a resumption is the same turn, still holding
    the dispatch identity it adopted. Answering by the row alone made a resumed
    turn look like one that never adopted -- see the comment on
    ``_CONTINUATION_CONSTRAINT_COLUMNS`` for what the closure then did to a
    concurrent sibling's live dispatch.

    The caller that needs this is the born-row closure: when the turn's OWN
    contract row is itself a born row, the turn adopted its dispatch identity and
    there is no separate scaffold left to close. Skipping the closure's
    last-resort name lane in that case is what stops a finished turn from closing
    the row of a concurrent sibling that is still running.
    """
    if not contract_id:
        return False
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT kind, plan_id, parent_handoff_id "
            "FROM agent_contract_handoffs WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
        if row is None:
            return False
        return any(
            row[column] is not None
            for column in ("kind", "plan_id", "parent_handoff_id")
        )
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: mirror_partial_contract_handoff (incremental fill -> the row)
# ---------------------------------------------------------------------------
#
# `gaia contract set/add/fill` write the draft under
# ``data_dir()/contract_drafts/`` and MIRROR the partial envelope onto the
# turn's own already-born row as it is built, so the row carries recoverable
# partial evidence at every point of the turn, not only after finalize.
#
# It is a strictly WEAKER writer than finalize, by construction -- four
# properties, each enforced by the shape of the statement rather than by a
# caller's discipline:
#
#   * NEVER CREATES. The statement is an UPDATE, not an UPSERT. A draft with no
#     row (a turn that minted its own identity instead of adopting the one born
#     for it, or a plain CLI use with no dispatch behind it) mirrors to nothing:
#     the disk write still happened and this is a silent no-op. Birth stays the
#     sole business of insert_dispatched_handoff and finalize.
#   * NEVER TOUCHES A ROW WHOSE TURN ALREADY CLOSED. The guard is
#     ``agent_state NOT IN <CLOSED_TURN_PLAN_STATUSES>``, NOT the narrower
#     TERMINAL_PLAN_STATUSES finalize converges under: a producer that closed
#     NEEDS_VERIFICATION is not terminal, so a mirror under the narrower guard
#     would MERGE the same agent's next assignment into the record an
#     independent verifier is about to read. Evidence is per-turn; a turn
#     that ended accepts none. This is the second layer -- `gaia contract
#     set/add/fill` already diverts such a write into a continuation before it
#     gets here (bin/cli/contract.py::_plan_continuation) -- and it is what makes
#     the property hold for any caller, not only the disciplined one. It does NOT
#     restrict the verifier: a truer verdict arrives through finalize, which is a
#     different writer with its own, deliberately narrower, guard.
#   * NEVER MOVES THE ROW'S STATE OR ITS BINDING. ``raw_handoff_json`` is the
#     ONLY column in the SET list. agent_state stays exactly where it was --
#     which is load-bearing, not incidental: a row mirrored out of 'DISPATCHED'
#     would vanish from find_orphaned_dispatched_handoff (no reap) and from
#     dispatched_binding_plan_task_id (the blind-verification gate would read the
#     turn as UNBOUND and let a plan-task-bound producer self-COMPLETE). The
#     binding columns (plan_task_id, plan_id, parent_handoff_id, kind), the
#     attribution (session_id) and the birth created_at are untouched for the
#     same reason finalize's DO UPDATE leaves them alone.
#   * NEVER CLEARS THE CUT MARK. cut_reason is not in the SET list either,
#     so mirroring evidence onto a row does NOT make it look cleanly closed. This
#     is what keeps the two halves consistent: a turn cut after several
#     `set`/`add`/`fill` calls leaves a row that BOTH carries its partial
#     evidence AND still reads as a cut. Only finalize earns the clean state.
#
# Birth markers survive every envelope rewrite. The birth envelope carries the
# dispatched agent's NAME (BIRTH_AGENT_NAME_KEY) and the born_at_dispatch flag.
# The closure's last-resort lane (find_dispatched_row_by_agent_name) matches on
# that name inside a still-DISPATCHED row, and the CLI judges a caller turn as
# the agent it names (gaia.agent_identity.caller_agent), a resumed turn
# included, whose continuation row inherits the marks from its parent. So the
# mirror, finalize and the cut reconcile all carry the stored marks forward.
# ---------------------------------------------------------------------------

# Top-level keys of the birth envelope every rewrite carries forward (see the
# module comment above). They are dispatch metadata, not contract fields, so a
# partial envelope never produces them on its own.
_BIRTH_MARKER_KEYS = ("born_at_dispatch", BIRTH_AGENT_NAME_KEY)


def merge_birth_markers(existing_raw: "str | None", envelope_raw: str) -> str:
    """Return ``envelope_raw`` carrying the birth marks the stored ``existing_raw`` holds.

    A stored mark wins over the envelope's own, and an agent name the stored
    row does not hold is dropped: the CLI judges a caller turn as the agent its
    row names, so that name is the hook's, written at birth, never a turn's.
    An envelope that is not a JSON object is returned unchanged -- every writer
    degrades to "write the envelope as-is", never to a failed write.
    """
    try:
        envelope = json.loads(envelope_raw)
    except (TypeError, ValueError):
        return envelope_raw
    if not isinstance(envelope, dict):
        return envelope_raw
    try:
        stored = json.loads(existing_raw) if existing_raw else {}
    except (TypeError, ValueError):
        stored = {}
    stored = stored if isinstance(stored, dict) else {}
    merged = {key: value for key, value in envelope.items() if key != BIRTH_AGENT_NAME_KEY}
    merged.update({key: stored[key] for key in _BIRTH_MARKER_KEYS if key in stored})
    return envelope_raw if merged == envelope else json.dumps(merged)


def mirror_partial_contract_handoff(
    contract_id: "str | None",
    raw_handoff_json: str,
    *,
    db_path: "Path | None" = None,
) -> dict:
    """Mirror a PARTIAL contract envelope onto a row whose turn is still open.

    See the module comment above for the invariants this writer is shaped around
    (never creates, never touches a row whose turn already closed, never moves
    the row's state or binding). Called best-effort from ``gaia contract
    set/add/fill`` after the draft has been validated and persisted to disk, so
    the row tracks the draft while the turn is still running.

    Args:
        contract_id:      The draft/contract id the turn is building under. A
                          falsy value is a no-op (nothing to key on) rather than
                          an error -- this runs on a best-effort seam.
        raw_handoff_json: The partial envelope, serialized. Validated by the
                          caller BEFORE it gets here; this writer does not
                          re-validate, it only persists what the draft holds.
        db_path:          Optional explicit DB path (used by tests).

    Returns:
        ``{"status": "applied", "handoff_id": int, "contract_id": str}`` when a
        still-open row was mirrored.
        ``{"status": "skipped", "reason": ...}`` otherwise, where reason is
        ``no_contract_id`` (nothing to key on), ``no_row`` (nothing born to
        mirror -- the silent no-op) or ``closed`` (the turn already declared an
        end; its evidence is complete and a later turn's belongs elsewhere).

    Raises:
        HandoffWriteForbidden: when GAIA_DISPATCH_AGENT names an unseeded agent
            (the same gate finalize and birth are held to).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            # BEGIN IMMEDIATE (write-lock-first): same rationale as finalize --
            # the body is SELECT-then-UPDATE, so take the RESERVED lock up front
            # instead of racing a SHARED->RESERVED upgrade against a concurrent
            # finalize of the same row.
            con.execute("BEGIN IMMEDIATE")
            try:
                from gaia.state import CLOSED_TURN_PLAN_STATUSES
                existing = con.execute(
                    "SELECT id, agent_state, raw_handoff_json "
                    "FROM agent_contract_handoffs WHERE contract_id = ? LIMIT 1",
                    (contract_id,),
                ).fetchone()
                if existing is None:
                    con.commit()
                    return {"status": "skipped", "reason": "no_row"}
                if existing["agent_state"] in CLOSED_TURN_PLAN_STATUSES:
                    con.commit()
                    return {"status": "skipped", "reason": "closed"}

                merged = merge_birth_markers(
                    existing["raw_handoff_json"], raw_handoff_json
                )
                placeholders = ", ".join("?" for _ in CLOSED_TURN_PLAN_STATUSES)
                cur = con.execute(
                    f"""
                    -- raw_handoff_json is the ONLY column written: agent_state,
                    -- the born-at-dispatch binding (plan_task_id, plan_id,
                    -- parent_handoff_id, kind), session_id, cut_reason
                    -- and the birth created_at all stay exactly as they are.
                    -- Leaving cut_reason alone is load-bearing: a mirrored row
                    -- is a turn still in flight, and letting evidence-filling
                    -- clear the birth stamp would launder a cut into a clean
                    -- closure. The NOT IN guard
                    -- is redundant with the SELECT above under this lock and is
                    -- kept as the statement-level restatement of the invariant:
                    -- a turn that already closed is never edited in place, by
                    -- any writer but fill_empty_contract_evidence, which only
                    -- fills lists the agent left empty.
                    UPDATE agent_contract_handoffs
                       SET raw_handoff_json = ?
                     WHERE contract_id = ?
                       AND agent_state NOT IN ({placeholders})
                    RETURNING id
                    """,
                    (merged, contract_id, *CLOSED_TURN_PLAN_STATUSES),
                )
                returned = cur.fetchone()
                con.commit()
                if returned is None:
                    return {"status": "skipped", "reason": "closed"}
                return {
                    "status": "applied",
                    "handoff_id": returned["id"],
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def fill_empty_contract_evidence(
    contract_id: "str | None",
    entries: "dict[str, list[str]]",
    *,
    db_path: "Path | None" = None,
) -> dict:
    """Write ``entries`` into the evidence lists a cleanly finalized row left empty.

    An in-place edit of a closed row: a list that holds anything stays as
    the agent wrote it, and no column other than ``raw_handoff_json`` changes.

    Returns ``{"status": "applied", "fields": [...], "envelope": dict}`` or
    ``{"status": "skipped", "reason": ...}`` (``no_contract_id`` /
    ``not_finalized`` / ``no_evidence_report`` / ``nothing_empty``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                row = con.execute(
                    "SELECT raw_handoff_json FROM agent_contract_handoffs "
                    "WHERE contract_id = ? AND agent_state != 'DISPATCHED' "
                    "AND cut_reason IS NULL LIMIT 1",
                    (contract_id,),
                ).fetchone()
                if row is None:
                    con.commit()
                    return {"status": "skipped", "reason": "not_finalized"}
                try:
                    envelope = json.loads(row["raw_handoff_json"] or "null")
                except (TypeError, ValueError):
                    envelope = None
                evidence = envelope.get("evidence_report") if isinstance(envelope, dict) else None
                if not isinstance(evidence, dict):
                    con.commit()
                    return {"status": "skipped", "reason": "no_evidence_report"}
                fields = [
                    field for field, values in entries.items()
                    if values and not evidence.get(field)
                ]
                if not fields:
                    con.commit()
                    return {"status": "skipped", "reason": "nothing_empty"}
                for field in fields:
                    evidence[field] = list(entries[field])
                con.execute(
                    "UPDATE agent_contract_handoffs SET raw_handoff_json = ? "
                    "WHERE contract_id = ?",
                    (json.dumps(envelope), contract_id),
                )
                con.commit()
                return {"status": "applied", "fields": fields, "envelope": envelope}
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def record_update_contracts_outcome(
    contract_id: "str | None",
    *,
    refused: "list[str]",
    db_path: "Path | None" = None,
) -> dict:
    """Stamp the reasons SubagentStop refused a row's ``update_contracts`` onto that row.

    Sets ``update_contracts_refused`` (one reason per entry or key not
    recorded) in ``raw_handoff_json``. Returns ``{"status": "applied"}`` or
    ``{"status": "skipped", "reason": ...}`` (``no_contract_id`` /
    ``nothing_to_record`` / ``no_row`` / ``no_envelope``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}
    if not refused:
        return {"status": "skipped", "reason": "nothing_to_record"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                row = con.execute(
                    "SELECT raw_handoff_json FROM agent_contract_handoffs "
                    "WHERE contract_id = ? LIMIT 1",
                    (contract_id,),
                ).fetchone()
                if row is None:
                    con.commit()
                    return {"status": "skipped", "reason": "no_row"}
                try:
                    envelope = json.loads(row["raw_handoff_json"] or "null")
                except (TypeError, ValueError):
                    envelope = None
                if not isinstance(envelope, dict):
                    con.commit()
                    return {"status": "skipped", "reason": "no_envelope"}
                envelope["update_contracts_refused"] = list(refused)
                con.execute(
                    "UPDATE agent_contract_handoffs SET raw_handoff_json = ? "
                    "WHERE contract_id = ?",
                    (json.dumps(envelope), contract_id),
                )
                con.commit()
                return {"status": "applied"}
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


# ---------------------------------------------------------------------------
# Public API: the CONTINUATION chain
# ---------------------------------------------------------------------------
#
# A TURN IS A CONTRACT. RESUMING DOES NOT REOPEN: IT CONTINUES.
#
# When the orchestrator resumes an agent that already closed its turn, the agent
# keeps working, but its row is closed: mirror_partial_contract_handoff answers
# `skipped/closed` and finalize_agent_contract_handoff's `WHERE agent_state NOT
# IN <TERMINAL_PLAN_STATUSES>` guard (COMPLETE only) converges nothing.
#
# A fresh row cannot be prepared when the resumption starts, because a
# resumption emits NO birth: the nascent row is written only from the
# dispatching PreToolUse:Task event, and a resume arrives as SendMessage. So the
# ONLY moment left is the FIRST WRITE, which is where the CLI opens a
# continuation.
#
# What is reused across a resumption is the agent's CONTEXT, not its RECORD. A
# closed row is never modified -- not its state, not its content. The new work is
# born into a NEW row that declares which one it continues, through
# `continues_handoff_id`. Three consequences shape the writer below:
#
#   * CLOSED MEANS THE TURN ENDED, NOT THAT THE VERDICT IS FROZEN. The trigger
#     is `agent_state IN gaia.state.CLOSED_TURN_PLAN_STATUSES` -- every state an
#     agent can finalize under. It is deliberately NOT TERMINAL_PLAN_STATUSES,
#     which answers a different question (may a later, truer verdict replace this
#     one?) and is a strict subset. A turn that closed declaring
#     NEEDS_VERIFICATION has ended yet its row is not terminal, so under the
#     narrower set the same agent's next assignment would merge its evidence into
#     the record it had already closed. Widening the trigger does not touch the
#     convergence the narrower set guards: finalize_agent_contract_handoff still
#     refuses only an already-COMPLETE row, so every lane that exists to correct
#     a record still reaches it (gaia.state, section 1b, records what those lanes
#     are).
#   * ONE LINK PER CLOSED ROW. The insert runs under BEGIN IMMEDIATE and first
#     looks for an existing child, so two concurrent first-writes cannot fork a
#     closed row into two continuations; the loser adopts the winner's link.
#   * THE LINK IS ALREADY CLAIMED. `claimed_at` is stamped at mint time even
#     though no SubagentStart will ever claim it. claim_dispatch_row's candidate
#     pool is exactly `agent_state='DISPATCHED' AND claimed_at IS NULL`, so the
#     stamp is what keeps a link out of it. The link also carries none of the
#     correlation keys that pool matches on, which makes the exclusion true
#     twice over rather than by a single stamp.
# ---------------------------------------------------------------------------

# A LINK'S BIRTH SORTS THE PARENT'S COLUMNS BY WHAT THEY DO, NOT BY WHERE THEY
# CAME FROM. Two categories are inherited and one is not, and the two rules point
# in opposite directions because the ways they fail are opposite:
#
#   * A column that DESCRIBES THE ASSIGNMENT is never inherited. The assignment
#     (dispatch_prompt), its description, the prompt and tool-use correlation
#     keys, the project, the brief and the parent binding all belong to the turn
#     that ENDED; no new value exists at mint time and the old one would describe
#     work the link is not doing. They stay NULL, and the dispatch coordinates of
#     the turn that ended remain readable on the parent, which `gaia contract
#     chain` walks to.
#   * A column that CONSTRAINS THE AGENT is never dropped. Dropping it makes the
#     resumption an ESCAPE HATCH: a producer bound to a plan task is forbidden
#     from signing its own COMPLETE by both finalize seams
#     (bin/cli/contract.py::cmd_finalize and
#     hooks/adapters/subagent_stop_core.py::_blind_verification_required), and a
#     link without ``plan_task_id`` would let it self-sign by writing once more
#     after its close. The SubagentStop gate is reached the same way, since it
#     resolves the row by harness id and that lookup collapses the chain to this
#     very link (collapse_continuation_chains).
#
# A constraint is not a description: ``dispatch_prompt`` says what the ended turn
# was ASKED, which the new turn does not know; ``plan_task_id`` says what the
# agent MAY NOT DO, which the new turn has not stopped being subject to.
#
# ``kind``, ``plan_id`` and ``parent_handoff_id`` belong here for the same reason:
# ``is_born_at_dispatch_row`` answers "did this turn adopt an identity minted at
# dispatch?" by asking whether ANY of the three is present, and its only consumer
# -- the SubagentStop closure,
# hooks/modules/agents/handoff_persister.py::close_born_dispatch_row -- skips the
# last-resort lane that finds a born row by the dispatched agent's NAME on a YES.
# That lane must be refused for an adopting turn, because a NAME is shared by every
# dispatch of that agent while an identity is not. A link minted without the three
# answers "not born at dispatch", the lane switches back on, and the only row
# still DISPATCHED under that name is then a CONCURRENT SIBLING'S live dispatch,
# which the resuming turn would close.
#
# The admission rule stays narrow: some code path must REFUSE an action because
# of the column. One that merely identifies the work stays out.
_CONTINUATION_CONSTRAINT_COLUMNS = (
    "plan_task_id",
    "kind",
    "plan_id",
    "parent_handoff_id",
)

# Columns naming WHO the agent is, WHERE it runs and WHICH harness run it belongs
# to -- unchanged by a resumption, so inherited verbatim.
#
# harness_agent_id is not an exception to the first rule above: the harness mints
# it per RUN, not per turn, so a resumption genuinely carries the same one. It is
# also load-bearing -- the SubagentStop bridge resolves the closing turn's row by
# it (see collapse_continuation_chains).
#
# dispatch_project is load-bearing the same way: SubagentStop reads the closing
# turn's live link to pick the workspace an update_contracts write lands in, and
# a NULL there sends a resumed turn's write to the session workspace.
_CONTINUATION_IDENTITY_COLUMNS = (
    "agent_id",
    "session_id",
    "workspace",
    "harness_agent_id",
    "dispatch_project",
)

# Everything NOT in these two tuples is either set explicitly by
# open_contract_continuation (the new contract_id, a fresh DISPATCHED state and
# birth cut mark, the link itself, the seed envelope, claimed_at, created_at) or
# left NULL on purpose.
_CONTINUATION_INHERITED_COLUMNS = (
    *_CONTINUATION_IDENTITY_COLUMNS,
    *_CONTINUATION_CONSTRAINT_COLUMNS,
)

# Hard bound on a chain walk. A chain is one turn's resumptions, which is a
# handful in practice; the bound exists so a corrupt self-referential edge
# degrades to a truncated answer instead of spinning inside a stop hook.
_MAX_CONTINUATION_LINKS = 64


def _row_by_contract_id(con: sqlite3.Connection, contract_id: str):
    return con.execute(
        "SELECT * FROM agent_contract_handoffs WHERE contract_id = ? LIMIT 1",
        (contract_id,),
    ).fetchone()


def _continuation_edge(row: sqlite3.Row) -> "int | None":
    """The parent link of ``row``, as a diagnosis rather than a key error.

    A ``SELECT *`` against a database without the ``continues_handoff_id``
    column returns a row with no such key, and sqlite3.Row reports that as
    ``IndexError: No item with that key`` -- a message that names neither the
    column nor the reason.
    """
    try:
        return row["continues_handoff_id"]
    except (IndexError, KeyError) as exc:
        raise sqlite3.OperationalError(
            "no such column: continues_handoff_id -- this database predates "
            "schema v46; apply scripts/migrations/v45_to_v46.sql"
        ) from exc


def _continuation_chain_rows(
    con: sqlite3.Connection, contract_id: str
) -> "list[sqlite3.Row]":
    """The full chain containing ``contract_id``, oldest link first.

    Walks BACK to the root through ``continues_handoff_id`` and then FORWARD
    through the children, so any member recovers the whole chain -- which is the
    property an operator needs: they hold whatever id they happened to find, not
    necessarily the first one.
    """
    row = _row_by_contract_id(con, contract_id)
    if row is None:
        return []

    # The two walks keep SEPARATE visited sets on purpose. Sharing one would
    # make the forward walk refuse to re-emit the links the backward walk
    # already passed through, so entering the chain anywhere but at its root
    # would return only the root -- which is precisely the case this function
    # exists for (an operator holds whichever id they happened to find).
    walked_back = {row["id"]}
    root = row
    for _ in range(_MAX_CONTINUATION_LINKS):
        previous_id = _continuation_edge(root)
        if previous_id is None:
            break
        previous = con.execute(
            "SELECT * FROM agent_contract_handoffs WHERE id = ? LIMIT 1",
            (previous_id,),
        ).fetchone()
        if previous is None or previous["id"] in walked_back:
            break
        walked_back.add(previous["id"])
        root = previous

    chain = [root]
    seen = {root["id"]}
    cursor = root
    for _ in range(_MAX_CONTINUATION_LINKS):
        child = con.execute(
            "SELECT * FROM agent_contract_handoffs "
            "WHERE continues_handoff_id = ? ORDER BY id ASC LIMIT 1",
            (cursor["id"],),
        ).fetchone()
        if child is None or child["id"] in seen:
            break
        seen.add(child["id"])
        chain.append(child)
        cursor = child
    return chain


# The event type the unreadable-chain trace is written under. It is a
# harness_event and not a log line because this module has no logger and an
# operator cannot grep a process that already exited: the event is queryable
# after the fact with `gaia query --surface harness_events`.
CONTINUATION_CHAIN_UNREADABLE_EVENT = "contract.chain_unreadable"


class ContinuationChainUnreadable(RuntimeError):
    """The chain of a contract id could not be READ -- distinct from "no row".

    Raised only after the substrate itself refused the walk (most concretely: a
    database without the ``continues_handoff_id`` column, where selecting the
    edge raises). An id that simply names no row is not this: that answer is
    known, and it is the empty chain.
    """

    def __init__(self, contract_id: str, cause: BaseException) -> None:
        super().__init__(
            f"the continuation chain of {contract_id!r} could not be read "
            f"({type(cause).__name__}: {cause}). This is NOT 'no such contract' "
            f"-- whether that row exists is unknown from here."
        )
        self.contract_id = contract_id
        self.cause = cause


def _chain_unreadable_recorded(error: str, db_path: "Path | None") -> bool:
    """True when this exact failure is already on record for this database."""
    con = _connect(db_path)
    try:
        return con.execute(
            "SELECT 1 FROM harness_events WHERE type = ? AND "
            "CASE WHEN json_valid(payload) "
            "THEN json_extract(payload, '$.error') END = ? LIMIT 1",
            (CONTINUATION_CHAIN_UNREADABLE_EVENT, error),
        ).fetchone() is not None
    finally:
        con.close()


def _chain_unreadable(
    contract_id: str, cause: BaseException, db_path: "Path | None"
) -> "ContinuationChainUnreadable":
    """Record the failure where an operator can find it, and build the error.

    ONE INCIDENT PER DISTINCT FAILURE, not per contract id. The failure this
    exists for describes the SUBSTRATE ("no such column: continues_handoff_id"),
    which is true of every row at once, and every contract write resolves a chain
    -- so an event per occurrence would bury the signal it exists to raise, and
    would be graded by ``gaia defects`` as a flood of separate defects. The
    ``contract_id`` in the payload is therefore the first id that met the
    failure, an example rather than its subject.
    """
    error = f"{type(cause).__name__}: {cause}"
    try:
        if not _chain_unreadable_recorded(error, db_path):
            write_harness_event(
                event_type=CONTINUATION_CHAIN_UNREADABLE_EVENT,
                source="store",
                result=(
                    f"continuation chain unreadable ({error}); first seen "
                    f"resolving {contract_id}"
                ),
                severity="warning",
                meta={"contract_id": contract_id, "error": error},
                db_path=db_path,
            )
    except Exception:
        # The trace is the second surface; the RAISE is the load-bearing half,
        # and a substrate too broken to hold an event must not swallow it.
        pass
    return ContinuationChainUnreadable(contract_id, cause)


def continuation_chain(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "list[dict]":
    """Every link of the continuation chain ``contract_id`` belongs to.

    Ordered oldest-first, so ``[0]`` is the turn's original contract and ``[-1]``
    is the link currently open. A contract that was never resumed returns a
    single-element list (itself); an unknown contract id returns ``[]``.

    AN EMPTY LIST MEANS "NO SUCH ROW" AND NOTHING ELSE. A failed walk (for
    example a database where the edge column does not exist) RAISES
    :class:`ContinuationChainUnreadable` and leaves a
    ``contract.chain_unreadable`` harness_event behind, so "the walk failed"
    is never read as "no such row".

    This is the read behind ``gaia contract chain``: given ANY link, an operator
    recovers the whole chain with one call rather than following ids by hand.

    Raises:
        ContinuationChainUnreadable: the substrate refused the walk.
    """
    if not contract_id:
        return []
    try:
        con = _connect(db_path)
    except Exception as exc:
        raise _chain_unreadable(contract_id, exc, db_path) from exc
    try:
        return [dict(r) for r in _continuation_chain_rows(con, contract_id)]
    except Exception as exc:
        raise _chain_unreadable(contract_id, exc, db_path) from exc
    finally:
        con.close()


def continuation_tip(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """The LIVE link of ``contract_id``'s chain -- the row a write lands on.

    Returns the row itself when it was never resumed, the newest link when it
    was, and None when no row exists for the id at all. Callers that must not
    write to a superseded record resolve through this first.

    Raises:
        ContinuationChainUnreadable: propagated from :func:`continuation_chain`.
            None here means "no such row", never "the walk failed" -- a caller
            that wants to degrade must catch the error and say so.
    """
    chain = continuation_chain(contract_id, db_path=db_path)
    return chain[-1] if chain else None


def collapse_continuation_chains(rows: "list[dict]") -> "list[dict]":
    """Drop every row in ``rows`` that another row in ``rows`` continues.

    A PURE function over an already-fetched result set, so a caller that queried
    by some other coordinate can reduce a chain to its live link without a second
    round trip. The case it exists for is the SubagentStop bridge: a resumption
    carries the SAME harness agent id as the turn it continues, so a lookup by
    that id returns every link of the chain and would otherwise read as an
    ambiguous match and be declined -- rejecting the close of a turn whose work
    is perfectly recorded. Rows unrelated to each other are all preserved, so a
    genuine ambiguity is still reported as one.
    """
    superseded = {
        row.get("continues_handoff_id")
        for row in rows
        if row.get("continues_handoff_id") is not None
    }
    return [row for row in rows if row.get("id") not in superseded]


def find_dispatch_row_by_harness_agent_id(
    harness_agent_id: "str | None",
    *,
    session_id: "str | None" = None,
    db_path: "Path | None" = None,
) -> "dict | None":
    """The host-neutral join from a harness's own per-run session id back to
    the ONE row it was stamped onto.

    Host-neutral counterpart of ``hooks.modules.agents.handoff_persister.
    dispatch_row_by_harness_id``, which reads Claude Code's own ``task_info``
    shape: a caller that already holds the harness_agent_id directly --
    OpenCode's session lifecycle events carry it as their own ``sessionID``
    -- resolves the SAME row through this instead of reconstructing a
    Claude-Code-shaped dict just to satisfy that function's signature.

    A CONTINUATION CHAIN is not an ambiguity: a resumed turn carries the SAME
    harness_agent_id as the turn it continues, so the result is collapsed to
    the chain's live link first (``collapse_continuation_chains``) before
    ambiguity is judged. Two genuinely unrelated rows sharing one harness id
    still decline rather than guess, the same refusal
    ``dispatch_row_by_harness_id`` makes.

    ``session_id`` is accepted for callers that also carry it for logging;
    this function does not filter on it -- the harness_agent_id alone already
    names one run, and narrowing further can only lose a correctly-attributed
    row, not sharpen the match.

    Returns the full row dict, or ``None`` when nothing or more than one
    unrelated row matches. Never raises: an unavailable store degrades to
    ``None``, same as ``list_agent_contract_handoffs``.
    """
    if not harness_agent_id:
        return None
    rows = list_agent_contract_handoffs(
        harness_agent_id=str(harness_agent_id), limit=10, db_path=db_path,
    )
    if not rows:
        return None
    collapsed = collapse_continuation_chains(rows)
    if len(collapsed) != 1:
        return None
    return collapsed[0]


def tool_records_for_contract(contract_id: str, *, db_path: "Path | None" = None) -> dict:
    """The born row's agent_id and harness id, and the tool calls recorded for that harness id since its previous finalized turn.

    A resumed turn shares its harness id with the turn it continues, so the
    calls an earlier finalize already consumed (its ``harness_record``) are
    excluded by event id rather than by timestamp, which has one-second grain.
    """
    con = _connect(db_path)
    try:
        return tool_records_on(con, contract_id)
    finally:
        con.close()


def tool_records_on(con: sqlite3.Connection, contract_id: str) -> dict:
    """``tool_records_for_contract`` read through the caller's connection, inside its open transaction."""
    from gaia.contract.tool_record import TOOL_CALLED

    empty = {"agent_id": None, "harness_agent_id": None, "records": [], "through_event_id": 0}
    row = con.execute(
        "SELECT id, agent_id, harness_agent_id, continues_handoff_id "
        "FROM agent_contract_handoffs WHERE contract_id = ?",
        (contract_id,),
    ).fetchone()
    if row is None:
        return empty
    handoff_id, agent_id, harness_agent_id, parent = row[0], row[1], row[2], row[3]
    while not harness_agent_id and parent:
        ancestor = con.execute(
            "SELECT harness_agent_id, continues_handoff_id FROM agent_contract_handoffs WHERE id = ?",
            (parent,),
        ).fetchone()
        harness_agent_id, parent = (ancestor[0], ancestor[1]) if ancestor else (None, None)
    if not harness_agent_id:
        return {**empty, "agent_id": agent_id}
    consumed = con.execute(
        "SELECT MAX(CAST(json_extract(raw, '$.harness_record.through_event_id') AS INTEGER)) "
        "FROM (SELECT CASE WHEN json_valid(raw_handoff_json) THEN raw_handoff_json END AS raw "
        "      FROM agent_contract_handoffs WHERE id != ?) "
        "WHERE json_extract(raw, '$.harness_record.harness_agent_id') = ?",
        (handoff_id, harness_agent_id),
    ).fetchone()[0] or 0
    events = con.execute(
        "SELECT id, payload FROM harness_events WHERE type = ? AND id > ? "
        "AND json_extract(payload, '$.harness_agent_id') = ? ORDER BY id",
        (TOOL_CALLED, consumed, harness_agent_id),
    ).fetchall()
    return {
        "agent_id": agent_id,
        "harness_agent_id": harness_agent_id,
        "records": [json.loads(event[1]) for event in events],
        "through_event_id": events[-1][0] if events else consumed,
    }


def open_contract_continuation(
    parent_contract_id: "str | None",
    new_contract_id: "str | None",
    *,
    raw_handoff_json: str,
    db_path: "Path | None" = None,
) -> dict:
    """Mint the contract a resumed turn continues into, or return the existing one.

    See the module comment above for why this exists and why the first write is
    the only moment available. The closed row is READ and never written: this
    function only INSERTs, so neither the state nor the content of the record it
    continues can change.

    CLOSED is ``agent_state IN gaia.state.CLOSED_TURN_PLAN_STATUSES`` -- the turn
    declared an end, in ANY of the five states an agent may finalize under. A row
    still DISPATCHED, or reaped to IN_PROGRESS by the backstop, names a turn
    nobody closed and is written in place (``not_closed``).

    Args:
        parent_contract_id: The CLOSED contract the write was addressed to.
        new_contract_id:    The contract id to mint the link under. Supplied by
                            the caller (the CLI owns id minting -- see
                            gaia.contract.drafts.mint_draft_id) so the store
                            stays free of the draft-addressing scheme.
        raw_handoff_json:   The link's seed envelope, serialized. The caller
                            builds it; this writer never invents contract
                            content.
        db_path:            Optional explicit DB path (used by tests).

    Returns:
        ``{"status": "opened", "created": bool, "contract_id": <link's id>,
        "handoff_id": int, "continues_contract_id": str,
        "continues_handoff_id": int}`` -- ``created`` False when a link already
        existed for this closed row and was adopted instead of minted.
        ``{"status": "skipped", "reason": ...}`` otherwise, where reason is
        ``no_contract_id``, ``no_row`` (nothing to continue) or ``not_closed``
        (the row is still writable in place, so no continuation is warranted).

    Raises:
        HandoffWriteForbidden: the same gate birth / finalize / mirror are held to.
    """
    if not parent_contract_id or not new_contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            # BEGIN IMMEDIATE (write-lock-first): the body is SELECT-then-INSERT
            # and the SELECT is what makes "one link per closed row" true, so the
            # write lock has to be held across both.
            con.execute("BEGIN IMMEDIATE")
            try:
                from gaia.state import (
                    CLOSED_TURN_PLAN_STATUSES,
                    CUT_REASON_NEVER_FINALIZED,
                )

                parent = _row_by_contract_id(con, parent_contract_id)
                if parent is None:
                    con.commit()
                    return {"status": "skipped", "reason": "no_row"}
                if parent["agent_state"] not in CLOSED_TURN_PLAN_STATUSES:
                    con.commit()
                    return {"status": "skipped", "reason": "not_closed"}

                existing = con.execute(
                    "SELECT id, contract_id FROM agent_contract_handoffs "
                    "WHERE continues_handoff_id = ? ORDER BY id ASC LIMIT 1",
                    (parent["id"],),
                ).fetchone()
                if existing is not None:
                    con.commit()
                    return {
                        "status": "opened",
                        "created": False,
                        "contract_id": existing["contract_id"],
                        "handoff_id": existing["id"],
                        "continues_contract_id": parent_contract_id,
                        "continues_handoff_id": parent["id"],
                    }

                columns = (
                    "contract_id",
                    *_CONTINUATION_INHERITED_COLUMNS,
                    "continues_handoff_id",
                    "agent_state",
                    "cut_reason",
                    "claimed_at",
                    "raw_handoff_json",
                    "created_at",
                )
                now = _now_iso()
                values = (
                    new_contract_id,
                    *(parent[column] for column in _CONTINUATION_INHERITED_COLUMNS),
                    parent["id"],
                    "DISPATCHED",
                    CUT_REASON_NEVER_FINALIZED,
                    now,
                    raw_handoff_json,
                    now,
                )
                cur = con.execute(
                    f"""
                    -- ON CONFLICT DO NOTHING keeps the contract_id UNIQUE index
                    -- authoritative: an id that somehow already names a row is
                    -- never clobbered, exactly as at birth.
                    INSERT INTO agent_contract_handoffs ({', '.join(columns)})
                    VALUES ({', '.join('?' for _ in columns)})
                    ON CONFLICT(contract_id) DO NOTHING
                    RETURNING id
                    """,
                    values,
                )
                returned = cur.fetchone()
                if returned is None:
                    con.commit()
                    return {"status": "skipped", "reason": "contract_id_taken"}
                con.commit()
                return {
                    "status": "opened",
                    "created": True,
                    "contract_id": new_contract_id,
                    "handoff_id": returned["id"],
                    "continues_contract_id": parent_contract_id,
                    "continues_handoff_id": parent["id"],
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def link_dispatch_continuation(
    contract_id: "str | None",
    *,
    continues_handoff_id: int,
    harness_agent_id: str,
    db_path: "Path | None" = None,
) -> dict:
    """Chain a freshly born dispatch row to the row its resumed harness session last held.

    A host that resumes a session by id (OpenCode ``task_id``) births a new row
    for the resumed turn; this stamps the harness id on it at birth and points
    ``continues_handoff_id`` at the previous link, so ``collapse_continuation_chains``
    resolves the session to the new live link. Only an unlinked, non-terminal
    row is written; ``{"status": "skipped", "reason": ...}`` otherwise
    (``no_contract_id`` / ``not_linkable``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                from gaia.state import TERMINAL_PLAN_STATUSES

                placeholders = ", ".join("?" for _ in TERMINAL_PLAN_STATUSES)
                cur = con.execute(
                    f"""
                    UPDATE agent_contract_handoffs
                       SET continues_handoff_id = ?, harness_agent_id = ?
                     WHERE contract_id = ?
                       AND continues_handoff_id IS NULL
                       AND agent_state NOT IN ({placeholders})
                    """,
                    (
                        int(continues_handoff_id), str(harness_agent_id),
                        contract_id, *TERMINAL_PLAN_STATUSES,
                    ),
                )
                con.commit()
                if cur.rowcount != 1:
                    return {"status": "skipped", "reason": "not_linkable"}
                return {"status": "applied", "contract_id": contract_id}
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def stamp_harness_agent_id(
    contract_id: "str | None",
    harness_agent_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> dict:
    """Record the harness's own per-run agent id on the turn's contract row.

    The row lives in the CLI-minted identifier space; the harness reports a
    DIFFERENT id for the same run (``agentId`` on the Task result, ``agent_id``
    on SubagentStart/SubagentStop payloads), and nothing joined the two. This
    stamp is that join, and its call site is deliberately SubagentStart: the
    one point in the dispatch lifecycle where the caller holds both identities
    BEFORE the turn can be cut. SubagentStop cannot be the stamping seam --
    it never fires on a harness cut, which is exactly the turn this join
    exists to recover (``SELECT ... WHERE harness_agent_id = ?`` instead of
    searching by date and content).

    Only ``harness_agent_id`` is written: the verdict, the binding, the birth
    ``created_at``, ``cut_reason`` and ``raw_handoff_json`` all stay exactly
    as they are. A terminal row is refused, restating the writer-wide
    invariant that a final verdict is never edited in place; at the stamping
    seam the row is still 'DISPATCHED', so the refusal only guards the odd
    late caller.

    Returns:
        ``{"status": "applied", "handoff_id": int, "contract_id": str}`` when
        the stamp landed; ``{"status": "skipped", "reason": ...}`` otherwise
        (``no_contract_id`` / ``no_harness_agent_id`` / ``no_row`` /
        ``terminal``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}
    if not harness_agent_id:
        return {"status": "skipped", "reason": "no_harness_agent_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                from gaia.state import TERMINAL_PLAN_STATUSES

                placeholders = ", ".join("?" for _ in TERMINAL_PLAN_STATUSES)
                cur = con.execute(
                    f"""
                    UPDATE agent_contract_handoffs
                       SET harness_agent_id = ?
                     WHERE contract_id = ?
                       AND agent_state NOT IN ({placeholders})
                    RETURNING id
                    """,
                    (str(harness_agent_id), contract_id, *TERMINAL_PLAN_STATUSES),
                )
                returned = cur.fetchone()
                con.commit()
                if returned is None:
                    exists = con.execute(
                        "SELECT 1 FROM agent_contract_handoffs "
                        "WHERE contract_id = ? LIMIT 1",
                        (contract_id,),
                    ).fetchone()
                    reason = "terminal" if exists is not None else "no_row"
                    return {"status": "skipped", "reason": reason}
                return {
                    "status": "applied",
                    "handoff_id": returned["id"],
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


# ---------------------------------------------------------------------------
# Public API: attach_worktree_capture_to_contract / get_contract_worktree_capture
# (capture-before-recycle evidence for a turn with no brief -- see
# gaia.retention.worktree_reclaim's module docstring for the caller)
# ---------------------------------------------------------------------------

def attach_worktree_capture_to_contract(
    contract_id: "str | None",
    *,
    artifact_path: str,
    sha256: str,
    size_bytes: int,
    worktree_path: "str | None" = None,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Record a captured worktree diff directly on its owning contract row.

    The brief-based evidence lane (``gaia.evidence.store.insert_evidence``)
    requires a ``brief_id`` the row's own schema makes NOT NULL -- there is no
    way to insert an evidence row for a turn that never had a brief. Every
    turn's ``agent_contract_handoffs`` row exists regardless (born at
    dispatch, per agent-protocol principle 2), so this writes the same
    "captured, durable, recoverable" fact there instead: an UPDATE, never an
    INSERT, mirroring ``stamp_harness_agent_id``'s single-column-write shape.

    Unlike ``stamp_harness_agent_id`` this does NOT refuse a terminal row --
    a dirty worktree's release happens at turn close, which is normally
    AFTER ``gaia contract finalize`` already landed the verdict. Writing capture
    metadata is not editing the verdict in place -- it is audit-side annex, the same
    relationship an ``evidence`` row has to a brief/AC whose own state this
    table never gates either.

    Returns ``{"status": "applied", "handoff_id": int, "contract_id": str,
    "worktree_capture": <the JSON object just written as a dict>}`` on
    success, or ``None`` when no row exists for *contract_id* -- the caller
    (``gaia.retention.worktree_reclaim``) treats that exactly like any other
    deposit failure and leaves the worktree untouched.
    """
    if not contract_id:
        return None

    _assert_dispatch_can_write_handoff()

    import json as _json

    capture = {
        "artifact_path": artifact_path,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "worktree_path": worktree_path,
        "captured_at": _now_iso(),
    }
    capture_json = _json.dumps(capture)

    con = _connect(db_path)
    try:
        cur = con.execute(
            """
            UPDATE agent_contract_handoffs
               SET worktree_capture_json = ?
             WHERE contract_id = ?
            RETURNING id
            """,
            (capture_json, contract_id),
        )
        returned = cur.fetchone()
        con.commit()
        if returned is None:
            return None
        return {
            "status": "applied",
            "handoff_id": returned["id"],
            "contract_id": contract_id,
            "worktree_capture": capture,
        }
    finally:
        con.close()


def get_contract_worktree_capture(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Read back the capture ``attach_worktree_capture_to_contract`` wrote.

    Returns the parsed JSON object, or ``None`` when *contract_id* is falsy,
    no row exists, the database has no ``worktree_capture_json`` column, or the
    column is NULL / unparseable -- every one of those reads as "nothing
    captured for this contract," never as an error the caller must handle
    separately.
    """
    if not contract_id:
        return None

    import json as _json

    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT worktree_capture_json FROM agent_contract_handoffs "
            "WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
    finally:
        con.close()

    if row is None:
        return None
    try:
        raw = row["worktree_capture_json"]
    except (IndexError, KeyError):
        return None
    if not raw:
        return None
    try:
        return _json.loads(raw)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Public API: bind_harness_child_session / is_harness_session_bound
# (unambiguous binding via the PARENT's own start-adjacent event, plus its read
# side for the fail-closed backstop)
# ---------------------------------------------------------------------------
#
# Claude Code's SubagentStart fires ON the child's own turn, so
# claim_dispatch_row and stamp_harness_agent_id both run at the one event
# that already holds the child's harness_agent_id (see
# ``modules.agents.dispatch_lifecycle.claim_dispatch_kernel``). OpenCode has
# no such event: its only start-adjacent signal (``message.part.updated``)
# fires on the PARENT's own tool part and reports the callID<->child-session
# pair separately from -- and sometimes after -- the child's first action.
# claim_dispatch_row has already claimed the row (``claimed_at``), keyed
# by that same callID (``dispatch_tool_use_id``, layer 0 of
# ``claim_dispatch_row``'s ladder). ``bind_harness_child_session`` is the
# SECOND join this leaves open: stamping the child's own harness_agent_id
# onto that already-claimed row once the parent's event names it.
#
# Deliberately NOT ``claim_dispatch_row`` called a second time: that ladder
# requires ``claimed_at IS NULL`` and would find nothing on a row already
# claimed (or, worse, decline as "already bound" -- see
# ``_tool_use_id_already_bound``). This function instead targets the row by
# ``dispatch_tool_use_id`` directly, in ANY claim state, and carries NO
# correlation ladder of its own: no FIFO, no divergent-signature guard --
# an exact, resolvable callID or nothing at all. That asymmetry is the
# discipline itself: Claude Code's FIFO layer for callID-less rows lives
# entirely inside ``claim_dispatch_row`` and this function never runs it.


def bind_harness_child_session(
    dispatch_tool_use_id: "str | None",
    harness_agent_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> dict:
    """Stamp the dispatched child's own session id onto the row its Task
    call was born under, keyed by the EXACT ``dispatch_tool_use_id`` only.

    No fallback ladder: a caller with no exact, resolvable callID (absent,
    or matching zero/more-than-one non-terminal row) has nothing exact to
    bind against and declines rather than guessing -- misbinding a sibling
    row would corrupt its own recovery join, not merely miss one.

    Also claims the row (``claimed_at``) when it is somehow still unclaimed
    at this point, via ``COALESCE`` -- defensive only. The ordinary sequence
    is claim_dispatch_row's claim first and this stamp second (at
    ``message.part.updated``), but a caller must not depend on that
    ordering to reach a fully bound row.

    Returns ``{"status": "applied", "handoff_id": int, "contract_id": str}``
    on success; ``{"status": "skipped", "reason": ...}`` otherwise
    (``no_dispatch_tool_use_id`` / ``no_harness_agent_id`` /
    ``no_row_for_tool_use_id`` / ``ambiguous_tool_use_id`` / ``terminal``).
    """
    if not dispatch_tool_use_id:
        return {"status": "skipped", "reason": "no_dispatch_tool_use_id"}
    if not harness_agent_id:
        return {"status": "skipped", "reason": "no_harness_agent_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                from gaia.state import TERMINAL_PLAN_STATUSES

                placeholders = ", ".join("?" for _ in TERMINAL_PLAN_STATUSES)
                rows = con.execute(
                    f"""
                    SELECT id, contract_id FROM agent_contract_handoffs
                     WHERE dispatch_tool_use_id = ?
                       AND agent_state NOT IN ({placeholders})
                    """,
                    (dispatch_tool_use_id, *TERMINAL_PLAN_STATUSES),
                ).fetchall()
                if len(rows) > 1:
                    con.commit()
                    return {"status": "skipped", "reason": "ambiguous_tool_use_id"}
                if not rows:
                    con.commit()
                    exists = con.execute(
                        "SELECT 1 FROM agent_contract_handoffs "
                        "WHERE dispatch_tool_use_id = ? LIMIT 1",
                        (dispatch_tool_use_id,),
                    ).fetchone()
                    reason = (
                        "terminal" if exists is not None else "no_row_for_tool_use_id"
                    )
                    return {"status": "skipped", "reason": reason}
                target = rows[0]
                con.execute(
                    "UPDATE agent_contract_handoffs "
                    "SET harness_agent_id = ?, claimed_at = COALESCE(claimed_at, ?) "
                    "WHERE id = ?",
                    (str(harness_agent_id), _now_iso(), target["id"]),
                )
                con.commit()
                return {
                    "status": "applied",
                    "handoff_id": target["id"],
                    "contract_id": target["contract_id"],
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def is_harness_session_bound(
    harness_agent_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> bool:
    """Whether any row already carries ``harness_agent_id`` for this session.

    The read side of the fail-closed backstop: the OpenCode
    adapter denies a dispatched child's tool call until this returns True
    for that child's own session id -- i.e. until
    :func:`bind_harness_child_session` (or, on Claude Code, its own
    SubagentStart stamp) has landed. Read-only, no correlation ladder: a
    falsy id is simply unbound, and the presence check is not scoped to any
    particular ``agent_state`` -- once bound, a session stays bound for the
    rest of its own run even after its row finalizes.
    """
    if not harness_agent_id:
        return False
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT 1 FROM agent_contract_handoffs WHERE harness_agent_id = ? LIMIT 1",
            (str(harness_agent_id),),
        ).fetchone()
        return row is not None
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Public API: reap_stale_dispatched_handoffs (host-death reaper)
# ---------------------------------------------------------------------------
#
# The birth stamp (CUT_REASON_NEVER_FINALIZED) already marks every DISPATCHED
# row as cut; only finalize (or reconcile_cut_row) clears it. That is enough to
# FIND a row nobody closed, but not enough to REAP one: a row still legitimately
# mid-turn is also 'DISPATCHED' with the same birth mark, and closing it out
# from under a live host would be the exact defect this reaper must not become.
# So the question this pair of functions answers is not "is this row cut" (every
# candidate already is) but "is this row's HOST STILL ALIVE" -- and only the
# caller can answer that: this module knows nothing about attestation
# ledgers, host runs, or any other harness-specific liveness signal (it stays
# in the hooks layer, which already depends on this one -- the reverse import
# would invert that dependency). ``liveness_check`` is therefore the seam:
# a caller passes a predicate over the row, and this module only enforces the
# staleness window, the promotion, and the idempotency.
#
# NO NEW COLUMN, in favor of existing signals: a liveness
# predicate needs to know WHICH host_run a row belongs to, and no column
# stores that today. Adding one would need a value to be stamped at claim
# time by a caller this facade cannot reach without editing the protected
# hooks tree in the same breath. Every row already carries ``session_id``
# (attributed at birth) and ``claimed_at``/``created_at`` (attributed at claim
# or birth) -- both existing signals -- and a caller can resolve liveness from
# those alone (e.g. scanning attestation ledgers for a record naming the same
# session, the design ``dispatch_lifecycle.reap_stale_turn`` seals). If a
# future liveness source genuinely cannot be reconstructed from an existing
# column, that is the trigger for the migration this comment defers.
STALE_TURN_SECONDS = 2 * 3600


def harness_agents_active_since(con: sqlite3.Connection, since_iso: str) -> set:
    """The harness agent ids with a recorded tool call at or after *since_iso*: a turn's own sign of life."""
    from gaia.contract.tool_record import TOOL_CALLED

    rows = con.execute(
        "SELECT DISTINCT json_extract(payload, '$.harness_agent_id') FROM harness_events "
        "WHERE type = ? AND ts >= ?",
        (TOOL_CALLED, since_iso),
    ).fetchall()
    return {row[0] for row in rows if row[0]}


def find_stale_dispatched_handoffs(
    *,
    older_than_seconds: int,
    now: "str | None" = None,
    db_path: "Path | None" = None,
) -> list[dict]:
    """Return every 'DISPATCHED' row idle past ``older_than_seconds``.

    Staleness is measured from whichever timestamp the row actually reached:
    ``claimed_at`` when a SubagentStart claimed it, else the birth
    ``created_at`` for a row a host never even got to claim
    (``COALESCE(claimed_at, created_at)``) -- both existing columns, no new
    signal. This function makes NO liveness judgement: it only bounds the
    candidate set by age, so a row still inside the window is never returned
    no matter how dead its host actually is -- that question belongs to
    :func:`reap_stale_dispatched_handoffs`'s ``liveness_check``.
    """
    cutoff = _stale_cutoff_iso(older_than_seconds, now)
    con = _connect(db_path)
    try:
        rows = con.execute(
            """
            SELECT id, contract_id, agent_id, workspace, session_id,
                   plan_task_id, brief_id, claimed_at, created_at,
                   harness_agent_id
              FROM agent_contract_handoffs
             WHERE agent_state = 'DISPATCHED'
               AND COALESCE(claimed_at, created_at) <= ?
             ORDER BY id ASC
            """,
            (cutoff,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        con.close()


def _stale_cutoff_iso(older_than_seconds: int, now: "str | None") -> str:
    """The ISO8601 instant a row's own timestamp must fall on or before."""
    from datetime import timedelta

    reference = (
        datetime.fromisoformat(now.replace("Z", "+00:00"))
        if now
        else datetime.now(timezone.utc)
    )
    cutoff = reference - timedelta(seconds=older_than_seconds)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")


def reap_stale_dispatched_handoffs(
    *,
    older_than_seconds: int,
    liveness_check: "Callable[[dict], bool] | None" = None,
    now: "str | None" = None,
    db_path: "Path | None" = None,
) -> dict:
    """Promote every stale, dead-host 'DISPATCHED' row to a REAPED cut.

    Candidates come from :func:`find_stale_dispatched_handoffs` (age only).
    Each candidate is then judged by ``liveness_check(row) -> bool``: True
    spares the row untouched, False (or no ``liveness_check`` supplied at
    all) reaps it. The no-callback default is deliberately "no evidence of
    life": a caller that cannot check liveness has no basis to call a stale
    row alive, and this mirrors the module-wide rule elsewhere in this file
    that an unverifiable state defaults to the conservative outcome rather
    than the permissive one.

    Reaping calls :func:`finalize_agent_contract_handoff` with
    ``agent_state='IN_PROGRESS'`` (the same value the SubagentStop backstop's
    reaped mode uses -- see ``gaia.state`` 1b-ii: the one value ``gaia
    contract finalize`` refuses, marking a row CUT rather than agent-closed)
    and ``cut_reason=CUT_REASON_REAPED`` -- a value already in the closed
    ``gaia.state.CUT_REASONS`` vocabulary, so this reaper introduces no new
    cut spelling. The row's own ``agent_id``/``workspace``/``session_id``/
    ``plan_task_id``/``brief_id`` are read back off the row itself, never
    invented.

    Idempotent by construction, with no dedup logic of its own: reaping a row
    moves its ``agent_state`` off 'DISPATCHED', so
    :func:`find_stale_dispatched_handoffs` never selects it again -- a second
    call with identical arguments always finds it absent from the candidate
    set, not merely absent from the ``reaped`` list.

    Returns ``{"reaped": [contract_id, ...], "spared": [contract_id, ...],
    "checked": int, "cut_reason": CUT_REASON_REAPED}``.
    """
    from gaia.state import CUT_REASON_REAPED

    candidates = find_stale_dispatched_handoffs(
        older_than_seconds=older_than_seconds, now=now, db_path=db_path
    )
    reaped: list[str] = []
    spared: list[str] = []
    for row in candidates:
        alive = bool(liveness_check(row)) if liveness_check is not None else False
        if alive:
            spared.append(row["contract_id"])
            continue
        envelope = json.dumps(
            {
                "degraded": True,
                "reaped": True,
                "backstop": "dispatch_lifecycle.reap_stale_turn",
            }
        )
        outcome = finalize_agent_contract_handoff(
            contract_id=row["contract_id"],
            agent_id=row["agent_id"],
            workspace=row["workspace"],
            agent_state="IN_PROGRESS",
            raw_handoff_json=envelope,
            session_id=row.get("session_id"),
            plan_task_id=row.get("plan_task_id"),
            brief_id=row.get("brief_id"),
            cut_reason=CUT_REASON_REAPED,
            db_path=db_path,
        )
        if outcome.get("created"):
            reaped.append(row["contract_id"])
    return {
        "reaped": reaped,
        "spared": spared,
        "checked": len(candidates),
        "cut_reason": CUT_REASON_REAPED,
    }


def reconcile_cut_row(
    contract_id: "str | None",
    *,
    raw_handoff_json: "str | None" = None,
    db_path: "Path | None" = None,
) -> dict:
    """Clear the cut mark on a row whose turn is accounted for elsewhere.

    The narrow counterpart of :func:`stamp_harness_agent_id`: it writes
    ``cut_reason`` (always to NULL) and optionally ``raw_handoff_json``, and
    NOTHING else -- never ``agent_state``, never the binding, never the
    attribution. It therefore cannot promote a turn to COMPLETE, cannot alter
    what any gate reads, and cannot change which plan task a row answers for.

    WHY IT MAY TOUCH A TERMINAL ROW WHERE :func:`finalize_agent_contract_handoff`
    MAY NOT. That guard protects the VERDICT -- a COMPLETE row's outcome is
    never rewritten. ``cut_reason`` is not the verdict; it is the structural
    mark of HOW the row was closed, and the SubagentStop backstop can stamp it
    onto a row that carries a perfectly good COMPLETE envelope
    (``CUT_REASON_BACKSTOP_CAPTURE`` on a fence-only turn). Routing this through
    finalize would silently no-op on exactly those rows and leave them
    permanently cut, so the operation gets its own statement with its own,
    narrower scope.

    Refuses a row that is NOT marked cut (``cut_reason IS NULL``): there is
    nothing to reconcile, and the refusal keeps this from becoming a general
    "edit any row" door.

    Returns ``{"status": "applied", "handoff_id": int, "contract_id": str}`` or
    ``{"status": "skipped", "reason": ...}`` (``no_contract_id`` / ``no_row`` /
    ``not_cut``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                if raw_handoff_json is None:
                    cur = con.execute(
                        "UPDATE agent_contract_handoffs SET cut_reason = NULL "
                        "WHERE contract_id = ? AND cut_reason IS NOT NULL "
                        "RETURNING id",
                        (contract_id,),
                    )
                else:
                    stored = con.execute(
                        "SELECT raw_handoff_json FROM agent_contract_handoffs WHERE contract_id = ?",
                        (contract_id,),
                    ).fetchone()
                    cur = con.execute(
                        "UPDATE agent_contract_handoffs "
                        "   SET cut_reason = NULL, raw_handoff_json = ? "
                        " WHERE contract_id = ? AND cut_reason IS NOT NULL "
                        "RETURNING id",
                        (merge_birth_markers(stored["raw_handoff_json"] if stored else None,
                                             raw_handoff_json), contract_id),
                    )
                returned = cur.fetchone()
                con.commit()
                if returned is None:
                    exists = con.execute(
                        "SELECT 1 FROM agent_contract_handoffs "
                        "WHERE contract_id = ? LIMIT 1",
                        (contract_id,),
                    ).fetchone()
                    reason = "not_cut" if exists is not None else "no_row"
                    return {"status": "skipped", "reason": reason}
                return {
                    "status": "applied",
                    "handoff_id": returned["id"],
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def demote_uncertified_completion(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> dict:
    """Take a COMPLETE verdict off a row no agent ever certified.

    The mirror image of :func:`reconcile_cut_row`: that one clears the cut mark
    and never touches the verdict; this one corrects the verdict and never
    touches the cut mark. Both are narrow on purpose, and the narrowness is the
    safety property -- neither can become a general "edit any row" door.

    WHAT MAKES THIS SAFE IS THE PREDICATE, not the caller. It fires only on a
    row that is BOTH ``agent_state = 'COMPLETE'`` AND ``cut_reason IS NOT NULL``
    -- a row closed by a CLOSURE path (backstop capture, reap, truncation
    salvage) that nonetheless carries a COMPLETE verdict. A row the agent
    finalized itself has ``cut_reason IS NULL`` (see
    :func:`finalize_agent_contract_handoff`, where leaving that argument alone
    is what produces a clean closure) and is therefore unreachable from here.
    A genuine completion can never be demoted by this statement.

    WHY THE CASE EXISTS AT ALL. The SubagentStop backstop captures a turn that
    emitted a valid fenced envelope but never ran ``gaia contract finalize``,
    and it records that fence's own ``agent_state`` -- COMPLETE included. The
    existing downgrade in ``handoff_persister`` covers only the REAPING branch
    (an orphaned nascent row being converged), so a fence-only turn, which has
    no nascent row to converge, keeps its self-declared COMPLETE. That row then
    satisfies the briefs invariant "a closed plan must have a COMPLETE handoff"
    (``gaia/briefs/store.py``) for a turn nobody completed.

    IN_PROGRESS is the honest replacement, matching the reaping branch: the turn
    ran and did not close, which is exactly what happened.

    Returns ``{"status": "applied", "handoff_id": int, "contract_id": str}`` or
    ``{"status": "skipped", "reason": ...}`` (``no_contract_id`` / ``no_row`` /
    ``not_demotable``).
    """
    if not contract_id:
        return {"status": "skipped", "reason": "no_contract_id"}

    _assert_dispatch_can_write_handoff()

    def _work() -> dict:
        con = _connect(db_path)
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                cur = con.execute(
                    "UPDATE agent_contract_handoffs "
                    "   SET agent_state = 'IN_PROGRESS' "
                    " WHERE contract_id = ? "
                    "   AND agent_state = 'COMPLETE' "
                    "   AND cut_reason IS NOT NULL "
                    "RETURNING id",
                    (contract_id,),
                )
                returned = cur.fetchone()
                con.commit()
                if returned is None:
                    exists = con.execute(
                        "SELECT 1 FROM agent_contract_handoffs "
                        "WHERE contract_id = ? LIMIT 1",
                        (contract_id,),
                    ).fetchone()
                    reason = "not_demotable" if exists is not None else "no_row"
                    return {"status": "skipped", "reason": reason}
                return {
                    "status": "applied",
                    "handoff_id": returned["id"],
                    "contract_id": contract_id,
                }
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def dispatch_row_for_identity(
    session_id: "str | None",
    agent_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "dict | None":
    """Return the row for ``(session_id, agent_id)`` in ANY state, or None.

    The state-agnostic sibling of :func:`find_orphaned_dispatched_handoff`. Both
    key on the coordinate pair a birth stamps, but they answer different
    questions: the orphan finder asks "is a born row still open?", this asks
    "which row belongs to this turn?".

    ADOPTION is why the distinction now matters. When a turn adopts the identity
    minted for it, its ``gaia contract finalize`` CONVERGES the born row itself,
    so by the time SubagentStop runs, the row is no longer 'DISPATCHED' and the
    orphan finder correctly reports nothing. The binding stamped at birth
    (``plan_task_id``, ``parent_handoff_id``) survives that convergence untouched,
    and a reader that needs it -- the blind-verification gate above all -- must
    still be able to reach it. Restricting to 'DISPATCHED' would make an adopted
    turn look unbound and silently drop the gate that forbids a plan-task-bound
    producer from self-COMPLETEing.

    Pass a MINTED handle, not an agent name: the pair is unique per dispatch only
    in the minted space (see :func:`find_dispatched_row_by_agent_name` for why a
    name is not).

    Args:
        session_id: The dispatch session id (falsy -> None).
        agent_id:   The minted identity the row was born under (falsy -> None).
        db_path:    Optional explicit DB path (used by tests).

    Returns:
        ``{"id": int, "contract_id": str, "agent_id": str, "agent_state": str,
        "plan_task_id": int | None, "workspace": str | None,
        "dispatch_project": str | None}`` of the most-recent match, or None.
    """
    if not session_id or not agent_id:
        return None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT id, contract_id, agent_id, agent_state, plan_task_id, "
            "workspace, dispatch_project "
            "FROM agent_contract_handoffs "
            "WHERE session_id = ? AND agent_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (session_id, str(agent_id)),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "contract_id": row["contract_id"],
            "agent_id": row["agent_id"],
            "agent_state": row["agent_state"],
            "plan_task_id": row["plan_task_id"],
            "workspace": row["workspace"],
            "dispatch_project": row["dispatch_project"],
        }
    finally:
        con.close()


def dispatched_binding_plan_task_id(
    session_id: "str | None",
    agent_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "int | None":
    """Return the ``plan_task_id`` bound to the nascent DISPATCHED row for
    ``(session_id, agent_id)``, or None.

    The finalize gate keys blind verification on whether the
    turn's dispatch binding carries a ``plan_task_id``. A row born at dispatch
    stamps that binding alongside ``session_id`` + ``agent_id`` (the same
    coordinate pair :func:`find_orphaned_dispatched_handoff` reaps by), so the
    SubagentStop gate can recover the binding for the turn that is ending. Only
    a row still in the 'DISPATCHED' ROW state is consulted -- the binding of the
    turn as dispatched, before it converges to a terminal verdict; the
    most-recent (highest id) match wins. Returns None when no DISPATCHED row
    exists for that pair or its ``plan_task_id`` is NULL (an unbound turn --
    investigation / memory / a free-standing verifier turn).
    """
    if not session_id or not agent_id:
        return None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT plan_task_id FROM agent_contract_handoffs "
            "WHERE agent_state = 'DISPATCHED' AND session_id = ? AND agent_id = ? "
            "ORDER BY id DESC LIMIT 1",
            (session_id, agent_id),
        ).fetchone()
        if row is None:
            return None
        return row["plan_task_id"]
    finally:
        con.close()


def dispatched_binding_plan_task_id_by_contract(
    contract_id: "str | None",
    *,
    db_path: "Path | None" = None,
) -> "int | None":
    """Return the ``plan_task_id`` bound to the row for ``contract_id``, or None.

    The CONTRACT-KEYED sibling of :func:`dispatched_binding_plan_task_id` (which
    keys by the (session, agent) coordinate pair the live SubagentStop gate has).
    The ``gaia contract finalize`` CLI, by contrast, holds the draft's
    ``contract_id`` (== ``draft_id``) and NOT the harness session id, so it needs
    to recover the binding by that key instead.

    This is what lets the CLI finalize path close the
    role-blind self-COMPLETE leak: a turn born at dispatch stamps its
    ``plan_task_id`` onto the row, so before the CLI converges a draft to
    a terminal COMPLETE it can ask "is this turn bound to a plan task?" and refuse
    the self-COMPLETE when the answer is yes -- the SAME binding-keyed decision the
    SubagentStop gate already enforces, now applied at the CLI seam too so neither
    persistence path is a bypass.

    Unlike the session/agent reader, this does NOT restrict to the 'DISPATCHED'
    ROW state: the binding columns are preserved verbatim when finalize converges
    the nascent row (the DO UPDATE never touches plan_task_id), so the binding is
    readable both before convergence (the normal CLI-finalize case) and after (an
    idempotent re-finalize). Returns None when no row exists for ``contract_id``
    or its ``plan_task_id`` is NULL (an unbound turn -- investigation / memory / a
    free-standing verifier turn, all free to self-COMPLETE).

    THE BINDING IS A PROPERTY OF THE CHAIN, NOT OF ONE ROW, so an empty column
    is answered by walking BACK through ``continues_handoff_id`` to the nearest
    ancestor that carries one. The mint already copies the constraint onto every
    new link (``_CONTINUATION_CONSTRAINT_COLUMNS``), so this walk is what keeps
    the answer true for a link that was minted WITHOUT it -- by an older build,
    or by a mint that raced. It matters because a flat read here is the exact
    shape of the measured leak: the same agent, still on the same plan task,
    self-signed COMPLETE through a link whose own column was NULL. The walk is
    BACKWARD only -- a link is subject to what the turn it continues was bound
    to; a DESCENDANT's binding never reaches back to constrain its ancestor.

    Degrades to the flat read on any chain error, which is what a database
    without the ``continues_handoff_id`` column raises. Such a database holds no
    links at all, so the fallback loses nothing that exists; the walk only ever
    ADDS a constraint the flat read could not see.
    """
    if not contract_id:
        return None
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT plan_task_id FROM agent_contract_handoffs "
            "WHERE contract_id = ? LIMIT 1",
            (contract_id,),
        ).fetchone()
        if row is None:
            return None
        if row["plan_task_id"] is not None:
            return row["plan_task_id"]
        try:
            return _inherited_plan_task_id(con, contract_id)
        except Exception:
            return None
    finally:
        con.close()


def _inherited_plan_task_id(
    con: sqlite3.Connection, contract_id: str
) -> "int | None":
    """The nearest ANCESTOR binding of ``contract_id``'s continuation chain.

    Walks parent-ward from the row itself and returns the first non-NULL
    ``plan_task_id`` it meets, or None when the whole chain is unbound. Bounded
    by ``_MAX_CONTINUATION_LINKS`` and by a visited set, so a corrupt
    self-referential edge degrades to None instead of spinning inside a hook.
    """
    row = con.execute(
        "SELECT id, plan_task_id, continues_handoff_id "
        "FROM agent_contract_handoffs WHERE contract_id = ? LIMIT 1",
        (contract_id,),
    ).fetchone()
    seen: "set[int]" = set()
    for _ in range(_MAX_CONTINUATION_LINKS):
        if row is None:
            return None
        if row["plan_task_id"] is not None:
            return row["plan_task_id"]
        parent_id = row["continues_handoff_id"]
        if parent_id is None or parent_id in seen:
            return None
        seen.add(parent_id)
        row = con.execute(
            "SELECT id, plan_task_id, continues_handoff_id "
            "FROM agent_contract_handoffs WHERE id = ? LIMIT 1",
            (parent_id,),
        ).fetchone()
    return None


def insert_handoff_approval(
    handoff_id: int,
    approval_id: str,
    decision: str,
    decided_at: str,
    *,
    db_path: "Path | None" = None,
) -> int:
    """Insert a row into agent_contract_handoff_approvals.

    Args:
        handoff_id:  FK -> agent_contract_handoffs.id.
        approval_id: FK -> approval_grants.approval_id.
        decision:    One of APPROVED|REJECTED|EXPIRED|REVOKED.
        decided_at:  ISO8601 timestamp of the decision.
        db_path:     Optional explicit DB path (used by tests).

    Returns:
        Integer primary key of the inserted row.

    Raises:
        HandoffWriteForbidden: when GAIA_DISPATCH_AGENT names a non-curator.
        ValueError: if decision is not a valid enum value.
    """
    _assert_dispatch_can_write_handoff()

    _VALID_DECISIONS = {"APPROVED", "REJECTED", "EXPIRED", "REVOKED"}
    if decision not in _VALID_DECISIONS:
        raise ValueError(
            f"invalid decision {decision!r}; must be one of "
            f"{sorted(_VALID_DECISIONS)}"
        )

    def _work() -> int:
        con = _connect(db_path)
        try:
            # BEGIN IMMEDIATE: this write shares the contract/handoff path and
            # may run concurrently with a racing backstop finalize; take the
            # write lock up front so it waits (busy_timeout) rather than
            # contending for a lock upgrade.
            con.execute("BEGIN IMMEDIATE")
            try:
                cur = con.execute(
                    """
                    INSERT INTO agent_contract_handoff_approvals
                        (handoff_id, approval_id, decision, decided_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (handoff_id, approval_id, decision, decided_at),
                )
                approval_row_id = cur.lastrowid
                con.commit()
                return approval_row_id
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(_work)


def list_agent_contract_handoffs(
    *,
    workspace: str | None = None,
    agent_id: str | None = None,
    session_id: str | None = None,
    brief_id: int | None = None,
    agent_state: str | None = None,
    contract_id: str | None = None,
    harness_agent_id: str | None = None,
    cut_reason: str | None = None,
    any_cut: bool = False,
    plan_task_ids: "Sequence[int] | None" = None,
    since: str | None = None,
    until: str | None = None,
    text: str | None = None,
    agent_name: str | None = None,
    limit: int = 100,
    db_path: "Path | None" = None,
) -> list[dict]:
    """Query agent_contract_handoffs with optional filters.

    Args:
        workspace:   Filter by workspace name.
        agent_id:    Filter by agent identity string.
        session_id:  Filter by session ID.
        brief_id:    Filter by briefs.id FK.
        agent_state: Filter by resolved agent_state (turn status).
        contract_id: Filter by the idempotency key (the CLI-minted
            draft/contract id) -- see finalize_agent_contract_handoff.
        harness_agent_id: Filter by the harness's per-run agent id (stamped at
            SubagentStart -- see stamp_harness_agent_id). This is
            the recovery coordinate for a cut turn: the parent's Task result
            carries this id even when the subagent never finalized.
        cut_reason:  Filter by the exact cut marker (never_finalized /
            reaped / backstop_capture / salvaged_truncation -- gaia.state.CUT_REASONS).
        any_cut:     Filter to every row that did NOT close cleanly, whatever the
            reason (``cut_reason IS NOT NULL``). Ignored when ``cut_reason`` names
            a specific reason. Both forms are SQL-side on purpose: the cut
            population is a minority of the table, so filtering after ``limit``
            would silently return a handful of rows and read as "almost nothing
            was cut". Served by idx_agent_contract_handoffs_cut, the partial
            index over exactly this population.
        plan_task_ids: Filter to turns of these ``tasks.id`` values: rows bound
            to one of them, plus every unbound continuation whose
            ``continues_handoff_id`` chain reaches such a row -- the same
            nearest-ancestor binding ``_inherited_plan_task_id`` resolves.
        since / until: Inclusive ``created_at`` bounds, as ISO-8601 UTC
            strings. Applied in SQL, so ``limit`` counts only matching rows.
        text:        Substring of the dispatch prompt, dispatch description or
            envelope conclusion; ASCII
            case-insensitive, ``%`` and ``_`` literal.
        agent_name:  Read from the birth marker (:data:`BIRTH_AGENT_NAME_KEY`),
            so a finalized row, whose envelope replaced it, does not match.
        limit:       Maximum rows to return (default 100).
        db_path:     Optional explicit DB path (used by tests).

    Returns:
        List of dicts keyed by column name, ordered by created_at DESC.
    """
    con = _connect(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if workspace is not None:
            from gaia.store.workspace_retire import workspace_scope

            scope = workspace_scope(con, workspace)
            clauses.append(f"workspace IN ({','.join('?' * len(scope))})")
            params.extend(scope)
        if agent_id is not None:
            clauses.append("agent_id = ?")
            params.append(agent_id)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if brief_id is not None:
            clauses.append("brief_id = ?")
            params.append(brief_id)
        if agent_state is not None:
            clauses.append("agent_state = ?")
            params.append(agent_state)
        if contract_id is not None:
            clauses.append("contract_id = ?")
            params.append(contract_id)
        if harness_agent_id is not None:
            clauses.append("harness_agent_id = ?")
            params.append(harness_agent_id)
        if cut_reason is not None:
            clauses.append("cut_reason = ?")
            params.append(cut_reason)
        elif any_cut:
            clauses.append("cut_reason IS NOT NULL")
        if plan_task_ids is not None:
            if not plan_task_ids:
                return []
            marks = ",".join("?" * len(plan_task_ids))
            clauses.append(
                "id IN (WITH RECURSIVE chain(id, depth) AS ("
                "  SELECT id, 0 FROM agent_contract_handoffs"
                f"  WHERE plan_task_id IN ({marks})"
                "  UNION"
                "  SELECT c.id, chain.depth + 1 FROM agent_contract_handoffs c"
                "  JOIN chain ON c.continues_handoff_id = chain.id"
                "  WHERE c.plan_task_id IS NULL AND chain.depth < ?"
                ") SELECT id FROM chain)"
            )
            params.extend(plan_task_ids)
            params.append(_MAX_CONTINUATION_LINKS)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since)
        if until is not None:
            clauses.append("created_at <= ?")
            params.append(until)
        if text is not None:
            literal = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(
                "(dispatch_prompt LIKE ? ESCAPE '\\' "
                "OR dispatch_description LIKE ? ESCAPE '\\' "
                "OR (CASE WHEN json_valid(raw_handoff_json) "
                "THEN json_extract(raw_handoff_json, '$.conclusion') END) LIKE ? ESCAPE '\\')"
            )
            params.extend([f"%{literal}%"] * 3)
        if agent_name is not None:
            clauses.append(f"{_BIRTH_AGENT_NAME_SQL} = ?")
            params.append(agent_name)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = con.execute(
            f"SELECT * FROM agent_contract_handoffs {where} "
            f"ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        con.close()


def contract_fill_rate(
    *,
    since: str,
    until: str | None = None,
    workspace: str | None = None,
    db_path: "Path | None" = None,
) -> dict:
    """Count clean closes in a window carrying a surface (own or chain's) and a conclusion."""
    from gaia.contract.validator import conclusion_of

    clauses = [
        "cut_reason IS NULL",
        "agent_state <> 'DISPATCHED'",
        "contract_id NOT LIKE 'hook-backstop.%'",
        "created_at >= ?",
    ]
    params: list[Any] = [since]
    if until is not None:
        clauses.append("created_at <= ?")
        params.append(until)
    con = _connect(db_path)
    try:
        if workspace is not None:
            from gaia.store.workspace_retire import workspace_scope

            scope = workspace_scope(con, workspace)
            clauses.append(f"workspace IN ({','.join('?' * len(scope))})")
            params.extend(scope)
        params.append(_MAX_CONTINUATION_LINKS)
        rows = con.execute(
            "WITH RECURSIVE closed AS ("
            f"  SELECT id, raw_handoff_json FROM agent_contract_handoffs WHERE {' AND '.join(clauses)}"
            "), lineage(root, surface, parent, depth) AS ("
            "  SELECT h.id, json_extract(h.kernel_sections, '$.surface'),"
            "         h.continues_handoff_id, 0"
            "  FROM closed c JOIN agent_contract_handoffs h ON h.id = c.id"
            "  UNION ALL"
            "  SELECT l.root, json_extract(p.kernel_sections, '$.surface'),"
            "         p.continues_handoff_id, l.depth + 1"
            "  FROM lineage l JOIN agent_contract_handoffs p ON p.id = l.parent"
            "  WHERE TRIM(COALESCE(l.surface, '')) = '' AND l.depth < ?"
            ") SELECT c.raw_handoff_json, EXISTS ("
            "  SELECT 1 FROM lineage l WHERE l.root = c.id"
            "  AND TRIM(COALESCE(l.surface, '')) <> ''"
            ") AS has_surface FROM closed c",
            params,
        ).fetchall()
    finally:
        con.close()

    def has_conclusion(raw: "str | None") -> bool:
        try:
            return conclusion_of(json.loads(raw or "{}")) is not None
        except (TypeError, ValueError):
            return False

    total = len(rows)
    counts = {
        "surface": sum(1 for row in rows if row["has_surface"]),
        "conclusion": sum(1 for row in rows if has_conclusion(row["raw_handoff_json"])),
    }
    report: dict = {"since": since, "until": until, "rows": total}
    for field, filled in counts.items():
        report[field] = {"filled": filled, "rate": filled / total if total else None}
    return report


# ---------------------------------------------------------------------------
# Public API: insert_episode / insert_episode_anomaly
# ---------------------------------------------------------------------------
#
# Episodes are the persistence target for SubagentStop telemetry
# (EpisodicMemory.store_episode): every agent turn produces one row in the
# ``episodes`` table plus zero or more child rows in ``episode_anomalies``;
# _record_claim_ambiguity writes one more of each when a dispatch claim is refused.
#
# No agent_permissions enforcement: episodes are system-internal telemetry
# written by hook-side code (not by named subagents).
# This mirrors the approach used for ``approval_grants`` and
# ``agent_contract_handoffs`` -- they are infrastructure tables, not surfaces
# the per-agent permission matrix governs.
# ---------------------------------------------------------------------------

# Columns the episodes table accepts as direct INSERT targets. The schema
# also exposes ``rowid`` (implicit), but no field outside this whitelist is
# allowed at the writer boundary -- this keeps the contract explicit and
# stops accidental drift from the schema definition.
_EPISODE_COLUMNS = (
    "episode_id",
    "workspace",
    "timestamp",
    "session_id",
    "task_id",
    "agent",
    "tier",
    "type",
    "title",
    "prompt",
    "enriched_prompt",
    "wf_prompt",
    "clarifications",
    "keywords",
    "tags",
    "commands_executed",
    "context_metrics",
    "relevance_score",
    "outcome",
    "duration_seconds",
    "exit_code",
    "plan_status",
    "output_length",
    "output_tokens_approx",
)


def insert_episode(
    workspace: str,
    episode_id: str,
    fields: Mapping[str, Any],
    *,
    db_path: Path | None = None,
) -> dict:
    """Insert a row into the ``episodes`` table.

    Called from ``EpisodicMemory.store_episode()`` and ``_record_claim_ambiguity``;
    there is no per-agent permission check.

    JSON-shaped columns (``clarifications``, ``keywords``, ``tags``,
    ``commands_executed``, ``context_metrics``) accept either a Python
    container -- which the writer serializes via ``json.dumps`` -- or a
    pre-serialized string. ``None`` is preserved as SQL NULL.

    Args:
        workspace: Workspace name (FK -> workspaces.name). Required.
        episode_id: PK for the new row. Required.
        fields: Dict of column -> value pairs. Recognized keys are the
            columns in ``_EPISODE_COLUMNS`` minus ``workspace`` and
            ``episode_id``. Unknown keys are silently dropped (callers may
            pass workflow-shaped dicts that contain telemetry fields that
            do not map to columns).
        db_path: Optional explicit DB path (used by tests).

    Returns:
        ``{"status": "applied", "episode_id": <id>}`` on success.
        ``{"status": "error", "reason": str}`` on failure.
    """
    if not workspace or not workspace.strip():
        return {"status": "error", "reason": "workspace required"}
    if not episode_id or not episode_id.strip():
        return {"status": "error", "reason": "episode_id required"}

    # Normalize: serialize JSON-shaped values, preserve scalars and NULLs.
    json_cols = {
        "clarifications",
        "keywords",
        "tags",
        "commands_executed",
        "context_metrics",
    }
    data: dict[str, Any] = {"workspace": workspace, "episode_id": episode_id}
    for col in _EPISODE_COLUMNS:
        if col in ("workspace", "episode_id"):
            continue
        if col not in fields:
            continue
        val = fields[col]
        if val is None:
            data[col] = None
            continue
        if col in json_cols and not isinstance(val, str):
            data[col] = _json.dumps(val)
        else:
            data[col] = val

    # timestamp defaults to now() when caller did not supply one.
    if "timestamp" not in data or data["timestamp"] is None:
        data["timestamp"] = _now_iso()

    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    col_sql = ", ".join(cols)

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            _ensure_workspace_row(con, workspace)
            con.execute(
                f"INSERT INTO episodes ({col_sql}) VALUES ({placeholders})",
                tuple(data[c] for c in cols),
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        # Automatic retention: once
        # the row is safely committed, occasionally prune episodes older than
        # the retention window. Gated to ~1/N inserts so it costs nothing on
        # the common turn; wrapped so a prune failure NEVER masks the
        # successful insert. See _maybe_prune_episodes / prune_episodes.
        _maybe_prune_episodes(db_path=db_path)
        return _applied({"episode_id": episode_id})
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Episode retention (automatic, DB-side)
# ---------------------------------------------------------------------------
#
# Left unbounded, ``episodes`` grows without limit and slows every full-table
# read.
#
# Policy: 90 days (user decision). ``prune_episodes`` is the testable unit --
# a single ``DELETE FROM episodes WHERE timestamp < cutoff``. The schema's
# ``episodes_ad`` AFTER DELETE trigger keeps ``episodes_fts`` synchronized, so
# no separate FTS cleanup is needed. EpisodicMemory.store_episode stamps
# ``datetime.now(timezone.utc).isoformat()`` (fixed ``+00:00`` offset), so a
# lexicographic string comparison against a cutoff built the same way is
# correct for those rows; a row inserted without a timestamp gets ``_now_iso()``
# (``...Z``) and compares by that string order.
#
# Trigger point: inside ``insert_episode``,
# behind a probabilistic 1/N gate (_maybe_prune_episodes). This keeps the cost
# off the hot path -- a turn pays for the prune only ~1/N of the time -- while
# staying fully automatic with no new scheduler, hook, or cron.

EPISODE_RETENTION_DAYS = 90

# How often (1 in N) a successful insert triggers a prune sweep. Overridable
# via env for tests / tuning. A value <= 1 makes every insert prune (used by
# the regression test to force deterministic behavior).
_PRUNE_SAMPLE_RATE_DEFAULT = 50
PRUNE_NEVER = "never"
PRUNE_SAMPLE_RATE_KNOBS = (
    "GAIA_EPISODE_PRUNE_SAMPLE_RATE",
    "GAIA_HARNESS_EVENT_PRUNE_SAMPLE_RATE",
    "GAIA_HANDOFF_PRUNE_SAMPLE_RATE",
)


def _prune_sample_rate(env_var: str = "GAIA_EPISODE_PRUNE_SAMPLE_RATE") -> int:
    """Resolve the 1-in-N prune sampling rate from ``env_var``.

    Shared by all DB-side retention gates (episodes, harness_events,
    agent_contract_handoffs); each passes its own env var so a test can force
    one table's gate deterministically without affecting the others. A value
    <= 1 makes every insert prune, ``never`` (0) makes none; a missing or
    malformed value falls back to ``_PRUNE_SAMPLE_RATE_DEFAULT``.
    """
    raw = os.environ.get(env_var)
    if raw is None:
        return _PRUNE_SAMPLE_RATE_DEFAULT
    if raw == PRUNE_NEVER:
        return 0
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return _PRUNE_SAMPLE_RATE_DEFAULT
    return val if val >= 1 else 1


def prune_episodes(
    cutoff_days: int = EPISODE_RETENTION_DAYS,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete ``episodes`` rows older than ``cutoff_days`` (default 90).

    Runs a single ``DELETE FROM episodes WHERE timestamp < ?``. The schema's
    ``episodes_ad`` AFTER DELETE trigger keeps ``episodes_fts`` consistent, so
    the FTS index is maintained automatically -- no manual FTS delete here.

    Returns ``{"status": "applied", "deleted": <n>, "cutoff": <iso>}`` on
    success, or ``{"status": "error", "reason": str}`` on failure.
    """
    from datetime import timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(days=cutoff_days)).isoformat()
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                "DELETE FROM episodes WHERE timestamp < ?",
                (cutoff,),
            )
            deleted = cur.rowcount
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {"status": "applied", "deleted": deleted, "cutoff": cutoff}
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def _maybe_prune_episodes(db_path: Path | None = None) -> None:
    """Probabilistically run ``prune_episodes`` after a successful insert.

    Best-effort: any failure is swallowed so it can never mask the insert that
    just succeeded. Fires with probability ``1/_prune_sample_rate()``.
    """
    import random

    try:
        rate = _prune_sample_rate()
        if rate and (rate <= 1 or random.randint(1, rate) == 1):
            prune_episodes(db_path=db_path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# harness_events retention (automatic, DB-side)
# ---------------------------------------------------------------------------
#
# ``harness_events`` is the append-only audit mirror written on every hook
# firing (write_harness_event); left unbounded it slows every full-table read
# and inflates the DB file.
#
# Policy: 90 days (user decision -- parity with episodes). ``prune_harness_events``
# is the testable unit: a single ``DELETE FROM harness_events WHERE ts < cutoff``.
# The ``ts`` column is written by _now_iso() (fixed ``...Z`` UTC format), so the
# cutoff MUST be built with the SAME strftime format -- NOT datetime.isoformat()
# (which episodes uses) -- for the lexicographic string comparison to be correct.
# harness_events has no FK and no child tables, so the DELETE needs no cascade.
#
# Trigger point: inside write_harness_event and
# write_task_close_override_divergence_event, behind the shared 1/N probabilistic
# gate, mirroring episodes; write_harness_event_lean does not sweep.

HARNESS_EVENT_RETENTION_DAYS = 90
_HARNESS_EVENT_PRUNE_ENV = "GAIA_HARNESS_EVENT_PRUNE_SAMPLE_RATE"


def _retention_cutoff_iso(cutoff_days: int) -> str:
    """Cutoff timestamp in the ``_now_iso()`` (``%Y-%m-%dT%H:%M:%SZ``) format.

    harness_events.ts and agent_contract_handoffs.created_at are both written by
    _now_iso(), so their retention cutoff must use the identical fixed-width UTC
    format for a lexicographic comparison to be valid. (episodes uses
    datetime.isoformat() with a ``+00:00`` offset and therefore builds its cutoff
    differently -- do not unify the two.)
    """
    from datetime import timedelta

    return (datetime.now(timezone.utc) - timedelta(days=cutoff_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def prune_harness_events(
    cutoff_days: int = HARNESS_EVENT_RETENTION_DAYS,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete ``harness_events`` rows older than ``cutoff_days`` (default 90).

    Returns ``{"status": "applied", "deleted": <n>, "cutoff": <iso>}`` on
    success, or ``{"status": "error", "reason": str}`` on failure.
    """
    cutoff = _retention_cutoff_iso(cutoff_days)
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                "DELETE FROM harness_events WHERE ts < ?",
                (cutoff,),
            )
            deleted = cur.rowcount
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {"status": "applied", "deleted": deleted, "cutoff": cutoff}
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def _maybe_prune_harness_events(db_path: Path | None = None) -> None:
    """Probabilistically prune harness_events after a successful insert.

    Best-effort: any failure is swallowed so it can never mask the insert that
    just succeeded. Fires with probability ``1/_prune_sample_rate(...)``.
    """
    import random

    try:
        rate = _prune_sample_rate(_HARNESS_EVENT_PRUNE_ENV)
        if rate and (rate <= 1 or random.randint(1, rate) == 1):
            prune_harness_events(db_path=db_path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# agent_contract_handoffs retention (automatic, DB-side)
# ---------------------------------------------------------------------------
#
# ``agent_contract_handoffs`` persists one terminal contract row per finalized
# agent turn. Policy: 90 days (user decision -- parity with episodes).
#
# FK/cascade: agent_contract_handoff_approvals.handoff_id REFERENCES
# agent_contract_handoffs(id) ON DELETE CASCADE (schema.sql). _connect() sets
# ``PRAGMA foreign_keys = ON``, so deleting an expired handoff cascade-deletes
# its join rows in agent_contract_handoff_approvals -- exactly the desired
# behavior (the approval_grants rows themselves are NOT touched; only the join
# rows linking them to the pruned handoff are removed). No orphan rows are left.
#
# The ``created_at`` column is written by _now_iso() (``...Z`` UTC format), so
# the cutoff is built with the same strftime format via _retention_cutoff_iso.
#
# Trigger point: inside finalize_agent_contract_handoff, on the winner (created)
# branch after commit, behind the shared 1/N gate.

HANDOFF_RETENTION_DAYS = 90
_HANDOFF_PRUNE_ENV = "GAIA_HANDOFF_PRUNE_SAMPLE_RATE"


def prune_handoffs(
    cutoff_days: int = HANDOFF_RETENTION_DAYS,
    *,
    db_path: Path | None = None,
) -> dict:
    """Delete ``agent_contract_handoffs`` rows older than ``cutoff_days`` (90).

    Runs a single ``DELETE FROM agent_contract_handoffs WHERE created_at < ?``.
    With foreign_keys ON (set by _connect), the ON DELETE CASCADE on
    agent_contract_handoff_approvals.handoff_id removes the matching join rows
    automatically -- no separate cleanup needed. A row holding a pending
    proposal is kept until the proposal is decided, so no proposal is lost.

    Returns ``{"status": "applied", "deleted": <n>, "cutoff": <iso>}`` on
    success, or ``{"status": "error", "reason": str}`` on failure.
    """
    cutoff = _retention_cutoff_iso(cutoff_days)
    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            cur = con.execute(
                "DELETE FROM agent_contract_handoffs WHERE created_at < ? AND id NOT IN "
                "(SELECT handoff_id FROM proposals WHERE status = 'pending')",
                (cutoff,),
            )
            deleted = cur.rowcount
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {"status": "applied", "deleted": deleted, "cutoff": cutoff}
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()


def _maybe_prune_handoffs(db_path: Path | None = None) -> None:
    """Probabilistically prune agent_contract_handoffs after a successful write.

    Best-effort: any failure is swallowed so it can never mask the finalize that
    just succeeded. Fires with probability ``1/_prune_sample_rate(...)``.
    """
    import random

    try:
        rate = _prune_sample_rate(_HANDOFF_PRUNE_ENV)
        if rate and (rate <= 1 or random.randint(1, rate) == 1):
            prune_handoffs(db_path=db_path)
    except Exception:
        pass


_EPISODE_ANOMALY_COLUMNS = (
    "episode_id",
    "workspace",
    "timestamp",
    "type",
    "severity",
    "message",
    "payload",
)


def insert_episode_anomaly(
    workspace: str,
    episode_id: str,
    fields: Mapping[str, Any],
    *,
    db_path: Path | None = None,
) -> dict:
    """Insert a row into the ``episode_anomalies`` child table.

    Args:
        workspace: Workspace name (denormalized; matches parent episode).
        episode_id: FK -> episodes.episode_id. The parent row must already
            exist (FK ON DELETE CASCADE).
        fields: Dict with optional keys ``timestamp``, ``type``, ``severity``,
            ``message``, ``payload``. ``payload`` is JSON-serialized when it
            is not already a string.
        db_path: Optional explicit DB path (used by tests).

    Returns:
        ``{"status": "applied"}`` on success or ``{"status": "error",
        "reason": str}`` on failure.
    """
    if not workspace or not workspace.strip():
        return {"status": "error", "reason": "workspace required"}
    if not episode_id or not episode_id.strip():
        return {"status": "error", "reason": "episode_id required"}

    anomaly_type = fields.get("type")
    if not anomaly_type or not str(anomaly_type).strip():
        return {"status": "error", "reason": "type required"}

    payload = fields.get("payload")
    if payload is not None and not isinstance(payload, str):
        payload = _json.dumps(payload)

    ts = fields.get("timestamp") or _now_iso()
    severity = fields.get("severity")
    message = fields.get("message")

    con = _connect(db_path)
    try:
        con.execute("BEGIN")
        try:
            con.execute(
                """
                INSERT INTO episode_anomalies
                    (episode_id, workspace, timestamp, type, severity,
                     message, payload)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (episode_id, workspace, ts, anomaly_type, severity,
                 message, payload),
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return _applied()
    except Exception as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        con.close()
