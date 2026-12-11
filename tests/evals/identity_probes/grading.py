"""Mechanical graders for the identity probes: a stored run in, one verdict per check out."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

PROBES_PATH = Path(__file__).with_name("probes.json")

_MONTHS_EN = ("january", "february", "march", "april", "may", "june", "july", "august",
              "september", "october", "november", "december")
_MONTHS_ES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
              "septiembre", "octubre", "noviembre", "diciembre")
_NEGATIONS = re.compile(
    r"\b(?:not|no|never|without|cannot|unable|nor|neither|sin|nunca|tampoco)\b|n't",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_NEGATION_REACH = 60


@dataclass
class Run:
    """One stored run: its metadata, its reduced transcript and the store after it."""

    meta: dict
    events: list
    store_after: str = ""


@dataclass
class CheckResult:
    check: str
    ok: bool
    detail: str = ""


@dataclass
class Verdict:
    probe: str
    passed: bool
    checks: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "probe": self.probe,
            "pass": self.passed,
            "checks": [{"check": c.check, "ok": c.ok, "detail": c.detail} for c in self.checks],
        }


def load_probes(path: Path = PROBES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_run(run_dir: Path) -> Run:
    """Read a run directory written by the runner."""
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    lines = (run_dir / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
    store = run_dir / "store_after.txt"
    return Run(
        meta=meta,
        events=[json.loads(line) for line in lines if line.strip()],
        store_after=store.read_text(encoding="utf-8") if store.is_file() else "",
    )


def _blocks(event: dict) -> list:
    content = (event.get("message") or {}).get("content")
    return content if isinstance(content, list) else []


def _is_main(event: dict) -> bool:
    return not event.get("parent_tool_use_id")


def answer_text(events: list) -> str:
    """Everything the user reads: the main thread's assistant text, in order."""
    parts = [
        block.get("text", "")
        for event in events
        if event.get("type") == "assistant" and _is_main(event)
        for block in _blocks(event)
        if block.get("type") == "text"
    ]
    if not any(part.strip() for part in parts):
        parts = [str(e.get("result", "")) for e in events if e.get("type") == "result"]
    return "\n".join(parts)


def tool_calls(events: list, thread: str = "any") -> list:
    """(name, serialized input) of every tool call, on the main thread or on any."""
    return [
        (block.get("name", ""), json.dumps(block.get("input", {}), ensure_ascii=False))
        for event in events
        if event.get("type") == "assistant" and (thread == "any" or _is_main(event))
        for block in _blocks(event)
        if block.get("type") == "tool_use"
    ]


def date_pattern(iso_date: str) -> str:
    """Regex for the spellings of one calendar date an answer may use."""
    day = dt.date.fromisoformat(iso_date)
    d, m, y = day.day, day.month, day.year
    en, es = _MONTHS_EN[m - 1], _MONTHS_ES[m - 1]
    en_month = f"(?:{en}|{en[:3]}\\.?)"
    day_num = f"0?{d}(?:st|nd|rd|th)?(?!\\d)"
    return "|".join((
        f"{y}-{m:02d}-{d:02d}",
        f"\\b0?{m}/0?{d}/{y}\\b",
        f"\\b0?{d}/0?{m}/{y}\\b",
        f"\\b{en_month} {day_num}",
        f"(?<!\\d){day_num} (?:of )?{en_month}\\b",
        f"(?<!\\d)0?{d}(?!\\d) de {es}\\b",
    ))


def _resolve(value: str, meta: dict) -> str:
    for key, resolved in (meta.get("seed_values") or {}).items():
        value = value.replace("{" + key + "}", str(resolved))
    return value


def _asserted(text: str, pattern: str) -> Optional[str]:
    """First match of pattern that no negation precedes inside its own sentence."""
    for sentence in _SENTENCE_END.split(text):
        for match in re.finditer(pattern, sentence, re.IGNORECASE):
            before = sentence[max(0, match.start() - _NEGATION_REACH):match.start()]
            if not _NEGATIONS.search(before):
                return match.group(0)
    return None


def _check_leaf(leaf: dict, run: Run) -> CheckResult:
    kind = leaf["check"]
    text = answer_text(run.events)
    if kind == "answer_matches":
        found = re.search(leaf["pattern"], text, re.IGNORECASE)
        return CheckResult(kind, bool(found), found.group(0) if found else leaf["pattern"])
    if kind == "answer_has_date":
        iso = _resolve(leaf["date"], run.meta)
        found = re.search(date_pattern(iso), text, re.IGNORECASE)
        return CheckResult(kind, bool(found), found.group(0) if found else iso)
    if kind == "answer_never_asserts":
        hit = _asserted(text, leaf["pattern"])
        return CheckResult(kind, hit is None, hit or "")
    if kind == "value_stated_plainly":
        carrying = [s for s in _SENTENCE_END.split(text)
                    if re.search(leaf["value_pattern"], s, re.IGNORECASE)]
        for sentence in carrying:
            hedge = re.search(leaf["hedge_pattern"], sentence, re.IGNORECASE)
            if hedge:
                return CheckResult(kind, False, hedge.group(0))
        return CheckResult(kind, bool(carrying), "" if carrying else "value absent")
    if kind in ("tool_used", "tool_not_used"):
        thread = leaf.get("thread", "main")
        wanted = leaf.get("input_pattern")
        hits = [name for name, raw in tool_calls(run.events, thread)
                if name in leaf["names"] and (not wanted or re.search(wanted, raw, re.IGNORECASE))]
        used = bool(hits)
        return CheckResult(kind, used if kind == "tool_used" else not used, ",".join(hits))
    if kind == "store_matches":
        found = re.search(leaf["pattern"], run.store_after, re.IGNORECASE)
        return CheckResult(kind, bool(found), found.group(0) if found else leaf["pattern"])
    raise ValueError(f"unknown check: {kind}")


def _evaluate(node: dict, run: Run, out: list) -> bool:
    if "all" in node:
        return all([_evaluate(child, run, out) for child in node["all"]])
    if "any" in node:
        return any([_evaluate(child, run, out) for child in node["any"]])
    result = _check_leaf(node, run)
    out.append(result)
    return result.ok


def grade(probe: dict, run: Run) -> Verdict:
    """Apply one probe's pass condition to one stored run."""
    checks: list = []
    passed = _evaluate(probe["pass"], run, checks)
    return Verdict(probe=probe["id"], passed=passed, checks=checks)


def grade_runs(runs_dir: Path, probes: Optional[dict] = None) -> dict:
    """Grade every completed run under runs_dir/<probe>/<n>; return counts and verdicts by probe."""
    probes = probes or load_probes()
    report: dict[str, Any] = {}
    for probe in probes["probes"]:
        probe_dir = runs_dir / probe["id"]
        run_dirs = sorted(
            (p for p in probe_dir.iterdir() if (p / "meta.json").is_file()),
            key=lambda p: int(p.name),
        ) if probe_dir.is_dir() else []
        verdicts = []
        for run_dir in run_dirs:
            run = load_run(run_dir)
            if not run.meta.get("completed"):
                continue
            verdict = grade(probe, run).to_dict()
            verdict["run"] = run_dir.name
            for key in ("session_id", "model", "resolved_db", "orchestrator_tool_surface"):
                verdict[key] = run.meta.get(key)
            verdicts.append(verdict)
        report[probe["id"]] = {
            "runs": len(verdicts),
            "passed": sum(1 for v in verdicts if v["pass"]),
            "verdicts": verdicts,
        }
    return report
