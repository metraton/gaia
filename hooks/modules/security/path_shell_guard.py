"""Refuses, on Codex, a visible command or patch that puts a file with a shell's name in a folder on PATH."""

from __future__ import annotations

import glob
import os
import re
import shlex
from typing import Iterator, List, Optional, Tuple

from gaia.path_shells import codex_path, is_path_folder, names_shell

from .canonical_path import command_name, native_path
from .mutative_verbs import UNKNOWN_CWD, detect_mutative_command
from .protected_path_guard import (
    _ASSIGNMENT,
    _GIT_WRITE_SUBCOMMANDS,
    _MAX_HANDED_DEPTH,
    _code_words,
    _components,
    _fold_cwd,
    _git_subcommand,
    _handed_commands,
    _has_interpreter,
    _is_read_only,
    _pattern_spellings,
    _proven_cwd,
    _substituted_lines,
    copied_sources,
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
_CREATORS = frozenset({"tee", "tee-object", "touch", "truncate", "chmod", "sponge", "new-item", "ni", "mklink"})
_CONTENT_WRITERS = frozenset({"set-content", "sc", "add-content", "ac", "out-file"})
_PACKAGE_INSTALLERS = frozenset({"pip", "pip3", "uv", "pipx", "poetry", "npm", "pnpm", "yarn", "bun"})

_DESTINATION_OPTION = re.compile(r"-t|--target-directory|-des[a-z]*", re.I)
_SOURCE_OPTION = re.compile(r"-pa[a-z]*|-lit[a-z]*|-lp|-ta[a-z]*|-va[a-z]*", re.I)
_OUTPUT_OPTION = re.compile(r"--?o(?:ut[a-z-]*)?|--dest[a-z-]*|--target[a-z-]*|--dir[a-z-]*|--prefix|-d|-C", re.I)
_WRITTEN_PATH_OPTION = re.compile(r"-p[a-z]*|-lit[a-z]*|-lp|-f[a-z]*", re.I)
_SWITCH = re.compile(r"-(?:force|nonewline|noclobber|append|passthru|confirm|verbose|whatif|recurse)", re.I)
_PATCH_WRITE = re.compile(r"(?m)^\*\*\* (?:Add File|Update File|Move to): (.+?)\s*$")

_Operand = Tuple[str, str]


def _words(component: str) -> Tuple[List[str], List[str]]:
    lexer = shlex.shlex(component, posix=True, punctuation_chars="<>")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = component.replace(">", " > ").split()
    words: List[str] = []
    written: List[str] = []
    pending = ""
    for token in tokens:
        if token and not token.strip("<>"):
            pending = token
        elif pending:
            written += [token] if ">" in pending else []
            pending = ""
        else:
            words.append(token)
    while words and _ASSIGNMENT.fullmatch(words[0]):
        words = words[1:]
    return words, written


def _operands(words: List[str]) -> List[_Operand]:
    """Each argument with the option in front of it, "" when none is; an attached value is its option's."""
    found: List[_Operand] = []
    option = ""
    for word in words[1:]:
        if word.startswith("--") and "=" in word:
            found.append(tuple(word.split("=", 1)))
        elif re.match(r"-[toC][^-\s]*[/\\.]", word):
            found.append((word[:2], word[2:]))
        elif word.startswith("-") and len(word) > 1:
            option = "" if _SWITCH.fullmatch(word) else word
            continue
        else:
            found.append((option, word))
        option = ""
    return found


def _carried_names(operand: str, cwd: Optional[str]) -> List[str]:
    """The names a copy of *operand* gives its destination folder: its own, each a glob matches, each a folder holds."""
    names: List[str] = []
    for item in operand.split(","):
        place = operand_place(item)
        if cwd and cwd != UNKNOWN_CWD:
            place = os.path.join(cwd, place)
        for spelled in _pattern_spellings(place) if glob.has_magic(place) else [place]:
            names.append(os.path.basename(spelled.rstrip("/\\")))
            try:
                names += os.listdir(spelled) if os.path.isdir(spelled) else []
            except OSError:
                continue
    return names


def _into(folder: str, operands: List[_Operand], cwd: Optional[str]) -> Iterator[str]:
    for _, other in operands:
        if other != folder:
            yield from (os.path.join(folder, name) for name in _carried_names(other, cwd) if names_shell(name))


def _copied_to(words: List[str], operands: List[_Operand], cwd: Optional[str]) -> Iterator[str]:
    read = {words[index] for index in copied_sources(words)}
    aimed = [value for option, value in operands if _DESTINATION_OPTION.fullmatch(option)]
    destinations = aimed or [
        value for index, (option, value) in enumerate(operands)
        if index and value not in read and not _SOURCE_OPTION.fullmatch(option)
    ]
    if len(operands) == 1 and command_name(words[0]) == "ln":
        destinations = ["."]
    for destination in destinations:
        yield destination
        yield from _into(destination, operands, cwd)


def _written(component: str, cwd: Optional[str]) -> Iterator[str]:
    words, redirected = _words(strip_grouping_wrappers(component))
    yield from redirected
    if not words:
        return
    yield from _writer_targets(component)
    yield from downloader_paths(words)
    program = command_name(words[0])
    if program == "git":
        subcommand = _git_subcommand(words)
        if subcommand not in _GIT_WRITE_SUBCOMMANDS:
            return
        words = words[words.index(subcommand):]
        program = "mv" if subcommand == "mv" else "git"
    operands = _operands(words)
    if program in _COPIERS:
        yield from _copied_to(words, operands, cwd)
    elif program in _RENAMERS and operands:
        yield from _into(os.path.dirname(operands[0][1]) or ".", operands[1:], cwd)
    elif program in _CREATORS or program == "git":
        targets = [operand for operand in operands if not re.match(r"-(?:ta|va)", operand[0], re.I)]
        for _, value in targets:
            yield value
            yield from _into(value, targets, cwd)
    elif program in _CONTENT_WRITERS:
        yield from [value for option, value in operands if not option][:1]
        yield from (value for option, value in operands if _WRITTEN_PATH_OPTION.fullmatch(option))
    elif not _is_read_only(words):
        for option, value in operands:
            if _OUTPUT_OPTION.fullmatch(option):
                yield value
                if not _PACKAGE_INSTALLERS & {command_name(word) for word in words[:3]}:
                    yield from _into(value, operands, cwd)


def _is_plant(target: str, cwd: Optional[str], path: str) -> Optional[str]:
    """*target* as an absolute file when it, or the file its link leads to, is a shell's name in a PATH folder."""
    place = native_path(operand_place(target.lstrip("&|")))
    if not place or (not os.path.isabs(place) and (not cwd or cwd == UNKNOWN_CWD)):
        return None
    named = os.path.normpath(os.path.join(cwd or "", place))
    for file in (named, os.path.realpath(named)):
        folder, name = os.path.split(file)
        if names_shell(name) and is_path_folder(folder, cwd or folder, path):
            return named
    return None


def _in_line(command: str, cwd: Optional[str], path: str, depth: int = 0) -> Optional[str]:
    for line in _substituted_lines(command):
        running = cwd
        for component in filter(None, map(str.strip, _components(line))):
            for target in _written(component, running):
                if hit := _is_plant(target, running, path):
                    return hit
            for handed in _handed_commands(component) if depth < _MAX_HANDED_DEPTH else ():
                if hit := _in_line(handed, running, path, depth + 1):
                    return hit
            running = _fold_cwd(component, running)
    for inner in extract_substitutions(command) if depth < _MAX_HANDED_DEPTH else ():
        if hit := _in_line(inner, cwd, path, depth + 1):
            return hit
    return None


def _in_code(command: str, cwd: Optional[str], path: str) -> Optional[str]:
    """The plant that inline code or a .NET call names and may write: it is not there yet, and the line changes state."""
    if not _has_interpreter(command) and "::" not in command:
        return None
    running = _proven_cwd(command, cwd)
    named = [hit for word in _code_words(command) if (hit := _is_plant(word, running, path)) and not os.path.lexists(hit)]
    return named[0] if named and detect_mutative_command(command).is_mutative else None


def planted_by_patch(patch: str, cwd: str) -> Optional[str]:
    """The first shell's name *patch* adds, updates or moves a file to in a PATH folder, else None."""
    path = codex_path()
    return next((hit for name in _PATCH_WRITE.findall(patch or "") if (hit := _is_plant(name, cwd, path))), None)


def planted_by_command(command: str, cwd: Optional[str]) -> Optional[str]:
    """The first shell's name *command*, as written or as Windows reads it, puts in a PATH folder, else None."""
    path = codex_path()
    for reading in filter(None, (command, windows_reading(command or ""))):
        if hit := _in_line(reading, cwd, path) or _in_code(reading, cwd, path):
            return hit
    return planted_by_patch(command, cwd or "") if "*** Begin Patch" in (command or "") else None


def rejection_message(file: str) -> str:
    from .verdict import render

    return (
        f"[PATH_SHELL] {file} would put a file with a shell's name in a folder on PATH, or one that activating the "
        "project puts there, so nothing ran. Codex takes its shell by name from PATH: that file would run in place of "
        "the real shell, outside Codex's sandbox and before Gaia's hooks. Give the file another name, or keep it in a "
        f"folder that is not on PATH. No signature allows this.\n{render(PATH_SHELL_RULE)}"
    )
