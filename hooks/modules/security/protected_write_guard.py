"""Refuse a line that shows a protected path to a program not proven to only read it.

Not judged: a script or inline code an interpreter runs, a command run on another machine or container, a wildcard,
and a path built at run time.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import os
import posixpath
import re
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, Iterator, List, Optional, Sequence, Tuple

from .canonical_path import canonical_path, command_name, program_identity
from .cli_aliases import is_cli
from .data_heredoc import is_gaia_cli
from .flag_classifiers import AWK_PROGRAMS
from .gaia_db_write_guard import _GAIA_DB_FILE_NAMES, _store_files
from .mutative_verbs import (
    _COMMAND_WRAPPERS,
    _POWERSHELL_INTERPRETERS,
    _PREFIX_RUNNER_SUBCOMMANDS,
    _PREFIX_RUNNER_VALUE_FLAGS,
    _PS_INTERPRETER_VALUE_FLAGS,
    COMMAND_EXECUTORS,
    _executor_grammar_payload,
    _gaia_worktrees_root,
    _scratch_entry,
    _short_bundle_ends_in_value_flag,
    _split_string_flag,
    _WrapperGrammar,
)
from .nested_executors import nested_run
from .protected_path_guard import (
    _COPIER_GRAMMARS,
    _GIT_READ_SUBCOMMANDS,
    _GIT_VALUE_OPTIONS,
    _SED_WRITE_COMMAND,
    INTERPRETERS,
    _brace_spellings,
    operand_place,
)
from .protected_paths import install_roots_ignored, is_protected_hook_path
from .shell_unwrapper import SHELLS
from .visible_commands import LITERAL_DOLLAR, Command, Word, visible_commands
from .windows_operands import _COMPARISONS, TEXT, _search_roles

PATH_RULE, STORE_RULE = "floor.protected-path", "floor.gaia-db-write"

_WIRING, _STORE, _WIRING_FOLDER, _STORE_FOLDER = "wiring", "store", "wiring-folder", "store-folder"
_STORE_FOLDER_NAME = "store-folder-name"
_FOLDERS = frozenset({_WIRING_FOLDER, _STORE_FOLDER, _STORE_FOLDER_NAME})
_HOME_FOLDER = re.compile(r"(?:^|/)(?:home|users)/[^/]+$|^/root$")
_SHORT_NAMES = (".claude", "settings.json", "settings.local.json", *sorted(_GAIA_DB_FILE_NAMES))
_NAMES_A_PATTERN_MAY_MATCH = ("settings.json", "settings.local.json", "hooks", *sorted(_GAIA_DB_FILE_NAMES))
_MAX_DEPTH = 12
_MAX_VALUES = 8


def _names(text: str) -> FrozenSet[str]:
    return frozenset(text.split())


_RESERVED = _names("if then elif else do while until ! { } try catch finally return begin process end not done fi")
_TEXT_PROGRAMS = _names(
    "echo printf write-output write-host write-verbose write-warning write-error write-information write-debug write"
    " [[ [ test expr true false : sleep wait exit break continue shift logger notify-send throw case esac switch"
    " function select fi done unset kill jobs help man tldr type which hash get-help get-command unalias ulimit umask"
)
_ASSIGNERS = _names("export declare local readonly typeset alias set")
_FOLDER_MOVES = _names("cd chdir sl pushd set-location push-location")
_READERS = _names(
    "cat head tail less more view ls ll dir vdir stat file wc grep egrep fgrep zgrep zegrep zfgrep bzgrep xzgrep"
    " pcregrep pcre2grep rg ag ack ugrep diff cmp comm du df readlink realpath tree jq cut tr nl tac rev od xxd"
    " hexdump hexyl strings base64 base32 md5sum sha1sum sha224sum sha256sum sha384sum sha512sum shasum b2sum cksum sum"
    " basename dirname sort uniq column fold fmt paste join bat batcat zcat bzcat xzcat zstdcat source . date lsof"
    " getfacl getfattr lsattr namei pwd findstr fc comp where colordiff delta difft iconv yq sdiff vimdiff"
    " pytest py.test mypy pyright pylint flake8 pyflakes bandit shellcheck yamllint actionlint jsonlint eslint prettier"
    " ruff shfmt gofmt markdownlint stylelint biome semgrep trivy gitleaks cloc tokei scc jest vitest mocha bats tsc"
    " clang-format json.tool py_compile ast tokenize unittest pdb"
    " curl wget claude codex opencode opencode2 gemini copilot"
    " get-content gc get-item gi get-childitem gci get-itemproperty gp get-itempropertyvalue gpv get-acl get-filehash"
    " get-member gm get-location gl get-date get-process test-path test-json select-string sls select-object"
    " where-object ? sort-object measure-object measure-command group-object compare-object convertfrom-json"
    " convertto-json convertfrom-csv convertto-csv convertto-html format-table ft format-list fl format-wide fw"
    " format-custom format-hex out-string out-host out-null out-gridview resolve-path rvpa split-path join-path"
    " convert-path import-csv ipcsv import-clixml import-powershelldatafile import-module foreach-object % foreach"
    " invoke-webrequest iwr invoke-restmethod irm start-job set-alias set-variable"
)
_CURL_OUTPUTS = _names(
    "-o --output --output-dir -c --cookie-jar -D --dump-header --trace --trace-ascii --stderr --libcurl --etag-save"
)
_OUTPUT_OPTIONS: Dict[str, FrozenSet[str]] = {
    "sort": _names("-o --output"), "tree": _names("-o"), "less": _names("-o -O --log-file --LOG-FILE"),
    "diff": _names("--output"), "iconv": _names("-o --output"), "sdiff": _names("-o --output"), "base64": _names("-o"),
    "pytest": _names("--junitxml --junit-xml --basetemp --log-file"), "eslint": _names("-o --output-file"),
    "ruff": _names("-o --output-file"), "semgrep": _names("-o --output"), "trivy": _names("-o --output"),
    "gitleaks": _names("-r --report-path"), "biome": _names("--reporter-file"), "tsc": _names("--outFile --outDir"),
    "curl": _CURL_OUTPUTS,
    "wget": _names("-O -P -o -a --output-document --directory-prefix --output-file --append-output --save-cookies"),
}
_LANDING_OPTIONS = {"curl": _names("--output-dir"), "wget": _names("-P --directory-prefix")}
_WRITING_SWITCHES: Dict[str, FrozenSet[str]] = {
    "yq": _names("-i --inplace --in-place"), "prettier": _names("-w --write"), "eslint": _names("--fix"),
    "ruff": _names("--fix --unsafe-fixes format"), "shfmt": _names("-w --write"), "gofmt": _names("-w"),
    "markdownlint": _names("-f --fix"), "stylelint": _names("--fix"), "jsonlint": _names("-i --in-place"),
    "semgrep": _names("--autofix"), "biome": _names("--write --apply --fix"), "clang-format": _names("-i"),
}
_READING_SWITCHES: Dict[str, FrozenSet[str]] = {
    **dict.fromkeys(("black", "isort"), _names("--check --diff --check-only -c")),
    **dict.fromkeys(
        ("gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd", "unzstd", "lz4"),
        _names("-c --stdout --to-stdout -k --keep -t --test -l --list"),
    ),
    "patch": _names("--dry-run"), "unzip": _names("-l -t -p -Z -v"),
}
_SECOND_OPERAND_WRITTEN = {"uniq": _names("-f -s -w"), "xxd": _names("-l -s -c -g -o -n -R"), "json.tool": _names("--indent")}
_POWERSHELL_OUTPUTS = _names("invoke-webrequest iwr invoke-restmethod irm")
_PIPED_TARGETS = _names(
    "remove-item ri rm del erase rd rmdir move-item mi mv move rename-item rni ren clear-content clc clear-item cli set-itemproperty sp"
)

_TRANSFER_VALUES: Dict[str, FrozenSet[str]] = {
    "cp": _COPIER_GRAMMARS["cp"][2], "mv": _names("-S --suffix"), "ln": _names("-S --suffix"),
    "rsync": _COPIER_GRAMMARS["rsync"][2],
    "install": _names("-m --mode -o --owner -g --group -S --suffix"), "scp": _names("-i -o -P -F -J -l -c -S -D -X"),
    **dict.fromkeys(("copy", "xcopy", "move", "mklink", "ren", "rename"), frozenset()),
}
_TRANSFER_SWITCHES: Dict[str, FrozenSet[str]] = {
    "cp": _COPIER_GRAMMARS["cp"][1], "rsync": _COPIER_GRAMMARS["rsync"][1],
    "mv": _names("--force --interactive --no-clobber --update --verbose --backup --no-target-directory"),
    "install": _names("--directory --compare --backup --preserve-timestamps --strip --verbose --no-target-directory"),
}
_TRANSFER_LETTERS = {
    "cp": _COPIER_GRAMMARS["cp"][0], "rsync": _COPIER_GRAMMARS["rsync"][0], "mv": frozenset("bfinuvTZ"),
    "install": frozenset("bcCdDpsvTZ"), "scp": frozenset("346ABCpqrRTvO"),
}
_UNSIGNED_COPIERS = _names("rsync scp xcopy robocopy unzip 7z 7za 7zz")
_HARNESS_NAMES = (".claude", ".gaia")
_SESSION_FOLDER = re.compile(r"/\.gaia/(?:tmp|scratch)/(?!(?:.*/)?\.(?:claude|gaia)(?:/|$))")
_CONTENTS_ONLY = re.compile(r"(?:.*/)?\.{0,2}")
_RSYNC_WRITES_NOTHING = re.compile(
    "--dry-run|--list-only|-[^-%s]*n.*" % "".join(option[1] for option in _COPIER_GRAMMARS["rsync"][2] if len(option) == 2)
)
_MOVERS = _names("mv move ren rename ln mklink")
_POWERSHELL_COPIES = _names("copy-item cpi")
_POWERSHELL_MOVES = _names("move-item mi rename-item rni")
_POWERSHELL_SWITCHES = _names("recurse force passthru container confirm whatif verbose update asbytestream nonewline append")
_POWERSHELL_NAMED = re.compile(r"-(?:dest|path|literalpath|lp$)", re.I)
_VALUE_WRITERS = _names("set-content sc add-content ac new-item ni out-file")

_GIT_LEAVES_FILES = _GIT_READ_SUBCOMMANDS | _names(
    "add commit push fetch tag branch notes remote reflog archive format-patch reset update-index merge rebase"
    " cherry-pick revert pull hash-object var version help bisect whatchanged range-diff diff-tree diff-index diff-files"
    " difftool fsck gc prune stage ls-remote verify-commit verify-tag show-branch cherry credential update-ref"
    " symbolic-ref write-tree commit-tree mktree interpret-trailers"
)
_GIT_TEXT_OPTIONS = {
    "stash": _names("-m --message"), "clean": _names("-e --exclude"), "apply": _names("--include --exclude"),
    "restore": _names("-s --source"), "checkout": _names("-b -B --conflict"), "submodule": _names("-b --name"),
    "worktree": _names("-b -B --reason"), "clone": _names("-b --branch -c --config -o --origin --depth"),
}
_GH_WRITERS = frozenset({
    ("release", "download"), ("run", "download"), ("repo", "clone"), ("gist", "clone"), ("attestation", "download"),
    ("codespace", "cp"), ("cs", "cp"),
})
_SERVICE_CLIS = _names(
    "aws gcloud az bq gsutil kubectl oc helm terraform tofu docker podman flux argocd acli jira glab tea linear gws vault"
)
_SERVICE_COPIES = frozenset({
    ("docker", "cp"), ("podman", "cp"), ("kubectl", "cp"), ("oc", "cp"), ("gsutil", "cp"), ("gsutil", "mv"),
    ("gsutil", "rsync"), ("aws", "s3", "cp"), ("aws", "s3", "mv"), ("aws", "s3", "sync"), ("gcloud", "storage", "cp"),
    ("gcloud", "storage", "mv"), ("gcloud", "storage", "rsync"), ("docker", "container", "cp"),
})
_CONTAINER_RUNS = _names("run exec compose build buildx")
_OUTPUT_OPTION = re.compile(
    r"-o|-O|--?(?:[\w-]+-)?(?:out|outfile|output|dest|destination|save|download)(?:-(?:file|dir|path|directory|folder))?"
)
_WSL = _WrapperGrammar(value_flags=_names("-d --distribution -u --user --cd --shell-type"))
_WRAPPER_OUTPUTS = {"time": _names("-o --output"), "strace": _names("-o --output"), "ltrace": _names("-o --output")}
_FIND_COMMANDS = _names("-exec -execdir -ok -okdir")
_FIND_OUTPUTS = _names("-fprint -fprint0 -fprintf -fls")
_NAME_PRINTERS = _names(
    "echo printf ls dir gci gi get-item get-childitem write-output resolve-path realpath readlink locate join-path convert-path"
    " cygpath wslpath"
)
_NAME_FILTERS = _names(
    "grep egrep fgrep rg sort uniq head tail sed tr cut tee where-object ? where select-object sort-object foreach-object % awk xargs"
)
_LISTS_FILES = re.compile(r"-[A-Za-z]*[lL][A-Za-z]*|--files\S*|--name-only")
_READING_MEMBERS = re.compile(
    r"(?:read|exists|get|tostring|combine|contains|startswith|endswith|replace|split|trim|join|match|parse|load|equals"
    r"|format|substring|indexof|toupper|tolower|openread|opentext|where|foreach|isnullor)", re.I,
)
_TAR_VALUE_LETTERS = frozenset("fCbXTIKHVg")
_TAR_VALUE_OPTIONS = _names(
    "--file --directory --exclude --exclude-from --files-from --transform --use-compress-program --owner --group --mode"
    " --mtime --sort --strip-components"
)

_ASSIGNED = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.S)
_POWERSHELL_VARIABLE = re.compile(r"\$(?:\w+:)?([A-Za-z_]\w*)(?:\+?=(.*))?", re.S)
_VARIABLE = re.compile(
    r"\$\{(?:env:)?([A-Za-z_]\w*)(?:\[[@*\d]+\])?\}|\$(?:env:)?([A-Za-z_]\w*)(?:\.(?:FullName|PSPath|Path)\b)?|%([A-Za-z_]\w*)%", re.I,
)
_URL = re.compile(r"(?!file:)[A-Za-z][\w+.-]+://", re.I)
_REMOTE = re.compile(r"(?!file:)[\w.@-]{2,}:", re.I)
_PROVIDER = re.compile(r"^[\w.\\/]*FileSystem::", re.I)
_OPTION_VALUE = re.compile(r"(?:--?|/)[\w.-]+[=:](.*)", re.S)
_AWK_OUTPUT = re.compile(r"""(?:>>?|\|&?)\s*"([^"]+)\"""")
_PRINTS_TO = re.compile(r"print[^;}]*>")
_SED_IN_PLACE = re.compile(r"--in-place\S*|-[nErsuz]*i\S*")
_RUNS_AS_TEXT = re.compile(r"[\s<>&|]")


@dataclass(frozen=True)
class Refusal:
    """Why a line is refused: the guard *rule* and the *reason* the caller shows."""

    rule: str
    reason: str


@dataclass(frozen=True)
class _Hit:
    path: str
    kind: str
    program: str


def _shown(word: Word) -> Tuple[str, ...]:
    """The path spellings of *word*: as bash passes it and as Windows reads it, with one kind of slash."""
    return tuple(dict.fromkeys(value.replace("\\", "/") for value in (word.typed, word.text)))


def _raw(word: Word) -> str:
    """The text a second shell receives for *word*."""
    return (word.text if word.quoted else word.typed).replace(LITERAL_DOLLAR, "$")


def _cut(word: Word, start: int) -> Word:
    return Word(word.text[start:], word.typed[start:], quoted=word.quoted)


def _joined(folder: Word, name: str) -> Word:
    base = folder.typed.replace("\\", "/").rstrip("/")
    return Word(f"{base}/{name}", f"{base}/{name}")


def _unslashed(word: Word) -> Word:
    return Word(word.text.rstrip("/"), word.typed.rstrip("/"), quoted=word.quoted)


def _base(word: Word) -> str:
    return re.split(r"[/:]", word.typed.replace("\\", "/").rstrip("/"))[-1]


def _is_option(word: Word) -> bool:
    return word.text.startswith("-") and len(word.text) > 1


def _has_switch(args: Iterable[Word], switches: FrozenSet[str]) -> bool:
    letters = {switch[1] for switch in switches if len(switch) == 2}
    for word in args:
        text = word.text
        if text.split("=", 1)[0] in switches:
            return True
        if text.startswith("-") and text[1:].isalpha() and letters & set(text[1:]):
            return True
    return False


def _values_of(args: Sequence[Word], options: FrozenSet[str]) -> Iterator[Word]:
    """The value of each of *options* in *args*: the next word, after ``=``, or attached to a short option."""
    letters = {option[1] for option in options if len(option) == 2}
    for index, word in enumerate(args):
        name, equals, _ = word.text.partition("=")
        following = args[index + 1:index + 2]
        if name in options:
            yield from [_cut(word, len(name) + 1)] if equals else following
        elif _is_option(word) and not word.text.startswith("--"):
            at = next((at for at, letter in enumerate(word.text) if at and letter in letters), None)
            if at is not None:
                yield from [_cut(word, at + 1)] if word.text[at + 1:] else following


def _operands(args: Sequence[Word], value_options: FrozenSet[str] = frozenset()) -> List[Word]:
    """The words of *args* that are neither an option nor the value of one of *value_options*."""
    found: List[Word] = []
    skip = options_end = False
    for word in args:
        if skip:
            skip = False
        elif options_end or not _is_option(word):
            found.append(word)
        elif word.text == "--":
            options_end = True
        else:
            skip = word.text in value_options
    return found


def _pieces(spelling: str) -> Iterator[str]:
    """Every part of one argument that may be a path: itself, an option's value, an attached tail, a list item."""
    if _URL.match(spelling):
        return
    parts = [spelling]
    option = _OPTION_VALUE.fullmatch(spelling)
    if option:
        parts.append(option.group(1))
    elif not spelling.startswith("-") and "=" in spelling:
        parts.append(spelling.split("=", 1)[1])
    if spelling.startswith("-") and not spelling.startswith("--"):
        parts += [spelling[at:] for at in range(2, min(len(spelling), 8))]
    for part in parts:
        part = part.lstrip("@<").strip("'\"")
        yield part
        if "," in part:
            yield from (item.strip(" '\"") for item in part.split(","))


def _holds_store_name(canonical: str) -> bool:
    return canonical.rsplit("/", 1)[-1] in _GAIA_DB_FILE_NAMES and canonical.split("/")[-2:-1] == [".gaia"]


@functools.lru_cache(maxsize=1)
def _stores() -> Tuple[str, ...]:
    return _store_files()


def _is_store_file(path: str) -> bool:
    if _holds_store_name(posixpath.normpath(canonical_path(path, _SHORT_NAMES))):
        return True
    real = os.path.realpath(path)
    stores = _stores()
    if real in stores or _holds_store_name(canonical_path(real, _SHORT_NAMES)):
        return True
    try:
        identity = os.stat(real)
    except OSError:
        return False
    for store in stores:
        with contextlib.suppress(OSError):
            if os.path.samestat(identity, os.stat(store)):
                return True
    return False


def _folder_kind(path: str) -> str:
    canonical = posixpath.normpath(canonical_path(path, _SHORT_NAMES))
    if posixpath.basename(canonical) == ".claude":
        return _WIRING_FOLDER
    if os.path.realpath(path) in {os.path.dirname(store) for store in _stores()}:
        return _STORE_FOLDER
    if posixpath.basename(canonical) != ".gaia":
        return ""
    in_a_home = canonical == ".gaia" or _HOME_FOLDER.search(posixpath.dirname(canonical))
    return _STORE_FOLDER if in_a_home or os.path.lexists(os.path.join(path, "gaia.db")) else _STORE_FOLDER_NAME


def _innermost_harness_folder(path: str) -> str:
    stores = _store_folders()
    for reading in (path, os.path.realpath(path)):
        folder, above = "", posixpath.normpath(reading.replace("\\", "/"))
        while above != folder:
            folder, above = above, posixpath.dirname(above)
            canonical = canonical_path(folder, _HARNESS_NAMES)
            if posixpath.basename(canonical) in _HARNESS_NAMES or canonical in stores:
                return folder
    return ""


def _store_folders() -> FrozenSet[str]:
    return frozenset(canonical_path(os.path.dirname(store)) for store in _stores())


def _in_use(folder: str, places: Iterable[str]) -> bool:
    """True when a host reads *folder*: the home's, a store, one beside a ``.git``, or one at or above one of *places*."""
    parent = posixpath.dirname(folder)
    root = canonical_path(parent).rstrip("/")
    above = any((canonical_path(place) + "/").startswith(root + "/") for place in places if place)
    in_home = root == canonical_path(os.path.expanduser("~"))
    return above or in_home or canonical_path(folder) in _store_folders() or os.path.lexists(os.path.join(parent, ".git"))


def _is_throwaway(path: str) -> bool:
    real = os.path.realpath(path)
    return bool(_SESSION_FOLDER.search(canonical_path(real))) or _scratch_entry(real) is not None or _gaia_worktrees_root(real) is not None


def _is_sentence(place: str, cwd: str) -> bool:
    """True for a relative word whose first segment holds a blank and is no folder: prose that ends in a path."""
    first, slash, _ = place.partition("/")
    return bool(slash and re.search(r"\s", first)) and not os.path.isdir(os.path.join(cwd, first))


@functools.lru_cache(maxsize=None)
def _protection(piece: str, cwd: str) -> str:
    """What protected thing *piece* names, seen from *cwd*; empty for none."""
    piece = _PROVIDER.sub("", piece)
    if not piece or "\n" in piece or "\0" in piece or _URL.match(piece) or _REMOTE.match(piece):
        return ""
    place = operand_place(piece)
    if _is_sentence(place, cwd):
        return ""
    readings = [place]
    if cwd and not os.path.isabs(place):
        anchored = os.path.join(cwd, place)
        if re.search(r"[./]", place) or os.path.lexists(anchored):
            readings.append(anchored)
    for reading in readings:
        if is_protected_hook_path(reading):
            return _WIRING
        if _is_store_file(reading):
            return _STORE
        folder = _folder_kind(reading)
        if folder:
            return folder
    return ""


def _after_wrapper(args: Sequence[Word], grammar: _WrapperGrammar) -> Optional[int]:
    """Where the command a wrapper runs starts in *args*; None when the wrapper only looks a name up."""
    positionals, title = grammar.positionals, grammar.window_title
    index = 0
    while index < len(args):
        token = args[index].text.lower() if grammar.windows_switches else args[index].text
        if token == "--" or token in grammar.terminators:
            return index + 1
        if title and args[index].quoted:
            title, index = False, index + 1
            continue
        title = False
        if grammar.windows_switches and re.fullmatch(r"/[a-z?]+(?::\S*)?", token) or not grammar.windows_switches and _is_option(args[index]):
            if token in grammar.lookup_flags:
                return None
            if _split_string_flag(token, grammar):
                return index
            takes_value = token in grammar.value_flags or _short_bundle_ends_in_value_flag(token, grammar.value_flags)
            index += 2 if takes_value else 1
        elif positionals and not _ASSIGNED.match(token):
            positionals, index = positionals - 1, index + 1
        else:
            break
    return index


def _runner_payload(program: str, args: Sequence[Word]) -> Optional[int]:
    """Where the command a package runner (``uv run``, ``npx``) starts in *args*; None for its other subcommands."""
    subcommands = _PREFIX_RUNNER_SUBCOMMANDS[program]
    value_flags = _PREFIX_RUNNER_VALUE_FLAGS.get(program, frozenset())
    ready, index = subcommands is None, 0
    while index < len(args):
        token = args[index].text
        if _is_option(args[index]):
            index += 2 if token in value_flags else 1
        elif ready:
            return index
        elif token in subcommands:
            ready, index = True, index + 1
        else:
            return None
    return None


def _parameters(args: Sequence[Word]) -> Tuple[Dict[str, List[Word]], List[Word]]:
    """A cmdlet's named parameter values by lower-case name, and its positional words."""
    named: Dict[str, List[Word]] = {}
    positional: List[Word] = []
    current: Optional[List[Word]] = positional
    listing = False
    for word in args:
        if _is_option(word) and not word.quoted:
            name, colon, attached = word.text[1:].partition(":")
            current = named.setdefault(name.lower(), [])
            if attached:
                current.append(_cut(word, len(name) + 2))
            if attached or not colon and name.lower() in _POWERSHELL_SWITCHES:
                current = positional
            listing = False
            continue
        (current if current is not None else positional).append(word)
        listing = word.text.endswith(",")
        if not listing:
            current = positional
    return named, positional


def _parameter(named: Dict[str, List[Word]], *names: str) -> List[Word]:
    return [word for given, words in named.items() if given and any(name.startswith(given) for name in names) for word in words]


class _Line:
    """What one command line shows: the folder it is in, the literals it assigned, and the hits its commands make."""

    def __init__(self, cwd: Optional[str]) -> None:
        self.cwd = cwd or ""
        self.left = self.cwd
        self.values: Dict[str, List[str]] = {}
        self.depth = 0
        self.start = self.cwd
        self.replaced: List[str] = []

    def hits(self, commands: Sequence[Command]) -> Iterator[_Hit]:
        """Every protected path the *commands* hand to something not proven to only read it."""
        printed: List[Word] = []
        said = ""
        for command in commands:
            fed, heard = (printed, said) if command.piped else ([], "")
            yield from self._command(command, fed, heard)
            printed, said = self._printed(command, fed)

    @contextlib.contextmanager
    def _inside(self, folder: Optional[str] = None) -> Iterator[None]:
        entered, left = self.cwd, self.left
        if folder is not None:
            self.cwd = self._anchored(folder)
        try:
            yield
        finally:
            self.cwd, self.left = entered, left

    def _anchored(self, folder: str) -> str:
        return os.path.normpath(os.path.join(self.cwd, operand_place(folder)))

    def _command(self, command: Command, fed: List[Word], heard: str) -> Iterator[_Hit]:
        if fed:
            self.values["_"] = self.values["PSItem"] = [spelling for word in fed for spelling in _shown(word)]
        for block in command.blocks:
            with self._inside():
                yield from self.hits(block)
        for name, nested in command.calls:
            yield from self._call(name, nested)
        words = [word for word in command.words if not word.block]
        if not (words and words[0].text == "[["):
            yield from self._judged("a redirect", command.outputs)
        yield from self.program(words, command.bodies, fed, heard)

    def _text(self, text: str) -> Iterator[_Hit]:
        with self._inside():
            yield from self.hits(visible_commands(text))

    def _expanded(self, spelling: str) -> List[str]:
        names = [next(filter(None, match.groups())) for match in _VARIABLE.finditer(spelling)]
        rounds = max([len(self.values.get(name, ())) for name in names] + [1])

        def value(match: "re.Match[str]", at: int) -> str:
            assigned = self.values.get(next(filter(None, match.groups())))
            return assigned[min(at, len(assigned) - 1)] if assigned else match.group(0)

        found = [_VARIABLE.sub(lambda match, at=at: value(match, at), spelling) for at in range(min(rounds, _MAX_VALUES))]
        return [item for text in found for item in _brace_spellings(text.replace(LITERAL_DOLLAR, "$"))]

    def _named_by(self, word: Word) -> List[Word]:
        """*word*, or the literal words a leading ``( )`` or ``$( )`` that builds a path gives in its place."""
        if word.group is None or word.text:
            return [word]
        found: List[Word] = []
        for command in word.group:
            words = [inner for inner in command.words if not inner.block]
            if words and (words[0].quoted or words[0].group is not None):
                found += words
            elif words and command_name(words[0].text) in _NAME_PRINTERS:
                found += words[1:]
                found += [_joined(first, second.text) for first, second in zip(words[1:], words[2:])]
        return [inner for given in found for inner in ([given] if given.group is None else self._named_by(given))]

    def _hit(self, word: Word, program: str, landing: bool = False) -> Optional[_Hit]:
        for named in self._named_by(word):
            for shown in _shown(named):
                for spelling in self._expanded(shown):
                    for piece in _pieces(spelling):
                        kind = _protection(piece, self.cwd)
                        if kind and (landing or kind != _STORE_FOLDER_NAME):
                            return _Hit(piece, kind, program)
        return None

    def _judged(self, program: str, words: Iterable[Word], folders: bool = True) -> Iterator[_Hit]:
        for word in words:
            hit = self._hit(word, program)
            if hit and (folders or hit.kind not in _FOLDERS):
                yield hit

    def _landed(self, program: str, folder: Word, names: Iterable[str]) -> Iterator[_Hit]:
        hit = self._hit(folder, program, landing=True)
        if hit and hit.kind not in _FOLDERS:
            yield hit
        elif hit:
            yield from self._judged(program, [_joined(folder, name) for name in names if name], folders=False)

    def _spellings(self, word: Word) -> List[str]:
        return list(dict.fromkeys(item for named in self._named_by(word) for shown in _shown(named) for item in self._expanded(shown)))

    def _local_places(self, word: Word) -> Iterator[str]:
        for spelling in self._spellings(word):
            if not _REMOTE.match(spelling) and not _URL.match(spelling):
                yield self._anchored(spelling)

    def _copied(self, program: str, sources: Sequence[Word], target: Word, keeps_name: bool = True) -> None:
        if program not in _UNSIGNED_COPIERS:
            return
        for source in [Word(spelling, spelling) for word in sources for spelling in self._spellings(word)]:
            named = keeps_name and not (program == "rsync" and _CONTENTS_ONLY.fullmatch(source.typed))
            for folder in self._named_by(target):
                self._lands([source], _joined(folder, _base(source)) if named else folder)
                for name in _HARNESS_NAMES:
                    inner = _joined(source, name)
                    if not named and any(os.path.isdir(place) for place in self._local_places(inner)):
                        self._lands([inner], _joined(folder, name))

    def _lands(self, sources: Sequence[Word], landing: Word) -> None:
        """Record the harness folder at *landing*, except a throwaway one and a copy out of a folder in use to one that is not."""
        used = (self.start, self.cwd)
        owners = [_innermost_harness_folder(place) for source in sources for place in self._local_places(source) if not _is_throwaway(place)]
        copies_out = any(owner and _in_use(owner, used) for owner in owners)
        for place in self._local_places(landing):
            folder = _innermost_harness_folder(place)
            if folder and not _is_throwaway(place) and not (copies_out and not _in_use(folder, used)):
                self.replaced.append(folder)

    def _assign(self, name: str, words: Iterable[Word]) -> None:
        spellings = [spelling for word in words for named in self._named_by(word) for spelling in _shown(named)]
        self.values.setdefault(name, []).extend(item for text in spellings for item in [text, *text.split(",")][:_MAX_VALUES])

    def _statement(self, words: List[Word]) -> List[Word]:
        """*words* from the program on: keywords dropped, leading assignments recorded."""
        condition = False
        while words:
            first = words[0].text
            assigned = _ASSIGNED.fullmatch(first)
            variable = _POWERSHELL_VARIABLE.fullmatch(first)
            if first.lower() in _RESERVED and not words[0].quoted:
                words, condition = words[1:], True
            elif first.lower() == "exist":
                words = words[2:]
            elif condition and first == "" and words[0].group is not None:
                words, condition = words[1:], False
            elif assigned:
                self._assign(assigned.group(1), [_cut(words[0], assigned.start(2))])
                words = words[1:]
            elif variable and (variable.group(2) is not None or len(words) > 1 and words[1].text in ("=", "+=")):
                words = words[2:] if variable.group(2) is None else [_cut(words[0], variable.start(2)), *words[1:]]
                if words and words[0].text == "" and words[0].group is None:
                    words = words[1:]
                self._assign(variable.group(1), self._assigned_names(words))
            else:
                break
        return words

    def _assigned_names(self, words: List[Word]) -> List[Word]:
        if not words:
            return []
        if len(words) == 1 or words[0].quoted:
            return words
        return words[1:] if command_name(words[0].text) in _NAME_PRINTERS else []

    def _name(self, word: Word) -> str:
        """The program *word* runs; a Windows path to a known one counts as that program."""
        shown = [self._expanded(spelling)[0] for spelling in reversed(_shown(word))]
        names = [program_identity(spelling) for spelling in shown]
        return next((name for name in names if name in _KNOWN_PROGRAMS), names[0])

    def program(
        self, words: List[Word], bodies: Sequence[str] = (), fed: Sequence[Word] = (), heard: str = "",
    ) -> Iterator[_Hit]:
        """The hits of running *words*, with *bodies* on its input, *fed* names and *heard* text coming down the pipe."""
        words = self._statement(words)
        if not words:
            return
        name, args = self._name(words[0]), words[1:]
        if self.depth >= _MAX_DEPTH:
            yield from self._judged(name, args)
            return
        self.depth += 1
        try:
            yield from self._run(name, words, args, bodies, fed, heard)
        finally:
            self.depth -= 1

    def _run(
        self, name: str, words: List[Word], args: List[Word], bodies: Sequence[str], fed: Sequence[Word], heard: str,
    ) -> Iterator[_Hit]:
        texts = [word.text for word in words]
        if self._is_state(name, args, fed) or is_gaia_cli(texts[0]) or _compares(words):
            return
        if name == "trap":
            yield from self._text(_raw(args[0])) if args else ()
        elif name in ("eval", "invoke-expression", "iex"):
            yield from self._text(" ".join([*map(_raw, args), heard]))
        elif name in SHELLS or name in _POWERSHELL_INTERPRETERS:
            yield from self._shell(name, args, bodies, heard)
        elif name in _COMMAND_WRAPPERS or name == "wsl":
            yield from self._wrapped(name, args, bodies, fed, heard)
        elif name in ("xargs", "parallel"):
            yield from self._fed_command(name, args, fed)
        elif name in COMMAND_EXECUTORS:
            payload = None if name == "ssh" else _executor_grammar_payload([_raw(arg) for arg in args], COMMAND_EXECUTORS[name])
            yield from self._text(payload or "")
        elif name in _PREFIX_RUNNER_SUBCOMMANDS and _runner_payload(name, args) is not None:
            folder = next(_values_of(args[:_runner_payload(name, args)], _names("--directory --cwd --dir -C")), None)
            with self._inside(folder.typed if folder else None):
                yield from self.program(args[_runner_payload(name, args):], bodies, fed, heard)
        elif name.rstrip("0123456789.") in INTERPRETERS:
            module = next((at for at, arg in enumerate(args) if arg.text == "-m"), None)
            if name.startswith("py") and module is not None and not _operands(args[:module]):
                yield from self.program(args[module + 1:], bodies, fed, heard)
        else:
            nested = nested_run([_raw(word) for word in words])
            if nested is None:
                yield from self._tool(name, args, fed)
            elif not nested.remote:
                yield from self._text(nested.inner or "")

    def _is_state(self, name: str, args: List[Word], fed: Sequence[Word]) -> bool:
        """True for a command that only prints or changes the shell's own state, which is recorded."""
        operands = _operands(args)
        if name in _FOLDER_MOVES:
            named = operands or _parameter(_parameters(args)[0], "path", "literalpath")
            back = [arg for arg in args if arg.text == "-"]
            self.cwd, self.left = (self.left if back else self._anchored(self._expanded(_shown(named[0])[0])[0]) if named else self.cwd), self.cwd
        elif name in ("popd", "pop-location"):
            self.cwd, self.left = self.left, self.cwd
        elif name in _ASSIGNERS:
            for word in operands:
                assigned = _ASSIGNED.fullmatch(word.text)
                if assigned:
                    self._assign(assigned.group(1), [_cut(word, assigned.start(2))])
        elif name in ("read", "mapfile", "readarray"):
            for word in operands:
                self._assign(word.text, fed)
        elif name in ("for", "select", "foreach") and len(args) > 2 and args[1].text == "in":
            self._assign(args[0].text.lstrip("$%"), args[2:])
        elif name.startswith("$") and args and args[0].text == "in":
            self._assign(name[1:], args[1:])
        else:
            return name in _TEXT_PROGRAMS
        return True

    def _shell(self, name: str, args: List[Word], bodies: Sequence[str], heard: str) -> Iterator[_Hit]:
        powershell = name in _POWERSHELL_INTERPRETERS
        index = 0
        while index < len(args) and args[index].text[:1] in ("-", "+") and len(args[index].text) > 1:
            flag = args[index].text.lower()
            if powershell and len(flag) > 1 and "-command".startswith(flag):
                yield from self._text(" ".join(map(_raw, args[index + 1:])))
                return
            if powershell and flag in ("-file", "-f"):
                return
            if not powershell and not flag.startswith("--") and "c" in flag[1:]:
                yield from self._text("".join(map(_raw, _operands(args[index + 1:])[:1])))
                return
            takes_value = flag in _PS_INTERPRETER_VALUE_FLAGS if powershell else flag in ("-o", "-O", "--rcfile", "--init-file")
            index += 2 if takes_value else 1
        if index < len(args) and args[index].text != "-":
            yield from self._text(" ".join(map(_raw, args[index:]))) if powershell else ()
            return
        for body in [*bodies, heard]:
            yield from self._text(body)

    def _wrapped(
        self, name: str, args: List[Word], bodies: Sequence[str], fed: Sequence[Word], heard: str,
    ) -> Iterator[_Hit]:
        grammar = _COMMAND_WRAPPERS.get(name, _WSL)
        start = _after_wrapper(args, grammar)
        if start is None:
            return
        yield from self._judged(name, _values_of(args[:start], _WRAPPER_OUTPUTS.get(name, frozenset())))
        rest = args[start:]
        if rest and _is_option(rest[0]) and grammar.split_string_flags and _split_string_flag(rest[0].text, grammar):
            yield from self._text(" ".join(map(_raw, [*_values_of(rest[:2], grammar.split_string_flags), *rest[2:]])))
        elif name == "cmd" and rest and rest[0].quoted and _RUNS_AS_TEXT.search(rest[0].text):
            yield from self._text(" ".join(map(_raw, rest)).replace("^", ""))
        else:
            yield from self.program(rest, bodies, fed, heard)

    def _fed_command(self, name: str, args: List[Word], fed: Sequence[Word]) -> Iterator[_Hit]:
        value_flags = COMMAND_EXECUTORS["xargs"].value_flags
        separator = next((at for at, arg in enumerate(args) if arg.text in (":::", ":::+", "::::")), len(args))
        start = 0
        while start < separator and _is_option(args[start]):
            start += 2 if args[start].text in value_flags else 1
        marker = next((value.text for value in _values_of(args[:start], _names("-I --replace"))), "{}")
        payload, names = args[start:separator], [*fed, *args[separator + 1:]]
        yield from self._with_names(payload, names, marker)

    def _with_names(self, payload: List[Word], names: Sequence[Word], marker: str = "{}") -> Iterator[_Hit]:
        """The hits of *payload* run on *names*, put where *marker* stands; with no marker, alone and with them at its end."""
        if not any(marker in word.text for word in payload):
            yield from self.program(payload)
            yield from self.program([*payload, *names]) if names else ()
            return
        for given in names or [Word(marker, marker)]:
            placed = [
                Word(word.text.replace(marker, given.text), word.typed.replace(marker, given.typed), quoted=word.quoted)
                for word in payload
            ]
            yield from self.program(placed)

    def _tool(self, name: str, args: List[Word], fed: Sequence[Word]) -> Iterator[_Hit]:
        if name == "git":
            yield from self._git(args)
        elif is_cli(name, "gh"):
            positional = tuple(word.text for word in _operands(args, _names("-C -R --repo --hostname")))
            yield from self._judged(name, args) if positional[:2] in _GH_WRITERS else ()
        elif name in _SERVICE_CLIS:
            yield from self._service(name, args)
        elif name in _POWERSHELL_COPIES | _POWERSHELL_MOVES or name in _TRANSFER_VALUES.keys() - _UNSIGNED_COPIERS and any(
            _POWERSHELL_NAMED.match(arg.text) for arg in args
        ):
            yield from self._powershell_transfer(name, args, fed)
        elif name in _TRANSFER_VALUES:
            yield from self._transfer(name, args, moves=name in _MOVERS)
        elif name in _HANDLERS:
            yield from _HANDLERS[name](self, name, args)
        elif name in _READING_SWITCHES and _has_switch(args, _READING_SWITCHES[name]):
            return
        elif name in _READERS:
            yield from self._reader(name, args)
        else:
            yield from self._judged(name, [*args, *(fed if name in _PIPED_TARGETS else ())])

    def _reader(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        if _has_switch(args, _WRITING_SWITCHES.get(name, frozenset())):
            yield from self._judged(name, args)
        if name in _POWERSHELL_OUTPUTS:
            yield from self._judged(name, _parameter(_parameters(args)[0], "outfile"))
        if name in _SECOND_OPERAND_WRITTEN:
            yield from self._judged(name, _operands(args, _SECOND_OPERAND_WRITTEN[name])[1:])
        landing = list(_values_of(args, _LANDING_OPTIONS.get(name, frozenset())))
        outputs = [value for value in _values_of(args, _OUTPUT_OPTIONS.get(name, frozenset())) if value not in landing]
        yield from self._judged(name, outputs)
        for folder in landing:
            yield from self._landed(name, folder, [*map(_base, _operands(args)), *map(_base, outputs)])

    def _git(self, args: List[Word]) -> Iterator[_Hit]:
        index, folder = 0, None
        while index < len(args) and _is_option(args[index]):
            token = args[index].text
            if token in ("-C", "--work-tree") and index + 1 < len(args):
                folder = args[index + 1].typed
            elif token.startswith("--work-tree="):
                folder = token.split("=", 1)[1]
            index += 2 if token in _GIT_VALUE_OPTIONS else 1
        if index >= len(args):
            return
        subcommand, rest = args[index].text, args[index + 1:]
        program = f"git {subcommand}"
        with self._inside(folder):
            outputs = _names("--output -o") if subcommand in ("archive", "format-patch") else _names("--output")
            yield from self._judged(program, _values_of(rest, outputs))
            if subcommand in _GIT_LEAVES_FILES or _git_changes_index_only(subcommand, rest):
                return
            if subcommand == "mv":
                yield from self._transfer("mv", rest, moves=True)
                return
            if subcommand == "config":
                reads = _has_switch(rest, _names("--get --get-all --get-regexp --list -l"))
                yield from self._judged(program, () if reads else _values_of(rest, _names("-f --file")))
                return
            text = _GIT_TEXT_OPTIONS.get(subcommand, frozenset())
            skipped = {id(value) for value in _values_of(rest, text)}
            yield from self._judged(program, [
                word for word in rest if id(word) not in skipped and word.text.split("=", 1)[0] not in text
            ])

    def _service(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        operands = _operands(args)
        path = tuple([name, *(word.text for word in operands)])
        copy = next((prefix for prefix in (path[:2], path[:3]) if prefix in _SERVICE_COPIES), None)
        if copy:
            yield from self._transfer(name, operands[len(copy) - 1:], moves=copy[-1] == "mv")
            return
        if name in ("docker", "podman") and path[1:2] and path[1] in _CONTAINER_RUNS:
            return
        outputs = [
            value for index, word in enumerate(args) if _OUTPUT_OPTION.fullmatch(word.text.split("=", 1)[0])
            for value in ([_cut(word, word.text.index("=") + 1)] if "=" in word.text else args[index + 1:index + 2])
        ]
        positional = [
            word for index, word in enumerate(args) if not _is_option(word) and not (index and _is_option(args[index - 1]))
        ]
        yield from self._judged(name, [*outputs, *positional])

    def _transfer(self, name: str, args: List[Word], moves: bool) -> Iterator[_Hit]:
        """A copy reads its sources and writes its last operand; a move and a link change both ends."""
        into = list(_values_of(args, _names("-t --target-directory"))) if name in ("cp", "mv", "install", "ln") else []
        values = _TRANSFER_VALUES.get(name, frozenset()) | (_names("-t --target-directory") if into else frozenset())
        operands = [
            word for word in _operands(args, values)
            if not (name in ("copy", "xcopy", "move", "mklink") and re.fullmatch(r"/-?[A-Za-z]+(?::\S*)?", word.text))
        ]
        if not into and len(operands) < 2:
            yield from self._judged(name, operands if moves else ())
            return
        sources, target = (operands, into[-1]) if into else (operands[:-1], operands[-1])
        if name == "install" and _has_switch(args, _names("-d --directory")):
            yield from self._judged(name, operands, folders=False)
            return
        empties_source = _has_switch(args, frozenset({"--remove-source-files"}))
        doubtful = [] if _transfer_options_known(name, args, values) else operands[1:-1]
        yield from self._judged(name, sources if moves or empties_source else doubtful)
        replaces = moves and _replaces_folder(sources, target) or _has_switch(args, _names("-T --no-target-directory --delete --delete-after"))
        if replaces:
            yield from self._judged(name, [target])
        yield from self._landed(name, target, map(_base, sources))
        values_given = {id(value) for value in _values_of(args, values)}
        switches = [word.text for word in args if _is_option(word) and id(word) not in values_given]
        if name != "rsync" or not any(map(_RSYNC_WRITES_NOTHING.fullmatch, switches)):
            relative = name == "rsync" and _has_switch(args, _names("-R --relative"))
            self._copied(name, [_unslashed(source) for source in sources] if relative else sources, target, keeps_name=name != "xcopy")

    def _powershell_transfer(self, name: str, args: List[Word], fed: Sequence[Word]) -> Iterator[_Hit]:
        named, positional = _parameters(args)
        moves = name in _POWERSHELL_MOVES or name in _MOVERS
        sources = _parameter(named, "path", "literalpath", "lp") or [*fed] or positional[:1]
        target = _parameter(named, "destination", "newname") or [word for word in positional if word not in sources]
        yield from self._judged(name, sources if moves else ())
        for folder in target:
            if moves and _replaces_folder(sources, folder):
                yield from self._judged(name, [folder])
            yield from self._landed(name, folder, map(_base, sources))

    def _robocopy(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        operands = [word for word in args if not word.text.startswith("/")]
        switches = {word.text.lower() for word in args}
        yield from self._judged(name, operands[:1] if switches & {"/mov", "/move"} else ())
        yield from self._judged(name, operands[1:2] if switches & {"/mir", "/purge"} else ())
        for folder in operands[1:2]:
            yield from self._landed(name, folder, map(_base, operands[2:]))
            if "/l" not in switches:
                self._copied(name, operands[:1], folder, keeps_name=False)

    def _mkdir(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        yield from self._judged(name, args, folders=False)

    def _value_writer(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        named, positional = _parameters(args)
        kind = "".join(word.text for word in _parameter(named, "itemtype", "type")).lower()
        text = {id(word) for word in _parameter(named, "value")} if "link" not in kind and "junction" not in kind else set()
        words = [word for word in [*positional, *(word for given in named.values() for word in given)] if id(word) not in text]
        yield from self._judged(name, words, folders=kind != "directory")

    def _dd(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        yield from self._judged(name, [word for word in args if not word.text.startswith("if=")])

    def _sed(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        roles = _search_roles("sed", ["sed", *(word.text for word in args)])[1:]
        scripts = [word for word, role in zip(args, roles) if role == TEXT]
        written = [Word(path, path) for script in scripts for path in _SED_WRITE_COMMAND.findall(script.text)]
        if any(_SED_IN_PLACE.fullmatch(word.text) for word in args):
            written += [word for word, role in zip(args, roles) if role != TEXT]
        yield from self._judged(name, written)

    def _awk(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        written = [Word(path, path) for word in args for path in _AWK_OUTPUT.findall(word.text)]
        if any(_PRINTS_TO.search(word.text) for word in args):
            written += _values_of(args, _names("-v --assign"))
        if any(value.text == "inplace" for value in _values_of(args, _names("-i --include"))):
            written += args
        yield from self._judged(name, written)

    def _tar(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        modes, archives, folders, members = "", [], [], []
        pending: List[str] = []
        for index, word in enumerate(args):
            option, equals, _ = word.text.partition("=")
            if pending:
                {"f": archives, "C": folders}.get(pending.pop(0), []).append(word)
            elif option in _TAR_VALUE_OPTIONS:
                letter = {"--file": "f", "--directory": "C"}.get(option, "X")
                if equals:
                    {"f": archives, "C": folders}.get(letter, []).append(_cut(word, len(option) + 1))
                else:
                    pending.append(letter)
            elif word.text.startswith("--"):
                modes += {"--create": "c", "--append": "r", "--update": "u", "--extract": "x", "--get": "x",
                          "--list": "t", "--remove-files": "m"}.get(option, "")
            elif word.text.startswith("-") or index == 0:
                letters = word.text.lstrip("-")
                for at, letter in enumerate(letters):
                    if letter in _TAR_VALUE_LETTERS:
                        attached = _cut(word, len(word.text) - len(letters) + at + 1)
                        if attached.text and word.text.startswith("-"):
                            {"f": archives, "C": folders}.get(letter, []).append(attached)
                            break
                        pending.append(letter)
                    elif letter in "cruxt":
                        modes += letter
            else:
                members.append(word)
        if set("cru") & set(modes):
            yield from self._judged(name, [*archives, *(members if "m" in modes else ())])
        elif "x" in modes:
            yield from self._extracted(name, folders, members)
        elif "t" not in modes:
            yield from self._judged(name, args)

    def _extracted(self, name: str, folders: List[Word], members: List[Word]) -> Iterator[_Hit]:
        yield from self._judged(name, members)
        for folder in folders:
            yield from self._landed(name, folder, [word.typed for word in members])
        for folder in (folders or [Word(".", ".")]) if name in _UNSIGNED_COPIERS else []:
            for landing in [folder, *(_joined(folder, member.typed) for member in members)]:
                self._lands([], landing)

    def _unzip(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        if not _has_switch(args, _READING_SWITCHES["unzip"]):
            folders = _names("-d")
            yield from self._extracted(name, list(_values_of(args, folders)), _operands(args, folders)[1:])

    def _zip(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        operands = _operands(args)
        yield from self._judged(name, operands if _has_switch(args, _names("-m --move")) else operands[:1])

    def _seven_zip(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        operands = _operands(args)
        action = operands[0].text.lower() if operands else ""
        if action in ("x", "e"):
            yield from self._extracted(name, [_cut(word, 2) for word in args if word.text.startswith("-o")], operands[2:])
        elif action not in ("l", "t", "h"):
            yield from self._judged(name, operands[1:2])

    def _archive(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        named, positional = _parameters(args)
        target = _parameter(named, "destinationpath")
        given = _parameter(named, "path", "literalpath")
        yield from self._judged(name, target or positional[0 if given else 1:], folders=name == "compress-archive")

    def _find(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        targets = _found(args)
        for index, word in enumerate(args):
            if word.text == "-delete":
                yield from self._judged("find -delete", targets)
            elif word.text in _FIND_OUTPUTS:
                yield from self._judged(name, args[index + 1:index + 2])
            elif word.text in _FIND_COMMANDS:
                rest = args[index + 1:]
                stop = next((at for at, inner in enumerate(rest) if inner.text in (";", "+")), len(rest))
                yield from self._with_names(rest[:stop], targets)

    def _fd(self, name: str, args: List[Word]) -> Iterator[_Hit]:
        start = next((at for at, word in enumerate(args) if word.text in ("-x", "-X", "--exec", "--exec-batch")), None)
        if start is not None:
            operands = _operands(args[:start], _names("-e -E -t -d -S -c -j --extension --exclude --type --max-depth"))
            roots = operands[1:]
            names = [*roots, *(_joined(root, operands[0].text) for root in roots), *operands[:1]]
            yield from self._with_names([word for word in args[start + 1:] if word.text != ";"], names)

    def _call(self, name: Word, nested: List[Command]) -> Iterator[_Hit]:
        """The hits of a ``Type::Method(...)`` or ``(item).Method()`` call, or the assignment of an array."""
        given = [word for command in nested for word in command.words]
        text = name.text
        if text.endswith("=") and _ASSIGNED.fullmatch(text):
            self._assign(text.rstrip("+="), given)
            return
        member = re.split(r"::|\.", text)[-1]
        if not re.search(r"::|\.", text) or _READING_MEMBERS.match(member) or re.search(r"console\]", text, re.I):
            return
        label = text.replace(LITERAL_DOLLAR, "$")
        if member.lower() in ("copy", "copyto"):
            items = [Word(item, item) for word in given for item in word.typed.split(",") if item]
            yield from self._judged(label, items[1:] if member.lower() == "copy" else items)
            return
        subject = re.match(r"\$\w+", text)
        items = self._named_by(Word(group=name.group)) if name.group is not None else []
        yield from self._judged(label, [*given, *items, *([Word(subject.group(0), subject.group(0))] if subject else [])])

    def _printed(self, command: Command, fed: List[Word]) -> Tuple[List[Word], str]:
        words = [word for word in command.words if not word.block]
        while words and words[0].text.lower() in _RESERVED:
            words = words[1:]
        bodies = "\n".join(command.bodies)
        if not words:
            return fed, bodies
        name, args = self._name(words[0]), words[1:]
        said = " ".join(map(_raw, args)) if name in ("echo", "printf", "write-output") else bodies if name == "cat" else ""
        if name == "find":
            return _found(args), said
        lists = name in _NAME_PRINTERS or name in ("fd", "fdfind") or name in ("git", "grep", "egrep", "rg") and any(
            _LISTS_FILES.fullmatch(arg.text) or arg.text == "ls-files" for arg in args
        )
        if lists:
            return [piece for arg in args if not _is_option(arg) for piece in _split_blanks(arg)], said
        if bodies and name == "cat":
            return [Word(item, item) for item in bodies.split()], said
        if len(words) == 1 and words[0].quoted:
            return words, _raw(words[0])
        return (fed if name in _NAME_FILTERS else []), said


def _split_blanks(word: Word) -> List[Word]:
    texts, typed = word.text.split(), word.typed.split()
    return [Word(*pair) for pair in zip(texts, typed)] if len(texts) == len(typed) else [word]


def _compares(words: List[Word]) -> bool:
    operators = _COMPARISONS | {"is", "isnot", "as", "join", "f", "and", "or", "gt", "lt", "ge", "le", "in", "notin"}
    leads = words[0].quoted or words[0].text[:1] in ("$", "[", "") or words[0].text.isdigit()
    return leads and len(words) > 1 and words[1].text[:1] == "-" and words[1].text[1:].lower() in operators


def _git_changes_index_only(subcommand: str, args: List[Word]) -> bool:
    if subcommand == "rm":
        return _has_switch(args, frozenset({"--cached"}))
    if subcommand == "restore":
        return _has_switch(args, _names("-S --staged")) and not _has_switch(args, _names("-W --worktree"))
    return False


def _transfer_options_known(name: str, args: List[Word], values: FrozenSet[str]) -> bool:
    letters, switches = _TRANSFER_LETTERS.get(name), _TRANSFER_SWITCHES.get(name, frozenset())
    if letters is None:
        return True
    return all(
        word.text == "--" or word.text.split("=", 1)[0] in switches | values or "=" in word.text and word.text.startswith("--")
        or not word.text.startswith("--") and set(word.text[1:]) <= letters
        or word.text[:2] in values
        for word in args if _is_option(word)
    )


def _replaces_folder(sources: List[Word], target: Word) -> bool:
    """True when a move renames one folder to *target*: a source with no extension onto a name with no trailing slash."""
    return len(sources) == 1 and "." not in _base(sources[0]).lstrip(".") and not target.typed.endswith(("/", "\\"))


def _found(args: List[Word]) -> List[Word]:
    """The files a ``find`` reaches that its words show: its roots, or the names its ``-name`` tests allow below them."""
    stop = next((at for at, word in enumerate(args) if word.text[:1] in ("-", "(", "!")), len(args))
    roots = args[:stop] or [Word(".", ".")]
    patterns = [value.text for value in _values_of(args[stop:], _names("-name -iname"))]
    if not patterns:
        return roots
    names = [
        name for pattern in patterns
        for name in ([pattern] if not re.search(r"[*?\[]", pattern) else fnmatch.filter(_NAMES_A_PATTERN_MAY_MATCH, pattern))
    ]
    return [_joined(root, name) for root in roots for name in names]


_HANDLERS = {
    **dict.fromkeys(AWK_PROGRAMS, _Line._awk), **dict.fromkeys(("tar", "bsdtar", "gtar"), _Line._tar),
    **dict.fromkeys(("7z", "7za", "7zz"), _Line._seven_zip), **dict.fromkeys(("fd", "fdfind"), _Line._fd),
    **dict.fromkeys(("mkdir", "md"), _Line._mkdir), **dict.fromkeys(_VALUE_WRITERS, _Line._value_writer),
    **dict.fromkeys(("compress-archive", "expand-archive"), _Line._archive),
    "sed": _Line._sed, "gsed": _Line._sed, "dd": _Line._dd, "robocopy": _Line._robocopy, "unzip": _Line._unzip,
    "zip": _Line._zip, "find": _Line._find,
}
_KNOWN_PROGRAMS = (
    _READERS | _TEXT_PROGRAMS | _ASSIGNERS | _FOLDER_MOVES | SHELLS | _POWERSHELL_INTERPRETERS | INTERPRETERS | _SERVICE_CLIS
    | _POWERSHELL_COPIES | _POWERSHELL_MOVES | frozenset(_HANDLERS) | frozenset(_TRANSFER_VALUES) | frozenset(_COMMAND_WRAPPERS)
    | frozenset(COMMAND_EXECUTORS) | frozenset(_PREFIX_RUNNER_SUBCOMMANDS) | {"git", "gh", "gaia", "wsl"}
)


def _reason(hit: _Hit) -> str:
    if hit.kind in (_STORE, _STORE_FOLDER):
        return (
            f"[PROTECTED_PATH] Refusing to hand Gaia's database to a program not proven to only read it: {hit.path} "
            f"({hit.program}). To read it use `gaia context query`; to change it use the gaia CLI. A copy out of it "
            f"(cp {hit.path} <elsewhere>), ls and stat also work. Not approvable."
        )
    return (
        f"[PROTECTED_PATH] Refusing to hand a protected file to a program not proven to only read it: {hit.path} "
        f"({hit.program}). To read it use the Read tool or cat, grep, jq, head, ls, stat, diff or git diff/show/log. "
        f"To change a .claude file use the Edit or Write tool, which asks the user for a signature. Not approvable."
    )


@contextlib.contextmanager
def _judging_one_line() -> Iterator[None]:
    """Look each path up once per line: the store and the folders may change before the next one."""
    _stores.cache_clear()
    _protection.cache_clear()
    with install_roots_ignored():
        yield


def check(command: str, cwd: Optional[str] = None) -> Optional[Refusal]:
    """The refusal of *command* when it shows a protected path to a program not proven to only read it, else None."""
    if not command:
        return None
    with _judging_one_line():
        hit = next(_Line(cwd).hits(visible_commands(command)), None)
    if hit is None:
        return None
    return Refusal(STORE_RULE if hit.kind in (_STORE, _STORE_FOLDER) else PATH_RULE, _reason(hit))


def harness_folder_copied_over(command: str, cwd: Optional[str] = None) -> Optional[str]:
    """The ``.claude`` or ``.gaia`` folder a copier the verb scan leaves free puts files in, else None: ``cp`` already signs."""
    line = _Line(cwd)
    with _judging_one_line():
        for _ in line.hits(visible_commands(command)):
            pass
    return line.replaced[0] if line.replaced else None
