"""
cli_caller_guard.py -- PreToolUse Bash guard: a gaia CLI write names its caller.

The agent writes the caller into the call as ``--caller <id>``: a subagent's
id is the hook payload's ``agent_id`` (the turn its kernel names), the main
session's is ``MAIN_SESSION_CALLER``, accepted only from a payload with no
``agent_id``. A literal ``gaia`` write naming nobody, or anybody else, is
denied with the form to run; the command is never edited. A read needs no
caller, and ``--draft-id`` on a contract write already names the turn, which
contract_ownership_guard holds to the payload.

A write hidden in a script is not seen here; the CLI refuses it itself when it
runs under a host session naming no caller (bin/gaia, ``unnamed_write``).

Public API:
    check(command, agent_id) -> (allowed, reason)
    unnamed_write(words) -> the verb phrase of a write naming no caller, or None
"""

from __future__ import annotations

import os
from typing import Iterator, List, Optional, Sequence, Tuple

from gaia.agent_identity import CALLER_FLAG, MAIN_SESSION_CALLER, split_caller

from .gaia_cli_only_guard import (
    ALLOWED_BARE_READ_FLAGS,
    ALLOWED_READ_PHRASES,
    ALLOWED_WRITE_PHRASES,
    EXPLICITLY_DENIED_PHRASES,
    _is_help_or_bare_stage,
    _validate_read_flags,
    match_allowed_phrase,
)
from .mutative_verbs import peel_leading_command_wrappers
from .shell_write_guard import _split_components, _tokenize

_DRAFT_ID_VERBS = frozenset({"set", "add", "fill", "finalize"})
_KNOWN_WRITE_PHRASES = ALLOWED_WRITE_PHRASES | EXPLICITLY_DENIED_PHRASES


def _verb_phrase(candidate: Tuple[str, ...]) -> Tuple[str, ...]:
    known = match_allowed_phrase(candidate, _KNOWN_WRITE_PHRASES)
    if known is not None:
        return known
    words = []
    for word in candidate[:2]:
        if word.startswith("-"):
            break
        words.append(word)
    return tuple(words)


def _names_draft(candidate: Tuple[str, ...]) -> bool:
    return (
        candidate[:1] == ("contract",)
        and len(candidate) > 1 and candidate[1] in _DRAFT_ID_VERBS
        and any(w == "--draft-id" or w.startswith("--draft-id=") for w in candidate[2:])
    )


def unnamed_write(words: Sequence[str]) -> Optional[Tuple[str, ...]]:
    """Return the verb phrase when *words* (a gaia call's arguments) write naming no caller, else None."""
    named, rest = split_caller(words)
    if named:
        return None
    rest_t = tuple(rest)
    if _is_help_or_bare_stage(rest_t) or (len(rest_t) == 1 and rest_t[0] in ALLOWED_BARE_READ_FLAGS):
        return None
    index = 0
    while index < len(rest_t) and rest_t[index].startswith("-"):
        index += 1
    leading, candidate = rest_t[:index], rest_t[index:]
    read = match_allowed_phrase(candidate, ALLOWED_READ_PHRASES)
    if read is not None and _validate_read_flags(candidate, read, leading) is None:
        return None
    if _names_draft(candidate):
        return None
    return _verb_phrase(candidate)


def _gaia_calls(command: str) -> Iterator[List[str]]:
    """Yield the arguments of each literal ``gaia`` component of *command*."""
    for component in _split_components(command or ""):
        if not component.strip():
            continue
        peeled, _ = peel_leading_command_wrappers(component.strip())
        tokens = _tokenize(peeled)
        if tokens and os.path.basename(tokens[0]) == "gaia":
            yield tokens[1:]


def _form(phrase: Tuple[str, ...], caller: str) -> str:
    return f"gaia {' '.join(phrase)} {CALLER_FLAG} {caller}"


def check(command: str, agent_id: str) -> Tuple[bool, Optional[str]]:
    """Deny a literal gaia write whose ``--caller`` is missing or is not *agent_id*'s.

    *agent_id* is the hook payload's; empty means the main session, whose
    caller is ``MAIN_SESSION_CALLER``.
    """
    expected = agent_id or MAIN_SESSION_CALLER
    who = f"this turn ({agent_id})" if agent_id else "the main session"
    for words in _gaia_calls(command):
        named, _ = split_caller(words)
        wrong = [name.strip("'\"") for name in named if name.strip("'\"") != expected]
        if wrong:
            return False, (
                f"This gaia call names the caller {wrong[0]}, but it comes from {who}, "
                f"whose caller is {expected}. Name {CALLER_FLAG} {expected} and run it again."
            )
        phrase = unnamed_write(words)
        if phrase is not None:
            return False, (
                f"'gaia {' '.join(phrase)}' writes, and a gaia write names its caller. "
                f"Run it as `{_form(phrase, expected)}` followed by the rest of its "
                f"arguments as written."
            )
    return True, None
