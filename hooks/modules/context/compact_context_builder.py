"""The brief a host's summarizer gets before a compaction, the one text both hosts send."""
from __future__ import annotations

import json
import re
from pathlib import Path

MOD_PATH = Path(__file__).resolve().parents[2] / "mods" / "compaction" / "register.ts"
_STEERING_DECLARATION = re.compile(r'^export const STEERING = ".*"$', re.MULTILINE)
BACKED_SECTION = "Backed changes not yet stored"
UNCONCLUDED_SECTION = "Unconcluded"


def build_summary_instructions() -> str:
    """The brief a host that summarizes its own session is given before it writes the summary."""
    return (
        "# Compaction Instructions\n\n"
        "Write the summary so the next turn can resume without re-deriving anything:\n"
        "- Do not restate what the next turn's birth block already delivers: its resume "
        "point carries open contracts, pending approvals, the memory rows this session "
        "wrote, its branches, the plan tasks its turns ran, its turns' undecided "
        "proposals and the resume note, or the command that lists them.\n"
        "- State the active objective, the active plan and task when there is one, and "
        "the exact next action.\n"
        "- Carry durable work as coordinates, never its body: task and plan ids, "
        "contract ids, approval ids, memory slugs, commit SHAs, brief names.\n"
        "- Compress tool output and intermediate reasoning to what the next decision needs.\n"
        "- Then write these two sections, under these exact headings, each one present "
        "even when it holds only the word none:\n"
        f"## {BACKED_SECTION}\n"
        "One line per thing this conversation changed or settled that no memory row, "
        "brief, plan or task holds yet: what holds now, then its backing, the fact, code, "
        "artifact or conclusion that settles it (a commit SHA, a file path, a contract id, "
        "the words that closed it). A line with no backing does not belong here.\n"
        f"## {UNCONCLUDED_SECTION}\n"
        "One line per matter discussed and not concluded. When the conversation already "
        "holds a summary with this section, copy that section whole first, every line as "
        "written; then only add a line, extend a line with what moved, or strike a line "
        "the conversation has since concluded, listing what concluded it under the first "
        "section when nothing stores it yet. Never reword a line or drop one the "
        "conversation did not conclude, and write neither section as a question for "
        "the user.\n"
        "- End with this line verbatim: Live state, habits and which capability serves an "
        "intent: `gaia map`"
    )


def build_specialist_summary_instructions(contract_id: str) -> str:
    """The brief for a specialist's session compacted mid-turn: the summary is all the turn keeps of its kernel."""
    return (
        "# Compaction Instructions\n\n"
        "This session is a Gaia specialist's turn that goes on after this summary, and the "
        "summary is all it keeps of the dispatch kernel above. Write it so the turn resumes "
        "without re-deriving anything:\n"
        f"- Begin with this line verbatim: contract_id: {contract_id}\n"
        f"- Every `gaia contract` command the turn still runs carries `--draft-id {contract_id}`.\n"
        "- State the goal, what is done, what is left and the exact next action.\n"
        "- Carry durable work as coordinates, never its body: approval ids, commit SHAs, "
        "file paths, memory slugs."
    )


def write_mod_steering(path: Path = MOD_PATH) -> bool:
    """Rewrites the Claude Code mod's STEERING declaration as build_summary_instructions; True when the file changed."""
    source = path.read_text()
    declaration = f"export const STEERING = {json.dumps(build_summary_instructions())}"
    updated, count = _STEERING_DECLARATION.subn(lambda _: declaration, source)
    if count != 1:
        raise ValueError(f"{path} must declare STEERING as exactly one one-line string literal; found {count}")
    if updated == source:
        return False
    path.write_text(updated)
    return True


if __name__ == "__main__":
    print(f"{MOD_PATH}: {'updated' if write_mod_steering() else 'unchanged'}")
