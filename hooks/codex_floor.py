"""The D392 floor's rule for a Codex PreToolUse hook: what the launcher prints once the hook has ended.

Run by `codex_launch.sh` and `codex_launch.ps1` as `codex_floor.py <folder> <exit status> <deadline>`,
where <folder> holds the hook's `out` and `err`. Exit 0 with no output passes, exit 0 with a JSON
object passes that object, and anything else -- exit 2 included -- becomes a JSON deny: Gaia's own
deny exits 2 with JSON on stdout, and Codex 0.153.4 ignores an exit-2 deny.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# GNU timeout ends an overrun with 124, or 137 when its -k grace kills the hook.
_DEADLINE_EXITS = (124, 137)


def _deny(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}})


def verdict(rc: int, out: str, err: str, deadline: int) -> str | None:
    """The text Codex receives for a hook that exited *rc* printing *out* and *err*; None passes in silence."""
    try:
        doc = json.loads(out) if out.strip() else None
    except ValueError:
        doc = False
    if rc == 0 and doc is None:
        return None
    if rc == 0 and isinstance(doc, dict):
        return out
    reason = None
    if isinstance(doc, dict):
        reason = (doc.get("hookSpecificOutput") or {}).get("permissionDecisionReason") or doc.get("reason")
    if not reason and rc in _DEADLINE_EXITS:
        reason = f"GAIA_FLOOR the hook passed its deadline of {deadline}s"
    if not reason and rc == 0:
        reason = "GAIA_FLOOR malformed hook output"
    if not reason:
        reason = err.strip()[-2000:] or f"GAIA_FLOOR the hook exited {rc}"
    return _deny(str(reason))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "replace")


def main(argv: list[str]) -> int:
    folder, rc, deadline = Path(argv[1]), int(argv[2]), int(argv[3])
    text = verdict(rc, _read(folder / "out"), _read(folder / "err"), deadline)
    if text is not None:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
