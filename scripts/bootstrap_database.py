#!/usr/bin/env python3
"""bootstrap_database.py -- the migration engine behind ``gaia migrate``.

Brings a Gaia database from whatever version its ledger records to the version
this code expects, and is what ``gaia install``, ``gaia update`` and the lazy
first-run bootstrap reach through ``gaia migrate``. Cross-platform: it uses
Python's built-in ``sqlite3`` module, never the ``sqlite3`` CLI or ``bash``.

Five actions:
  (default) apply -- run the pending chain.
  --plan [--json] -- print the chain, what each step reaches, and what apply
                     would require; writes nothing, creates nothing.
  --restore FILE  -- put a backup back, keeping the current DB as a backup.
  --backup        -- write one verified manual backup, never pruned.
  --diagnose [--json] -- replay the chain on a scratch copy, rolled back; reads the DB only.

How a run treats the database:
  * Fresh (no file, or no tables): ``schema.sql`` builds it, the ledger is
    stamped at the floor, and every forward migration replays on top. Nothing
    pre-dates the run, so there is nothing to back up and nothing to consent.
  * Sealed (ledger rows present): only the migrations from the ledger to the
    expected version run. ``schema.sql`` is never applied to it.
  * Unsealed (tables but an empty ledger -- what older writer builds left
    behind): treated as a fresh build over existing data, so it is backed up
    and gated like a sealed one.

Every write of the chain -- schema, each migration, and each ledger seal --
runs inside ONE transaction, so an interruption at any point, including
between a migration and its seal, leaves the objects and the version exactly
as they were. Before that transaction opens on an existing database, a verified
gzip copy is written to ``<database dir>/backups/`` (the gaia.paths.backup format), keeping
the newest BACKUPS_KEPT; plain ``.db`` backups from earlier versions are left. A chain that
only adds structure then applies on its own; a chain in which any migration
reaches rows that already exist is refused until ``--consent-chain vA..vB``
names that exact chain (one consent for the whole chain), or until
``--apply-after-backup`` -- what ``gaia install`` passes -- lets the
verified backup stand in for it. A backup that fails integrity_check or does
not hold the counted rows stops the run before any write.

Configuration:
  - GAIA_DB    -- path of the DB. Default ~/.gaia/gaia.db.
  - SCHEMA_FILE-- override of schema.sql. Default <repo>/gaia/store/schema.sql.

The bootstrap never registers a workspace: only `gaia workspace declare` does.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parent.parent))
import migration_guard  # noqa: E402

_SCRIPT_DIR = Path(__file__).resolve().parent

_DEFAULT_DB = Path.home() / ".gaia" / "gaia.db"
GAIA_DB = Path(os.environ.get("GAIA_DB") or _DEFAULT_DB).expanduser()

SCHEMA_FILE = Path(
    os.environ.get("SCHEMA_FILE")
    or (_SCRIPT_DIR.parent / "gaia" / "store" / "schema.sql")
).expanduser()

MIG_DIR = _SCRIPT_DIR / "migrations"
DOCTOR_PY = _SCRIPT_DIR.parent / "bin" / "cli" / "doctor.py"

# The lowest ledger version an existing database may carry; schema.sql plus the
# replayed forward chain is what a fresh database is stamped from.
SCHEMA_FLOOR = 18

FRESH, SEALED, UNSEALED = "fresh", "sealed", "unsealed"

# gaia install applies data-reaching chains itself once the backup verifies;
# `gaia migrate apply` keeps asking for --consent-chain.
AFTER_BACKUP_FLAG = "--apply-after-backup"

BACKUPS_KEPT = 3
MANUAL = "manual"
_BACKUP_STAMP_RE = re.compile(r"-(pre-migrate|pre-restore|manual)-(\d{8}T\d{12}Z)\.db\.gz$")


def _log(msg: str) -> None:
    print(f"[bootstrap] {msg}")


def _err(msg: str) -> None:
    print(f"[bootstrap] {msg}", file=sys.stderr)


def _reinstall_hint() -> str:
    try:
        version = json.loads((_SCRIPT_DIR.parent / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        version = "<version>"
    return (
        f"This Gaia package at {_SCRIPT_DIR.parent} is incomplete. Reinstall it from the install folder: "
        f"`npm install @jaguilar87/gaia@{version} --save-exact` "
        "(plugin: `claude plugin update gaia@gaia-marketplace --scope local`), then run `gaia doctor`."
    )


def _migrate_command(action: str, *args: str) -> str:
    data = os.environ.get("GAIA_DATA_DIR")
    default = (Path(data) / "gaia.db") if data else _DEFAULT_DB
    words = ["gaia", "migrate", action, *args]
    if GAIA_DB.resolve() != default.expanduser().resolve():
        words += ["--db", f'"{GAIA_DB}"' if " " in str(GAIA_DB) else str(GAIA_DB)]
    return " ".join(words)


def _diagnose_next() -> str:
    return (
        f"Next: `{_migrate_command('diagnose')}` replays the chain on a verified scratch copy and names the "
        f"failing step and the route left (it needs no signature); `{_migrate_command('backup')}` keeps a "
        "verified copy of the store."
    )


def _gaia_sha256(value: str | None) -> str:
    """Scalar SHA-256 the ai_approval_events_hash trigger calls; registered so
    this connection matches gaia.store.writer._connect."""
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _connect(path: Path | None = None) -> sqlite3.Connection:
    """Autocommit connection to *path* (default GAIA_DB), foreign_keys OFF
    (table-rebuild migrations need it), with gaia_sha256 registered."""
    path = path or GAIA_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.isolation_level = None
    con.create_function("gaia_sha256", 1, _gaia_sha256, deterministic=True)
    return con


class ChainStepError(sqlite3.Error):
    """A statement of one chain step failed in SQLite; carries the step so apply and diagnose can name it."""

    def __init__(self, step: dict, cause: sqlite3.Error):
        super().__init__(f"{_step_label(step)} ({step['file']}) failed: {type(cause).__name__}: {cause}")
        self.step = step
        self.cause = cause


def _step_label(step: dict) -> str:
    return "schema.sql" if step["from"] is None else f"v{step['from']}->v{step['to']}"


def _scalar(con: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    row = con.execute(sql, params).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _read_expected_schema_version() -> int:
    """EXPECTED_SCHEMA_VERSION = N from doctor.py, the single source of truth."""
    if not DOCTOR_PY.is_file():
        _err(
            f"ERROR: doctor.py no encontrado en {DOCTOR_PY} "
            "(no puedo leer EXPECTED_SCHEMA_VERSION)"
        )
        _err(_reinstall_hint())
        sys.exit(1)
    m = re.search(
        r"^EXPECTED_SCHEMA_VERSION\s*=\s*(\d+)",
        DOCTOR_PY.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if not m:
        _err(f"ERROR: no pude parsear EXPECTED_SCHEMA_VERSION desde {DOCTOR_PY}")
        _err(_reinstall_hint())
        sys.exit(1)
    return int(m.group(1))


def _ledger_version(con: sqlite3.Connection) -> int:
    if not _scalar(
        con,
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='schema_version'",
    ):
        return 0
    return _scalar(con, "SELECT COALESCE(MAX(version), 0) FROM schema_version")


def _database_state(census: dict[str, int], ledger: int) -> str:
    if ledger:
        return SEALED
    return UNSEALED if census else FRESH


def _chain(start: int, expected: int) -> list[tuple[int, Path]]:
    """Migration files (target version, path) from ``start`` to ``expected``."""
    return [
        (n, MIG_DIR / f"v{n - 1}_to_v{n}.sql") for n in range(start + 1, expected + 1)
    ]


_ADD_COLUMN_RE = re.compile(
    r"^alter\s+table\s+[\"'`\[]?([a-z0-9_]+)[\"'`\]]?\s+add\s+column\s+[\"'`\[]?([a-z0-9_]+)",
    re.IGNORECASE,
)


# SQLite refuses to change the journal mode inside a transaction, so schema.sql's
# PRAGMA journal_mode is honoured once before the chain opens instead.
_JOURNAL_MODE_RE = re.compile(r"^pragma\s+journal_mode\b", re.IGNORECASE)


def _column_present(con: sqlite3.Connection, statement: str) -> bool:
    """Whether an ADD COLUMN statement's column already exists.

    SQLite has no ADD COLUMN IF NOT EXISTS, and the forward chain replays over
    a fresh schema.sql build that already carries every column, so an ADD
    COLUMN whose column is present is skipped rather than aborting the chain.
    """
    m = _ADD_COLUMN_RE.match(migration_guard.normalize(statement))
    if not m:
        return False
    table, column = m.group(1), m.group(2)
    return bool(
        _scalar(
            con,
            f"SELECT COUNT(*) FROM pragma_table_info('{table}') WHERE name=?",
            (column,),
        )
    )


def _run_script(con: sqlite3.Connection, sql: str) -> None:
    """Execute a script statement by statement inside the open transaction.

    ``executescript`` is avoided on purpose: it COMMITs any open transaction
    before running, which would split the chain into separately durable parts.
    """
    for statement in migration_guard.split_statements(sql):
        if _JOURNAL_MODE_RE.match(migration_guard.normalize(statement)):
            continue
        if _column_present(con, statement):
            continue
        con.execute(statement)


def _ledger_minimum(con: sqlite3.Connection) -> int | None:
    """min_code_version of the newest seal; None without the column or a value."""
    try:
        row = con.execute(
            "SELECT min_code_version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _ledger_columns(con: sqlite3.Connection) -> set[str]:
    return {row[0] for row in con.execute("SELECT name FROM pragma_table_info('schema_version')")}


def _migration_checksum(path: Path) -> str:
    """SHA-256 of a migration file's text, line endings normalized so a CRLF checkout seals the same value."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _migration_file(version: int) -> Path:
    return MIG_DIR / f"v{version - 1}_to_v{version}.sql"


def _diverged(con: sqlite3.Connection, expected: int) -> list[int]:
    """Sealed versions up to *expected* whose recorded checksum differs from this build's file for that number."""
    if "checksum" not in _ledger_columns(con):
        return []
    rows = con.execute(
        "SELECT version, checksum FROM schema_version WHERE checksum IS NOT NULL AND version <= ? ORDER BY version",
        (expected,),
    ).fetchall()
    return [version for version, recorded in rows
            if _migration_file(version).is_file() and _migration_checksum(_migration_file(version)) != recorded]


def _diverged_message(diverged: list[int]) -> str:
    sealed = ", ".join(f"v{n}" for n in diverged)
    return (
        f"ERROR: {GAIA_DB} sealed {sealed} from migration files that differ from this build's "
        "under the same number: another release line numbered its own migrations that way. "
        "Refusing -- the DB is left untouched. Install a build of the line that sealed them, or "
        "one that has merged that line and numbers its own migrations after them."
    )


def _fill_checksums(con: sqlite3.Connection, upto: int) -> None:
    """Record this build's checksum on every seal up to *upto* that has none (sealed before v81)."""
    if "checksum" not in _ledger_columns(con):
        return
    for (version,) in con.execute(
        "SELECT version FROM schema_version WHERE checksum IS NULL AND version <= ?", (upto,)
    ).fetchall():
        if _migration_file(version).is_file():
            con.execute(
                "UPDATE schema_version SET checksum = ? WHERE version = ?",
                (_migration_checksum(_migration_file(version)), version),
            )


def _stamp(
    con: sqlite3.Connection,
    version: int,
    description: str,
    now_utc: str,
    breaking: bool = False,
    checksum: str | None = None,
) -> None:
    """Seal ``version``; once the ledger has min_code_version and checksum, record them too.

    The minimum is carried from the previous seal and raised to ``version``
    only by a breaking migration. A ledger that never recorded one (sealed
    before v59) falls back to the last breaking migration on disk.
    """
    columns = _ledger_columns(con)
    if "min_code_version" not in columns:
        con.execute(
            "INSERT OR IGNORE INTO schema_version (version, applied_at, description) "
            "VALUES (?, ?, ?)",
            (version, now_utc, description),
        )
        return
    minimum = migration_guard.next_minimum(_ledger_minimum(con), version, breaking, MIG_DIR)
    if "checksum" not in columns:
        con.execute(
            "INSERT OR IGNORE INTO schema_version "
            "(version, applied_at, description, min_code_version) VALUES (?, ?, ?, ?)",
            (version, now_utc, description, minimum),
        )
        return
    con.execute(
        "INSERT OR IGNORE INTO schema_version "
        "(version, applied_at, description, min_code_version, checksum) VALUES (?, ?, ?, ?, ?)",
        (version, now_utc, description, minimum, checksum),
    )


def _scratch_dir() -> Path:
    data = os.environ.get("GAIA_DATA_DIR")
    return (Path(data).resolve() if data else Path.home() / ".gaia") / "scratch"


def _backup_dir() -> Path:
    """The folder gaia/paths/resolver.py::db_backup_dir names for GAIA_DB, resolved with the stdlib alone."""
    if GAIA_DB.parent.resolve() == _scratch_dir().resolve():
        return GAIA_DB.parent / f"{GAIA_DB.stem}.backups"
    return GAIA_DB.parent / "backups"


def _copy_verified(con: sqlite3.Connection, copy: Path, census: dict[str, int], label: str) -> None:
    """Copy *con* (only read) to *copy*; sqlite3.DatabaseError unless it passes integrity_check and holds *census*."""
    dest = sqlite3.connect(str(copy))
    try:
        con.backup(dest)
        verdict = dest.execute("PRAGMA integrity_check").fetchone()[0]
        copied = migration_guard.take_census(dest)
    finally:
        dest.close()
    if verdict != "ok" or copied != census:
        raise sqlite3.DatabaseError(
            f"{label} did not verify (integrity_check={verdict!r}, rows match={copied == census})"
        )


def _backup(
    con: sqlite3.Connection,
    ledger: int,
    now: datetime,
    census: dict[str, int],
    kind: str = "migrate",
) -> Path:
    """Write a compressed copy of the whole database beside it, proven to restore it.

    Raises sqlite3.DatabaseError unless the copy passes integrity_check and
    holds exactly the rows *census* counted, so nothing runs without one.
    Only the newest BACKUPS_KEPT backups of a *kind* other than MANUAL are kept.
    Stdlib only: the engine runs without the gaia package beside it.
    """
    backup_dir = _backup_dir()
    tag = MANUAL if kind == MANUAL else f"pre-{kind}"
    target = backup_dir / (
        f"{GAIA_DB.stem}-v{ledger}-{tag}-{now.strftime('%Y%m%dT%H%M%S%fZ')}.db.gz"
    )
    copy = target.with_name(f".{target.name}.copy")
    part = target.with_name(f".{target.name}.part")
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        _copy_verified(con, copy, census, f"backup {target}")
        with open(copy, "rb") as src, open(part, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6) as packed:
                shutil.copyfileobj(src, packed, 1 << 20)
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(part, target)
    except OSError as exc:
        raise sqlite3.DatabaseError(f"backup {target} could not be written ({exc})") from exc
    finally:
        for leftover in (copy, Path(f"{copy}-journal"), part):
            leftover.unlink(missing_ok=True)
    _prune_backups(backup_dir, kind)
    return target


def _stamped_backups(backup_dir: Path, kind: str | None = None) -> list[Path]:
    if not backup_dir.is_dir():
        return []
    stamped = sorted(
        (match.group(2), path)
        for path in backup_dir.glob("*.db.gz")
        if (match := _BACKUP_STAMP_RE.search(path.name))
        and kind in (None, match.group(1).split("-")[-1])
    )
    return [path for _stamp_text, path in stamped]


def _prune_backups(backup_dir: Path, kind: str = "migrate") -> None:
    """Delete all but the newest BACKUPS_KEPT backups of *kind*, by the stamp in their name; MANUAL ones stay."""
    if kind == MANUAL:
        return
    for path in _stamped_backups(backup_dir, kind)[:-BACKUPS_KEPT]:
        try:
            path.unlink()
        except OSError:
            continue


def _restore(backup: Path) -> None:
    """Put the verified *backup* back in place of GAIA_DB through a staged copy, so the backup itself survives.

    Stdlib only: the engine runs without the gaia package beside it.
    """
    staged = _staged_restore_path()
    try:
        with gzip.open(backup, "rb") as src, open(staged, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
            dst.flush()
            os.fsync(dst.fileno())
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    for sidecar in ("-wal", "-shm"):
        GAIA_DB.with_name(GAIA_DB.name + sidecar).unlink(missing_ok=True)
    for attempt in range(1, 11):
        try:
            os.replace(staged, GAIA_DB)
            return
        except PermissionError:
            if attempt == 10:
                raise
            time.sleep(0.05 * attempt)


def _staged_restore_path() -> Path:
    """Where _restore stages the decompressed backup; kept when the final replace fails."""
    return GAIA_DB.with_name(GAIA_DB.name + ".restore")


def _unpack(source: Path, staged: Path) -> None:
    with open(source, "rb") as probe:
        packed = probe.read(2) == b"\x1f\x8b"
    opener = gzip.open if packed else open
    with opener(source, "rb") as src, open(staged, "wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)


def _verified(path: Path) -> tuple[int, dict[str, int]]:
    """(ledger, census) of the database at *path*; raises sqlite3.DatabaseError unless it passes integrity_check."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        verdict = con.execute("PRAGMA integrity_check").fetchone()[0]
        if verdict != "ok":
            raise sqlite3.DatabaseError(f"integrity_check={verdict!r}")
        return _ledger_version(con), migration_guard.take_census(con)
    finally:
        con.close()


def _restore_from(source: Path, expected: int) -> int:
    """Put the backup *source* back as GAIA_DB once it and a pre-restore backup of GAIA_DB verify.

    Pages go through SQLite's backup API under GAIA_DB's lock, so another process never sees a swapped file."""
    retry = _migrate_command("restore", "--from", str(source))
    if not source.is_file():
        _err(f"ERROR: backup {source} does not exist. Nothing was restored.")
        _err(f"Next: `{_migrate_command('plan')}` lists the backups on hand.")
        return 1
    staged = _staged_restore_path()
    kept = None
    try:
        try:
            _unpack(source, staged)
            ledger, census = _verified(staged)
        except (OSError, EOFError, sqlite3.DatabaseError) as exc:
            _err(f"ERROR: backup {source} did not verify ({exc}). Nothing was restored.")
            _err(f"Next: `{_migrate_command('plan')}` lists the other backups on hand; restore one of those.")
            return 1
        con = _connect()
        try:
            live_census = migration_guard.take_census(con)
            if live_census:
                live_ledger = _ledger_version(con)
                try:
                    kept = _backup(con, live_ledger, datetime.now(timezone.utc), live_census, "restore")
                except sqlite3.Error as exc:
                    _err(f"ERROR: {exc}. Nothing was restored; the DB is unchanged.")
                    _err(
                        f"Next: `{_migrate_command('diagnose')}` says whether the live store itself verifies; "
                        f"once it does and {_backup_dir()} has room, re-run `{retry}`."
                    )
                    return 1
                _log(f"the database being replaced (v{live_ledger}) is kept, verified, at {kept}")
            src = sqlite3.connect(f"file:{staged}?mode=ro", uri=True)
            try:
                src.backup(con)
            except sqlite3.Error as exc:
                _err(f"ERROR: could not copy {source} into {GAIA_DB} ({exc}). Nothing was restored.")
                _err(f"Next: close the other Gaia sessions holding {GAIA_DB}, then re-run `{retry}`.")
                return 1
            finally:
                src.close()
            if migration_guard.take_census(con) != census:
                _err(f"ERROR: {GAIA_DB} does not hold the rows {source} holds after the restore.")
                if kept:
                    _err(f"Next: put the database it replaced back: `{_migrate_command('restore', '--from', str(kept))}`.")
                else:
                    _err(f"Next: re-run `{retry}` once nothing else writes {GAIA_DB}.")
                return 1
        finally:
            con.close()
    finally:
        staged.unlink(missing_ok=True)
    _log(f"restored {GAIA_DB} from {source} (schema v{ledger}).")
    if ledger < expected:
        _log(
            f"This Gaia expects v{expected}: its next `gaia migrate apply`, `gaia install` or "
            f"session start moves the database forward again. To stay at v{ledger}, install "
            "the Gaia release that wrote it first."
        )
    elif ledger > expected:
        _log(f"The backup is at v{ledger}, newer than this Gaia (v{expected}); `gaia migrate plan` says whether it may write.")
    return 0


def _apply_chain(
    con: sqlite3.Connection,
    state: str,
    start: int,
    chain: list[tuple[int, Path]],
    now_utc: str,
    commit: bool = True,
) -> None:
    """Schema (fresh/unsealed only), every migration and every seal, in one
    transaction; any exception rolls it back, a step's SQLite error as
    ChainStepError. With *commit* False it rolls back even on success."""
    if state != SEALED:
        con.execute("PRAGMA journal_mode = WAL")
    con.execute("BEGIN IMMEDIATE")
    try:
        if state != SEALED:
            step = {"from": None, "to": start, "file": str(SCHEMA_FILE)}
            try:
                _run_script(con, SCHEMA_FILE.read_text(encoding="utf-8"))
            except sqlite3.Error as exc:
                raise ChainStepError(step, exc) from exc
            _stamp(con, start, f"baseline floor: schema.sql at v{start}", now_utc)
        for n, mig_file in chain:
            _log(f"migration v{n - 1}->v{n}: applying {mig_file}")
            sql = mig_file.read_text(encoding="utf-8")
            try:
                _run_script(con, sql)
            except sqlite3.Error as exc:
                raise ChainStepError({"from": n - 1, "to": n, "file": str(mig_file)}, exc) from exc
            _stamp(
                con,
                n,
                f"applied migration {mig_file.name}",
                now_utc,
                breaking=migration_guard.is_breaking(sql),
                checksum=_migration_checksum(mig_file),
            )
        _fill_checksums(con, chain[-1][0] if chain else start)
        con.execute("COMMIT" if commit else "ROLLBACK")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise


def _open_for_plan() -> sqlite3.Connection | None:
    """Read-only connection, or None when the database does not exist yet."""
    if not GAIA_DB.is_file():
        return None
    return sqlite3.connect(f"file:{GAIA_DB}?mode=ro", uri=True)


def _assess_chain(
    chain: list[tuple[int, Path]], census: dict[str, int]
) -> list[migration_guard.Verdict]:
    return migration_guard.assess_chain(
        [(path.stem, path.read_text(encoding="utf-8")) for _, path in chain], census
    )


def plan_report(expected: int) -> dict:
    """What apply would do to GAIA_DB, read-only: the dict `--plan --json` prints, ``exit`` its return code."""
    con = _open_for_plan()
    census = migration_guard.take_census(con) if con else {}
    ledger = _ledger_version(con) if con else 0
    minimum = _ledger_minimum(con) if con else None
    diverged = _diverged(con, expected) if con and ledger else []
    if con:
        con.close()
    state = _database_state(census, ledger)
    backup_dir = _backup_dir()
    report = {
        "database": str(GAIA_DB),
        "state": state,
        "ledger": ledger,
        "expected": expected,
        "min_code_version": minimum,
        "min_code_version_after": minimum,
        "direction": "current",
        "chain": None,
        "migrations": [],
        "missing": [],
        "consent_command": None,
        "diverged": diverged,
        "backup_dir": str(backup_dir),
        "backups": [str(p) for p in reversed(_stamped_backups(backup_dir))],
        "exit": 0,
    }
    if state == FRESH:
        report["direction"] = FRESH
        return report
    if diverged:
        report.update(direction="diverged", exit=1)
        return report
    if ledger > expected:
        compatible = minimum is not None and minimum <= expected
        report["direction"] = "ahead-compatible" if compatible else "ahead-refused"
        report["exit"] = 0 if compatible else 1
        return report
    start = ledger if state == SEALED else SCHEMA_FLOOR
    if start == expected and state == SEALED:
        return report
    chain = _chain(start, expected)
    report["chain"] = migration_guard.chain_label(start, expected)
    report["missing"] = [p.name for _, p in chain if not p.is_file()]
    if report["missing"]:
        report.update(direction="missing-migrations", exit=1)
        return report
    report["direction"] = "behind"
    after = minimum
    for n, path in chain:
        after = migration_guard.next_minimum(
            after, n, migration_guard.is_breaking(path.read_text(encoding="utf-8")), MIG_DIR
        )
    report["min_code_version_after"] = after
    verdicts = _assess_chain(chain, census)
    report["migrations"] = [
        {
            "migration": v.migration,
            "reaches": [
                {"verb": r.verb, "table": r.table, "rows": r.rows, "moved": r.moved}
                for r in v.reaches
            ],
        }
        for v in verdicts
    ]
    if any(v.reaches for v in verdicts):
        report["consent_command"] = migration_guard.consent_command(report["chain"])
    return report


def _print_plan(report: dict) -> None:
    ledger, expected, minimum = report["ledger"], report["expected"], report["min_code_version"]
    direction = report["direction"]
    print(f"database: {report['database']}")
    if direction == FRESH:
        print(
            f"fresh database: schema.sql builds it and the ledger is sealed at "
            f"v{expected}. Nothing to back up, nothing to consent."
        )
    elif direction == "ahead-compatible":
        print(
            f"ledger v{ledger} is newer than this code (v{expected}) and accepts "
            f"code from v{minimum}: nothing to apply, this code keeps writing."
        )
    elif direction == "ahead-refused":
        print(
            f"ledger v{ledger} is NEWER than this code (v{expected}) and requires "
            f"code at v{minimum if minimum is not None else ledger}; apply refuses."
        )
    elif direction == "diverged":
        print(_diverged_message(report["diverged"]).removeprefix("ERROR: "))
    elif direction == "current":
        print(f"ledger at v{ledger}: up to date, nothing to apply.")
    elif direction == "missing-migrations":
        print(f"missing migration files: {', '.join(report['missing'])}; apply refuses.")
    else:
        print(f"chain {report['chain']} ({len(report['migrations'])} migrations, {report['state']} database):")
        if report["state"] == UNSEALED:
            print("  schema.sql      rebuilds the unsealed database before the chain")
        for step in report["migrations"]:
            if not step["reaches"]:
                print(f"  {step['migration']:<15} structure only")
            for reach in step["reaches"]:
                count = (
                    f"up to {reach['rows']} rows moved into it earlier in the chain"
                    if reach["moved"]
                    else f"{reach['rows']} rows"
                )
                print(
                    f"  {step['migration']:<15} reaches data: {reach['verb']} on "
                    f"`{reach['table']}` ({count})"
                )
        after = report["min_code_version_after"]
        if after is not None and after != minimum:
            print(f"after the chain only builds of schema v{after} or later may write (today v{minimum if minimum is not None else '?'})")
        print(f"backup: written to {report['backup_dir']} before anything changes")
        if report["consent_command"]:
            print(f"consent: required once for the whole chain -> {report['consent_command']}")
        else:
            print("consent: none -- the chain only adds structure and applies on its own")
    if report["backups"]:
        print(f"backups on hand ({len(report['backups'])}), newest first:")
        for path in report["backups"]:
            print(f"  {path}")
        print("restore one: gaia migrate restore --from <backup>")


def _plan(expected: int, as_json: bool = False) -> int:
    report = plan_report(expected)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        _print_plan(report)
    return report["exit"]


def _backup_now() -> int:
    con = _open_for_plan()
    if con is None:
        _err(f"ERROR: there is no database at {GAIA_DB} to back up. Nothing was written.")
        _err(f"Next: `{_migrate_command('plan')}` says what apply would build there.")
        return 1
    try:
        census = migration_guard.take_census(con)
        ledger = _ledger_version(con)
        try:
            kept = _backup(con, ledger, datetime.now(timezone.utc), census, MANUAL)
        except sqlite3.Error as exc:
            _err(f"ERROR: {exc}. No backup was kept; the DB is unchanged.")
            _err(
                f"Next: `{_migrate_command('diagnose')}` says whether the store itself verifies; "
                f"if it does, make room in {_backup_dir()} and re-run `{_migrate_command('backup')}`."
            )
            return 1
    finally:
        con.close()
    _log(f"backup written and verified (schema v{ledger}, {sum(census.values())} rows): {kept}")
    _log(f"it is never pruned; put it back with `{_migrate_command('restore', '--from', str(kept))}`")
    return 0


def _replay_on_copy(state: str, ledger: int, chain: list[tuple[int, Path]], report: dict) -> None:
    """Fill *report* from replaying *chain*, rolled back, on a verified copy of GAIA_DB in a scratch folder it removes."""
    source = _open_for_plan()
    if source is None:
        raise sqlite3.DatabaseError(f"{GAIA_DB} disappeared before it could be copied")
    scratch = _scratch_dir()
    scratch.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="migrate-diagnose-", dir=scratch))
    copy = workdir / GAIA_DB.name
    start = ledger if state == SEALED else SCHEMA_FLOOR
    steps = [{"from": n - 1, "to": n, "file": str(path), "result": "not-run"} for n, path in chain]
    report["steps"] = steps
    try:
        try:
            _copy_verified(source, copy, migration_guard.take_census(source), f"the copy of {GAIA_DB}")
        finally:
            source.close()
        report["copy_verified"] = True
        con = _connect(copy)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                _apply_chain(con, state, start, chain, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             commit=False)
        except ChainStepError as exc:
            report["failed_step"] = {key: exc.step[key] for key in ("from", "to", "file")}
            report["error"] = f"{type(exc.cause).__name__}: {exc.cause}"
        finally:
            con.close()
        failed = report["failed_step"]
        for step in steps:
            if failed and (failed["from"] is None or step["to"] == failed["to"]):
                step["result"] = "not-run" if failed["from"] is None else "failed"
                break
            step["result"] = "ok"
        report["replay"] = "fails" if failed else "passes"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def diagnose_report(expected: int) -> dict:
    """The failing step and the route left, from a rolled-back replay on a scratch copy; the live DB is only read."""
    report = plan_report(expected)
    report.update(live="opened read-only; unchanged", copy_verified=False, replay="not-run", steps=[],
                  failed_step=None, error=None, route=[], note="")
    direction = report["direction"]
    backup = _migrate_command("backup")
    if direction == FRESH:
        report.update(note="No database yet: apply builds it from schema.sql.", route=[_migrate_command("apply")])
        return report
    if direction in ("current", "ahead-compatible"):
        report.update(note=f"Nothing is pending: the store at v{report['ledger']} is usable by this code.",
                      route=["gaia doctor"])
        return report
    if direction == "ahead-refused":
        minimum = report["min_code_version"] if report["min_code_version"] is not None else report["ledger"]
        report.update(note=f"The store is at v{report['ledger']}, newer than this code (v{expected}), and only "
                           f"a Gaia whose schema version is v{minimum} or later may write it. Install that "
                           "release; the store is left as it is.", route=["gaia doctor"])
        return report
    if direction == "missing-migrations":
        report.update(note=_reinstall_hint(), route=["gaia doctor"])
        return report
    state, ledger = report["state"], report["ledger"]
    chain = _chain(ledger if state == SEALED else SCHEMA_FLOOR, expected)
    try:
        _replay_on_copy(state, ledger, chain, report)
    except (OSError, sqlite3.Error) as exc:
        report.update(
            exit=1, error=f"{type(exc).__name__}: {exc}", route=[_migrate_command("plan")],
            note=f"No automatic route: the store could not be copied and verified ({exc}). Keep {GAIA_DB} "
                 f"and the backups `{_migrate_command('plan')}` lists; do not move or delete them.",
        )
        return report
    if report["failed_step"] is None:
        apply = _migrate_command("apply", "--consent-chain", report["chain"]) if report["consent_command"] \
            else _migrate_command("apply")
        report["route"] = [backup, apply]
        report["note"] = (
            f"The chain {report['chain']} applies cleanly on a copy of this store. Keep a verified copy, then "
            "apply it. If apply failed anyway, the cause was outside the chain (a full disk, another process "
            "holding the store): re-run it once that is cleared."
        )
        return report
    report["exit"] = 1
    report["route"] = [backup, _migrate_command("diagnose", "--json")]
    report["note"] = (
        f"No automatic route: migration {_step_label(report['failed_step'])} fails on this store "
        f"({report['error']}). "
        f"The store is unchanged at v{ledger}. Keep a verified copy with `{backup}` and keep the backups "
        f"`{_migrate_command('plan')}` lists; no Gaia verb recovers this store yet. Report the failure with "
        f"the output of `{_migrate_command('diagnose', '--json')}`."
    )
    return report


def _print_diagnosis(report: dict) -> None:
    print(f"database: {report['database']} (opened read-only; nothing in it changes)")
    if report["steps"]:
        verified = "a verified scratch copy" if report["copy_verified"] else "a scratch copy"
        print(f"chain {report['chain']} replayed on {verified}, then rolled back:")
        for step in report["steps"]:
            print(f"  v{step['from']}->v{step['to']}  {step['file']}  {step['result']}")
    if report["failed_step"]:
        failed = report["failed_step"]
        print(f"failing step: {_step_label(failed)} ({failed['file']})")
    if report["error"]:
        print(f"sqlite error: {report['error']}")
    print(report["note"])
    if report["route"]:
        print("next:")
        for command in report["route"]:
            print(f"  {command}")


def _diagnose(expected: int, as_json: bool = False) -> int:
    report = diagnose_report(expected)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        _print_diagnosis(report)
    return report["exit"]


def _apply(expected: int, consent_chain: str | None, after_backup: bool = False) -> int:
    if not SCHEMA_FILE.is_file():
        _err(f"ERROR: schema.sql no encontrado en {SCHEMA_FILE}")
        _err(_reinstall_hint())
        return 1

    _log(f"Initializing Gaia DB at {GAIA_DB}")
    _log(f"Using schema:  {SCHEMA_FILE}")

    now = datetime.now(timezone.utc)
    now_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    con = _connect()
    try:
        # Taken before anything in this run can add a row, so it names exactly
        # the data a migration could destroy rather than data this run produced.
        census = migration_guard.take_census(con)
        ledger = _ledger_version(con)
        state = _database_state(census, ledger)

        if state == SEALED and ledger < SCHEMA_FLOOR:
            _err(
                f"ERROR: DB at schema_version={ledger} is below the supported "
                f"floor v{SCHEMA_FLOOR}."
            )
            _err(
                f"In-place upgrade from pre-v{SCHEMA_FLOOR} databases is no longer supported."
            )
            _err(
                f"Recreate the DB: keep a verified copy with `{_migrate_command('backup')}`, "
                f"move {GAIA_DB} aside, then re-run `gaia install`."
            )
            return 1

        diverged = _diverged(con, expected)
        if diverged:
            _err(_diverged_message(diverged))
            return 1

        # A database newer than this code is never moved down. Within its
        # compatibility window this code may still use it, so there is nothing
        # to do; past a breaking migration the install must stop and name the fix.
        if ledger > expected:
            minimum = _ledger_minimum(con)
            if minimum is not None and minimum <= expected:
                _log(
                    f"schema_version: database v{ledger} is newer than this code "
                    f"(v{expected}) and accepts code from v{minimum}; nothing to apply."
                )
                return 0
            _err(
                f"ERROR: live DB schema_version={ledger} is NEWER than the "
                f"schema this code expects (v{expected}), and a breaking "
                f"migration requires code at v{minimum if minimum is not None else ledger} or newer."
            )
            _err("Refusing -- the DB is left untouched (no clobber).")
            _err(
                f"Install a Gaia whose EXPECTED_SCHEMA_VERSION >= "
                f"{minimum if minimum is not None else ledger}, then re-run. "
                "To validate without changing anything, run `gaia doctor`."
            )
            return 1

        start = ledger if state == SEALED else SCHEMA_FLOOR
        _log(f"schema_version: current={ledger}, expected={expected} ({state} database)")
        chain = _chain(start, expected)
        for n, mig_file in chain:
            if not mig_file.is_file():
                _err(f"ERROR: missing migration file {mig_file}")
                _err(f"Cannot advance to v{n}. The ledger remains at v{ledger}.")
                _err(
                    f"When bumping EXPECTED_SCHEMA_VERSION to v{n}, add "
                    f"scripts/migrations/v{n - 1}_to_v{n}.sql in the same commit."
                )
                _err(_reinstall_hint())
                return 1

        if state == SEALED and not chain:
            _log("schema_version up-to-date (no migrations pending)")
        else:
            label = migration_guard.chain_label(start, expected)
            reaching = [v for v in _assess_chain(chain, census) if v.reaches]
            consented = consent_chain == label
            if reaching and not consented and not after_backup:
                if consent_chain:
                    _err(
                        f"consent was given for {consent_chain}, but the pending "
                        f"chain is {label}."
                    )
                _err(migration_guard.format_chain_block(reaching, label, GAIA_DB, ledger))
                return 1
            if state != FRESH:
                try:
                    backup = _backup(con, ledger, now, census)
                except sqlite3.Error as exc:
                    _err(f"ERROR: {exc}. Nothing was migrated; the DB is unchanged.")
                    _err(
                        f"Next: `{_migrate_command('diagnose')}` says whether the store itself verifies "
                        f"and replays the chain on a scratch copy; once {_backup_dir()} has room, re-run this command."
                    )
                    return 1
                _log(f"backup written and verified: {backup}")
            if reaching:
                _log(
                    f"chain {label}: reaches existing data; applying "
                    + ("under consent" if consented else "after the verified backup")
                )
            try:
                _apply_chain(con, state, start, chain, now_utc)
            except BaseException as exc:
                _err(f"ERROR: migration chain {label} failed and was rolled back. ({exc})")
                if state == UNSEALED:
                    con.close()
                    try:
                        _restore(backup)
                    except OSError as restore_exc:
                        _err(
                            f"ERROR: could not restore {backup} over {GAIA_DB} ({restore_exc}). "
                            f"The restored copy is kept at {_staged_restore_path()}."
                        )
                        _err(
                            "Next: once nothing holds the database, put the backup back: "
                            f"`{_migrate_command('restore', '--from', str(backup))}`."
                        )
                        return 1
                    _err(f"the journal mode changed before the chain; {GAIA_DB} restored from {backup}.")
                if isinstance(exc, ChainStepError):
                    _err(f"failing step: {_step_label(exc.step)} ({exc.step['file']})")
                _err(f"schema_version ledger remains at v{ledger}; no object changed.")
                _err(_diagnose_next())
                if not isinstance(exc, sqlite3.Error):
                    raise
                return 1
            _log(f"chain {label}: applied and sealed at v{expected}")

        return _seed_and_check(con)
    finally:
        con.close()


def _seed_and_check(con: sqlite3.Connection) -> int:
    """Idempotent seeds and invariants that follow a current schema."""
    _perms = [
        ("clusters", "cloud-troubleshooter"),
        ("apps", "developer"),
        ("features", "developer"),
        ("libraries", "developer"),
        ("services", "developer"),
        ("gaia_installations", "gaia-system"),
        ("integrations", "gaia-system"),
        ("clusters_defined", "gitops-operator"),
        ("releases", "gitops-operator"),
        ("workloads", "gitops-operator"),
        ("clusters", "platform-architect"),
        ("tf_live", "platform-architect"),
        ("tf_modules", "platform-architect"),
    ]
    con.executemany(
        "INSERT OR IGNORE INTO agent_permissions "
        "(table_name, agent_name, allow_write) VALUES (?, ?, 1)",
        _perms,
    )
    _log("agent_permissions seeded (13 rows, 5 agents, brief B3 M2 mapping)")

    con.executescript(
        """
        INSERT INTO projects_fts(rowid, name, role, primary_language)
        SELECT rowid, name, role, primary_language
        FROM projects
        WHERE rowid NOT IN (SELECT rowid FROM projects_fts);

        INSERT INTO apps_fts(rowid, name, description, topic_key)
        SELECT rowid, name, description, topic_key
        FROM apps
        WHERE rowid NOT IN (SELECT rowid FROM apps_fts);

        INSERT INTO services_fts(rowid, name, description, topic_key)
        SELECT rowid, name, description, topic_key
        FROM services
        WHERE rowid NOT IN (SELECT rowid FROM services_fts);

        INSERT INTO briefs_fts(rowid, objective, context, approach)
        SELECT id, objective, context, approach
        FROM briefs
        WHERE id NOT IN (SELECT rowid FROM briefs_fts);
        """
    )
    fts_ok = True
    for base, mirror in (
        ("projects", "projects_fts"),
        ("apps", "apps_fts"),
        ("services", "services_fts"),
        ("briefs", "briefs_fts"),
    ):
        base_count = _scalar(con, f"SELECT COUNT(*) FROM {base}")
        mirror_count = _scalar(con, f"SELECT COUNT(*) FROM {mirror}")
        if base_count != mirror_count:
            _err(f"  WARN: {base} ({base_count}) != {mirror} ({mirror_count})")
            fts_ok = False
    _log(
        "FTS5 backfilled (4/4 consistency check passed)"
        if fts_ok
        else "FTS5 backfilled (consistency check WARNING -- ver lineas anteriores)"
    )

    checks = (
        ("agent_permissions rows >= 13",
         _scalar(con, "SELECT COUNT(*) FROM agent_permissions WHERE allow_write IS NOT NULL"),
         lambda v: v >= 13),
        ("distinct agents >= 5",
         _scalar(con, "SELECT COUNT(DISTINCT agent_name) FROM agent_permissions"),
         lambda v: v >= 5),
        ("FTS5 triggers == 12",
         _scalar(
             con,
             "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
             "AND (name LIKE '%_fts_%' OR name LIKE 'briefs_a%')",
         ),
         lambda v: v == 12),
        (f"schema_version >= floor v{SCHEMA_FLOOR}",
         _ledger_version(con),
         lambda v: v >= SCHEMA_FLOOR),
    )
    all_ok = True
    for label, value, ok in checks:
        passed = ok(value)
        all_ok = all_ok and passed
        _log(f"check: {label} (got {value}) -- {'PASS' if passed else 'FAIL'}")

    if all_ok:
        _log(f"Done. DB at {GAIA_DB} ready for `gaia` CLI operations.")
        return 0
    _err("Done WITH FAILURES. Revisa los checks marcados FAIL arriba.")
    _err("Next: `gaia doctor` grades the store and names the repair for each failed check.")
    return 1


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bootstrap_database.py",
        description="Migration engine behind `gaia migrate` (plan / apply).",
    )
    parser.add_argument(
        "--plan", action="store_true", help="print the pending chain; write nothing"
    )
    parser.add_argument(
        "--json", action="store_true", help="with --plan or --diagnose, print the report as one JSON object"
    )
    parser.add_argument(
        "--backup", action="store_true", help="write one verified manual backup, never pruned"
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="replay the pending chain on a verified scratch copy, rolled back; the DB is only read",
    )
    parser.add_argument(
        "--restore",
        metavar="BACKUP",
        type=Path,
        help="put BACKUP back as the database, keeping the current one as a verified backup",
    )
    parser.add_argument(
        migration_guard.CONSENT_FLAG,
        dest="consent_chain",
        metavar="vA..vB",
        help="consent, once, to a chain that reaches existing data",
    )
    parser.add_argument(
        AFTER_BACKUP_FLAG,
        dest="after_backup",
        action="store_true",
        help="apply a chain that reaches existing data once its backup verifies (gaia install)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the engine. ``argv`` defaults to no arguments (apply, no consent),
    so an in-process caller never inherits its host's command line."""
    args = _parse_args(argv or [])
    expected = _read_expected_schema_version()
    if args.plan:
        return _plan(expected, args.json)
    if args.diagnose:
        return _diagnose(expected, args.json)
    if args.backup:
        return _backup_now()
    if args.restore:
        return _restore_from(args.restore.expanduser(), expected)
    return _apply(expected, args.consent_chain, args.after_backup)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
