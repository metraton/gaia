"""
gaia evidence -- Record and inspect per-AC evidence.

Small payloads (<= 4096 bytes, EVIDENCE_INLINE_MAX_BYTES) are stored inline in
gaia.db; larger ones, and binary files, are written to the filesystem at
~/.gaia/evidence/{workspace}/{brief_slug}/{ac_id}/{uuid}.{ext}.

Subcommands:
    gaia evidence add   --brief <slug> (--ac <ac_id> | --gate <id>) --type <type>
                        [--text "..."] [--artifact-file <path>]
                        [--task <task_id>] [--created-by <agent>]
                        [--workspace W] [--json]

    gaia evidence show  <id> [--json]

    gaia evidence list  --brief <slug> [--ac <ac_id>] [--workspace W] [--json]

    gaia evidence orphans  [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure the gaia package (repo root) is importable regardless of cwd.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resolve_workspace(explicit: str | None) -> str:
    from gaia.project import cli_workspace
    return cli_workspace(explicit)


def _err(msg: str, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)
    return 1


def _cleanup_orphan_blob(artifact_path: str | None) -> None:
    """Undo a blob write when the deposit that produced it is then rejected.

    ``_cmd_add`` writes a blob to the canonical evidence store before it
    knows whether ``insert_evidence`` will accept the row -- the permission
    guard and the row-level validation (type, ac_id, payload mutex) all live
    inside ``insert_evidence``. So a rejected deposit, for any of those
    reasons, must delete the blob it already wrote; row and blob commit
    together or neither exists. Also prunes now-empty parent directories the
    write created (workspace/brief_slug/ac_id/), stopping at the canonical
    evidence root, so a rejection leaves no new filesystem entry at all --
    not even an empty directory.
    """
    if not artifact_path:
        return
    from gaia.evidence.fs import delete_blob
    from gaia.paths.resolver import evidence_dir

    delete_blob(artifact_path)

    root = evidence_dir().resolve()
    parent = Path(artifact_path).resolve().parent
    while parent != root and root in parent.parents:
        try:
            parent.rmdir()  # only succeeds when the directory is empty
        except OSError:
            break
        parent = parent.parent


def _resolve_brief_id(workspace: str, brief_name: str, db_path=None) -> int:
    """Look up the integer brief_id for (workspace, brief_name)."""
    from gaia.store.writer import _connect
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT id FROM briefs WHERE workspace = ? AND name = ?",
            (workspace, brief_name),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"brief '{brief_name}' not found in workspace '{workspace}'"
            )
        return row["id"]
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------

def _cmd_add(args) -> int:
    from gaia.evidence.store import (
        EVIDENCE_INLINE_MAX_BYTES,
        EvidenceWriteForbidden,
        insert_evidence,
        resolve_evidence_ac,
    )

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    brief_name = args.brief
    ac_id = args.ac
    ev_type = args.type
    text_val = getattr(args, "text", None)
    artifact_file = getattr(args, "artifact_file", None)
    task_id = getattr(args, "task", None)
    created_by = getattr(args, "created_by", None)
    as_json = getattr(args, "json", False)

    if text_val is not None and artifact_file is not None:
        return _err(
            "--text and --artifact-file are mutually exclusive; supply at most one.",
            as_json,
        )
    if text_val is None and artifact_file is None:
        return _err(
            "One of --text or --artifact-file must be provided.",
            as_json,
        )

    try:
        brief_id = _resolve_brief_id(workspace, brief_name)
        ac_id = resolve_evidence_ac(brief_id, ac_id, getattr(args, "gate", None))
    except ValueError as exc:
        return _err(str(exc), as_json)

    final_text: str | None = None
    final_artifact_path: str | None = None
    final_size_bytes: int | None = None

    if text_val is not None:
        payload_bytes = text_val.encode("utf-8")
        final_size_bytes = len(payload_bytes)
        if final_size_bytes <= EVIDENCE_INLINE_MAX_BYTES:
            final_text = text_val
        else:
            try:
                brief_slug = brief_name
                from gaia.evidence.fs import write_blob
                blob_path, size = write_blob(
                    workspace, brief_slug, ac_id,
                    payload_bytes, ext=".txt",
                )
                final_artifact_path = str(blob_path)
                final_size_bytes = size
            except Exception as exc:
                return _err(f"blob write failed: {exc}", as_json)
    else:
        src = Path(artifact_file)
        if not src.exists():
            return _err(f"artifact-file not found: {artifact_file}", as_json)
        try:
            data = src.read_bytes()
        except OSError as exc:
            return _err(f"cannot read artifact-file: {exc}", as_json)

        final_size_bytes = len(data)
        ext = src.suffix or ".bin"

        if final_size_bytes <= EVIDENCE_INLINE_MAX_BYTES:
            try:
                final_text = data.decode("utf-8")
            except UnicodeDecodeError:
                try:
                    from gaia.evidence.fs import write_blob
                    blob_path, size = write_blob(
                        workspace, brief_name, ac_id, data, ext=ext,
                    )
                    final_artifact_path = str(blob_path)
                    final_size_bytes = size
                except Exception as exc:
                    return _err(f"blob write failed: {exc}", as_json)
        else:
            try:
                from gaia.evidence.fs import write_blob
                blob_path, size = write_blob(
                    workspace, brief_name, ac_id, data, ext=ext,
                )
                final_artifact_path = str(blob_path)
                final_size_bytes = size
            except Exception as exc:
                return _err(f"blob write failed: {exc}", as_json)

    try:
        result = insert_evidence(
            workspace,
            brief_id,
            ac_id,
            type=ev_type,
            text=final_text,
            artifact_path=final_artifact_path,
            size_bytes=final_size_bytes,
            task_id=task_id,
            created_by_agent=created_by,
            gate_id=getattr(args, "gate", None),
            polarity="negative" if getattr(args, "negative", False) else "positive",
        )
    except EvidenceWriteForbidden as exc:
        _cleanup_orphan_blob(final_artifact_path)
        return _err(str(exc), as_json)
    except Exception as exc:
        _cleanup_orphan_blob(final_artifact_path)
        return _err(str(exc), as_json)

    if as_json:
        print(json.dumps(result))
    else:
        ev_id = result.get("id")
        storage = "inline" if result.get("text") is not None else "blob"
        print(
            f"Evidence recorded: id={ev_id}  ac={ac_id}  "
            f"type={ev_type}  storage={storage}  "
            f"brief={brief_name}"
        )
    return 0


def _cmd_show(args) -> int:
    from gaia.evidence.store import get_evidence

    evidence_id = args.id
    as_json = getattr(args, "json", False)

    try:
        ev_id_int = int(evidence_id)
    except (ValueError, TypeError):
        return _err(f"invalid evidence id: {evidence_id!r}", as_json)

    row = get_evidence(ev_id_int)
    if row is None:
        return _err(f"evidence id {ev_id_int} not found", as_json)

    if as_json:
        print(json.dumps(row))
    else:
        print(f"Evidence #{row['id']}")
        print(f"  brief_id:         {row['brief_id']}")
        print(f"  ac_id:            {row['ac_id']}")
        print(f"  type:             {row['type']}")
        print(f"  task_id:          {row.get('task_id') or '(none)'}")
        print(f"  created_at:       {row['created_at']}")
        print(f"  created_by_agent: {row.get('created_by_agent') or '(none)'}")
        print(f"  size_bytes:       {row.get('size_bytes') or '(unknown)'}")
        if row.get("artifact_path"):
            print(f"  artifact_path:    {row['artifact_path']}")
        elif row.get("text") is not None:
            snippet = (row["text"] or "")[:120]
            print(f"  text (snippet):   {snippet!r}")
    return 0


def _cmd_orphans(args) -> int:
    from gaia.evidence.orphans import find_orphan_blobs

    as_json = getattr(args, "json", False)
    orphans = find_orphan_blobs()

    if as_json:
        print(json.dumps({"orphans": [str(p) for p in orphans], "count": len(orphans)}))
        return 0

    if not orphans:
        print("No orphaned evidence blobs found.")
    else:
        print(f"{len(orphans)} orphaned evidence blob(s) (no referencing row):")
        for p in orphans:
            print(f"  {p}")
    return 0


def _cmd_list(args) -> int:
    from gaia.evidence.store import list_evidence_for_ac
    from gaia.store.writer import _connect

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    brief_name = args.brief
    ac_id_filter = getattr(args, "ac", None)
    as_json = getattr(args, "json", False)

    try:
        brief_id = _resolve_brief_id(workspace, brief_name)
    except ValueError as exc:
        return _err(str(exc), as_json)

    if ac_id_filter:
        rows = list_evidence_for_ac(brief_id, ac_id_filter)
    else:
        con = _connect()
        try:
            raw = con.execute(
                "SELECT * FROM evidence WHERE brief_id = ? "
                "ORDER BY ac_id, created_at ASC, id ASC",
                (brief_id,),
            ).fetchall()
            rows = [{k: r[k] for k in r.keys()} for r in raw]
        finally:
            con.close()

    if as_json:
        print(json.dumps(rows))
    else:
        if not rows:
            print(f"No evidence found for brief '{brief_name}'.")
        else:
            for r in rows:
                storage = "blob" if r.get("artifact_path") else "inline"
                print(
                    f"  [{r['id']:4d}]  ac={r['ac_id']:<12}  "
                    f"type={r['type']:<16}  storage={storage:<8}  "
                    f"created={r['created_at']}"
                )
    return 0


# ---------------------------------------------------------------------------
# register (auto-discovered by bin/gaia)
# ---------------------------------------------------------------------------

def register(subparsers) -> None:
    """Register the `evidence` subcommand with the root parser."""
    ev_parser = subparsers.add_parser(
        "evidence",
        help="Record and inspect per-AC evidence (three-tier storage)",
        description=(
            "Manage structured evidence rows for acceptance criteria. "
            "Small payloads are stored inline in gaia.db; "
            "larger artifacts are written to ~/.gaia/evidence/."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    actions = ev_parser.add_subparsers(dest="evidence_action", metavar="<action>")

    # -- add -------------------------------------------------------------------
    add_p = actions.add_parser(
        "add",
        help="Record a new evidence entry",
        description=(
            "Insert evidence for an acceptance criterion of the brief. The AC "
            "must exist on the brief. With --gate, the gate must be one of the "
            "brief's plan, and --ac may be omitted: the AC is the one the gate's "
            "task covers (refused, naming them, when it covers several or none). "
            "Given both, --ac must be one the gate's task covers."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia evidence add --brief my-brief --ac AC-1 --type text --text 'All tests pass'\n"
            "  gaia evidence add --brief my-brief --gate 1289 --type command_output --text 'CI run 123 green'\n"
            "  gaia evidence add --brief my-brief --ac AC-1 --type file --artifact-file ~/.gaia/scratch/report.html\n"
            "  gaia evidence add --brief my-brief --ac AC-2 --type command_output --text 'exit 0' --task T1\n"
        ),
    )
    add_p.add_argument("--brief", required=True, metavar="BRIEF",
                       help="Parent brief slug.")
    add_p.add_argument("--ac", default=None, metavar="AC_ID",
                       help="An AC of the brief (e.g. AC-1). Optional with --gate.")
    add_p.add_argument(
        "--type", required=True,
        choices=("text", "file", "command_output", "url", "screenshot"),
        help="Evidence type.",
    )
    add_p.add_argument("--text", default=None, metavar="TEXT",
                       help="Inline text payload (mutually exclusive with --artifact-file).")
    add_p.add_argument("--artifact-file", dest="artifact_file", default=None,
                       metavar="PATH",
                       help="Path to an artifact file (mutually exclusive with --text).")
    add_p.add_argument("--task", default=None, metavar="TASK_ID",
                       help="Opaque task reference (optional).")
    add_p.add_argument("--created-by", dest="created_by", default=None,
                       metavar="AGENT",
                       help="Agent slug that produced this evidence.")
    add_p.add_argument("--gate", type=int, default=None, metavar="GATE_ID",
                       help="task_gates.id this evidence came from (a gate of this brief's plan).")
    add_p.add_argument("--negative", action="store_true", default=False,
                       help="Record evidence that refutes; it never accepts the AC.")
    add_p.add_argument("--workspace", default=None, metavar="W",
                       help="Workspace identity. Default: gaia.project.cli_workspace() (env, then the project containing the cwd, else 'global'); a brief named here is looked up in the other workspaces when the resolved one lacks it.")
    add_p.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON output.")

    # -- show ------------------------------------------------------------------
    show_p = actions.add_parser(
        "show",
        help="Show a single evidence entry",
        description="Display all fields of an evidence row by integer id.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia evidence show 42\n"
            "  gaia evidence show 42 --json\n"
        ),
    )
    show_p.add_argument("id", metavar="ID", help="Evidence integer id.")
    show_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON output.")

    # -- list ------------------------------------------------------------------
    list_p = actions.add_parser(
        "list",
        help="List evidence for a brief",
        description=(
            "List all evidence rows for a brief, optionally filtered by AC."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia evidence list --brief my-brief\n"
            "  gaia evidence list --brief my-brief --ac AC-1\n"
            "  gaia evidence list --brief my-brief --json\n"
        ),
    )
    list_p.add_argument("--brief", required=True, metavar="BRIEF",
                        help="Brief slug.")
    list_p.add_argument("--ac", default=None, metavar="AC_ID",
                        help="Filter to a specific AC (optional).")
    list_p.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity. Default: gaia.project.cli_workspace() (env, then the project containing the cwd, else 'global'); a brief named here is looked up in the other workspaces when the resolved one lacks it.")
    list_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON output.")

    # -- orphans -----------------------------------------------------------
    orphans_p = actions.add_parser(
        "orphans",
        help="Report evidence blobs on disk with no referencing row",
        description=(
            "Scan the canonical evidence root and report every blob file "
            "that no evidence row references, regardless of age. Read-only "
            "-- this sweep never deletes anything."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia evidence orphans\n"
            "  gaia evidence orphans --json\n"
        ),
    )
    orphans_p.add_argument("--json", action="store_true", default=False,
                           help="Emit JSON output.")

def cmd_evidence(args) -> int:
    """Dispatch to the appropriate evidence subcommand. Called by bin/gaia."""
    action = getattr(args, "evidence_action", None)
    handlers = {
        "add":  _cmd_add,
        "show": _cmd_show,
        "list": _cmd_list,
        "orphans": _cmd_orphans,
    }
    if action in handlers:
        from cli._brief_scope import follow_brief

        ambiguity = follow_brief(args, getattr(args, "brief", None))
        if ambiguity:
            return _err(ambiguity, as_json=getattr(args, "json", False))
        return handlers[action](args)

    print("Usage: gaia evidence <add|show|list|orphans>", file=sys.stderr)
    return 0
