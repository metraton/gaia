"""Whether an MCP call runs free or needs a signature, read from its tool name with the change lexicon every host shares."""

from __future__ import annotations

import re
from dataclasses import dataclass

from gaia.approvals.mcp_text import split_name

from .verb_lexicon import CHANGE_VERB_CLASSES, MCP_CHANGE_WORDS, MCP_READ_WORDS

_CHANGE_WORDS = MCP_CHANGE_WORDS.union(*CHANGE_VERB_CLASSES.values())
_SEPARATED = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")

# Only verbs no ordinary read starts with: `deployments` or `postgres` rules out gluing the whole lexicon.
_GLUED = re.compile(
    r"(delete|destroy|remove|purge|erase|revoke|uninstall|create|update|modify|overwrite)"
    r"(?!(?:able|ments?|times?|timestamps?|dates?|dat|dby|don)$)[a-z]{3,}"
)

NO_KNOWN_VERB = "unknown"


@dataclass(frozen=True)
class JudgedCall:
    """One MCP tool name as Gaia reads it; ``verb`` is the word that asks for a signature, empty for a free read."""

    server: str
    tool: str
    verb: str

    @property
    def is_free(self) -> bool:
        """Whether the call only reads."""
        return not self.verb


def _words(segment: str) -> list[str]:
    return [word.lower() for word in _CAMEL.findall(segment)]


def _change_in(word: str) -> str:
    glued = _GLUED.fullmatch(word)
    return word if word in _CHANGE_WORDS else glued.group(1) if glued else ""


def judge(name: str) -> JudgedCall:
    """Read *name*: a change word anywhere in the tool asks, a read word in its last segment runs free, neither asks.

    A change word glued to the next one (``deleteissue``) counts only for the verbs of ``_GLUED``.

    Raises ``UnsignableCall`` for a name that is not ``mcp__<server>__<tool>``.
    """
    server, tool = split_name(name)
    words = _words(tool)
    candidates = [*words, *(word.lower() for word in _SEPARATED.findall(tool)),
                  *("-".join(pair) for pair in zip(words, words[1:]))]
    change = next(filter(None, map(_change_in, candidates)), "")
    if change:
        return JudgedCall(server, tool, change)
    reads = not MCP_READ_WORDS.isdisjoint(_words(tool.rsplit("__", 1)[-1]))
    return JudgedCall(server, tool, "" if reads else NO_KNOWN_VERB)


def is_free_read(name: object) -> bool:
    """Whether *name* is an MCP tool that only reads; False for any other name."""
    try:
        return isinstance(name, str) and judge(name).is_free
    except ValueError:
        return False


def sealed_verdict(call: JudgedCall) -> dict:
    """The verdict a signed call is sealed with."""
    return {"verb": call.verb, "rule": "sign.lands", "target": f"{call.tool} on {call.server}", "undoable": False}
