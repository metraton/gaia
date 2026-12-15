"""Every simple command bash could run from a text, its compounds, groups and substitutions opened."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .shell_parser import (
    _HEREDOC_OPENER,
    _ansi_c_body,
    _backtick_end,
    _construct_end,
    _substitution_end,
    arithmetic_end,
    drop_redirections,
    is_lone_ampersand,
    shell_split,
)

RESERVED_PREFIX = frozenset({"!", "if", "then", "else", "elif", "do", "while", "until", "{", "}", "time", "coproc",
                             "fi", "done", "esac", "-p", "--"})
DATA_COMPOUNDS = frozenset({"case", "for", "select", "[[", "function"})
MAX_DEPTH = 24
_ARRAY_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(?:\[[^]]*\])?\+?=\($")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*(?:\[[^]]*\])?\+?=")
_HERESTRING = re.compile(r"^\d*<<<(.*)$", re.S)


@dataclass(frozen=True)
class SimpleCommand:
    """One command bash may run: its words after quote removal, and what it reads as stdin."""

    words: Tuple[str, ...]
    stdin: Tuple[str, ...]


def simple_commands(text: str, _depth: int = 0) -> List[SimpleCommand]:
    """Each simple command of *text* and of every command text nested in it, outermost first."""
    found: List[SimpleCommand] = []
    nested: List[str] = []
    for raw_words, stdin in _split(text or "", nested):
        words: List[str] = []
        heard = list(stdin)
        for raw in raw_words:
            bodies = substitution_bodies(raw)
            nested.extend(bodies)
            try:
                split = [raw] if bodies else shell_split(raw)
            except ValueError:
                split = [raw]
            herestring = _HERESTRING.match(split[0]) if len(split) == 1 else None
            if herestring and herestring.group(1):
                heard.append(herestring.group(1))
            words.extend(split)
        found.append(SimpleCommand(tuple(_herestring_targets(words, heard)), tuple(heard)))
    for body in nested:
        found.extend(simple_commands(body, _depth + 1) if _depth < MAX_DEPTH else [SimpleCommand((body,), ())])
    return found


def program_words(words: Tuple[str, ...]) -> Tuple[List[str], List[str]]:
    """``(assignments, rest)`` of a command's words: the reserved words before its program dropped, a function name with them."""
    rest = list(words)
    assignments: List[str] = []
    while rest:
        if rest[0] in RESERVED_PREFIX:
            rest.pop(0)
        elif _ASSIGNMENT.match(rest[0]):
            assignments.append(rest.pop(0))
        elif rest[0] == "function" and len(rest) > 1:
            del rest[:2]
        else:
            break
    return assignments, rest


def assignment_value(word: str) -> Optional[str]:
    """The value of a ``NAME=value`` word, or None when *word* assigns nothing."""
    match = _ASSIGNMENT.match(word)
    return word[match.end():] if match else None


def substitution_bodies(raw: str, heredoc: bool = False) -> List[str]:
    """The command texts *raw* runs through ``$( )``, backticks, ``<( )`` and ``>( )``; an unclosed one runs to the end."""
    bodies: List[str] = []
    i, n, double = 0, len(raw), False
    while i < n:
        ch = raw[i]
        if ch == "\\":
            i += 2
            continue
        if not heredoc and not double and ch == "'":
            end = raw.find("'", i + 1)
            i = n if end == -1 else end + 1
            continue
        if not heredoc and not double and raw.startswith("$'", i):
            try:
                i = _ansi_c_body(raw, i + 2)[1]
            except ValueError:
                i = n
            continue
        if ch == '"' and not heredoc:
            double = not double
            i += 1
            continue
        if raw.startswith("$((", i):
            i += 3
            continue
        if raw.startswith("$(", i) or (not double and not heredoc and raw.startswith(("<(", ">("), i)):
            end = _substitution_end(raw, i + 2)
            bodies.append(raw[i + 2:] if end is None else raw[i + 2:end - 1])
            i = n if end is None else end
            continue
        if ch == "`":
            end = _backtick_end(raw, i + 1)
            body = raw[i + 1:] if end is None else raw[i + 1:end - 1]
            bodies.append(re.sub(r"\\([\\`$])", r"\1", body))
            i = n if end is None else end
            continue
        i += 1
    return bodies


def _herestring_targets(words: List[str], heard: List[str]) -> List[str]:
    for index, word in enumerate(words[:-1]):
        if re.fullmatch(r"\d*<<<", word):
            heard.append(words[index + 1])
    return drop_redirections(words)


def _split(text: str, nested: List[str]) -> List[Tuple[List[str], List[str]]]:
    commands: List[Tuple[List[str], List[str]]] = []
    words: List[str] = []
    stdin: List[str] = []
    word: List[str] = []
    pending: List[Tuple[str, bool, bool, List[str]]] = []
    i, n = 0, len(text)

    def end_word() -> None:
        if word:
            words.append("".join(word))
            word.clear()

    def end_command() -> None:
        nonlocal words, stdin
        end_word()
        if words or stdin:
            commands.append((words, stdin))
        words, stdin = [], []

    while i < n:
        ch = text[i]
        if text.startswith("\\\n", i):
            i += 2
        elif ch in " \t":
            end_word()
            i += 1
        elif ch == "\n":
            end_command()
            i = _heredoc_bodies(text, i + 1, pending, nested)
            pending = []
        elif ch == "#" and not word:
            newline = text.find("\n", i)
            i = n if newline == -1 else newline
        elif text.startswith("<<<", i):
            word.append("<<<")
            i += 3
        elif text.startswith("<<", i):
            opener = _HEREDOC_OPENER.match(text, i)
            if opener is None:
                word.append(text[i:])
                i = n
                continue
            end_word()
            delimiter = next(g for g in opener.groups()[1:] if g is not None)
            pending.append((delimiter, opener.group(1) == "-", opener.group(4) is not None, stdin))
            i = opener.end()
        elif ch == "(" and word and _ARRAY_ASSIGNMENT.search("".join(word) + "("):
            end = _substitution_end(text, i + 1)
            nested.append(text[i + 1:] if end is None else text[i + 1:end - 1])
            word.append("()")
            i = n if end is None else end
        elif ch == "(" and not word and text.startswith("((", i) and arithmetic_end(text, i) is not None:
            end = arithmetic_end(text, i)
            nested.extend(substitution_bodies(text[i:end]))
            word.append("0")
            i = end
        elif ch in "()":
            end_command()
            i += 1
        elif ch == ";":
            end_command()
            i += next(len(op) for op in (";;&", ";;", ";&", ";") if text.startswith(op, i))
        elif ch == "|":
            end_command()
            i += 2 if text.startswith(("||", "|&"), i) else 1
        elif ch == "&" and (text.startswith("&&", i) or is_lone_ampersand(text, i)):
            end_command()
            i += 2 if text.startswith("&&", i) else 1
        else:
            end = _construct_end(text, i, not word)
            if end is None:
                word.append(text[i:])
                i = n
                continue
            word.append(text[i:end])
            i = end
    end_command()
    _heredoc_bodies(text, n, pending, nested)
    return commands


def _heredoc_bodies(text: str, i: int, pending: List[Tuple[str, bool, bool, List[str]]], nested: List[str]) -> int:
    for delimiter, strip_tabs, expands, stdin in pending:
        lines: List[str] = []
        while i < len(text):
            newline = text.find("\n", i)
            line = text[i:] if newline == -1 else text[i:newline]
            i = len(text) if newline == -1 else newline + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
            lines.append(line)
        body = "\n".join(lines)
        stdin.append(body)
        if expands:
            nested.extend(substitution_bodies(body, heredoc=True))
    return i
