"""PreToolUse Bash guard: a literal gaia write names its caller with ``--caller``, the payload's turn or ``main``."""

from __future__ import annotations

import os
from pathlib import Path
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


def _another_install(program: str, cwd: Optional[str]) -> bool:
    if not any(sep in program for sep in "/\\"):
        return False
    from .mutative_verbs import _HOOK_ROOT
    from .protected_paths import _install_root

    path = Path(cwd or os.getcwd(), os.path.expanduser(program))
    root = _install_root(Path(os.path.realpath(path)))
    return root is not None and root != _HOOK_ROOT


def _gaia_calls(command: str, cwd: Optional[str]) -> Iterator[List[str]]:
    """Yield the arguments of each literal ``gaia`` component of *command* this install's CLI runs."""
    for component in _split_components(command or ""):
        if not component.strip():
            continue
        peeled, _ = peel_leading_command_wrappers(component.strip())
        tokens = _tokenize(peeled)
        # Another install's CLI reaching here is its self-wiring install/update, which predates --caller.
        if tokens and os.path.basename(tokens[0]) == "gaia" and not _another_install(tokens[0], cwd):
            yield tokens[1:]


def _form(phrase: Tuple[str, ...], caller: str) -> str:
    return f"gaia {' '.join(phrase)} {CALLER_FLAG} {caller}"


def check(command: str, agent_id: str, cwd: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Deny a gaia write whose ``--caller`` is not the payload's *agent_id*, or ``main`` when it has none."""
    expected = agent_id or MAIN_SESSION_CALLER
    who = f"this turn ({agent_id})" if agent_id else "the main session"
    for words in _gaia_calls(command, cwd):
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
