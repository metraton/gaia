"""``gaia contract proposals list|accept|dismiss|backfill|reconcile``: the orchestrator decides what turns proposed."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional


def _print(payload: dict, text: str, as_json: bool, *, error: bool = False) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(text, file=sys.stderr if error else sys.stdout)


def _refused(verb: str, as_json: bool) -> Optional[int]:
    from gaia.agent_identity import ORCHESTRATOR, dispatch_agent_from_env

    agent = dispatch_agent_from_env().strip()
    if not agent or agent == ORCHESTRATOR:
        return None
    message = (f"gaia contract proposals {verb}: refused for {agent!r}. A subagent proposes in "
               "its contract row; only the orchestrator accepts or dismisses.")
    _print({"status": "refused", "error": message}, message, as_json, error=True)
    return 1


def _summary(item: dict) -> str:
    from gaia.store.proposals import target_slug

    payload = item["payload"]
    if item["kind"] == "memory":
        operation = payload.get("operation", "?")
        body = payload.get(operation) or {}
        if body.get("correction"):
            return f"correction to {target_slug(payload)}: {body.get('body', '')}"
        if operation == "confirm":
            return f"{target_slug(payload)} holds, checked: {body.get('body', '')}"
        return (f"{operation} {target_slug(payload) or body.get('name') or '(no slug)'}: "
                f"{body.get('description', '')}")
    if item["kind"] == "thread":
        return f"open gap in {len(payload.get('handoff_ids') or [])} rows: {payload.get('gap')}"
    summary = f"{payload.get('contract')} keys {', '.join(sorted(payload.get('payload') or {}))}"
    drift = payload.get("drift")
    if isinstance(drift, dict):
        summary += (f"; drift {drift.get('key_path')}: {drift.get('old')!r} -> {drift.get('new')!r}"
                    f" read by {drift.get('command')!r}")
    if item.get("decision_note"):
        summary += f" [{item['decision_note']}]"
    return summary


def _cmd_list(args) -> int:
    from collections import Counter

    from gaia.store.proposals import list_proposals

    status = None if args.all else "pending"
    items = list_proposals(status=status, kind=args.kind, contract_id=args.contract_id)
    if args.json:
        print(json.dumps({"proposals": items, "count": len(items)}, indent=2))
        return 0
    for item in items:
        print(f"#{item['id']} {item['status']} {item['kind']} "
              f"project={item['project'] or '(none)'} contract={item['contract_id']} "
              f"{_summary(item)}")
    kinds = Counter(item["kind"] for item in items)
    by_kind = ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
    print(f"{len(items)} proposal(s)" + (f": {by_kind}" if by_kind else ""))
    return 0


def _resolve_project(reference: str) -> Optional[dict]:
    from gaia.store.project_context import resolve_project
    from gaia.store.writer import _connect

    con = _connect()
    try:
        return resolve_project(con, reference)
    finally:
        con.close()


_CREATE_FLAGS = ("kind", "class", "status", "until", "binary", "replaces", "surface", "supersedes",
                 "measured_at", "method", "backing")
_THREAD_TITLE_MAX = 140


def _flags(source: dict, fields: tuple) -> list:
    return [f"--{field.replace('_', '-')}={source[field]}" for field in fields if source.get(field)]


def _run_memory(argv: list) -> tuple:
    """Run one ``gaia memory`` verb in process: ``(ok, what it wrote to stderr)``, its stdout dropped."""
    import contextlib
    import io

    bin_dir = str(Path(__file__).resolve().parents[1])
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from cli import memory

    parser = argparse.ArgumentParser(prog="gaia")
    memory.register(parser.add_subparsers(dest="subcommand"))
    said = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(said):
        try:
            args = parser.parse_args(["memory", *argv])
            code = args.func(args)
        except SystemExit as exc:
            code = exc.code or 1
    return code == 0, " ".join(said.getvalue().split())


def _memory_result(ok: bool, said: str, done: str, verb: str) -> tuple:
    if not ok:
        return False, said or f"gaia memory {verb} refused it; the proposal stays pending"
    if said:
        print(said, file=sys.stderr)
    return True, done


def _operation_argv(payload: dict, slug: str) -> Optional[list]:
    """The ``gaia memory`` call that applies a non-create operation to ``slug``; None when it names no change."""
    operation = payload["operation"]
    change = payload[operation]
    if operation == "append" and change.get("body"):
        body = f"Correction: {change['body']}" if change.get("correction") else change["body"]
        return ["append", slug, f"--body={body}", *_flags(change, ("description",))]
    if operation == "reclassify" and (change.get("class") or change.get("status")):
        return ["reclassify", slug, *_flags(change, ("class", "status"))]
    if operation == "link" and change.get("to_slug") and change.get("kind"):
        return ["link", slug, str(change["to_slug"]), f"--kind={change['kind']}"]
    return None


def _apply_operation(payload: dict, owner: Optional[dict], workspace: Optional[str]) -> tuple:
    from gaia.store.proposals import target_slug

    operation = payload["operation"]
    slug = target_slug(payload)
    argv = _operation_argv(payload, slug) if slug else None
    if argv is None:
        return False, f"the {operation} names no row or no change to make; dismiss it"
    held_in = (payload.get(operation) or {}).get("workspace")
    scope = workspace or held_in or (owner["workspace"] if owner else None)
    ok, said = _run_memory(argv + ([f"--workspace={scope}"] if scope else []))
    return _memory_result(ok, said, f"memory {slug}: {operation} applied", operation)


def _accept_memory(item: dict, owner: Optional[dict], workspace: Optional[str]) -> tuple:
    from gaia.store.writer import HOST_SCOPED_INITIATIVES, HOST_WORKSPACE

    payload = item["payload"]
    if payload.get("operation") == "confirm":
        return True, f"memory {payload['confirm'].get('slug')}: checked and holds; nothing written"
    if payload.get("operation") != "create":
        return _apply_operation(payload, owner, workspace)
    create = payload["create"]
    slug, mem_type = create.get("slug"), create.get("type")
    if not slug or not mem_type:
        return False, "the proposal names no slug or type; add it with `gaia memory add` and dismiss"
    argv = ["add", f"--name={slug}", f"--type={mem_type}", f"--body={create['body']}",
            f"--description={create['description']}", *_flags(create, _CREATE_FLAGS)]
    if create.get("initiative") and mem_type != "user":
        argv.append(f"--initiative={create['initiative']}")
    if mem_type != "user" and create.get("initiative") in HOST_SCOPED_INITIATIVES:
        argv.append(f"--workspace={HOST_WORKSPACE}")
    elif mem_type != "user":
        if owner is None:
            return False, "the proposal has no project: pass --project <identity or name>"
        argv += [f"--project-ref={owner['identity']}", f"--workspace={workspace or owner['workspace']}"]
    return _memory_result(*_run_memory(argv), f"memory {slug} written", "add")


def _accept_thread(item: dict, owner: Optional[dict], workspace: Optional[str]) -> tuple:
    import re

    payload = item["payload"]
    gap = " ".join(str(payload.get("gap") or "").split())
    if not gap:
        return False, "the thread names no gap; dismiss it"
    if owner is None:
        return False, "a thread lands on a project: pass --project <identity or name>"
    slug = "_".join(["thread", *re.findall(r"[a-z0-9]+", gap.lower())[:6],
                     re.sub(r"\D", "", item["created_at"])[:8]])
    title = gap if len(gap) <= _THREAD_TITLE_MAX else f"{gap[:_THREAD_TITLE_MAX].rstrip()}..."
    rows = ", ".join(str(row) for row in payload.get("handoff_ids") or [])
    body = (f"Open gap that recurred in contract rows {rows}; proposed by contract "
            f"{item['contract_id']}.\n\n{payload['gap']}")
    ok, said = _run_memory([
        "add", f"--name={slug}", "--type=project", "--kind=pending", "--class=thread",
        "--status=open", f"--description=Pending: {title}", f"--body={body}",
        f"--project-ref={owner['identity']}", f"--workspace={workspace or owner['workspace']}"])
    return _memory_result(ok, said, f"thread {slug} opened", "add")


def _accept_context(item: dict, owner: Optional[dict], workspace: Optional[str]) -> tuple:
    hooks_dir = str(Path(__file__).resolve().parents[2] / "hooks")
    if hooks_dir not in sys.path:
        sys.path.insert(0, hooks_dir)
    from gaia.project import current
    from modules.context.context_writer import apply_proposal

    project = owner["identity"] if owner else item["project"]
    outcome = apply_proposal([item["payload"]], workspace or current(), project=project,
                             proposed_by=item["contract_id"], proposer_agent=item["agent_id"])
    if outcome["errors"]:
        return False, "; ".join(outcome["errors"])
    return True, ", ".join(f"{a['contract']} -> {a['project']}" for a in outcome["applied"])


_WRITERS = {"memory": _accept_memory, "context": _accept_context, "thread": _accept_thread}


def _write_proposal(item: dict, owner: Optional[dict], workspace: Optional[str]) -> tuple:
    return _WRITERS[item["kind"]](item, owner, workspace)


def _selected(args) -> Optional[list]:
    """The pending proposals the call names, by id or by contract; None once it has said why there are none."""
    from gaia.store import proposals as store

    if (args.proposal_id is None) == (args.contract_id is None):
        state = "name one proposal id, or --contract-id for every pending proposal of a contract"
    elif args.contract_id:
        state = f"contract {args.contract_id} has no pending proposal"
        if items := store.list_proposals(contract_id=args.contract_id):
            return items
    else:
        item = store.get_proposal(args.proposal_id)
        if item is not None and item["status"] == "pending":
            return [item]
        state = f"proposal {args.proposal_id}: " + (
            "no such proposal" if item is None else f"already {item['status']}")
    _print({"status": "rejected", "error": state}, state, args.json, error=True)
    return None


def _accept_one(item: dict, args) -> tuple:
    """Claim the proposal, then write it; a lost claim writes nothing and a failed write reopens it."""
    from gaia.store import proposals as store

    owner = None
    reference = args.project or item["project"]
    if reference:
        owner = _resolve_project(reference)
        if owner is None:
            return False, (f"project {reference!r} is not a known active project "
                           "(see `gaia context project`)")
    if not store.decide_proposal(item["id"], "accepted", decided_by="orchestrator",
                                 project=owner["identity"] if owner else None):
        return False, "decided by another call meanwhile; nothing written"
    ok, message = False, "the write did not complete"
    try:
        ok, message = _write_proposal(item, owner, args.workspace)
    except SystemExit as exc:
        message = f"the write exited ({exc.code}); nothing was recorded"
    except Exception as exc:
        message = f"the write failed: {exc}"
    finally:
        if not ok:
            store.reopen_proposal(item["id"], project=item["project"])
    if ok:
        store.note_decision(item["id"], message)
    return ok, message


def _report(results: list, done: str, args) -> int:
    """Print each ``(item, ok, message)`` under the decision ``done``; exit 1 when any was refused."""
    decided = [{"id": item["id"], "detail": message} for item, ok, message in results if ok]
    refused = [{"id": item["id"], "error": message} for item, ok, message in results if not ok]
    if args.json:
        if args.contract_id:
            status = done if not refused else "partial" if decided else "rejected"
            payload = {"status": status, "contract_id": args.contract_id, done: decided,
                       "refused": refused}
        else:
            payload = ({"status": done, **decided[0]} if decided
                       else {"status": "rejected", "error": refused[0]["error"]})
        print(json.dumps(payload, indent=2))
        return 1 if refused else 0
    for entry in decided:
        print(f"{done} #{entry['id']}" + (f": {entry['detail']}" if entry["detail"] else ""))
    for entry in refused:
        print(f"refused #{entry['id']}: {entry['error']}", file=sys.stderr)
    if args.contract_id:
        print(f"{len(decided)} of {len(results)} proposal(s) of contract {args.contract_id} {done}")
    return 1 if refused else 0


def _cmd_accept(args) -> int:
    """Land the proposal named by id, or each pending one of ``--contract-id`` in turn."""
    if (refused := _refused("accept", args.json)) is not None:
        return refused
    if (items := _selected(args)) is None:
        return 1
    return _report([(item, *_accept_one(item, args)) for item in items], "accepted", args)


def _cmd_dismiss(args) -> int:
    """Drop the proposal named by id, or each pending one of ``--contract-id``, under one reason."""
    from gaia.store.proposals import decide_proposal

    if (refused := _refused("dismiss", args.json)) is not None:
        return refused
    if (items := _selected(args)) is None:
        return 1
    results = []
    for item in items:
        ok = decide_proposal(item["id"], "dismissed", decided_by="orchestrator", note=args.reason)
        results.append((item, ok, (args.reason or "") if ok else "decided by another call meanwhile"))
    return _report(results, "dismissed", args)


def _cmd_backfill(args) -> int:
    from gaia.store.proposals import backfill_proposals

    report = backfill_proposals(since_days=args.since_days, apply=args.apply)
    print(json.dumps(report, indent=2) if args.json else
          " ".join(f"{key}={value}" for key, value in report.items()))
    return 0


def _cmd_reconcile(args) -> int:
    from gaia.store.proposals import reconcile_applied

    report = reconcile_applied(apply=args.apply)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    verb = "closed" if args.apply else "would close"
    for item in report["proposals"]:
        print(f"{verb} #{item['id']} {item['contract']} -> project {item['project']}: "
              f"contract {item['contract_id']} wrote it at {item['written_at']}")
    print(f"{len(report['proposals'])} proposal(s) {verb}"
          + ("" if args.apply else "; --apply closes them"))
    return 0


def register_proposals(sub) -> None:
    """Add the ``proposals`` group to ``gaia contract``."""
    group = sub.add_parser("proposals", help="List, accept or dismiss what closed turns proposed")
    verbs = group.add_subparsers(dest="proposals_cmd", metavar="VERB", required=True)

    p_list = verbs.add_parser("list", help="Pending proposals, oldest first")
    p_list.add_argument("--all", action="store_true", help="Include accepted and dismissed")
    p_list.add_argument("--kind", choices=("memory", "context", "thread"))
    p_list.add_argument("--contract-id", dest="contract_id")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_list)

    p_accept = verbs.add_parser(
        "accept", help="Write a proposal and record the decision",
        description="Land one proposal by id, or every pending proposal of --contract-id, each in "
                    "its own write: a memory create (with its measured_at and method), an append, "
                    "reclassify or link on the row it names (a confirmation that a row holds writes "
                    "nothing and is only recorded as decided), a recurring gap as a pending thread "
                    "of its project, a project-context entry. A write that is refused leaves its "
                    "proposal pending and exits 1; the others still land.")
    p_accept.add_argument("proposal_id", type=int, nargs="?")
    p_accept.add_argument("--contract-id", dest="contract_id",
                          help="Accept every pending proposal of this contract instead of one id")
    p_accept.add_argument("--project", help="Project identity or name; required when it has none, except for an owner-gaia "
                          "(--initiative gaia_system) proposal, which lands host-scoped without one")
    p_accept.add_argument("--workspace", help="Workspace to write under, or that holds the row an "
                                              "operation names; default: the workspace the "
                                              "operation names, else the project's")
    p_accept.add_argument("--json", action="store_true")
    p_accept.set_defaults(func=_cmd_accept)

    p_dismiss = verbs.add_parser("dismiss", help="Drop a proposal from the pending list")
    p_dismiss.add_argument("proposal_id", type=int, nargs="?")
    p_dismiss.add_argument("--contract-id", dest="contract_id",
                           help="Dismiss every pending proposal of this contract instead of one id")
    p_dismiss.add_argument("--reason")
    p_dismiss.add_argument("--json", action="store_true")
    p_dismiss.set_defaults(func=_cmd_dismiss)

    p_backfill = verbs.add_parser(
        "backfill", help="Record proposals of rows closed before the store existed (dry run "
                         "unless --apply; the user's call on a live database)")
    p_backfill.add_argument("--since-days", dest="since_days", type=int, default=30)
    p_backfill.add_argument("--apply", action="store_true")
    p_backfill.add_argument("--json", action="store_true")
    p_backfill.set_defaults(func=_cmd_backfill)

    p_reconcile = verbs.add_parser(
        "reconcile", help="Name the pending context proposals whose contract already wrote "
                          "their section, and mark them accepted with --apply (dry run without "
                          "it); project context is not written")
    p_reconcile.add_argument("--apply", action="store_true")
    p_reconcile.add_argument("--json", action="store_true")
    p_reconcile.set_defaults(func=_cmd_reconcile)
