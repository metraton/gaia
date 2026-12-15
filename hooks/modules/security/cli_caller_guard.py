"""PreToolUse Bash guard: a gaia write names its caller with ``--caller``, the payload's turn or ``main``."""

from __future__ import annotations

import ast
import os
import re
import shlex
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple

from gaia.agent_identity import CALLER_FLAG, MAIN_SESSION_CALLER, split_caller

from ..events.gaia_cli_grammar import OPTIONS, SUBCOMMANDS, VALUE_OPTIONS
from ..tools.shell_commands import DATA_COMPOUNDS, assignment_value, program_words, simple_commands
from .gaia_cli_only_guard import (
    ALLOWED_BARE_READ_FLAGS,
    _READ_PHRASE_FORBIDDEN_FLAGS,
    _forbidden_flag_hit,
    _is_help_or_bare_stage,
)
from .execution_scan import MAX_CALLEES, PARTIAL, _LITERAL, _PYTHON, _SCRIPT_SUFFIXES, _read, execution_texts
from .gaia_cli_invocation import _module_argv, entry_group, is_shell_resolved, resolve_cat_heredocs
from .inline_ast_analyzer import _ARGV_PROCESS_CALLS, _AliasResolver, _argv_bindings, _literal_argv, _python_views
from .program_heredoc import heredoc_program

_EXECUTION_PROGRAM = re.compile(
    r"python(?:\d+(?:\.\d+)?)?|bash|sh|zsh|dash|ksh|node|bun|deno|tsx|ts-node|ruby|perl|php|npm|pnpm|yarn|make|just|go|cargo"
)
_WRAPPERS = frozenset({"sudo", "doas", "env", "exec", "command", "time", "nohup", "timeout", "nice", "ionice", "stdbuf",
                       "xargs", "find", "watch", "flock", "setsid", "chroot", "runuser", "su", "source", "."})
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "mksh", "ash", "fish", "busybox"})
# Programs that never run an argument as a command; any other program's arguments are read for a gaia call.
_DATA_PROGRAMS = frozenset({
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ls", "cat", "head", "tail", "wc", "file", "stat", "du",
    "realpath", "readlink", "basename", "dirname", "pwd", "cd", "pushd", "popd", "mkdir", "rmdir", "touch", "cp", "mv",
    "rm", "ln", "chmod", "chown", "cmp", "cut", "tr", "test", "[", "true", "false", ":", "which", "type", "whereis",
    "jq", "yq", "printenv", "date", "sleep", "id", "whoami", "uname", "hostname", "unset", "return", "exit", "shift",
    "git", "gh", "glab", "curl", "wget",
})
_PYTHON_RUN_OPTION = re.compile(r"-[bBdEIiOPqRsSuvx]*([mc])(.*)")
_PYTHON_VALUE_OPTIONS = frozenset({"-W", "-X"})
_PYTHON_SHEBANG = re.compile(r"#!\S*/(?:env\s+)?python[\d.]*\b")
_MAX_DEPTH = 8
_MAKE_PREFIX = re.compile(r"^[ \t]*[@+-]+", re.M)
_SHELL_TEXT = re.compile(r"\.(?:sh|bash|zsh)$|^package\.json:|(?:^|/)(?:GNU)?[Mm]akefile$|\.mk$")
_SHELL_SHEBANG = re.compile(r"#!\S*/(?:env\s+)?(?:ba|z|da|k)?sh\b")
_BACKTICK_RUNS = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx", ".rb", ".pl", ".php")
_BACKTICK_SPAN = re.compile(r"`([^`]+)`")
_HELP = frozenset({"--help", "-h"})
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


def _parse_path(words: Sequence[str]) -> Tuple[str, bool]:
    """The verb path *words* reach, as the CLI's parser reads them, and whether a computed word stood where a verb goes."""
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
        if is_shell_resolved(word):
            return path, True
        if word in verbs.split():
            path = f"{path} {word}".strip()
    return path, False


def _verb_path(words: Sequence[str]) -> str:
    """The verb path *words* reach, read as the CLI's parser reads them: each option of a level takes its values with it."""
    return _parse_path(words)[0]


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


def _unproven_write(words: Sequence[str]) -> Optional[Tuple[str, ...]]:
    """The verb path of a call whose computed words could make it a write, when nothing literal proves it a read."""
    named, rest = split_caller(words)
    if named or _HELP & set(rest):
        return None
    path, open_verb = _parse_path(rest)
    computed_flag = path in READ_VERBS and _READ_PHRASE_FORBIDDEN_FLAGS.get(tuple(path.split())) and any(
        is_shell_resolved(w) for w in rest)
    if open_verb or computed_flag:
        return tuple(path.split()) or ("<a verb the shell computes>",)
    return None


def _another_install(program: str, cwd: Optional[str]) -> bool:
    if not any(sep in program for sep in "/\\"):
        return False
    from .mutative_verbs import _HOOK_ROOT
    from .protected_paths import _install_root

    path = Path(cwd or os.getcwd(), os.path.expanduser(program))
    root = _install_root(Path(os.path.realpath(path)))
    return root is not None and root != _HOOK_ROOT


def _gaia_argv(words: Sequence[str], index: int, runs_computed: bool) -> Optional[List[str]]:
    word = words[index]
    if is_shell_resolved(word) and not runs_computed:
        return None
    module = _module_argv(words, index)
    if module is not None:
        return module
    if os.path.basename(word) == "gaia" and not os.path.isdir(os.path.expanduser(word)):
        return list(words[index + 1:])
    group = entry_group(word)
    if group == "":
        return list(words[index + 1:])
    if group and os.path.basename(os.path.dirname(word)) == "cli":
        return [group, *words[index + 1:]]
    return None


def _calls_of(words: Tuple[str, ...], stdin: Tuple[str, ...], depth: int,
              arguments: bool) -> Iterator[Tuple[str, List[str]]]:
    assignments, words_ = program_words(words)
    for assignment in assignments if arguments else ():
        yield from _string_calls(assignment_value(assignment) or "", depth)
    if not words_ or words_[0] in DATA_COMPOUNDS:
        return
    argv = _gaia_argv(words_, 0, True)
    if argv is not None:
        yield words_[0], argv
        return
    if not arguments:
        return
    name = os.path.basename(words_[0])
    if name in _SHELLS:
        for body in stdin:
            yield from _calls(body, depth + 1)
    if name in _DATA_PROGRAMS:
        return
    runs = _python_program_end(words_) if _PYTHON.fullmatch(name) else len(words_)
    for index in range(1, len(words_)):
        argv = _gaia_argv(words_, index, name in _WRAPPERS) if index < runs else None
        if argv is not None and (name in _WRAPPERS or _spells_a_judged_call(argv)):
            yield words_[index], argv
        elif argv is None:
            value = assignment_value(words_[index])
            yield from _string_calls(words_[index] if value is None else value, depth)


def _python_program_end(words: Sequence[str]) -> int:
    index = 1
    while index < len(words):
        word = words[index]
        run = _PYTHON_RUN_OPTION.fullmatch(word)
        if run:
            return index + (1 if run.group(2) else 2)
        if word == "--":
            return index + 2
        if not word.startswith("-") or word == "-":
            return index + 1
        index += 2 if word in _PYTHON_VALUE_OPTIONS else 1
    return index


def _spells_a_judged_call(argv: Sequence[str]) -> bool:
    """Whether *argv*, found among another program's arguments, names a caller or spells a write; a computed word there is no call Gaia reads."""
    return bool(split_caller(argv)[0]) or unnamed_write(argv) is not None


def _string_calls(text: str, depth: int) -> Iterator[Tuple[str, List[str]]]:
    if any(c.isspace() for c in text.strip()):
        yield from _calls(text, depth + 1)


def _calls(text: str, depth: int = 0, arguments: bool = True) -> Iterator[Tuple[str, List[str]]]:
    if depth > _MAX_DEPTH:
        return
    names: Set[str] = set()
    for command in simple_commands(resolve_cat_heredocs(text, keep_newlines=True)):
        _, words = program_words(command.words)
        names.update(_names_for_gaia(words))
        if words and words[0] in names:
            yield words[0], list(words[1:])
        yield from _calls_of(command.words, command.stdin, depth, arguments)


def _names_for_gaia(words: Sequence[str]) -> Iterator[str]:
    """The names an ``alias`` or ``hash -p`` in *words* makes run the gaia program."""
    if words[:2] == ["hash", "-p"] and len(words) > 3 and _gaia_argv(words, 2, False) is not None:
        yield from words[3:]
    for word in words[1:] if words[:1] == ["alias"] else ():
        name, _, value = word.partition("=")
        if value.split() and _gaia_argv(value.split(), 0, False) is not None:
            yield name


def _gaia_calls(command: str, cwd: Optional[str]) -> Iterator[Tuple[str, List[str]]]:
    """Yield ``(program word, arguments)`` of each gaia call *command* may make that this install's CLI runs."""
    for program, argv in _calls(command or ""):
        # Another install's own install/update is how it wires itself and predates --caller;
        # any other verb of it reaches this store and names its caller like ours.
        if _verb_path(split_caller(argv)[1]) in _SELF_WIRING and _another_install(program, cwd):
            continue
        yield program, argv


def _form(phrase: Tuple[str, ...], caller: str) -> str:
    return f"gaia {' '.join(phrase)} {CALLER_FLAG} {caller}"


def _judge(program: str, words: Sequence[str], agent_id: str) -> Optional[str]:
    expected = agent_id or MAIN_SESSION_CALLER
    who = f"this turn ({agent_id})" if agent_id else "the main session"
    named, _ = split_caller(words)
    wrong = [name.strip("'\"") for name in named if name.strip("'\"") != expected]
    if wrong:
        return (f"This gaia call names the caller {wrong[0]}, but it comes from {who}, "
                f"whose caller is {expected}. Name {CALLER_FLAG} {expected} and run it again.")
    phrase = unnamed_write(words) or (None if is_shell_resolved(program) else _unproven_write(words))
    if phrase is None:
        return None
    return (f"'gaia {' '.join(phrase)}' writes, and a gaia write names its caller. "
            f"Run it as `{_form(phrase, expected)}` followed by the rest of its "
            f"arguments as written.")


def check(command: str, agent_id: str, cwd: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Deny a gaia write whose ``--caller`` is not the payload's *agent_id*, or ``main`` when it has none."""
    for program, words in _gaia_calls(command, cwd):
        reason = _judge(program, words, agent_id)
        if reason:
            return False, reason
    return True, None


def _may_execute(word: str, first: bool) -> bool:
    name = os.path.basename(word)
    if word.startswith(("./", "../")) or _EXECUTION_PROGRAM.fullmatch(name) is not None or name in ("source", "."):
        return True
    return first and (word.startswith(("/", "~/")) or word.endswith(_SCRIPT_SUFFIXES) or name in _WRAPPERS)


def _executions(command: str, cwd: Optional[str]) -> Iterator[Tuple[str, Optional[str]]]:
    if "<<" in command:
        yield command, cwd
    for parsed in simple_commands(command):
        _, words = program_words(parsed.words)
        if not words or os.path.basename(words[0]) in _DATA_PROGRAMS:
            continue
        for index, word in enumerate(words):
            if not _may_execute(word, index == 0):
                continue
            argv = list(words[index:words.index(";", index) if ";" in words[index:] else len(words)])
            where = cwd
            if os.path.basename(word) in ("source", "."):
                argv[0] = "bash"
            elif word.startswith(("/", "~/")) and _EXECUTION_PROGRAM.fullmatch(os.path.basename(word)) is None:
                path = os.path.expanduser(word)
                if _read(Path(path)) is None:
                    continue
                where, argv[0] = os.path.dirname(path), "./" + os.path.basename(path)
            yield shlex.join(argv), where


def _script_texts(command: str, cwd: Optional[str]) -> Tuple[List[Tuple[str, str, bool]], Optional[str]]:
    texts: List[Tuple[str, str, bool]] = []
    seen: Set[str] = set()
    unread: Optional[str] = None
    queue = [(command, cwd)]
    while queue and len(seen) <= MAX_CALLEES:
        text, where = queue.pop(0)
        for execution, run_cwd in _executions(text, where):
            found = execution_texts(execution, run_cwd)
            if found is None:
                continue
            if found[1] and unread is None:
                unread = execution
            for label, body in found[0]:
                if label in seen or body == PARTIAL:
                    continue
                seen.add(label)
                directory = os.path.dirname(label) if os.path.isabs(label) else run_cwd
                texts.append((label, body, _is_python(label, body, execution)))
                if _is_shell_text(label, body):
                    queue.append((_MAKE_PREFIX.sub("", body), directory))
    return texts, unread


def _is_shell_text(label: str, text: str) -> bool:
    if _SHELL_TEXT.search(label) or _SHELL_SHEBANG.match(text):
        return True
    return not text.startswith("#!") and not label.startswith("<") and "." not in os.path.basename(label)


def _is_python(label: str, text: str, execution: str) -> bool:
    if not label.startswith("<"):
        return label.endswith(".py") or _PYTHON_SHEBANG.match(text) is not None
    program = heredoc_program(execution)
    try:
        name = program.interpreter if program else shlex.split(execution)[0]
    except (ValueError, IndexError):
        return False
    return _PYTHON.fullmatch(os.path.basename(name)) is not None


def _python_argvs(text: str) -> Iterator[Tuple[str, ...]]:
    """Each argv Python *text* hands a process call, read by the classifier's AST argv reader."""
    for tree in _python_views(text) or ():
        aliases = _AliasResolver()
        aliases.collect(tree)
        bindings = _argv_bindings(tree, aliases)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and aliases.resolve_call(node.func) in _ARGV_PROCESS_CALLS:
                argv = _literal_argv(node, bindings)
                if argv is not None:
                    yield argv


def _literal_program_calls(text: str) -> Iterator[List[str]]:
    return (argv for program, argv in _calls(text, 1, arguments=False) if not is_shell_resolved(program))


def _code_calls(text: str, backticks: bool) -> Iterator[List[str]]:
    """Each argv a program's code hands the gaia program as string literals, read to the bracket that closes the call."""
    for span in _BACKTICK_SPAN.findall(text) if backticks else ():
        yield from _literal_program_calls(span)
    for match in _LITERAL.finditer(text):
        value = match.group(2)
        if os.path.basename(value) != "gaia":
            if " " in value.strip():
                yield from _literal_program_calls(value.replace("`", " "))
            continue
        depth, end = 0, match.end()
        while end < len(text) and depth >= 0:
            depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(text[end], 0)
            end += 1
        yield [literal.group(2) for literal in _LITERAL.finditer(text, match.end(), end)]


def check_scripts(command: str, agent_id: str, cwd: Optional[str] = None) -> Tuple[bool, Optional[str]]:
    """Under a subagent's *agent_id*, judge every gaia call in the scripts *command* runs as :func:`check` judges a literal one."""
    if not agent_id:
        return True, None
    for label, text, python in _script_texts(command or "", cwd)[0]:
        directory = os.path.dirname(label) if os.path.isabs(label) else cwd
        if _is_shell_text(label, text):
            calls = list(_gaia_calls(_MAKE_PREFIX.sub("", text), directory))
        elif python:
            calls = [(program, words) for argv in _python_argvs(text)
                     for program, words in _gaia_calls(shlex.join(argv), directory) if not is_shell_resolved(program)]
        else:
            calls = [("gaia", argv) for argv in _code_calls(text, label.endswith(_BACKTICK_RUNS))]
        for program, words in calls:
            reason = _judge(program, words, agent_id)
            if reason:
                return False, f"{label} runs `gaia {shlex.join(words)[:160]}`. {reason}"
    return True, None


def runs_unread_script(command: str, cwd: Optional[str]) -> Optional[str]:
    """The execution of *command* that runs a file Gaia cannot read, which could reach gaia unseen; None when it runs none."""
    return _script_texts(command or "", cwd)[1]
