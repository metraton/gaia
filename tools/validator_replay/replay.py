"""Replay one corpus through an old and a new Bash validator: transition matrix, changed commands, friction caps, report."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import corpus, runner

STATES = ("FREE", "SIGNED", "BLOCKED", "UNKNOWN")
CORPORA = ("truth", "history", "approvals", "cases")
PINNED = ("truth", "cases")
SAMPLE_SEED = "gaia-validator-replay"
UNCAPPED_ERRORS = ("timeout",)

Classifier = Callable[[Dict[str, dict]], Dict[str, dict]]


def build_units(table: Path, cases: Path, db: Path, since: Optional[str],
                sample: Optional[int] = None, match: Optional[str] = None) -> Tuple[Dict[str, dict], Dict[str, List[Tuple[str, str]]]]:
    """Distinct units to classify, and each corpus as ``(label, unit key)`` pairs; *match* keeps the stored commands that regex finds, and *sample* is a :func:`draw` of them."""
    units: Dict[str, dict] = {}
    members: Dict[str, List[Tuple[str, str]]] = {name: [] for name in CORPORA}

    def command_unit(corpus_name: str, label: str, command: str, context: str) -> None:
        key = f"{context}\0{command}"
        units.setdefault(key, {"command": command, "context": context})
        members[corpus_name].append((label, key))

    for row in corpus.truth_rows(table):
        units[f"truth\0{row['id']}"] = {"command": row["command"], "row": row}
        members["truth"].append((row["id"], f"truth\0{row['id']}"))
    for case in corpus.curated_cases(cases):
        command_unit("cases", case["id"], case["command"], case.get("context", "none"))
    con = corpus.open_read_only(db)
    try:
        history, approvals = corpus.history_commands(con, since), corpus.approval_commands(con, since)
    finally:
        con.close()
    if match:
        history, approvals = ([c for c in commands if re.search(match, c)] for commands in (history, approvals))
    if sample:
        kept = set(draw(history + approvals, sample))
        history, approvals = [c for c in history if c in kept], [c for c in approvals if c in kept]
    for command in history:
        command_unit("history", command, command, "none")
    for command in approvals:
        command_unit("approvals", command, command, "none")
    return units, members


ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def program_word(command: str) -> str:
    """The first word of *command* past leading ``NAME=value`` assignments, without its directory."""
    words = [word for word in command.split() if not ASSIGNMENT.match(word)]
    return os.path.basename(words[0]) if words else ""


def draw(commands: List[str], size: int) -> List[str]:
    """A deterministic sample of at least *size* distinct commands: the first of every program word, then filled in seeded-hash order."""
    ordered = sorted(set(commands), key=lambda command: hashlib.sha256(f"{SAMPLE_SEED}\0{command}".encode()).hexdigest())
    picked: Dict[str, None] = {}
    seen_programs = set()
    for command in ordered:
        if program_word(command) not in seen_programs:
            seen_programs.add(program_word(command))
            picked[command] = None
    for command in ordered:
        if len(picked) >= size:
            break
        picked.setdefault(command, None)
    return list(picked)


def compare(units: Dict[str, dict], members: Dict[str, List[Tuple[str, str]]], old: Dict[str, dict], new: Dict[str, dict]) -> dict:
    """Per-corpus 4x4 matrix, the units whose verdict changed, and units that errored on either side, which are never a change."""
    matrix = {name: {a: {b: 0 for b in STATES} for a in STATES} for name in CORPORA}
    changes, errors = [], []
    error_counts = {"old": {}, "new": {}}
    missing = {"verdict": "ERROR", "rule": "missing"}
    for name, pairs in members.items():
        for label, key in pairs:
            before, after = old.get(key, missing), new.get(key, missing)
            entry = {"corpus": name, "key": label, "command": units[key]["command"], "old": before["verdict"],
                     "new": after["verdict"], "old_rule": before.get("rule", ""), "new_rule": after.get("rule", "")}
            if entry["old"] in STATES and entry["new"] in STATES:
                matrix[name][entry["old"]][entry["new"]] += 1
                if entry["old"] != entry["new"]:
                    changes.append(entry)
                continue
            errors.append(entry)
            for side in ("old", "new"):
                if entry[side] not in STATES:
                    reason = entry[f"{side}_rule"] or entry[side]
                    error_counts[side][reason] = error_counts[side].get(reason, 0) + 1
    classified = {side: sum(results.get(key, missing)["verdict"] in STATES for key in units) for side, results in (("old", old), ("new", new))}
    return {"matrix": matrix, "changes": changes, "errors": errors, "error_counts": error_counts, "classified": classified,
            "timing": timing(units, old, new), "sizes": {name: len(pairs) for name, pairs in members.items()}}


SIZE_BUCKETS = (200, 1000, 5000, 20000)


def timing(units: Dict[str, dict], old: Dict[str, dict], new: Dict[str, dict]) -> dict:
    """Classification seconds by command length bucket, and the ten slowest units, from the per-unit seconds the workers record."""
    buckets = {f"<={limit}" if limit else f">{SIZE_BUCKETS[-1]}": {"units": 0, "seconds": 0.0} for limit in (*SIZE_BUCKETS, None)}
    slowest = []
    for key, unit in units.items():
        size = len(unit["command"])
        seconds = max(side.get(key, {}).get("seconds") or 0.0 for side in (old, new))
        label = next((f"<={limit}" for limit in SIZE_BUCKETS if size <= limit), f">{SIZE_BUCKETS[-1]}")
        buckets[label]["units"] += 1
        buckets[label]["seconds"] = round(buckets[label]["seconds"] + seconds, 3)
        slowest.append({"size": size, "seconds": seconds, "old": old.get(key, {}).get("verdict"), "new": new.get(key, {}).get("verdict"),
                        "head": unit["command"][:80]})
    slowest.sort(key=lambda row: row["seconds"], reverse=True)
    return {"by_size": buckets, "slowest": slowest[:10]}


def _loosens(change: dict) -> bool:
    return (change["new"] == "FREE") or (change["old"] == "BLOCKED" and change["new"] != "BLOCKED")


def command_hash(command: str) -> str:
    """The key a declared file names a stored command by, so no command text enters the repository."""
    return hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()


def unreasoned_refusals(changes: List[dict], declared: dict) -> List[dict]:
    """The stored commands now refused that were not, and whose hash has no reason under ``new_refusals``."""
    reasons = declared.get("new_refusals", {})
    return [c for c in changes if c["corpus"] in ("history", "approvals") and c["new"] == "BLOCKED" and c["old"] != "BLOCKED"
            and not reasons.get(command_hash(c["command"]))]


def check_caps(result: dict, caps: dict, declared: dict) -> List[str]:
    """Each cap the diff exceeds, as ``name: value > cap``."""
    reviews = declared.get("reviews", {})
    tightened_rules = declared.get("tightened_rules", {})
    allowed = set(declared.get("truth_rows", []))
    changes = result["changes"]
    asking = [c for c in changes if c["corpus"] == "history" and c["old"] == "FREE" and c["new"] != "FREE"
              and not (reviews.get(c["key"]) or reviews.get(c["command"]) or tightened_rules.get(c["new_rule"]))]
    measured = {
        "history_newly_asking_max_count": len(asking),
        "history_newly_asking_max_fraction": len(asking) / max(result["sizes"]["history"], 1),
        "pinned_changes_max_outside_declared": sum(c["corpus"] in PINNED and c["key"] not in allowed for c in changes),
        "newly_blocked_unreasoned_max": len(unreasoned_refusals(changes, declared)),
        "loosened_unreviewed_max": sum(_loosens(c) and not (reviews.get(c["key"]) or reviews.get(c["command"])) for c in changes),
        "new_errors_max": sum(e["new"] not in STATES and e["old"] in STATES and e["new_rule"] not in UNCAPPED_ERRORS
                              for e in result["errors"]),
    }
    return [f"{name}: {value:.4g} > {caps[name]}" if isinstance(value, float) else f"{name}: {value} > {caps[name]}"
            for name, value in measured.items() if value > caps[name]]


def check_sides(result: dict) -> List[str]:
    """Each side that classified no unit, or lost units to a worker failure: a replay that compared nothing must not pass."""
    violations = []
    for side in ("old", "new"):
        lost = result["error_counts"][side].get(runner.WORKER_LOST, 0)
        if not result["classified"][side]:
            violations.append(f"{side} side classified no unit ({lost} lost to a worker failure)")
        elif lost:
            violations.append(f"{side} side lost {lost} units to a worker failure ({runner.WORKER_LOST})")
    return violations


def _markdown(report: dict) -> str:
    lines = [f"# Validator replay {report['old']} -> {report['new']}", "",
             f"Sizes: {report['sizes']}. Sample: {report['sample'] or 'full corpus'}. Match: {report['match'] or 'every command'}. Seconds: {report['seconds']}. Caps: {report['caps_file']}.", "",
             "Violations: " + ("; ".join(report["violations"]) or "none"), ""]
    for name in CORPORA:
        lines += [f"## {name} (old rows, new columns)", "", "| old \\ new | " + " | ".join(STATES) + " |",
                  "|---" * (len(STATES) + 1) + "|"]
        lines += [f"| {a} | " + " | ".join(str(report["matrix"][name][a][b]) for b in STATES) + " |" for a in STATES]
        lines.append("")
    lines += [f"## Changes ({len(report['changes'])})", ""]
    lines += [f"- [{c['corpus']}] {c['old']}({c['old_rule']}) -> {c['new']}({c['new_rule']}) {command_hash(c['command'])} "
              f"`{c['key']}`: `{c['command']}`" for c in report["changes"]]
    lines += ["", "## Errors by side and reason (never a change)", "", "| side | reason | units |", "|---|---|---|"]
    lines += [f"| {side} | {reason} | {count} |" for side in ("old", "new") for reason, count in sorted(report["error_counts"][side].items())]
    lines += ["", "## Classification seconds by command length (slower side)", "", "| length | units | seconds |", "|---|---|---|"]
    lines += [f"| {label} | {row['units']} | {row['seconds']} |" for label, row in report["timing"]["by_size"].items()]
    lines += ["", "## Slowest units", "", "| length | seconds | old | new | head |", "|---|---|---|---|---|"]
    lines += [f"| {row['size']} | {row['seconds']} | {row['old']} | {row['new']} | `{row['head'].splitlines()[0] if row['head'] else ''}` |"
              for row in report["timing"]["slowest"]]
    lines += ["", f"## Errors on either side ({len(report['errors'])})", ""]
    lines += [f"- [{c['corpus']}] {c['old']} -> {c['new']} `{c['key']}` ({c['old_rule']}/{c['new_rule']})" for c in report["errors"]]
    return "\n".join(lines) + "\n"


def run(*, caps, out: Path, db: Path, table: Path = corpus.DEFAULT_TABLE, cases: Path = corpus.DEFAULT_CASES,
        declared=None, since: Optional[str] = None, old: Optional[str] = None, repo: Path = corpus.REPO,
        workers: Optional[int] = None, classifiers: Optional[Tuple[Classifier, Classifier]] = None,
        sample: Optional[int] = None) -> dict:
    """Classify the corpus at revision *old* and at the working tree; write report.json and report.md under *out*; refuses to start with no *old*."""
    if classifiers is None and not old:
        raise ValueError("no old revision to replay against: set GAIA_REPLAY_OLD to a revision of this line whose "
                         "tests/hooks/modules/security/test_effect_and_target_truth_table.py exists")
    if sample is None and os.environ.get("GAIA_REPLAY_SAMPLE"):
        sample = int(os.environ["GAIA_REPLAY_SAMPLE"])
    match = os.environ.get("GAIA_REPLAY_MATCH") or None
    out = Path(out).resolve()
    if out == repo.resolve() or repo.resolve() in out.parents:
        raise ValueError(f"the report carries raw commands and may not be written inside the repository: {out}")
    caps_values = json.loads(Path(caps).read_text(encoding="utf-8")) if not isinstance(caps, dict) else caps
    declared_values = json.loads(Path(declared).read_text(encoding="utf-8")) if isinstance(declared, (str, Path)) else (declared or {})
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    units, members = build_units(table, cases, db, since, sample, match)
    old_name, new_name = old or "stub-old", "working-tree"
    if classifiers is None:
        old_root = runner.checkout(repo, old, out / "checkouts")
        workers = workers or max(1, (os.cpu_count() or 2) // 2)
        classifiers = (lambda u: runner.classify(old_root, u, out / "old", workers),
                       lambda u: runner.classify(repo, u, out / "new", workers))
    with ThreadPoolExecutor(max_workers=2) as pool:
        old_side, new_side = pool.map(lambda classify: classify(units), classifiers)
    result = compare(units, members, old_side, new_side)
    result.update(old=old_name, new=new_name, units=len(units), sample=sample, match=match, seconds=round(time.monotonic() - started, 1),
                  caps_file=str(caps) if not isinstance(caps, dict) else "inline", caps=caps_values,
                  violations=check_sides(result) + check_caps(result, caps_values, declared_values))
    (out / "report.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (out / "report.md").write_text(_markdown(result), encoding="utf-8")
    return result
