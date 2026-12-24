"""Every command a line shows, read once for bash, cmd and PowerShell: its words, the files it redirects to, and what it nests."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

LITERAL_DOLLAR = "\ue000"

_MAX_DEPTH = 24
_BLANKS = " \t\r"
_REDIRECT = re.compile(r"(?:\d*|\*)(?P<op>&>>|&>|>>|>\||>&|>|<<<|<<-|<<|<&|<>|<)")
_DESCRIPTOR = re.compile(r"\d*-?")
_LITERAL_BRACES = re.compile(r"\{[^\s{};|&<>()'\"]*\}")
_BLOCK_LEADS = frozenset({
    "foreach-object", "foreach", "%", "where-object", "where", "?", "try", "catch", "finally", "else", "do", "begin", "process", "end",
})
_DOUBLE_QUOTE_ESCAPABLE = '$`"\\\n'


@dataclass
class Word:
    """One word: *text* as bash passes it, *typed* with its backslashes kept, *group* the commands of a leading ``( )``."""

    text: str = ""
    typed: str = ""
    quoted: bool = False
    block: bool = False
    group: Optional[List["Command"]] = None

    def add(self, text: str, typed: Optional[str] = None) -> None:
        """Append *text*, and *typed* when the backslashes the line shows differ from it."""
        self.text += text
        self.typed += text if typed is None else typed


@dataclass
class Command:
    """One command: *blocks* are the sequences it nests, *calls* the ``name(...)`` members it calls, *bodies* its heredocs."""

    words: List[Word] = field(default_factory=list)
    outputs: List[Word] = field(default_factory=list)
    bodies: List[str] = field(default_factory=list)
    blocks: List[List["Command"]] = field(default_factory=list)
    calls: List[Tuple[Word, List["Command"]]] = field(default_factory=list)
    piped: bool = False

    def is_empty(self) -> bool:
        """True when nothing was read into it."""
        return not (self.words or self.outputs or self.bodies or self.blocks or self.calls)


def visible_commands(text: str) -> List[Command]:
    """The sequence of commands *text* shows, each with what it nests."""
    return _Reader(text or "").sequence("")


class _Reader:
    def __init__(self, text: str, depth: int = 0) -> None:
        self.text = text
        self.at = 0
        self.depth = depth

    def sequence(self, closer: str) -> List[Command]:
        """The commands up to *closer*, which is consumed, or to the end of the text."""
        text, commands, current = self.text, [], Command()
        heredocs: List[Tuple[str, bool, bool, Command]] = []
        self.depth += 1

        def close(piped: bool = False) -> None:
            nonlocal current
            if not current.is_empty():
                commands.append(current)
            current = Command(piped=piped)

        while self.at < len(text):
            char = text[self.at]
            if closer and char == closer:
                self.at += 1
                break
            if char in _BLANKS:
                self.at += 1
            elif char in "\\`" and re.match(r"\r?\n", text[self.at + 1:self.at + 3]):
                self.at = text.index("\n", self.at) + 1
            elif char == "\n":
                self.at += 1
                self._heredoc_bodies(heredocs)
                heredocs = []
                close()
            elif char == "#":
                newline = text.find("\n", self.at)
                self.at = len(text) if newline == -1 else newline
            elif char == ";" or char in ")}":
                self.at += 1
                close()
            elif char == "|":
                double = text.startswith("||", self.at)
                self.at += 2 if double or text.startswith("|&", self.at) else 1
                close(piped=not double)
            elif text.startswith(("<(", ">("), self.at):
                self.at += 2
                current.blocks.append(self._nested(")"))
                current.words.append(Word(quoted=True))
            elif _REDIRECT.match(text, self.at):
                self._redirect(current, heredocs)
            elif char == "&":
                self.at += 2 if text.startswith("&&", self.at) else 1
                close()
            else:
                current.words.append(self._word(current))
        self._heredoc_bodies(heredocs)
        close()
        self.depth -= 1
        return commands

    def _nested(self, closer: str) -> List[Command]:
        if self.depth < _MAX_DEPTH:
            return self.sequence(closer)
        rest, self.at = self.text[self.at:], len(self.text)
        return [Command(words=[Word("", ""), Word(word, word)]) for word in re.split(r"[\s'\"(){};|&<>]+", rest) if word]

    def _redirect(self, current: Command, heredocs: List[Tuple[str, bool, bool, Command]]) -> None:
        match = _REDIRECT.match(self.text, self.at)
        operator = match["op"]
        self.at = match.end()
        while self.text[self.at:self.at + 1] and self.text[self.at] in _BLANKS:
            self.at += 1
        if not self.text[self.at:self.at + 1] or self.text[self.at] in ";|&\n)":
            return
        word = self._word(current)
        if operator in ("<<", "<<-"):
            heredocs.append((word.text, operator == "<<-", word.quoted, current))
        elif operator == "<<<":
            current.bodies.append(word.text.replace(LITERAL_DOLLAR, "$"))
        elif operator.endswith("&") and _DESCRIPTOR.fullmatch(word.text):
            return
        elif operator not in ("<", "<&"):
            current.outputs.append(word)

    def _heredoc_bodies(self, heredocs: List[Tuple[str, bool, bool, Command]]) -> None:
        from ..tools.shell_commands import substitution_bodies

        for delimiter, strip_tabs, quoted, command in heredocs:
            lines: List[str] = []
            while self.at < len(self.text):
                newline = self.text.find("\n", self.at)
                stop = len(self.text) if newline == -1 else newline
                line, self.at = self.text[self.at:stop], min(stop + 1, len(self.text))
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            command.bodies.append(body)
            for inner in () if quoted else substitution_bodies(body, heredoc=True):
                command.blocks.append(_Reader(inner, self.depth).sequence(""))

    def _word(self, command: Command) -> Word:
        text, word, start = self.text, Word(), self.at
        while self.at < len(text):
            char = text[self.at]
            following = text[self.at + 1:self.at + 2]
            if char in _BLANKS + "\n;|&<>)":
                break
            if char == "\\":
                self.at += 2
                if following == "\n":
                    continue
                word.add(LITERAL_DOLLAR if following == "$" else following, "\\" + following)
            elif char == "'":
                self._single_quoted(word)
            elif text.startswith("$'", self.at):
                self._ansi_c_quoted(word)
            elif char == '"' or text.startswith('$"', self.at):
                self.at += char == "$"
                self._double_quoted(word, command)
            elif char == "`":
                self._backtick(word, command, len(text))
            elif text.startswith("$((", self.at) and text.find("))", self.at) != -1:
                self.at = text.index("))", self.at) + 2
                word.add("0")
            elif text.startswith("$(", self.at):
                self._substitution(word, command)
            elif text.startswith("${", self.at) and text.find("}", self.at) != -1:
                stop = text.index("}", self.at) + 1
                word.add(text[self.at:stop])
                self.at = stop
            elif char == "(":
                self._parenthesis(word, command, self.at == start)
            elif char == "{":
                if not self._brace(word, command, self.at == start):
                    break
            elif char == "}":
                break
            else:
                word.add(char)
                self.at += 1
        self.at = max(self.at, start + 1)
        return word

    def _single_quoted(self, word: Word) -> None:
        end = self.text.find("'", self.at + 1)
        if end == -1:
            word.add("'")
            self.at += 1
            return
        word.add(self.text[self.at + 1:end].replace("$", LITERAL_DOLLAR))
        word.quoted = True
        self.at = end + 1

    def _ansi_c_quoted(self, word: Word) -> None:
        from ..tools.shell_parser import _ansi_c_body

        try:
            body, self.at = _ansi_c_body(self.text, self.at + 2)
        except ValueError:
            word.add("$")
            self.at += 1
            return
        word.add(body.replace("$", LITERAL_DOLLAR))
        word.quoted = True

    def _double_quoted(self, word: Word, command: Command) -> None:
        opened = self.at
        for backslash_escapes in (True, False):
            read, nested = Word(), Command()
            self.at = opened + 1
            if self._double_quoted_body(read, nested, backslash_escapes):
                word.add(read.text, read.typed)
                word.quoted = True
                word.group = word.group or read.group
                command.blocks += nested.blocks
                return
        word.add('"')
        self.at = opened + 1

    def _double_quoted_body(self, word: Word, command: Command, backslash_escapes: bool) -> bool:
        text = self.text
        while self.at < len(text):
            char, following = text[self.at], text[self.at + 1:self.at + 2]
            if char == '"':
                self.at += 1
                return True
            if char == "\\" and backslash_escapes and following and following in _DOUBLE_QUOTE_ESCAPABLE:
                shown = {"$": LITERAL_DOLLAR, "\n": ""}.get(following, following)
                word.add(shown, following if following in '"\n' else "\\" + shown)
                self.at += 2
            elif text.startswith("$(", self.at) and not text.startswith("$((", self.at):
                self._substitution(word, command)
            elif char == "`":
                closing = text.find('"', self.at)
                self._backtick(word, command, len(text) if closing == -1 else closing)
            else:
                word.add(char)
                self.at += 1
        return False

    def _substitution(self, word: Word, command: Command) -> None:
        self.at += 2
        nested = self._nested(")")
        command.blocks.append(nested)
        if not word.text and word.group is None:
            word.group = nested

    def _backtick(self, word: Word, command: Command, limit: int) -> None:
        end = self.text.find("`", self.at + 1, limit)
        if end == -1:
            self.at += 1
            return
        nested = _Reader(self.text[self.at + 1:end], self.depth).sequence("")
        self.at = end + 1
        command.blocks.append(nested)
        if not word.text and word.group is None:
            word.group = nested

    def _parenthesis(self, word: Word, command: Command, leads: bool) -> None:
        self.at += 1
        nested = self._nested(")")
        command.blocks.append(nested)
        if leads:
            word.group = nested
        else:
            command.calls.append((Word(word.text, word.typed, group=word.group), nested))
            word.add("()")

    def _brace(self, word: Word, command: Command, leads: bool) -> bool:
        literal = _LITERAL_BRACES.match(self.text, self.at)
        first = command.words[0].text.lower() if command.words else ""
        opens_block = leads and (first in _BLOCK_LEADS or bool(command.words) and command.words[-1].block)
        if literal and not opens_block and not (word.text.lower() in _BLOCK_LEADS and word.text):
            word.add(literal.group(0))
            self.at = literal.end()
            return True
        if not leads:
            return False
        self.at += 1
        command.blocks.append(self._nested("}"))
        word.block = True
        return True
