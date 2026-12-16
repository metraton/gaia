"""
gaia memory story -- narrate the lineage of a curated memory row.

``story`` resolves the graph of ``memory_links`` around a slug (BFS in both
directions, cycle-safe, depth-bounded) and fuses the ``memory_history`` of
every node in that lineage into ONE chronological timeline: approximate birth
(the first observable trace -- the `memory` table has no created_at), body
appends (char delta), body edits, status transitions, link creation, and
tombstones. It closes with a final-state table (name / class / status / role in
the tree).

Read-only (T0): every narrated datum comes from ``gaia.store.reader`` read
helpers, which open the substrate with ``PRAGMA query_only = ON``; the one
write is the seed row's deliberate-access counter. This module owns only the
CLI surface (argument wiring + narration render); the queries, the BFS, and the
timeline fusion live in ``gaia.store.reader`` so they are unit-testable without
the CLI.

Imported by ``bin/cli/memory.py``.
"""

from __future__ import annotations

# Repo-root import bootstrap so ``from gaia.store.reader import ...`` resolves
# regardless of cwd (the CLI is launched from many places).
import sys as _sys
from pathlib import Path as _Path
_REPO_ROOT = _Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_REPO_ROOT))

import json
import sys


def _err(msg: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)
    return 1


def _render_chain(chain: dict) -> list[str]:
    """The current value of the supersedes chain, then the chain oldest first with the head marked."""
    head = next(i for i in chain["items"] if i["head"])
    if chain["current"]:
        lines = [f"  Current: {head['name']}"]
    else:
        restore = chain["newest_live"] or "<a live row>"
        lines = [
            f"  Current: none -- the head {head['name']} is {head['retired']}, and nothing it "
            f"superseded is revived.",
            f"    A value is restored by a new row: gaia memory add ... --supersedes {restore}",
            f"  Head: {head['name']}",
        ]
    lines.append(f"    {head.get('description') or '(no description)'}")
    lines.append(f"    backing: {head.get('backing') or '(none named)'}")
    lines.append("")
    lines.append(f"  Chain ({len(chain['items'])} row(s), oldest first)")
    for item in chain["items"]:
        born = (item.get("created_at") or "(age unknown)")[:10]
        marks = [m for m in ("head" if item["head"] else "", item["retired"] or "") if m]
        mark = f"  <- {', '.join(marks)}" if marks else ""
        lines.append(f"    {born}  {item['name']}  {item.get('description') or ''}{mark}")
    lines.append("")
    return lines


def _render_story(story: dict, workspace: str) -> str:
    seed = story["seed"]
    lines: list[str] = []
    lines.append("")
    lines.append(f"  Story of memory '{seed}'  (workspace={workspace})")
    lines.append(
        f"  Lineage: {len(story['nodes'])} node(s), "
        f"{len(story['edges'])} edge(s)"
    )
    lines.append("")
    if story.get("chain"):
        lines.extend(_render_chain(story["chain"]))

    lines.append("  Lineage")
    for n in story["nodes"]:
        role = n.get("role") or "-"
        depth = n.get("depth")
        depth_s = f"depth {depth}" if depth is not None else "depth ?"
        lines.append(f"    - {n['name']}  [{role}, {depth_s}]")
    lines.append("")

    lines.append("  Timeline")
    if not story["timeline"]:
        lines.append("    (no recorded history or links)")
    else:
        for ev in story["timeline"]:
            ts = ev.get("ts") or "(undated)"
            node = ev.get("node") or ""
            approx = " ~" if ev.get("approximate") else ""
            lines.append(f"    {ts}{approx}  {node}: {ev.get('detail', '')}")
    lines.append("")

    lines.append("  Final state")
    name_w = max(4, max((len(f["name"]) for f in story["final_states"]),
                        default=4))
    header = (
        f"    {'NAME':<{name_w}}  {'CLASS':<7}  {'STATUS':<13}  ROLE"
    )
    lines.append(header)
    lines.append("    " + "-" * (name_w + 7 + 13 + 8 + 6))
    for f in story["final_states"]:
        cls = f.get("class") or "-"
        status = f.get("status") or "-"
        role = f.get("role") or "-"
        marker = "" if f.get("present", True) else "  (row gone)"
        lines.append(
            f"    {f['name']:<{name_w}}  {cls:<7}  {status:<13}  "
            f"{role}{marker}"
        )
    lines.append("")
    return "\n".join(lines)


def _cmd_story(args) -> int:
    """Handle ``gaia memory story <slug>``."""
    as_json = getattr(args, "json", False)
    slug = args.name
    from cli.memory import _flag_workspace_holding
    workspace = _flag_workspace_holding(args, slug)
    max_depth = int(getattr(args, "max_depth", None) or 5)

    try:
        from gaia.store.reader import build_memory_story, memory_supersedes_chain
        from gaia.store.writer import get_memory
    except ImportError as exc:
        return _err(f"gaia.store not importable: {exc}", as_json)

    # A hard-deleted row that is still a link endpoint stays reachable through
    # its lineage, so a miss means no live row and no trace at all.
    story = build_memory_story(workspace, slug, max_depth=max_depth)
    live = get_memory(workspace, slug)
    has_trace = (
        len(story["nodes"]) > 1
        or bool(story["timeline"])
        or any(f["present"] for f in story["final_states"])
    )
    if live is None and not has_trace:
        return _err(
            f"memory '{slug}' not found in workspace '{workspace}' "
            f"(no live row, no lineage, no history)",
            as_json,
        )

    story["chain"] = memory_supersedes_chain(workspace, slug)

    # Only the seed: the caller named it, while the rest of the lineage is
    # what the BFS found on its behalf.
    if live is not None:
        from cli.memory import _bump_memory_telemetry
        _bump_memory_telemetry(workspace, [slug], "deliberate")

    if as_json:
        print(json.dumps(story, indent=2, default=str))
        return 0

    print(_render_story(story, workspace))
    return 0


def add_story_subparser(actions, raw_formatter) -> None:
    """Register the ``story`` sub-action on the ``gaia memory`` subparsers."""
    story_p = actions.add_parser(
        "story",
        help="The current value of a row's supersedes chain, the chain, and its lineage",
        description=(
            "Opens with the current value of the supersedes chain through the "
            "slug, wherever in the chain the slug sits: the head (the row nothing "
            "supersedes), its description and backing, then every row of the "
            "chain oldest first with its created date and description, the head "
            "marked. A retired head (deleted, or archived as class log) revives "
            "nothing it superseded: Current says none and names the row a "
            "restoring `gaia memory add --supersedes` would replace. Then "
            "resolves the graph of memory_links around the slug (BFS both "
            "directions, cycle-safe, depth-bounded) and fuses the memory_history "
            "of every node into one chronological timeline: approximate birth, "
            "body appends/edits, status transitions, link creation, tombstones. "
            "Closes with a final-state table. Read-only (T0)."
        ),
        formatter_class=raw_formatter,
        epilog=(
            "Examples:\n"
            "  gaia memory story thread_handoff\n"
            "  gaia memory story decision_new --json\n"
            "  gaia memory story atom_x --max-depth=3\n"
        ),
    )
    story_p.add_argument("name", help="Curated memory slug (the lineage seed).")
    story_p.add_argument(
        "--max-depth", dest="max_depth", type=int, default=5, metavar="N",
        help="Max BFS hops over memory_links. int. Default: 5.",
    )
    story_p.add_argument(
        "--workspace", default=None, metavar="W",
        help="Workspace identity. Defaults to cwd-inferred.",
    )
    story_p.add_argument(
        "--json", action="store_true", default=False,
        help=(
            "Emit JSON {chain, nodes, edges, timeline, final_states}; chain is "
            "{head, head_workspace, current, newest_live, items}, each item "
            "{name, workspace, description, created_at, backing, kind, class, "
            "status, retired, head}. bool."
        ),
    )
    story_p.set_defaults(func=_cmd_story)
