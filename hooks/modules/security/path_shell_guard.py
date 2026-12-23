"""Refuses, on Codex, any visible patch or program not known to only read that puts a shell's name in a PATH folder."""

from __future__ import annotations

import glob
import itertools
import os
import re
import shlex
import sys
from typing import Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from gaia.path_shells import SHELL_NAMES, codex_path, is_path_folder, names_shell

from .canonical_path import command_name, native_path
from .mutative_verbs import _COMMAND_WRAPPERS, UNKNOWN_CWD, detect_mutative_command
from .patch_reader import DELETE, read_patch, runs_patch
from .protected_path_guard import (
    _ASSIGNMENT,
    _GIT_READ_SUBCOMMANDS,
    _GIT_VALUE_OPTIONS,
    _MAX_HANDED_DEPTH,
    INTERPRETERS,
    _brace_spellings,
    _code_words,
    _components,
    _fold_cwd,
    _git_subcommand,
    _handed_commands,
    _has_interpreter,
    _is_read_only,
    _pattern_spellings,
    _program_only_prints,
    _proven_cwd,
    copied_sources,
    is_gaia_cli,
    operand_place,
)
from .shell_grouping import strip_grouping_wrappers
from .shell_substitution import extract_substitutions
from .shell_write_guard import _writer_targets, downloader_paths
from .windows_operands import windows_reading

PATH_SHELL_RULE = "floor.path-shell"

_COPIERS = frozenset({
    "cp", "mv", "ln", "install", "rsync", "scp", "copy", "xcopy", "robocopy", "copy-item", "cpi", "move", "move-item",
    "mi",
})
_RENAMERS = frozenset({"ren", "rename", "rename-item", "rni"})
_WRITERS = frozenset({
    "tee", "tee-object", "touch", "truncate", "chmod", "sponge", "new-item", "ni", "mklink", "set-content", "sc",
    "add-content", "ac", "out-file", "link", "mkfifo", "mknod",
})
_READERS_AND_REMOVERS = frozenset({
    "rm", "rmdir", "rd", "unlink", "shred", "del", "erase", "remove-item", "ri", "get-content", "gc", "get-childitem",
    "gci", "dir", "get-item", "gi", "test-path", "select-string", "sls", "findstr", "get-command", "gcm", "where",
    "get-filehash", "get-acl", "resolve-path", "fd", "fdfind", "ag", "ack", "ugrep", "bat", "batcat", "nm", "ldd", "od",
    "hexdump", "strings", "objdump", "shellcheck", "source", ".", "alias", "unset", "for", "select", "foreach", "man",
    "exit", "wait", "sleep", "write-output", "write-host", "write", "[[", ":", "hash", "shasum", "sha512sum", "b2sum", "cksum",
    "lsattr", "getfacl", "lsof", "ps", "pgrep", "pkill",
})
_FREE_GIT_SUBCOMMANDS = _GIT_READ_SUBCOMMANDS | {
    "add", "rm", "commit", "push", "fetch", "branch", "tag", "remote", "config", "notes", "reflog", "gc",
}
_PACKAGE_INSTALLERS = frozenset({"pip", "pip3", "uv", "pipx", "poetry", "npm", "pnpm", "yarn", "bun"})
_PACKAGE_RUNNERS = {"uv": "run", "poetry": "run", "npm": "exec", "pnpm": "exec", "yarn": "exec"}
_SHELLS = frozenset({*SHELL_NAMES, "dash", "ksh"})
_TEXT_RUNNERS = frozenset({"eval", "invoke-expression", "iex"})
_FOLDER_CHANGERS = frozenset({"cd", "pushd", "chdir", "sl", "set-location", "push-location"})
_PROGRAM_TEXT_READERS = frozenset({"awk", "gawk", "mawk", "nawk", "sed", "gsed", "ed", "ex", "vi", "vim", "nvim"})
_VERBS_RUN_IN_A_FOLDER = _COPIERS | _RENAMERS | _WRITERS | _SHELLS | frozenset({
    "tar", "bsdtar", "unzip", "7z", "7za", "cpio", "ar", "curl", "wget", "dd", "git", "gcc", "cc", "clang", "go",
})
_XARGS_VALUES = frozenset({"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a"})
_FIND_RUNS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "time", "&", "try", "finally"})

_DESTINATION_OPTION = re.compile(r"-t|--target-directory|-[Dd][Ee][Ss][A-Za-z]*")
_TEXT_OPTION = re.compile(r"-va[a-z]*|-inputobject", re.I)
_NAME_OPTION = re.compile(r"-n(?:ew)?n?a?m?e?", re.I)
_SOURCE_OPTION = re.compile(r"-pa[a-z]*|-lit[a-z]*|-lp|-ta[a-z]*|-va[a-z]*|-so[a-z]*", re.I)
_OUTPUT_OPTION = re.compile(
    r"(?i:--?o(?:ut[a-z-]*)?|--dest[a-z-]*|--target[a-z-]*|--dir[a-z-]*|--prefix|--into|--folder|-des[a-z]*)|-[dDC]")
_ASIDE_OPTION = re.compile(r"--[a-z-]*dir")
_GLUED_OUTPUT = re.compile(r"-[oO](.+)")
_JOINED_VALUE = re.compile(r"([-/]{1,2}[A-Za-z][\w-]*)[=:](.+)", re.S)
_SLASH_GLUED = re.compile(r"/([A-Za-z])((?:\.|[A-Za-z]:).+|[^/\\]+[/\\]?)")
# cp, mv, ln and install take a folder at -t, alone or closing a bundle; g, m, o and S there take the rest as their value.
_INTO_OPTION = re.compile(r"-(?:(?![gmotS])[A-Za-z])*t(.*)|--t[a-z-]*(?:=(.*))?", re.S)
_INTO_PROGRAMS = frozenset({"cp", "mv", "ln", "install"})
_RUN_FOLDER_OPTION = re.compile(r"-C|(?i:--chdir|--cwd|--directory|--work(?:ing)?-?(?:dir(?:ectory)?|tree)|-wo[a-z]*)")
_TAKES_FOLDER_AND_COMMAND = re.compile(r"chdir|exec|chroot|--cd|--wd|--workdir")
_XXD_VALUE_OPTION = re.compile(r"-(?:c(?:ols)?|g(?:roupsize)?|l(?:en)?|n(?:ame)?|o(?:ffset)?|R|s(?:eek|kip)?)")
_RUN_ELSEWHERE = frozenset({"docker", "podman", "nerdctl", "kubectl", "oc", "tmux", "screen", "ssh", "nix-shell", "nix"})
_CODE_OPTION = re.compile(r"-[a-zA-Z]*[cer]|--eval|--print|-p")
_SWITCH = re.compile(r"-(?:force|nonewline|noclobber|append|passthru|confirm|verbose|whatif|recurse|T)")

_SHOWN_PATCH = re.compile(r"\*\*\* Begin Patch.*\*\*\* End Patch", re.S)
_ALL_OUTPUT_REDIRECT = re.compile(r"&>>?|\*>>?|>\||>&(?!\s*[\d-])")
_POWERSHELL_LINE_JOIN = re.compile(r"`\r?\n")
_QUOTE_DOLLAR = re.compile(r"\$(?=['\"])")
_CODE_JOINS = (
    (re.compile(r"(['\"])\)*\s*/\s*(['\"])"), "/"),
    (re.compile(r"(?i)(?:join|combine)\(([^()]*)\)"), lambda found: re.sub(r"['\"]\s*,\s*['\"]", "/", found[1])),
)
_DOTNET_CALL = re.compile(r"(?:::|\)\.|\$\w+\.)(?!Read|Exists|Get|Open(?:Read|Text)|Combine)\w+\(", re.I)

# What the text says without spelling it: the folder a line runs in, and text only running it would show.
_HERE, _HIDDEN = "\x01", "\x02"
_HERE_SPELLING = re.compile(
    r"\$\((?:pwd(?:\s+-[LP])?|get-location|gl|\$pwd(?:\.path)?)\)(?:\.path)?|`pwd`|\$\{pwd\}|\$pwd(?:\.path|\b)", re.I)
_JOIN_PATH = re.compile(
    r"(?:\$?\(\s*)?\bJoin-Path\s+(?:-Path\s+)?([^\s()]+)\s+(?:-ChildPath\s+)?([^\s();|]+)(?:\s*\))?", re.I)
_VARIABLE = re.compile(r"\$\{([\w:]+)\}|\$((?:env:)?\w+|[@*])|%(\w+)%")
_DEFAULTED = re.compile(r"\$\{(\w+):?[-=]([^{}]*)\}")
_PS_ASSIGNMENT = re.compile(r"\$((?:env:)?\w+)\s*=\s*(.+)", re.S)
_PS_LOOP = re.compile(r"foreach\s*\(\s*\$(\w+)\s+in\s+([^)]*)\)", re.I)
_UNREAD = re.compile(r"\$\{[^}]*\}?|\$(?:env:)?\w+|\$\x02|[$\x02`]|%\w+%")
_WILDCARD = re.compile(r"[*?]|\[[^\]]*\]")
_BLOCK = re.compile(r"\{\s+(.*?)\s*\}?\s*$", re.S)
_MAX_EXPANSIONS = 64

_SUFFIXES = ("", ".exe", ".cmd", ".bat", ".ps1", ".com")
_SYSTEM_FOLDERS = tuple(filter(None, map(os.environ.get, ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")))) \
    if sys.platform == "win32" else (
        "/bin", "/sbin", "/usr", "/lib", "/nix", "/snap", "/System", "/mnt/c/Windows", "/mnt/c/Program Files")

_Operand = Tuple[str, str]


class _Target(NamedTuple):
    file: str
    surely_written: bool


def _is_system(folder: str) -> bool:
    real = os.path.normcase(os.path.realpath(folder))
    return any(real == root or real.startswith(root.rstrip(os.sep) + os.sep) for root in map(os.path.normcase, _SYSTEM_FOLDERS))


class _PathFolders:
    def __init__(self) -> None:
        self._path = codex_path()
        self._known: Dict[Tuple[str, str], bool] = {}

    def holds(self, folder: str, cwd: Optional[str]) -> bool:
        key = (folder, cwd or folder)
        if key not in self._known:
            self._known[key] = is_path_folder(*key, self._path)
        return self._known[key]

    def plant(self, place: str, cwd: Optional[str], sure: bool = True) -> Optional[str]:
        """*place*, absolute, when it or its link's file is a shell's name in a PATH folder; a system one only when *sure*."""
        if not place or (not os.path.isabs(place) and (not cwd or cwd == UNKNOWN_CWD)):
            return None
        named = os.path.normpath(os.path.join(cwd or "", place))
        for file in (named, os.path.realpath(named)):
            folder, name = os.path.split(file)
            if names_shell(name) and self.holds(folder, cwd or folder) and (sure or not _is_system(folder)):
                return named
        return None


def _could_name_shell(name: str) -> bool:
    pattern = re.compile(".*".join(map(re.escape, _UNREAD.split(name))), re.I)
    return any(pattern.fullmatch(shell + suffix) for shell in SHELL_NAMES for suffix in _SUFFIXES)


def _unmatched_as_hidden(name: str) -> str:
    return _WILDCARD.sub(f"${_HIDDEN}", name) if _WILDCARD.sub("", name) else name


def _half_shown(place: str, cwd: Optional[str], folders: _PathFolders) -> Optional[str]:
    """*place* when the text hides its folder or its name and the half it shows is a shell's name or a PATH folder."""
    folder, name = os.path.split(place)
    hidden_folder = bool(_UNREAD.search(folder)) or (cwd == UNKNOWN_CWD and not os.path.isabs(place))
    hidden_name = bool(_UNREAD.search(name))
    if hidden_folder:
        return place if not hidden_name and names_shell(name) else None
    if not hidden_name or not (cwd or os.path.isabs(folder)):
        return None
    shown = os.path.join(cwd or "", folder)
    return place if folders.holds(shown, cwd or shown) and _could_name_shell(name) else None


def _prepared(command: str) -> str:
    text = command
    for inner in extract_substitutions(command, top_level_only=True):
        if _HERE_SPELLING.fullmatch(f"$({inner})"):
            continue
        for opened, closed in (("$(", ")"), ("`", "`"), ("<(", ")"), (">(", ")")):
            if not re.match(r"\s*Join-Path\b", inner, re.I):
                text = text.replace(f"{opened}{inner}{closed}", f"${_HIDDEN}")
    text = _HERE_SPELLING.sub(_HERE, text)
    text = _JOIN_PATH.sub(r"\1/\2", text)
    return _ALL_OUTPUT_REDIRECT.sub(" > ", _QUOTE_DOLLAR.sub("", text))


def _split_words(component: str) -> List[str]:
    lexer = shlex.shlex(component, posix=True, punctuation_chars="<>")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        return list(lexer)
    except ValueError:
        return component.replace(">", " > ").split()


def _words(component: str) -> Tuple[List[str], List[str]]:
    words: List[str] = []
    written: List[str] = []
    pending = ""
    for token in _split_words(component):
        if token and not token.strip("<>"):
            pending = token
        elif pending:
            written += [token] if ">" in pending and not token.startswith("&") else []
            pending = ""
        else:
            words.append(token)
    while words and (_ASSIGNMENT.fullmatch(words[0]) or words[0].lower() in _KEYWORDS):
        words = words[1:]
    return [word.lstrip("(") for word in words[:1]] + words[1:], written


def _assigned(command: str) -> Dict[str, List[str]]:
    values: Dict[str, List[str]] = {}
    for name, items in _PS_LOOP.findall(command):
        values.setdefault(name.lower(), []).extend(item.strip(" '\"") for item in items.split(","))
    for name, default in _DEFAULTED.findall(command):
        values.setdefault(name.lower(), []).extend([default, *filter(None, [os.environ.get(name)])])
    for component in filter(None, map(str.strip, _components(command))):
        if assigned := _PS_ASSIGNMENT.fullmatch(component):
            words = _split_words(assigned[2])
            values.setdefault(assigned[1].lower(), []).extend(words[:1] if len(words) == 1 else [])
            continue
        words = _split_words(strip_grouping_wrappers(component))
        for found in filter(None, map(_ASSIGNMENT.fullmatch, words)):
            values.setdefault(found[1].lower(), []).append(found[2])
        if len(words) > 2 and words[0] in ("for", "select") and words[2] == "in":
            values.setdefault(words[1].lower(), []).extend(words[3:])
        elif words[:2] == ["set", "--"]:
            for position, word in enumerate(words[2:], start=1):
                values.setdefault(str(position), []).append(word)
            values.setdefault("@", []).append(" ".join(words[2:]))
    return values


def _value_choices(name: str, values: Dict[str, List[str]]) -> List[str]:
    bare = name.split(":", 1)[-1]
    # The shell moves these two as the line runs, so the hook's own value is another folder.
    if bare.upper() in ("PWD", "OLDPWD"):
        return []
    if assigned := values.get(name.lower()) or values.get(bare.lower()):
        return assigned
    return [os.environ[bare]] if os.environ.get(bare) else []


def _expanded(component: str, values: Dict[str, List[str]]) -> List[str]:
    texts = [_DEFAULTED.sub(r"${\1}", component)]
    for _ in range(3):
        wider: List[str] = []
        for text in texts:
            names = dict.fromkeys(found[0] for found in _VARIABLE.finditer(text))
            choices = {spelled: _value_choices(next(filter(None, _VARIABLE.fullmatch(spelled).groups())), values)
                       for spelled in names}
            known = {spelled: found for spelled, found in choices.items() if found}
            for picked in itertools.islice(itertools.product(*known.values()), _MAX_EXPANSIONS):
                chosen = dict(zip(known, picked))
                wider.append(_VARIABLE.sub(lambda found, chosen=chosen: chosen.get(found[0], found[0]), text))
        if wider == texts:
            break
        texts = list(dict.fromkeys(wider))[:_MAX_EXPANSIONS]
    return texts


def _operands(words: List[str]) -> List[_Operand]:
    """Each argument with the option in front of it, "" when none is; an attached value is its option's."""
    found: List[_Operand] = []
    option = ""
    for word in words[1:]:
        attached = re.fullmatch(r"(-[A-Za-z]+):(.+)", word)
        if attached:
            found.append((attached[1], attached[2]))
        elif word.startswith("--") and "=" in word:
            found.append(tuple(word.split("=", 1)))
        elif re.match(r"-[toCO][^-\s]*[/\\.]", word):
            found.append((word[:2], word[2:]))
        elif word.startswith("-") and len(word) > 1:
            option = "" if _SWITCH.fullmatch(word) or _SWITCH.fullmatch(word.lower()) else word
            continue
        else:
            found.append((option, word))
        option = ""
    return found


class _Given(NamedTuple):
    value: str
    is_output: bool
    glued: bool = True


def _option_values(words: List[str]) -> Iterator[_Given]:
    for word, after in zip(words[1:], [*words[2:], ""]):
        if joined := _JOINED_VALUE.fullmatch(word):
            yield _Given(joined[2], bool(_OUTPUT_OPTION.fullmatch(joined[1].replace("/", "-"))))
        if slashed := _SLASH_GLUED.fullmatch(word):
            yield _Given(slashed[2], bool(_OUTPUT_OPTION.fullmatch(f"-{slashed[1]}")))
        if not re.match(r"--?[A-Za-z]", word):
            continue
        if after and not after.startswith("-"):
            named = _OUTPUT_OPTION.fullmatch(word) or (len(word) < 6 and _OUTPUT_OPTION.fullmatch(f"-{word[-1]}"))
            yield _Given(after, bool(named), glued=False)
        if not word.startswith("--"):
            yield from (_Given(word[at:], bool(_OUTPUT_OPTION.fullmatch(f"-{word[at - 1]}")))
                        for at in range(2, len(word)) if word[1:at].isalpha())


def _after(words: List[str], option: str) -> List[str]:
    return [after for word, after in zip(words, words[1:]) if word == option]


def _moved(cwd: Optional[str], folder: str) -> List[Optional[str]]:
    places = [native_path(place) for place in _spellings(folder, cwd)]
    if any(map(_UNREAD.search, places)):
        return [UNKNOWN_CWD]
    return [place if os.path.isabs(place) or not cwd or cwd == UNKNOWN_CWD else os.path.join(cwd, place) for place in places]


def _run_folders(words: List[str], values: Dict[str, List[str]], cwd: Optional[str]) -> List[Optional[str]]:
    """The folders an option sets for what *words* writes or hands on: git's replace *cwd*, any other's are beside it."""
    program = command_name(words[0])
    if program in _RUN_ELSEWHERE:
        return [cwd]
    is_git = program == "git"
    at, trees, others = [cwd], values.get("git_work_tree", []) if is_git else [], []
    rest = words[1:]
    while rest:
        word = rest.pop(0)
        joined, glued = _JOINED_VALUE.fullmatch(word), re.fullmatch(r"-[CD](.+)", word)
        option, value = (joined[1], joined[2]) if joined else (word[:2], glued[1]) if glued else (word, rest[0] if rest else "")
        if is_git and not word.startswith("-"):
            break
        if value and (_RUN_FOLDER_OPTION.fullmatch(option) or (option == "-D" and program == "sudo")):
            if is_git and option == "-C":
                at = [moved for start in at for moved in _moved(start, value)]
            else:
                (trees if is_git else others).append(value)
        if is_git and word in _GIT_VALUE_OPTIONS:
            rest = rest[1:]
    beside = [moved for start in at for folder in (*trees, *others) for moved in _moved(start, folder)]
    return list(dict.fromkeys([*at, *beside]))


def _spellings(word: str, cwd: Optional[str]) -> List[str]:
    items = [word, *(part for item in word.split(",") for part in (item, item.split("=", 1)[-1]))]
    places: List[str] = []
    for item in dict.fromkeys(item.strip("@()[]'\"") for item in items):
        place = operand_place(item)
        if glob.has_magic(place) or "{" in place:
            anchored = os.path.join(cwd, place) if cwd and cwd != UNKNOWN_CWD else place
            places += [place, *_pattern_spellings(anchored)]
        else:
            places.append(place)
    return places


def _carried_names(operand: str, cwd: Optional[str]) -> List[str]:
    names: List[str] = []
    for place in _spellings(operand, cwd):
        folder = os.path.join(cwd, place) if cwd and cwd != UNKNOWN_CWD else place
        try:
            names += os.listdir(folder) if os.path.isdir(folder) else [os.path.basename(place.rstrip("/\\"))]
        except OSError:
            continue
    return names


def _into(folder: str, sources: Iterable[str], cwd: Optional[str], listed: bool = True) -> Iterator[_Target]:
    for source in sources:
        if source != folder:
            names = _carried_names(source, cwd) if listed else [os.path.basename(source.rstrip("/\\"))]
            yield from (_Target(os.path.join(folder, name), True) for name in map(_unmatched_as_hidden, names)
                        if names_shell(name) or (_UNREAD.search(name) and _could_name_shell(name)))


def _copied_to(words: List[str], operands: List[_Operand], cwd: Optional[str], before: List[str]) -> Iterator[_Target]:
    read = {words[index] for index in copied_sources(words)}
    program = command_name(words[0])
    if program in _INTO_PROGRAMS:
        into = [(found[1] or found[2] or after) for word, after in zip(words[1:], [*words[2:], ""])
                if (found := _INTO_OPTION.fullmatch(word))]
        aimed = [folder for folder in into if folder]
    else:
        aimed = [value for option, value in operands
                 if _DESTINATION_OPTION.fullmatch(option) and not (option == "-t" and program in ("rsync", "scp"))]
    destinations = aimed or [
        value for index, (option, value) in enumerate(operands)
        if (index or _ASIDE_OPTION.fullmatch(option)) and value not in read and not _SOURCE_OPTION.fullmatch(option)
    ]
    if len(operands) == 1 and program == "ln" and not aimed:
        destinations = ["."]
    sources = [value for _, value in operands if value not in aimed]
    for destination in destinations:
        yield _Target(destination, True)
        yield from _into(destination, sources or before, cwd)


def _renamed_to(operands: List[_Operand], before: List[str]) -> Iterator[_Target]:
    named = [value for option, value in operands if _NAME_OPTION.fullmatch(option)]
    plain = [value for option, value in operands if not _NAME_OPTION.fullmatch(option)]
    files = plain or before
    if not named and len(plain) > 1:
        named, files = [plain[-1]], plain[:-1]
        old, new, moved = plain[0], plain[1], plain[2:]
        yield from (_Target(os.path.join(os.path.dirname(file), os.path.basename(file).replace(old, new, 1)), True)
                    for file in moved)
        if rewrite := re.fullmatch(r"(?:s|y|tr)(\W)(.*?)\1(.*?)\1\w*", old):
            yield from (_Target(os.path.join(os.path.dirname(file), rewrite[3]), True) for file in plain[1:])
    yield from (_Target(os.path.join(os.path.dirname(file), os.path.basename(name)), True) for file in files for name in named)


def _named_by(words: List[str], operands: List[_Operand], component: str, cwd: Optional[str]) -> Iterator[_Target]:
    """What a program no grammar here places names: each word it is given, and a shell's name beside a folder it fills."""
    program = command_name(words[0])
    writes = program in _WRITERS
    installs = bool(_PACKAGE_INSTALLERS & {command_name(word) for word in words[:3]})
    read = {words[index] for index in copied_sources(words)}
    runs_code = program.rstrip("0123456789.") in INTERPRETERS
    for option, value in operands:
        if value in read or (writes and _TEXT_OPTION.fullmatch(option)) or (runs_code and _CODE_OPTION.fullmatch(option)):
            continue
        if not installs or os.path.dirname(value):
            yield _Target(value, writes or program == "git" or bool(_OUTPUT_OPTION.fullmatch(option)))
    if program in _PROGRAM_TEXT_READERS:
        yield from (_Target(word, False) for word in _code_words(component))
    if installs:
        return
    folders = [value for option, value in operands if _OUTPUT_OPTION.fullmatch(option) and value not in read]
    folders += [value for index, (option, value) in enumerate(operands)
                if value not in read and (writes or (not option and index == len(operands) - 1))]
    if program in ("tar", "bsdtar", "gtar") and re.fullmatch(r"[A-Za-z]*C[A-Za-z]*", "".join(words[1:2])):
        folders += [value for _, value in operands[1:] if value not in read]
    names = [value for option, value in operands if value not in read
             and (not option or _NAME_OPTION.fullmatch(option) or _SOURCE_OPTION.fullmatch(option))]
    for folder in folders:
        yield from (_Target(target.file, False) for target in _into(folder, names, cwd, listed=False)
                    if not _UNREAD.search(target.file))
    if program in _RUN_ELSEWHERE:
        return
    given = [(found[1], True) for found in map(_GLUED_OUTPUT.fullmatch, words[1:]) if found]
    given += [(found[2], bool(_OUTPUT_OPTION.fullmatch(found[1].replace("/", "-"))))
              for found in map(_JOINED_VALUE.fullmatch, words[1:]) if found]
    yield from itertools.starmap(_Target, given)
    yield from (_Target(word[at:], False) for word in words[1:] if word[:1] in ("-", "/") and names_shell(os.path.basename(word))
                for at in range(2, len(word)) if word[1:at].isalpha())
    anywhere = [value for _, value in operands if value not in read] + [value for value, is_output in given if is_output] + [
        word.rpartition("!")[2] for word in words[1:] if word.startswith("-") and "!" in word]
    # A detached -C is where make and cargo run, so there a name another option takes is no file.
    runs_in = set(_after(words, "-C"))
    for folder, is_output, glued in _option_values(words) if any(map(names_shell, map(os.path.basename, anywhere))) else ():
        beside = anywhere if glued or (is_output and folder not in runs_in) else names
        if folder not in read and (is_output or not _UNREAD.search(folder)):
            yield from (_Target(target.file, bool(_UNREAD.match(folder))) for target in _into(folder, beside, cwd, listed=False))


def _only_reads(words: List[str], component: str) -> bool:
    program = command_name(words[0])
    if program == "git":
        return _git_subcommand(words) in _FREE_GIT_SUBCOMMANDS or _is_read_only(words)
    if program == "xxd":
        return sum(not _XXD_VALUE_OPTION.fullmatch(option) for option, _ in _operands(words)) < 2
    if program == "command" and words[1:2] in (["-v"], ["-V"]):
        return True
    return program in _READERS_AND_REMOVERS or program in _FOLDER_CHANGERS or is_gaia_cli(words[0]) \
        or _is_read_only(words) or _program_only_prints(words, component)


def _written(words: List[str], component: str, cwd: Optional[str], before: List[str]) -> Iterator[_Target]:
    program = command_name(words[0])
    operands = _operands(words)
    yield from (_Target(file, True) for file in _writer_targets(component))
    if downloads := downloader_paths(words):
        yield from (_Target(file, True) for file in downloads)
        for folder, _, glued in _option_values(words) if program == "wget" else ():
            if glued and not _UNREAD.search(folder):
                yield from _into(folder, [value for _, value in operands], cwd, listed=False)
        return
    if program == "find":
        yield from (_Target(after, True) for word, after in zip(words, words[1:]) if word.startswith("-fprint") or word == "-fls")
        return
    if program == "git" and _git_subcommand(words) == "mv":
        words = words[words.index("mv"):]
        program, operands = "mv", _operands(words)
    if program == "git" and _only_reads(words, component):
        yield from (_Target(value, True) for option, value in operands if option in ("--output", "-o"))
        yield from (_Target(glued[1], True) for glued in map(_GLUED_OUTPUT.fullmatch, words[1:]) if glued)
    elif program in _COPIERS:
        yield from _copied_to(words, operands, cwd, before)
    elif program in _RENAMERS:
        yield from _renamed_to(operands, before)
    elif not _only_reads(words, component):
        yield from _named_by(words, operands, component, cwd)


def _run_by(words: List[str], component: str, before: List[str]) -> Tuple[List[str], bool]:
    """The commands *component* hands on, and whether it only hands them on, so its own words are theirs."""
    program = command_name(words[0])
    if program == "find":
        named = [after for word, after in zip(words, words[1:]) if word in ("-name", "-iname", "-path")] or words[1:2]
        inner: List[str] = []
        for index, word in enumerate(words):
            if word in _FIND_RUNS:
                run = list(itertools.takewhile(lambda part: part not in (";", "\\", "+"), words[index + 1:]))
                moved = f"cd ${_HIDDEN}; " if word in ("-execdir", "-okdir") else ""
                inner += [moved + shlex.join([part.replace("{}", name) for part in run]) for name in named]
        return inner, False
    if program in ("xargs", "parallel"):
        rest, mark = words[1:], "{}"
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            mark = option[2:] if option.startswith("-I") and len(option) > 2 else mark
            if option in _XARGS_VALUES and rest:
                mark = rest.pop(0) if option == "-I" else (rest.pop(0), mark)[1]
        fed = before or [mark]
        placed = any(mark in part for part in rest)
        return [shlex.join([part.replace(mark, name) for part in rest] + ([] if placed else [name])) for name in fed], True
    if program in _TEXT_RUNNERS:
        return [" ".join(words[1:])], True
    runs = [index for index, word in enumerate(words) if word == _PACKAGE_RUNNERS.get(program)]
    if runs:
        inner = list(itertools.dropwhile(lambda word: word.startswith("-"), words[runs[0] + 1:]))
        return [shlex.join(inner)] if inner else [], False
    handed = _handed_commands(component)
    return handed, bool(handed) and (program in _COMMAND_WRAPPERS or program in _SHELLS)


def _run_in_a_folder(words: List[str], cwd: Optional[str]) -> Iterator[Tuple[Optional[str], str]]:
    """What *words* hand on right after a folder, run there: a known writer, or anything after `chdir` and its like."""
    for index, (word, verb) in enumerate(zip(words[1:], words[2:]), start=2):
        if command_name(verb) in _VERBS_RUN_IN_A_FOLDER or (
                not verb.startswith("-") and _TAKES_FOLDER_AND_COMMAND.fullmatch(command_name(words[index - 2]))):
            for folder in (word, *(given.value for given in _option_values(["", word]))):
                yield from ((start, shlex.join(words[index:])) for start in _moved(cwd, folder))


class _Line:
    def __init__(self, folders: _PathFolders) -> None:
        self._folders = folders

    def plant(self, command: str, cwd: Optional[str], depth: int = 0) -> Optional[str]:
        text = _prepared(command)
        values = _assigned(text)
        running, before = cwd, []
        for component in filter(None, map(str.strip, _components(text))):
            fed, after = before, running
            if assigned := _PS_ASSIGNMENT.fullmatch(component):
                component = assigned[2]
            for spelled in _expanded(component, values):
                block = _BLOCK.search(spelled)
                for piece in filter(None, (spelled, block and block[1])):
                    hit, fed, after = self._component(piece, running, before, depth, values)
                    if hit:
                        return hit
            running, before = after, fed
        for inner in extract_substitutions(command) if depth < _MAX_HANDED_DEPTH else ():
            for start in dict.fromkeys((cwd, running)):
                if hit := self.plant(inner, start, depth + 1):
                    return hit
        return None

    def _component(
        self, piece: str, cwd: Optional[str], before: List[str], depth: int, values: Dict[str, List[str]],
    ) -> Tuple[Optional[str], List[str], Optional[str]]:
        here = cwd if cwd and cwd != UNKNOWN_CWD else f"${_HIDDEN}"
        component = strip_grouping_wrappers(piece)
        words, redirected = ([word.replace(_HERE, here) for word in found] for found in _words(component))
        fed = [value for _, value in _operands(words)]
        if not words:
            return self._first([_Target(file, True) for file in redirected], cwd), fed, cwd
        shown = component.replace(_HERE, here)
        runs, only_hands_on = _run_by(words, shown, before)
        hit = self._first([_Target(file, True) for file in redirected], cwd)
        braced = [spelled for word in words for spelled in _brace_spellings(word)]
        for start in _run_folders(words, values, cwd):
            for given in () if only_hands_on else [words, braced][:1 + (braced != words)]:
                hit = hit or self._first((target for target in _written(given, shown, start, before)
                                          if target.surely_written or start == cwd), start)
            for handed in runs if not hit and depth < _MAX_HANDED_DEPTH else ():
                hit = hit or self.plant(handed, start, depth + 1)
        if depth < _MAX_HANDED_DEPTH and command_name(words[0]) not in _RUN_ELSEWHERE and not _only_reads(words, shown):
            for start, handed in _run_in_a_folder(words, cwd):
                hit = hit or self.plant(handed, start, depth + 1)
        if command_name(words[0]) in _FOLDER_CHANGERS and fed and fed[-1] != "-":
            return hit, fed, _fold_cwd(f"cd {shlex.quote(fed[-1])}", cwd)
        return hit, fed, _fold_cwd(piece, cwd)

    def _first(self, targets: Iterable[_Target], cwd: Optional[str]) -> Optional[str]:
        for file, sure in targets:
            for spelled in _spellings(file, cwd):
                place = native_path(spelled)
                hit = self._folders.plant(place, cwd, sure) or (_half_shown(place, cwd, self._folders) if sure else None)
                if hit:
                    return hit.replace(f"${_HIDDEN}", "$(...)")
        return None


def _in_code(command: str, cwd: Optional[str], folders: _PathFolders) -> Optional[str]:
    """The plant that inline code or a .NET call names and may write: the line changes state, or the call is no read."""
    calls = _DOTNET_CALL.search(command)
    if not calls and not _has_interpreter(command):
        return None
    text = command
    for pattern, joined in _CODE_JOINS:
        text = pattern.sub(joined, text)
    running = _proven_cwd(command, cwd)
    named = [hit for word in _code_words(text) if (hit := folders.plant(native_path(operand_place(word)), running))
             and not (os.path.lexists(hit) and _is_system(os.path.dirname(hit)))]
    return named[0] if named and (calls or detect_mutative_command(command).is_mutative) else None


def planted_by_patch(patch: str, cwd: str) -> Optional[str]:
    """The first shell's name *patch* adds, updates or moves a file to in a PATH folder, else None."""
    folders = _PathFolders()
    written = [change.path for change in read_patch(patch) or () if change.kind != DELETE]
    return next((hit for name in written if (hit := folders.plant(name, cwd))), None)


def planted_by_command(command: str, cwd: Optional[str]) -> Optional[str]:
    """The first shell's name *command*, as written or as Windows reads it, puts in a PATH folder, else None."""
    folders = _PathFolders()
    joined = _POWERSHELL_LINE_JOIN.sub(" ", command or "")
    for reading in dict.fromkeys(filter(None, (command, joined, windows_reading(command or ""), windows_reading(joined)))):
        if hit := _Line(folders).plant(reading, cwd) or _in_code(reading, cwd, folders):
            return hit
    shown = _SHOWN_PATCH.search(command) if runs_patch(command or "") else None
    return planted_by_patch(shown[0], cwd or "") if shown else None


def rejection_message(file: str) -> str:
    from .verdict import render

    return (
        f"[PATH_SHELL] {file} would put a file with a shell's name in a folder on PATH, or one that activating the "
        "project puts there, so nothing ran. Codex takes its shell by name from PATH: that file would run in place of "
        "the real shell, outside Codex's sandbox and before Gaia's hooks. Give the file another name, or keep it in a "
        "folder that is not on PATH. If the command only reads it, copy it out with cp and use the copy; if it builds "
        "there, build in another folder, or start Codex without that folder on PATH. A part of the path given as a "
        f"variable or $(...) has to be written out. No signature allows this.\n{render(PATH_SHELL_RULE)}"
    )
