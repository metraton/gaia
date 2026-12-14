"""PreToolUse Bash guard: a literal gaia write names its caller with ``--caller``, the payload's turn or ``main``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

from gaia.agent_identity import CALLER_FLAG, MAIN_SESSION_CALLER, split_caller

from ..events.gaia_cli_grammar import OPTIONS, SUBCOMMANDS
from .gaia_cli_only_guard import (
    ALLOWED_BARE_READ_FLAGS,
    _READ_PHRASE_FORBIDDEN_FLAGS,
    _forbidden_flag_hit,
    _is_help_or_bare_stage,
)
from .mutative_verbs import peel_leading_command_wrappers
from .shell_write_guard import _split_components, _tokenize

READ_VERBS = frozenset({
    "defects", "doctor", "history", "map", "metrics", "now", "open", "query", "signals", "status",
    "approvals history", "approvals list", "approvals pending", "approvals question", "approvals show",
    "approvals stats", "brief decision list", "brief deps", "brief history", "brief list", "brief search",
    "brief show", "brief verify", "context get", "context get-contract", "context project", "context query",
    "context show", "contract chain", "contract list", "contract proposals list", "contract validate",
    "contract view", "evidence list", "evidence show", "lint comments", "login status", "memory conflicts",
    "memory episode-show", "memory get-relevant", "memory list", "memory search", "memory show",
    "memory stats", "memory story", "migrate diagnose", "migrate plan", "notifications list",
    "notifications show", "plan change list", "plan history", "plan list", "plan show", "session preview",
    "session snapshot", "task gate list", "task list", "task show", "usage show", "workspace current",
    "workspace info", "workspace list", "worktree list", "worktree show", "worktree show-capture",
})
WRITE_VERBS = frozenset({
    "cleanup", "dev", "install", "scan", "uninstall", "update", "paths", "paths data", "paths db",
    "ac add", "ac edit", "ac remove", "ac set-status", "approvals approve", "approvals audit-secrets",
    "approvals clean", "approvals opencode-decide", "approvals opencode-present", "approvals reject",
    "approvals reject-all", "approvals replay", "approvals request-file-write", "approvals request-set",
    "approvals revoke", "brief ac add", "brief ac edit", "brief ac remove", "brief close",
    "brief decision add", "brief delete", "brief edit", "brief milestone add", "brief milestone remove",
    "brief new", "brief retire", "brief set-project", "brief set-status", "context accept", "context dump",
    "context move-contracts", "context move-memory", "context move-project", "context prune-workspaces",
    "context relocate", "context scan", "context wipe", "contract add", "contract fill",
    "contract fill-rate", "contract finalize", "contract init", "contract proposals accept",
    "contract proposals backfill", "contract proposals dismiss", "contract proposals reconcile",
    "contract reap", "contract reconcile", "contract set", "evidence add", "evidence orphans",
    "login start", "memory add", "memory append", "memory checkpoint", "memory declare", "memory delete",
    "memory edit", "memory link", "memory move", "memory reclassify", "migrate apply", "migrate backup",
    "migrate restore", "milestone add", "milestone edit", "milestone remove", "milestone set-status",
    "notifications ack", "notifications add", "notifications cancel", "notifications snooze",
    "plan change apply", "plan change approve", "plan change propose", "plan change request",
    "plan change withdraw", "plan delete", "plan pause", "plan resume", "plan save", "plan set-status",
    "project move", "release check", "release publish", "release smoke", "session resume-point set",
    "task add", "task cover", "task depend", "task edit", "task remove", "task reorder", "task set-status",
    "task gate add", "task gate edit", "task gate remove", "task gate reverify", "task gate set-status",
    "usage ingest", "workspace curate", "workspace declare", "workspace merge", "workspace retire",
    "worktree create", "worktree prune-branches", "worktree release",
})
_DRAFT_ID_VERBS = frozenset({"contract set", "contract add", "contract fill", "contract finalize"})
_SELF_WIRING = frozenset({"install", "update"})
_SIMULATION_FLAG = "--dry-run"


def _verb_path(words: Sequence[str]) -> str:
    """The verb path *words* reach in the CLI grammar, skipping the options and values between its words."""
    path = ""
    for word in words:
        verbs = SUBCOMMANDS.get(path)
        if verbs is None:
            break
        if word in verbs.split():
            path = f"{path} {word}".strip()
    return path


def unnamed_write(words: Sequence[str]) -> Optional[Tuple[str, ...]]:
    """Return the verb path when *words* (a gaia call's arguments) write naming no caller, else None."""
    named, rest = split_caller(words)
    if named:
        return None
    if _is_help_or_bare_stage(tuple(rest)) or (len(rest) == 1 and rest[0] in ALLOWED_BARE_READ_FLAGS):
        return None
    path = _verb_path(rest)
    if not path or (path in SUBCOMMANDS and path not in WRITE_VERBS):
        return None
    forbidden = _READ_PHRASE_FORBIDDEN_FLAGS.get(tuple(path.split()), frozenset())
    if path in READ_VERBS and not any(_forbidden_flag_hit(w, forbidden) for w in rest):
        return None
    if _SIMULATION_FLAG in rest and _SIMULATION_FLAG in OPTIONS.get(path, "").split():
        return None
    if path in _DRAFT_ID_VERBS and any(w == "--draft-id" or w.startswith("--draft-id=") for w in rest):
        return None
    return tuple(path.split())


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
        if not tokens or os.path.basename(tokens[0]) != "gaia":
            continue
        # Another install's own install/update is how it wires itself and predates --caller;
        # any other verb of it reaches this store and names its caller like ours.
        if _verb_path(tokens[1:]) in _SELF_WIRING and _another_install(tokens[0], cwd):
            continue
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
