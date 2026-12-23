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

from .canonical_path import command_name, floor_reading, rooted_reading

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
_MORE_SEARCH_OPTIONS: Dict[str, Tuple[str, str, str]] = {
    "grep": ("-y -u --no-group-separator", "", ""),
    "rg": ("-p -b -0 -. --pretty --stats --debug --files --no-config --no-messages --no-ignore-vcs --no-ignore-parent --no-ignore-global"
           " --no-ignore-dot --passthru --column --no-column --byte-offset --line-buffered --block-buffered --crlf"
           " --multiline-dotall --no-unicode --null-data --glob-case-insensitive --include-zero --auto-hybrid-regex"
           " --max-columns-preview --no-hidden --stop-on-nonmatch",
           "--color --engine --type-add --type-clear --context-separator --field-match-separator --hyperlink-format",
           "--ignore-file --pre --hostname-bin"),
    "ag": ("-S -Q -t -0 --nocolor --nogroup --noheading --numbers --hidden --literal --smart-case --case-sensitive --follow"
           " --vimgrep --stats --column --all-text --unrestricted --skip-vcs-ignores --js --ts --python --go --html --css --java"
           " --ruby --php --rust --cc --cpp --csharp --shell --json --yaml --sql",
           "-G --file-search-regex --ignore --ignore-dir --depth", "-p --path-to-ignore"),
    "ack": ("-S -Q --nocolor --nogroup --smart-case --literal --column --passthru --sort-files --js --ts --python --html --css"
            " --java --perl --ruby --php --rust --cc --cpp --csharp --shell --json --yaml --sql",
            "-t --type --ignore-dir", "--ackrc"),
    "ugrep": ("-S -Q -. --hidden --ignore-files --smart-case --pretty --stats --tree", "-t -O -g -J --file-type --glob --jobs", ""),
    "sed": ("--in-place", "", ""),
    "awk": ("-b -n --posix --re-interval --csv --lint", "", "-i -l --include --load"),
    "yq": ("-P -i -N -y -Y --prettyPrint --inplace --no-doc --colors --no-colors", "-o -p -I --output-format --input-format --indent", ""),
    "fd": ("-H -I -u -s -i -g -F -a -l -L -p -0 -1 -q --hidden --no-ignore --unrestricted --case-sensitive --ignore-case --glob --regex"
           " --fixed-strings --absolute-path --list-details --follow --full-path --print0 --quiet --strip-cwd-prefix",
           "-e -E -t -d -S -o -c -j --extension --exclude --type --max-depth --min-depth --size --owner --color --threads"
           " --changed-within --changed-before --max-results", "-C --base-directory --search-path --ignore-file"),
    "locate": ("-i -c -b -e -q -w -0 --ignore-case --count --basename --existing --wholename", "-l -n -r --limit --regexp", "-d --database"),
    "pgrep": ("-f -l -a -x -n -o -v -c -i -w -e --full --list-name --list-full --exact --newest --oldest --inverse --count --ignore-case",
              "-u -U -g -G -P -t -s -d -r --euid --uid --parent --terminal --signal", "-F --pidfile"),
}
_SEARCH_FAMILY = {
    **dict.fromkeys(("egrep", "fgrep", "zgrep", "zegrep", "zfgrep", "bzgrep", "xzgrep", "pcregrep", "pcre2grep"), "grep"),
    **dict.fromkeys(("gawk", "mawk", "nawk"), "awk"), "fdfind": "fd", "pkill": "pgrep",
}
_SIGNAL = re.compile(r"-(?:SIG)?[A-Z]{3,}\d?")
_SHORT_NUMBER = re.compile(r"-[A-Za-z]\d+")
_SPLAT = re.compile(r"@\w+")
_DOUBTFUL_PARAMETER = re.compile("[\u2012-\u2015\u2212]|\\\\?['\"]+-[A-Za-z]\\w*:?\\\\?['\"]")
_ITEM_THAT_MAY_BE_A_LINK = re.compile(r"(?i)(?:^| )(?:@\w+|-(?:it|ty)\w*(?::| |$)(?! ?(?:file|directory)(?: |$)))")
_FILE_VALUES = frozenset({"-L", "--slurpfile", "--rawfile", "--exclude-from"})
_SEARCH_JUMP = "+/"
_VALUE_WRITERS = frozenset({"set-content", "sc", "add-content", "ac"})
_PATH_PARAMETERS = frozenset({"path", "literalpath", "pspath", "lp"})
_CONTENT_PARAMETERS = _PATH_PARAMETERS | frozenset(
    "encoding enc filter include exclude stream credential context culture erroraction ea errorvariable ev warningaction wa warningvariable wv"
    " informationaction infa informationvariable iv outvariable ov outbuffer ob pipelinevariable pv progressaction proga".split()
)
_SWITCH_PARAMETERS = frozenset(
    "append asbytestream force nonewline passthru confirm cf whatif wi verbose vb debug db"
    " allmatches casesensitive list noemphasis notmatch quiet raw simplematch".split()
)
_PRINTERS = frozenset({"echo", "printf"})
_TEXT_COMMANDS = frozenset({
    "write", "write-output", "write-host", "write-verbose", "write-warning", "write-error", "write-information",
    "write-debug", "[[", "expr", "case", "logger", "notify-send", "throw", "tr", "tldr", "get-help", "get-command",
})
_TEXT_OPTIONS = frozenset({
    "title", "body", "message", "description", "notes", "label", "labels", "value", "format", "query", "set", "replace", "exclude",
})
_TEXT_OPTION_ENDING = re.compile(r"(?!no-).*(?:pattern|regexp?|filter)s?")
_COMPARISONS = frozenset({
    "match", "notmatch", "cmatch", "imatch", "replace", "creplace", "ireplace", "like", "notlike", "split", "csplit",
    "eq", "ne", "ceq", "cne", "contains", "notcontains",
})
_FILTER_PARAMETERS = frozenset({"value", "inputobject", "filter", "include", "exclude", "exclude-dir"})
_FORGE_FLAGS = "-t -b -S -l -m --comment --add-label --remove-label --subject --reason --search"
_FIELD_FLAGS = "-f -F --field --raw-field"
_TRACKER_FLAGS ="--summary --comment --text --jql"
_PICKAXE_FLAGS = "-S -G"
_FLAGS_BY_COMMAND: Dict[str, str] = {
    "gh": "-q -t --jq", "gh pr": _FORGE_FLAGS, "gh issue": _FORGE_FLAGS, "gh release": "-n", "gh gist": "-d", "gh repo": "-d",
    "gh label": "-d -S --search", "gh secret": "-b", "gh variable": "-b", "gh api": _FIELD_FLAGS, "gh workflow": _FIELD_FLAGS,
    "glab release": "-n",
    "glab mr": _FORGE_FLAGS + " -d", "glab issue": _FORGE_FLAGS + " -d", "glab snippet": "-t -d", "glab label": "-d", "glab repo": "-d",
    "tea issues": "-t -d", "tea issue": "-t -d", "tea pulls": "-t -d", "tea pull": "-t -d", "tea pr": "-t -d", "tea releases": "-t -n",
    "az repos": "-t -d", "az boards": "-d",
    "acli": _TRACKER_FLAGS, "acli jira": "-s", "jira": _TRACKER_FLAGS, "jira issue": "-s", "linear": _TRACKER_FLAGS, "slackcat": "--text",
    "git": "--grep --match", "svn": "--search", "helm": "--set-string", "kubectl": "--selector", "gws": "--q --subject","opencode": "--prompt",
    "black": "--extend-exclude", "ruff": "--extend-exclude", "flake8": "--extend-exclude", "scc": "--exclude-dir",
    "git commit": "-m", "git tag": "-m", "git merge": "-m", "git notes": "-m", "git stash": "-m",
    "git log": _PICKAXE_FLAGS, "git diff": _PICKAXE_FLAGS, "git show": _PICKAXE_FLAGS, "git rev-list": _PICKAXE_FLAGS,
    "git whatchanged": _PICKAXE_FLAGS, "git format-patch": _PICKAXE_FLAGS,
    "hg commit": "-m", "hg tag": "-m", "hg log": "-k", "jj": "-m",
    "pytest": "-k -m --deselect", "jest": "-t", "vitest": "-t", "mocha": "-g --grep", "playwright": "-g --grep", "rspec": "-e",
    "ctest": "-R -E", "go test": "-run -bench -skip -fuzz", "gradle": "--tests", "gradlew": "--tests",
    "mvn": "-Dtest", "mvnw": "-Dtest", "cargo nextest": "-E",
    "semgrep": "-e", "ast-grep": "-p", "sg": "-p", "stern": "-i -e --include --exclude", "jscodeshift": "--find --name",
    "cloc": "--match-f --not-match-f --exclude-dir", "nodemon": "--ignore", "watchexec": "--ignore", "cspell": "--words",
    "eslint": "--rule", "invoke-scriptanalyzer": "-ExcludeRule -IncludeRule",
    "curl": "-d -H -A -u --json --data --data-raw --data-binary --data-urlencode --header --user-agent",
    "wget": "--post-data --header --user-agent", "less": "-p", "man": "-k", "journalctl": "-g --grep", "fzf": "-q -f", "lnav": "-c", "openssl": "-subj",
    "gitleaks": "--log-opts", "nl": "-b", "tac": "-s", "split": "-p", "tree": "-I -P", "diff": "-I --ignore-matching-lines",
}
_PROMPT_PROGRAMS = frozenset({"claude", "copilot", "gemini"})
_FLAGGED_PROGRAMS = frozenset(command.split()[0] for command in _FLAGS_BY_COMMAND)
_ASSIGNING_BUILTINS = frozenset({"alias", "declare", "export", "local", "readonly", "set", "trap", "typeset"})
_TEXT_OPERANDS = frozenset({"cargo test", "cargo bench", "cargo nextest", "gh label", "npm config"})
_PROMPT_COMMANDS = frozenset({"bq query", "codex exec", "opencode run"})
_PROMPT_SWITCHES = frozenset(
    "--nouse_legacy_sql --dry_run --full-auto --ephemeral --json --skip-git-repo-check --quiet --continue".split()
)
_REGISTRIES = frozenset({"npm", "pnpm", "yarn", "apt", "apt-cache", "brew", "choco", "conda", "scoop", "winget"})
_REGISTRY_SWITCHES = frozenset({"--json", "--long", "--names-only", "--desc", "--exact"})
_RUNNER_SWITCHES = frozenset(
    "-- --rm --tty --interactive --privileged --preserve-env --null --no-run-if-empty --verbose --yes --exec --login --will-cite"
    " --line-buffer --nonblock --scope --wait --pipe --ignore-environment --foreground --no-install --frozen --locked --no-sync"
    " --offline --isolated".split()
)
_PATTERN_OPERANDS: Dict[str, Tuple[int, Optional[int], str, str]] = {
    "sd": (0, 2, "-F -s -p -A --fixed-strings --string-mode --preview --across", "-f -n --flags --max-replacements"),
    "comby": (0, 2, "-i -in-place -stdin -stdout -diff -json-lines -json-only-diff -match-only -count -review -sequential",
              "-config -templates -matcher -custom-metasyntax -rule -d -directory -extensions -exclude -exclude-dir -jobs -timeout"),
    "csplit": (1, None, "-k -s -q -z --keep-files --silent --quiet --elide-empty-files --suppress-matched",
               "-f -b -n --prefix --suffix-format --digits"),
    "stern": (0, 1, "-A -t --all-namespaces --timestamps --no-follow --only-log-lines --init-containers --ephemeral-containers",
              "--color -n -c -l -o -s -E --namespace --container --selector --output --since --tail --context --kubeconfig --config --template"),
    "ngrep": (0, 1, "-q -i -w -x -v -l -e -p -N -X -t -T -D -R -K", "-d -I -O -n -s -S -A -W -c -F -P"),
}
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun", "turbo"})
_EDITORS = frozenset({"vi", "vim", "nvim", "view"})
_FILE_NAME = re.compile(
    r"(?:file|path|dir|folder|config|conf|env|cert|key|cred|credentials|secret|source|src|input|output|dest|target|template"
    r"|db|database|store|log|data|script|home|root|location|cwd|uri|dsn|volume|mount|backup|cookie|identity|pem|artifact|document)s?$"
    r"|^-*(?:f|i|o|c|in|out|if|of|from|to|dst)$", re.I,
)
_FIELD = re.compile(r"(?:^|,)([\w.][\w.-]*)=")
_LOCAL_ADDRESS = re.compile(r"(?:^|[=:])(?:fileb?|sqlite\d?|duckdb):|(?:^|=)[a-z][\w+.-]*:///", re.I)
_HOST_ADDRESS = re.compile(
    r"(?:^|=)(?:\w+[:+])?(?:https?|wss?|ftps?|sftp|ssh|git|rsync|s3|gs|az|abfss?|docker|oci|postgres(?:ql)?|mysql|mariadb|mongodb"
    r"|rediss?|amqps?|nats|kafka|ldaps?|smtps?|imaps?|tcp|udp)(?:\+\w+)?://[^/\\]", re.I,
)
_QUERY = re.compile(r"[^\\?]*\?[\w.-]+=")
_QUERY_NAME = re.compile(r"[?&]([\w.-]+)=")
_STORE_FILE = re.compile(r"[\\/]gaia\.db(?:-wal|-shm|-journal)?(?=$|[?,;:])", re.I)
_GAIA_FILE_OPTION = re.compile(r"--(?:[a-z-]*-)?(?:file|path|dir|db|repo|target|manifest|artifact|tarball|cwd|worktree)")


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


def windows_readings(command: str) -> List[str]:
    """Every Windows reading a guard judges beside the line as written; the floor reading does not depend on any word's position."""
    return [reading for reading in (windows_reading(command), floor_reading(command)) if reading]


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
    if program in _VALUE_WRITERS or program == "sls" or _is_cmdlet(program) or program in _file_programs():
        if any(map(_DOUBTFUL_PARAMETER.match, raws[1:])):
            return [FILE] * len(raws)
        values = [value.strip(",") if raw[-1:] in ("'", '"') else value for raw, value in zip(raws, values)]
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
        if program in ("new-item", "ni") and _ITEM_THAT_MAY_BE_A_LINK.search(" ".join(values)):
            return [FILE] * len(values)
        return [FILE] + [
            TEXT if values[index].startswith(_SEARCH_JUMP) or _filters(_option_of(values, index, flags), flags) else FILE
            for index in range(1, len(values))
        ]
    return _unmodelled_roles(program, raws, values)


def _option_of(values: List[str], index: int, flags: frozenset) -> str:
    """The option whose value the word at *index* is: its own ``--name=``, else the word before it unless that one holds its value or may be one."""
    value, previous = values[index], values[index - 1]
    if value.startswith("-") and ("=" in value or ":" in value):
        return re.split(r"[=:]", value, maxsplit=1)[0]
    if not previous.startswith("-"):
        return previous
    before = values[index - 2] if index > 1 else ""
    if not re.fullmatch(r"[^=:]*:?", previous) or _filters(before, flags) or _is_a_text_option(before):
        return ""
    return previous.removesuffix(":")


def _filters(option: str, flags: frozenset) -> bool:
    return option in flags or option.startswith("-") and option.lstrip("-").lower() in _FILTER_PARAMETERS


def _subcommand_index(values: List[str], start: int) -> int:
    return next((index for index in range(start + 1, len(values))
                 if not values[index].startswith("-") and values[index - 1] not in _FOLDER_OPTIONS), len(values))


def _flags_at(values: List[str], start: int) -> frozenset:
    from .cli_aliases import is_cli

    program = "gh" if start == 0 and is_cli(command_name(values[0]), "gh") else command_name(values[start])
    if program in _PROMPT_PROGRAMS:
        return frozenset({"-p", "--prompt"})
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
            FILE if name == "logger" and (previous in ("-f", "--file") or value.startswith(("-f", "--file="))) else TEXT
            for previous, value in zip(values, values[1:])
        ]
    if program in _PATTERN_OPERANDS:
        return _pattern_operand_roles
    return None


def _pattern_operand_roles(program: str, values: List[str]) -> List[str]:
    first, last, switches, valued = _PATTERN_OPERANDS[program]
    text_options = _flags_at(values, 0)
    known_values, known = valued.split(), {"--", *switches.split(), *valued.split(), *text_options}
    roles = [FILE]
    expects = ""
    operands = 0
    understood = True
    for value in values[1:]:
        name, attached, _ = value.partition("=")
        if value.startswith("-") and value != "-":
            roles.append(TEXT if name in text_options else FILE)
            understood = understood and (name in known or _SHORT_NUMBER.fullmatch(name) is not None)
            expects = "" if attached else TEXT if name in text_options else FILE if name in known_values else ""
        elif expects:
            roles.append(expects)
            expects = ""
        else:
            roles.append(TEXT if understood and first <= operands and (last is None or operands < last) else FILE)
            operands += 1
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

    def runs(index: int) -> bool:
        previous = values[index - 1]
        if previous.startswith("--") and _may_take_a_value(previous, _RUNNER_SWITCHES):
            return False
        return values[index] == "find" or is_gaia_cli(values[index]) or _positional_roles(command_name(values[index])) is not None

    inner = next(filter(runs, range(1, len(values))), len(values))
    own = _unmodelled_roles(command_name(values[0]), raws[:inner], values[:inner])
    for index in range(1, inner):
        if raws[index][:1] in ("'", '"') and raws[index][-1:] == raws[index][:1] and re.search(r"[\s<>|;&()]", raws[index]):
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


@lru_cache(maxsize=None)
def _search_options(program: str) -> Dict[str, Tuple[int, str]]:
    """How many words each known option of *program* takes and what they are; COMMAND marks the option that gives the pattern."""
    from .sensitive_read_guard import _GREP_GRAMMAR, _PROGRAM_TEXT_GRAMMARS

    default = _NO_GRAMMAR if program in _NAME_SEARCHERS else _GREP_GRAMMAR
    letters, switches, arities, program_options = _PROGRAM_TEXT_GRAMMARS.get(program, default)
    more, texts, files = _MORE_SEARCH_OPTIONS.get(_SEARCH_FAMILY.get(program, program), ("", "", ""))
    return {
        **{f"-{letter}": (0, FILE) for letter in letters}, **{name: (0, FILE) for name in switches},
        **{name: (count, FILE if name in _FILE_VALUES else TEXT) for name, count in arities.items()},
        **{name: (1, FILE if name.strip("-").startswith("f") else COMMAND) for name in program_options},
        **{name: (0, FILE) for name in more.split()}, **{name: (1, TEXT) for name in texts.split()},
        **{name: (1, FILE) for name in files.split()},
    }


def _search_option(program: str, value: str) -> Optional[Tuple[str, int, str]]:
    """The option of *value* that takes a word, how many words after it are its own and their role; None when one is unknown."""
    options = _search_options(program)
    name, attached, _ = value.partition("=")
    if value.startswith("--"):
        count, role = options.get(name, (-1, FILE))
        return None if count < 0 else (name, 0 if attached else count, role)
    if value[1:].isdigit() or program in ("pgrep", "pkill") and _SIGNAL.fullmatch(value):
        return value, 0, FILE
    for at, letter in enumerate(value[1:], start=2):
        if letter == "i" and program == "sed":
            break
        if f"-{letter}" not in options:
            return None
        count, role = options[f"-{letter}"]
        if count:
            return f"-{letter}", count - (at < len(value)), role
    return value, 0, FILE


def _search_roles(program: str, values: List[str]) -> List[str]:
    """The pattern a searcher applies is text, given by an option or as its first operand unless an unknown option may take it; the rest are files."""
    from .sensitive_read_guard import _GREP_GRAMMAR, _PROGRAM_TEXT_GRAMMARS, _YQ_SUBCOMMANDS, _program_text_index

    gives_pattern = _PROGRAM_TEXT_GRAMMARS.get(program, _NO_GRAMMAR if program in _NAME_SEARCHERS else _GREP_GRAMMAR)[3]
    roles = [FILE] * len(values)
    operands: List[int] = []
    given = False
    index = 1
    while index < len(values):
        value = values[index]
        if value == "--":
            operands += range(index + 1, len(values))
            break
        if value == "-" or not value.startswith("-"):
            operands.append(index)
            index += 1
            continue
        option = _search_option(program, value)
        if option is None:
            given = given or not operands
        else:
            name, count, role = option
            given = given or name in gives_pattern or name == "--files"
            own = [TEXT if role in (TEXT, COMMAND) else FILE] * (count + 1)
            roles[index:index + count + 1] = own[:len(roles) - index]
            index += count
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


def _parameter_roles(values: List[str], positional: List[str], takes_text: "Callable[[str], bool]") -> List[str]:
    """A cmdlet's words: each value by its parameter, the rest by *positional* until a parameter nobody here knows, then files."""
    roles = [FILE]
    expects = ""
    for index, value in enumerate(values[1:], start=1):
        parameter = _parameter(value)
        if index > 1 and (values[index - 1].endswith(",") or value.startswith(",")):
            roles.append(roles[-1])
        elif parameter or _SPLAT.fullmatch(value):
            role = TEXT if takes_text(parameter) else FILE
            takes_value = role == TEXT or parameter in _CONTENT_PARAMETERS or value.endswith(":") and parameter in _SWITCH_PARAMETERS
            roles.append(role)
            expects = role if takes_value and not value.partition(":")[2] else ""
            positional = positional if takes_value or parameter in _SWITCH_PARAMETERS else []
        elif expects:
            roles.append(expects)
            expects = ""
        else:
            roles.append(positional[0] if positional else FILE)
            positional = positional[1:]
    return roles


def _select_string_roles(_program: str, values: List[str]) -> List[str]:
    named = any(_parameter(value).startswith("patt") for value in values[1:])
    return _parameter_roles(values, [] if named else [TEXT], lambda name: name.startswith("patt") or name == "inputobject")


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
    named = set(map(_parameter, values[1:]))
    content = [] if "value" in named else [TEXT]
    return _parameter_roles(values, content if named & _PATH_PARAMETERS else [FILE] + content, lambda name: name == "value")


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
    compares = program in _BLOCK_RUNNERS or raws[0].startswith(("$", "(", "[", "@", '"$'))
    if _is_cmdlet(program):
        flags = flags | {"-InputObject"}
    query_switches = _REGISTRY_SWITCHES if program in _REGISTRIES else frozenset()
    keeps_files = program in _ASSIGNING_BUILTINS or program in _runners() and any(
        command_name(value) in _file_programs() for value in values[1:])
    roles = [FILE]
    for index in range(1, len(raws)):
        value, previous = values[index], values[index - 1]
        if program in _runners() or program in INLINE_CODE_MAP and index == subcommand:
            flags = flags | _flags_at(values, index)
        if program in _SCRIPT_RUNNERS and value.partition(":")[0] == "test":
            flags = flags | {"-t"}
        name = _option_of(values, index, flags)
        operand = index > subcommand and not value.startswith("-")
        query = searching and operand and (forge or not _may_take_a_value(previous, query_switches))
        known_text = (
            name in flags or compares and name[:1] == "-" and name[1:].lower() in _COMPARISONS
            or index - 1 <= subcommand and (
                name in code_options or re.fullmatch(r"-[A-Za-z]{2,}", name) is not None and f"-{name[-1]}" in code_options)
            or query and forge or value.startswith(_SEARCH_JUMP) or _NOT_IN_A_PATH.search(raws[index]) is not None
            or previous == "-c" and program in _EDITORS and value.startswith(("/", "?"))
            or operand and not _FILE_NAME.search(previous) and (
                command in _TEXT_OPERANDS and not _may_take_a_value(previous)
                or command in _PROMPT_COMMANDS and "\\ " in raws[index] and not _may_take_a_value(previous, _PROMPT_SWITCHES))
        )
        assumed_text = query or _is_a_text_option(name) or not keeps_files and _reads_as_text(value, name)
        searching = searching and (forge or not operand)
        text = known_text or assumed_text and not (_STORE_FILE.search(value) and not re.search(r"\s", value))
        roles.append(TEXT if text and not _names_a_sent_file(name, value) else FILE)
    return roles


def _may_take_a_value(option: str, switches: frozenset = frozenset()) -> bool:
    return option.startswith("-") and option != "--" and "=" not in option and option not in switches


def _is_a_text_option(option: str) -> bool:
    name = option.lstrip("-").lower()
    return option.startswith("-") and len(name) > 1 and (name in _TEXT_OPTIONS or _TEXT_OPTION_ENDING.fullmatch(name) is not None)


def _reads_as_text(value: str, option: str) -> bool:
    if _HOST_ADDRESS.search(value):
        return True
    if "://" in value:
        return False
    names = _QUERY_NAME.findall(value) if _QUERY.match(value) else _FIELD.findall(value) if _FIELD.match(value) else []
    names_file = option.startswith("-") and len(option) > 2 and option != "--env" and _FILE_NAME.search(option) is not None
    return bool(names) and not names_file and not any(_FILE_NAME.search(name) for name in names)


def _names_a_sent_file(option: str, value: str) -> bool:
    own = value[len(option) + 1:] if value.startswith(f"{option}=") else value
    return (re.match(r"@|[\w.-]+=[@<]", value) is not None or _LOCAL_ADDRESS.search(value) is not None
            or option == "--data-urlencode" and "@" in own.partition("=")[0])
