"""What a signature will do, one line per effect class and object, most severe first, computed from each step's sealed verdict."""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from gaia.approvals.core import ensure_hooks_importable, is_signed

DELETE, PUBLISH, CHANGE, CREATE, LOCAL_CREATE, LOCAL = range(6)
SYMBOLS = {DELETE: "✖", PUBLISH: "↑", CHANGE: "⚠", CREATE: "+", LOCAL_CREATE: "+", LOCAL: "·"}
WHERE_MAX = 48

_DELETE_PROGRAMS = frozenset({"rm", "rmdir", "unlink", "shred", "srm"})
_CREATE_PROGRAMS = frozenset({"mkdir", "touch"})
_MOVE_PROGRAMS = {"mv": "Moves", "cp": "Copies", "rsync": "Copies", "ln": "Links"}
_FOLDER_PROGRAMS = frozenset({"rmdir", "mkdir"})
_FILE_ONLY_PROGRAMS = frozenset({"touch", "unlink", "shred", "srm"})
_SEND_VERBS = frozenset({"send", "reply", "post", "comment", "submit"})
_FILE_NAME = re.compile(r"[\w-]\.[A-Za-z][A-Za-z0-9]{0,7}$")
_CHAIN = re.compile(r"--consent-chain[= ](v\d+)\.\.(v\d+)")
_PROTECTED_BRANCHES = frozenset({"main", "master"})


@dataclass
class _Effect:
    """One step's effect: its class, the verb it shows and what it lands on."""

    rank: int
    verb: str
    note: str
    noun: str = ""
    operands: list[str] = field(default_factory=list)
    where: str = ""
    commands: int = 1

    def key(self) -> tuple:
        return (self.rank, self.verb, self.note, bool(self.operands),
                () if self.operands else (self.noun, self.where))


def _words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        words = words[1:]
    return words


def _program(words: Sequence[str]) -> str:
    return posixpath.basename(words[0]) if words else ""


def _home_relative(path: str) -> str:
    home = str(Path.home())
    if home != "/" and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def _elided(where: str) -> str:
    if len(where) <= WHERE_MAX:
        return where
    parts = where.split("/")
    if len(parts) > 4:
        shortened = "/".join([*parts[:3], "…", parts[-1]])
        if len(shortened) <= WHERE_MAX:
            return shortened
    half = (WHERE_MAX - 1) // 2
    return f"{where[:half]}…{where[-half:]}"


def _absolute(operand: str, cwd: Optional[str]) -> str:
    if operand.startswith("~"):
        operand = str(Path.home()) + operand[1:]
    if not operand.startswith("/") and cwd:
        operand = posixpath.join(cwd, operand)
    return posixpath.normpath(operand)


def _operands(words: Sequence[str]) -> list[str]:
    operands, ended = [], False
    for word in words[1:]:
        if not ended and word == "--":
            ended = True
        elif ended or not word.startswith("-"):
            operands.append(word)
    return operands


def _recursive(words: Sequence[str]) -> bool:
    return any(
        word == "--recursive" or re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", word) is not None
        for word in words[1:]
    )


def _noun(program: str, operand: str, recursive: bool) -> str:
    if program in _FOLDER_PROGRAMS:
        return "folder"
    if program in _FILE_ONLY_PROGRAMS or _FILE_NAME.search(operand):
        return "file"
    return "folder" if recursive else "file"


def _verdict_lexicon() -> dict[str, frozenset]:
    ensure_hooks_importable()
    from modules.security.verb_lexicon import CHANGE_VERB_CLASSES

    return CHANGE_VERB_CLASSES


def _verb_class(verb: str) -> str:
    lexicon = _verdict_lexicon()
    for word in (verb, *verb.split("-")):
        for name, verbs in lexicon.items():
            if word in verbs:
                return name
    return ""


def _signed_effect(item: Mapping[str, Any], words: Sequence[str]) -> _Effect:
    verdict = item.get("verdict") or {}
    if not verdict:
        return _Effect(CHANGE, "Runs an unjudged step", "verdict not sealed")
    program, verb, rule = _program(words), str(verdict.get("verb") or ""), str(verdict.get("rule") or "")
    lexical = _verb_class(verb)
    if rule == "sign.destroys" or program in _DELETE_PROGRAMS or lexical == "delete":
        return _Effect(DELETE, "Deletes", "cannot be undone")
    note = "can be undone" if verdict.get("undoable") else "Gaia cannot undo it"
    if lexical == "publish" or (rule == "sign.speaks" and not lexical):
        return _Effect(PUBLISH, "Sends" if verb in _SEND_VERBS else "Publishes", note)
    if program in _MOVE_PROGRAMS:
        return _Effect(CHANGE, _MOVE_PROGRAMS[program], note)
    if rule in ("sign.foreign-code", "sign.lifecycle-body-verb") or lexical == "exec":
        return _Effect(CHANGE, "Runs code", note)
    if rule.startswith("unknown."):
        return _Effect(CHANGE, "Runs a step Gaia could not fully judge", note)
    if program in _CREATE_PROGRAMS or lexical == "create":
        return _Effect(CREATE, "Creates", note)
    if verb == "migrate" or "migrate" in words[1:3]:
        return _Effect(CHANGE, "Migrates", note)
    return _Effect(CHANGE, "Changes", note)


def _place(effect: _Effect, item: Mapping[str, Any], words: Sequence[str]) -> _Effect:
    program, cwd = _program(words), item.get("cwd")
    operands = _operands(words)
    on_paths = effect.rank in (DELETE, CREATE, LOCAL_CREATE)
    if on_paths and program in _DELETE_PROGRAMS | _CREATE_PROGRAMS and operands:
        recursive = _recursive(words)
        effect.operands = [_absolute(operand, cwd) for operand in operands]
        effect.noun = ",".join(_noun(program, operand, recursive) for operand in operands)
        return effect
    if effect.verb == _MOVE_PROGRAMS.get(program) and len(operands) >= 2:
        effect.where = f"{len(operands) - 1} path{'s' if len(operands) > 2 else ''} to " + _elided(
            _home_relative(_absolute(operands[-1], cwd)))
        return effect
    verdict = item.get("verdict") or {}
    target = str(verdict.get("target") or "")
    if program == "git" and "push" in words and target.endswith(" (branch)"):
        branch = target[: -len(" (branch)")]
        after = [word for word in words[words.index("push") + 1:] if not word.startswith("-")]
        remote = after[0] if len(after) == 2 else ""
        effect.where = f"to {remote}/{branch}" if remote else f"to {branch}"
        if branch in _PROTECTED_BRANCHES:
            effect.note = "protected branch"
        return effect
    if program == "gaia" and effect.verb == "Migrates":
        chain = _CHAIN.search(" ".join(words))
        effect.where = "the Gaia database" + (f" {chain.group(1)} → {chain.group(2)}" if chain else "")
        effect.note = "restore from backup only"
        return effect
    if target and target not in ("none", "could not be determined"):
        effect.where = f"on {target}"
    elif program:
        effect.where = f"with {program}"
    return effect


def step_effect(item: Mapping[str, Any]) -> _Effect:
    """The effect of one sealed step: a signed step from its verdict, an unsigned one as local."""
    if "command" not in item:
        path = _elided(_home_relative(str(item.get("path") or "")))
        return _Effect(CHANGE, "Changes the file", "Gaia cannot undo it", where=path)
    words = _words(str(item["command"]))
    if is_signed(item):
        return _place(_signed_effect(item, words), item, words)
    if _program(words) in _CREATE_PROGRAMS and _operands(words):
        return _place(_Effect(LOCAL_CREATE, "Creates", "no risk"), item, words)
    return _Effect(LOCAL, "Runs", "no risk", noun="local step")


def _merge(effects: Sequence[_Effect]) -> list[_Effect]:
    merged: dict[tuple, _Effect] = {}
    for effect in effects:
        key = effect.key()
        if key not in merged:
            merged[key] = _Effect(effect.rank, effect.verb, effect.note, effect.noun,
                                  list(effect.operands), effect.where, effect.commands)
            continue
        kept = merged[key]
        kept.operands += effect.operands
        kept.noun = ",".join(filter(None, (kept.noun, effect.noun))) if effect.operands else kept.noun
        kept.commands += effect.commands
    return sorted(merged.values(), key=lambda effect: effect.rank)


def _counted(nouns: Sequence[str]) -> str:
    counts: dict[str, int] = {}
    for noun in nouns:
        counts[noun] = counts.get(noun, 0) + 1
    return " and ".join(f"{count} {noun}{'' if count == 1 else 's'}" for noun, count in counts.items())


def _folder_of(operands: Sequence[str]) -> str:
    if len(operands) == 1:
        return posixpath.dirname(operands[0]) or "/"
    common = posixpath.commonpath(list(operands))
    return posixpath.dirname(common) if common in operands else common


def _object(effect: _Effect) -> tuple[str, str]:
    if effect.operands:
        return _counted(effect.noun.split(",")), _elided(_home_relative(_folder_of(effect.operands)))
    if effect.noun:
        return _counted([effect.noun] * effect.commands), ""
    return "", effect.where


def _line(effect: _Effect, previous_where: Optional[str]) -> tuple[str, str]:
    counted, where = _object(effect)
    words = [SYMBOLS[effect.rank], effect.verb]
    if counted:
        words.append(counted)
    if where and effect.operands:
        words.append("there" if where == previous_where else f"in {where}")
    elif where:
        words.append(where)
    if not effect.operands and not effect.noun and effect.commands > 1:
        words.append(f"({effect.commands} commands)")
    return " ".join(words) + f"  ({effect.note})", where if effect.operands else ""


def effect_lines(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """``What will happen`` for a whole set: one line per class and object, most severe first."""
    from gaia.redaction import mask_clear_secrets

    lines, previous = [], None
    for effect in _merge([step_effect(item) for item in items]):
        line, previous = _line(effect, previous)
        lines.append(mask_clear_secrets(line))
    return lines


def effect_line(item: Mapping[str, Any]) -> str:
    """The effect of one step on its own, the line the Approve preview puts above its bytes."""
    [line] = effect_lines([item])
    return line
