"""Drift duty for the context and memory rows a turn finds wrong, and guarded auto-apply of its context corrections."""

from __future__ import annotations

import json
import re
import shlex
import sqlite3
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, List, Optional

WHAT_ROOTS = ("environment", "cluster", "context", "project", "namespace", "ctx")
WHAT_ABBREVIATIONS = frozenset({"env", "envs", "ns", "kubens", "proj", "projs", "cl", "cls"})

_STALE = re.compile(r"\b(stale|outdated|out of date|contradict\w*|no longer (?:true|matches|accurate))\b",
                    re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+")
_WORD = re.compile(r"[A-Za-z0-9_.:/-]+")
_MEMORY_REF = re.compile(r"memory:([A-Za-z0-9_.-]+)/(.+)")
_ROW_SLUG = re.compile(r"[a-z0-9][a-z0-9_.-]*_[a-z0-9_.-]*[a-z0-9]")
_WORD_BREAK = re.compile(r"[^0-9A-Za-z]+|(?<=[a-z0-9])(?=[A-Z])")
_KUBE_DIMENSIONS = (("context", ("--context",)), ("namespace", ("-n", "--namespace")))
_DIMENSIONS = {"kubectl": _KUBE_DIMENSIONS, "oc": _KUBE_DIMENSIONS, "gcloud": (("project", ("--project",)),)}
_KUBE_OPTIONS = frozenset({"--context", "-n", "--namespace", "-o", "--output"})
_READ_OPTIONS = {"kubectl": _KUBE_OPTIONS, "oc": _KUBE_OPTIONS,
                 "gcloud": frozenset({"--project", "--format", "--region", "--zone"})}
_GCLOUD_PROJECT_GROUPS = frozenset({"run", "container", "compute", "sql", "functions", "pubsub", "storage"})
_KUBE_READ = (frozenset({"get", "describe"}), 2)
_READ_VERBS = {"kubectl": _KUBE_READ, "oc": _KUBE_READ, "gcloud": (frozenset({"describe", "list"}), None)}
_KUBE_FORMAT = (("-o", "--output"), frozenset({"json", "yaml", "wide", "name"}))
_FORMATS = {"kubectl": _KUBE_FORMAT, "oc": _KUBE_FORMAT, "gcloud": (("--format",), frozenset({"json", "yaml"}))}
_UNPROVEN_OUTPUT = ("[REDACTED]", "...[truncated]")
_NUMERIC = re.compile(r"[+-]?\d+(?:\.\d+)?")
_MIN_VALUE_LENGTH = 4
_TOKEN_CHARS = r"\w.+\-‐-―−﹘﹣－"


def _hooks_on_path() -> None:
    hooks_root = str(Path(__file__).resolve().parents[1] / "hooks")
    if hooks_root not in sys.path:
        sys.path.insert(0, hooks_root)


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _sentences(envelope: dict) -> Iterator[str]:
    report = envelope.get("evidence_report") or {}
    for text in _texts([envelope.get("report_prose"), report.get("open_gaps")]):
        yield from (sentence.strip() for sentence in _SENTENCE_END.split(text) if sentence.strip())


def _named_rows(sentence: str) -> list:
    """``[(workspace or None, slug)]`` for each word of ``sentence`` shaped like a memory slug or a ``memory:<ws>/<slug>`` ref."""
    named = []
    for word in _WORD.findall(sentence):
        word = word.rstrip(".:/-")
        ref = _MEMORY_REF.fullmatch(word)
        workspace, slug = ref.groups() if ref else (None, word)
        if _ROW_SLUG.fullmatch(slug):
            named.append((workspace, slug))
    return named


def _proposed_rows(envelope: dict) -> set:
    """The slugs memory_delta already proposes something for, a create's ``supersedes`` included."""
    _hooks_on_path()
    from gaia.store.proposals import target_slug
    from modules.agents.response_contract import parse_memory_delta

    slugs = set()
    for proposal in parse_memory_delta("", parsed_contract=envelope).proposals:
        slugs.add(target_slug(proposal))
        slugs.add((proposal.get("create") or {}).get("supersedes"))
    return slugs - {None}


def stale_context_warning(envelope: Any) -> Optional[str]:
    """The finalize warning for a row whose prose or gaps report stale context while update_contracts is empty."""
    if not isinstance(envelope, dict) or envelope.get("update_contracts"):
        return None
    corrected = _proposed_rows(envelope)
    for sentence in _sentences(envelope):
        match = _STALE.search(sentence)
        if match and not any(slug in corrected for _, slug in _named_rows(sentence)):
            return (
                f"report_prose/open_gaps say {match.group(0)!r} but update_contracts is empty. A "
                "context value this turn observed to differ is proposed there with a drift object "
                "(key_path, old, new, command, observed_at), a contradicted memory row in "
                "memory_delta (agent-protocol principle 3). The close goes ahead."
            )
    return None


def _live_holders(slugs: set, workspace: Optional[str]) -> dict:
    """``{slug: [workspace, ...]}`` for the live rows among ``slugs``, ``workspace`` first; empty when the store is unreadable."""
    from gaia.store.writer import _connect

    marks = ", ".join("?" for _ in slugs)
    try:
        con = _connect()
        try:
            rows = con.execute(
                f"SELECT name, workspace FROM memory WHERE deleted_at IS NULL AND name IN ({marks}) "
                "ORDER BY workspace != ?, workspace", (*sorted(slugs), workspace or ""),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    holders: dict = {}
    for slug, held_in in rows:
        holders.setdefault(slug, []).append(held_in)
    return holders


CORRECTION_BODY = "<the corrected claim, in your words, and what you read>"
CONFIRMATION_BODY = "<what you checked the row against>"


def _answer_entries(slug: str, workspace: str) -> dict:
    row = {"slug": slug, "workspace": workspace}
    return {
        "correction": {"operation": "append",
                       "append": {**row, "correction": True, "body": CORRECTION_BODY}},
        "confirmation": {"operation": "confirm", "confirm": {**row, "body": CONFIRMATION_BODY}},
    }


def unanswered_rows(envelope: Any, draft_id: str, workspace: Optional[str] = None) -> List[dict]:
    """Each live memory row an open gap names that memory_delta proposes nothing for, with the two entries that answer it."""
    if not isinstance(envelope, dict):
        return []
    gaps = (envelope.get("evidence_report") or {}).get("open_gaps")
    named = [pair for gap in _texts(gaps) for pair in _named_rows(gap)]
    if not named:
        return []
    holders = _live_holders({slug for _, slug in named}, workspace)
    proposed = _proposed_rows(envelope)
    rows: dict = {}
    for held_in, slug in named:
        if slug in proposed or slug in rows or slug not in holders:
            continue
        entries = _answer_entries(slug, held_in if held_in in holders[slug] else holders[slug][0])
        rows[slug] = {"slug": slug, "workspace": entries["correction"]["append"]["workspace"],
                      "entries": entries,
                      "commands": {kind: shlex.join(["gaia", "contract", "add", "--draft-id", draft_id,
                                                     "memory_delta.proposals", json.dumps(entry)])
                                   for kind, entry in entries.items()}}
    return list(rows.values())


def unanswered_refusal(rows: List[dict]) -> str:
    """The finalize refusal for :func:`unanswered_rows`: per row, the command for each answer."""
    lines = [
        "open_gaps name a live memory row while memory_delta proposes nothing for it. A row left "
        "in an open gap stays as it is: only the orchestrator writes memory, and it decides only "
        "what is proposed (agent-protocol principle 3). For each row add one entry, replacing its "
        "<...> body with your own words, then finalize again:",
    ]
    for row in rows:
        lines += [f"{row['slug']} (workspace {row['workspace']})",
                  f"  it is wrong -- a correction the orchestrator may append: {row['commands']['correction']}",
                  f"  it holds -- a confirmation that writes nothing: {row['commands']['confirmation']}"]
    return "\n".join(lines)


def _words(name: Any) -> list:
    return [word.casefold() for word in _WORD_BREAK.split(unicodedata.normalize("NFKC", str(name))) if word]


def is_what_key(name: Any) -> bool:
    """Whether a key or section name, NFKC-folded and split at case, hyphen and underscore changes, is not ASCII or names an environment, cluster, context, project or namespace."""
    if not unicodedata.normalize("NFKC", str(name)).isascii():
        return True
    return any(word in WHAT_ABBREVIATIONS or any(root in word for root in WHAT_ROOTS) for word in _words(name))


def _what_within(value: Any, path: str) -> list:
    if isinstance(value, dict):
        found = []
        for key, item in value.items():
            child = f"{path}.{key}"
            found += ([child] if is_what_key(key) else []) + _what_within(item, child)
        return found
    if isinstance(value, list):
        return [found for index, item in enumerate(value) for found in _what_within(item, f"{path}[{index}]")]
    return []


def _touched(delta: dict, stored: Any, prefix: str = "") -> tuple:
    what: list = []
    replaced: list = []
    for key, value in delta.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        current = stored.get(key) if isinstance(stored, dict) else None
        if is_what_key(key):
            what.append(path)
        if isinstance(value, dict):
            inner_what, inner_replaced = _touched(value, current, path)
            what += inner_what
            replaced += inner_replaced
            continue
        what += _what_within(value, path) + _what_within(current, path)
        if value is None or isinstance(value, list) or isinstance(current, (dict, list)):
            replaced.append(path)
    return list(dict.fromkeys(what)), replaced


def _leaves(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value if isinstance(value, str) else json.dumps(value)


def _named_in(goal: str, name: str) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", goal) is not None


def _section_refusals(entry: dict, sections: dict) -> List[str]:
    from modules.security.targets import DECLARATION_SECTION

    contract, payload = str(entry.get("contract") or ""), entry.get("payload")
    if not isinstance(payload, dict) or not payload:
        return ["its payload is not a non-empty object"]
    if is_what_key(contract) or "_".join(_words(contract)) == DECLARATION_SECTION:
        return [f"touches WHAT section {contract}"]
    spelled = [name for name in sections if _words(name) == _words(contract) and name != contract]
    if spelled:
        return [f"section {contract} is stored as {spelled[0]}"]
    stored = sections[contract]["payload"] if contract in sections else None
    if contract in sections and not isinstance(stored, dict):
        return [f"replaces the stored section {contract} whole"]
    what, replaced = _touched(payload, stored)
    refusals = [f"touches WHAT keys ({', '.join(what)})"] if what else []
    return refusals + ([f"deletes or replaces stored values at {', '.join(replaced)}"] if replaced else [])


def _has_token(text: str, value: str) -> bool:
    return re.search(rf"(?<![{_TOKEN_CHARS}]){re.escape(value)}(?![{_TOKEN_CHARS}])", text) is not None


def _output_refusal(command: str, payload: Any, records: list) -> Optional[str]:
    runs = [record for record in records if isinstance(record.get("command"), str)
            and record["command"].strip() == command.strip() and record.get("exit_code") in (0, "0")]
    if not runs:
        return "the turn record holds no successful run of drift.command"
    excerpt = runs[-1].get("excerpt") or ""
    values = list(dict.fromkeys(_leaves(payload)))
    unproven = [value for value in values if any(marker in value for marker in _UNPROVEN_OUTPUT)]
    if unproven:
        return f"value {', '.join(map(repr, unproven))} is redacted or truncated output"
    weak = [value for value in values if len(value) < _MIN_VALUE_LENGTH or _NUMERIC.fullmatch(value)]
    if weak:
        return f"value {', '.join(map(repr, weak))} is too short or numeric to tie to the output"
    echoed = [value for value in values if _has_token(command, value)]
    if echoed:
        return f"value {', '.join(map(repr, echoed))} appears in drift.command, whose output can echo it"
    missing = [value for value in values if not _has_token(excerpt, value)]
    if missing:
        return f"value {', '.join(map(repr, missing))} does not appear in the recorded output of drift.command"
    return None


def _target_refusal(command: str, goal: str) -> Optional[str]:
    from modules.security.canonical_path import command_name
    from modules.security.targets import (
        UNDETERMINED, UNREADABLE, _attached_short, _flag_values, _literal, _operation, _positionals, _split,
        command_targets,
    )
    from modules.tools.shell_parser import parse_command

    if len(parse_command(command)) != 1:
        return "drift.command runs more than one command"
    split = _split(command)
    if split is None or not split[1]:
        return "drift.command cannot be parsed"
    _, words, prefix = split
    if prefix:
        return f"drift.command has {shlex.join(prefix)} written before the program"
    program, args = command_name(words[0]), words[1:]
    if program not in _DIMENSIONS:
        return f"drift.command runs {program}, whose target is not modelled"
    allowed = _READ_OPTIONS[program]
    outside = [word for word in args if word.startswith("-") and word.partition("=")[0] not in allowed
               and not _attached_short(word, allowed)]
    if outside:
        return f"drift.command passes {', '.join(outside)}, outside the read allowlist"
    format_flags, plain = _FORMATS[program]
    printed = [value for value in _flag_values(args, frozenset(format_flags)) if value.lower() not in plain]
    if printed:
        return f"drift.command prints with {', '.join(printed)}, which can print any literal"
    operation, operands, known = _operation(words)
    verbs, most_operands = _READ_VERBS[program]
    if operation not in verbs or not known:
        return f"drift.command is not a {' or '.join(sorted(verbs))} read"
    if most_operands is not None and len(operands) > most_operands:
        return f"drift.command names more than {most_operands} operands after {operation}"
    group = next((word for word, _, _ in _positionals(words)), None)
    if program == "gcloud" and group not in _GCLOUD_PROJECT_GROUPS:
        return f"drift.command reads gcloud {group}, which is not a project-scoped resource group"
    names = []
    for dimension, flags in _DIMENSIONS[program]:
        values = set(map(_literal, _flag_values(args, frozenset(flags))))
        if not values:
            return f"drift.command names no explicit {dimension}"
        if len(values) > 1:
            return f"drift.command names {len(values)} {dimension}s"
        if values & {UNDETERMINED, UNREADABLE}:
            return f"drift.command computes its {dimension}"
        names += values
    targets = command_targets(command, ambient=False)
    if any(target.kind != "flag" or target.name in (UNDETERMINED, UNREADABLE) for target in targets):
        return "drift.command reaches a target that is not determinate"
    unnamed = [name for name in dict.fromkeys(names + [t.name for t in targets]) if not _named_in(goal, name)]
    if unnamed:
        return f"drift.command targets {', '.join(unnamed)}, which the goal did not name"
    return None


def auto_apply_refusals(
    con: sqlite3.Connection, entry: dict, owner: Optional[dict], workspace: Optional[str], sections: dict,
    records: list, goal: str,
) -> List[str]:
    """Every reason the proposal stays pending for the orchestrator; empty when each auto-apply guard holds."""
    from gaia.store.project_context import resolve_project

    drift = entry.get("drift")
    command = drift.get("command") if isinstance(drift, dict) else None
    if not isinstance(command, str) or not command.strip():
        return ["no drift.command names the read that observed the value"]
    _hooks_on_path()
    from modules.security.tiers import SecurityTier, classify_command_tier

    refusals = []
    named = entry.get("project")
    if owner is None:
        refusals.append("its project does not resolve")
    elif named and (resolve_project(con, named, workspace) or {}).get("identity") != owner["identity"]:
        refusals.append(f"names project {named}, not the dispatch's project")
    refusals += _section_refusals(entry, sections)
    refusals.append(_output_refusal(command, entry.get("payload"), records))
    if classify_command_tier(command) != SecurityTier.T0_READ_ONLY:
        refusals.append("drift.command is not a T0 read")
    refusals.append(_target_refusal(command, goal))
    return [refusal for refusal in refusals if refusal]


def _evidence(entry: dict) -> str:
    drift = entry["drift"]
    return (f"{entry['contract']} keys {', '.join(sorted(entry['payload']))}; read by "
            f"{drift['command']!r} at {drift.get('observed_at') or '(no observed_at)'}")


def auto_apply(con: sqlite3.Connection, handoff_id: int, envelope: Any) -> list:
    """Apply the close's pending context proposals whose guards all hold, in the caller's transaction; return their ids."""
    row = con.execute(
        "SELECT dispatch_prompt, dispatch_project, workspace, agent_id, contract_id "
        "FROM agent_contract_handoffs WHERE id = ?", (handoff_id,),
    ).fetchone()
    if row is None or not isinstance(envelope, dict):
        return []
    goal, dispatch_project, workspace, agent_id, contract_id = row
    _hooks_on_path()
    from gaia.store.project_context import project_sections, resolve_project
    from gaia.store.writer import tool_records_on
    from modules.context.context_writer import merge_into_section

    owner = resolve_project(con, dispatch_project, workspace)
    records = tool_records_on(con, contract_id)["records"]
    applied = []
    pending = con.execute(
        "SELECT id, payload FROM proposals WHERE handoff_id = ? AND kind = 'context' "
        "AND status = 'pending'", (handoff_id,),
    ).fetchall()
    for proposal_id, payload in pending:
        entry = json.loads(payload)
        sections = project_sections(con, owner) if owner else {}
        refusals = auto_apply_refusals(con, entry, owner, workspace, sections, records, goal or "")
        if refusals:
            if "drift" in entry:
                con.execute("UPDATE proposals SET decision_note = ? WHERE id = ?",
                            (f"not auto-applied: {'; '.join(refusals)}", proposal_id))
            continue
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        merge_into_section(con, owner, entry["contract"], entry["payload"], now, agent_id, contract_id)
        con.execute(
            "UPDATE proposals SET status = 'accepted', project = ?, decided_at = ?, decided_by = ?, "
            "decision_note = ? WHERE id = ?",
            (owner["identity"], now, f"auto:{agent_id}", f"auto-applied {_evidence(entry)}", proposal_id),
        )
        con.execute(
            "INSERT INTO signals (subject, source, workspace, ref, op) VALUES (?, 'project_context', ?, ?, 'update')",
            (f"context:{owner['identity']}", owner["workspace"], entry["contract"]),
        )
        applied.append(proposal_id)
    return applied
