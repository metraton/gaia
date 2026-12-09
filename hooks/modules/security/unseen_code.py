"""Where the code a command line executes comes from, and whether the line shows it.

A shell, a language interpreter and the ``source``/``.``/``eval`` builtins run
their input as a program. The line shows that program only when it is a
literal word or a literal file the classifier can read. A process
substitution, a pipe or a redirected stream, a word the shell computes, and a
descriptor path hand them a program the text does not contain, so no lane can
judge it (``unseen``). A shell or ``eval`` handed a literal command string is
the shell wrapper (``string``); a language interpreter handed literal inline
code is judged by its content lanes (``inline``).

The runner is found by what each argv does, not by who launches it: every
argv the line starts -- after leading assignments and the wrappers
``mutative_verbs`` peels, and at any argument of an executor or of a program
no classifier rule models (a multi-call binary such as ``toybox``) -- is read
for its program source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple

from .canonical_path import program_identity
from .mutative_verbs import (
    COMMAND_EXECUTORS,
    INLINE_CODE_MAP,
    SCRIPT_FILE_INTERPRETERS,
    consume_shell_word,
    interpreter_family,
    is_unmodelled_cli,
    peel_leading_command_wrappers,
    unquoted_expansion,
)
from .nested_executors import EXECUTOR_PROGRAMS as NESTED_EXECUTOR_PROGRAMS
from .shell_substitution import extract_substitutions
from .shell_unwrapper import LONG_VALUE_OPTIONS, SHELLS

# ..tools is imported inside the functions that use it: modules/tools/__init__.py
# imports bash_validator, which imports this module, so a top-level import cycles.

UNSEEN, STRING, INLINE = "unseen", "string", "inline"
_HEREDOC_OPENER = re.compile(r"<<(?!<)")
_STRENGTH = {INLINE: 1, STRING: 2, UNSEEN: 3}
_SOURCE_BUILTINS = frozenset({"source", "."})
_STREAM_PATHS = ("/dev/stdin", "/dev/fd/", "/proc/self/fd/", "/dev/tcp/", "/dev/udp/")
_MAX_DEPTH = 64


@dataclass(frozen=True)
class ProgramSource:
    """One argv's program: its kind, runner, code word and producing command."""

    kind: str
    runner: str
    code: str = ""
    producer: str = ""


def program_source(command: str) -> Optional[ProgramSource]:
    """The strongest program source any argv of *command* executes, its substitution bodies included; None when nothing on the line runs a program."""
    return _strongest(_sources(command, 0))


def _strongest(sources: "Iterator[ProgramSource]") -> Optional[ProgramSource]:
    best: Optional[ProgramSource] = None
    for source in sources:
        if best is None or _STRENGTH[source.kind] > _STRENGTH[best.kind]:
            best = source
        if best.kind == UNSEEN:
            break
    return best


def _sources(command: str, depth: int) -> Iterator[ProgramSource]:
    from ..tools.stage_decomposer import StageDecomposer

    if depth > _MAX_DEPTH:
        yield ProgramSource(UNSEEN, "", producer=command)
        return
    stages = StageDecomposer().decompose(command).stages
    for index, stage in enumerate(stages):
        previous = stages[index - 1] if index else None
        piped = previous is not None and previous.operator == "|"
        # A heredoc's body is on the line, and the heredoc lane reads it as the program.
        feeder = previous.command if piped and not _HEREDOC_OPENER.search(previous.command) else ""
        for argv, behind_executor in _argv_readings(stage.command, depth):
            found = _argv_source(argv, feeder)
            # A shown string inside a substitution or behind an executor is judged by that lane.
            if found is not None and (found.kind == UNSEEN or not (behind_executor or depth)):
                yield found
    for body in extract_substitutions(command, top_level_only=True):
        yield from _sources(body, depth + 1)


def _raw_words(text: str) -> List[str]:
    """The words of *text* as written, quotes kept; a process substitution is one word."""
    words, i, n = [], 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        start = i
        while i < n and not text[i].isspace():
            if text[i] in "<>" and text[i + 1:i + 2] == "(":
                i = _past_group(text, i + 1)
            else:
                end = consume_shell_word(text, i)
                resume = _past_attached_group(text, start, end)
                if resume <= end:
                    i = end
                    break
                i = resume
        words.append(text[start:i])
    return words


def _past_attached_group(text: str, start: int, end: int) -> int:
    """Where a word cut at *end* really ends when the cut fell inside an attached ``<(``/``>(`` group; *end* otherwise."""
    opener = max(text.rfind("<(", start, end), text.rfind(">(", start, end))
    return end if opener == -1 else max(end, _past_group(text, opener + 1))


def _past_group(text: str, open_index: int) -> int:
    depth, i, n = 0, open_index, len(text)
    while i < n:
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char in "'\"":
            closing = text.find(char, i + 1)
            i = n if closing == -1 else closing + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _unquoted(word: str) -> str:
    from ..tools.shell_parser import shell_split

    try:
        parts = shell_split(word)
    except ValueError:
        return word
    return parts[0] if len(parts) == 1 else word


def _runner(word: str) -> str:
    """The identity of the program *word* names when that program executes its input as code, else ``""``."""
    if not word or word[0] in "-<>$`":
        return ""
    name = program_identity(_unquoted(word))
    if name in _SOURCE_BUILTINS or name == "eval" or name in SHELLS:
        return name
    family = interpreter_family(name)
    return family if family in INLINE_CODE_MAP or family in SCRIPT_FILE_INTERPRETERS else ""


def _executes_by_grammar(name: str) -> bool:
    """True when a lane with its own grammar judges the command *name* runs (xargs, op run, kubectl exec, ...)."""
    return name in COMMAND_EXECUTORS or name in NESTED_EXECUTOR_PROGRAMS


def _argv_readings(text: str, depth: int, behind_executor: bool = False) -> Iterator[Tuple[List[str], bool]]:
    """Every argv *text* may start, and whether an executor with its own grammar launches it.

    The peeled command itself comes first; behind an executor or a program no
    classifier rule models, so does the argv starting at the first argument
    that names a runner. Behind an executor, or after a ``--``, only code the
    line does not show is this module's: the executor's lane judges a
    literal command string.
    """
    peeled = peel_leading_command_wrappers(text.strip())[0]
    words = _raw_words(peeled)
    if not words:
        return
    yield words, behind_executor
    name = program_identity(_unquoted(words[0]))
    if depth > _MAX_DEPTH or _runner(words[0]) or not name or not (
        _executes_by_grammar(name) or is_unmodelled_cli(name)
    ):
        return
    for index in range(1, len(words)):
        if _runner(words[index]):
            behind = behind_executor or _executes_by_grammar(name) or "--" in words[1:index]
            yield from _argv_readings(" ".join(words[index:]), depth + 1, behind)
            return


def _redirect_split(words: List[str]) -> Tuple[List[str], dict]:
    """*words* without redirections, and the stdin redirections they carried."""
    operands, stdin, i = [], {}, 0
    while i < len(words):
        word = words[i].lstrip("0123456789")
        for operator in ("<<<", "<<", "<", ">>", ">|", ">"):
            if word.startswith(operator) and not word.startswith(("<(", ">(")):
                target = word[len(operator):]
                if not target and i + 1 < len(words):
                    i += 1
                    target = words[i]
                if operator in ("<<<", "<<", "<"):
                    stdin[operator] = target
                break
        else:
            operands.append(words[i])
        i += 1
    return operands, stdin


def _streamed(word: str) -> Optional[str]:
    """The producer of a program-designating *word* the line does not show (``""`` when none is named); None when the word is literal text or a literal file."""
    if word[:2] in ("<(", ">("):
        return word[2:-1] if word.endswith(")") else word[2:]
    if unquoted_expansion(word) is not None:
        bodies = extract_substitutions(word, top_level_only=True)
        return bodies[0] if bodies else ""
    value = _unquoted(word)
    if value == "-" or value.startswith(_STREAM_PATHS):
        return ""
    return None


def _argv_source(words: List[str], feeder: str) -> Optional[ProgramSource]:
    runner = _runner(words[0])
    if not runner:
        return None
    operands, stdin = _redirect_split(words[1:])
    if runner == "eval":
        computed = next((p for w in operands if (p := _streamed(w)) is not None), None)
        return ProgramSource(UNSEEN if computed is not None else STRING, runner, " ".join(operands), computed or "")
    if runner in _SOURCE_BUILTINS:
        return _file_source(runner, operands[0], feeder, stdin) if operands else None
    if runner in SHELLS:
        return _shell_source(runner, operands, feeder, stdin)
    return _interpreter_source(runner, operands, feeder, stdin)


def _code_source(runner: str, code: str, literal_kind: str) -> ProgramSource:
    producer = _streamed(code)
    if producer is None:
        return ProgramSource(literal_kind, runner, _unquoted(code))
    return ProgramSource(UNSEEN, runner, code, producer)


def _file_source(runner: str, operand: str, feeder: str, stdin: dict) -> Optional[ProgramSource]:
    if _unquoted(operand) == "-":
        return _stdin_source(runner, feeder, stdin)
    producer = _streamed(operand)
    return None if producer is None else ProgramSource(UNSEEN, runner, operand, producer)


def _stdin_source(runner: str, feeder: str, stdin: dict) -> Optional[ProgramSource]:
    """The program a runner reads from standard input: a heredoc is shown (``program_heredoc`` reads it), anything else is not."""
    if "<<" in stdin:
        return None
    if "<<<" in stdin:
        return _code_source(runner, stdin["<<<"], INLINE) if _streamed(stdin["<<<"]) is not None else None
    if "<" in stdin:
        producer = _streamed(stdin["<"])
        return ProgramSource(UNSEEN, runner, stdin["<"], producer or "")
    if feeder:
        return ProgramSource(UNSEEN, runner, producer=feeder)
    return None


def _shell_source(runner: str, operands: List[str], feeder: str, stdin: dict) -> Optional[ProgramSource]:
    """Read *operands* the way a shell reads its options: ``-c`` takes the program as a string, ``-s`` or no operand reads it from stdin, else the first operand is the script."""
    runs_string = reads_stdin = False
    i = 0
    while i < len(operands):
        word = _unquoted(operands[i])
        if word in ("-", "--"):
            i += 1
            break
        if not word.startswith(("-", "+")) or len(word) == 1:
            break
        if word.startswith("--"):
            name, _, value = word.partition("=")
            if name == "--command":
                return _code_source(runner, value, STRING) if value else (
                    _code_source(runner, operands[i + 1], STRING) if i + 1 < len(operands) else None)
            if name in LONG_VALUE_OPTIONS and not value:
                i += 1
        else:
            runs_string = runs_string or "c" in word[1:]
            reads_stdin = reads_stdin or "s" in word[1:]
            if "o" in word[1:] or "O" in word[1:]:
                i += 1
        i += 1
    rest = operands[i:]
    if runs_string:
        return _code_source(runner, rest[0], STRING) if rest else None
    if rest and not reads_stdin:
        return _file_source(runner, rest[0], feeder, stdin)
    return _stdin_source(runner, feeder, stdin)


def _interpreter_source(runner: str, operands: List[str], feeder: str, stdin: dict) -> Optional[ProgramSource]:
    """Read *operands* the way an interpreter does: its inline-code flag takes the program as a word, ``-m`` names an installed module, else the first operand is the script."""
    inline_flags = INLINE_CODE_MAP.get(runner, frozenset())
    for index, operand in enumerate(operands):
        word = _unquoted(operand)
        if word in inline_flags:
            return _code_source(runner, operands[index + 1], INLINE) if index + 1 < len(operands) else None
        if word == "-m":
            return None
        if word == "-" or not word.startswith("-"):
            return _file_source(runner, operand, feeder, stdin)
    return _stdin_source(runner, feeder, stdin)
