"""Reads an apply_patch text by the rules Codex 0.178.0 and OpenCode 2.6.1 apply it with, or not at all.

Both hosts trim a file header on both sides, except inside an update, where only its end is trimmed and a leading space
makes the line context. A line neither host accepts leaves the whole patch unread, so no patch is judged by a part of it.
"""

from __future__ import annotations

import re
from typing import List, NamedTuple, Optional

from .canonical_path import command_name
from .protected_path_guard import _ASSIGNMENT, _MAX_HANDED_DEPTH, _components, _handed_commands, _tokenize
from .shell_grouping import strip_grouping_wrappers
from .shell_substitution import extract_substitutions

ADD, UPDATE, DELETE, MOVE = "Add File", "Update File", "Delete File", "Move to"

_FILE_HEADER = re.compile(rf"\*\*\* ({ADD}|{UPDATE}|{DELETE}): (.+)", re.S)
_MOVE_HEADER = re.compile(rf"\*\*\* {MOVE}: (.+)", re.S)
_ENVIRONMENT = re.compile(r"\*\*\* Environment ID:.*\S", re.S)
_HEREDOC_WRAP = re.compile(r"(?:cat\s+)?<<\s*(['\"]?)(\w+)\1\s*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Python's blanks hold every one Rust trims; JavaScript also trims the byte order mark.
BLANKS = "".join(chr(code) for code in range(0x3001) if chr(code).isspace()) + "\ufeff"

_PATCH_PROGRAMS = frozenset({"apply_patch", "applypatch"})
_PATCH_SWITCH = "--codex-run-as-apply-patch"
_RUNS_ITS_WORDS = frozenset({"xargs", "parallel"})
_RUNS_NEXT_WORD =frozenset({"-exec", "-execdir", "-ok", "-okdir"})


class PatchChange(NamedTuple):
    """One file a patch touches: what it does there, and the path as the patch spells it."""

    kind: str
    path: str


def _patch_lines(patch: str) -> List[str]:
    lines = [line.removesuffix("\r") for line in patch.strip(BLANKS).split("\n")]
    wrap = _HEREDOC_WRAP.fullmatch(lines[0])
    if wrap and len(lines) >= 4 and lines[-1].endswith(wrap[2]):
        lines = lines[1:-1]
    return lines


def read_patch(patch: object) -> Optional[List[PatchChange]]:
    """Every change *patch* makes, in order, or None when a line, a path or an end of it is not one both hosts read."""
    lines = _patch_lines(patch) if isinstance(patch, str) else [""]
    if len(lines) < 2 or lines[0].strip(BLANKS) != "*** Begin Patch" or lines[-1].strip(BLANKS) != "*** End Patch":
        return None
    changes: List[PatchChange] = []
    state, movable = "", False
    for index, line in enumerate(lines[1:-1]):
        header = line.rstrip(BLANKS) if state == UPDATE else line.strip(BLANKS)
        moved = _MOVE_HEADER.fullmatch(header) if movable else None
        if found := _FILE_HEADER.fullmatch(header):
            state, movable = found[1], found[1] == UPDATE
            changes.append(PatchChange(found[1], found[2]))
        elif moved:
            movable = False
            changes.append(PatchChange(MOVE, moved[1]))
        elif state == UPDATE and header == "*** End of File":
            continue
        elif state == UPDATE and (not line or line[0] in " +-" or header == "@@" or header.startswith("@@ ")):
            movable = False
        elif not (state == ADD and line.startswith("+")) and not (index == 0 and _ENVIRONMENT.fullmatch(header)):
            return None
    # Codex drops a tab or a line break from a path, so the file it writes is not the one the header shows.
    return None if any(_CONTROL.search(change.path) for change in changes) else changes


def runs_patch(command: str, depth: int = 0) -> bool:
    """Whether *command*, its data heredocs left out, starts apply_patch: directly, wrapped, substituted or from find."""
    if not any(name in command for name in (*_PATCH_PROGRAMS, _PATCH_SWITCH)):
        return False
    pieces = [command, *extract_substitutions(command)]
    for component in (part.strip() for piece in pieces for part in _components(piece)):
        words = _tokenize(strip_grouping_wrappers(component)) if component else []
        while words and _ASSIGNMENT.fullmatch(words[0]):
            words = words[1:]
        started = words[:1] + [after for word, after in zip(words, words[1:]) if word in _RUNS_NEXT_WORD]
        if words and command_name(words[0]) in _RUNS_ITS_WORDS:
            started = words
        if _PATCH_SWITCH in words or any(command_name(word) in _PATCH_PROGRAMS for word in started):
            return True
        if depth < _MAX_HANDED_DEPTH and any(runs_patch(handed, depth + 1) for handed in _handed_commands(component)):
            return True
    return False
