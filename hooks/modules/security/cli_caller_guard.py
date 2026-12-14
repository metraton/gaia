"""PreToolUse Bash guard: a literal gaia write names its caller with ``--caller``, the payload's turn or ``main``."""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from gaia.agent_identity import CALLER_FLAG, MAIN_SESSION_CALLER, split_caller

from ..events.gaia_cli_grammar import OPTIONS, SUBCOMMANDS, VALUE_OPTIONS
from .gaia_cli_only_guard import (
    ALLOWED_BARE_READ_FLAGS,
    _READ_PHRASE_FORBIDDEN_FLAGS,
    _forbidden_flag_hit,
    _is_help_or_bare_stage,
)
from .execution_scan import _COMMENT_MARKS, _LITERAL, _SCRIPT_SUFFIXES, execution_texts
from .mutative_verbs import peel_leading_command_wrappers
from .shell_write_guard import _split_components, _tokenize

_GAIA_WORD = re.compile(r"(?<![\w.-])gaia(?![\w.-])")
_ASSIGNMENT = re.compile(r"^\w+=")
_EXECUTION_PROGRAM = re.compile(
    r"python(?:\d+(?:\.\d+)?)?|bash|sh|zsh|dash|ksh|node|bun|deno|tsx|ts-node|ruby|perl|php|npm|pnpm|yarn|make|just|go|cargo"
)
_WRAPPERS = frozenset({"sudo", "doas", "env", "exec", "command", "time", "nohup", "timeout", "nice", "ionice", "stdbuf", "!"})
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


_ARITY: Dict[str, Dict[str, str]] = {
    path: {name: nargs or "1" for name, _, nargs in (o.partition(":") for o in names.split())}
    for path, names in VALUE_OPTIONS.items()
}
_NEGATIVE_NUMBER = re.compile(r"-\d+$|-\d*\.\d+$")


def _option_like(word: str) -> bool:
    """Whether argparse reads *word* as an option string rather than a value (its ``_parse_optional``)."""
    return word.startswith("-") and word != "-" and " " not in word and not _NEGATIVE_NUMBER.match(word)


def _values_taken(nargs: str, following: Sequence[str]) -> int:
    """How many of the *following* words an option of *nargs* consumes, as argparse's greedy match does."""
    if nargs in ("...", "A..."):
        return len(following)
    run = 0
    while run < len(following) and not _option_like(following[run]):
        run += 1
    limit = {"1": 1, "?": 1, "*": run, "+": run}.get(nargs)
    return min(run, int(nargs) if limit is None else limit)


def _verb_path(words: Sequence[str]) -> str:
    """The verb path *words* reach, read as the CLI's parser reads them: each option of a level takes its values with it."""
    path = ""
    index = 0
    positional_only = False
    while index < len(words):
        verbs = SUBCOMMANDS.get(path)
        if verbs is None:
            break
        word = words[index]
        index += 1
        if word == "--" and not positional_only:
            positional_only = True
            continue
        if not positional_only and _option_like(word):
            name, attached, _ = word.partition("=")
            arity = _ARITY.get(path, {})
            if not attached and name in arity:
                index += _values_taken(arity[name], words[index:])
            continue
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
        if _verb_path(split_caller(tokens[1:])[1]) in _SELF_WIRING and _another_install(tokens[0], cwd):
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


def _may_execute(component: str) -> bool:
    for word in component.split():
        if _ASSIGNMENT.match(word):
            continue
        name = os.path.basename(word.strip("'\""))
        return (word.startswith(("./", "../", "~/")) or word.endswith(_SCRIPT_SUFFIXES) or name in _WRAPPERS
                or _EXECUTION_PROGRAM.fullmatch(name) is not None)
    return False


def _executions(command: str) -> Iterator[str]:
    """Each component of *command* whose program may start a script, wrappers peeled; a heredoc program whole."""
    components = [c.strip() for c in _split_components(command) if c.strip()]
    if not any(_may_execute(c) for c in components):
        return
    if "<<" in command:
        yield command
    for component in components:
        if _may_execute(component):
            yield peel_leading_command_wrappers(component)[0]


def _calls_in(text: str) -> Iterator[str]:
    """Each command a script line may run that names gaia: the line, its spaced string literals, its literal argv."""
    for raw in text.replace("\\\n", " ").splitlines():
        line = raw.strip()
        if not line or line.startswith(_COMMENT_MARKS) or not _GAIA_WORD.search(line):
            continue
        yield line
        literals = [m.group(2) for m in _LITERAL.finditer(line)]
        yield from (literal for literal in literals if " " in literal.strip())
        if len(literals) > 1:
            yield shlex.join(literals)


def check_scripts(command: str, agent_id: str, cwd: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Under a subagent's *agent_id*, judge every gaia call in the scripts *command* runs as :func:`check` judges a literal one."""
    if not agent_id:
        return True, None
    for execution in _executions(command or ""):
        found = execution_texts(execution, cwd)
        for label, text in (found[0] if found else ()):
            directory = os.path.dirname(label) if os.path.isabs(label) else cwd
            for call in _calls_in(text):
                allowed, reason = check(call, agent_id, directory)
                if not allowed:
                    return False, f"{label} runs `{call[:160]}`. {reason}"
    return True, None


def runs_unread_script(command: str, cwd: Optional[str]) -> Optional[str]:
    """The execution of *command* that runs a file Gaia cannot read, which could reach gaia unseen; None when it runs none."""
    for execution in _executions(command or ""):
        found = execution_texts(execution, cwd)
        if found is not None and found[1]:
            return execution
    return None
