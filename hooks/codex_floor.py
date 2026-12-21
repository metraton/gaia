"""The D392 floor's rule for a gated Codex hook: what the launcher prints once the hook has ended.

Run by `codex_launch.sh` and `codex_launch.ps1` as `codex_floor.py <folder> <exit status> <deadline> <event>`,
where <folder> holds the hook's `out` and `err`. PreToolUse passes exit 0 silent or with an object Gaia prints, and
PermissionRequest only an exit-0 decision, since its silence hands the call to Codex's prompt; anything else,
exit 2 included (Codex 0.153.4 ignores an exit-2 deny), becomes a JSON deny.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# GNU timeout ends an overrun with 124, or 137 when its -k grace kills the hook.
_DEADLINE_EXITS = (124, 137)
GATED_EVENTS = ("PreToolUse", "PermissionRequest")
PRE_TOOL_USE_FIELDS = frozenset(
    {"hookEventName", "permissionDecision", "permissionDecisionReason", "additionalContext"})


def deny(event: str, reason: str) -> str:
    """The JSON deny *event* takes, carrying *reason*."""
    if event == "PermissionRequest":
        output = {"hookEventName": event, "decision": {"behavior": "deny", "message": reason}}
    else:
        output = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    return json.dumps({"hookSpecificOutput": output})


def _specific(doc: object) -> dict:
    output = doc.get("hookSpecificOutput") if isinstance(doc, dict) else None
    return output if isinstance(output, dict) else {}


def _decides(doc: object) -> bool:
    decision = _specific(doc).get("decision")
    return isinstance(decision, dict) and decision.get("behavior") in ("allow", "deny")


def is_gaia_pre_tool_use(doc: object) -> bool:
    """Whether *doc* is a PreToolUse object Gaia's hook prints: context alone, or an allow or a deny."""
    output = _specific(doc)
    if output.get("hookEventName") != "PreToolUse" or set(doc) != {"hookSpecificOutput"}:
        return False
    if not set(output) <= PRE_TOOL_USE_FIELDS or not isinstance(output.get("additionalContext", ""), str):
        return False
    if not isinstance(output.get("permissionDecisionReason") or "", str):
        return False
    if "permissionDecision" in output:
        return output["permissionDecision"] in ("allow", "deny")
    return set(output) == {"hookEventName", "additionalContext"}


def _reason(doc: object) -> str | None:
    output = _specific(doc)
    decision = output.get("decision") if isinstance(output.get("decision"), dict) else {}
    reason = output.get("permissionDecisionReason") or decision.get("message")
    if not reason and isinstance(doc, dict):
        reason = doc.get("reason")
    return reason if isinstance(reason, str) else None


def verdict(rc: int, out: str, err: str, deadline: int, event: str = "PreToolUse") -> str | None:
    """The text Codex receives for an *event* hook that exited *rc* printing *out* and *err*; None passes in silence."""
    silent = not out.strip()
    try:
        doc = None if silent else json.loads(out)
    except ValueError:
        doc = False
    if event == "PermissionRequest":
        if rc == 0 and _decides(doc):
            return out
    elif rc == 0 and silent:
        return None
    elif rc == 0 and is_gaia_pre_tool_use(doc):
        return out
    reason = _reason(doc)
    if rc == 0:
        floor = "GAIA_FLOOR the hook made no decision" if silent else "GAIA_FLOOR malformed hook output"
        reason = f"{floor}: {reason}" if reason else floor
    elif not reason and rc in _DEADLINE_EXITS:
        reason = f"GAIA_FLOOR the hook passed its deadline of {deadline}s"
    if not reason:
        reason = err.strip()[-2000:] or f"GAIA_FLOOR the hook exited {rc}"
    return deny(event, str(reason))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "replace")


def main(argv: list[str]) -> int:
    folder, rc, deadline = Path(argv[1]), int(argv[2]), int(argv[3])
    event = argv[4] if len(argv) > 4 else "PreToolUse"
    text = verdict(rc, _read(folder / "out"), _read(folder / "err"), deadline, event)
    if text is not None:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
