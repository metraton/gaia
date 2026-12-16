"""
gaia brief -- Manage briefs (and their plans) in the Gaia DB substrate.

All mutating operations write only to the Gaia database (``gaia.db``);
nothing under ``.claude/project-context/briefs/`` is ever created or modified
by this CLI. The database is the single source of truth.

Subcommands:
    gaia brief new <name>                 Create a new brief (opens $EDITOR)
    gaia brief new --headless --title=... Create a new brief from flags (no EDITOR,
                                          DB-only)
    gaia brief edit <name>                Edit an existing brief in $EDITOR
    gaia brief show <name> [--json]       Print brief as markdown
    gaia brief list [--status=...]        List briefs in the workspace
                  [--format=table|count|json]
    gaia brief close <name>               Close the brief and its active plan: syncs each
                                          pending AC that computes done, runs
                                          verify_brief, and closes only when it finds
                                          no inconsistencies (exit 2 otherwise)
    gaia brief retire <name> --reason=... Archive an overtaken brief, closing its plan
                  [--descope-open]        (first skip open tasks, descope open ACs)
    gaia brief set-status <name> <status> Validated state-machine transition
    gaia brief set-project <name> <project> Tag a brief so it moves with its project
                                          (DB-only)
    gaia brief deps <name> [--json]       Print dependency graph
    gaia brief search <query> [--limit N] FTS5 search over objective/context/approach
    gaia brief delete <name> [--yes]      Hard-delete a brief from the DB
                  [--json]                (cascades to ACs, milestones, deps)
    gaia brief verify <name> [--json]     Report inconsistencies (exit 2 when found)
    gaia brief history <name> [--json]    List the brief's recorded events
    gaia brief milestone <add|remove>     Manage the brief's milestones
    gaia brief decision <add|list>        Record or list the brief's decisions
    gaia brief ac <add|edit|remove>       Manage the brief's acceptance criteria
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Ensure the gaia package (repo root) is importable regardless of cwd.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _read_content_file(path_str: str) -> str:
    """Read content text from a file path or stdin.

    Pass ``"-"`` to read from ``sys.stdin`` until EOF (utf-8).
    Pass any other path string to read that file (utf-8).
    Raises ``FileNotFoundError`` for missing paths (caller converts to _err).
    """
    if path_str == "-":
        return sys.stdin.read()
    return Path(path_str).read_text(encoding="utf-8")


def _resolve_field(inline_val, file_val, field_name):
    """Return the effective value for a --X / --X-file mutex pair.

    ``file_val`` of None means --X-file was not given; ``inline_val`` passes
    through unchanged in that case (including None, meaning neither was
    given). Raises ValueError (caller converts to _err) on a missing/unreadable
    file.
    """
    if file_val is None:
        return inline_val
    try:
        return _read_content_file(file_val)
    except FileNotFoundError:
        raise ValueError(f"--{field_name}-file: file not found: {file_val}")
    except OSError as exc:
        raise ValueError(f"--{field_name}-file: cannot read '{file_val}': {exc}")


def _resolve_workspace(explicit: str | None) -> str:
    from gaia.project import cli_workspace
    return cli_workspace(explicit)


_BRIEF_TEMPLATE = """\
---
status: draft
surface_type: cli
acceptance_criteria: []
---

# {name}

## Objective


## Context


## Approach


## Out of Scope


"""


def _slugify(title: str) -> str:
    """Derive a URL/filename-safe slug from a brief title.

    Lowercases, replaces non-alphanumeric runs with single hyphens, strips
    leading/trailing hyphens. Empty result raises ValueError so callers fail
    loudly instead of silently inserting a blank-named row.
    """
    import re as _re
    s = (title or "").strip().lower()
    s = _re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")
    if not s:
        raise ValueError("cannot derive slug from empty/symbolic title")
    return s


def _open_in_editor(initial_text: str) -> str:
    """Write initial_text to a temp .md file, open $EDITOR, return result."""
    editor = os.environ.get("EDITOR") or "vi"
    fd, path = tempfile.mkstemp(suffix=".md", prefix="gaia-brief-", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(initial_text)
        subprocess.call([editor, path])
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _err(msg: str, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"error": msg}))
    else:
        print(f"Error: {msg}", file=sys.stderr)
    return 1


def _cmd_new(args) -> int:
    from gaia.briefs import (
        parse_brief_markdown,
        upsert_brief,
        get_brief,
        VALID_STATUSES,
    )
    workspace = _resolve_workspace(getattr(args, "workspace", None))

    # Advisory only (stderr): without --workspace the brief lands in the resolved
    # workspace, which from inside a sub-repo may not be the one intended.
    if not getattr(args, "workspace", None):
        print(
            f"Warning: creating brief in workspace '{workspace}' "
            f"(no --workspace given). Pass --workspace=<name> if that was not "
            f"intended.",
            file=sys.stderr,
        )

    headless = getattr(args, "headless", False)
    as_json = getattr(args, "json", False)

    project_identity = None
    if getattr(args, "project", None):
        from gaia.store.writer import resolve_project_ref
        try:
            project_identity = resolve_project_ref(workspace, args.project)
        except ValueError as exc:
            return _err(str(exc), as_json=as_json)

    if headless:
        # DB-only flow: no $EDITOR, no filesystem, slug derived from --title.
        title = getattr(args, "title", None)
        if not title:
            return _err("--title is required with --headless", as_json=as_json)
        try:
            name = _slugify(title)
        except ValueError as exc:
            return _err(str(exc), as_json=as_json)

        status = getattr(args, "status", None) or "draft"
        if status not in VALID_STATUSES:
            return _err(
                f"invalid status '{status}'; must be one of {list(VALID_STATUSES)}",
                as_json=as_json,
            )

        existing = get_brief(workspace, name)
        if existing is not None:
            return _err(
                f"brief '{name}' already exists in workspace '{workspace}'",
                as_json=as_json,
            )

        try:
            objective = _resolve_field(
                getattr(args, "objective", None),
                getattr(args, "objective_file", None), "objective"
            )
            context_val = _resolve_field(
                getattr(args, "context", None),
                getattr(args, "context_file", None), "context"
            )
            approach = _resolve_field(
                getattr(args, "approach", None),
                getattr(args, "approach_file", None), "approach"
            )
            out_of_scope = _resolve_field(
                getattr(args, "out_of_scope", None),
                getattr(args, "out_of_scope_file", None), "out-of-scope"
            )
        except ValueError as exc:
            return _err(str(exc), as_json=as_json)

        fields = {
            "title": title,
            "status": status,
            "surface_type": getattr(args, "surface_type", None),
            "objective": objective,
            "context": context_val,
            "approach": approach,
            "out_of_scope": out_of_scope,
            "project": project_identity,
        }
        # Strip None values so DEFAULTs in upsert_brief / NULL columns stay clean.
        fields = {k: v for k, v in fields.items() if v is not None}

        try:
            res = upsert_brief(workspace, name, fields)
        except PermissionError as exc:
            return _err(f"forbidden: {exc}", as_json=as_json)
        brief = get_brief(workspace, name)

        if as_json:
            out = {k: v for k, v in (brief or {}).items() if k != "id"}
            out["_action"] = "created"
            print(json.dumps(out, indent=2, default=str))
        else:
            print(f"Created brief '{name}' (id={res['brief_id']}, "
                  f"status={status}, title={title!r})")
        return 0

    # Interactive flow (legacy): requires positional <name> and opens $EDITOR.
    name = getattr(args, "name", None)
    if not name:
        return _err("name is required (or use --headless --title=...)",
                    as_json=as_json)

    existing = get_brief(workspace, name)
    if existing is not None:
        return _err(f"brief '{name}' already exists in workspace '{workspace}'",
                    as_json=as_json)

    template = _BRIEF_TEMPLATE.format(name=name)
    text = _open_in_editor(template)
    if not text.strip():
        return _err("editor returned empty content; aborted", as_json=as_json)
    try:
        parsed = parse_brief_markdown(text)
    except Exception as exc:
        return _err(f"failed to parse brief: {exc}", as_json=as_json)

    if project_identity:
        parsed["project"] = project_identity
    try:
        res = upsert_brief(workspace, name, parsed)
    except PermissionError as exc:
        return _err(f"forbidden: {exc}", as_json=as_json)
    print(f"Created brief '{name}' (id={res['brief_id']}, "
          f"acs={res['acs']}, milestones={res['milestones']})")
    return 0


def _cmd_set_status(args) -> int:
    """Validated state-machine transition. DB-only (no filesystem touch)."""
    from gaia.briefs import set_status_brief
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    new_status = args.new_status
    as_json = getattr(args, "json", False)

    try:
        res = set_status_brief(workspace, name, new_status)
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)

    if as_json:
        print(json.dumps(res, indent=2, default=str))
    else:
        if res.get("action") == "noop":
            print(f"Brief '{name}' already at status '{new_status}' (noop)")
        else:
            print(f"Brief '{name}': {res['old_status']} -> {res['new_status']}")
    return 0


def _cmd_set_project(args) -> int:
    """Tag an existing brief with the project it is for, so it moves with that project."""
    from gaia.briefs import set_brief_project
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    as_json = getattr(args, "json", False)
    clear = getattr(args, "clear", False)
    if clear == (args.project is not None):
        return _err("give a PROJECT or --clear, not both", as_json=as_json)
    try:
        res = set_brief_project(
            workspace, args.name, args.project,
            force=getattr(args, "force", False), dry_run=args.dry_run,
        )
    except (ValueError, PermissionError) as exc:
        return _err(str(exc), as_json=as_json)
    if as_json:
        print(json.dumps(res, indent=2, default=str))
    elif clear:
        verb = "would be" if args.dry_run else "is"
        print(f"Brief '{args.name}' in '{workspace}' {verb} a workspace-level brief "
              f"(was {res['previous']})")
    else:
        verb = "would belong" if args.dry_run else "belongs"
        print(f"Brief '{args.name}' in '{workspace}' {verb} to project {res['project']}")
    return 0


def _cmd_edit(args) -> int:
    """Edit a brief either interactively ($EDITOR) or via DB-only field patch.

    Headless flow (``--headless --field=... --content="..." [--append]``):
    skips ``$EDITOR`` and the markdown round-trip; instead, writes a single
    column on the brief row using
    :func:`gaia.store.writer.update_brief_field`. The append flag concatenates
    with ``\\n\\n`` separator when the field already has content.

    ``--content-file PATH`` (mutex with ``--content``) reads the content from
    a file.  Use ``-`` to read from stdin.  This is the recommended approach
    for bodies containing angle brackets, nested quotes, or code blocks that
    break shell quoting.

    Interactive flow: opens the brief markdown in ``$EDITOR``; the caller
    saves the file and the parsed result is upserted.
    """
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    as_json = getattr(args, "json", False)

    headless = getattr(args, "headless", False)
    if headless:
        from gaia.store.writer import update_brief_field

        field = getattr(args, "field", None)
        content = getattr(args, "content", None)
        content_file = getattr(args, "content_file", None)
        append = getattr(args, "append", False)

        if not field:
            return _err("--field is required with --headless", as_json=as_json)

        if content_file is not None:
            try:
                content = _read_content_file(content_file)
            except FileNotFoundError:
                return _err(
                    f"--content-file: file not found: {content_file}", as_json=as_json
                )
            except OSError as exc:
                return _err(
                    f"--content-file: cannot read '{content_file}': {exc}",
                    as_json=as_json,
                )

        if content is None or content == "":
            return _err(
                "--content or --content-file is required with --headless",
                as_json=as_json,
            )

        try:
            res = update_brief_field(workspace, name, field, content,
                                     append=append)
        except ValueError as exc:
            return _err(str(exc), as_json=as_json)

        if as_json:
            print(json.dumps(res, indent=2, default=str))
        else:
            print(f"Updated brief '{name}' field={field} action={res['action']}")
        return 0

    from gaia.briefs import (
        parse_brief_markdown,
        serialize_brief_to_markdown,
        upsert_brief,
        get_brief,
    )

    brief = get_brief(workspace, name)
    if brief is None:
        return _err(f"brief '{name}' not found in workspace '{workspace}'")

    initial = serialize_brief_to_markdown(brief)
    text = _open_in_editor(initial)
    if not text.strip():
        return _err("editor returned empty content; aborted")
    try:
        parsed = parse_brief_markdown(text)
    except Exception as exc:
        return _err(f"failed to parse edited brief: {exc}")

    res = upsert_brief(workspace, name, parsed)
    print(f"Updated brief '{name}' (id={res['brief_id']}, "
          f"acs={res['acs']}, milestones={res['milestones']})")
    return 0


def _cmd_show(args) -> int:
    from gaia.briefs import (
        get_brief,
        get_brief_by_id,
        find_brief_workspaces,
        serialize_brief_to_markdown,
    )
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    as_json = getattr(args, "json", False)

    # When the argument is all-digits, resolve by numeric id first.
    if name.isdigit():
        brief = get_brief_by_id(int(name))
        if brief is not None:
            if as_json:
                out = {k: v for k, v in brief.items() if k != "id"}
                print(json.dumps(out, indent=2, default=str))
                return 0
            print(serialize_brief_to_markdown(brief))
            return 0
        # Numeric id not found -- fall through to the slug path so that a
        # name that happens to look like a number still gets a useful error.

    brief = get_brief(workspace, name)
    if brief is None:
        # Cross-workspace hint instead of bare "not found".
        other_workspaces = find_brief_workspaces(name)
        if other_workspaces:
            hint = ", ".join(repr(w) for w in other_workspaces)
            msg = (
                f"brief '{name}' not found in workspace '{workspace}', "
                f"but exists in: {hint} -- use --workspace=<workspace> to show it"
            )
        else:
            msg = f"brief '{name}' not found in workspace '{workspace}'"
        return _err(msg, as_json=as_json)

    from gaia.briefs.store import derive_brief_state

    derived = derive_brief_state(workspace, name)
    if as_json:
        # Drop internal SQL columns for cleanliness
        out = {k: v for k, v in brief.items() if k != "id"}
        out["derived"] = derived
        print(json.dumps(out, indent=2, default=str))
        return 0

    print(serialize_brief_to_markdown(brief, derived), end="")
    print(_render_task_states(derived["tasks"]), end="")
    print(_render_decisions(brief.get("decisions") or {}), end="")
    print(f"\nReady to close: {'yes' if derived['ready_to_close'] else 'no'}")
    return 0


def _render_task_states(tasks: list[dict]) -> str:
    """Render each task's computed state: done, skipped, blocked, stale verdicts."""
    if not tasks:
        return ""
    parts = ["## Tasks", ""]
    for t in tasks:
        if t["done"]:
            label = "done"
        elif t["status"] == "skipped":
            label = "skipped"
        elif t["blocked"]:
            label = "blocked by " + ", ".join(f"T{o}" for o in t["blocked_by"])
        else:
            label = "not done"
        if t["stale_gate_ids"]:
            gates = ", ".join(str(g) for g in t["stale_gate_ids"])
            label += f", stale verdict on gate {gates}"
        parts.append(f"- T{t['order_num']}: {label}")
    return "\n".join(parts) + "\n\n"


def _render_decisions(decisions: dict) -> str:
    """Render current decisions apart from the superseded ones they replaced."""
    current = decisions.get("current") or []
    superseded = decisions.get("superseded") or []
    if not current and not superseded:
        return ""

    def line(d: dict) -> str:
        text = f"- D{d['id']}: {d['decision']}"
        if d.get("rationale"):
            text += f" -- {d['rationale']}"
        if d.get("supersedes_id"):
            text += f" (replaces D{d['supersedes_id']})"
        if d.get("superseded_by"):
            text += f" (replaced by D{d['superseded_by']})"
        return text

    parts = ["", "## Decisions", "", "### Current", ""]
    parts += [line(d) for d in current] or ["(none)"]
    if superseded:
        parts += ["", "### Superseded", ""] + [line(d) for d in superseded]
    return "\n".join(parts) + "\n"


def _cmd_decision(args) -> int:
    """`gaia brief decision <add|list>` -- the brief's own decisions field."""
    from gaia.briefs import get_brief
    from gaia.briefs.store import add_decision
    from gaia.state.permissions import ContentWriteForbidden

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    as_json = getattr(args, "json", False)
    sub = getattr(args, "decision_action", None)
    try:
        if sub == "add":
            row = add_decision(workspace, args.brief, args.text,
                               rationale=args.rationale, supersedes=args.supersedes)
            if as_json:
                print(json.dumps(row, indent=2, default=str))
            else:
                replaced = (f" (replaces D{row['supersedes_id']})"
                            if row["supersedes_id"] else "")
                print(f"Decision D{row['id']} recorded on '{args.brief}'{replaced}")
            return 0
        if sub == "list":
            brief = get_brief(workspace, args.brief)
            if brief is None:
                return _err(f"brief '{args.brief}' not found in workspace "
                            f"'{workspace}'", as_json=as_json)
            if as_json:
                print(json.dumps(brief["decisions"], indent=2, default=str))
            else:
                print(_render_decisions(brief["decisions"]).lstrip("\n")
                      or "No decisions recorded.")
            return 0
    except ContentWriteForbidden as exc:
        return _err(f"forbidden: {exc}", as_json=as_json)
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)
    return _err("usage: gaia brief decision <add|list>", as_json=as_json)


def _cmd_list(args) -> int:
    from gaia.briefs import list_briefs
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    status = getattr(args, "status", None)
    fmt = getattr(args, "format", None) or "table"
    if getattr(args, "json", False):
        fmt = "json"

    briefs = list_briefs(workspace, status=status)

    if fmt == "count":
        print(len(briefs))
        return 0
    if fmt == "json":
        print(json.dumps(briefs, indent=2, default=str))
        return 0

    # table
    if not briefs:
        print("(no briefs)")
        return 0
    name_w = max(4, max(len(b["name"]) for b in briefs))
    status_w = max(6, max(len((b["status"] or "")) for b in briefs))
    title_w = max(5, max(len((b.get("title") or "")) for b in briefs))
    print(f"{'NAME':<{name_w}}  {'STATUS':<{status_w}}  {'TITLE':<{title_w}}")
    print("-" * (name_w + status_w + title_w + 4))
    for b in briefs:
        print(f"{b['name']:<{name_w}}  {(b['status'] or ''):<{status_w}}  "
              f"{(b.get('title') or ''):<{title_w}}")
    return 0


def _cmd_close(args) -> int:
    from gaia.briefs.store import close_brief_verified
    from gaia.state.permissions import StateTransitionForbidden
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    try:
        result = close_brief_verified(workspace, name)
    except (ValueError, StateTransitionForbidden) as exc:
        return _err(str(exc))
    for ac_id in result["synced"]:
        print(f"Synced AC '{ac_id}' to done (computed from its tasks and evidence)")
    if result["closed"]:
        plan_note = " and its plan" if result["plan_old_status"] else "; no plan to close"
        print(f"Closed brief '{name}'{plan_note}")
        return 0
    for issue in result["inconsistencies"]:
        print(f"[{issue['kind']}] {issue['detail']}", file=sys.stderr)
    print(f"Brief '{name}' not closed: resolve the inconsistencies above", file=sys.stderr)
    return 2


def _cmd_retire(args) -> int:
    from gaia.briefs.store import retire_brief
    from gaia.state.permissions import StateTransitionForbidden
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    as_json = getattr(args, "json", False)
    try:
        result = retire_brief(workspace, name, args.reason,
                              descope_open=getattr(args, "descope_open", False))
    except (ValueError, StateTransitionForbidden) as exc:
        return _err(str(exc), as_json=as_json)
    if as_json:
        print(json.dumps({"brief": name, "workspace": workspace, **result}, indent=2))
        return 0 if result["retired"] else 2
    if result["resumed_plan_pause"] is not None:
        print(f"Resumed the plan (was paused: {result['resumed_plan_pause']})")
    if result["skipped_tasks"]:
        print("Skipped tasks " + ", ".join(f"T{o}" for o in result["skipped_tasks"]))
    if result["descoped_acs"]:
        print("Descoped ACs " + ", ".join(result["descoped_acs"]))
    for ac_id in result["synced"]:
        print(f"Synced AC '{ac_id}' to done (computed from its tasks and evidence)")
    if result["retired"]:
        plan = result["plan_old_status"]
        if plan is None:
            plan_note = ", no plan to close"
        elif plan != "closed":
            plan_note = f", plan {plan} -> closed"
        else:
            plan_note = ""
        print(f"Retired brief '{name}': {result['old_status']} -> archived{plan_note}; "
              f"reason recorded as decision D{result['decision_id']}")
        return 0
    for blocker in result["blockers"]:
        print(f"[retire_blocked] {blocker}", file=sys.stderr)
    print(f"Brief '{name}' not retired: settle what blocks it above", file=sys.stderr)
    return 2


def _cmd_deps(args) -> int:
    from gaia.briefs import get_dependencies, get_brief
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name

    if get_brief(workspace, name) is None:
        return _err(f"brief '{name}' not found in workspace '{workspace}'",
                    as_json=getattr(args, "json", False))

    deps = get_dependencies(workspace, name)

    if getattr(args, "json", False):
        print(json.dumps({"brief": name, "dependencies": deps}, indent=2))
        return 0

    if not deps:
        print(f"{name}: no dependencies")
        return 0
    print(f"{name}")
    for d in deps:
        indent = "  " * d["depth"]
        print(f"{indent}-> {d['name']}")
    return 0


def _cmd_search(args) -> int:
    from gaia.briefs import search_briefs
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    query = args.query
    limit = getattr(args, "limit", 10)

    results = search_briefs(workspace, query, limit=limit)

    if getattr(args, "json", False):
        print(json.dumps({"query": query, "results": results}, indent=2))
        return 0

    if not results:
        print(f"(no matches for '{query}')")
        return 0
    for r in results:
        print(f"[{r['rank']:.4f}] {r['name']} -- {r.get('title') or '(no title)'}")
        if r.get("snippet"):
            print(f"   {r['snippet']}")
    return 0


def _cmd_delete(args) -> int:
    """Hard-delete a brief from the DB (DB-only, no filesystem touch).

    The row in ``briefs`` is removed and FK CASCADE wipes acceptance_criteria,
    milestones, brief_dependencies, plans, plan_tasks, and the FTS5 mirror.
    The data is unrecoverable from the DB after commit. To retire a brief
    without purging it, use ``gaia brief retire <name> --reason <why>``.
    """
    from gaia.briefs import get_brief, delete_brief
    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    as_json = getattr(args, "json", False)
    skip_confirm = getattr(args, "yes", False)

    brief = get_brief(workspace, name)
    if brief is None:
        return _err(
            f"brief '{name}' not found in workspace '{workspace}'",
            as_json=as_json,
        )

    if not skip_confirm:
        status = brief.get("status") or "?"
        prompt = f"Delete brief '{name}' (status={status})? [y/N] "
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            if as_json:
                print(json.dumps({"deleted": False, "name": name,
                                  "reason": "aborted by user"}))
            else:
                print(f"Aborted; brief '{name}' was not deleted.")
            return 0

    deleted = delete_brief(workspace, name)
    if not deleted:
        # Race-condition guard: the brief existed at the get_brief call but
        # someone else removed it before our DELETE landed.
        return _err(
            f"brief '{name}' could not be deleted (already gone?)",
            as_json=as_json,
        )

    if as_json:
        print(json.dumps({
            "deleted": True,
            "name": name,
            "workspace": workspace,
            "previous_status": brief.get("status"),
        }, indent=2, default=str))
    else:
        print(f"Deleted brief '{name}' (workspace='{workspace}', "
              f"previous_status={brief.get('status')!r})")
    return 0


def register(subparsers) -> None:
    """Register the `brief` subcommand with the root parser."""
    brief_parser = subparsers.add_parser(
        "brief",
        help="Manage briefs (DB-canonical)",
        description=(
            "Create, edit, list, and transition briefs stored in "
            "~/.gaia/gaia.db. All writes are DB-only."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    brief_parser.add_argument(
        "--workspace", metavar="W", default=None,
        help="Workspace identity. Default: gaia.project.cli_workspace() (env, then the project containing the cwd, else 'global'); a brief named here is looked up in the other workspaces when the resolved one lacks it.",
    )

    actions = brief_parser.add_subparsers(dest="brief_action", metavar="<action>")

    # -- new ----------------------------------------------------------------
    new_p = actions.add_parser(
        "new",
        help="Create a brief",
        description="Create a new brief. Opens $EDITOR unless --headless.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia brief new my-feature\n"
               "  gaia brief new --headless --title='My Feature' "
               "--objective='...'\n",
    )
    new_p.add_argument("name", nargs="?", default=None,
                       help="Brief slug. Optional with --headless.")
    new_p.add_argument("--workspace", default=None,
                       help="Workspace identity.")
    new_p.add_argument("--project", default=None, metavar="NAME",
                       help="Project of the workspace the brief is for; it moves "
                            "with the project. Default: a workspace-level brief.")
    new_p.add_argument("--headless", action="store_true", default=False,
                       help="Build from flags. bool. Default: false.")
    new_p.add_argument("--title", default=None,
                       help="Title. Required with --headless.")
    new_p.add_argument("--objective", default=None,
                       help="Objective section. str.")
    new_p.add_argument(
        "--objective-file", dest="objective_file", default=None, metavar="PATH",
        help=(
            "Read --objective from PATH. Use '-' to read from stdin. "
            "Useful for content containing angle brackets, code blocks, or "
            "nested quotes that break shell quoting."
        ),
    )
    new_p.add_argument("--context", default=None,
                       help="Context section. str.")
    new_p.add_argument(
        "--context-file", dest="context_file", default=None, metavar="PATH",
        help=(
            "Read --context from PATH. Use '-' to read from stdin."
        ),
    )
    new_p.add_argument("--approach", default=None,
                       help="Approach section. str.")
    new_p.add_argument(
        "--approach-file", dest="approach_file", default=None, metavar="PATH",
        help=(
            "Read --approach from PATH. Use '-' to read from stdin."
        ),
    )
    new_p.add_argument("--out-of-scope", dest="out_of_scope", default=None,
                       help="Out-of-scope section. str.")
    new_p.add_argument(
        "--out-of-scope-file", dest="out_of_scope_file", default=None,
        metavar="PATH",
        help=(
            "Read --out-of-scope from PATH. Use '-' to read from stdin."
        ),
    )
    new_p.add_argument("--status", default=None,
                       choices=("draft", "open", "in-progress", "closed", "archived"),
                       help="Initial status. Default: draft.")
    new_p.add_argument("--surface-type", dest="surface_type", default=None,
                       choices=("ui", "api", "job", "cli"),
                       help="Surface type the brief targets. One of ui|api|job|cli.")
    new_p.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON. bool.")

    # -- edit ---------------------------------------------------------------
    edit_p = actions.add_parser(
        "edit",
        help="Edit a brief",
        description=(
            "Edit a brief. Opens $EDITOR; with --headless patches a single "
            "column via --field/--content."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  gaia brief edit my-feature\n"
               "  gaia brief edit my-feature --headless --field=objective "
               "--content='...'\n",
    )
    edit_p.add_argument("name", help="Brief slug.")
    edit_p.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity.")
    edit_p.add_argument("--headless", action="store_true", default=False,
                        help="Patch via flags. bool. Default: false.")
    edit_p.add_argument(
        "--field", default=None,
        choices=("objective", "context", "approach", "out_of_scope",
                 "description", "title", "surface_type"),
        help="Column to patch. Required with --headless. surface_type accepts "
             "ui|api|job|cli.",
    )
    _edit_content_group = edit_p.add_mutually_exclusive_group()
    _edit_content_group.add_argument(
        "--content", default=None,
        help="New value for --field. Required with --headless (or --content-file).",
    )
    _edit_content_group.add_argument(
        "--content-file", dest="content_file", default=None, metavar="PATH",
        help=(
            "Read --content from PATH. Use '-' to read from stdin. "
            "Mutex with --content. Recommended for bodies containing angle "
            "brackets, code blocks, or nested quotes that break shell quoting."
        ),
    )
    edit_p.add_argument("--append", action="store_true", default=False,
                        help="Append (separator '\\n\\n') instead of overwrite. "
                             "bool. Default: false.")
    edit_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON. bool.")

    # -- show ---------------------------------------------------------------
    show_p = actions.add_parser(
        "show",
        help="Print a brief as markdown",
        description="Print the brief as markdown.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia brief show my-feature\n",
    )
    show_p.add_argument("name", help="Brief slug.")
    show_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON. bool.")
    show_p.add_argument("--workspace", default=None,
                        help="Workspace identity.")

    # -- list ---------------------------------------------------------------
    list_p = actions.add_parser(
        "list",
        help="List briefs",
        description="List briefs in the workspace, optionally filtered.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia brief list --status=open\n",
    )
    list_p.add_argument("--status", default=None,
                        help="Filter by status. str.")
    list_p.add_argument("--format", default="table",
                        choices=("table", "count", "json"),
                        help="Output shape. Default: table.")
    list_p.add_argument("--json", action="store_true", default=False,
                        help="Alias for --format=json.")
    list_p.add_argument("--workspace", default=None,
                        help="Workspace identity.")

    # -- close --------------------------------------------------------------
    close_p = actions.add_parser(
        "close",
        help="Close a finished brief and its active plan if verify passes",
        description=(
            "Sync each pending AC that computes done, run verify_brief against "
            "the closed state, and close the brief and its active plan only if "
            "it finds no inconsistencies (exit 2 otherwise, nothing closed). "
            "Curator only. A flagged AC is settled by its owning agent: done "
            "on positive evidence, or descoped. A brief whose work was "
            "overtaken or abandoned is not closed but retired: 'gaia brief "
            "retire <name> --reason <why>'."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia brief close <name>\n  gaia brief close my-feature --workspace=me\n",
    )
    close_p.add_argument("name", help="Brief slug.")
    close_p.add_argument("--workspace", default=None,
                         help="Workspace identity.")

    retire_p = actions.add_parser(
        "retire",
        help="Archive a brief whose work was overtaken or abandoned, with a reason",
        description=(
            "Archive a draft, open or in-progress brief whose work will not be "
            "finished -- overtaken by other work or abandoned -- and close its "
            "plan. It needs no completion handoff, because nothing was "
            "completed: the reason is recorded as a brief decision instead. A "
            "pending AC that computes done is synced to done; it refuses (exit "
            "2, nothing written) while a task is not done or skipped, another AC "
            "is not done or descoped, or the plan is paused, and names each "
            "blocker. With --descope-open those are settled in the same "
            "transaction instead: a paused plan is resumed, every open task "
            "skipped and every open AC that does not compute done descoped, "
            "each recorded as a brief decision with the reason. Curator only. "
            "A finished brief is closed with 'gaia brief close', which verifies."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia brief retire my-feature --reason 'superseded by the app team's suite'\n"
            "  gaia brief retire my-feature --descope-open --reason 'overtaken by 5.8.0'\n"
            "  gaia brief retire my-feature --reason 'dropped by the user' --workspace=me --json\n"
        ),
    )
    retire_p.add_argument("name", help="Brief slug.")
    retire_p.add_argument("--reason", required=True,
                          help="Why the work is not finished; stored as a brief decision.")
    retire_p.add_argument("--descope-open", dest="descope_open", action="store_true",
                          default=False,
                          help="Skip the open tasks, descope the open ACs and resume a "
                               "paused plan before retiring, each recorded with the reason.")
    retire_p.add_argument("--workspace", default=None, help="Workspace identity.")
    retire_p.add_argument("--json", action="store_true", default=False,
                          help="Emit JSON. bool.")

    # -- set-project --------------------------------------------------------
    setproject_p = actions.add_parser(
        "set-project",
        help="Tag a brief with the project it is for",
        description="Tag an existing brief with a project: a project name of its "
                    "workspace, or the identity of a project in any workspace, so the "
                    "tag works before or after the project moves. Tagged with a project "
                    "of its own workspace, the brief moves with it (gaia project move). "
                    "A brief tagged with another project is retagged only with --force; "
                    "--clear makes it a workspace-level brief again.",
        epilog="Examples:\n  gaia brief set-project my-feature gaia --workspace=ws --dry-run\n"
               "  gaia brief set-project my-feature github.com/metraton/gaia --workspace=ws\n"
               "  gaia brief set-project my-feature other-repo --force\n"
               "  gaia brief set-project my-feature --clear\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    setproject_p.add_argument("name", help="Brief slug.")
    setproject_p.add_argument("project", nargs="?", default=None,
                              help="Project name in the brief's workspace, or a project "
                                   "identity in any workspace.")
    setproject_p.add_argument("--clear", action="store_true", default=False,
                              help="Remove the project tag.")
    setproject_p.add_argument("--force", action="store_true", default=False,
                              help="Retag a brief already tagged with another project.")
    setproject_p.add_argument("--workspace", default=None, help="Workspace identity.")
    setproject_p.add_argument("--dry-run", dest="dry_run", action="store_true", default=False,
                              help="Report the project the brief would get, writing nothing.")
    setproject_p.add_argument("--json", action="store_true", default=False,
                              help="Emit JSON. bool.")

    # -- set-status ---------------------------------------------------------
    setstatus_p = actions.add_parser(
        "set-status",
        help="Transition brief status",
        description="State-machine transition (DB-only).",
    )
    setstatus_p.add_argument("name", help="Brief slug.")
    setstatus_p.add_argument(
        "new_status",
        choices=("draft", "open", "in-progress", "closed", "archived"),
        help="Target status.",
    )
    setstatus_p.add_argument("--workspace", default=None,
                             help="Workspace identity.")
    setstatus_p.add_argument("--json", action="store_true", default=False,
                             help="Emit JSON. bool.")

    # -- deps ---------------------------------------------------------------
    deps_p = actions.add_parser(
        "deps",
        help="Show dependency graph",
        description="Print the brief's dependency graph.",
    )
    deps_p.add_argument("name", help="Brief slug.")
    deps_p.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON. bool.")
    deps_p.add_argument("--workspace", default=None,
                        help="Workspace identity.")

    # -- search -------------------------------------------------------------
    search_p = actions.add_parser(
        "search",
        help="FTS5 search over briefs",
        description="Full-text search over objective/context/approach.",
    )
    search_p.add_argument("query", help="FTS5 query string.")
    search_p.add_argument("--limit", type=int, default=10,
                          help="Max results. int. Default: 10.")
    search_p.add_argument("--json", action="store_true", default=False,
                          help="Emit JSON. bool.")
    search_p.add_argument("--workspace", default=None,
                          help="Workspace identity.")

    # -- delete -------------------------------------------------------------
    delete_p = actions.add_parser(
        "delete",
        help="Hard-delete a brief",
        description="Hard-delete a brief and its ACs, milestones, deps.",
    )
    delete_p.add_argument("name", help="Brief slug.")
    delete_p.add_argument("--workspace", default=None,
                          help="Workspace identity.")
    delete_p.add_argument(
        "--yes", action="store_true", default=False,
        help="Skip confirm prompt. bool. Default: false.",
    )
    delete_p.add_argument(
        "--json", action="store_true", default=False,
        help="Emit JSON. bool.",
    )

    # -- verify ---------------------------------------------------------------
    verify_p = actions.add_parser(
        "verify",
        help="Run invariant checks against a brief",
        description=(
            "Detect inconsistencies between brief, plan, tasks, ACs, and "
            "milestones. Returns a structured report; exit code 0 means "
            "no inconsistencies, exit code 2 means inconsistencies found."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia brief verify my-brief\n"
            "  gaia brief verify my-brief --json\n"
        ),
    )
    verify_p.add_argument("name", metavar="NAME", help="Brief slug.")
    verify_p.add_argument("--workspace", default=None, metavar="W",
                          help="Workspace identity.")
    verify_p.add_argument("--json", action="store_true", default=False,
                          help="Emit JSON.")

    # -- milestone <add|remove> --------------------------------------------
    milestone_p = actions.add_parser(
        "milestone",
        help="Add or remove a milestone row (DB-only)",
        description="Manage milestones for a brief (milestones table).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia brief milestone add my-brief --name=M1 "
            "--description='...'\n"
            "  gaia brief milestone remove my-brief --name=M1\n"
        ),
    )
    m_actions = milestone_p.add_subparsers(
        dest="milestone_action", metavar="<add|remove>"
    )
    m_add = m_actions.add_parser("add", help="Add a milestone")
    m_add.add_argument("brief", help="Brief slug.")
    m_add.add_argument("--name", required=True, help="Milestone name (e.g. M1).")
    m_add.add_argument("--description", default=None, help="Milestone description.")
    m_add.add_argument("--order", type=int, default=None,
                       help="Order number. Auto-assigned (MAX+1) if omitted.")
    m_add.add_argument("--workspace", default=None, metavar="W",
                       help="Workspace identity.")
    m_add.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON.")
    m_rm = m_actions.add_parser("remove", help="Remove a milestone")
    m_rm.add_argument("brief", help="Brief slug.")
    m_rm.add_argument("--name", required=True, help="Milestone name to remove.")
    m_rm.add_argument("--workspace", default=None, metavar="W",
                      help="Workspace identity.")
    m_rm.add_argument("--json", action="store_true", default=False,
                      help="Emit JSON.")

    history_p = actions.add_parser(
        "history",
        help="Change history of a brief: AC edits, decisions, plan versions (read-only)",
        description=(
            "Lists brief_events oldest first: brief created/edited, AC added/edited/"
            "removed (with before/after in --json), decisions added, plan versions "
            "replaced. Recorded by database triggers since schema v58; rows marked "
            "(reconstructed) were inferred by the v58 migration from rows that "
            "already existed. NOT covered: AC edits made before v58 -- they left no "
            "trace in the database."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n  gaia brief history my-brief --workspace=century-inc --json\n",
    )
    history_p.add_argument("name", help="Brief slug.")
    history_p.add_argument("--workspace", default=None, metavar="W", help="Workspace identity.")
    history_p.add_argument("--json", action="store_true", default=False, help="Emit JSON.")

    # -- decision <add|list> ----------------------------------------------------
    decision_p = actions.add_parser(
        "decision",
        help="Record or list the brief's decisions (DB-only)",
        description=(
            "The brief's own decisions field. A new decision may name the one it "
            "replaces (--supersedes); `gaia brief show` lists current decisions "
            "apart from the superseded ones."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia brief decision add my-brief --text='store verdicts per gate'\n"
            "  gaia brief decision add my-brief --text='...' --supersedes=3 "
            "--rationale='the user chose staleness'\n"
            "  gaia brief decision list my-brief\n"
        ),
    )
    d_actions = decision_p.add_subparsers(dest="decision_action", metavar="<action>")
    d_add = d_actions.add_parser("add", help="Record a decision")
    d_add.add_argument("brief", help="Brief slug.")
    d_add.add_argument("--text", required=True, help="The decision.")
    d_add.add_argument("--rationale", default=None, help="Why it was taken.")
    d_add.add_argument("--supersedes", type=int, default=None, metavar="ID",
                       help="Id of the current decision this one replaces.")
    d_add.add_argument("--workspace", default=None, metavar="W",
                       help="Workspace identity.")
    d_add.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON.")
    d_list = d_actions.add_parser("list", help="List current and superseded decisions")
    d_list.add_argument("brief", help="Brief slug.")
    d_list.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity.")
    d_list.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON.")

    # -- ac <add|edit|remove> -------------------------------------------------
    ac_p = actions.add_parser(
        "ac",
        help="Add, edit, or remove an acceptance criterion (DB-only)",
        description="Manage acceptance criteria for a brief "
                    "(acceptance_criteria table).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  gaia brief ac add my-brief --id=AC-1 --description='...' "
            "--evidence-type=command\n"
            "  # After execution: gaia evidence add --brief my-brief "
            "--ac AC-1 --type command_output --artifact-file ~/.gaia/scratch/result.txt\n"
            "  gaia brief ac edit my-brief --id=AC-1 --description='...'\n"
            "  gaia brief ac edit my-brief --id=AC-1 "
            "--evidence-shape-file=~/.gaia/scratch/ac1-shape.txt\n"
            "  gaia brief ac remove my-brief --id=AC-1\n"
        ),
    )
    ac_actions = ac_p.add_subparsers(dest="ac_action", metavar="<add|edit|remove>")
    ac_add = ac_actions.add_parser("add", help="Add an acceptance criterion")
    ac_add.add_argument("brief", help="Brief slug.")
    ac_add.add_argument("--id", required=True, help="AC id (e.g. AC-1).")
    _ac_add_desc_group = ac_add.add_mutually_exclusive_group()
    _ac_add_desc_group.add_argument("--description", default=None,
                                    help="AC description.")
    _ac_add_desc_group.add_argument(
        "--description-file", dest="description_file", default=None, metavar="PATH",
        help="Read --description from PATH. Use '-' to read from stdin.",
    )
    ac_add.add_argument(
        "--evidence-type", dest="evidence_type", default=None,
        help="Evidence type (e.g. command, file, url, screenshot).",
    )
    _ac_add_shape_group = ac_add.add_mutually_exclusive_group()
    _ac_add_shape_group.add_argument(
        "--evidence-shape", dest="evidence_shape", default=None,
        help="Evidence shape hint (free-form string or JSON).",
    )
    _ac_add_shape_group.add_argument(
        "--evidence-shape-file", dest="evidence_shape_file", default=None,
        metavar="PATH",
        help=(
            "Read --evidence-shape from PATH. Use '-' to read from stdin. "
            "Recommended when the shape prose contains '<placeholder>' "
            "tokens or '; expect ...' clauses -- inlining that text as a "
            "shell argument can trip the command pre-execution security scan."
        ),
    )
    ac_add.add_argument(
        "--artifact", dest="artifact", default=None,
        help=(
            "Optional existing absolute blob path returned by `gaia evidence "
            "add`; repository-relative paths are rejected."
        ),
    )
    ac_add.add_argument("--workspace", default=None, metavar="W",
                        help="Workspace identity.")
    ac_add.add_argument("--json", action="store_true", default=False,
                        help="Emit JSON.")

    ac_edit = ac_actions.add_parser(
        "edit",
        help="Edit an existing acceptance criterion in place",
        description=(
            "Update fields of an existing AC IN PLACE (wraps "
            "gaia.briefs.store.update_ac) -- the AC's id and its position in "
            "the list are both preserved. Only specified fields are updated. "
            "Prefer this over 'remove' + 'add', which deletes the row and "
            "inserts a fresh one with a new id at the END of the list."
        ),
    )
    ac_edit.add_argument("brief", help="Brief slug.")
    ac_edit.add_argument("--id", required=True, help="AC id to edit.")
    _ac_edit_desc_group = ac_edit.add_mutually_exclusive_group()
    _ac_edit_desc_group.add_argument("--description", default=None,
                                     help="New AC description.")
    _ac_edit_desc_group.add_argument(
        "--description-file", dest="description_file", default=None, metavar="PATH",
        help="Read --description from PATH. Use '-' to read from stdin.",
    )
    ac_edit.add_argument(
        "--evidence-type", dest="evidence_type", default=None,
        help="New evidence type.",
    )
    _ac_edit_shape_group = ac_edit.add_mutually_exclusive_group()
    _ac_edit_shape_group.add_argument(
        "--evidence-shape", dest="evidence_shape", default=None,
        help="New evidence shape hint (free-form string or JSON).",
    )
    _ac_edit_shape_group.add_argument(
        "--evidence-shape-file", dest="evidence_shape_file", default=None,
        metavar="PATH",
        help=(
            "Read --evidence-shape from PATH. Use '-' to read from stdin. "
            "Recommended when the shape prose contains '<placeholder>' "
            "tokens or '; expect ...' clauses -- inlining that text as a "
            "shell argument can trip the command pre-execution security scan."
        ),
    )
    ac_edit.add_argument(
        "--artifact", dest="artifact", default=None,
        help=(
            "New existing absolute blob path returned by `gaia evidence "
            "add`; repository-relative paths are rejected."
        ),
    )
    ac_edit.add_argument("--workspace", default=None, metavar="W",
                         help="Workspace identity.")
    ac_edit.add_argument("--json", action="store_true", default=False,
                         help="Emit JSON.")

    ac_rm = ac_actions.add_parser("remove", help="Remove an acceptance criterion")
    ac_rm.add_argument("brief", help="Brief slug.")
    ac_rm.add_argument("--id", required=True, help="AC id to remove.")
    ac_rm.add_argument("--workspace", default=None, metavar="W",
                       help="Workspace identity.")
    ac_rm.add_argument("--json", action="store_true", default=False,
                       help="Emit JSON.")


def _cmd_verify(args) -> int:
    from gaia.briefs.store import verify_brief

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    name = args.name
    as_json = getattr(args, "json", False)

    try:
        result = verify_brief(workspace, name)
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)

    if as_json:
        print(json.dumps(result, indent=2, default=str))
    else:
        if result["pass"]:
            print(f"Brief '{name}': OK (no inconsistencies)")
        else:
            print(f"Brief '{name}': {len(result['inconsistencies'])} "
                  f"inconsistencies detected")
            for issue in result["inconsistencies"]:
                print(f"  - [{issue['kind']}] {issue['detail']}")

    return 0 if result["pass"] else 2


def _cmd_milestone(args) -> int:
    """Dispatch `gaia brief milestone <add|remove>` -- milestones table writes.

    Local planning bookkeeping (reversible, DB-only), covered by the
    ("gaia","brief") tier exemption -- no T3 approval. `remove` is a single-row
    delete (not whole-record destruction), so it stays exempt too.
    """
    from gaia.briefs import add_milestone, remove_milestone

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    as_json = getattr(args, "json", False)
    sub = getattr(args, "milestone_action", None)
    brief_name = getattr(args, "brief", None)
    m_name = getattr(args, "name", None)

    if sub not in ("add", "remove"):
        return _err("usage: gaia brief milestone <add|remove>", as_json=as_json)
    if not brief_name:
        return _err("brief slug is required", as_json=as_json)
    if not m_name:
        return _err("--name is required", as_json=as_json)

    try:
        if sub == "add":
            res = add_milestone(
                workspace, brief_name, m_name,
                description=getattr(args, "description", None),
                order_num=getattr(args, "order", None),
            )
        else:
            res = remove_milestone(workspace, brief_name, m_name)
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)
    except PermissionError as exc:
        return _err(str(exc), as_json=as_json)

    if as_json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(f"Milestone '{m_name}' {res['action']} in brief '{brief_name}'")
    return 0


def _cmd_ac(args) -> int:
    """Dispatch `gaia brief ac <add|edit|remove>` -- acceptance_criteria writes.

    Local planning bookkeeping (reversible, DB-only), covered by the
    ("gaia","brief") tier exemption -- no T3 approval. `remove` is a single-row
    delete, `edit` an in-place UPDATE, so both stay exempt.
    """
    from gaia.briefs import add_ac, remove_ac, update_ac

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    as_json = getattr(args, "json", False)
    sub = getattr(args, "ac_action", None)
    brief_name = getattr(args, "brief", None)
    ac_id = getattr(args, "id", None)

    if sub not in ("add", "edit", "remove"):
        return _err("usage: gaia brief ac <add|edit|remove>", as_json=as_json)
    if not brief_name:
        return _err("brief slug is required", as_json=as_json)
    if not ac_id:
        return _err("--id is required", as_json=as_json)

    try:
        description = _resolve_field(
            getattr(args, "description", None),
            getattr(args, "description_file", None), "description",
        )
        evidence_shape = _resolve_field(
            getattr(args, "evidence_shape", None),
            getattr(args, "evidence_shape_file", None), "evidence-shape",
        )
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)

    try:
        if sub in ("add", "edit"):
            artifact_path = getattr(args, "artifact", None)
            if artifact_path is not None:
                from gaia.evidence.fs import require_canonical_artifact_path
                artifact_path = require_canonical_artifact_path(artifact_path)
            if sub == "add":
                res = add_ac(
                    workspace, brief_name, ac_id,
                    description=description,
                    evidence_type=getattr(args, "evidence_type", None),
                    evidence_shape=evidence_shape,
                    artifact_path=artifact_path,
                )
            else:
                evidence_type = getattr(args, "evidence_type", None)
                if all(v is None for v in
                       [description, evidence_type, evidence_shape, artifact_path]):
                    return _err(
                        "at least one of --description/--description-file, "
                        "--evidence-type, --evidence-shape/--evidence-shape-file, "
                        "--artifact is required for edit",
                        as_json=as_json,
                    )
                res = update_ac(
                    workspace, brief_name, ac_id,
                    description=description,
                    evidence_type=evidence_type,
                    evidence_shape=evidence_shape,
                    artifact_path=artifact_path,
                )
        else:
            res = remove_ac(workspace, brief_name, ac_id)
    except ValueError as exc:
        return _err(str(exc), as_json=as_json)
    except PermissionError as exc:
        return _err(str(exc), as_json=as_json)

    if as_json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(f"AC '{ac_id}' {res['action']} in brief '{brief_name}'")
    return 0


def _cmd_history(args) -> int:
    from gaia.briefs import get_brief
    from gaia.store.writer import _connect

    workspace = _resolve_workspace(getattr(args, "workspace", None))
    as_json = getattr(args, "json", False)
    brief = get_brief(workspace, args.name)
    if brief is None:
        return _err(f"brief '{args.name}' not found in workspace '{workspace}'", as_json=as_json)
    con = _connect()
    try:
        cur = con.execute(
            "SELECT occurred_at, kind, subject, source, before, after FROM brief_events "
            "WHERE brief_id = ? ORDER BY occurred_at, id",
            (brief["id"],),
        )
        events = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]
    finally:
        con.close()
    if as_json:
        for event in events:
            for field in ("before", "after"):
                event[field] = json.loads(event[field]) if event[field] else None
        print(json.dumps({"brief": args.name, "workspace": workspace, "events": events},
                         indent=2, default=str))
        return 0
    if not events:
        print(f"no history recorded for brief '{args.name}'")
        return 0
    for event in events:
        mark = " (reconstructed)" if event["source"] == "reconstructed" else ""
        print(f"{event['occurred_at']}  {event['kind']:<22} {event['subject'] or ''}{mark}")
    return 0


def cmd_brief(args) -> int:
    """Dispatch handler for `gaia brief`."""
    action = getattr(args, "brief_action", None)
    handlers = {
        "history": _cmd_history,
        "new": _cmd_new,
        "edit": _cmd_edit,
        "show": _cmd_show,
        "list": _cmd_list,
        "close": _cmd_close,
        "retire": _cmd_retire,
        "set-status": _cmd_set_status,
        "set-project": _cmd_set_project,
        "deps": _cmd_deps,
        "search": _cmd_search,
        "delete": _cmd_delete,
        "verify": _cmd_verify,
        "milestone": _cmd_milestone,
        "decision": _cmd_decision,
        "ac": _cmd_ac,
    }
    if action in handlers:
        if action != "new":
            from cli._brief_scope import follow_brief

            named = getattr(args, "brief", None) or getattr(args, "name", None)
            ambiguity = follow_brief(args, named)
            if ambiguity:
                return _err(ambiguity, as_json=getattr(args, "json", False))
        return handlers[action](args)

    print(
        "Usage: gaia brief "
        "<new|edit|show|list|close|retire|set-status|set-project|deps|search|delete|verify|"
        "milestone|decision|ac>",
        file=sys.stderr,
    )
    return 0
