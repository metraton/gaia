"""
gaia memory -- Inspect, query, and curate Gaia memory.

Read subcommands operate on the episodic log (the activity history
mirrored into ``episodes`` / ``episodes_fts`` in ``~/.gaia/gaia.db``) and
on curated memory rows; ``show`` and ``get-relevant`` also bump read
telemetry on the rows they return:

  search <query> [--scope=memory|episodes|both] [--limit N] [--json]
                                          FTS5 search with hybrid scoring
  stats [--json]                         Episode count, index count, curated rows per type
  show <name> [--json]                  Curated memory row by (workspace, name)
  episode-show <episode_id> [--json]    Full episode with metadata
  list [--type=...] [--kind=...] [--workspace=<ws>]
                                          Enumerate curated memory rows
  get-relevant [--workspace=<ws>]       Compact SessionStart injection block
  conflicts [--threshold F] [--json]    Pairwise contradiction scan (curated)

Mutating subcommands operate on the curated ``memory`` table in
``~/.gaia/gaia.db`` (project / user / feedback / atom / decision / negative
notes). Memory is append-only: a changed agreement is a new row plus
``link --kind=supersedes``, never an overwrite -- reach for these verbs in
this order:

  append <name> --body="..." | --body-file=<path>
                                          PRIMARY additive verb: grows an
                                          existing row's body (separator
                                          "\\n\\n"), prior body kept in
                                          memory_history. Non-mutative (T0,
                                          no approval) -- appending only adds.

  add --name=<slug> --type=<project|user|feedback|atom|decision|negative>
      --kind=<fact|preference|decision|lesson|pending|defect|tool>
      --body="..." [--description=...] [--class=...] [--status=...]
      [--until=...] [--binary=... [--replaces=...]]
      [--workspace=<ws>] [--project=<name> | --project-ref=<identity>]
      [--replace] [--json]
                                          Creates a NEW row (distinct from
                                          append, which grows one). An
                                          existing name is refused
                                          (name_exists); --replace rewrites it
                                          in place to correct an error (T3), and
                                          a type=user name is never rewritten.
                                          DB-only writer. Requires >=1 explicit scope flag
                                          (--project preferred, or --workspace;
                                          --type=user needs none); refuses to
                                          write with both empty.
                                          --project anchors memory.project_ref
                                          (forward-only) by resolving a
                                          project name within --workspace to
                                          its stable project_identity; never
                                          guesses. Unresolvable/mismatched
                                          scope is a structured error (JSON:
                                          {"error","code"}) and writes no row.
                                          --workspace only => project_ref NULL,
                                          exit 0 (explicit degraded lane).

  reclassify <name> [--class=...] [--status=...] [--workspace=<ws>]
                                          Lifecycle transitions (open ->
                                          carry_forward -> graduated ->
                                          closed) without touching the body.
                                          Non-mutative (T0).

  edit                                    Retired: memory is append-only. A
                                          changed agreement is a new row plus
                                          link --kind=supersedes; an error is
                                          corrected with add --replace (T3).

  link <src> <dst> --kind=<relates_to|supersedes|derived_from|graduated_to>
      [--delete] [--workspace=<ws>]      Create/delete a memory_links edge.
                                          supersedes: src is the NEW row, dst
                                          the OLD one it replaces, which then
                                          leaves every injection:
                                          link decision_new decision_old.

  delete <name> [--hard] [--yes] [--json]
                                          DISCOURAGED BY CONVENTION: prefer
                                          reclassify (retire without losing
                                          history) or append (correct
                                          forward). Soft-delete (tombstone)
                                          by default, recoverable; --hard is
                                          irreversible. Stays T3 either way.
"""

from __future__ import annotations

# Repo-root import bootstrap so ``from gaia.store.writer import ...`` resolves
# regardless of cwd (the CLI is launched from many places).
import sys as _sys
from pathlib import Path as _Path
_REPO_ROOT = _Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_REPO_ROOT))

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


# ---------------------------------------------------------------------------
# Root detection
# ---------------------------------------------------------------------------

def _find_project_root() -> Path:
    """Return the Gaia instance root: the highest ancestor of cwd, up to Path.home(), holding a Gaia .claude/.

    ``find_highest_claude_root`` prefers the top-most ancestor whose .claude/
    holds hooks/, agents/ or skills/, so a nested .claude/ in a sub-repository
    or dev checkout does not shadow the real instance, else the top-most plain
    .claude/. When it finds none: INIT_CWD if it holds a .claude/, else cwd.
    """
    import sys as _sys
    import os

    # Resolve via the shared helper (tools/memory/paths.py).
    # Build the import path so this works regardless of sys.path state.
    _tools_dir = Path(__file__).resolve().parent.parent.parent / "tools"
    if str(_tools_dir) not in _sys.path:
        _sys.path.insert(0, str(_tools_dir))

    try:
        from memory.paths import find_highest_claude_root
        root = find_highest_claude_root()
        if root is not None:
            return root
    except ImportError:
        pass

    # Fallback: honour INIT_CWD if the helper was unavailable or found nothing.
    init_cwd = os.environ.get("INIT_CWD")
    if init_cwd and (Path(init_cwd) / ".claude").is_dir():
        return Path(init_cwd)

    return Path.cwd()


def _memory_base(project_root: Path) -> Path:
    return project_root / ".claude" / "project-context" / "episodic-memory"


# ---------------------------------------------------------------------------
# Lazy imports
# ---------------------------------------------------------------------------

def _import_episodic():
    try:
        from tools.memory.episodic import EpisodicMemory
        return EpisodicMemory
    except ImportError:
        return None


def _import_conflict_detector():
    try:
        from tools.memory.conflict_detector import detect_conflicts
        return detect_conflicts
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _days_old(timestamp_str: str) -> float:
    """Compute age in days from an ISO-8601 timestamp string."""
    if not timestamp_str:
        return 0.0
    try:
        ts = timestamp_str
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        recorded = datetime.fromisoformat(ts)
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=timezone.utc)
        delta = datetime.now(tz=timezone.utc) - recorded
        return max(0.0, delta.total_seconds() / 86400.0)
    except (ValueError, AttributeError):
        return 0.0


def _load_index(project_root: Path) -> dict:
    """Load index.json from episodic memory dir. Returns empty index on failure."""
    index_path = _memory_base(project_root) / "index.json"
    if not index_path.is_file():
        return {"episodes": []}
    try:
        return json.loads(index_path.read_text())
    except Exception:
        return {"episodes": []}


def _err(msg: str, as_json: bool) -> int:
    """Print an error and return exit code 1."""
    if as_json:
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)
    return 1


def _err_structured(msg: str, as_json: bool, *, code: str, **extra) -> int:
    """Machine-parseable error: ``_err`` plus a stable ``code`` a caller can
    branch on (and optional structured ``extra`` fields).

    Designed so an LLM (the orchestrator) that runs the command and reads the
    output can *manage* the failure deterministically rather than guess:

      * ``--json`` emits ``{"error": msg, "code": code, ...extra}`` -- parse
        ``code`` and route (retry workspace-only, ask the user, ...).
      * text mode prints ``Error [code]: msg`` to stderr, then each extra
        field on its own indented line.

    Exit code stays ``1`` -- the CLI's existing non-zero error convention --
    so callers that only check the exit code still see failure; ``code`` is
    the added discriminator for callers that read the payload.
    """
    if as_json:
        payload = {"error": msg, "code": code}
        payload.update(extra)
        print(json.dumps(payload))
    else:
        print(f"Error [{code}]: {msg}", file=sys.stderr)
        for k, v in extra.items():
            print(f"  {k}: {v}", file=sys.stderr)
    return 1


def _read_body_file(path_str: str) -> str:
    """Read body text from a file path or stdin.

    Pass ``"-"`` to read from ``sys.stdin`` until EOF (utf-8).
    Pass any other path string to read that file (utf-8).
    Raises ``FileNotFoundError`` for missing paths (caller converts to _err).
    """
    if path_str == "-":
        return sys.stdin.read()
    return Path(path_str).read_text(encoding="utf-8")


def _is_rich_body(body: str) -> bool:
    """Return True when *body* contains markdown structure that loses meaning
    when collapsed to a 60-char fallback at SessionStart injection.

    Detects any of:
      - Fenced code blocks (``` or ~~~)
      - Markdown headers (lines starting with ``#``)
      - two or more consecutive blank lines (3+ newlines in a row)
    """
    import re as _re
    if _re.search(r"^```|^~~~", body, _re.MULTILINE):
        return True
    if _re.search(r"^#{1,6} ", body, _re.MULTILINE):
        return True
    if _re.search(r"\n{3,}", body):
        return True
    return False


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _query_episodes_from_db(workspace: str | None = None) -> list[dict]:
    """Query episodes from gaia.db. Returns list of episode dicts.

    Falls back to empty list on any import/DB error (non-blocking).
    """
    try:
        import sys as _sys
        _REPO_ROOT = Path(__file__).resolve().parent.parent.parent
        if str(_REPO_ROOT) not in _sys.path:
            _sys.path.insert(0, str(_REPO_ROOT))
        from gaia.store.writer import _connect as _store_connect
        from gaia.project import current as _project_current
    except ImportError:
        return []

    ws = workspace or _project_current()
    try:
        con = _store_connect()
        try:
            if ws:
                from gaia.store.workspace_retire import workspace_scope

                scope = workspace_scope(con, ws)
                rows = con.execute(
                    f"SELECT * FROM episodes WHERE workspace IN ({','.join('?' * len(scope))}) "
                    "ORDER BY timestamp DESC",
                    scope,
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM episodes ORDER BY timestamp DESC"
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()
    except Exception:
        return []


def _count_episodes_from_db(workspace: str | None = None) -> int:
    """Return COUNT(*) from episodes table for the given workspace.

    Returns 0 on any error (non-blocking).
    """
    try:
        import sys as _sys
        _REPO_ROOT = Path(__file__).resolve().parent.parent.parent
        if str(_REPO_ROOT) not in _sys.path:
            _sys.path.insert(0, str(_REPO_ROOT))
        from gaia.store.writer import _connect as _store_connect
        from gaia.project import current as _project_current
    except ImportError:
        return 0

    ws = workspace or _project_current()
    try:
        con = _store_connect()
        try:
            if ws:
                from gaia.store.workspace_retire import workspace_scope

                scope = workspace_scope(con, ws)
                row = con.execute(
                    f"SELECT COUNT(*) FROM episodes WHERE workspace IN ({','.join('?' * len(scope))})",
                    scope,
                ).fetchone()
            else:
                row = con.execute("SELECT COUNT(*) FROM episodes").fetchone()
            return row[0] if row else 0
        finally:
            con.close()
    except Exception:
        return 0


def _count_episodes_fts_from_db() -> int:
    """Return row count from episodes_fts table in gaia.db.

    Returns -1 when the DB/table is unreachable (sentinel for broken state).
    """
    try:
        import sys as _sys
        _REPO_ROOT = Path(__file__).resolve().parent.parent.parent
        if str(_REPO_ROOT) not in _sys.path:
            _sys.path.insert(0, str(_REPO_ROOT))
        from gaia.store.writer import _connect as _store_connect
    except ImportError:
        return -1

    try:
        con = _store_connect()
        try:
            row = con.execute("SELECT COUNT(*) FROM episodes_fts").fetchone()
            return row[0] if row else 0
        finally:
            con.close()
    except Exception:
        return -1


def _search_episodes_fts_from_db(
    query: str,
    workspace: str | None = None,
    limit: int = 10,
) -> list[dict]:
    """FTS5 search over episodes_fts in gaia.db.

    Thin wrapper around the canonical reader
    ``gaia.store.reader.search_episodes_fts`` (the single implementation
    shared with the context injector). Resolves the default workspace here so
    the CLI keeps scoping results to the current project. Returns episode
    dicts enriched with an ``fts_rank`` field; empty list on any error.
    """
    try:
        import sys as _sys
        _REPO_ROOT = Path(__file__).resolve().parent.parent.parent
        if str(_REPO_ROOT) not in _sys.path:
            _sys.path.insert(0, str(_REPO_ROOT))
        from gaia.store.reader import search_episodes_fts as _search_fts
        from gaia.project import current as _project_current
    except ImportError:
        return []

    ws = workspace or _project_current()
    return _search_fts(query, workspace=ws, limit=limit)


def _cmd_stats(args) -> int:
    """Handle `gaia memory stats`.

    Reads episode count from episodes table in gaia.db (primary).
    Reads FTS5 indexed count from episodes_fts table in gaia.db.
    """
    as_json = getattr(args, "json", False)

    warnings: list[str] = []

    total_episodes = _count_episodes_from_db()

    # FTS5 indexed count from episodes_fts in gaia.db
    indexed = _count_episodes_fts_from_db()
    if indexed < 0:
        warnings.append(
            "episodes_fts table not reachable in gaia.db — DB may be missing or corrupt. "
            "Run: gaia doctor"
        )

    memory_counts: dict[str, dict[str, int]] = {}
    try:
        from gaia.store.reader import memory_counts_by_type
        memory_counts = memory_counts_by_type()
    except Exception as exc:  # noqa: BLE001 -- stats still reports the rest
        warnings.append(f"curated rows not counted: {exc}")

    output = {
        "total_episodes": total_episodes,
        "indexed": indexed,
        "memory": memory_counts,
        "warnings": warnings,
    }

    if as_json:
        print(json.dumps(output, indent=2))
    else:
        indexed_display = "unknown" if indexed < 0 else str(indexed)
        print(f"\n  Memory Stats")
        print(f"  Total episodes : {total_episodes}")
        print(f"  FTS5 indexed   : {indexed_display}")
        for type_name, counts in memory_counts.items():
            print(f"  {type_name:<15}: {counts['live']} live, {counts['superseded']} superseded")
        print("  Conflicts      : gaia memory conflicts --owner <owner>")
        for w in warnings:
            print(f"  WARN: {w}", file=sys.stderr)
        print()

    return 0


def _get_episode_from_db(episode_id: str) -> dict | None:
    """Fetch a single episode row from episodes table in gaia.db by episode_id.

    Returns the row as a dict, or None if not found or on any error.
    """
    try:
        import sys as _sys
        _REPO_ROOT = Path(__file__).resolve().parent.parent.parent
        if str(_REPO_ROOT) not in _sys.path:
            _sys.path.insert(0, str(_REPO_ROOT))
        from gaia.store.writer import _connect as _store_connect
    except ImportError:
        return None

    try:
        con = _store_connect()
        try:
            row = con.execute(
                "SELECT * FROM episodes WHERE episode_id = ?", (episode_id,)
            ).fetchone()
            return dict(row) if row else None
        finally:
            con.close()
    except Exception:
        return None


def _cmd_episode_show(args) -> int:
    """Handle `gaia memory episode-show <episode_id>`.

    ``gaia memory show <name>`` is the curated-memory lookup; this is the
    episode lookup. ``_cmd_show`` is an alias of this function (defined below).

    Reads the episodes table in gaia.db; an id that is not there is looked up
    through ``EpisodicMemory.get_episode``.
    """
    as_json = getattr(args, "json", False)
    episode_id = args.episode_id

    episode = _get_episode_from_db(episode_id)

    if episode is None:
        EpisodicMemory = _import_episodic()
        if EpisodicMemory is not None:
            try:
                mem = EpisodicMemory()
                episode = mem.get_episode(episode_id)
            except Exception as exc:
                return _err(f"Could not load episode: {exc}", as_json)

    if episode is None:
        return _err(f"Episode not found: {episode_id}", as_json)

    days = _days_old(episode.get("timestamp", ""))

    raw_tags = episode.get("tags") or []
    if isinstance(raw_tags, str):
        try:
            raw_tags = json.loads(raw_tags)
        except Exception:
            raw_tags = []

    output = {
        "id": episode.get("episode_id") or episode.get("id") or episode_id,
        "title": episode.get("title") or "",
        "content": episode.get("enriched_prompt") or episode.get("prompt") or "",
        "tags": raw_tags,
        "age_days": round(days, 2),
    }

    if as_json:
        print(json.dumps(output, indent=2))
    else:
        print(f"\n  Episode: {output['id']}")
        print(f"  Title  : {output['title']}")
        print(f"  Age    : {output['age_days']} days")
        print(f"  Tags   : {', '.join(output['tags']) if output['tags'] else 'none'}")
        print(f"\n  Content:\n  {output['content'][:500]}\n")

    return 0


def _cmd_conflicts(args) -> int:
    """Handle `gaia memory conflicts`: candidate pairs, never verdicts; a slug in two workspaces is listed apart as a duplicate.
    """
    as_json = getattr(args, "json", False)

    detect_conflicts = _import_conflict_detector()
    if detect_conflicts is None:
        return _err("conflict_detector module not available", as_json)

    limit = getattr(args, "limit", None)
    scan = {
        key: value
        for key, value in (
            ("owner", getattr(args, "owner", None)),
            ("exclude_classes", tuple(getattr(args, "exclude_class", None) or ())),
            ("threshold", getattr(args, "threshold", None)),
        )
        if value not in (None, ())
    }
    try:
        pairs = detect_conflicts(**scan)
    except Exception as exc:  # noqa: BLE001
        return _err(f"conflict scan failed: {exc}", as_json)

    duplicates = [p for p in pairs if p["a"]["name"] == p["b"]["name"]]
    candidates = [p for p in pairs if p["a"]["name"] != p["b"]["name"]]
    if limit is not None:
        duplicates, candidates = duplicates[:limit], candidates[:limit]

    if as_json:
        print(json.dumps({"candidates": candidates, "duplicates": duplicates}, indent=2))
        return 0
    if not pairs:
        print("No candidate contradictions.")
        return 0
    for title, section in (
        ("candidate pair(s). Each shares wording; read both bodies and decide "
         "whether they disagree and which one stands.", candidates),
        ("duplicate(s): one slug in two workspaces; keep one and supersede or "
         "delete the other.", duplicates),
    ):
        print(f"\n  {len(section)} {title}\n")
        for c in section:
            print(f"  [{c['score']:.2f}] {c['owner']}")
            for row in (c["a"], c["b"]):
                print(f"    {row['name']} ({row['workspace']}, {row['class']}, "
                      f"{row['updated_at']}): {row['description'] or ''}")
            print()
    return 0


# ---------------------------------------------------------------------------
# Workspace resolution (shared with curated-memory writer below)
# ---------------------------------------------------------------------------

def _resolve_workspace(explicit: str | None) -> str:
    """Return the workspace whose curated memory this call should read."""
    from gaia.project import cli_workspace
    return cli_workspace(explicit)


class AmbiguousSlugError(Exception):
    """A slug held by rows in several workspaces other than the caller's."""

    def __init__(self, name: str, workspaces: list[str]):
        super().__init__(
            f"memory '{name}' is a row in workspaces "
            f"{', '.join(workspaces)}; name one with --workspace"
        )
        self.workspaces = workspaces


def _workspace_holding(workspace: str, name: str, *, explicit: bool,
                       include_deleted: bool = False) -> str:
    """Workspace that stores the row ``name`` for a by-name verb.

    Tried in order: the caller's workspace, the ``_gaia_user`` and
    ``_gaia_host`` sentinels, then -- only when ``explicit`` is False, i.e.
    the caller gave no --workspace -- the one other workspace holding
    ``name``, whether a project, a group or that workspace owns the row. A
    workspace the caller named is never swapped for another one. Only live
    rows count unless ``include_deleted`` (a hard delete reaches a tombstone).
    Returns ``workspace`` when no row is found (the verb reports its own
    not-found) or when the store cannot be read.

    Raises AmbiguousSlugError when more than one other workspace holds
    ``name``: picking one would guess which row was meant.
    """
    try:
        from gaia.store.reader import memory_row_workspaces
        from gaia.store.writer import get_memory, HOST_WORKSPACE, USER_WORKSPACE
        for candidate in dict.fromkeys((workspace, USER_WORKSPACE, HOST_WORKSPACE)):
            if get_memory(candidate, name, include_deleted=include_deleted) is not None:
                return candidate
        if explicit:
            return workspace
        holders = memory_row_workspaces(name, include_deleted=include_deleted)
    except Exception:
        return workspace
    if len(holders) > 1:
        raise AmbiguousSlugError(name, holders)
    return holders[0] if holders else workspace


def _flag_workspace_holding(args, name: str, *, include_deleted: bool = False) -> str:
    """:func:`_workspace_holding` for the verb's own --workspace flag."""
    flag = getattr(args, "workspace", None)
    return _workspace_holding(
        _resolve_workspace(flag), name,
        explicit=bool(flag), include_deleted=include_deleted,
    )


# ---------------------------------------------------------------------------
# Subcommand handler: add (DB-only writer)
# ---------------------------------------------------------------------------


def _normalize_status_flag(raw: str | None) -> tuple[bool, str | None]:
    """Translate a CLI --status value into the writer's contract.

    Returns ``(touches_column, value_for_writer)``:
      * raw is None        -> (False, None)   -- writer ignores the column.
      * raw == "null"      -> (True, "")      -- writer clears to NULL.
      * any other string   -> (True, raw)     -- writer enum-checks it.
    """
    if raw is None:
        return False, None
    if raw == "null":
        return True, ""
    return True, raw


_DESCRIPTION_WARN_CHARS = 120
_BODY_WARN_CHARS = 800

_WRITE_POINTER = (
    "> Writing memory is judgment as well as form: `Skill('memory')` decides "
    "whether the row deserves to exist, whose it is and whether it replaces "
    "another."
)

_DIFFERENCE_QUESTION = (
    "is this preference his difference from what Gaia does for anyone? A rule "
    "any user would want is a missing standard or a defect, not his row: record "
    "it with --type=feedback --kind=defect --initiative=gaia_system. A bend of a default is "
    "kept once he has agreed to it; one that would move consent, security or "
    "the contract is not kept at all."
)


def _warning(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _emit_write_warnings(warnings: list[dict], as_json: bool) -> None:
    """Print each warning to stderr, then the pointer to the skill on stdout; JSON carries the warnings in its payload and no pointer."""
    if as_json:
        return
    for w in warnings:
        print(f"warning: {w['message']}", file=sys.stderr)
    print(_WRITE_POINTER)


def _stamp_suffix(row: dict) -> str:
    """``(measured 2026-10-08 via <method>)`` for a row carrying either half of the stamp, else ``""``."""
    parts = []
    if row.get("measured_at"):
        parts.append(f"measured {row['measured_at']}")
    if row.get("method"):
        parts.append(f"via {row['method']}")
    return f"({' '.join(parts)})" if parts else ""


def _authored_executables() -> tuple:
    """The names of the executables the user authored on PATH, as the Environment scan sees them; ``()`` when the scan is unreachable."""
    hooks_dir = _REPO_ROOT / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    try:
        from modules.session.session_manifest import _scan_user_executables

        return tuple(_scan_user_executables()[0])
    except Exception:
        return ()


def _add_warnings(
    *, mem_type: str, description: str | None, body: str, owned: bool,
    previous_body: str | None, measured_at: str | None = None,
    method: str | None = None, kind: str | None = None, authored: tuple = (),
    backing: str | None = None,
) -> list[dict]:
    """What a ``memory add`` call should hear about the row it is writing.

    ``owned`` is whether the call named a project or initiative;
    ``previous_body`` is the body already stored under the same name, or None;
    ``authored`` the user's own executables on PATH, which a user row of
    another kind may be describing without saying so.
    """
    from gaia.store.memory_claims import claims_measurement

    import re

    warnings = []
    if mem_type == "user" and kind != "tool" and authored:
        words = set(re.findall(r"[\w.-]+", description or ""))
        named = sorted(words.intersection(authored))
        if named:
            warnings.append(_warning(
                "tool_without_kind",
                f"the title names {', '.join(named)}, an executable the user authored; a program "
                f"built for him is a tool row: --kind=tool --binary={named[0]} "
                f"[--replaces=<cli>], rendered in Environment while it is on PATH (gaia map memory).",
            ))
    if claims_measurement(description) and not (measured_at and method):
        warnings.append(_warning(
            "measurement_unstamped",
            "the description claims a measurement but the row names "
            "no " + " or ".join(
                label for label, given in
                (("--measured-at", measured_at), ("--method", method))
                if not given
            ) + "; a measured fact says when and how it was measured.",
        ))
    if kind == "decision" and not (backing or "").strip():
        warnings.append(_warning(
            "decision_unbacked",
            "the decision names no --backing; a decision says what concluded it "
            "(a commit, an artifact, a fact row, a contract conclusion), and one "
            "still being worked on is not a decision yet.",
        ))
    if description and len(description) > _DESCRIPTION_WARN_CHARS:
        warnings.append(_warning(
            "description_long",
            f"the description has {len(description)} characters (threshold "
            f"{_DESCRIPTION_WARN_CHARS}); it is all that listings and the birth "
            f"block show, so it is one sentence.",
        ))
    if len(body) > _BODY_WARN_CHARS:
        warnings.append(_warning(
            "body_long",
            f"the body has {len(body)} characters (threshold {_BODY_WARN_CHARS}); "
            f"it is injected whole or not at all.",
        ))
    if mem_type != "user" and not owned:
        warnings.append(_warning(
            "workspace_owner",
            "--workspace alone makes the workspace the owner, and every group and "
            "project in it receives the row. A row true of one project takes "
            "--project=<name>, of one group --initiative=<key>, of Gaia itself "
            "--initiative=gaia_system.",
        ))
    if previous_body is not None and previous_body != body:
        warnings.append(_warning(
            "rewrite_in_place",
            "this rewrites the row in place. A change is a new row plus "
            "`gaia memory link <new> <old> --kind=supersedes`; add over an "
            "existing name is for correcting an error.",
        ))
    if mem_type == "user" and kind == "preference":
        warnings.append(_warning("preference_or_bug", _DIFFERENCE_QUESTION))
    return warnings


def _cmd_add(args) -> int:
    """Handle ``gaia memory add --name=... --type=... --body=...``.

    DB-only: writes a row to the ``memory`` table in ``~/.gaia/gaia.db``.
    Creates no file.
    """
    as_json = getattr(args, "json", False)

    name = getattr(args, "name", None)
    mem_type = getattr(args, "type", None)
    body = getattr(args, "body", None)
    body_file = getattr(args, "body_file", None)
    description = getattr(args, "description", None)
    # Raw explicit flags (argparse default=None means "flag not provided").
    # The scope gate below inspects the RAW flag, not the resolved workspace,
    # so a defaulted workspace never satisfies the "at least one" requirement.
    workspace_flag = getattr(args, "workspace", None)
    class_flag = getattr(args, "class_", None)
    status_flag = getattr(args, "status", None)
    project_flag = getattr(args, "project", None)
    project_ref_flag = getattr(args, "project_ref", None)
    measured_at = getattr(args, "measured_at", None)
    method = getattr(args, "method", None)
    backing = getattr(args, "backing", None)
    kind_flag = getattr(args, "kind", None)
    until_flag = getattr(args, "until", None)
    binary_flag = getattr(args, "binary", None)
    replaces_flag = getattr(args, "replaces", None)
    surface_flag = getattr(args, "surface", None)
    supersedes_flag = getattr(args, "supersedes", None)
    workspace = _resolve_workspace(workspace_flag)

    from gaia.store.memory_placement import (
        MEMORY_KINDS, kinds_text, preference_description_refusal,
    )

    if kind_flag is None:
        return _err_structured(
            "--kind is required: say what the row claims, one of\n" + kinds_text() + "\n"
            "The owner the scope flags place the row on decides which kinds it may hold; "
            "`gaia map memory` explains the matrix, the delivery and the supersession.",
            as_json, code="kind_required",
        )
    if kind_flag not in MEMORY_KINDS:
        return _err_structured(
            f"--kind {kind_flag!r} is not a kind; the list is closed: {', '.join(MEMORY_KINDS)}. "
            f"A rule is a preference, a dead end a lesson, work owed a pending, a program built "
            f"for the user a tool; `gaia map memory` explains each.",
            as_json, code="kind_unknown",
        )
    if kind_flag == "preference":
        refusal = preference_description_refusal(description)
        if refusal:
            return _err_structured(refusal, as_json, code="preference_shape")

    if measured_at is not None:
        try:
            datetime.fromisoformat(measured_at)
        except ValueError:
            return _err(
                f"--measured-at {measured_at!r} is not an ISO date; "
                f"use 2026-10-08 or 2026-10-08T14:30:00Z",
                as_json,
            )
    if not name:
        return _err("--name is required", as_json)
    if not mem_type:
        return _err("--type is required", as_json)
    if body_file is not None:
        try:
            body = _read_body_file(body_file)
        except FileNotFoundError:
            return _err(f"--body-file: file not found: {body_file}", as_json)
        except OSError as exc:
            return _err(f"--body-file: cannot read '{body_file}': {exc}", as_json)
    if not body:
        return _err("--body or --body-file is required", as_json)

    if _is_rich_body(body) and not description:
        return _err(
            "body contains markdown structure (code blocks/headers/multi-paragraph).\n"
            "--description is required for rich bodies -- it's what gets injected at SessionStart.\n"
            "Bodies without description fall back to body[:60] which destroys code-block semantics.",
            as_json,
        )

    # ------------------------------------------------------------------
    # Deterministic anchoring contract (no guessing, no silent fallback).
    # ------------------------------------------------------------------
    # At least ONE explicit scope flag must be given: --project (preferred),
    # --project-ref, or --workspace. Writing with none of them provided would
    # silently leave project_ref NULL purely for lack of input -- exactly the
    # "silent NULL by absence" this contract forbids.
    # type=user is the exception: it has no workspace (USER_WORKSPACE), so
    # there is no scope to be missing.
    if (mem_type != "user" and project_flag is None
            and project_ref_flag is None and workspace_flag is None):
        return _err_structured(
            "no scope provided: pass at least one of --project (preferred) or "
            "--workspace. Refusing to write with project/workspace both empty "
            "(that would leave project_ref NULL by absence of input, not by "
            "intent). Every row has one of three owners: the user "
            "(--type=user, no scope), a project (--project=<name> or "
            "--initiative=<key>, with --workspace=<ws>), or Gaia itself "
            "(--initiative=gaia_system --workspace=<ws>).",
            as_json,
            code="missing_scope",
        )

    try:
        from gaia.store.writer import (
            upsert_memory, resolve_project_ref,
            project_workspaces, VALID_MEMORY_TYPES,
            normalize_initiative, initiative_from_project_ref,
            HOST_SCOPED_INITIATIVES, HOST_WORKSPACE, MemoryHostScopeError,
            MemoryUserScopeError, MemoryNameExistsError, USER_WORKSPACE,
        )
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    if mem_type not in VALID_MEMORY_TYPES:
        return _err(
            f"invalid type '{mem_type}'; must be one of {list(VALID_MEMORY_TYPES)}",
            as_json,
        )
    project_ref = None
    if project_flag is not None:
        try:
            project_ref = resolve_project_ref(workspace, project_flag)
        except ValueError as exc:
            msg = str(exc)
            if "project_identity" in msg:
                # Project exists in this workspace but has no identity yet.
                return _err_structured(
                    msg, as_json, code="project_no_identity",
                    project=project_flag, workspace=workspace,
                )
            # Not found in `workspace`. If --workspace was explicit and the
            # project exists under a DIFFERENT workspace, this is a mismatch;
            # otherwise the project simply does not exist anywhere.
            if workspace_flag is not None:
                other_ws = [w for w in project_workspaces(project_flag)
                            if w != workspace]
                if other_ws:
                    return _err_structured(
                        f"project {project_flag!r} does not belong to "
                        f"workspace {workspace!r}; --project and --workspace "
                        f"do not correspond. The project exists under "
                        f"{other_ws!r}.",
                        as_json, code="project_workspace_mismatch",
                        project=project_flag, workspace=workspace,
                        found_in=other_ws,
                    )
            return _err_structured(
                msg, as_json, code="project_unresolved",
                project=project_flag, workspace=workspace,
            )
    elif project_ref_flag is not None:
        project_ref = project_ref_flag
    # else: --workspace-only degraded lane -> project_ref stays None (exit 0).

    initiative_flag = getattr(args, "initiative", None)
    if initiative_flag is not None:
        initiative = normalize_initiative(initiative_flag)
    elif project_ref is not None:
        initiative = initiative_from_project_ref(project_ref)
    else:
        initiative = None

    from gaia.store.writer import get_memory, resolve_memory_workspace
    try:
        target_workspace = resolve_memory_workspace(
            workspace, mem_type, initiative, project_ref,
        )
    except (MemoryHostScopeError, MemoryUserScopeError) as exc:
        return _err_structured(str(exc), as_json, code=exc.code)
    supersedes_workspace = (
        _workspace_holding(target_workspace, supersedes_flag, explicit=False)
        if supersedes_flag else None
    )
    try:
        stored = get_memory(target_workspace, name)
    except Exception as exc:  # noqa: BLE001 -- any failure refuses the write
        return _err_structured(
            f"could not read memory '{name}' before writing it ({exc}); "
            f"nothing was written",
            as_json, code="name_check_failed",
        )
    warnings = _add_warnings(
        mem_type=mem_type, description=description, body=body,
        owned=project_ref is not None or initiative is not None,
        previous_body=stored["body"] if stored else None,
        measured_at=measured_at, method=method, kind=kind_flag,
        authored=_authored_executables(), backing=backing,
    )

    _, status_for_writer = _normalize_status_flag(status_flag)
    try:
        res = upsert_memory(
            workspace,
            name,
            type=mem_type,
            body=body,
            description=description,
            project_ref=project_ref,
            initiative=initiative,
            class_=class_flag,
            status=status_for_writer,
            replace=getattr(args, "replace", False),
            measured_at=measured_at,
            method=method,
            kind=kind_flag,
            until=until_flag,
            binary=binary_flag,
            replaces=replaces_flag,
            surface=surface_flag,
            supersedes=supersedes_flag,
            supersedes_workspace=supersedes_workspace,
            backing=backing,
        )
    except (MemoryHostScopeError, MemoryUserScopeError, MemoryNameExistsError) as exc:
        return _err_structured(str(exc), as_json, code=exc.code)
    except ValueError as exc:
        return _err(str(exc), as_json)
    except PermissionError as exc:
        return _err(str(exc), as_json)
    except Exception as exc:  # noqa: BLE001
        return _err(f"failed to upsert memory: {exc}", as_json)

    # The writer can override the requested workspace (host and user scopes),
    # so the output reports the workspace it stored rather than re-deriving it.
    host_scoped_notice = (
        initiative in HOST_SCOPED_INITIATIVES and mem_type != "user"
    )
    user_scoped_notice = mem_type == "user"
    workspace = res.get("workspace", workspace)
    if res["class"] == "log":
        warnings.append(_warning(
            "log_indexed_nowhere",
            "the row is class log and is indexed nowhere: no project card, kernel or "
            "session start lists it, and only `gaia memory search` or `gaia memory show "
            f"{name}` reaches it. A row meant to be found is `gaia memory reclassify {name} "
            "--class=anchor`, or --class=thread --status=open for work owed.",
        ))

    snippet = body.strip().replace("\n", " ")
    if len(snippet) > 80:
        snippet = snippet[:77] + "..."

    if as_json:
        out = {
            "status": res.get("status"),
            "action": res.get("action"),
            "name": name,
            "type": mem_type,
            "kind": res.get("kind"),
            "owner_level": res.get("owner_level"),
            "description": description,
            "workspace": workspace,
            "body_preview": snippet,
            "updated_at": res.get("updated_at"),
            "class": res["class"],
            "memory_status": res["memory_status"],
        }
        if project_ref is not None:
            out["project_ref"] = project_ref
        if initiative is not None:
            out["initiative"] = initiative
        if res.get("surface"):
            out["surface"] = res["surface"]
        if supersedes_flag:
            out["supersedes"] = supersedes_flag
        if host_scoped_notice:
            out["host_scoped"] = True
        if user_scoped_notice:
            out["user_scoped"] = True
        if warnings:
            out["warnings"] = warnings
        print(json.dumps(out, indent=2))
    else:
        verb = "Updated" if res.get("action") == "updated" else "Created"
        print(f"{verb} memory '{name}' (type={mem_type}, workspace={workspace})")
        if description:
            print(f"  description: {description}")
        if project_ref is not None:
            print(f"  project_ref: {project_ref}")
        if initiative is not None:
            print(f"  initiative: {initiative}")
        print(f"  body: {snippet}")
        if supersedes_flag:
            print(f"  supersedes: {supersedes_flag}")
        if host_scoped_notice:
            print(
                f"  initiative host-scoped: written to {HOST_WORKSPACE}, "
                f"--workspace ignored"
            )
        if user_scoped_notice:
            print(
                f"  type user has no workspace: written to {USER_WORKSPACE}, "
                f"--workspace ignored"
            )
        print(f"  class={res['class']}, status={res['memory_status']}")
    _emit_write_warnings(warnings, as_json)
    return 0


# ---------------------------------------------------------------------------
# Subcommand handler: checkpoint (transactional session-close)
# ---------------------------------------------------------------------------
#
# `checkpoint` parses the payload, applies the scope contract and hands off to
# `writer.close_session_memory`, which writes the record anchor, the
# carry-forward threads and their derived_from links in one transaction.
# `gaia memory` is a read-only group in COMMAND_SUBCOMMAND_TIER_EXCEPTIONS, so the classifier reads checkpoint as free.
# ---------------------------------------------------------------------------


def _resolve_scope_contract(
    *,
    workspace: str,
    workspace_flag: str | None,
    project_flag: str | None,
    project_ref_flag: str | None,
    as_json: bool,
) -> tuple[str | None, int | None]:
    """Deterministic project/workspace anchoring contract (no guessing).

    Same contract and structured error codes as ``_cmd_add`` -- at least one
    explicit scope flag is required, ``--project`` resolves a name to its
    stable ``project_identity``, ``--workspace``-only is the degraded lane --
    except that a type=user record is not exempt from the scope requirement.

    Returns ``(project_ref, err)``:
      * ``err`` is ``None`` on success -- ``project_ref`` is the resolved
        identity, or ``None`` for the ``--workspace``-only degraded lane.
      * ``err`` is an already-emitted integer exit code (1) on failure, with
        the structured code (``missing_scope`` / ``project_unresolved`` /
        ``project_workspace_mismatch`` / ``project_no_identity``) already
        printed via ``_err_structured``.
    """
    if project_flag is None and project_ref_flag is None and workspace_flag is None:
        return None, _err_structured(
            "no scope provided: pass at least one of --project (preferred) or "
            "--workspace. Refusing to write with project/workspace both empty "
            "(that would leave project_ref NULL by absence of input, not by "
            "intent).",
            as_json,
            code="missing_scope",
        )

    from gaia.store.writer import resolve_project_ref, project_workspaces

    if project_flag is not None:
        try:
            return resolve_project_ref(workspace, project_flag), None
        except ValueError as exc:
            msg = str(exc)
            if "project_identity" in msg:
                return None, _err_structured(
                    msg, as_json, code="project_no_identity",
                    project=project_flag, workspace=workspace,
                )
            if workspace_flag is not None:
                other_ws = [w for w in project_workspaces(project_flag)
                            if w != workspace]
                if other_ws:
                    return None, _err_structured(
                        f"project {project_flag!r} does not belong to "
                        f"workspace {workspace!r}; --project and --workspace "
                        f"do not correspond. The project exists under "
                        f"{other_ws!r}.",
                        as_json, code="project_workspace_mismatch",
                        project=project_flag, workspace=workspace,
                        found_in=other_ws,
                    )
            return None, _err_structured(
                msg, as_json, code="project_unresolved",
                project=project_flag, workspace=workspace,
            )
    if project_ref_flag is not None:
        return project_ref_flag, None
    return None, None  # --workspace-only degraded lane


def _cmd_checkpoint(args) -> int:
    """Handle ``gaia memory checkpoint --file <payload.json|->``.

    Persists a session-close reflection (one record anchor + N carry-forward
    threads + N derived_from links) atomically via
    ``writer.close_session_memory``.
    """
    as_json = getattr(args, "json", False)

    file_arg = getattr(args, "file", None)
    if not file_arg:
        return _err("--file is required (path to a JSON payload, or '-' for stdin)", as_json)
    try:
        raw = _read_body_file(file_arg)
    except FileNotFoundError:
        return _err(f"--file: file not found: {file_arg}", as_json)
    except OSError as exc:
        return _err(f"--file: cannot read '{file_arg}': {exc}", as_json)

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _err_structured(
            f"payload is not valid JSON: {exc}", as_json, code="bad_shape",
        )

    workspace_flag = getattr(args, "workspace", None)
    project_flag = getattr(args, "project", None)
    project_ref_flag = getattr(args, "project_ref", None)
    initiative_flag = getattr(args, "initiative", None)
    workspace = _resolve_workspace(workspace_flag)

    project_ref, scope_err = _resolve_scope_contract(
        workspace=workspace,
        workspace_flag=workspace_flag,
        project_flag=project_flag,
        project_ref_flag=project_ref_flag,
        as_json=as_json,
    )
    if scope_err is not None:
        return scope_err

    # Rich-body gate (same discipline as `add`): a record or pending whose body
    # carries markdown structure must ship a description, or SessionStart falls
    # back to body[:60] and destroys the structure. Checked here (CLI layer),
    # exactly where `_cmd_add` checks it -- before the writer is called, so a
    # rejection writes nothing.
    if isinstance(payload, dict):
        _resumen = payload.get("resumen")
        if isinstance(_resumen, dict):
            _rb = _resumen.get("body")
            if isinstance(_rb, str) and _is_rich_body(_rb) and not _resumen.get("description"):
                return _err(
                    "resumen body contains markdown structure "
                    "(code blocks/headers/multi-paragraph); a 'description' is "
                    "required for rich bodies.",
                    as_json,
                )
        _pend = payload.get("pendientes")
        if isinstance(_pend, list):
            for i, _p in enumerate(_pend):
                if not isinstance(_p, dict):
                    continue
                _pb = _p.get("body")
                if isinstance(_pb, str) and _is_rich_body(_pb) and not _p.get("description"):
                    return _err(
                        f"pendientes[{i}] body contains markdown structure; a "
                        f"'description' is required for rich bodies.",
                        as_json,
                    )

    try:
        from gaia.store.writer import (
            close_session_memory, MemorySessionPayloadError,
            HOST_SCOPED_INITIATIVES, HOST_WORKSPACE, MemoryHostScopeError,
            MemoryNameExistsError, MemoryUserScopeError, normalize_initiative,
        )
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    try:
        res = close_session_memory(
            workspace, payload, project_ref=project_ref,
            initiative=initiative_flag,
        )
    except (MemoryHostScopeError, MemoryNameExistsError, MemoryUserScopeError) as exc:
        return _err_structured(str(exc), as_json, code=exc.code)
    except MemorySessionPayloadError as exc:
        return _err_structured(str(exc), as_json, code=exc.code)
    except PermissionError as exc:
        # writer._assert_dispatch_can_write_memory: non-curator dispatch.
        return _err(str(exc), as_json)
    except ValueError as exc:
        # Per-row semantic failure -- the checkpoint rolled back, no rows written.
        return _err(str(exc), as_json)
    except Exception as exc:  # noqa: BLE001
        return _err(f"failed to write checkpoint: {exc}", as_json)

    warnings = res.get("warnings") or []
    # Host-scope forces the whole checkpoint into HOST_WORKSPACE regardless
    # of the requested --workspace/env/cwd; `res["workspace"]` is the
    # writer's authoritative answer.
    user_scoped_notice = payload["resumen"]["type"] == "user"
    host_scoped_notice = (
        normalize_initiative(initiative_flag) in HOST_SCOPED_INITIATIVES
        and not user_scoped_notice
    )
    workspace = res.get("workspace", workspace)

    if as_json:
        out = {
            "status": res.get("status"),
            "workspace": workspace,
            "anchor": res.get("anchor"),
            "threads": res.get("threads"),
            "links": res.get("links"),
            "warnings": warnings,
            "updated_at": res.get("updated_at"),
        }
        if project_ref is not None:
            out["project_ref"] = project_ref
        if host_scoped_notice:
            out["host_scoped"] = True
        if user_scoped_notice:
            out["user_scoped"] = True
        print(json.dumps(out, indent=2))
    else:
        anchor = res.get("anchor") or {}
        threads = res.get("threads") or []
        print(
            f"Checkpoint saved to workspace={workspace}: "
            f"anchor '{anchor.get('name')}' ({anchor.get('action')}), "
            f"{len(threads)} carry-forward thread(s)"
        )
        if project_ref is not None:
            print(f"  project_ref: {project_ref}")
        if host_scoped_notice:
            print(
                f"  initiative host-scoped: written to {HOST_WORKSPACE}, "
                f"--workspace ignored"
            )
        for t in threads:
            print(f"  thread: {t.get('name')} ({t.get('action')})")
        for w in warnings:
            print(f"  WARNING: {w}", file=sys.stderr)

    return 0


# ---------------------------------------------------------------------------
# Subcommand handlers: curated memory list / show / delete
# ---------------------------------------------------------------------------

def _print_telemetry_caveats() -> None:
    """Print the memory-telemetry caveats beside the numbers they qualify.

    Goes to stderr so no stdout contract changes shape: the warning survives
    ``--json``, a redirect, and a pipe into jq, none of which it could if it
    were a payload key. The whole family is printed even where a surface shows
    a subset, since naming only the displayed columns implies the unnamed ones
    are clean.
    """
    try:
        from gaia.store.writer import MEMORY_TELEMETRY_CAVEATS
    except ImportError:
        return
    print(
        "# memory telemetry caveats -- these columns are NOT equally "
        "trustworthy:",
        file=sys.stderr,
    )
    for column, caveat in MEMORY_TELEMETRY_CAVEATS.items():
        print(f"#   {column}: {caveat}", file=sys.stderr)


def _cmd_list(args) -> int:
    """List curated memory rows."""
    as_json = getattr(args, "json", False)
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    type_filter = getattr(args, "type", None)
    kind_filter = getattr(args, "kind", None)
    class_filter = getattr(args, "cls", None)
    status_filter = getattr(args, "status", None)
    order_by = getattr(args, "sort", None) or "name"
    direction = getattr(args, "order", None)
    fmt = getattr(args, "format", None) or "table"
    limit = getattr(args, "limit", None)
    if as_json:
        fmt = "json"

    try:
        from gaia.store.writer import list_memory
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    with_user = getattr(args, "include_user", False) or type_filter == "user"
    try:
        rows = list_memory(
            workspace, type=type_filter, kind=kind_filter,
            class_=class_filter, status=status_filter, order_by=order_by,
            direction=direction, with_user_scope=with_user,
            include_superseded=getattr(args, "include_superseded", False),
        )
    except ValueError as exc:
        return _err(str(exc), as_json)
    if limit is not None and limit > 0:
        rows = rows[:limit]

    if fmt == "count":
        print(len(rows))
        return 0

    # Below this line every format carries the counter columns, so every one of
    # them owes the caveats; the count format above carries no number to qualify.
    _print_telemetry_caveats()
    if fmt == "json":
        print(json.dumps(rows, indent=2, default=str))
        return 0

    if not rows:
        print("(no curated memory)")
        _print_memory_pointer(as_json)
        return 0
    # Only a thread has a lifecycle status; an anchor or log row shows its class there.
    statuses = [r.get("status") or r.get("class") or "" for r in rows]
    successors = [r.get("superseded_by") or "" for r in rows]
    name_w = max(4, max(len(r["name"]) for r in rows))
    type_w = max(4, max(len(r["type"] or "") for r in rows))
    class_w = max(5, max(len(r.get("class") or "") for r in rows))
    status_w = max(6, max(len(s) for s in statuses))
    successor_w = max(13, max(len(s) for s in successors))
    desc_w = max(
        11,
        max(min(len(r.get("description") or ""), 60) for r in rows),
    )
    header = (
        f"{'NAME':<{name_w}}  {'TYPE':<{type_w}}  {'CLASS':<{class_w}}  "
        f"{'STATUS':<{status_w}}  {'INJ':>3}  {'DELIB':>5}  "
        f"{'SUPERSEDED_BY':<{successor_w}}  {'DESCRIPTION':<{desc_w}}"
    )
    print(header)
    print("-" * len(header))
    for r, status, successor in zip(rows, statuses, successors):
        desc = (r.get("description") or "")[:desc_w]
        print(
            f"{r['name']:<{name_w}}  {(r['type'] or ''):<{type_w}}  "
            f"{(r.get('class') or ''):<{class_w}}  "
            f"{status:<{status_w}}  "
            f"{r.get('injection_count', 0):>3}  "
            f"{r.get('deliberate_count', 0):>5}  "
            f"{successor:<{successor_w}}  {desc:<{desc_w}}"
        )
    _print_memory_pointer(as_json)
    return 0


# tests/cli/test_gaia_memory.py dispatches ``memory_mod._cmd_show`` as the
# episode lookup; ``show`` itself is registered to ``_cmd_curated_show``.
_cmd_show = _cmd_episode_show


# ---------------------------------------------------------------------------
# Subcommand handler: get-relevant (curated memory for SessionStart injection)
# ---------------------------------------------------------------------------

# Quotas of the `--types=...` flow (3 atoms + 3 decisions + 2 negatives, 800
# chars). Without `--types` the selection goes by class/status instead.
_RELEVANT_DEFAULT_LIMIT = 8
_RELEVANT_DEFAULT_MAX_CHARS = 800
_RELEVANT_DEFAULT_TYPES = ("atom", "decision", "negative")
_RELEVANT_PER_TYPE_QUOTA = {
    "atom": 3,
    "decision": 3,
    "negative": 2,
}

# Class/status selection: open threads are capped here, carry_forward threads
# by _RELEVANT_CARRY_FORWARD_CAP and user anchors by their row limit below;
# class=log never injects.
_RELEVANT_PER_CLASS_QUOTA = {
    "thread_open": 4,
}

# The anchor section is INSTRUCTION, not an index: a recency quota would drop
# the rows governing how the user is read and addressed. So this
# section selects type='user' AND class='anchor' (never a project's anchors),
# whole bodies rather than a capped description, and a row bound high enough
# that it never adjudicates between two instructions. A body past the ceiling is
# dropped rather than sliced -- half an instruction reads as a whole one.
_RELEVANT_USER_ANCHOR_ROW_LIMIT = 20
_RELEVANT_USER_ANCHOR_BODY_CEILING = 20_000

# Recency cap for the carry_forward section; rows beyond it are counted in
# the overflow footer.
_RELEVANT_CARRY_FORWARD_CAP = 8

# A rendered description is cut to this many chars plus an ellipsis; the full
# body stays one `gaia memory show <slug>` away.
_RELEVANT_ITEM_DESC_MAX = 150


# Appended whenever an item was left out of the block, by the carry_forward cap
# or by char-budget trimming. Its worst-case width is reserved from the budget
# before trimming, so the footer is never the line trimmed away.
def _overflow_footer(n: int) -> str:
    return (
        f"\n... ({n} more item(s) not shown, use "
        f"`gaia memory search` to query)"
    )


# Reserve the worst-case footer width (allow up to a 4-digit count).
_OVERFLOW_FOOTER_RESERVE = len(_overflow_footer(9999)) + 1


def _project_tag(project_ref) -> str:
    """Derive a short project tag from a project_ref for per-bullet display.

    project_ref is stored as a filesystem path to the project's git dir
    (e.g. ``/home/user/code/gaia/.git``) or an opaque identity
    (e.g. ``id/p1``). Reduce it to the trailing component: ``gaia``, ``p1``.
    Returns "" when there is nothing to tag.
    """
    from gaia.store.writer import project_ref_name

    return project_ref_name(project_ref)

# Footer that sends the reader to Skill('memory') before the first verb and
# lists the real read verbs so none is invented. Its length is reserved from
# the char budget before trimming, so trimming never drops it.
_MEMORY_POINTER = (
    "> Memory is this turn's subject — reading it to decide something, "
    "curating it, or triaging what a session injected: load `Skill('memory')` "
    "BEFORE the first verb. It carries the reading technique, not just the "
    "verb list, and the expensive error is reading a slice and taking it for "
    "the corpus. Verbs, never invented: `show <slug>`, `search <term>`, "
    "`list --type <t>`, `get-relevant`, `story <slug>`, `conflicts`, "
    "`stats`, `episode-show`."
)
# +2 for the "\n\n" join.
_MEMORY_POINTER_RESERVE = len(_MEMORY_POINTER) + 2


def _print_memory_pointer(as_json: bool) -> None:
    """Emit the pointer under a human-readable listing.

    `list` and `search` are how a turn reaches memory when it does not already
    know a slug, so the guidance is most likely the caller's only one there.
    Suppressed for JSON and for the bare-count format, whose readers are
    programs.
    """
    if as_json:
        return
    print()
    print(_MEMORY_POINTER)

# Empty sections drop their header; if all three are empty the block is empty.
_SECTION_HEADERS = {
    "carry_forward": "## Memory — For this session",
    "anchor":        "## The user",
    "thread_open":   "## Memory — Open threads",
}

_DIGEST_HEADER = "## Memory — Live pending across every project"
# Initiatives past the top K roll up into one "+N more projects" line.
_DIGEST_TOP_K = 10
# Description cap inside the digest, tighter than the section renderer's 150:
# one short line per initiative keeps ~10 initiatives visible.
_DIGEST_DESC_MAX = 60
# Digest budget when --max-chars is omitted: ~10 initiative lines of ~90-110
# chars plus header and pointer.
_DIGEST_DEFAULT_MAX_CHARS = 1500
# Project mode ("--initiative=X") is deliberately UNBOUNDED -- no top-N cap, no
# char budget, no per-item description cap -- unlike the digest and section
# renderers. Those render an unrequested SessionStart block competing for
# the orchestrator's attention, so they must stay small. Project mode is a
# RETRIEVAL surface: the caller named one initiative and asked for its corpus.
# A promoted defect carries its detail as `## `-headed fields in the body, so a
# capped, truncated or body-less projection destroys the structure the corpus
# exists to preserve.
# Bucket label for rows whose initiative IS NULL. Never re-derived from a slug
# -- a NULL initiative is its own explicit bucket, not a guess.
_OTHERS_BUCKET = "otros"


def _bump_memory_telemetry(workspace: str, names, kind: str) -> None:
    """Best-effort access bump for every row in ``names``, shared by every
    renderer below -- one call site so the isolation contract is enforced
    once, not re-typed per renderer. Reuses
    ``gaia.store.writer.record_memory_access`` (never a second
    implementation) and swallows every failure mode, including one raised
    by ``record_memory_access`` itself: a caller here has already computed
    the block it is about to return, and measuring it must never cost it.
    """
    try:
        from gaia.store.writer import record_memory_access
    except ImportError:
        return
    for name in names:
        try:
            record_memory_access(workspace, name, kind)
        except Exception:
            pass


def _bump_injection_telemetry(workspace: str, names) -> None:
    """Count one automatic-block render for each row named."""
    _bump_memory_telemetry(workspace, names, "injection")


def _cmd_get_relevant(args) -> int:
    """Emit a compact Workspace Memory block for SessionStart injection.

    The cwd does not filter or prioritise anything; which renderer runs is
    decided purely by the flags:

      * ``--types=...``  -> per-type flow (``_cmd_get_relevant_by_type``).
      * ``--initiative=X``, ``--project=X`` or ``--group=X`` -> PROJECT MODE:
        the WHOLE live-pending corpus of the ONE requested project (for
        ``--group``, the group key plus its active members' keys), from every
        workspace, uncapped and body-bearing; ``--sections`` picks among its
        live anchors and its pending threads.
      * ``--sections=...`` -> SECTION renderer: the class/status sections
        (carry_forward / anchor / thread_open). This is the subagent-dispatch
        path (``--sections=anchor`` gives a dispatched subagent the durable
        "The user" anchors).
      * (no flag) -> TRANSVERSAL DIGEST: a cross-project worklist grouped by
        the canonical ``memory.initiative`` key. This is the orchestrator's
        SessionStart view -- "what is open, everywhere", independent of the
        launch directory.

    The section and digest renderers answer a database error with an empty
    payload instead of raising.
    """
    as_json = getattr(args, "json", False)
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    types_arg = getattr(args, "types", None)

    if types_arg:
        max_chars = int(
            getattr(args, "max_chars", None) or _RELEVANT_DEFAULT_MAX_CHARS
        )
        return _cmd_get_relevant_by_type(args, workspace, max_chars)

    initiative_arg = getattr(args, "initiative", None)
    project_arg = getattr(args, "project", None)
    group_arg = getattr(args, "group", None)
    sections_arg = getattr(args, "sections", None)

    if initiative_arg or project_arg or group_arg:
        return _render_project_mode(
            args, workspace, initiative_arg, as_json, project_arg=project_arg,
            group_arg=group_arg,
        )
    if sections_arg:
        return _render_sections(args, workspace, as_json)
    return _render_digest(args, workspace, as_json)


def _render_sections(args, workspace: str, as_json: bool) -> int:
    """Class/status section renderer (carry_forward / anchor / thread_open).

    Reached only via an explicit ``--sections`` filter (the subagent-dispatch
    path). Rows are workspace-scoped; the launch directory neither filters
    nor prioritises them.

    Selection model:
      * carry_forward: class=thread, status=carry_forward, recency sub-cap.
      * anchor: type=user, class=anchor, whole bodies, up to
        ``_RELEVANT_USER_ANCHOR_ROW_LIMIT`` rows, never trimmed.
      * thread_open: class=thread, status=open, STALEST first, quota 4.
      * class=log NEVER injects; supersedes-destination rows are excluded.
    """
    max_chars = int(getattr(args, "max_chars", None) or _RELEVANT_DEFAULT_MAX_CHARS)
    sections_arg = getattr(args, "sections", None)
    no_pointer = bool(getattr(args, "no_pointer", False))
    _all_sections = ("carry_forward", "anchor", "thread_open")
    if sections_arg:
        _requested = {
            s.strip() for s in str(sections_arg).split(",") if s.strip()
        }
        active_sections = tuple(s for s in _all_sections if s in _requested)
        if not active_sections:
            active_sections = _all_sections
    else:
        active_sections = _all_sections

    # Reserve room for the recoverable-pointer footer (appended after trimming)
    # so the final block + pointer respects the caller's char budget. Floor at
    # a small positive value so a pathologically tiny budget still renders.
    # Skipped when --no-pointer suppresses the footer (see its append below).
    if not no_pointer:
        max_chars = max(80, max_chars - _MEMORY_POINTER_RESERVE)

    try:
        from gaia.store.writer import _connect, get_memory  # noqa: F401
    except ImportError:
        if as_json:
            print(json.dumps({"workspace": workspace, "items": [], "block": ""}))
        return 0

    # Raw SQL, one query per section, so each carries its own ordering and limit.
    rows_by_section: dict[str, list[dict]] = {
        "carry_forward": [],
        "anchor": [],
        "thread_open": [],
    }
    try:
        from gaia.store.reader import not_superseded

        con = _connect()
        try:
            # A row A with an incoming `supersedes` from B means "B replaces
            # A" -- A drops out of the injection.
            # The caller's workspace plus the user sentinel: type=user rows
            # have no workspace, so they are read from every vantage.
            section_workspaces = _section_workspaces(workspace)
            ws_ph = ", ".join("?" for _ in section_workspaces)
            base_select = (
                "SELECT workspace, name, type, description, body, updated_at, "
                "       class, status, project_ref "
                "FROM memory "
                f"WHERE workspace IN ({ws_ph}) "
                # A soft-deleted (tombstoned) row must not be
                # injected into the SessionStart memory block.
                "  AND deleted_at IS NULL "
                f"  AND {not_superseded()} "
            )
            base_params: list = list(section_workspaces)

            # The launch directory neither filters nor prioritises rows. order_prefix
            # is kept as an empty string so the ORDER BY clauses below stay
            # unchanged in shape.
            order_prefix = ""

            def _section_params() -> list:
                return list(base_params)

            # Section 1: carry_forward -- fetch all by recency, cap applied
            # in Python below so the dropped count feeds the overflow footer.
            if "carry_forward" in active_sections:
                cur = con.execute(
                    base_select
                    + "  AND class = 'thread' AND status = 'carry_forward' "
                    + "ORDER BY " + order_prefix + "COALESCE(updated_at, '') DESC",
                    _section_params(),
                )
                rows_by_section["carry_forward"] = [dict(r) for r in cur.fetchall()]

            # Section 2: anchor -- the user's durable instructions, whole.
            if "anchor" in active_sections:
                cur = con.execute(
                    base_select
                    + "  AND type = 'user' AND class = 'anchor' "
                    + "ORDER BY " + order_prefix
                    + "COALESCE(updated_at, '') DESC "
                    + f"LIMIT {_RELEVANT_USER_ANCHOR_ROW_LIMIT}",
                    _section_params(),
                )
                rows_by_section["anchor"] = [dict(r) for r in cur.fetchall()]

            # Section 3: thread/open (excluding carry_forward).
            if "thread_open" in active_sections:
                thread_quota = _RELEVANT_PER_CLASS_QUOTA["thread_open"]
                cur = con.execute(
                    base_select
                    + "  AND class = 'thread' AND status = 'open' "
                    # Staleness first: oldest open thread ascends to the top --
                    # the one gone quiet longest is the one needing attention.
                    # NULL updated_at sorts last (treated as most recent) so a
                    # freshly-created row without a timestamp is not mistaken
                    # for the stalest.
                    + "ORDER BY " + order_prefix
                    + "CASE WHEN updated_at IS NULL THEN 1 ELSE 0 END, "
                    + "updated_at ASC "
                    + f"LIMIT {thread_quota}",
                    _section_params(),
                )
                rows_by_section["thread_open"] = [dict(r) for r in cur.fetchall()]
        finally:
            con.close()
    except Exception:
        # Any DB error -> empty block, fail-safe SessionStart contract.
        if as_json:
            print(json.dumps({"workspace": workspace, "items": [], "block": ""}))
        return 0

    # Rows arrive newest first; the count dropped here feeds the overflow footer.
    cf_dropped = 0
    _cf_rows = rows_by_section.get("carry_forward", [])
    if len(_cf_rows) > _RELEVANT_CARRY_FORWARD_CAP:
        cf_dropped = len(_cf_rows) - _RELEVANT_CARRY_FORWARD_CAP
        rows_by_section["carry_forward"] = _cf_rows[:_RELEVANT_CARRY_FORWARD_CAP]

    items_flat: list[dict] = []

    # One entry per rendered "- " line, in render order, popped in step with
    # _trim_one so injection telemetry counts only the rows a reader saw;
    # items_flat still lists every selected row.
    telemetry_names_by_section: dict[str, list[str]] = {
        "carry_forward": [], "anchor": [], "thread_open": [],
    }

    def _truncate_desc(text: str) -> str:
        """Cap a rendered description to _RELEVANT_ITEM_DESC_MAX + ellipsis.

        Prefers cutting at the last word boundary inside the cap so a
        description never ends mid-word; falls back to the hard cut when no
        boundary sits close enough (a single unbroken run, e.g. one long
        token) that trimming to it would sacrifice most of the cap.
        """
        text = text.replace("\n", " ").strip()
        if len(text) > _RELEVANT_ITEM_DESC_MAX:
            cut = text[:_RELEVANT_ITEM_DESC_MAX]
            boundary = cut.rfind(" ")
            if boundary >= _RELEVANT_ITEM_DESC_MAX * 0.6:
                cut = cut[:boundary]
            return cut.rstrip() + "…"
        return text

    def _build_anchor_section() -> list[str]:
        """Render the user's instructions with their bodies intact.

        Separate from _build_section because the two sections answer different
        questions: the thread sections are an index a reader queries from, this
        one is the instruction itself, and an instruction cut at 150 chars still
        reads as complete while no longer saying what it said.
        """
        sub = rows_by_section.get("anchor", [])
        if not sub:
            return []
        out = [_SECTION_HEADERS["anchor"], ""]
        for r in sub:
            name = r.get("name") or ""
            body = (r.get("body") or "").strip()
            if not body or len(body) > _RELEVANT_USER_ANCHOR_BODY_CEILING:
                continue
            body_lines = body.splitlines()
            out.append(f"- {name}: {body_lines[0]}")
            out.extend(f"  {line}" if line else "" for line in body_lines[1:])
            out.append("")
            items_flat.append({
                "name": name,
                "type": r.get("type"),
                "class": r.get("class"),
                "memory_status": r.get("status"),
                "section": "anchor",
                "description": body,
                "project_ref": r.get("project_ref"),
            })
            telemetry_names_by_section["anchor"].append(
                (r.get("workspace") or workspace, name)
            )
        if len(out) <= 2:
            return []
        return out

    def _build_section(section_key: str) -> list[str]:
        sub = rows_by_section.get(section_key, [])
        if not sub:
            return []
        out = [_SECTION_HEADERS[section_key], ""]
        for r in sub:
            name = r.get("name") or ""
            desc = (r.get("description") or "").strip()
            if not desc:
                body = (r.get("body") or "").strip() if "body" in r else ""
                if not body:
                    try:
                        from gaia.store.writer import get_memory as _gm
                        full = _gm(workspace, name) or {}
                        body = (full.get("body") or "").strip().replace("\n", " ")
                    except Exception:
                        body = ""
                desc = body
            # Per-item cap: keep every rendered description to one bounded line.
            desc = _truncate_desc(desc)
            # Short project tag when the row is anchored to a project.
            tag = _project_tag(r.get("project_ref"))
            prefix = f"- {name} [{tag}]" if tag else f"- {name}"
            line = f"{prefix}: {desc}" if desc else prefix
            out.append(line)
            items_flat.append({
                "name": name,
                "type": r.get("type"),
                "class": r.get("class"),
                "memory_status": r.get("status"),
                "section": section_key,
                "description": desc,
                "project_ref": r.get("project_ref"),
            })
            telemetry_names_by_section[section_key].append(
                (r.get("workspace") or workspace, name)
            )
        out.append("")
        return out

    # Order is fixed: carry_forward, anchor, thread_open. Empty sections
    # contribute nothing (no header).
    lines: list[str] = []
    lines.extend(_build_section("carry_forward"))
    lines.extend(_build_anchor_section())
    lines.extend(_build_section("thread_open"))

    # Drop trailing blanks.
    while lines and lines[-1] == "":
        lines.pop()

    if not lines:
        # All sections empty -> no block.
        if as_json:
            print(json.dumps({
                "workspace": workspace, "items": [], "block": "",
            }))
        return 0

    block = "\n".join(lines)

    # thread_open lines are trimmed first, then carry_forward; anchors are never trimmed, so max_chars does
    # not bound them. The overflow footer's width is reserved from the trim budget below.
    def _trim_one(target_section: str) -> bool:
        """Remove one '- ' line from the named section. Return True on success."""
        in_section = False
        header = _SECTION_HEADERS[target_section]
        section_start = -1
        section_end = len(lines)
        for i, ln in enumerate(lines):
            if ln == header:
                section_start = i
                in_section = True
                continue
            if in_section and ln in _SECTION_HEADERS.values():
                section_end = i
                break
        if section_start < 0:
            return False
        # Find the LAST "- " line within the section span.
        for j in range(section_end - 1, section_start, -1):
            if lines[j].startswith("- "):
                lines.pop(j)
                if telemetry_names_by_section.get(target_section):
                    telemetry_names_by_section[target_section].pop()
                body_remains = any(
                    lines[k].startswith("- ")
                    for k in range(section_start, min(section_end - 1, len(lines)))
                )
                if not body_remains:
                    # Remove header and (possible) following blank.
                    nxt = section_start + 1
                    if nxt < len(lines) and lines[nxt] == "":
                        lines.pop(nxt)
                    lines.pop(section_start)
                return True
        return False

    # A footer is needed if the sub-cap already dropped carry_forward rows, or
    # if the rendered block overflows the content budget (forcing a trim).
    # Reserve the footer's width from the trim budget in either case so
    # block + footer + pointer never exceeds the caller's max_chars.
    needs_footer = cf_dropped > 0 or len(block) > max_chars
    trim_budget = max_chars - (_OVERFLOW_FOOTER_RESERVE if needs_footer else 0)
    trim_budget = max(1, trim_budget)

    overflow_count = 0
    if len(block) > trim_budget:
        # The anchor section is absent from the trim order on purpose: it is the
        # only section whose value is all-or-nothing, so the char budget spends
        # itself on the index sections and leaves the instructions whole.
        for trim_target in ("thread_open", "carry_forward"):
            while len(block) > trim_budget and _trim_one(trim_target):
                overflow_count += 1
                while lines and lines[-1] == "":
                    lines.pop()
                block = "\n".join(lines)
            if len(block) <= trim_budget:
                break

    total_dropped = cf_dropped + overflow_count
    if total_dropped > 0:
        # Space was reserved above, so this always fits under max_chars.
        block = block + _overflow_footer(total_dropped)

    # One bump per row that survived the caps, run after the block is built.
    for row_workspace, row_name in (
        pair for sec in ("carry_forward", "anchor", "thread_open")
        for pair in telemetry_names_by_section[sec]
    ):
        _bump_injection_telemetry(row_workspace, [row_name])

    # Appended after trimming; its length was reserved from max_chars above.
    if not no_pointer:
        block = block + "\n\n" + _MEMORY_POINTER

    if as_json:
        payload = {
            "workspace": workspace,
            "items": items_flat,
            "block": block,
            "overflow": total_dropped,
            "carry_forward_dropped": cf_dropped,
        }
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(block)
    return 0


# ---------------------------------------------------------------------------
# Initiative-grouped renderers (transversal digest + project mode)
# ---------------------------------------------------------------------------

# Live pending query: LIVE pending threads only. class='thread' AND status IN
# ('carry_forward','open') -- anchors, logs, and resolved/snapshot threads are
# excluded BY DESIGN (a worklist, not a knowledge dump). Soft-deleted and
# supersedes-destination rows are excluded exactly as the section renderer does.
# Workspace filters as ``workspace IN ({ws})`` rather than ``= ?`` so
# ``_fetch_pending_vivo`` can union in the host and user sentinels (see
# ``_reader_workspaces``) with the SAME query shape used for a single
# workspace -- ``{ws}`` is filled in with one placeholder per workspace.
_PENDING_VIVO_SELECT = (
    "SELECT workspace, name, type, description, body, updated_at, initiative, "
    "       class, status "
    "FROM memory "
    "WHERE workspace IN ({ws}) "
    "  AND deleted_at IS NULL "
    "  AND class = 'thread' "
    "  AND status IN ('carry_forward', 'open') "
    "  AND {not_superseded} "
)


def _section_workspaces(workspace: str) -> list[str]:
    """The caller's workspace plus the user sentinel
    (:data:`gaia.store.writer.USER_WORKSPACE`), so a type=user row is reachable
    from any vantage. Deduped when the caller's workspace already IS it."""
    try:
        from gaia.store.writer import USER_WORKSPACE
    except ImportError:
        return [workspace]
    return [workspace] + [w for w in (USER_WORKSPACE,) if w != workspace]


def _reader_workspaces(workspace: str) -> list[str]:
    """Workspaces a canonical read should union: the caller's own workspace
    plus both sentinels, so a host-scoped row (forced into
    :data:`gaia.store.writer.HOST_WORKSPACE` at write time by
    ``apply_host_scope``) and a user row (forced into
    :data:`gaia.store.writer.USER_WORKSPACE`) are reachable from any vantage.
    Deduped when the caller's workspace already IS a sentinel.
    """
    try:
        from gaia.store.writer import HOST_WORKSPACE, USER_WORKSPACE
    except ImportError:
        return [workspace]
    return [workspace] + [
        w for w in (HOST_WORKSPACE, USER_WORKSPACE) if w != workspace
    ]


def _collapse_desc(text: str) -> str:
    """Flatten a description to a single line for bullet rendering."""
    return (text or "").replace("\n", " ").strip()


def _digest_truncate(text: str, limit: int) -> str:
    """Collapse newlines and cap a description to ``limit`` chars + ellipsis."""
    text = _collapse_desc(text)
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _bucket_key(initiative) -> str:
    """Map a raw ``initiative`` value to its digest bucket key.

    A NULL/empty initiative is its OWN explicit bucket ("otros"); it is NEVER
    re-derived from a slug or path. A present initiative is used verbatim (it
    was already normalised at write time by ``normalize_initiative``).
    """
    if initiative is None or str(initiative).strip() == "":
        return _OTHERS_BUCKET
    return str(initiative)


def _fetch_pending_vivo(workspace: str, extra_where: str = "",
                        extra_params=None) -> list:
    """Return live-pending thread rows for ``workspace`` UNIONED with the host
    and user sentinels (see ``_reader_workspaces``), freshest first.

    Never raises: any DB/import error yields an empty list so the SessionStart
    contract stays fail-safe.
    """
    try:
        from gaia.store.reader import not_superseded
        from gaia.store.writer import _connect
    except ImportError:
        return []
    try:
        con = _connect()
        try:
            workspaces = _reader_workspaces(workspace)
            placeholders = ", ".join("?" for _ in workspaces)
            select_sql = _PENDING_VIVO_SELECT.format(
                ws=placeholders, not_superseded=not_superseded(),
            )
            params = list(workspaces)
            if extra_params:
                params.extend(extra_params)
            cur = con.execute(
                select_sql + extra_where
                + " ORDER BY COALESCE(updated_at, '') DESC",
                params,
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            con.close()
    except Exception:
        return []


def _render_digest(args, workspace: str, as_json: bool) -> int:
    """Transversal cross-project digest of live-pending work (the default).

    Groups every live-pending thread by its ``initiative`` key, shows the
    freshest pending item per initiative (top-1, title + short desc), orders
    initiatives by the recency of their freshest pending, and shows the top-K
    initiatives. Initiatives beyond K roll up into a single global overflow
    line; an initiative with more than one pending shows a per-initiative
    "+N more in <initiative>" hint. cwd is irrelevant -- the digest is the same
    from any launch directory.
    """
    max_chars = int(getattr(args, "max_chars", None) or _DIGEST_DEFAULT_MAX_CHARS)
    # Reserve the recoverable-pointer footer width up front.
    max_chars = max(80, max_chars - _MEMORY_POINTER_RESERVE)

    rows = _fetch_pending_vivo(workspace)

    # Group by initiative bucket. Rows arrive freshest-first, so bucket[0] is
    # always the freshest pending of that initiative.
    buckets: dict[str, list] = {}
    for r in rows:
        buckets.setdefault(_bucket_key(r.get("initiative")), []).append(r)

    if not buckets:
        if as_json:
            print(json.dumps({"workspace": workspace, "items": [], "block": ""}))
        return 0

    # Order initiatives by recency of their freshest pending (DESC).
    ordered = sorted(
        buckets.items(),
        key=lambda kv: (kv[1][0].get("updated_at") or ""),
        reverse=True,
    )

    def _build(shown_buckets: list) -> tuple[str, list, int]:
        overflow_projects = len(ordered) - len(shown_buckets)
        lines = [_DIGEST_HEADER, ""]
        items: list[dict] = []
        for key, brows in shown_buckets:
            top = brows[0]
            name = top.get("name") or ""
            desc = _digest_truncate(top.get("description") or "", _DIGEST_DESC_MAX)
            line = f"- {name} [{key}]: {desc}" if desc else f"- {name} [{key}]"
            lines.append(line)
            items.append({
                "name": name,
                "type": top.get("type"),
                "initiative": key,
                "memory_status": top.get("status"),
                "section": "digest",
                "description": desc,
                "pending_count": len(brows),
            })
            extra = len(brows) - 1
            if extra > 0:
                lines.append(
                    f"  +{extra} more in {key} — ask me to expand"
                )
        if overflow_projects > 0:
            lines.append("")
            lines.append(
                f"+{overflow_projects} more projects — ask me about any of them"
            )
        return "\n".join(lines), items, overflow_projects

    # Start with top-K; if the block overflows the budget, drop the LEAST fresh
    # shown initiative (they are already recency-ordered) and let it roll into
    # the global overflow line. This keeps the freshest work visible and stops
    # any single project from monopolising the block.
    shown = ordered[:_DIGEST_TOP_K]
    block, items_flat, overflow_projects = _build(shown)
    while len(block) > max_chars and len(shown) > 1:
        shown = shown[:-1]
        block, items_flat, overflow_projects = _build(shown)

    # items_flat names only the rows rendered in the final block; the rest of a
    # multi-pending initiative is only counted in its "+N more" hint, so it is
    # not bumped.
    _bump_injection_telemetry(workspace, [i["name"] for i in items_flat])

    block = block + "\n\n" + _MEMORY_POINTER

    if as_json:
        print(json.dumps({
            "workspace": workspace,
            "items": items_flat,
            "block": block,
            "overflow_projects": overflow_projects,
        }, indent=2, default=str))
    else:
        print(block)
    return 0


# Project mode's thread sections, each to the one thread status it selects.
_PROJECT_MODE_THREAD_STATUS = {"carry_forward": "carry_forward", "thread_open": "open"}


def _project_mode_item(row: dict, label: str, section: str) -> dict:
    """One project-mode JSON item: the row's identity, classification and whole body."""
    return {
        "name": row.get("name") or "",
        "workspace": row.get("workspace"),
        "type": row.get("type"),
        "initiative": label,
        "class": row.get("class"),
        "memory_status": row.get("status"),
        "section": section,
        "description": row.get("description") or "",
        "body": row.get("body"),
        "measured_at": row.get("measured_at"),
        "method": row.get("method"),
    }


def _group_memory_keys(group: str, workspace: str | None) -> list[str] | dict:
    """The group's key and each active member's folder and remote keys, or the not-found payload when no member is in scope."""
    import difflib

    from gaia.store.writer import _connect, initiative_from_project_ref, normalize_initiative

    key = normalize_initiative(group)
    con = _connect()
    try:
        grouped = con.execute(
            "SELECT workspace, name, project_identity, group_name FROM projects "
            "WHERE status = 'active' AND group_name IS NOT NULL"
        ).fetchall()
        is_initiative = con.execute(
            "SELECT 1 FROM memory WHERE deleted_at IS NULL AND initiative = ? LIMIT 1", (key,),
        ).fetchone() is not None
    finally:
        con.close()
    named = [r for r in grouped if r[3].lower() == group.strip().lower()]
    members = [r for r in named if not workspace or r[0] == workspace]
    if not members:
        closest = difflib.get_close_matches(group.strip().lower(), sorted({r[3] for r in grouped}), n=5)
        miss = {
            "error": "not_found", "name": group,
            "candidates": [
                {"workspace": ws, "name": g}
                for g in closest for ws in sorted({r[0] for r in grouped if r[3] == g})
            ],
        }
        elsewhere = sorted({r[0] for r in named})
        if elsewhere:
            miss["hint"] = f"It exists in workspace {', '.join(elsewhere)}."
        elif is_initiative:
            miss["hint"] = (f"{group!r} is a memory initiative no folder group carries: "
                            f"use --initiative {key}.")
        return miss
    workspaces = sorted({r[0] for r in members})
    if len(workspaces) > 1:
        print(f"gaia memory get-relevant: group {group!r} exists in workspaces "
              f"{', '.join(workspaces)}; reading the members of all of them "
              f"(--workspace narrows the members; the group key is read in every "
              f"workspace, as with --initiative).",
              file=sys.stderr)
    keys = [key]
    for _, name, identity, _ in members:
        keys += [normalize_initiative(name), initiative_from_project_ref(identity)]
    return list(dict.fromkeys(k for k in keys if k))


def _print_group_miss(miss: dict, workspace: str | None, as_json: bool) -> None:
    """Report a --group that names no group in scope: the payload on stdout under --json, prose on stderr otherwise."""
    if as_json:
        print(json.dumps(miss, indent=2))
        return
    where = f" in workspace {workspace}" if workspace else ""
    print(f"gaia memory get-relevant: no group named {miss['name']!r}{where}.", file=sys.stderr)
    if miss["candidates"]:
        names = dict.fromkeys(c["name"] for c in miss["candidates"])
        print(f"Closest groups: {', '.join(names)}", file=sys.stderr)
    if "hint" in miss:
        print(miss["hint"], file=sys.stderr)


def _render_project_mode(args, workspace: str, initiative_arg: str | None,
                         as_json: bool, *, project_arg: str | None = None,
                         group_arg: str | None = None) -> int:
    """Project mode: the WHOLE live-pending corpus of ONE requested project.

    ``--initiative=X`` and ``--project=X`` resolve X to the canonical project
    key (``canonical_project_key``: an initiative, a bare name, a git path or a
    remote identity), and the rows are every live-pending thread of that
    project in ANY workspace -- the project, not the caller's workspace,
    decides the corpus. ``--group=X`` reads the group key plus the keys of
    its active members (``_group_memory_keys``) the same way. The special
    value "otros" targets the NULL-initiative
    bucket, which has no project and so stays scoped to ``workspace``.

    Every matching row is returned -- no top-N cap, no overflow footer, no
    char budget -- with the description verbatim and the ``body`` projected
    alongside ``class`` and ``status``. ``--max-chars`` is accepted and
    ignored here: it governs the attention-budgeted SessionStart renderers,
    and applying it to an explicitly requested corpus would silently withhold
    part of the answer. See the note under ``_DIGEST_HEADER``.

    ``--sections`` chooses which of the project's rows come back: ``anchor``
    its live anchors, whose bodies the text block prints in full because a
    standing note is read, not swept; ``carry_forward``/``thread_open`` its
    pending threads of that status. Without it, the live-pending threads alone
    -- the corpus every pending count is measured against.

    Every row returned bumps deliberate-read telemetry in both output shapes:
    naming the project is what identified them, so the text block's
    collapsed rendering is the same request as the JSON payload's.
    """
    from gaia.store.reader import anchors_by_project, pending_threads_by_project
    from gaia.store.writer import canonical_project_key

    if group_arg:
        key = canonical_project_key(initiative=group_arg)
        keys = _group_memory_keys(group_arg, getattr(args, "workspace", None))
        if isinstance(keys, dict):
            _print_group_miss(keys, getattr(args, "workspace", None), as_json)
            return 1
    elif initiative_arg:
        key = canonical_project_key(initiative=initiative_arg)
        keys = [key]
    else:
        key = canonical_project_key(project_ref=project_arg)
        keys = [key]

    sections_arg = getattr(args, "sections", None)
    requested = (
        {s.strip() for s in str(sections_arg).split(",") if s.strip()}
        if sections_arg else set(_PROJECT_MODE_THREAD_STATUS)
    )
    statuses = {
        status for section, status in _PROJECT_MODE_THREAD_STATUS.items()
        if section in requested
    }

    if not group_arg and (key == _OTHERS_BUCKET or key is None):
        rows = _fetch_pending_vivo(workspace, "  AND initiative IS NULL ")
        anchors: list[dict] = []
        label = _OTHERS_BUCKET
    else:
        rows = pending_threads_by_project(keys)
        anchors = anchors_by_project(keys) if "anchor" in requested else []
        label = key
    rows = [r for r in rows if r.get("status") in statuses]

    if not rows and not anchors:
        if as_json:
            print(json.dumps({"workspace": workspace, "items": [], "block": ""}))
        return 0

    lines: list[str] = []
    items: list[dict] = []
    if rows:
        lines.extend([f"## Memory — Pending in {label}", ""])
    for r in rows:
        name = r.get("name") or ""
        description = r.get("description") or ""
        bullet = " ".join(filter(None, (_collapse_desc(description), _stamp_suffix(r))))
        lines.append(f"- {name}: {bullet}" if bullet else f"- {name}")
        items.append(_project_mode_item(r, label, "project"))
    if anchors:
        lines.extend(([""] if lines else []) + [f"## Memory — Anchors of {label}", ""])
    for r in anchors:
        lines.append(" ".join(filter(None, (f"- {r.get('name') or ''}:", _stamp_suffix(r)))))
        lines.extend(f"  {line}" for line in (r.get("body") or "").splitlines())
        items.append(_project_mode_item(r, label, "anchor"))

    for item in items:
        _bump_memory_telemetry(item["workspace"], [item["name"]], "deliberate")

    block = "\n".join(lines) + "\n\n" + _MEMORY_POINTER

    if as_json:
        print(json.dumps({
            "workspace": workspace,
            "items": items,
            "block": block,
            "overflow": 0,
        }, indent=2, default=str))
    else:
        print(block)
    return 0


def _cmd_get_relevant_by_type(args, workspace: str, max_chars: int) -> int:
    """The ``--types=...`` pathway: per-type quotas of atom/decision/negative.

    Other type lists split ``--limit`` evenly. Without ``--types``,
    ``_cmd_get_relevant`` selects by class/status instead.
    """
    as_json = getattr(args, "json", False)
    limit = int(getattr(args, "limit", None) or _RELEVANT_DEFAULT_LIMIT)
    types_arg = getattr(args, "types", None)
    types_list = tuple(
        t.strip() for t in types_arg.split(",") if t.strip()
    ) if types_arg else _RELEVANT_DEFAULT_TYPES

    try:
        from gaia.store.writer import list_memory, get_memory
    except ImportError:
        if as_json:
            print(json.dumps({"workspace": workspace, "items": [], "block": ""}))
        return 0

    grouped: dict[str, list[dict]] = {t: [] for t in types_list}
    for t in types_list:
        try:
            rows = list_memory(workspace, type=t, with_user_scope=True)
        except Exception:
            rows = []
        rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        grouped[t] = rows

    per_type_quota = dict(_RELEVANT_PER_TYPE_QUOTA)
    if set(types_list) != set(_RELEVANT_DEFAULT_TYPES):
        even = max(1, limit // max(1, len(types_list)))
        per_type_quota = {t: even for t in types_list}

    selected_per_type: dict[str, list[dict]] = {}
    total = 0
    for t in types_list:
        quota = per_type_quota.get(t, 0)
        take = grouped[t][:quota]
        selected_per_type[t] = take
        total += len(take)

    if total < limit:
        slack = limit - total
        leftovers: list[tuple[str, dict]] = []
        for t in types_list:
            quota = per_type_quota.get(t, 0)
            leftovers.extend((t, r) for r in grouped[t][quota:])
        leftovers.sort(key=lambda pair: pair[1].get("updated_at") or "",
                       reverse=True)
        for t, r in leftovers[:slack]:
            selected_per_type.setdefault(t, []).append(r)
            total += 1

    if total == 0:
        if as_json:
            print(json.dumps({
                "workspace": workspace, "items": [], "block": "",
            }))
        return 0

    type_label = {
        "atom": "Atoms",
        "decision": "Decisions",
        "negative": "Negative",
        "project": "Project",
        "user": "User",
        "feedback": "Feedback",
    }

    lines = [f"## Workspace Memory ({workspace})", ""]
    items_flat: list[dict] = []
    overflow_count = 0
    for t in types_list:
        sub = selected_per_type.get(t, [])
        if not sub:
            continue
        lines.append(f"{type_label.get(t, t.title())}:")
        for r in sub:
            name = r.get("name") or ""
            desc = (r.get("description") or "").strip()
            if not desc:
                full = get_memory(_flag_workspace_holding(args, name), name) or {}
                body = (full.get("body") or "").strip().replace("\n", " ")
                desc = body[:60] + ("..." if len(body) > 60 else "")
            line = f"- {name}: {desc}" if desc else f"- {name}"
            lines.append(line)
            items_flat.append({
                "name": name, "type": t, "description": desc,
            })
        lines.append("")

    while lines and lines[-1] == "":
        lines.pop()

    block = "\n".join(lines)

    if len(block) > max_chars:
        rendered_items = sum(1 for ln in lines if ln.startswith("- "))
        kept = rendered_items
        while len(block) > max_chars and kept > 1:
            for i in range(len(lines) - 1, -1, -1):
                if lines[i].startswith("- "):
                    lines.pop(i)
                    overflow_count += 1
                    kept -= 1
                    if (i - 1 >= 0
                            and lines[i - 1].endswith(":")
                            and (i >= len(lines)
                                 or not lines[i].startswith("- "))):
                        lines.pop(i - 1)
                    break
            while lines and lines[-1] == "":
                lines.pop()
            block = "\n".join(lines)
        if overflow_count > 0:
            footer = (
                f"\n... ({overflow_count} more items, use "
                f"'gaia memory search' to query)"
            )
            if len(block) + len(footer) <= max_chars:
                block = block + footer

    # Injection telemetry: the char-budget trim above always removes from
    # the TAIL of the remaining "- " lines, in the same order items_flat was
    # appended (one append per bullet, strictly left to right), so the
    # surviving rendered rows are exactly items_flat's first
    # `len(items_flat) - overflow_count` entries -- never the ones the trim
    # discarded.
    _rendered = (
        items_flat[: len(items_flat) - overflow_count]
        if overflow_count else items_flat
    )
    _bump_injection_telemetry(workspace, [i["name"] for i in _rendered])

    if as_json:
        print(json.dumps({
            "workspace": workspace,
            "items": items_flat,
            "block": block,
            "overflow": overflow_count,
        }, indent=2, default=str))
    else:
        print(block)
    return 0


def _history_view(h: dict) -> dict:
    """Summarize one memory_history row for `show --history`.

    Reports WHICH fields changed and the body SIZE delta -- never the full
    bodies (those can be large; the timeline is a version index, not a dump).
    """
    fields: list[str] = []
    if (h.get("before_body") or "") != (h.get("after_body") or ""):
        fields.append("body")
    if (h.get("before_status") or None) != (h.get("after_status") or None):
        fields.append("status")
    if (h.get("before_type") or None) != (h.get("after_type") or None):
        fields.append("type")
    if (h.get("before_description") or None) != (h.get("after_description") or None):
        fields.append("description")
    if (h.get("before_workspace") or None) != (h.get("after_workspace") or None):
        fields.append("workspace")
    if (h.get("before_name") or None) != (h.get("after_name") or None):
        fields.append("name")
    if (h.get("before_class") or None) != (h.get("after_class") or None):
        fields.append("class")
    if (h.get("before_project_ref") or None) != (h.get("after_project_ref") or None):
        fields.append("project_ref")
    if (h.get("before_initiative") or None) != (h.get("after_initiative") or None):
        fields.append("initiative")
    if (h.get("before_deleted_at") or None) != (h.get("after_deleted_at") or None):
        fields.append("deleted_at")
    body_delta = len(h.get("after_body") or "") - len(h.get("before_body") or "")
    view = {
        "changed_at": h.get("changed_at"),
        "fields_changed": fields,
        "body_delta": body_delta,
        "status_from": h.get("before_status"),
        "status_to": h.get("after_status"),
    }
    for field in ("workspace", "type", "initiative", "project_ref"):
        if field in fields:
            view[f"{field}_from"] = h.get(f"before_{field}")
            view[f"{field}_to"] = h.get(f"after_{field}")
    return view


# Pointer printed under `show`: one constant line plus the computed line
# below, kept short because `show` is not covered by _MEMORY_POINTER and does
# not reserve a char budget. Suppressed for --json.
_SHOW_POINTER_LINE1 = (
    "> Reading technique lives in Skill('memory') -- a row is not the "
    "corpus; this read counted toward deliberate_count."
)


def _show_pointer_line2(row: dict) -> str | None:
    """Second pointer line: computed, and only present when it fires.

    Fires only when the shown row belongs to a project (its canonical project
    key) that itself has live-pending rows in any workspace. A row with no
    project, or a project with zero live-pending rows, returns ``None``.
    """
    from gaia.store.reader import pending_threads_by_project
    from gaia.store.writer import canonical_project_key

    initiative = canonical_project_key(row.get("project_ref"), row.get("initiative"))
    if not initiative:
        return None
    n = len(pending_threads_by_project([initiative]))
    if n == 0:
        return None
    return (
        f"> initiative '{initiative}': {n} more live-pending -- sweep with "
        f"`gaia memory get-relevant --initiative {initiative}` before writing."
    )


def _cmd_curated_show(args) -> int:
    """Print a single curated memory row.

    Looks the row up in the ``memory`` table by workspace and name; the
    episode lookup is ``episode-show``.

    Modes:
      * default        -- the row, with ``class`` and ``status`` added
                          (``get_memory`` does not project them).
      * ``--links``    -- in/out ``memory_links`` edges (kind + created_at).
      * ``--history``  -- ``memory_history`` versions (changed_at, fields
                          changed, body size delta -- NOT full bodies).
    ``--links`` / ``--history`` are additive: either or both can be combined
    with ``--json`` to enrich the emitted payload; in text mode either one
    replaces the body. Every mode bumps the row's deliberate-read counter
    unless ``--no-count`` is given.
    """
    as_json = getattr(args, "json", False)
    name = args.name
    workspace = _flag_workspace_holding(args, name)
    want_links = getattr(args, "links", False)
    want_history = getattr(args, "history", False)

    try:
        from gaia.store.writer import get_memory, record_memory_access
        from gaia.store.reader import (
            get_memory_class_status, memory_links_for, memory_history_for,
            memory_successors,
        )
    except ImportError as exc:
        return _err(f"gaia.store not importable: {exc}", as_json)

    row = get_memory(workspace, name)
    if row is None:
        return _err(
            f"memory '{name}' not found in workspace '{workspace}'",
            as_json,
        )
    counted = not getattr(args, "no_count", False)
    if counted:
        record_memory_access(workspace, name, "deliberate")
        # Re-read so the printed counters include this read.
        row = get_memory(workspace, name) or row

    # Fill the class/status gap: get_memory projects neither column.
    cs = get_memory_class_status(workspace, name)
    row["class"] = cs["class"]
    row["status"] = cs["status"]
    row["superseded_by"] = memory_successors(workspace, name)

    links_payload = None
    if want_links:
        edges = memory_links_for(workspace, [name])
        links_payload = {
            "out": [e for e in edges if e["src_name"] == name],
            "in": [e for e in edges if e["dst_name"] == name],
        }

    history_payload = None
    if want_history:
        history_payload = [
            _history_view(h) for h in memory_history_for(workspace, [name])
        ]

    _print_telemetry_caveats()

    if as_json:
        payload = dict(row)
        if links_payload is not None:
            payload["links"] = links_payload
        if history_payload is not None:
            payload["history"] = history_payload
        print(json.dumps(payload, indent=2, default=str))
        return 0

    print(f"# {row['name']}  (type={row['type']})")
    if row.get("description"):
        print(f"# {row['description']}")
    print(f"# class: {row.get('class')}  status: {row.get('status')}")
    for successor in row["superseded_by"]:
        retired = (f" ({successor['retired']}; nothing it superseded is revived)"
                   if successor["retired"] else "")
        print(f"# superseded by: {successor['name']}{retired} -- "
              f"`gaia memory story {name}` shows the chain and its current value")
    print(f"# kind: {row.get('kind')}  owner: {row.get('owner_level')}")
    print(f"# updated_at: {row.get('updated_at')}")
    if row.get("measured_at") or row.get("method"):
        print(f"# measured_at: {row.get('measured_at') or '(unknown)'}  "
              f"method: {row.get('method') or '(unknown)'}")
    if row.get("backing"):
        print(f"# backing: {row['backing']}")
    print(f"# injection_count: {row.get('injection_count', 0)}  "
          f"last_injected_at: {row.get('last_injected_at') or '(never)'}")
    print(f"# deliberate_count: {row.get('deliberate_count', 0)}  "
          f"last_deliberate_at: {row.get('last_deliberate_at') or '(never)'}")

    if links_payload is not None:
        print()
        print("## Links")
        if not links_payload["out"] and not links_payload["in"]:
            print("  (no links)")
        for e in links_payload["out"]:
            print(f"  out: {name} -[{e['kind']}]-> {e['dst_name']}"
                  f"  ({e.get('created_at')})")
        for e in links_payload["in"]:
            print(f"  in:  {e['src_name']} -[{e['kind']}]-> {name}"
                  f"  ({e.get('created_at')})")

    if history_payload is not None:
        print()
        print("## History")
        if not history_payload:
            print("  (no recorded history)")
        for hv in history_payload:
            fields = ", ".join(hv["fields_changed"]) or "(no tracked field)"
            delta = hv["body_delta"]
            sign = "+" if delta >= 0 else ""
            moved = "".join(
                f"  {f} {hv[f + '_from']} -> {hv[f + '_to']}"
                for f in ("workspace", "type", "initiative", "project_ref") if f + "_from" in hv)
            print(f"  {hv['changed_at']}  [{fields}]  body {sign}{delta} chars{moved}")

    if links_payload is None and history_payload is None:
        print()
        print(row["body"])

    print()
    print(_SHOW_POINTER_LINE1 if counted else _SHOW_POINTER_LINE1.replace(
        "this read counted toward", "--no-count left untouched"))
    line2 = _show_pointer_line2(row)
    if line2:
        print(line2)
    return 0


def _cmd_delete(args) -> int:
    """Soft-delete (tombstone) a curated memory row.

    Discouraged: memory is reclassified, not deleted. Prefer ``reclassify --status=graduated|closed``
    to retire a note without losing it, or ``append`` to correct-forward.

    By default this is a SOFT delete: the row's ``deleted_at`` is stamped so the
    row and its body survive (recoverable, invisible to reads). ``--hard``
    performs the irreversible physical DELETE, reserved for explicit human
    curation and strongly discouraged (it destroys history). Both paths keep
    the FTS5 mirror in sync via triggers. Stays T3 either way: delete reduces
    recoverability, the direction that needs consent.
    """
    as_json = getattr(args, "json", False)
    name = args.name
    skip_confirm = getattr(args, "yes", False)
    hard = getattr(args, "hard", False)
    requested = _resolve_workspace(getattr(args, "workspace", None))
    # A delete never follows a slug into another workspace; a holder there is refused and named.
    workspace = _workspace_holding(requested, name, explicit=True,
                                   include_deleted=hard)
    holder = _workspace_holding(requested, name, explicit=False,
                                include_deleted=hard)
    if holder != workspace:
        return _err_structured(
            f"memory '{name}' is stored in workspace '{holder}', not "
            f"'{workspace}'; a delete never follows a slug into another "
            f"workspace: repeat it with --workspace {holder}",
            as_json, code="workspace_not_named", workspace=workspace,
            found_in=holder,
        )

    try:
        from gaia.store.writer import get_memory, delete_memory
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    # For a hard delete we may target a row that is already tombstoned; reach it
    # via include_deleted so a soft-then-hard flow works.
    row = get_memory(workspace, name, include_deleted=hard)
    if row is None:
        return _err(
            f"memory '{name}' not found in workspace '{workspace}'",
            as_json,
        )

    if not skip_confirm:
        verb = "HARD-delete (irreversible)" if hard else "delete (tombstone)"
        prompt = f"{verb} memory '{name}' (type={row['type']})? [y/N] "
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            if as_json:
                print(json.dumps({"deleted": False, "name": name,
                                  "reason": "aborted by user"}))
            else:
                print(f"Aborted; memory '{name}' was not deleted.")
            return 0

    try:
        deleted = delete_memory(workspace, name, hard=hard)
    except PermissionError as exc:
        return _err(str(exc), as_json)
    if not deleted:
        return _err(
            f"memory '{name}' could not be deleted (already gone?)",
            as_json,
        )

    mode = "hard" if hard else "tombstone"
    if as_json:
        print(json.dumps({
            "deleted": True,
            "mode": mode,
            "name": name,
            "workspace": workspace,
            "previous_type": row["type"],
        }, indent=2, default=str))
    else:
        verb = "Hard-deleted" if hard else "Tombstoned"
        print(f"{verb} memory '{name}' (workspace={workspace!r}, "
              f"previous_type={row['type']!r})")
    return 0


_EDIT_RETIRED = (
    "`gaia memory edit` is retired: memory is append-only. Write the changed "
    "agreement as a new row and run `gaia memory link <new> <old> "
    "--kind=supersedes`; to correct an error in a row, repeat its "
    "`gaia memory add --name=<slug> ...` with --replace (T3, the prior value "
    "stays in memory_history)."
)


def _cmd_declare(args) -> int:
    """Write one signed tool-effect or project-command declaration; recorded, not read by the validator."""
    as_json = getattr(args, "json", False)
    effect = None if args.withdraw else args.effect
    if not args.withdraw and effect is None:
        return _err("--effect is required unless --withdraw", as_json)
    if bool(args.project) != bool(args.command):
        return _err("--command goes with --project, and --project needs --command", as_json)
    from gaia.store.declarations import DeclarationRefused, declare_command, declare_tool_effect

    try:
        if args.binary:
            changed = declare_tool_effect(args.binary, effect)
            result = {"binary": args.binary, "effect": effect, "rows": changed}
        else:
            workspace = _resolve_workspace(getattr(args, "workspace", None))
            form = declare_command(workspace, args.project, args.command, effect)
            result = {"workspace": workspace, "project": args.project, "command": form, "effect": effect}
    except DeclarationRefused as exc:
        return _err_structured(str(exc), as_json, code="declaration_refused")
    if as_json:
        print(json.dumps({"status": "applied", **result}))
    else:
        subject = result.get("command") or result["binary"]
        print(f"declared {subject!r}: {effect}" if effect else f"withdrew the declaration of {subject!r}")
    return 0


def _cmd_edit_retired(args) -> int:
    """Refuse the retired ``edit`` verb, naming what replaces it."""
    as_json = getattr(args, "json", False) or "--json" in args.retired_args
    return _err_structured(_EDIT_RETIRED, as_json, code="verb_retired")


# ---------------------------------------------------------------------------
# Subcommand handler: append (grows the body of a log or a live thread)
# ---------------------------------------------------------------------------

def _cmd_append(args) -> int:
    """Append text to the ``body`` of an existing curated memory row.

    Additive and non-destructive: the new text is concatenated to the current
    body (separator ``\\n\\n``); the prior body survives in ``memory_history``
    via the ``trg_memory_history`` trigger. Written by ``update_memory_field``,
    which refuses a deleted row.

    ``gaia memory`` is a read-only group in COMMAND_SUBCOMMAND_TIER_EXCEPTIONS,
    so the classifier reads ``append`` as free.
    """
    as_json = getattr(args, "json", False)
    name = args.name
    workspace = _flag_workspace_holding(args, name)
    body = getattr(args, "body", None)
    body_file = getattr(args, "body_file", None)

    if body_file is not None:
        try:
            body = _read_body_file(body_file)
        except FileNotFoundError:
            return _err(f"--body-file: file not found: {body_file}", as_json)
        except OSError as exc:
            return _err(f"--body-file: cannot read '{body_file}': {exc}", as_json)

    if body is None or body == "":
        return _err(
            "--body or --body-file is required (the text to append)", as_json,
        )

    try:
        from gaia.store.writer import update_memory_field
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    description = getattr(args, "description", None)
    try:
        result = update_memory_field(workspace, name, "body", body)
        if description:
            update_memory_field(workspace, name, "description", description, replace=True)
    except ValueError as exc:
        return _err(str(exc), as_json)
    except PermissionError as exc:
        # MemoryWriteForbidden -- dispatch enforcement layer.
        return _err(str(exc), as_json)

    warnings = []
    if result["row_status"] not in _APPENDABLE_STATUSES:
        warnings.append({"kind": "non_open_thread", "message": (
            f"'{name}' is {result['row_status']}: the append landed, but readers of open "
            f"threads will not see it; reopen the row or append to its live successor")})
    if as_json:
        print(json.dumps({
            "name": name,
            "workspace": workspace,
            "field": "body",
            "action": result["action"],
            "description_restated": bool(description),
            "updated_at": result["updated_at"],
            "warnings": warnings,
        }, indent=2, default=str))
    else:
        print(
            f"Appended to memory '{name}' body{' and restated its description' if description else ''} "
            f"(action={result['action']}, workspace={workspace})"
        )
    _emit_write_warnings(warnings, as_json)
    return 0


_APPENDABLE_STATUSES = (None, "", "open", "carry_forward", "active")


# ---------------------------------------------------------------------------
# Subcommand handler: reclassify (curated memory class/status update)
# ---------------------------------------------------------------------------

def _cmd_reclassify(args) -> int:
    """Handle ``gaia memory reclassify <slug> --class=... --status=...``.

    UX notes:
      * ``--from-file`` batches ``slug<TAB>class=<c>[,status=<s>][<TAB>note]``
        lines and takes no slug, ``--class`` or ``--status``.
      * At least one of ``--class`` / ``--status`` must be supplied.
      * ``--status=null`` is the explicit-clear sentinel: it NULLs the
        status column. The writer auto-clears status when class moves from
        ``thread`` to ``anchor``/``log`` without an explicit status flag,
        so most callers will never need ``--status=null`` directly.
      * Status is enum-checked AND constrained to class=thread rows: if the
        resulting class is anchor or log and the resulting status is
        non-NULL, the call fails with a structural-reason message.
    """
    as_json = getattr(args, "json", False)
    name = args.name
    class_flag = getattr(args, "class_", None)
    status_flag = getattr(args, "status", None)
    surface_flag = getattr(args, "surface", None)
    from_file = getattr(args, "from_file", None)

    if from_file is not None:
        if name or class_flag or status_flag or surface_flag:
            return _err("--from-file takes no slug, --class or --status: each line carries "
                        "slug<TAB>class=<c>[,status=<s>][<TAB>note]", as_json)
        try:
            lines = _read_batch(from_file)
        except OSError as exc:
            return _err(f"--from-file: cannot read '{from_file}': {exc}", as_json)
        return _emit_batch(_reclassify_batch(args, lines), as_json, ("reclassified",),
                           _reclassify_line)
    if not name:
        return _err("a slug is required, or --from-file", as_json)
    workspace = _flag_workspace_holding(args, name)

    status_touches, status_for_writer = _normalize_status_flag(status_flag)

    if class_flag is None and not status_touches and surface_flag is None:
        return _err(
            "at least one of --class, --status or --surface is required",
            as_json,
        )

    try:
        from gaia.store.writer import get_memory, reclassify_memory, set_memory_surface
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    if surface_flag is not None and class_flag is None and not status_touches:
        try:
            res = set_memory_surface(workspace, name, "" if surface_flag == "null" else surface_flag)
        except ValueError as exc:
            return _err(str(exc), as_json)
        except PermissionError as exc:
            return _err(str(exc), as_json)
        if as_json:
            print(json.dumps(res, indent=2, default=str))
        else:
            print(f"Marked {name}: surface={res['surface']} in workspace {workspace}")
        _emit_write_warnings([], as_json)
        return 0
    if surface_flag is not None:
        return _err("--surface is set alone: run it apart from --class and --status", as_json)

    try:
        res = reclassify_memory(
            workspace,
            name,
            class_=class_flag,
            status=status_for_writer,
        )
    except ValueError as exc:
        return _err(str(exc), as_json)
    except PermissionError as exc:
        # MemoryWriteForbidden: GAIA_DISPATCH_AGENT names a non-curator.
        return _err(str(exc), as_json)

    warnings = []
    row = get_memory(workspace, name)
    if res["class"] == "log" and row and row["type"] == "user":
        warnings.append(_warning(
            "user_log_reaches_no_session",
            "a user row of class log reaches no session: neither the birth "
            "block nor the kernel carries it.",
        ))

    if as_json:
        print(json.dumps({**res, **({"warnings": warnings} if warnings else {})},
                         indent=2, default=str))
    else:
        print(
            f"Reclassified {name}: class={res['class']}, "
            f"status={res['memory_status']} in workspace {workspace}"
        )
    _emit_write_warnings(warnings, as_json)
    return 0


_RECLASSIFY_LINE_FORM = "slug<TAB>class=<c>[,status=<s>][<TAB>note]"


def _parse_reclassify_spec(spec: str) -> tuple[str | None, str | None]:
    values: dict[str, str] = {}
    for part in spec.split(","):
        key, sep, value = (piece.strip() for piece in part.partition("="))
        if not sep or key not in ("class", "status") or key in values or not value:
            raise ValueError(f"{part.strip()!r} is not class=<c> or status=<s>")
        values[key] = value
    return values.get("class"), values.get("status")


def _reclassify_batch(args, lines) -> list[dict]:
    """One result per ``slug<TAB>class=<c>[,status=<s>][<TAB>note]`` line, each in its own transaction."""
    from gaia.store.writer import _retry_on_locked, reclassify_memory

    results = []
    for number, fields in _batch_rows(lines):
        name = fields[0].strip()
        if len(fields) not in (2, 3) or not name:
            results.append(_refused_line(number, name, "bad_line", f"expected {_RECLASSIFY_LINE_FORM}"))
            continue
        try:
            class_, status = _parse_reclassify_spec(fields[1])
        except ValueError as exc:
            results.append(_refused_line(number, name, "bad_spec", str(exc)))
            continue
        try:
            res = _retry_on_locked(lambda: reclassify_memory(
                _flag_workspace_holding(args, name), name, class_=class_,
                status=_normalize_status_flag(status)[1],
                note=fields[2].strip() if len(fields) == 3 else None,
            ))
        except sqlite3.Error as exc:
            results.append(_store_stopped(number, name, exc))
            break
        except AmbiguousSlugError as exc:
            results.append(_refused_line(number, name, "ambiguous_slug", str(exc)))
        except PermissionError as exc:
            results.append(_refused_line(number, name, "write_forbidden", str(exc)))
        except ValueError as exc:
            results.append(_refused_line(number, name, "invalid", str(exc)))
        else:
            results.append({"line": number, **res, "status": "reclassified"})
    return results


def _reclassify_line(r: dict) -> str:
    note = ", note appended" if r["note_appended"] else ""
    return (f"reclassified {r['name']}: class={r['class']}, status={r['memory_status']} "
            f"in workspace {r['workspace']}{note}")


_OWNER_SPEC_FORMS = "user | gaia | workspace:<ws> | group:<ws>/<key> | project:<ws>/<name>"


def _parse_owner_spec(spec: str) -> dict:
    """The move target an owner spec names; ValueError with the accepted forms otherwise."""
    owner, _, rest = spec.strip().partition(":")
    if owner == "user" and not rest:
        return {"mem_type": "user", "expected_owner": "user"}
    if owner == "gaia" and not rest:
        return {"initiative": "gaia_system", "expected_owner": "gaia"}
    workspace, _, key = rest.partition("/")
    if owner == "workspace" and workspace and not key:
        return {"workspace": workspace, "expected_owner": "workspace"}
    if owner == "group" and workspace and key:
        return {"workspace": workspace, "initiative": key, "expected_owner": "group"}
    if owner == "project" and workspace and key:
        return {"workspace": workspace, "project": key, "expected_owner": "project"}
    raise ValueError(f"owner spec {spec!r} is not one of: {_OWNER_SPEC_FORMS}")


def _move_target_from_flags(args) -> dict | None:
    """The move target the add-style scope flags name, or None when none is given."""
    target = {
        "mem_type": getattr(args, "type", None),
        "workspace": getattr(args, "workspace", None),
        "initiative": getattr(args, "initiative", None),
        "project": getattr(args, "project", None),
    }
    if target["mem_type"] != "user" and not any(
            target[k] for k in ("workspace", "initiative", "project")):
        return None
    return target


def _move_one(name: str, target: dict, kind: str | None, from_flag: str | None) -> dict:
    """Move one row and return its result record; a refusal is a record with ``code``, never an exception."""
    from gaia.store.writer import (
        MemoryMoveError, _retry_on_locked, initiative_from_project_ref, move_memory,
        normalize_initiative, resolve_project_ref,
    )

    try:
        source = _workspace_holding(
            _resolve_workspace(from_flag), name, explicit=bool(from_flag))
        workspace = _resolve_workspace(target.get("workspace"))
        initiative = target.get("initiative")
        project_ref = None
        if target.get("project"):
            project_ref = resolve_project_ref(workspace, target["project"])
            initiative = initiative or initiative_from_project_ref(project_ref)
        initiative = normalize_initiative(initiative) if initiative else None
        res = _retry_on_locked(lambda: move_memory(
            source, name, to_workspace=workspace, mem_type=target.get("mem_type"),
            initiative=initiative, project_ref=project_ref, kind=kind,
            expected_owner=target.get("expected_owner"),
        ))
    except sqlite3.Error as exc:
        return {"name": name, "status": "refused", "code": "store_error", "error": str(exc)}
    except AmbiguousSlugError as exc:
        return {"name": name, "status": "refused", "code": "ambiguous_slug", "error": str(exc)}
    except MemoryMoveError as exc:
        return {"name": name, "status": "refused", "code": exc.code, "error": str(exc)}
    except PermissionError as exc:
        return {"name": name, "status": "refused", "code": "write_forbidden", "error": str(exc)}
    except ValueError as exc:
        return {"name": name, "status": "refused", "code": "target_unresolved", "error": str(exc)}
    return {**res, "status": res["action"]}


def _read_batch(from_file: str) -> list[str]:
    text = (sys.stdin.read() if from_file == "-"
            else Path(from_file).expanduser().read_text(encoding="utf-8"))
    return text.splitlines()


def _batch_rows(lines):
    for number, line in enumerate(lines, start=1):
        if line.strip() and not line.lstrip().startswith("#"):
            yield number, line.rstrip("\n").split("\t")


def _refused_line(number: int, name: str, code: str, error: str) -> dict:
    return {"line": number, "name": name, "status": "refused", "code": code, "error": error}


def _store_stopped(number: int, name: str, error: object) -> dict:
    """The refusal that ends a batch whose store still fails after its lock retries."""
    return _refused_line(number, name, "store_error",
                         f"{error}; the batch stopped at this line and later lines were not attempted")


def _emit_batch(results: list[dict], as_json: bool, statuses: tuple, line_of) -> int:
    """Report every batch line -- JSON, or one line each plus a tally -- and return 1 when any was refused."""
    refused = [r for r in results if r["status"] == "refused"]
    if as_json:
        counts = {s: sum(r["status"] == s for r in results) for s in (*statuses, "refused")}
        print(json.dumps({
            "status": "partial" if refused and len(refused) < len(results)
            else "failed" if refused else "applied",
            "counts": counts, "results": results}, indent=2, default=str))
        return 1 if refused else 0
    for r in results:
        if r["status"] == "refused":
            print(f"refused line {r['line']} {r.get('name') or '?'} [{r['code']}]: {r['error']}",
                  file=sys.stderr)
        else:
            print(line_of(r))
            for w in r.get("warnings", ()):
                print(f"warning: {w['message']}", file=sys.stderr)
    print(f"{len(results) - len(refused)} applied, {len(refused)} refused "
          f"of {len(results)} line(s)")
    return 1 if refused else 0


def _move_batch(lines, from_flag: str | None) -> list[dict]:
    """One result per ``slug<TAB>owner-spec[<TAB>kind]`` line."""
    results = []
    for number, fields in _batch_rows(lines):
        if len(fields) not in (2, 3) or not fields[0].strip():
            results.append(_refused_line(number, fields[0].strip(), "bad_line",
                                         "expected slug<TAB>owner-spec[<TAB>kind]"))
            continue
        name, spec = fields[0].strip(), fields[1]
        kind = fields[2].strip() if len(fields) == 3 and fields[2].strip() else None
        try:
            target = _parse_owner_spec(spec)
        except ValueError as exc:
            results.append(_refused_line(number, name, "bad_owner_spec", str(exc)))
            continue
        result = _move_one(name, target, kind, from_flag)
        if result.get("code") == "store_error":
            results.append(_store_stopped(number, name, result["error"]))
            break
        results.append({"line": number, **result})
    return results


def _move_line(r: dict) -> str:
    if r["status"] == "refused":
        return f"refused {r.get('name') or '?'} [{r['code']}]: {r['error']}"
    kind = (f", kind {r['kind_from']} -> {r['kind_to']}"
            if r["kind_from"] != r["kind_to"] else "")
    verb = "moved" if r["status"] == "moved" else "unchanged"
    return (f"{verb} {r['name']}: {r['owner_from']} ({r['from_workspace']}) -> "
            f"{r['owner_to']} ({r['to_workspace']}){kind}")


def _cmd_move(args) -> int:
    """Handle ``gaia memory move <slug> --to <spec>|<scope flags>`` and ``--from-file``; exit 1 when any row is refused."""
    as_json = getattr(args, "json", False)
    from_flag = getattr(args, "from_workspace", None)
    from_file = getattr(args, "from_file", None)
    spec = getattr(args, "to", None)
    flag_target = _move_target_from_flags(args)

    if from_file is not None:
        if args.name or spec or flag_target or args.kind:
            return _err("--from-file takes no slug, --to, --kind or scope flag: each "
                        "line carries slug<TAB>owner-spec[<TAB>kind]", as_json)
        try:
            lines = _read_batch(from_file)
        except OSError as exc:
            return _err(f"--from-file: cannot read '{from_file}': {exc}", as_json)
        return _emit_batch(_move_batch(lines, from_flag), as_json, ("moved", "noop"), _move_line)

    if not args.name:
        return _err("a slug is required, or --from-file", as_json)
    if bool(spec) == bool(flag_target):
        return _err_structured(
            f"name the target once: --to <{_OWNER_SPEC_FORMS}>, or the scope flags "
            f"add takes (--type=user | --workspace [--initiative|--project])",
            as_json, code="missing_target")
    try:
        target = _parse_owner_spec(spec) if spec else flag_target
    except ValueError as exc:
        return _err_structured(str(exc), as_json, code="bad_owner_spec")
    result = _move_one(args.name, target, args.kind, from_flag)
    if as_json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(_move_line(result), file=sys.stderr if result["status"] == "refused" else sys.stdout)
    return 1 if result["status"] == "refused" else 0


# ---------------------------------------------------------------------------
# Subcommand handler: link (memory_links graph primitives)
# ---------------------------------------------------------------------------
#
# Re-running a link that exists returns action=noop instead of an error; the
# writer's `if_exists="error"` strict mode is not exposed on the CLI.
# ---------------------------------------------------------------------------

def _cmd_link(args) -> int:
    """Handle ``gaia memory link <src> <dst> --kind=<k> [--delete]``.

    Each end is looked up from the caller's workspace and the two sentinels,
    so a user row in ``_gaia_user`` can supersede its predecessor still under
    a project workspace.
    """
    as_json = getattr(args, "json", False)
    src_name = args.src_name
    kind = args.kind
    from_file = getattr(args, "from_file", None)

    if from_file is not None:
        if src_name or args.dst_names or kind or getattr(args, "delete", False):
            return _err("--from-file takes no slug, --kind or --delete: each line carries "
                        "from<TAB>to<TAB>kind, and a link is deleted one signed call at a time",
                        as_json)
        try:
            lines = _read_batch(from_file)
        except OSError as exc:
            return _err(f"--from-file: cannot read '{from_file}': {exc}", as_json)
        return _emit_batch(_link_batch(args, lines), as_json, ("inserted", "noop"), _link_line)
    if not src_name or not args.dst_names or not kind:
        return _err("a source slug, one or more destination slugs and --kind are required, "
                    "or --from-file", as_json)
    workspace = _flag_workspace_holding(args, src_name)

    try:
        from gaia.store.writer import VALID_MEMORY_LINK_KINDS
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    if kind not in VALID_MEMORY_LINK_KINDS:
        return _err(
            f"invalid --kind {kind!r}; must be one of "
            f"{list(VALID_MEMORY_LINK_KINDS)}",
            as_json,
        )

    if kind == "supersedes" and not getattr(args, "delete", False):
        from gaia.store.writer import check_supersedes_link
        try:
            for dst_name in args.dst_names:
                check_supersedes_link(
                    workspace, src_name, dst_name,
                    dst_workspace=_flag_workspace_holding(args, dst_name),
                )
        except ValueError as exc:
            return _err(f"{exc} (nothing of this call applied)", as_json)

    results = []
    for done, dst_name in enumerate(args.dst_names):
        try:
            results.append(_link_pair(args, workspace, src_name, dst_name))
        except (ValueError, PermissionError) as exc:
            # PermissionError is MemoryWriteForbidden: GAIA_DISPATCH_AGENT names a non-curator.
            return _err(f"{exc} ({done} earlier link(s) of this call applied)", as_json)
    if as_json:
        print(json.dumps(results[0] if len(results) == 1 else {"links": results},
                         indent=2, default=str))
    return 0


def _link_pair(args, workspace: str, src_name: str, dst_name: str) -> dict:
    """Write or delete one ``src -> dst`` edge, print its text line, and return its JSON record."""
    from gaia.store.writer import insert_memory_link, delete_memory_link

    as_json = getattr(args, "json", False)
    kind = args.kind
    do_delete = getattr(args, "delete", False)
    dst_workspace = _flag_workspace_holding(args, dst_name)
    if do_delete:
        res = delete_memory_link(workspace, src_name, dst_name, kind)
        verb = "Deleted" if res["action"] == "deleted" else "Skipped"
    else:
        res = insert_memory_link(
            workspace, src_name, dst_name, kind, dst_workspace=dst_workspace,
        )
        verb = "Created" if res["action"] == "inserted" else "Skipped"

    warnings = [] if do_delete else _supersedes_reversed(kind, res, src_name, dst_name)
    if not as_json:
        action_label = (
            "link" if res["action"] in ("inserted", "deleted") else "link (no-op)"
        )
        ends = (f"in workspace {workspace}" if dst_workspace == workspace
                else f"from workspace {workspace} to {dst_workspace}")
        print(f"{verb} {action_label} {src_name} -[{kind}]-> {dst_name} {ends}")
        if kind == "supersedes" and res["action"] == "inserted":
            print(f"  {src_name} reemplaza a {dst_name}")
        _emit_write_warnings(warnings, as_json)
    return {**res, **({"warnings": warnings} if warnings else {})}


def _supersedes_reversed(kind: str, res: dict, src_name: str, dst_name: str) -> list[dict]:
    """The warning for a supersedes edge whose old end was born after its new end, else none."""
    # ISO-8601 stamps order as strings. A corrected old row can legitimately
    # be the newer one, which is why this warns instead of refusing.
    if not (kind == "supersedes" and res["src_born"] and res["dst_born"]
            and res["dst_born"] > res["src_born"]):
        return []
    return [_warning(
        "supersedes_reversed",
        f"{dst_name} is newer than {src_name}: supersedes points from the "
        f"new row to the old one, and {dst_name} has just left every "
        f"injection. If the arrow is reversed: `gaia memory link {src_name} "
        f"{dst_name} --kind=supersedes --delete` and "
        f"`gaia memory link {dst_name} {src_name} --kind=supersedes`.",
    )]


def _link_batch(args, lines) -> list[dict]:
    """One result per ``from<TAB>to<TAB>kind`` line, each edge written in its own transaction."""
    from gaia.store.writer import _retry_on_locked, insert_memory_link

    results = []
    for number, fields in _batch_rows(lines):
        fields = [f.strip() for f in fields]
        if len(fields) != 3 or not all(fields):
            results.append(_refused_line(number, fields[0], "bad_line",
                                         "expected from<TAB>to<TAB>kind"))
            continue
        src_name, dst_name, kind = fields
        try:
            res = _retry_on_locked(lambda: insert_memory_link(
                _flag_workspace_holding(args, src_name), src_name, dst_name, kind,
                dst_workspace=_flag_workspace_holding(args, dst_name),
            ))
        except sqlite3.Error as exc:
            results.append(_store_stopped(number, src_name, exc))
            break
        except AmbiguousSlugError as exc:
            results.append(_refused_line(number, src_name, "ambiguous_slug", str(exc)))
        except PermissionError as exc:
            results.append(_refused_line(number, src_name, "write_forbidden", str(exc)))
        except ValueError as exc:
            results.append(_refused_line(number, src_name, "invalid", str(exc)))
        else:
            warnings = _supersedes_reversed(kind, res, src_name, dst_name)
            results.append({"line": number, "name": src_name, **res, "status": res["action"],
                            **({"warnings": warnings} if warnings else {})})
    return results


def _link_line(r: dict) -> str:
    verb = "linked" if r["status"] == "inserted" else "unchanged"
    ends = (f"in workspace {r['workspace']}" if r["dst_workspace"] == r["workspace"]
            else f"from workspace {r['workspace']} to {r['dst_workspace']}")
    return f"{verb} {r['src_name']} -[{r['kind']}]-> {r['dst_name']} {ends}"


# ---------------------------------------------------------------------------
# gaia memory search: --scope for memory/episodes/both
# ---------------------------------------------------------------------------

def _searched_when_empty(found: list, workspace: str, table: str) -> dict:
    """``{"searched": {workspace, other_workspaces}}`` when nothing was ``found`` in a workspace with no active project, counting ``table`` rows the search did not read; ``{}`` otherwise and on any store error."""
    if found:
        return {}
    try:
        from gaia.store.workspace_retire import workspace_scope
        from gaia.store.writer import HOST_WORKSPACE, USER_WORKSPACE, _connect

        con = _connect()
        try:
            if con.execute(
                "SELECT 1 FROM projects WHERE workspace = ? AND status = 'active' LIMIT 1", (workspace,),
            ).fetchone():
                return {}
            read = [*workspace_scope(con, workspace), USER_WORKSPACE]
            if table == "memory":
                read.append(HOST_WORKSPACE)
            live = " AND deleted_at IS NULL" if table == "memory" else ""
            others = con.execute(
                f"SELECT workspace, COUNT(*) FROM {table} "
                f"WHERE workspace NOT IN ({', '.join('?' for _ in read)}){live} "
                "GROUP BY workspace ORDER BY COUNT(*) DESC, workspace",
                read,
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return {}
    return {"searched": {
        "workspace": workspace,
        "other_workspaces": [{"workspace": name, "rows": count} for name, count in others],
    }}


def _print_searched(note: dict, noun: str) -> None:
    """Print the line an empty search owes: the workspace it read and the others holding ``noun``."""
    if not note:
        return
    searched = note["searched"]
    head = f"Nothing matched in workspace {searched['workspace']!r}, which holds no registered project"
    others = ", ".join(f"{o['workspace']} ({o['rows']})" for o in searched["other_workspaces"])
    print()
    if others:
        print(f"{head}. Other workspaces holding {noun}: {others}; repeat with --workspace <w>.")
    else:
        print(f"{head}; no other workspace holds {noun}.")


def _hit_marks(hit: dict, workspace: str) -> str:
    """What a curated hit's line owes beyond its name: Gaia's own workspace when the row is one of its rows, and each successor of a superseded hit."""
    from gaia.store.writer import HOST_WORKSPACE

    marks = [f"from {HOST_WORKSPACE}"] if hit["workspace"] == HOST_WORKSPACE != workspace else []
    for successor in hit["superseded_by"]:
        retired = (f", {successor['retired']}: nothing it superseded is revived"
                   if successor["retired"] else "")
        marks.append(f"superseded by {successor['name']}{retired}")
    return f"  [{'; '.join(marks)}]" if marks else ""


def _cmd_search_scoped(args) -> int:
    """Handle ``gaia memory search`` with a ``--scope`` selector.

    Valid scopes:
      * ``episodes`` -- FTS5 over ``episodes_fts`` in gaia.db (canonical
                        episodic index, via _search_episodes_fts_from_db).
      * ``memory``   -- FTS5 over the ``memory_fts`` mirror of the curated
                        ``memory`` table (preferred name).
      * ``both``     -- combined episodes + curated memory (default).

    Deprecated alias: ``curated`` is accepted as a synonym for ``memory``;
    a deprecation warning is emitted to stderr so callers can migrate.
    """
    scope = getattr(args, "scope", None) or "both"
    as_json = getattr(args, "json", False)
    query = args.query
    limit = getattr(args, "limit", 10)

    if scope == "curated":
        print(
            "Warning: --scope=curated is deprecated; use --scope=memory. "
            "Translating for this run.",
            file=sys.stderr,
        )
        scope = "memory"

    workspace = _resolve_workspace(getattr(args, "workspace", None))

    if scope == "episodes":
        hits = _search_episodes_fts_from_db(query, workspace=workspace, limit=limit)
        episodes_out = []
        for ep in hits:
            episodes_out.append({
                "id": ep.get("episode_id", ""),
                "title": ep.get("title") or "",
                "rank": float(ep.get("fts_rank", 0.0) or 0.0),
                "date": (ep.get("timestamp") or "")[:10],
                "snippet": (ep.get("enriched_prompt") or ep.get("prompt") or "")[:120],
            })
        note = _searched_when_empty(episodes_out, workspace, "episodes")
        if as_json:
            print(json.dumps({"scope": "episodes", "results": episodes_out, **note},
                             indent=2, default=str))
        else:
            if not episodes_out:
                print("No episode results found.")
            else:
                for i, r in enumerate(episodes_out, 1):
                    print(f"\n{i}. [{r['rank']:.4f}] {r['title'] or r['id']}")
                    print(f"   Date: {r['date']}")
                    print(f"   {r['snippet']}")
            _print_searched(note, "episodes")
        _print_memory_pointer(as_json)
        return 0

    # Curated-memory path (used by --scope=memory and --scope=both).
    try:
        from gaia.store.writer import search_memory_curated
    except ImportError as exc:
        return _err(f"gaia.store.writer not importable: {exc}", as_json)

    curated = search_memory_curated(
        workspace, query, limit=limit, with_user_scope=True, with_host_scope=True,
        type=getattr(args, "type", None), class_=getattr(args, "cls", None),
        match_all=getattr(args, "all", False),
        include_superseded=getattr(args, "include_superseded", False),
    )
    from gaia.store.reader import memory_successors
    for hit in curated:
        hit["superseded_by"] = (
            memory_successors(hit["workspace"], hit["name"]) if hit["superseded_by"] else [])

    if scope == "memory":
        note = _searched_when_empty(curated, workspace, "memory")
        if as_json:
            print(json.dumps({"scope": "memory", "results": curated, **note},
                             indent=2, default=str))
        else:
            if not curated:
                print("No curated matches.")
            else:
                for r in curated:
                    print(f"[{r['rank']:.4f}] {r['name']}  ({r['type']}){_hit_marks(r, workspace)}")
                    if r.get("description"):
                        print(f"   {r['description']}")
                    if r.get("snippet"):
                        print(f"   {r['snippet']}")
            _print_searched(note, "curated rows")
        _print_memory_pointer(as_json)
        return 0

    # both: run episode FTS5 search (from gaia.db) + curated memory search
    episodes_out: list = []
    hits = _search_episodes_fts_from_db(query, workspace=workspace, limit=limit)
    for ep in hits:
        episodes_out.append({
            "id": ep.get("episode_id", ""),
            "title": ep.get("title") or "",
            "rank": float(ep.get("fts_rank", 0.0) or 0.0),
        })

    note = _searched_when_empty([*episodes_out, *curated], workspace, "memory")
    if as_json:
        print(json.dumps(
            {"scope": "both", "episodes": episodes_out, "curated": curated, **note},
            indent=2, default=str,
        ))
    else:
        print(f"Episodes ({len(episodes_out)}):")
        for r in episodes_out:
            print(f"  [{r['rank']:.4f}] {r['title'] or r['id']}")
        print(f"Curated ({len(curated)}):")
        for r in curated:
            print(f"  [{r['rank']:.4f}] {r['name']}  ({r['type']}){_hit_marks(r, workspace)}")
        _print_searched(note, "curated rows")
    _print_memory_pointer(as_json)
    return 0


# ---------------------------------------------------------------------------
# Dispatcher + registration
# ---------------------------------------------------------------------------

def cmd_memory(args) -> int:
    """Top-level dispatcher for `gaia memory <action>`."""
    func = getattr(args, "func", None)
    if func is None:
        # No subcommand given — print help via argparse
        if hasattr(args, "_memory_parser"):
            args._memory_parser.print_help()
        else:
            print("Usage: gaia memory <search|stats|show|conflicts>", file=sys.stderr)
        return 0
    try:
        return func(args) or 0
    except AmbiguousSlugError as exc:
        return _err_structured(
            str(exc), getattr(args, "json", False),
            code="ambiguous_slug", workspaces=exc.workspaces,
        )


def register(subparsers):
    """Register the memory subcommand with nested sub-actions."""
    import argparse as _argparse

    from gaia.store.memory_placement import MEMORY_KINDS, SURFACES

    mem_parser = subparsers.add_parser(
        "memory",
        help="Curated memory + episodic log",
        description=(
            "Inspect, search, and curate Gaia memory. Curated rows live in "
            "the DB; episodic memory is the activity log."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
    )
    mem_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit JSON. bool.",
    )

    # Stash parser reference so dispatcher can print help when no subcommand given
    mem_parser.set_defaults(_memory_parser=mem_parser)

    actions = mem_parser.add_subparsers(dest="memory_action", metavar="<action>")

    # -- search -------------------------------------------------------------
    search_p = actions.add_parser(
        "search",
        help="FTS5 search across curated memory and/or episodes",
        description=(
            "Full-text search; returns ranked results. Plain words match a row "
            "holding ANY of them, rows holding more of them ranked first "
            "(bm25); --all requires every word. Each word is matched on its "
            "own (a hyphenated word as a phrase), and common Spanish and "
            "English stopwords are dropped from a multi-word query; a query "
            "with FTS5 syntax "
            "(quotes, parentheses, *, ^, AND, OR, NOT, NEAR) is passed as "
            "written. Reads ONE workspace, plus the user's rows and Gaia's own "
            "(_gaia_host: its lessons and defects, marked 'from _gaia_host'): "
            "--workspace, else GAIA_DISPATCH_WORKSPACE or GAIA_WORKSPACE, else "
            "the declared workspace holding the current folder. A hit another "
            "row supersedes (shown only with --include-superseded) names its "
            "successor, and says when that successor is retired: a retired "
            "successor revives nothing it superseded. Each --json hit carries "
            "workspace and superseded_by [{name, workspace, retired}]. A search that matches "
            "nothing in a workspace "
            "holding no registered project names that workspace and the others "
            "holding rows (the `searched` key under --json); in a project's "
            "workspace an empty result prints no such line."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  gaia memory search 'release' --scope=memory\n"
               "  gaia memory search 'teams pull-request format' --type=user\n"
               "  gaia memory search 'teams pull-request format' --all\n"
               "  gaia memory search 'teams OR slack' --class=anchor\n"
               "  gaia memory search 'tailscale' --limit=5 --json\n",
    )
    search_p.add_argument("query", help="Plain words, or an FTS5 expression.")
    search_p.add_argument(
        "--type", default=None,
        choices=("project", "user", "feedback", "atom", "decision", "negative"),
        help="Curated rows of this type only; episodes are not filtered.",
    )
    search_p.add_argument(
        "--class", dest="cls", default=None,
        choices=("anchor", "thread", "log"),
        help="Curated rows of this class only; episodes are not filtered.",
    )
    search_p.add_argument(
        "--all", action="store_true", default=False,
        help="Curated rows must hold every plain word. bool. Default: any word.",
    )
    search_p.add_argument(
        "--include-superseded", action="store_true", default=False,
        help=(
            "Also search curated rows a newer row supersedes, each marked with "
            "its successor. bool. Default: hidden."
        ),
    )
    search_p.add_argument(
        "--limit", type=int, default=10, metavar="N",
        help="Max results per scope. int. Default: 10.",
    )
    search_p.add_argument(
        "--scope", default="both",
        choices=("memory", "episodes", "both", "curated"),
        help="Search scope. Default: both. 'curated' is a deprecated alias.",
    )
    search_p.add_argument(
        "--workspace", default=None, metavar="W",
        help="Workspace identity.",
    )
    search_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    search_p.set_defaults(func=_cmd_search_scoped)

    # -- stats --------------------------------------------------------------
    stats_p = actions.add_parser(
        "stats",
        help="Memory diagnostics",
        description="Episode count, FTS5 index size, curated rows per type (live and superseded).",
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia memory stats --json\n",
    )
    stats_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    stats_p.set_defaults(func=_cmd_stats)

    # -- show (curated memory by name) --------------------------------------
    show_p = actions.add_parser(
        "show",
        help="Print a curated memory row",
        description=(
            "Print a single curated memory row by (project, name). NEVER "
            "writes the row's content -- safe to point at any slug -- but "
            "every mode (bare, --links, --history, any combination, text or "
            "--json) bumps the row's deliberate_count by one: naming the "
            "slug is itself counted as a deliberate read, independent of "
            "which projection comes back; --no-count reads without counting, "
            "for curation. A row not found exits 1 with a "
            "stderr message; a row found but with no --links edges or no "
            "--history versions exits 0 and prints '(no links)' / '(no "
            "recorded history)' -- not-found and found-but-empty are never "
            "the same response. In TEXT mode --links/--history REPLACE the "
            "body (cheap projections instead of the full row); in --json "
            "they are ADDITIVE, enriching the payload alongside body. "
            "A superseded row names its successor in every mode (a "
            "'# superseded by:' line; superseded_by [{name, workspace, "
            "retired}] in --json), and a decision its backing. "
            "Compose with 'gaia memory get-relevant --initiative <key>' to "
            "sweep the row's whole initiative once its own pointer names one."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia memory show project_gaia_v5\n",
    )
    show_p.add_argument("name", help="Curated memory slug.")
    show_p.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity.")
    show_p.add_argument(
        "--links", action="store_true", default=False,
        help="List in/out memory_links edges (kind + created_at). bool.",
    )
    show_p.add_argument(
        "--history", action="store_true", default=False,
        help="List memory_history versions (changed_at, fields changed, "
             "body size delta -- not full bodies). bool.",
    )
    show_p.add_argument(
        "--no-count", dest="no_count", action="store_true", default=False,
        help="Read without bumping deliberate_count: for curation, which reads rows "
             "to place them, not to use them. bool.",
    )
    show_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    show_p.set_defaults(func=_cmd_curated_show)

    # -- episode-show -------------------------------------------------------
    episode_show_p = actions.add_parser(
        "episode-show",
        help="Print a full episode",
        description="Inspect an episodic memory entry by episode_id.",
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia memory episode-show ep_20260420_152233_abc\n",
    )
    episode_show_p.add_argument("episode_id", help="Episode identifier.")
    episode_show_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    episode_show_p.set_defaults(func=_cmd_episode_show)

    # -- list ---------------------------------------------------------------
    list_p = actions.add_parser(
        "list",
        help="List curated memory rows",
        description=(
            "Enumerate the curated memory rows that stand: a row another one "
            "supersedes is left out, the same rule get-relevant injects by. "
            "--include-superseded lists those too, with their successor in "
            "SUPERSEDED_BY; --format=count counts what would be listed. Each "
            "JSON row carries its placement: workspace, initiative, project_ref "
            "and owner. Lists one workspace; --include-user adds the user's rows. "
            "Counts nothing: a listing identifies no row."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory list --type=feedback\n"
            "  gaia memory list --type=user --include-superseded\n"
            "  gaia memory list --kind=preference\n"
            "  gaia memory list --limit=10\n"
            "  gaia memory list --sort=deliberate   # most deliberately-read first\n"
            "  gaia memory list --sort=deliberate --order=asc --limit=20   # least-read first\n"
            "  gaia memory list --class=thread --status=carry_forward\n"
        ),
    )
    list_p.add_argument(
        "--type", default=None,
        choices=("project", "user", "feedback", "atom", "decision", "negative"),
        help="Filter by type.",
    )
    list_p.add_argument(
        "--kind", default=None, choices=MEMORY_KINDS,
        help="Filter by what the row claims (gaia map memory lists the kinds).",
    )
    list_p.add_argument(
        "--class", dest="cls", default=None,
        choices=("anchor", "thread", "log"),
        help="Filter by memory.class.",
    )
    list_p.add_argument(
        "--status", default=None,
        choices=("open", "carry_forward", "graduated", "closed"),
        help="Filter by memory.status (meaningful for class=thread rows).",
    )
    list_p.add_argument(
        "--sort", default="name",
        choices=("name", "injection", "deliberate"),
        help="Sort key (default: name). 'injection' and 'deliberate' each "
             "sort by that counter alone; there is no combined ranking.",
    )
    list_p.add_argument(
        "--order", default=None,
        choices=("asc", "desc"),
        help="Sort direction. Defaults to asc for --sort=name and desc for "
             "the counters; --order=asc on a counter answers 'which are "
             "barely used' without reading the tail of an untopped list.",
    )
    list_p.add_argument(
        "--include-superseded", action="store_true", default=False,
        help="Also list rows another row supersedes. bool.",
    )
    list_p.add_argument(
        "--include-user", action="store_true", default=False,
        help="Also list the user's rows (_gaia_user); --type=user lists them anyway. "
             "bool. Default: the workspace's rows only.",
    )
    list_p.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity.")
    list_p.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Max rows to return. Default: all.",
    )
    list_p.add_argument(
        "--format", default="table",
        choices=("table", "json", "count"),
        help="Output shape. Default: table.",
    )
    list_p.add_argument(
        "--json", action="store_true", default=False,
        help="Alias for --format=json.",
    )
    list_p.set_defaults(func=_cmd_list)

    # -- delete -------------------------------------------------------------
    delete_p = actions.add_parser(
        "delete",
        help="DISCOURAGED: tombstone a curated memory row; --hard to purge",
        description=(
            "DISCOURAGED BY CONVENTION: memory is meant to be AGGREGATED and "
            "RECLASSIFIED, not deleted. Prefer `gaia memory reclassify "
            "--status=graduated|closed` to retire a note while keeping it, or "
            "`gaia memory append` to correct-forward. If you must remove: this "
            "tombstones the row by default (deleted_at stamped; row + body "
            "survive, invisible to reads, recoverable). --hard performs the "
            "irreversible physical DELETE (explicit human curation only, "
            "strongly discouraged -- it destroys history). T3: delete reduces "
            "recoverability, so it requires approval."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory delete project_old --yes\n"
            "  gaia memory delete project_old --hard --yes\n"
        ),
    )
    delete_p.add_argument("name", help="Curated memory slug.")
    delete_p.add_argument("--workspace", default=None, metavar="W",
                          help="Workspace identity.")
    delete_p.add_argument(
        "--yes", action="store_true", default=False,
        help="Skip confirm prompt. bool. Default: false.",
    )
    delete_p.add_argument(
        "--hard", action="store_true", default=False,
        help="Physically DELETE the row (irreversible). Default: false "
             "(soft-delete/tombstone).",
    )
    delete_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    delete_p.set_defaults(func=_cmd_delete)

    declare_p = actions.add_parser(
        "declare",
        allow_abbrev=False,
        help="T3: declare a tool's effect or a project's exact command form",
        description=(
            "Record what a command does. The declaration is recorded, not read by the "
            "validator: no hook consults it, so a declared command is judged exactly as if it "
            "were undeclared and no declaration frees a command (open pending: "
            "thread_gaia_memory_declare_sin_lector_tras_1130_20261106). --binary names a "
            "live user tool row (one that replaces no CLI); --project with --command names "
            "one exact literal form of that project. T3 for every caller, so the user signs "
            "it; a subagent is refused and proposes it instead."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory declare --binary ghq --effect read\n"
            "  gaia memory declare --project gaia --command 'make build' --effect local\n"
            "  gaia memory declare --project gaia --command 'make build' --withdraw\n"
        ),
    )
    declare_target = declare_p.add_mutually_exclusive_group(required=True)
    declare_target.add_argument("--binary", default=None, metavar="NAME",
                                help="The tool row's binary.")
    declare_target.add_argument("--project", default=None, metavar="P",
                                help="Project whose exact command form is declared; needs --command.")
    declare_p.add_argument("--command", default=None, metavar="FORM",
                           help="The exact literal command, e.g. 'make build'.")
    declare_p.add_argument("--effect", default=None, choices=("read", "local", "runs-project-code"),
                           help="What the command does: reads, changes only the project's own "
                                "tree, or runs the project's own code.")
    declare_p.add_argument("--withdraw", action="store_true", default=False,
                           help="Remove the declaration instead.")
    declare_p.add_argument("--workspace", default=None, metavar="W",
                           help="Workspace identity (project declarations).")
    declare_p.add_argument("--json", action="store_true", default=False, help="Emit JSON. bool.")
    declare_p.set_defaults(func=_cmd_declare)

    # Retired, and kept only so a call names its replacement; unlisted in help.
    # No prefix character can match, so every old flag lands in retired_args
    # instead of failing the parse as unrecognized.
    edit_p = actions.add_parser("edit", prefix_chars="\x00", add_help=False)
    edit_p.add_argument("retired_args", nargs="*")
    edit_p.set_defaults(func=_cmd_edit_retired)

    # -- append -------------------------------------------------------------
    append_p = actions.add_parser(
        "append",
        help="Append text to an existing curated memory body (additive, T0)",
        description=(
            "Grow the body of an existing curated memory row by concatenating "
            "new text (separator '\\n\\n'). Additive and non-destructive -- the "
            "prior body is preserved in memory_history. This is the primary "
            "verb for 'add something' to a carry-forward note or running "
            "thread. Non-mutative (needs no approval). A changed agreement is "
            "a new row that supersedes this one; to correct an error, use "
            "`gaia memory add --replace`."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory append thread_handoff --body='Next: verify T0.'\n"
            "  gaia memory append thread_handoff --body-file=~/.gaia/scratch/note.md\n"
            "  cat note.md | gaia memory append thread_handoff --body-file=-\n"
        ),
    )
    append_p.add_argument("name", help="Curated memory slug.")
    _append_body_group = append_p.add_mutually_exclusive_group(required=True)
    _append_body_group.add_argument(
        "--body", default=None,
        help="Text to append to the body (markdown string).",
    )
    _append_body_group.add_argument(
        "--body-file", dest="body_file", default=None, metavar="PATH",
        help=(
            "Read the text to append from PATH. Use '-' to read from stdin "
            "until EOF. Useful for text with angle brackets, shell variables, "
            "nested quotes, or markdown code blocks."
        ),
    )
    append_p.add_argument("--description", default=None, metavar="TEXT",
                          help="Restate the row's description (the title a thread is read by) "
                               "in the same write; the old one stays in memory_history.")
    append_p.add_argument("--workspace", default=None, metavar="W",
                          help="Workspace identity.")
    append_p.add_argument("--json", action="store_true", default=False,
                          help="Emit JSON. bool.")
    append_p.set_defaults(func=_cmd_append)

    # -- reclassify ---------------------------------------------------------
    reclass_p = actions.add_parser(
        "reclassify",
        help="Update memory.class and/or memory.status on a curated row",
        description=(
            "Set the semantic role (class) and/or lifecycle (status) of a "
            "curated memory row. At least one of --class / --status must be "
            "supplied. status is only valid for class=thread; the writer "
            "auto-clears status when class moves away from thread without "
            "an explicit status flag. Use --status=null to clear explicitly.\n\n"
            f"--from-file reads one {_RECLASSIFY_LINE_FORM} per line (blank and # "
            "lines skipped), with the single form's rules. The optional note is "
            "appended to the body in the row's own transaction: why it closed, the "
            "commit or the row that replaced it. Each line is reported and exit is 1 "
            "when any was refused."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory reclassify atom_node_20 --class=anchor\n"
            "  gaia memory reclassify thread_handoff --class=thread "
            "--status=open\n"
            "  gaia memory reclassify thread_old --status=graduated\n"
            "  gaia memory reclassify thread_promoted --class=anchor "
            "--status=null   # explicit clear\n"
            "  gaia memory reclassify user_pref_short_answers --surface=conversation\n"
            "  gaia memory reclassify --from-file ~/.gaia/scratch/closes.tsv --from ws "
            "--json\n"
        ),
    )
    reclass_p.add_argument("name", nargs="?", default=None,
                           help="Curated memory slug; omitted with --from-file.")
    reclass_p.add_argument(
        "--class", dest="class_", default=None,
        choices=("anchor", "thread", "log"),
        help="Semantic role. Writer-side enum (no DB CHECK).",
    )
    reclass_p.add_argument(
        "--status", dest="status", default=None,
        help=(
            "Lifecycle for class=thread "
            "(open|carry_forward|graduated|closed). Use 'null' to clear."
        ),
    )
    reclass_p.add_argument(
        "--surface", default=None, choices=(*SURFACES, "null"),
        help=(
            "Mark a live preference with the surface whose output it sets the form "
            "of (Skill('human-register')); 'null' clears it. Set alone: a user row is "
            "never rewritten, and this is how it gains a surface."
        ),
    )
    reclass_p.add_argument(
        "--workspace", "--from", dest="workspace", default=None, metavar="W",
        help="Workspace the row is stored under. Defaults to cwd-inferred.",
    )
    reclass_p.add_argument(
        "--from-file", dest="from_file", default=None, metavar="PATH",
        help=f"Batch: {_RECLASSIFY_LINE_FORM} per line; '-' reads stdin.",
    )
    reclass_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    reclass_p.set_defaults(func=_cmd_reclassify)

    move_p = actions.add_parser(
        "move",
        allow_abbrev=False,
        help="Re-home a curated row onto another owner in place (T0)",
        description=(
            "Change a row's owner without copying it: the slug, body, links and "
            "history stay one row, and memory_history records the workspace, type, "
            "initiative and project the row came from. The target is placed as "
            "`gaia memory add` places a write -- by --to <owner spec> or by add's "
            "scope flags -- and --kind changes the kind when the target owner "
            "cannot hold the current one. Refused, naming the reason: a kind the "
            "target owner cannot hold (with its right home), a slug the target "
            "workspace already holds, a slug prefix the new type rejects, a kind "
            "change with no owner change (that is a new row linked graduated_to or "
            "derived_from). Non-mutative: nothing is lost, so no signature.\n\n"
            f"Owner spec: {_OWNER_SPEC_FORMS}\n\n"
            "--from-file reads one slug<TAB>owner-spec[<TAB>kind] per line (blank "
            "and # lines skipped), moves each in its own transaction, reports every "
            "line, and exits 1 when any line was refused."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory move decision_x --to workspace:me --from ws\n"
            "  gaia memory move negative_y --to project:me/gaia --kind lesson\n"
            "  gaia memory move feedback_z --initiative gaia_system --workspace me\n"
            "  gaia memory move --from-file ~/.gaia/scratch/moves.tsv --from ws --json\n"
        ),
    )
    move_p.add_argument("name", nargs="?", default=None,
                        help="Curated memory slug; omitted with --from-file.")
    move_p.add_argument("--to", default=None, metavar="SPEC",
                        help=f"Target owner: {_OWNER_SPEC_FORMS}.")
    move_p.add_argument(
        "--type", default=None,
        choices=("project", "user", "feedback", "atom", "decision", "negative"),
        help="--type=user targets the user; another value is the new type, required "
             "when a user row leaves the user.",
    )
    move_p.add_argument("--workspace", default=None, metavar="W",
                        help="Target workspace (as add's --workspace).")
    move_p.add_argument("--initiative", default=None, metavar="KEY",
                        help="Target group key, or gaia_system for gaia.")
    move_p.add_argument("--project", default=None, metavar="NAME",
                        help="Target project within the target workspace.")
    move_p.add_argument("--kind", default=None, choices=MEMORY_KINDS,
                        help="New kind, one the target owner holds.")
    move_p.add_argument("--from", dest="from_workspace", default=None, metavar="W",
                        help="Workspace the row is stored under now. Default: found as "
                             "show finds it.")
    move_p.add_argument("--from-file", dest="from_file", default=None, metavar="PATH",
                        help="Batch: slug<TAB>owner-spec[<TAB>kind] per line; '-' reads stdin.")
    move_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON. bool.")
    move_p.set_defaults(func=_cmd_move)

    # -- link ---------------------------------------------------------------
    # No abbreviations: the signature matches the literal --delete.
    link_p = actions.add_parser(
        "link",
        allow_abbrev=False,
        help="Create or delete a graph edge between two curated memory rows",
        description=(
            "Create (default) or --delete a row in memory_links. Both src and "
            "dst must exist as curated memory rows; each is found in --workspace "
            "or in the user/host scopes, so the two may have different owners. "
            "Idempotent: re-running the same link is a no-op.\n\n"
            "supersedes has one direction: src is the NEW row, dst the OLD one "
            "it replaces, which then leaves every injection. A changed fact is "
            "a new row plus this link, not a rewrite of the old row.\n\n"
            "--from-file reads one from<TAB>to<TAB>kind per line (blank and # lines "
            "skipped) and writes each edge in its own transaction under the same "
            "rules, reporting every line; exit is 1 when any was refused. --delete "
            "stays one signed call per edge."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia memory link atom_node_20 anchor_routing --kind=relates_to\n"
            "  gaia memory link decision_new decision_old --kind=supersedes\n"
            "  gaia memory link a b --kind=relates_to --delete\n"
            "  gaia memory link --from-file ~/.gaia/scratch/links.tsv --json\n\n"
            "Writing memory is judgment as well as form: load Skill('memory').\n"
        ),
    )
    link_p.add_argument(
        "src_name", nargs="?", default=None,
        help="Source memory slug. Must exist. For supersedes: the NEW row, what holds now. "
             "Omitted with --from-file.",
    )
    link_p.add_argument(
        "dst_names", nargs="*", metavar="dst_name",
        help="Destination memory slug(s). Each must exist. For supersedes: the OLD "
             "row(s) it replaces, each pair direction-checked; an existing edge is a no-op.",
    )
    link_p.add_argument(
        "--kind", default=None,
        choices=("relates_to", "supersedes", "derived_from", "graduated_to"),
        help="Edge kind (CHECK-enforced in schema). Required unless --from-file.",
    )
    link_p.add_argument(
        "--from-file", dest="from_file", default=None, metavar="PATH",
        help="Batch: from<TAB>to<TAB>kind per line; '-' reads stdin.",
    )
    link_p.add_argument(
        "--workspace", default=None, metavar="W",
        help="Workspace identity. Defaults to cwd-inferred.",
    )
    link_p.add_argument(
        "--delete", action="store_true", default=False,
        help="Delete the link instead of creating it; signed (T3) like delete. bool.",
    )
    link_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    link_p.set_defaults(func=_cmd_link)

    # -- add ----------------------------------------------------------------
    add_p = _add_parser(actions)
    add_p.set_defaults(func=_cmd_add)
    _register_rest(actions)


def _add_parser_for_help():
    """The ``memory add`` parser alone, for the surfaces that render its help without dispatching."""
    import argparse

    return _add_parser(argparse.ArgumentParser(prog="gaia memory").add_subparsers(dest="action"))


def _add_parser(actions):
    """Register ``memory add``; its description shares the kind list and owner matrix with ``gaia map memory``."""
    import argparse as _argparse

    from gaia.store.memory_placement import (
        MEMORY_KINDS, PREFERENCE_DESCRIPTION_MAX, SURFACES, TOOL_TITLE_MAX, kinds_text,
        owner_matrix_text,
    )

    # No abbreviations: the signature and the orchestrator lane both match the
    # literal --replace, and an abbreviation argparse expanded would bypass both.
    add_p = actions.add_parser(
        "add",
        allow_abbrev=False,
        help="Write a new curated memory row (DB-only)",
        description=(
            "Insert by (workspace, name); an existing name is refused unless "
            "--replace.\n\n"
            "One thing per row: one rule, one fact, one decision, one tool. Every "
            "row has one owner, placed by the scope flags, and one kind, named by "
            "--kind (required; the list is closed):\n"
            + kinds_text() + "\n\n"
            + owner_matrix_text() + "\n\n"
            "The description is the title: for a preference it is the rule "
            "itself, imperative, '<Where it applies>: <what to do>', readable "
            f"alone, one sentence of at most {PREFERENCE_DESCRIPTION_MAX} characters "
            f"(refused beyond); for a tool it is how to use it, at most {TOOL_TITLE_MAX} "
            "characters. The title is the only line injected, with "
            "ref=memory:<owner>/<slug>; the body is the why, origin, date and "
            "examples, opened on demand.\n\n"
            "A changed rule is a new row that names the one it replaces, "
            "`add --supersedes=<old>` (same owner and kind only), or a new row "
            "plus `gaia memory link <new> <old> --kind=supersedes`; --replace "
            "rewrites an existing name in place, only to correct an error, and "
            "needs a signature (T3). The prior value stays in memory_history. "
            "Only a log or a thread grows by append.\n"
            "The CLI warns on length, an in-place rewrite, a user preference and a "
            "user row that names an authored executable without --kind=tool; the "
            "row is still written. `gaia map memory` is the tour of the whole model."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  gaia memory add --name=user_pref_x --type=user --kind=preference "
               "--description='PRs: open them as drafts.' --body='why...'\n"
               "  gaia memory add --name=user_pref_y --type=user --kind=preference "
               "--supersedes=user_pref_x --description='PRs: open them ready.' --body='why...'\n"
               "  gaia memory add --name=user_tool_ghx --type=user --kind=tool "
               "--binary=ghx --replaces=gh --description='ghx -C <tree> pr create ...' "
               "--body='pins the account per command'\n"
               "  gaia memory add --name=feedback_x --type=feedback --kind=defect "
               "--initiative=gaia_system --workspace=me --body='...'\n"
               "  gaia memory add --name=atom_x --type=atom --kind=fact --project=gaia "
               "--workspace=me --body-file=~/.gaia/scratch/body.md\n"
               "  cat body.md | gaia memory add --name=atom_x --type=atom --kind=fact "
               "--project=gaia --workspace=me --body-file=-\n\n"
               "Writing memory is judgment as well as form: load "
               "Skill('memory') to decide whether the row deserves to exist, "
               "whose it is and what it replaces.\n",
    )
    add_p.add_argument("--name", required=True,
                       help="Slug. PK with project.")
    add_p.add_argument(
        "--replace", action="store_true", default=False,
        help="Rewrite an existing row of this name in place to correct an "
             "error (T3). bool. Default: false.",
    )
    add_p.add_argument(
        "--type", required=True,
        choices=("project", "user", "feedback", "atom", "decision", "negative"),
        help="Memory type. Curated taxonomy (atom/decision/negative) "
             "requires slug prefix matching the type, e.g. 'atom_node_20'. "
             "'user' has no workspace: it needs no scope flag, is written to "
             "the _gaia_user scope from any workspace, and a name already "
             "there is reported, not overwritten.",
    )
    _add_body_group = add_p.add_mutually_exclusive_group(required=True)
    _add_body_group.add_argument(
        "--body", default=None,
        help=(
            "Markdown body as a string: the content, why it holds, where it "
            "came from and when; a measured fact says when and how it was "
            f"measured. Warns over {_BODY_WARN_CHARS} chars: a body is "
            "injected whole or dropped."
        ),
    )
    _add_body_group.add_argument(
        "--body-file", dest="body_file", default=None, metavar="PATH",
        help=(
            "Read body from PATH. Use '-' to read from stdin until EOF. "
            "Useful for bodies containing angle brackets, shell variables, "
            "nested quotes, or markdown code blocks."
        ),
    )
    add_p.add_argument(
        "--description", default=None,
        help=(
            "One sentence that starts with its kind of claim (listed above), "
            "because listings and the birth block show this line and read the "
            f"body only on demand. Warns over {_DESCRIPTION_WARN_CHARS} chars; a "
            "preference over that, or holding two sentences, is refused."
        ),
    )
    _add_project_group = add_p.add_mutually_exclusive_group()
    _add_project_group.add_argument(
        "--project", default=None,
        help=(
            "Anchor this memory to a project by NAME (resolved within "
            "--workspace to its stable projects.project_identity, persisted "
            "as memory.project_ref). Forward-only: errors clearly if the "
            "project does not exist or has no project_identity yet -- never "
            "guesses. Mutually exclusive with --project-ref."
        ),
    )
    _add_project_group.add_argument(
        "--project-ref", dest="project_ref", default=None,
        help=(
            "Anchor this memory directly to a known stable "
            "project_identity string, bypassing name resolution. Use "
            "--project instead unless you already hold the identity value."
        ),
    )
    add_p.add_argument(
        "--initiative", default=None, metavar="KEY",
        help=(
            "The memory.initiative key, normalized to lowercase_snake: the "
            "group key (bildwiz) for a row true of a whole group, or, when "
            "--project / --project-ref anchors a git project, the project key "
            "derived from its folder (bildwiz_iac), filled in for you. Pass "
            "it to write at group level or to override the derived key."
        ),
    )
    add_p.add_argument(
        "--class", dest="class_", default=None,
        choices=("anchor", "thread", "log"),
        help=(
            "Set memory.class at insertion time. Default: thread with "
            "status=open for a pending or a defect (the worklists list open "
            "threads), anchor for --type=user and for a fact, preference, "
            "decision or lesson of a workspace, group or project (the project "
            "card and the kernel index anchors only), log for every other "
            "row. --class=log keeps "
            "a row for audit: no index lists it, and the write says so."
        ),
    )
    add_p.add_argument(
        "--status", dest="status", default=None,
        help=(
            "Set memory.status (open|carry_forward|graduated|closed); "
            "use 'null' to clear. Only valid for class=thread."
        ),
    )
    add_p.add_argument(
        "--kind", default=None, metavar="|".join(MEMORY_KINDS),
        help=(
            "Required. What the row claims, one of the closed list above; a "
            "missing or unknown kind is refused with the list. The owner the "
            "scope flags place the row on decides which kinds it may hold "
            "(matrix above); a tool is the user's only."
        ),
    )
    add_p.add_argument(
        "--binary", default=None, metavar="NAME",
        help=(
            "kind=tool only: the executable on PATH the row is about. Verified "
            "at write; one live tool row per binary. Rendered in Environment as "
            "tool=<binary> \"<title>\" [replaces=<cli>] ref=memory:user/<slug> "
            "while it is detected."
        ),
    )
    add_p.add_argument(
        "--replaces", default=None, metavar="CLI",
        help=(
            "kind=tool only: the CLI the hooks judge this binary as (gh, "
            "kubectl, ...), so it meets every gate that CLI meets; refused for "
            "a CLI the classifier does not model."
        ),
    )
    add_p.add_argument(
        "--until", default=None, metavar="DATE|memory:<ws>/<slug>",
        help=(
            "A preference's expiry: a date (2026-12-31) after which it stops "
            "being injected, or a memory coordinate -- it holds while that row "
            "is live (a defect that forces the rule). Refused on any other kind."
        ),
    )
    add_p.add_argument(
        "--surface", default=None, choices=SURFACES,
        help=(
            "kind=preference only: the output whose form the rule sets, by "
            "Skill('human-register')'s three surfaces. A conversation preference "
            "travels beside every prompt and is never cut from the birth block. "
            "An existing row is marked with `gaia memory reclassify <slug> --surface`."
        ),
    )
    add_p.add_argument(
        "--supersedes", default=None, metavar="SLUG",
        help=(
            "The live row this new row replaces, of the same owner and kind: the "
            "supersedes link is written with the row, in one command, and the old "
            "row leaves every injection. A user preference that supersedes one is "
            "written when the user is at the 25-preference cap, since the count "
            "does not grow; one that supersedes nothing is refused there. Found "
            "as `link` finds a slug; refused when it is absent or deleted."
        ),
    )
    add_p.add_argument(
        "--measured-at", dest="measured_at", default=None, metavar="DATE",
        help=(
            "ISO date (2026-10-08) or datetime the fact was measured. Give it "
            "with --method on any row whose description says 'Measured'; "
            "show and get-relevant --initiative print both beside the row."
        ),
    )
    add_p.add_argument(
        "--method", default=None,
        help="How the fact was measured: the command, query or sample.",
    )
    add_p.add_argument(
        "--backing", default=None, metavar="WHAT",
        help=(
            "What concluded a decision: a commit, an artifact, a fact row "
            "(memory:<ws>/<slug>) or a contract conclusion (contract:<id>). "
            "A --kind=decision row without it is written with a warning. "
            "show, list --json and story print it."
        ),
    )
    add_p.add_argument("--workspace", default=None, metavar="W",
                       help="Workspace identity.")
    add_p.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON. bool.")
    return add_p


def _register_rest(actions) -> None:
    """The verbs after ``add``, split out so ``_add_parser`` can be rendered alone."""
    import argparse as _argparse

    # -- checkpoint ---------------------------------------------------------
    checkpoint_p = actions.add_parser(
        "checkpoint",
        help="Persist a session-close reflection atomically (record + threads)",
        description=(
            "Write one session-close reflection in a single transaction: the "
            "record anchor, one carry-forward thread per pending, and a "
            "derived_from edge from each thread back to the record. All-or-"
            "nothing -- a malformed or invalid payload, or any name that "
            "already exists, writes zero rows. Changed knowledge goes as a new "
            "row whose \"supersedes\" names the row it replaces."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Payload (JSON):\n"
               "  {\n"
               "    \"resumen\":   {\"name\",\"type\",\"description\",\"body\","
               "\"supersedes\"?},\n"
               "    \"pendientes\": [{\"name\",\"description\",\"body\","
               "\"supersedes\"?}, ...]\n"
               "  }\n"
               "Examples:\n"
               "  gaia memory checkpoint --file payload.json --project=gaia\n"
               "  cat payload.json | gaia memory checkpoint --file - --workspace=me\n",
    )
    checkpoint_p.add_argument(
        "--file", default=None, metavar="PATH",
        help=(
            "Path to the JSON payload. Use '-' to read from stdin until EOF. "
            "The payload carries the record ('resumen') and its pendings "
            "('pendientes'); pendings inherit the record's --type."
        ),
    )
    _cp_project_group = checkpoint_p.add_mutually_exclusive_group()
    _cp_project_group.add_argument(
        "--project", default=None,
        help="Anchor the checkpoint rows to a project by NAME (resolved within "
             "--workspace to its stable project_identity). Mutually exclusive "
             "with --project-ref.",
    )
    _cp_project_group.add_argument(
        "--project-ref", dest="project_ref", default=None,
        help="Anchor directly to a known project_identity string.",
    )
    checkpoint_p.add_argument(
        "--initiative", default=None, metavar="KEY",
        help=(
            "Canonical project/initiative grouping key (memory.initiative), "
            "applied to the record AND every pending in this checkpoint -- the "
            "payload carries no per-row initiative, matching the shared --type "
            "convention. Same semantics as 'gaia memory add --initiative'."
        ),
    )
    checkpoint_p.add_argument("--workspace", default=None, metavar="W",
                              help="Workspace identity.")
    checkpoint_p.add_argument("--json", action="store_true", default=False,
                              help="Emit JSON. bool.")
    checkpoint_p.set_defaults(func=_cmd_checkpoint)

    # -- get-relevant -------------------------------------------------------
    rel_p = actions.add_parser(
        "get-relevant",
        help="Compact Workspace Memory block for SessionStart injection",
        description=(
            "Emit a curated-memory block for SessionStart injection or "
            "direct reading. Changes no memory content; the only write is "
            "read telemetry on the rows it returns: injection_count for the "
            "digest and --sections/--types renderers, deliberate_count for "
            "--initiative/--project (naming the project identifies the rows). "
            "Dispatch is flag-driven and each "
            "mode has a DIFFERENT failure/budget contract, not a shared one: "
            "with no flag, the cross-project DIGEST is emitted -- capped by "
            "--max-chars, top-K initiatives, one freshest item each, excess "
            "rolled into an overflow line. With --initiative=<key> or "
            "--project=<name>, PROJECT MODE returns EVERY live-pending row of "
            "that ONE project from every workspace instead -- the cwd does not "
            "narrow it -- and --max-chars is accepted but IGNORED, since capping "
            "an explicitly named corpus would silently withhold part of the "
            "answer; an initiative with zero live-pending rows and a "
            "made-up initiative key produce the SAME empty, exit-0 result "
            "-- there is no initiative registry to tell them apart; with "
            "--sections=anchor it returns that project's live anchors instead, "
            "bodies whole, from every workspace. With --sections=... alone, "
            "the class/status SECTION renderer runs instead "
            "(the subagent-dispatch path). Composes with 'gaia memory show "
            "<slug>' for one row's full body -- get-relevant is the sweep, "
            "show is the deep read."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  gaia memory get-relevant --workspace=qxo\n"
               "  gaia memory get-relevant --types=atom,decision --limit=6\n"
               "  gaia memory get-relevant --initiative=gaia --sections=anchor\n",
    )
    rel_p.add_argument(
        "--workspace", default=None, metavar="W",
        help="Workspace identity. Defaults to cwd-inferred.",
    )
    rel_p.add_argument(
        "--limit", type=int, default=_RELEVANT_DEFAULT_LIMIT, metavar="N",
        help=f"Max items across all types. int. Default: {_RELEVANT_DEFAULT_LIMIT}.",
    )
    rel_p.add_argument(
        "--max-chars", dest="max_chars", type=int,
        default=_RELEVANT_DEFAULT_MAX_CHARS, metavar="C",
        help=f"Hard cap on rendered block length. int. Default: {_RELEVANT_DEFAULT_MAX_CHARS}.",
    )
    rel_p.add_argument(
        "--types", default=None, metavar="LIST",
        help="Comma-separated type filter (e.g. 'atom,decision'). "
             "Default: atom,decision,negative.",
    )
    rel_p.add_argument(
        "--sections", default=None, metavar="LIST",
        help="Comma-separated subset of curated sections to render "
             "(carry_forward,anchor,thread_open). When set, uses the class/"
             "status section renderer -- the subagent-dispatch path passes "
             "--sections=anchor to inject only 'The user'. "
             "With --initiative/--project it selects that project's rows "
             "instead: anchor for its live anchors with their bodies, "
             "carry_forward/thread_open for its pending threads (the default). "
             "When omitted (and no --initiative/--types), the transversal "
             "initiative digest is emitted instead.",
    )
    rel_project = rel_p.add_mutually_exclusive_group()
    rel_project.add_argument(
        "--initiative", default=None, metavar="KEY",
        help="Project mode: return EVERY live-pending row of the ONE "
             "named initiative (normalised like the write side) from every "
             "workspace, uncapped -- not just the top ones, and --max-chars "
             "is ignored here; with --sections=anchor, its live anchors with "
             "their bodies. The value 'otros' targets the NULL-initiative "
             "bucket of the resolved workspace. When omitted, the "
             "cross-project transversal digest is emitted instead.",
    )
    rel_project.add_argument(
        "--project", default=None, metavar="NAME",
        help="Project mode by project: a name, git path or remote identity "
             "(github.com/owner/repo) resolved to the same canonical key as "
             "--initiative; same output.",
    )
    rel_project.add_argument(
        "--group", default=None, metavar="NAME",
        help="Project mode over a whole group: the group key (bildwiz) plus "
             "the key of every active project whose group it is "
             "(bildwiz_iac, ...), read at once and uncapped like --initiative. "
             "--workspace narrows the members to that workspace; the group "
             "key itself is read in every workspace, as with --initiative. "
             "Without --workspace, a group in several workspaces takes the "
             "members of all of them, said on stderr. A group no project "
             "carries exits 1 naming the closest groups (an error body under "
             "--json), or pointing at --initiative when it is a memory "
             "initiative.",
    )
    rel_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON (with items list + block string). bool.",
    )
    rel_p.add_argument(
        "--no-pointer", dest="no_pointer", action="store_true", default=False,
        # Only the --sections renderer honours it; hidden from --help.
        help=_argparse.SUPPRESS,
    )
    rel_p.set_defaults(func=_cmd_get_relevant)

    # -- conflicts ----------------------------------------------------------
    conflicts_p = actions.add_parser(
        "conflicts",
        help="Candidate contradictions in curated memory",
        description=(
            "List pairs of live curated rows of one owner -- the user's rows, "
            "or the rows of one project -- whose wording overlaps enough to be "
            "about the same subject. Rows a supersedes link retired are left "
            "out. A pair is a candidate, not a verdict: read both bodies, and "
            "if they disagree, write the row that stands and link it "
            "--kind=supersedes to the one it replaces."
        ),
        formatter_class=_argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia memory conflicts\n  gaia memory conflicts --threshold=0.2 --json\n",
    )
    conflicts_p.add_argument(
        "--threshold", type=float, default=None, metavar="F",
        help=(
            "Minimum Jaccard overlap of word stems (name, description, body) "
            "for a pair to be listed. float. Default: 0.3."
        ),
    )
    conflicts_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )
    conflicts_p.add_argument(
        "--owner", default=None, metavar="OWNER",
        help="Pair only this owner's rows: user, or a project key (gaia or project:gaia).",
    )
    conflicts_p.add_argument(
        "--exclude-class", action="append", default=None,
        choices=("anchor", "thread", "log"),
        help="Leave rows of this class out of the scan. Repeatable.",
    )
    conflicts_p.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Show at most N candidates and N duplicates. Default: all.",
    )
    conflicts_p.set_defaults(func=_cmd_conflicts)

    # -- story (lineage narration; lives in memory_story.py to keep this
    #    module legible) ----------------------------------------------------
    from cli import memory_story as _memory_story
    _memory_story.add_story_subparser(
        actions, _argparse.RawDescriptionHelpFormatter
    )
