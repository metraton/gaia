"""
gaia worktree -- host-agnostic door onto Gaia's agentic worktree machinery.

Wraps ``gaia.worktree.create_canonical_worktree`` (identity-locked creation),
``gaia.retention.worktree_collector.list_managed_worktrees`` /
``gaia.worktree.read_worktree_metadata`` (inspection), and
``gaia.retention.worktree_reclaim.reclaim_worktree`` (capture-before-recycle
release) behind one CLI verb, so a specialist can create, inspect, and free
its own isolated worktree without depending on any host feature (Claude
Code's ``worktree.bgIsolation`` or equivalent). See ``gaia/worktree.py``'s
module docstring for the identity contract ``create`` relies on: the git
lock's *reason*, not the directory name, carries ``contract_id``/``agent_id``,
which is what lets the collector recognize a worktree this verb created as
its own.

Subcommands:
    gaia worktree create  --repo <path> --project <name>
                          --contract-id <id> --agent-id <id> [--branch <name>]
                          [--base <commit-ish>] [--json]

    gaia worktree list    [--repo <path>] [--json]

    gaia worktree show    <path> [--json]

    gaia worktree release <path> [--workspace <W> --brief <slug> --ac <ac_id>]
                          [--contract-id <id>] [--repo <path>] [--task-id <id>]
                          [--created-by <agent>] [--json]

    (Attribution is required only when the worktree actually carries work to
    capture -- an untouched worktree releases with none of it. A dirty one
    needs EITHER the full ``--workspace``/``--brief``/``--ac`` triple -- a
    planned turn's brief/AC -- OR ``--contract-id`` -- an ad-hoc turn's own
    contract row, defaulted from the worktree's own metadata when omitted.
    See ``gaia worktree show-capture`` to retrieve a contract-row capture.)

    gaia worktree prune-branches [--repo <path>] [--keep-branch <name>]...
                          [--dry-run] [--json]

    (Post-merge pass: fetches the default branch, then deletes the local
    branches whose content is already integrated. A branch with commits found
    nowhere else is never touched.)

    gaia worktree show-capture <contract_id> [--diff] [--json]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# Ensure the gaia package (repo root) is importable regardless of cwd.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _err(msg: str, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)
    return 1


def _print_metadata(metadata, as_json: bool) -> None:
    if as_json:
        print(json.dumps(metadata.as_dict()))
        return
    d = metadata.as_dict()
    for key in ("path", "repo", "project", "contract_id", "agent_id", "branch", "commit", "lifecycle"):
        print(f"{key}={d[key]}")


def _cmd_create(args) -> int:
    from gaia.worktree import WorktreePathError, create_canonical_worktree

    as_json = getattr(args, "json", False)
    repo = Path(args.repo).resolve() if args.repo else Path.cwd()

    try:
        metadata = create_canonical_worktree(
            repo,
            args.project,
            args.contract_id,
            args.agent_id,
            branch=args.branch,
            base=args.base,
        )
    except WorktreePathError as exc:
        return _err(f"worktree path error: {exc}", as_json)
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        return _err(f"git failed ({exc.returncode}): {stderr or exc}", as_json)

    _print_metadata(metadata, as_json)
    return 0


def _cmd_list(args) -> int:
    from gaia.retention.worktree_collector import list_managed_worktrees
    from gaia.worktree import read_worktree_metadata

    as_json = getattr(args, "json", False)
    repo = Path(args.repo).resolve() if args.repo else Path.cwd()

    try:
        entries = list_managed_worktrees(repo)
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        return _err(f"git failed ({exc.returncode}): {stderr or exc}", as_json)

    rows = []
    for entry in entries:
        metadata = read_worktree_metadata(entry["path"])
        if metadata is not None:
            rows.append(metadata.as_dict())
        else:
            rows.append({
                "path": str(entry["path"]),
                "repo": str(repo),
                "project": None,
                "contract_id": entry["contract_id"],
                "agent_id": entry["agent_id"],
                "branch": None,
                "commit": None,
                "lifecycle": "legacy",
            })

    if as_json:
        print(json.dumps(rows))
        return 0

    if not rows:
        print(f"No Gaia-managed worktrees found for {repo}.")
        return 0
    for row in rows:
        print(f"{row['path']}  contract_id={row['contract_id']}  agent_id={row['agent_id']}  lifecycle={row['lifecycle']}")
    return 0


def _cmd_show(args) -> int:
    from gaia.worktree import read_worktree_metadata

    as_json = getattr(args, "json", False)
    path = Path(args.path)

    metadata = read_worktree_metadata(path)
    if metadata is None:
        return _err(f"no Gaia identity found for worktree {path}", as_json)

    _print_metadata(metadata, as_json)
    return 0


def _cmd_show_capture(args) -> int:
    """Read back a worktree diff captured onto a contract row (no brief/AC)."""
    from gaia.evidence.fs import read_blob
    from gaia.store.writer import get_contract_worktree_capture

    as_json = getattr(args, "json", False)
    capture = get_contract_worktree_capture(args.contract_id)
    if capture is None:
        return _err(
            f"no worktree capture found for contract_id={args.contract_id!r}",
            as_json,
        )

    diff_text = None
    if getattr(args, "diff", False):
        payload = read_blob(capture.get("artifact_path", ""))
        if payload is None:
            return _err(
                f"capture row found but its blob is unreadable: "
                f"{capture.get('artifact_path')!r}",
                as_json,
            )
        diff_text = payload.decode("utf-8", errors="replace")

    if as_json:
        out = dict(capture)
        if diff_text is not None:
            out["diff"] = diff_text
        print(json.dumps(out))
        return 0

    for key in ("artifact_path", "sha256", "size_bytes", "worktree_path", "captured_at"):
        print(f"{key}={capture.get(key)}")
    if diff_text is not None:
        print("--- diff ---")
        print(diff_text)
    return 0


def _cmd_prune_branches(args) -> int:
    from gaia.retention.worktree_reclaim import remove_integrated_branches
    from gaia.worktree import resolve_default_base

    as_json = getattr(args, "json", False)
    repo = Path(args.repo).resolve() if args.repo else Path.cwd()

    try:
        resolve_default_base(repo)
        results = remove_integrated_branches(
            repo, keep=args.keep_branch, dry_run=args.dry_run
        )
    except Exception as exc:  # noqa: BLE001 -- surface any failure, never mask it
        return _err(f"prune-branches failed: {exc}", as_json)

    removed = [r["branch"] for r in results if r.get("branch_deleted")]
    would = [r["branch"] for r in results if r.get("would_delete")]
    kept = len(results) - len(removed) - len(would)
    if as_json:
        print(json.dumps({"dry_run": args.dry_run, "removed": removed,
                          "would_remove": would, "kept": kept}))
        return 0
    for branch in would if args.dry_run else removed:
        print(f"{'would remove' if args.dry_run else 'removed'} {branch}")
    print(f"{len(would) if args.dry_run else len(removed)} "
          f"{'would go' if args.dry_run else 'removed'}, {kept} kept")
    return 0


def _registered_worktrees(repo: Path) -> list[Path]:
    listing = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True, text=True,
    )
    if listing.returncode != 0:
        return []
    return [Path(line[len("worktree "):]) for line in listing.stdout.splitlines()
            if line.startswith("worktree ")]


def _resolve_release_target(raw: str, repo: Path | None) -> tuple[Path | None, str | None]:
    """A bare id resolves only to a registered worktree of that name, never to cwd/<id>."""
    candidate = Path(raw).resolve()
    if candidate.exists() or "/" in raw or "\\" in raw:
        return candidate, None
    family = repo if repo is not None else Path.cwd()
    matches = [p for p in _registered_worktrees(family) if p.name == raw]
    if len(matches) == 1:
        return matches[0].resolve(), None
    if matches:
        return None, f"worktree id {raw!r} matches {len(matches)} worktrees of {family}; pass the path"
    return None, (f"{raw!r} is not a path in {Path.cwd()} and no worktree of {family} "
                  f"is named {raw!r}; pass the worktree path, or --repo for its repository")


def _cmd_release(args) -> int:
    from gaia.retention.worktree_reclaim import reclaim_worktree
    from gaia.worktree import read_worktree_metadata

    as_json = getattr(args, "json", False)
    repo = Path(args.repo).resolve() if args.repo else None
    worktree_path, refusal = _resolve_release_target(args.path, repo)
    if refusal is not None:
        return _err(refusal, as_json)

    created_by = args.created_by
    contract_id = args.contract_id
    if repo is None or created_by is None or contract_id is None:
        metadata = read_worktree_metadata(worktree_path)
        if repo is None:
            if metadata is None:
                return _err(
                    f"--repo not given and no Gaia identity found for {worktree_path}",
                    as_json,
                )
            repo = Path(metadata.repo)
        if created_by is None and metadata is not None:
            created_by = metadata.agent_id
        if contract_id is None and metadata is not None:
            contract_id = metadata.contract_id

    try:
        result = reclaim_worktree(
            repo,
            worktree_path,
            workspace=args.workspace,
            brief_slug=args.brief,
            ac_id=args.ac,
            contract_id=contract_id,
            task_id=args.task_id,
            created_by_agent=created_by,
            delete_branch=True,
            keep_branches=getattr(args, "keep_branch", []),
        )
    except Exception as exc:  # noqa: BLE001 -- surface any failure, never mask it
        return _err(f"release failed: {exc}", as_json)

    if as_json:
        print(json.dumps(result))
    else:
        print(f"status={result['status']}")
        print(f"recycled={result['recycled']}")
        print(f"captured={result['captured']}")
        if "branch_deleted" in result:
            print(f"branch_deleted={result['branch_deleted']}")
        if result.get("branch_kept_reason"):
            print(f"branch_kept_reason={result['branch_kept_reason']}")
        if result.get("evidence_id") is not None:
            print(f"evidence_id={result['evidence_id']}")
        if result.get("contract_capture_path"):
            print(f"contract_capture_path={result['contract_capture_path']}")
        if result.get("reason"):
            print(f"reason={result['reason']}")
    _FAILURE_STATUSES = (
        "capture_failed", "capture_args_missing", "deposit_failed", "removal_failed",
    )
    return 0 if result.get("status") not in _FAILURE_STATUSES else 1


def register(subparsers) -> None:
    """Register the `worktree` subcommand with the root parser."""
    wt_parser = subparsers.add_parser(
        "worktree",
        help="Create, inspect, and release a Gaia-managed agentic git worktree",
        description=(
            "Host-agnostic worktree lifecycle for a specialist's isolated repo "
            "work: create (identity-locked), list/show (inspect), release "
            "(capture-before-recycle)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = wt_parser.add_subparsers(dest="worktree_action", metavar="<action>")

    # -- create ------------------------------------------------------------
    create_p = actions.add_parser(
        "create",
        help="Create and identity-lock a worktree under <workspace>/.project-worktrees/<project>",
        description=(
            "Create a worktree at <workspace>/.project-worktrees/<project>/<id>, "
            "branched from --base or else from the freshly fetched default "
            "branch of the remote, lock it with contract_id/agent_id in the git "
            "lock reason, and write its identity sidecar into the worktree's "
            "private git directory."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia worktree create --repo . --project gaia "
            "--contract-id c1.abc --agent-id c1 --branch feature/x\n"
        ),
    )
    create_p.add_argument("--repo", default=None, metavar="PATH",
                          help="Repository to branch the worktree from. Default: cwd.")
    create_p.add_argument("--project", required=True, metavar="NAME",
                          help="Project name recorded in the worktree's metadata.")
    create_p.add_argument("--contract-id", required=True, dest="contract_id", metavar="ID",
                          help="Owning contract id, stamped into the git lock reason.")
    create_p.add_argument("--agent-id", required=True, dest="agent_id", metavar="ID",
                          help="Owning agent id, stamped into the git lock reason.")
    create_p.add_argument("--branch", default=None, metavar="NAME",
                          help="Create and check out a new branch in the worktree. "
                               "Default: a branch named after the worktree id.")
    create_p.add_argument("--base", default=None, metavar="COMMIT-ISH",
                          help="Commit the branch starts from. Default: the remote's "
                               "default branch, fetched first -- never the checkout's HEAD.")
    create_p.add_argument("--json", action="store_true", default=False,
                          help="Emit JSON output.")

    # -- list ----------------------------------------------------------------
    list_p = actions.add_parser(
        "list",
        help="List Gaia-managed worktrees for a repository",
        description=(
            "Enumerate every worktree the repository's git registry knows "
            "about that carries a Gaia-minted lock identity."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia worktree list --repo .\n",
    )
    list_p.add_argument("--repo", default=None, metavar="PATH",
                        help="Any member of the repository's worktree family. Default: cwd.")
    list_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON output.")

    # -- show ------------------------------------------------------------------
    show_p = actions.add_parser(
        "show",
        help="Show one worktree's canonical identity",
        description="Read the identity sidecar, or fall back to the git lock reason.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia worktree show <workspace>/.project-worktrees/<project>/<id>\n",
    )
    show_p.add_argument("path", metavar="PATH", help="Worktree directory.")
    show_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON output.")

    # -- release -----------------------------------------------------------
    release_p = actions.add_parser(
        "release",
        help="Capture-then-recycle a worktree (never destroys uncaptured work)",
        description=(
            "Recycle a clean worktree (unlock + remove, unforced). A dirty "
            "worktree's full diff is deposited as evidence -- for the given "
            "brief/AC, or for its own contract row when there is no brief --"
            "first, and the worktree is then left in place -- see "
            "gaia.retention.worktree_reclaim for why forced removal is "
            "deliberately withheld."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia worktree release <workspace>/.project-worktrees/<project>/<id> "
            "--workspace me --brief my-brief --ac AC-1\n"
            "  gaia worktree release <workspace>/.project-worktrees/<project>/<id> "
            "--contract-id c1.abc\n"
        ),
    )
    release_p.add_argument("path", metavar="PATH",
                           help="Worktree directory to release, or its id (the directory "
                                "name) among the worktrees of --repo or the cwd's repository.")
    release_p.add_argument("--repo", default=None, metavar="PATH",
                           help="Owning repository. Default: read from the worktree's own metadata.")
    release_p.add_argument("--workspace", default=None, metavar="W",
                           help="Workspace identity for the evidence deposit. Only required "
                                "when the worktree actually carries work to capture; an "
                                "already-clean worktree recycles without it.")
    release_p.add_argument("--brief", default=None, metavar="BRIEF",
                           help="Brief slug the captured diff is evidence for. Only required "
                                "when the worktree actually carries work to capture.")
    release_p.add_argument("--ac", default=None, dest="ac", metavar="AC_ID",
                           help="Acceptance-criteria id the captured diff is evidence for. "
                                "Only required when the worktree actually carries work to capture.")
    release_p.add_argument("--contract-id", default=None, dest="contract_id", metavar="ID",
                           help="Owning contract id, for a dirty worktree with no brief/AC "
                                "(an ad-hoc turn) -- its diff is deposited on that contract's "
                                "own row instead. Default: read from the worktree's own metadata.")
    release_p.add_argument("--task-id", default=None, dest="task_id", metavar="TASK_ID",
                           help="Opaque task reference (optional).")
    release_p.add_argument("--created-by", default=None, dest="created_by", metavar="AGENT",
                           help="Agent slug attributed on the evidence row. Default: the worktree's own agent_id.")
    release_p.add_argument("--keep-branch", action="append", default=[], dest="keep_branch",
                           metavar="NAME",
                           help="Branch that must survive the release even when its content is "
                                "integrated, e.g. the accumulating branch. Repeatable.")
    release_p.add_argument("--json", action="store_true", default=False,
                           help="Emit JSON output.")

    # -- prune-branches ------------------------------------------------------
    prune_p = actions.add_parser(
        "prune-branches",
        help="Post-merge pass: delete local branches whose content is already integrated",
        description=(
            "Fetch the remote's default branch, then delete every local branch whose "
            "commits the default branch or another ref already holds. A branch that "
            "carries commits found nowhere else, is checked out, or is named with "
            "--keep-branch is never touched; deleting it stays a forced `git branch -D`."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia worktree prune-branches --repo . --dry-run\n"
               "  gaia worktree prune-branches --repo . --keep-branch feat/gaia-5-6\n",
    )
    prune_p.add_argument("--repo", default=None, metavar="PATH",
                         help="Repository to prune. Default: cwd.")
    prune_p.add_argument("--keep-branch", action="append", default=[], dest="keep_branch",
                         metavar="NAME",
                         help="Branch that must survive even when integrated, e.g. the "
                              "accumulating branch. Repeatable.")
    prune_p.add_argument("--dry-run", action="store_true", default=False, dest="dry_run",
                         help="List what would go; delete nothing.")
    prune_p.add_argument("--json", action="store_true", default=False,
                         help="Emit JSON output.")

    # -- show-capture --------------------------------------------------------
    show_capture_p = actions.add_parser(
        "show-capture",
        help="Read back a worktree diff captured onto a contract row (no brief/AC)",
        description=(
            "Print the artifact path/sha256/size a dirty, brief-less worktree's "
            "diff was captured to (see `gaia worktree release --contract-id`); "
            "--diff also prints the captured diff content itself."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia worktree show-capture c1.abc --diff\n",
    )
    show_capture_p.add_argument("contract_id", metavar="CONTRACT_ID",
                                help="The contract_id the capture was attached to.")
    show_capture_p.add_argument("--diff", action="store_true", default=False,
                                help="Also print the captured diff content.")
    show_capture_p.add_argument("--json", action="store_true", default=False,
                                help="Emit JSON output.")


def cmd_worktree(args) -> int:
    """Dispatch to the appropriate worktree subcommand. Called by bin/gaia."""
    action = getattr(args, "worktree_action", None)
    handlers = {
        "create": _cmd_create,
        "list": _cmd_list,
        "show": _cmd_show,
        "release": _cmd_release,
        "prune-branches": _cmd_prune_branches,
        "show-capture": _cmd_show_capture,
    }
    if action in handlers:
        return handlers[action](args)

    print("Usage: gaia worktree <create|list|show|release|prune-branches|show-capture>",
          file=sys.stderr)
    return 0
