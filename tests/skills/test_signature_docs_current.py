"""The skills and hooks READMEs describe signing, identity and temporaries as the release code does.

Plan 104 removed the identity export, the per-turn TMPDIR, the SendMessage
append and the standing script grant, and added the caller argument and the
computed first screen of the signature question. A sentence describing the
old behaviour teaches an agent a route the code now refuses.
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (str(REPO_ROOT / "hooks"), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from gaia.agent_identity import CALLER_FLAG  # noqa: E402
from modules.security.cli_caller_guard import unnamed_write  # noqa: E402

SKILLS = "skills/{}/SKILL.md"

#: A sentence of a removed behaviour, and the change that removed it.
REMOVED = [
    (SKILLS.format("security-tiers"), "A run of a script file is signed once", "script grant, task 10"),
    (SKILLS.format("security-tiers"), "script_grant.py", "script grant, task 10"),
    (SKILLS.format("command-execution"), "script_grant.py", "script grant, task 10"),
    (SKILLS.format("command-execution"), "survives the redirect", "script grant, task 10"),
    (SKILLS.format("security-tiers"), "build_powershell_identity_command", "identity export, task 8"),
    (SKILLS.format("security-tiers"), "the turn the hook, or OpenCode's plugin, exports", "identity export, task 8"),
    (SKILLS.format("security-tiers"), "the CLI cannot tell a subagent once", "caller argument, task 3"),
    (SKILLS.format("command-execution"), "agent's shell already carries `TMPDIR` under", "session TMPDIR, task 2"),
    (SKILLS.format("agent-protocol"), "ends the orchestrator's resume message", "SendMessage runs as written, task 4"),
    ("skills/agent-protocol/reference.md", "appends the block to that message", "SendMessage runs as written, task 4"),
    (SKILLS.format("execution"), "ends the orchestrator's resume message", "SendMessage runs as written, task 4"),
    (SKILLS.format("execution"), "any agent of that name in the session can consume it", "turn-bound grant, task 6"),
    (SKILLS.format("subagent-request-approval"), "every agent of that name", "turn-bound grant, task 6"),
    (SKILLS.format("orchestrator-present-approval"), "a second agent of the same name", "turn-bound grant, task 6"),
    (SKILLS.format("subagent-request-approval"), "What it does:", "first screen, task 11"),
    (SKILLS.format("subagent-request-approval"), "requests 2 commands in", "first screen, task 11"),
    (SKILLS.format("orchestrator-present-approval"), "`What it does:`", "first screen, task 11"),
    (SKILLS.format("gaia-check"), "`What it does: <title>`", "first screen, task 11"),
    ("hooks/README.md", "its commands numbered one per line", "first screen, task 11"),
    (SKILLS.format("subagent-request-approval"), "Requester says", "effect lines, task 11 rework"),
    (SKILLS.format("subagent-request-approval"), "Write them in English", "requester language, task 11 rework"),
    (SKILLS.format("orchestrator-present-approval"), "Requester says", "effect lines, task 11 rework"),
    (SKILLS.format("gaia-check"), "Requester says", "effect lines, task 11 rework"),
    ("hooks/README.md", "the requester's words labelled as theirs", "effect lines, task 11 rework"),
    ("hooks/README.md", "the hook can allow, modify, or block", "no command rewrite, D359"),
    ("hooks/README.md", "unless the SendMessage hook already did", "SendMessage runs as written, task 4"),
    ("CHANGELOG.md", "appends the block, naming the live contract", "SendMessage runs as written, task 4"),
]

#: A statement the current behaviour needs, where agents learn it.
STATED = [
    (SKILLS.format("security-tiers"), "allows, denies or abstains"),
    (SKILLS.format("security-tiers"), "bash_validator.py::_correctable_form_denial"),
    (SKILLS.format("security-tiers"), "cli_caller_guard.py::check"),
    (SKILLS.format("security-tiers"), "cli_caller_guard.py::runs_unread_script"),
    (SKILLS.format("security-tiers"), "is not stopped"),
    (SKILLS.format("security-tiers"), "once, for the turn that requested it"),
    (SKILLS.format("command-execution"), "once, for the turn that requested it"),
    (SKILLS.format("command-execution"), "session_tmpdir.py::export_session_tmpdir"),
    (SKILLS.format("command-execution"), "shell.env"),
    (SKILLS.format("agent-protocol"), "ClaudeCodeAdapter._with_late_claim"),
    (SKILLS.format("subagent-request-approval"), "Detail:"),
    (SKILLS.format("subagent-request-approval"), "What will happen:"),
    (SKILLS.format("subagent-request-approval"), "in the language the user writes to you in"),
    (SKILLS.format("subagent-request-approval"), "Write set-level explanations, not one sentence per command"),
    (SKILLS.format("orchestrator-present-approval"), "Detail:"),
    (SKILLS.format("orchestrator-present-approval"), "What will happen:"),
    (SKILLS.format("gaia-check"), "What will happen:"),
    ("hooks/README.md", "cli_caller"),
    ("ARCHITECTURE.md", "PermissionDenied"),
    ("skills/gaia-patterns/reference.md", "PermissionDenied"),
]

#: The docs that teach signing and the caller; every doc is read by the caller and no-claim tests.
TEACHING = [
    SKILLS.format(name) for name in (
        "security-tiers", "command-execution", "subagent-request-approval", "orchestrator-present-approval",
        "pending-approvals", "execution", "agent-protocol", "gaia-check", "reminders", "gmail-triage",
    )
] + ["skills/session-reflection/examples.md", "hooks/README.md", "hooks/modules/README.md"]
ALL_DOCS = sorted(
    {str(path.relative_to(REPO_ROOT)) for path in (REPO_ROOT / "skills").rglob("*.md")}
    | {"hooks/README.md", "hooks/modules/README.md", "ARCHITECTURE.md"}
)

_FENCE = re.compile(r"^```[^\n]*\n(.*?)^```", re.S | re.M)
_CLAIMS_EVERY_CALL = re.compile(r"(?:finds|catches|sees|reads) every gaia (?:call|write)", re.I)


def _prose(relative: str) -> str:
    return " ".join((REPO_ROOT / relative).read_text(encoding="utf-8").split())


@pytest.mark.parametrize("relative, sentence, removed_by", REMOVED)
def test_no_doc_describes_a_removed_behaviour(relative, sentence, removed_by):
    assert sentence not in _prose(relative), f"{relative} still says {sentence!r} ({removed_by})"


@pytest.mark.parametrize("relative, statement", STATED)
def test_the_current_behaviour_is_stated_where_it_is_taught(relative, statement):
    assert statement in _prose(relative), f"{relative} does not state {statement!r}"


def _gaia_lines(text: str):
    """Each gaia command a doc prints to be run: a fenced line with its continuations; a verb named in prose is no command."""
    for block in _FENCE.findall(text):
        for command in block.replace("\\\n", " ").splitlines():
            if command.strip().startswith("gaia "):
                yield command.strip()


def _unnamed_writes(relative: str) -> list[str]:
    found = []
    for line in _gaia_lines((REPO_ROOT / relative).read_text(encoding="utf-8")):
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        if CALLER_FLAG not in words and unnamed_write(words[1:]):
            found.append(line[:120])
    return found


@pytest.mark.parametrize("relative", ALL_DOCS)
def test_every_gaia_write_a_doc_prints_names_its_caller(relative):
    assert not _unnamed_writes(relative), f"{relative} prints gaia writes with no {CALLER_FLAG}"


_ANCHOR = re.compile(r"((?:[\w.-]+/)*[\w-]+\.py)::([A-Za-z_]\w*)")
_SOURCES = [
    path for path in REPO_ROOT.rglob("*.py")
    if not {".venv", "node_modules", ".git"} & set(path.relative_to(REPO_ROOT).parts)
]


def _defined(suffix: str, symbol: str) -> bool:
    pattern = re.compile(
        rf"^\s*(?:async\s+)?(?:def|class)\s+{symbol}\b|^(?:\w+\s*,\s*)*{symbol}\s*(?:,\s*\w+\s*)*[:=]", re.M,
    )
    return any(
        pattern.search(path.read_text(encoding="utf-8", errors="replace"))
        for path in _SOURCES if path.as_posix().endswith("/" + suffix)
    )


@pytest.mark.parametrize("relative", TEACHING + ["ARCHITECTURE.md", "skills/gaia-patterns/reference.md"])
def test_every_code_anchor_names_a_symbol_that_exists(relative):
    text = (REPO_ROOT / relative).read_text(encoding="utf-8")
    missing = sorted({f"{suffix}::{symbol}" for suffix, symbol in _ANCHOR.findall(text) if not _defined(suffix, symbol)})
    assert not missing, f"{relative} cites symbols the code does not define: {missing}"


@pytest.mark.parametrize("relative", ALL_DOCS)
def test_no_doc_claims_the_hook_finds_every_gaia_call(relative):
    assert not _CLAIMS_EVERY_CALL.search(_prose(relative))
