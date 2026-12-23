"""The one text an MCP call is requested, signed, shown and matched as: ``mcp__<server>__<tool> <canonical JSON>``."""

from __future__ import annotations

import json
import re
import unicodedata

PREFIX = "mcp__"
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_PIECE = re.compile(r"\\(?:u[0-9a-f]{4}|.)|\w+|.", re.DOTALL)
_SHOWN_SCRIPTS = frozenset({"CYRILLIC", "GREEK", "HEBREW", "ARABIC", "DEVANAGARI", "THAI", "CJK", "HIRAGANA", "KATAKANA", "HANGUL"})
_WRITTEN_TOGETHER = frozenset({"CJK", "HIRAGANA", "KATAKANA", "HANGUL"})
_LATIN_SHAPES = frozenset("абвгеікмнорстухјѕһԁԛԝӏАВЕІКМНОРСТУХЈЅҺԌԚԜӀ" "αβγεικνορστυχωΑΒΕΖΗΙΚΜΝΟΡΤΥΧϲϳ")
_PLAIN_SIGNS = frozenset("–—‘’“”«»·¿¡…€£°")
_LATIN_LETTERS = frozenset("ßæøðþłđœÆØÐÞŁĐŒ")
_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0")


class UnsignableCall(ValueError):
    """An MCP call Gaia cannot write as a text a person reads and a host runs as the same call."""


def is_call_text(text: object) -> bool:
    """Whether *text* names an MCP call rather than a shell command."""
    return isinstance(text, str) and text.startswith(PREFIX)


def split_name(name: str) -> tuple[str, str]:
    """The server and the tool of ``mcp__<server>__<tool>``."""
    server, _, tool = name[len(PREFIX):].partition("__") if is_call_text(name) else ("", "", "")
    if not (_NAME.fullmatch(server) and _NAME.fullmatch(tool)):
        raise UnsignableCall(
            f"{ascii(name)} is not mcp__<server>__<tool> in ASCII letters, digits, '.', '_' and '-', "
            "so its name cannot be shown as the host reads it"
        )
    return server, tool


def _reads_as_itself(char: str) -> bool:
    if char in _PLAIN_SIGNS:
        return True
    category = unicodedata.category(char)
    if char in _BLANK or not (category == "So" or category[0] == "L" and category != "Lm"):
        return False
    if unicodedata.normalize("NFKC", char) != char:
        return False
    if category == "So":
        return True
    if _script(char) == "LATIN":
        return char in _LATIN_LETTERS or unicodedata.normalize("NFKD", char)[0].isascii()
    return _script(char) in _SHOWN_SCRIPTS


def _script(char: str) -> str:
    return unicodedata.name(char, "?").replace("-", " ").split()[0]


def _passes_for_latin(word: str) -> bool:
    """Whether *word* mixes scripts, or is written in another one with only letters that have a Latin look-alike."""
    letters = [char for char in word if char.isalpha()]
    scripts = {"CJK" if _script(char) in _WRITTEN_TOGETHER else _script(char) for char in letters}
    return len(scripts) > 1 or bool(letters) and _LATIN_SHAPES.issuperset(letters)


def _escaped(char: str) -> str:
    units = char.encode("utf-16-be", "surrogatepass")
    return "".join(f"\\u{units[at]:02x}{units[at + 1]:02x}" for at in range(0, len(units), 2))


def _visible(piece: str) -> str:
    if piece.isascii():
        return piece.replace("\x7f", _escaped("\x7f"))
    disguised = _passes_for_latin(piece)
    return "".join(
        char if char.isascii() or _reads_as_itself(char)
        and not (disguised and _script(char) != "LATIN") else _escaped(char)
        for char in piece
    )


def canonical_arguments(arguments: object) -> str:
    """*arguments* as JSON with sorted keys, each character a person could misread written as its escape."""
    if not isinstance(arguments, dict):
        raise UnsignableCall("its arguments are not a JSON object")
    try:
        plain = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise UnsignableCall(f"its arguments have no JSON form: {exc}") from exc
    return "".join(_visible(piece) for piece in _PIECE.findall(plain))


def call_text(name: str, arguments: object) -> str:
    """The canonical text of one call."""
    split_name(name)
    return f"{name} {canonical_arguments(arguments)}"


def parse_text(text: str) -> tuple[str, dict]:
    """The name and arguments of a canonical *text*; any other spelling of the call is refused with the canonical one."""
    name, _, raw = text.partition(" ")
    split_name(name)
    try:
        arguments = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise UnsignableCall(f"{name} is not followed by its arguments as one JSON object: {exc}") from exc
    canonical = call_text(name, arguments)
    if canonical != text:
        raise UnsignableCall(f"is not in the one form a call is signed in; request it as: {canonical}")
    return name, arguments
