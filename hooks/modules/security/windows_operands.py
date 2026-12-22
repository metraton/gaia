"""The line as PowerShell and cmd read its paths: a backslash is a separator where a word names a file.

``config\\.env`` is a path and ``process\\.env`` a regex; only the argument position tells them apart.
A redirect target and an operand of a program that handles files, or that no guard models, are files.
A search pattern, a message, a printed value and a gaia option that names no file are text, where only
a rooted path (``canonical_path.rooted_reading``) is read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Tuple

from .canonical_path import command_name, rooted_reading

FILE, TEXT, PRINTED, COMMAND = "file", "text", "printed", "command"

_MAX_DEPTH = 12
_MAX_RESUMES = 16
_BLANKS = " \t\r"
_SEPARATORS = ";|&\n"
_REDIRECT = re.compile(r"(?:&>>|&>|>>|>&|>\||>|<<<|<&|<>|<)")
_BRACE_WORD = re.compile(r"\{[^\s{}]*\}")
_CMDLET = re.compile(r"[a-z]+-[a-z]\w*")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
_NOT_IN_A_PATH = re.compile(r"[<>|\n]|\\\"|^'[^']*\"")

_BLOCK_RUNNERS = frozenset({"foreach-object", "foreach", "%", "where-object", "where", "?", "invoke-command", "icm"})
_TEXT_RUNNERS = frozenset({"eval", "invoke-expression", "iex", "powershell", "pwsh", "npx", "uvx", "wsl"})
_BACKSLASH_LITERAL = frozenset({"sls", "findstr", "sc", "ac", "write"})
_OTHER_FILE_PROGRAMS = frozenset({
    "cd", "chdir", "sl", "pushd", "popd", "set-location", "push-location", "sqlite3", "sqlite",
})

_SEARCHERS = frozenset({
    "ag", "ack", "ugrep", "zgrep", "zegrep", "zfgrep", "bzgrep", "xzgrep", "pcregrep", "pcre2grep",
})
_NAME_SEARCHERS = frozenset({"fd", "fdfind", "locate", "pgrep", "pkill"})
_NO_GRAMMAR: Tuple[frozenset, frozenset, Dict[str, int], frozenset] = (frozenset(), frozenset(), {}, frozenset())
_FOLDER_OPTIONS = frozenset({"-C", "-c", "-R", "--repo"})
_FILE_FILTER_OPTIONS = {"ag": {"-G": 1, "--file-search-regex": 1, "--ignore": 1}}
_SEARCH_JUMP = "+/"
_VALUE_WRITERS = frozenset({"set-content", "sc", "add-content", "ac"})
_CONTENT_PARAMETERS = frozenset({"path", "literalpath", "encoding", "filter", "include", "exclude", "stream"})
_PRINTERS = frozenset({"echo", "printf"})
_TEXT_COMMANDS = frozenset({
    "write", "write-output", "write-host", "write-verbose", "write-warning", "write-error", "write-information",
    "write-debug", "[[", "expr", "case", "logger", "notify-send", "throw", "tr", "tldr", "get-help", "get-command",
})
_TEXT_OPTIONS = frozenset({
    "title", "body", "message", "description", "notes", "subject", "reason", "label", "labels", "prompt", "value",
    "inputobject", "jq", "jql", "q", "format", "jsonpath", "grep", "deselect", "query", "search", "user-agent",
    "set", "set-string", "selector", "match", "replace", "exclude", "exclude-dir", "extend-exclude",
})
_TEXT_OPTION_ENDING = re.compile(r"(?!no-).*(?:pattern|regexp?|filter)s?")
_COMPARISONS = frozenset({
    "match", "notmatch", "cmatch", "imatch", "replace", "creplace", "ireplace", "like", "notlike", "split", "csplit",
    "eq", "ne", "ceq", "cne", "contains", "notcontains",
})
_FILTER_PARAMETERS = frozenset({"value", "inputobject", "filter", "include", "exclude", "exclude-dir"})
_BODY_FLAGS = "--data --data-raw --data-binary --data-urlencode --header"
_FORGE_FLAGS = "-t -b -q -S -l -m -n --comment --add-label --remove-label"
_TRACKER_FLAGS = "-s --summary --comment --text"
_PICKAXE_FLAGS = "-S -G"
_FLAGS_BY_COMMAND: Dict[str, str] = {
    "gh": _FORGE_FLAGS, "gh gist": "-d", "gh repo": "-d", "gh label": "-d",
    "glab": _FORGE_FLAGS + " -d", "tea": _FORGE_FLAGS + " -d", "az": _FORGE_FLAGS + " -d",
    "acli": _TRACKER_FLAGS, "jira": _TRACKER_FLAGS, "linear": _TRACKER_FLAGS, "slackcat": "--text",
    "git commit": "-m", "git tag": "-m", "git merge": "-m", "git notes": "-m", "git stash": "-m",
    "git log": _PICKAXE_FLAGS, "git diff": _PICKAXE_FLAGS, "git show": _PICKAXE_FLAGS, "git rev-list": _PICKAXE_FLAGS,
    "git whatchanged": _PICKAXE_FLAGS, "git format-patch": _PICKAXE_FLAGS,
    "hg commit": "-m", "hg tag": "-m", "hg log": "-k", "jj": "-m",
    "pytest": "-k -m", "jest": "-t", "vitest": "-t", "mocha": "-g", "playwright": "-g", "rspec": "-e",
    "ctest": "-R -E", "go test": "-run -bench -skip -fuzz", "gradle": "--tests", "gradlew": "--tests",
    "mvn": "-Dtest", "mvnw": "-Dtest", "cargo nextest": "-E",
    "semgrep": "-e", "ast-grep": "-p", "sg": "-p", "stern": "-i -e --include", "jscodeshift": "--find --name",
    "cloc": "--match-f --not-match-f", "nodemon": "--ignore", "watchexec": "--ignore", "cspell": "--words",
    "eslint": "--rule", "invoke-scriptanalyzer": "-ExcludeRule -IncludeRule",
    "curl": "-d -H -A -u --json " + _BODY_FLAGS, "wget": "--post-data --header", "http": _BODY_FLAGS, "https": _BODY_FLAGS,
    "xh": _BODY_FLAGS, "less": "-p", "man": "-k", "journalctl": "-g", "fzf": "-q -f", "lnav": "-c", "openssl": "-subj",
    "gitleaks": "--log-opts", "nl": "-b", "tac": "-s", "split": "-p", "tree": "-I -P", "diff": "-I --ignore-matching-lines",
}
_PROMPT_PROGRAMS = frozenset({"claude", "gemini"})
_FLAGGED_PROGRAMS = frozenset(command.split()[0] for command in _FLAGS_BY_COMMAND)
_ASSIGNING_BUILTINS = frozenset({"alias", "declare", "export", "local", "readonly", "set", "trap", "typeset"})
_TEXT_OPERANDS = frozenset({"cargo test", "cargo bench", "cargo nextest", "gh label", "npm config"})
_PROMPT_COMMANDS = frozenset({"bq query", "codex exec", "opencode run"})
_PATTERN_OPERANDS: Dict[str, Tuple[int, Optional[int]]] = {
    "sd": (0, 2), "comby": (0, 2), "csplit": (1, None), "stern": (0, 1), "ngrep": (0, 1),
}
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun", "turbo"})
_EDITORS = frozenset({"vi", "vim", "nvim", "view"})
_FILE_NAME = re.compile(
    r"(?:file|path|dir|folder|config|conf|env|cert|key|cred|credentials|secret|source|src|input|output|dest|target|template"
    r"|db|database|store|log|data|script)s?$"
    r"|^-*(?:f|i|o|c|in|out|if|of)$", re.I,
)
_FIELD = re.compile(r"([\w.][\w.-]*)=")
_FILE_ADDRESS = re.compile(r"(?:^|=)fileb?:", re.I)
_ADDRESS = re.compile(r"(?:^|=)[a-z][a-z0-9+.-]+://|\?[\w.-]+=", re.I)
_GAIA_FILE_OPTION = re.compile(r"--(?:[a-z-]*-)?(?:file|path|dir|db|repo|target)")


@dataclass
class _Word:
    start: int
    end: int
    slashes: List[Tuple[int, str]] = field(default_factory=list)
    redirect: str = ""


@dataclass
class _Component:
    words: List[_Word]
    nested: List[Tuple[int, int]]
    end: int
    unclosed: bool = False


def windows_reading(command: str) -> Optional[str]:
    """*command* with the backslashes of its rooted paths, and of every word in a file position, as separators; None when none change."""
    if "\\" not in command:
        return None
    text = rooted_reading(command) or command
    edits: Dict[int, str] = {}
    _read(text, 0, len(text), edits)
    reading = "".join(edits.get(index, char) for index, char in enumerate(text)) if edits else text
    return reading if reading != command else None


def _read(text: str, start: int, end: int, edits: Dict[int, str], in_double: bool = False, depth: int = 0) -> None:
    resumes = 0
    while start < end:
        component = _component(text, start, end, in_double)
        literal = _backslash_is_literal(text, component) or component.unclosed
        if literal:
            component = _component(text, start, end, in_double, literal=True)
        payloads, resume = _apply(text, component, edits, literal, in_double, not literal and resumes < _MAX_RESUMES)
        resumes += resume is not None
        for inner_start, inner_end, quoted in payloads + [(*span, in_double) for span in component.nested]:
            if resume is not None and inner_start >= resume:
                continue
            if depth < _MAX_DEPTH:
                _read(text, inner_start, inner_end, edits, quoted, depth + 1)
            else:
                edits.update((at, "/") for at in range(inner_start, inner_end) if text[at] == "\\")
        start = max(resume or component.end, start + 1)


def _apply(
    text: str, component: _Component, edits: Dict[int, str], literal: bool, in_double: bool, may_resume: bool,
) -> Tuple[List[Tuple[int, int, bool]], Optional[int]]:
    """Edit each word by its role; the quoted command lines found, and where a later command only a Windows shell sees starts."""
    argv = [word for word in component.words if not word.redirect]
    roles = dict(zip(map(id, argv), _roles([text[word.start:word.end] for word in argv])))
    payloads: List[Tuple[int, int, bool]] = []
    for word in component.words:
        role = roles.get(id(word)) or (TEXT if word.redirect == "<<<" else FILE)
        if role == COMMAND:
            payloads.append((word.start + 1, word.end - 1, in_double or text[word.start] == '"'))
            continue
        resume = _edit(text, word, role, edits, literal, in_double, may_resume)
        if resume is not None:
            return payloads, resume
    return payloads, None


def _edit(
    text: str, word: _Word, role: str, edits: Dict[int, str], literal: bool, in_double: bool, may_resume: bool,
) -> Optional[int]:
    for index, quote in word.slashes:
        following = text[index + 1:index + 2]
        leading = index == word.start
        if following == '"' and in_double or role == PRINTED and not literal and following in ('"', "$", "`"):
            continue
        if following in ("'", '"') and (not quote and not literal or text[index - 1:index + 3] == r"'\''"):
            continue
        if role == TEXT:
            if literal and quote != "'" and (not following or following in _BLANKS + _SEPARATORS + '"'):
                edits[index] = ""
            continue
        if leading and following and following in _SEPARATORS + "()":
            continue
        doubled = index - 1 > word.start and text[index - 1] == "\\"
        edits[index] = "" if doubled else "/"
        after = text[index + 2:index + 3]
        if not may_resume:
            continue
        if not quote and following and following in _SEPARATORS:
            return index + 1
        if quote == '"' and following == '"' and (not after or after in _BLANKS + _SEPARATORS + ")"):
            return index + 2
    return None


def _component(text: str, start: int, end: int, in_double: bool, literal: bool = False) -> _Component:
    """The words of the command at *start*, each with its own backslashes; *literal* reads a backslash as no escape."""
    from ..tools.shell_parser import _HEREDOC_OPENER, _ansi_c_body, _heredoc_bodies_end, is_lone_ampersand

    words: List[_Word] = []
    nested: List[Tuple[int, int]] = []
    heredocs: List[Tuple[str, bool]] = []
    current: Optional[_Word] = None
    pending = ""
    unclosed = escaped = False
    i = start

    def close(at: int) -> None:
        nonlocal current
        if current is not None:
            current.end = at
            words.append(current)
            current = None

    def region(opened: int, opener: str, closer: str) -> int:
        stop = _closing(text, opened, end, opener, closer)
        nested.append((opened, stop))
        return min(stop + 1, end)

    while i < end:
        char = text[i]
        if char == "\\" and text.startswith("\n", i + 1) and current is None:
            i += 2
            continue
        if char in _BLANKS:
            close(i)
            i += 1
            continue
        if char == "\n":
            close(i)
            after = _heredoc_bodies_end(text, i + 1, heredocs) if heredocs else i + 1
            if heredocs and any(command_name(_unquoted(text[w.start:w.end])) in _shells() for w in words):
                nested.append((i + 1, min(after, end)))
            return _Component(words, nested, after, unclosed)
        if char == "#" and current is None:
            newline = text.find("\n", i, end)
            i = end if newline == -1 else newline
            continue
        opener = None if text.startswith("<<<", i) else _HEREDOC_OPENER.match(text, i, end)
        if opener:
            close(i)
            heredocs.append((next(g for g in opener.groups()[1:] if g is not None), opener.group(1) == "-"))
            i = opener.end()
            continue
        if text.startswith(("<(", ">("), i):
            close(i)
            i = region(i + 2, "(", ")")
            continue
        redirect = _REDIRECT.match(text, i, end)
        if redirect:
            if current is None or not text[current.start:i].isdigit():
                close(i)
            current, pending, i = None, redirect.group(0), redirect.end()
            continue
        if char in ";|" or (char == "&" and (text.startswith("&&", i) or is_lone_ampersand(text, i))):
            close(i)
            return _Component(words, nested, i + 1, unclosed)
        if char in ")}" and current is None:
            i += 1
            continue
        if current is None:
            current, pending = _Word(i, i, redirect=pending), ""
        if char == "(":
            i = region(i + 1, "(", ")")
        elif char == "{" and (_starts_block(text, words, current, i) or not _BRACE_WORD.match(text, i, end)):
            i = region(i + 1, "{", "}")
        elif char == "{":
            i = _BRACE_WORD.match(text, i, end).end()
        elif text.startswith("${", i) and text.find("}", i, end) != -1:
            i = text.find("}", i, end) + 1
        elif text.startswith("$(", i):
            i = region(i + 2, "(", ")")
        elif char == "`" and text.find("`", i + 1, end) != -1:
            i = region(i + 1, "", "`")
        elif text.startswith("$'", i):
            try:
                i = min(_ansi_c_body(text, i + 2)[1], end)
            except ValueError:
                i += 2
        elif char == "'":
            closing = text.find("'", i + 1, end)
            stop = i + 1 if closing == -1 else closing + 1
            unclosed = unclosed or closing == -1 and escaped
            current.slashes += [(at, "'") for at in range(i, stop) if text[at] == "\\"]
            i = stop
        elif char == '"' or (in_double and text.startswith('\\"', i)):
            i, closed = _double_quoted(text, i, end, current, nested, in_double, literal)
            unclosed = unclosed or not closed
        elif char == "\\":
            current.slashes.append((i, ""))
            escaped = escaped or text.startswith("'", i + 1)
            i = min(i + (1 if literal else 2), end)
        else:
            i += 1
    close(end)
    return _Component(words, nested, end, unclosed)


def _double_quoted(
    text: str, start: int, end: int, word: _Word, nested: List[Tuple[int, int]], in_double: bool, literal: bool,
) -> Tuple[int, bool]:
    mark = '\\"' if in_double else '"'
    slashes: List[Tuple[int, str]] = []
    i = start + len(mark)
    while i < end:
        if text.startswith(mark, i):
            word.slashes += slashes
            return i + len(mark), True
        if text.startswith("$(", i):
            stop = _closing(text, i + 2, end, "(", ")")
            nested.append((i + 2, stop))
            i = stop + 1
        elif text[i] == "\\":
            slashes.append((i, '"'))
            i += 1 if literal or in_double else 2
        else:
            i += 1
    return (start + len(mark), False) if literal else (end, False)


def _closing(text: str, i: int, end: int, opener: str, closer: str) -> int:
    depth = 1
    while i < end:
        char = text[i]
        if char in "'\"" and closer != "`":
            quote_end = text.find(char, i + 1, end)
            i = quote_end if quote_end != -1 else i
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if not depth:
                return i
        i += 1
    return end


def _starts_block(text: str, words: List[_Word], current: _Word, i: int) -> bool:
    program = command_name(text[words[0].start:words[0].end] if words else text[current.start:i])
    if program in _BLOCK_RUNNERS:
        return True
    return i == current.start and text[i + 1:i + 2] in (" ", "\t", "\n")


def _unquoted(raw: str) -> str:
    return raw.replace("'", "").replace('"', "")


def _backslash_is_literal(text: str, component: _Component) -> bool:
    argv = _program_argv([_unquoted(text[w.start:w.end]) for w in component.words if not w.redirect])
    program = command_name(argv[0]) if argv else ""
    return program in _BACKSLASH_LITERAL or _is_cmdlet(program)


def _is_cmdlet(program: str) -> bool:
    from .mutative_verbs import _PS_ALL_VERBS

    return bool(_CMDLET.fullmatch(program)) and program.split("-", 1)[0] in _PS_ALL_VERBS


def _leading(values: List[str]) -> int:
    """How many words come before the program: reserved words, assignments, and PowerShell's ``$x =``."""
    from ..tools.shell_commands import RESERVED_PREFIX

    index = 0
    while index < len(values):
        if values[index].startswith("$") and values[index + 1:index + 2] in (["="], ["+="]):
            index += 2
        elif values[index] in RESERVED_PREFIX or _ASSIGNMENT.match(values[index]):
            index += 1
        else:
            break
    return index


def _program_argv(values: List[str]) -> List[str]:
    return values[_leading(values):]


def _roles(raws: List[str]) -> List[str]:
    """What each argv word is: a file, text, text a printer shows, or a quoted command line a runner is handed."""
    lead = _leading([_unquoted(raw) for raw in raws])
    head = [TEXT if _NOT_IN_A_PATH.search(raw) else FILE for raw in raws[:lead]]
    return head + (_command_roles(raws[lead:]) if raws[lead:] else [])


def _command_roles(raws: List[str]) -> List[str]:
    from .data_heredoc import is_gaia_cli

    values = [_unquoted(raw) for raw in raws]
    program = command_name(values[0])
    if program == "find":
        return _find_roles(raws, values)
    if program in _runners():
        return _runner_roles(raws, values)
    if is_gaia_cli(values[0]):
        return [FILE] + [_gaia_role(values, index) for index in range(1, len(values))]
    positional = _positional_roles(program)
    if positional:
        return positional(program, values)
    if program in _file_programs():
        flags = _flags_at(values, 0)
        return [FILE] + [
            TEXT if values[index].startswith(_SEARCH_JUMP) or _filters(_option_of(values, index), flags) else FILE
            for index in range(1, len(values))
        ]
    return _unmodelled_roles(program, raws, values)


def _option_of(values: List[str], index: int) -> str:
    """The option whose value the word at *index* is: its own ``--name=``, else the word before it."""
    value = values[index]
    option = value if value.startswith("-") and ("=" in value or ":" in value) else values[index - 1]
    return re.split(r"[=:]", option, maxsplit=1)[0]


def _filters(option: str, flags: frozenset) -> bool:
    return option in flags or option.startswith("-") and option.lstrip("-").lower() in _FILTER_PARAMETERS


def _subcommand_index(values: List[str], start: int) -> int:
    return next((index for index in range(start + 1, len(values))
                 if not values[index].startswith("-") and values[index - 1] not in _FOLDER_OPTIONS), len(values))


def _flags_at(values: List[str], start: int) -> frozenset:
    from .cli_aliases import is_cli

    program = "gh" if start == 0 and is_cli(command_name(values[0]), "gh") else command_name(values[start])
    if program in _PROMPT_PROGRAMS:
        return frozenset({"-p"})
    if program not in _FLAGGED_PROGRAMS:
        return frozenset()
    subcommand = "".join(values[_subcommand_index(values, start):][:1])
    flags = _FLAGS_BY_COMMAND.get(program, "") + " " + _FLAGS_BY_COMMAND.get(f"{program} {subcommand}", "")
    return frozenset(flags.split())


def _positional_roles(program: str) -> "Optional[Callable[[str, List[str]], List[str]]]":
    from .sensitive_read_guard import _PROGRAM_TEXT_GRAMMARS

    if program in _PROGRAM_TEXT_GRAMMARS or program in _SEARCHERS or program in _NAME_SEARCHERS:
        return _search_roles
    if program in ("select-string", "sls"):
        return _select_string_roles
    if program == "findstr":
        return _findstr_roles
    if program in _VALUE_WRITERS:
        return _value_writer_roles
    if program in _PRINTERS:
        return lambda _program, values: [FILE] + [PRINTED] * (len(values) - 1)
    if program in _TEXT_COMMANDS:
        return lambda name, values: [FILE] + [
            FILE if name == "logger" and previous in ("-f", "--file") else TEXT for previous in values[:-1]
        ]
    if program in _PATTERN_OPERANDS:
        return _pattern_operand_roles
    return None


def _pattern_operand_roles(program: str, values: List[str]) -> List[str]:
    first, last = _PATTERN_OPERANDS[program]
    flags = _flags_at(values, 0)
    roles = [FILE]
    operands = 0
    for index in range(1, len(values)):
        option = _option_of(values, index)
        operand = not values[index].startswith("-") and (option in flags or not _FILE_NAME.search(option)
                                                         or not option.startswith("-"))
        pattern = operand and option not in flags and operands >= first and (last is None or operands < last)
        operands += operand and option not in flags
        roles.append(TEXT if pattern or option in flags else FILE)
    return roles


@lru_cache(maxsize=1)
def _shells() -> frozenset:
    from .shell_unwrapper import SHELLS

    return SHELLS | {"powershell", "pwsh", "cmd"}


@lru_cache(maxsize=1)
def _runners() -> frozenset:
    from .mutative_verbs import _COMMAND_WRAPPERS, _PREFIX_RUNNER_SUBCOMMANDS, COMMAND_EXECUTORS
    from .nested_executors import EXECUTOR_PROGRAMS
    from .shell_unwrapper import SHELLS

    return _TEXT_RUNNERS.union(
        _COMMAND_WRAPPERS, COMMAND_EXECUTORS, EXECUTOR_PROGRAMS, _PREFIX_RUNNER_SUBCOMMANDS, SHELLS, _BLOCK_RUNNERS,
    )


@lru_cache(maxsize=1)
def _file_programs() -> frozenset:
    from .gaia_db_write_guard import _COPY_WRITERS, _TRUNCATORS
    from .protected_path_guard import _FILESYSTEM_WRITE_COMMANDS
    from .sensitive_read_guard import _COPIERS, _LISTER_COMMANDS, _READER_COMMANDS

    return _OTHER_FILE_PROGRAMS.union(
        _COPY_WRITERS, _TRUNCATORS, _FILESYSTEM_WRITE_COMMANDS, _COPIERS, _LISTER_COMMANDS, _READER_COMMANDS,
    )


def _runner_roles(raws: List[str], values: List[str]) -> List[str]:
    """A runner's own words, then the roles of the first command among them whose text has a position."""
    from .data_heredoc import is_gaia_cli

    inner = next((index for index in range(1, len(values)) if values[index] == "find" or is_gaia_cli(values[index])
                  or _positional_roles(command_name(values[index]))), len(values))
    own = _unmodelled_roles(command_name(values[0]), raws[:inner], values[:inner])
    for index in range(1, inner):
        if raws[index][:1] in ("'", '"') and raws[index][-1:] == raws[index][:1] and re.search(r"\s", raws[index]):
            own[index] = COMMAND
    return own + (_command_roles(raws[inner:]) if inner < len(raws) else [])


def _find_roles(raws: List[str], values: List[str]) -> List[str]:
    from .protected_path_guard import _FIND_RUNS_OR_WRITES
    from .sensitive_read_guard import _FIND_PATTERN_FLAGS

    roles = [FILE] * len(values)
    index = 1
    while index < len(values):
        if values[index] in _FIND_PATTERN_FLAGS:
            roles[index + 1:index + 2] = [TEXT] * len(roles[index + 1:index + 2])
            index += 1
        elif values[index] in _FIND_RUNS_OR_WRITES and values[index].startswith(("-exec", "-ok")):
            stop = next((at for at in range(index + 1, len(values)) if values[at] in (";", "\\;", "+")), len(values))
            if stop > index + 1:
                roles[index + 1:stop] = _command_roles(raws[index + 1:stop])
            index = stop
        index += 1
    return roles


def _search_roles(program: str, values: List[str]) -> List[str]:
    """The program or pattern a searcher applies is text, given by an option or as its first operand; the rest are files."""
    from .sensitive_read_guard import _GREP_GRAMMAR, _PROGRAM_TEXT_GRAMMARS, _YQ_SUBCOMMANDS, _program_text_index

    default = _NO_GRAMMAR if program in _NAME_SEARCHERS else _GREP_GRAMMAR
    _letters, _switches, arities, program_options = _PROGRAM_TEXT_GRAMMARS.get(program, default)
    arities = {**arities, **_FILE_FILTER_OPTIONS.get(program, {})}
    roles = [FILE] * len(values)
    operands: List[int] = []
    given = False
    index = 1
    while index < len(values):
        value = values[index]
        name = value.partition("=")[0]
        short = value.startswith("-") and not value.startswith("--")
        letter = next((at for at, char in enumerate(value) if at and f"-{char}" in program_options), 0) if short else 0
        option = f"-{value[letter]}" if letter else name
        if value == "--":
            operands += range(index + 1, len(values))
            break
        if option in program_options:
            given = True
            names_file = option in ("-f", "--file", "--from-file")
            attached = "=" in value if not letter else len(value) > letter + 1
            index += not attached
            if not names_file and index < len(values):
                roles[index] = TEXT
        elif name in arities:
            count = 0 if "=" in value else arities[name]
            text = "file" not in name and "from" not in name and name != "-L"
            roles[index:index + count + 1] = [TEXT if text else FILE] * len(roles[index:index + count + 1])
            index += count
        elif name == "--files" and program == "rg":
            given = True
        elif value == "-" or not value.startswith("-"):
            operands.append(index)
        index += 1
    if program == "yq" and operands and values[operands[0]] in _YQ_SUBCOMMANDS:
        operands = operands[1:]
    bsd_suffix = program == "sed" and len(operands) > 2 and values[operands[0]] == "" and values[operands[0] - 1] == "-i"
    operands = operands[bsd_suffix:]
    lone_yq_file = program == "yq" and len(operands) == 1 and _program_text_index(program, values[1:]) is None
    if operands and not given and not lone_yq_file:
        roles[operands[0]] = TEXT
    return roles


def _parameter(value: str) -> str:
    return value[1:].partition(":")[0].lower() if value.startswith("-") else ""


def _select_string_roles(_program: str, values: List[str]) -> List[str]:
    named = any(_parameter(value).startswith("patt") for value in values[1:])
    roles = [FILE]
    expects = ""
    for index, value in enumerate(values[1:], start=1):
        parameter = _parameter(value)
        if index > 1 and values[index - 1].endswith(","):
            roles.append(roles[-1])
        elif parameter:
            pattern = parameter.startswith("patt")
            roles.append(TEXT if pattern else FILE)
            takes_value = pattern or parameter in _CONTENT_PARAMETERS or parameter in ("context", "culture", "inputobject")
            expects = (TEXT if pattern or parameter == "inputobject" else FILE) if takes_value and ":" not in value else ""
        elif expects:
            roles.append(expects)
            expects = ""
        else:
            roles.append(FILE if named else TEXT)
            named = True
    return roles


def _findstr_roles(_program: str, values: List[str]) -> List[str]:
    given = any(value[1:3].lower() in ("c:", "g:") for value in values[1:] if value[:1] in ("/", "-"))
    roles = [FILE]
    for value in values[1:]:
        switch = bool(re.match(r"[/-][A-Za-z]{1,8}(?::|$)", value))
        pattern = value[1:3].lower() == "c:" if switch else not given
        roles.append(TEXT if pattern else FILE)
        given = given or not switch
    return roles


def _value_writer_roles(_program: str, values: List[str]) -> List[str]:
    path_named = any(_parameter(value) in ("path", "literalpath") for value in values[1:])
    roles = [FILE]
    expects = ""
    for index, value in enumerate(values[1:], start=1):
        parameter = _parameter(value)
        if index > 1 and values[index - 1].endswith(","):
            roles.append(roles[-1])
        elif parameter:
            roles.append(TEXT if parameter == "value" else FILE)
            takes_value = parameter == "value" or parameter in _CONTENT_PARAMETERS
            expects = (TEXT if parameter == "value" else FILE) if takes_value and ":" not in value else ""
        elif expects:
            roles.append(expects)
            expects = ""
        else:
            roles.append(TEXT if path_named else FILE)
            path_named = True
    return roles


def _gaia_role(values: List[str], index: int) -> str:
    value, previous = values[index], values[index - 1]
    option = value.partition("=")[0] if value.startswith("--") else previous
    return FILE if _GAIA_FILE_OPTION.fullmatch(option) else TEXT


def _unmodelled_roles(program: str, raws: List[str], values: List[str]) -> List[str]:
    from .cli_aliases import is_cli
    from .mutative_verbs import INLINE_CODE_MAP

    forge = is_cli(program, "gh")
    flags = _flags_at(values, 0)
    code_options = INLINE_CODE_MAP.get(program, frozenset())
    subcommand = _subcommand_index(values, 0)
    if values[subcommand:subcommand + 1] == ["grep"]:
        return _unmodelled_roles(program, raws[:subcommand], values[:subcommand]) + _search_roles("grep", values[subcommand:])
    searching = values[subcommand:subcommand + 1] == ["search"]
    command = " ".join(["gh" if forge else program] + values[subcommand:subcommand + 1])
    compares = program in _BLOCK_RUNNERS or raws[0][:1] in tuple("$([@\"'")
    keeps_files = program in _ASSIGNING_BUILTINS or program in _runners() and any(
        command_name(value) in _file_programs() for value in values[1:])
    roles = [FILE]
    for index in range(1, len(raws)):
        value, previous = values[index], values[index - 1]
        if program in _runners() or program in INLINE_CODE_MAP and index == subcommand:
            flags = flags | _flags_at(values, index)
        if program in _SCRIPT_RUNNERS and value.partition(":")[0] == "test":
            flags = flags | {"-t"}
        name = _option_of(values, index)
        query = searching and index > subcommand and not value.startswith("-")
        text = (
            _takes_text(name, flags) or compares and name[:1] == "-" and name[1:].lower() in _COMPARISONS
            or index - 1 <= subcommand and (
                name in code_options or re.fullmatch(r"-[A-Za-z]{2,}", name) is not None and f"-{name[-1]}" in code_options)
            or query or value.startswith(_SEARCH_JUMP) or _NOT_IN_A_PATH.search(raws[index]) is not None
            or previous == "-c" and program in _EDITORS and value.startswith(("/", "?"))
            or index > subcommand and not value.startswith("-") and not _FILE_NAME.search(previous) and (
                command in _TEXT_OPERANDS and (previous == "--" or not previous.startswith("-"))
                or command in _PROMPT_COMMANDS and "\\ " in raws[index])
            or not keeps_files and _reads_as_text(value, name)
        )
        searching = searching and (forge or not query)
        roles.append(TEXT if text and not _names_a_sent_file(name, value) else FILE)
    return roles


def _takes_text(option: str, flags: frozenset) -> bool:
    if option in flags:
        return True
    name = option.lstrip("-").lower()
    if not option.startswith("-") or len(name) < 2 and not option.startswith("--"):
        return False
    return name in _TEXT_OPTIONS or _TEXT_OPTION_ENDING.fullmatch(name) is not None


def _reads_as_text(value: str, option: str) -> bool:
    if _ADDRESS.search(value):
        return True
    names_file = option.startswith("--") and option != "--env" and _FILE_NAME.search(option) is not None
    field = _FIELD.match(value)
    return field is not None and not names_file and not _FILE_NAME.search(field.group(1))


def _names_a_sent_file(option: str, value: str) -> bool:
    return (re.match(r"@|[\w.-]+=[@<]", value) is not None or _FILE_ADDRESS.search(value) is not None
            or option == "--data-urlencode" and "@" in value.partition("=")[0])
