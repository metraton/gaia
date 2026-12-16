"""The one renderer of a signature's surface, in each host's layout.

Gaia composes every line a user reads; the requester only seals short phrases
(title, question, and per item what it does and its impact, plus the rollback)
and a host only shows the result. Claude Code asks one question per signature
(:func:`render_signatures`), in English: a first screen computed from each step's sealed
verdict that does not grow with a step's length, the requester's words labelled, and the
exact bytes in the Approve option's preview and in Details. OpenCode, whose question shows no line
break, asks one one-line question per command (:func:`render_batch`) in
the machine format: bracketed fields under a ``[ GAIA-SECURITY ]`` prefix.
Either way a Details re-ask replaces each question with its Details text. Phrase
limits are checked when a request is sealed (:func:`check_phrases`, called by
``core.seal_request``), so an over-long phrase is returned to its author
instead of reaching a presentation; nothing is truncated.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from gaia.approvals.core import SealError, ensure_hooks_importable, is_signed

TITLE_MAX = 120
QUESTION_MAX = 60
LINE_MAX = 100
#: Host limits of one question call: its header and its question count. An
#: OpenCode question is one command, so a signature is sealed with at most BATCH_MAX.
HEADER_MAX = 12
#: ``Signature N/M``: Claude Code's schema describes 12 header characters but does not enforce it.
SIGNATURE_HEADER_MAX = 13
BATCH_MAX = 4
SIGNATURE_COMMANDS_MAX = 10
OPTION_WORDS_MAX = 10
SHOWN_COMMAND_MAX = 100
OPERAND_SHOWN_MAX = 48
EXACT_BYTES_LINE = "Exact bytes: the Approve preview, and Details."
EFFECT_WORDS = {
    "sign.destroys": "destroys data",
    "sign.lands": "changes shared or protected state",
    "sign.lands-on-protected": "writes an account or credential file",
    "sign.speaks": "sends something in your name",
    "sign.foreign-code": "runs code from outside the project",
    "sign.lifecycle-body-verb": "runs a package script that changes state",
    "sign.privilege": "runs as another user",
    "sign.system-path": "writes a system file",
    "unknown.dynamic-span": "effect could not be fully determined",
    "unknown.target": "lands on a target Gaia could not determine",
}

#: The earlier surface's headers, still recognised on a question a model copied, and OpenCode's options.
HEADER = "Aprobación"
DETAILS_HEADER = "Detalles"
DEFAULT_QUESTION = "¿Apruebo esta solicitud?"
OPTIONS = (
    ("Approve", "Autoriza exactamente este comando"),
    ("Reject", "Rechaza la firma; no se ejecuta nada"),
    ("Details", "Qué hace, impacto, verificación y cómo deshacerlo"),
)
SIGNATURE_OPTIONS = (
    ("Approve", "Authorizes exactly this command"),
    ("Reject", "Rejects the signature; nothing runs"),
    ("Details", "What it does, impact, verification and how to undo it"),
)
#: The core decision each option label stands for (``core.DECISION_OPTIONS``).
OPTION_KEYS = {label: label.lower() for label, _ in OPTIONS}

#: Opens each OpenCode question and Details re-ask, so the user reads it as Gaia's security and not the model's.
_PREFIX = "[ GAIA-SECURITY ]"
#: The prefix however a model spaced it, unspaced included: the user reads any spacing as Gaia's.
_TYPED_PREFIX = re.compile(r"\[\s*GAIA-SECURITY\s*\]")
#: The opening of Claude Code's question, however a model worded the count, the earlier Spanish one included.
_TYPED_REQUEST = re.compile(r"(?i)\b(pide\s+\S+\s+(comandos?|archivos?)|requests\s+\S+\s+(commands?|files?))\b")
_SIGNATURE_HEADER = re.compile(
    r"(?i)(Signature|Details|Approval|Firma|Aprob\.|Aprobaci[oó]n|Detalles?)( [A-Z] ?| )\d+/\d+"
)
_SIGNATURE_LABELS = (("approve", "reject", "details"), ("aprobar", "rechazar", "detalles"))
_RELATIVE_START = re.compile(r"\.{1,2}(/|$)")
_FILE_NAME = re.compile(r"[\w-]\.[A-Za-z][A-Za-z0-9]{0,7}$")
_NO_AGENT = "agente sin identificar"
_NO_DOES = "(sin descripción declarada)"
_NO_IMPACT = "no declarado"
_NO_ROLLBACK = "no declarado; no supongas que se puede deshacer"
_NO_VERIFICATION = "no declarada"
_NO_SHARED_STATE = "no declarado; no supongas que no toca estado compartido"
_ABSENT = {
    "agent": "unidentified agent",
    "does": "(no description declared)",
    "impact": "not declared",
    "verification": "not declared",
    "shared_state": "not declared; do not assume it leaves shared state alone",
    "rollback_hint": "not declared; do not assume it can be undone",
}


class SurfaceLimitError(SealError):
    """Raised when a phrase or a question does not fit the signature surface."""


@dataclass(frozen=True)
class Surface:
    """One signature as a host shows it: its questions, their Details re-asks and their texts.

    ``details_questions[i]`` is the Details re-ask of ``questions[i]``. In
    Claude Code's layout there is one of each; in OpenCode's, one per signed
    command, each carrying the unsigned steps around it.
    """

    approval_id: str
    text: str
    details: str
    questions: tuple
    details_questions: tuple


# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #

def _check_line(name: str, value: Optional[str], limit: int) -> None:
    if value is None:
        return
    if "\n" in value or "\r" in value:
        raise SurfaceLimitError(f"{name} must fit on one line")
    if len(value) > limit:
        raise SurfaceLimitError(
            f"{name} has {len(value)} characters; the limit is {limit}"
        )


def command_cap(opencode: bool) -> int:
    """Signed commands per signature: OpenCode asks each as a question, Claude Code lists them in one."""
    return BATCH_MAX if opencode else SIGNATURE_COMMANDS_MAX


def check_phrases(
    *, title: str, question: Optional[str], items: Sequence[Mapping[str, Any]],
    command_cap: int = BATCH_MAX,
) -> None:
    """Reject a request whose phrases or command count would not fit the surface as written."""
    asked = [item for item in items if is_signed(item)]
    if len(asked) > command_cap:
        raise SurfaceLimitError(
            f"a signature covers at most {command_cap} commands on this host, "
            f"and this request carries {len(asked)}; split it into signatures of "
            f"up to {command_cap} commands and request each one"
        )
    _check_line("title (what)", title, TITLE_MAX)
    _check_line("question", question, QUESTION_MAX)
    for position, item in enumerate(items, start=1):
        _check_line(f"item {position} does", item.get("does"), LINE_MAX)
        _check_line(f"item {position} impact", item.get("impact"), LINE_MAX)


def check_question(question: Mapping[str, Any], *, header_max: int = HEADER_MAX) -> None:
    """Reject a question object whose header or options exceed the host limits."""
    _check_line("header", question.get("header"), header_max)
    for option in question.get("options") or ():
        words = len(str(option.get("description") or "").split())
        if words > OPTION_WORDS_MAX:
            raise SurfaceLimitError(
                f"option {option.get('label')!r} description has {words} words; "
                f"the limit is {OPTION_WORDS_MAX} words"
            )


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #

def _items(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The sealed items in order; a pre-core row is read from its command list."""
    items = payload.get("items")
    if isinstance(items, list) and items:
        return items
    ensure_hooks_importable()
    from adapters.consent_presentation import payload_commands

    return [{"command": command} for command in payload_commands(payload)]


def _one_line(text: str) -> str:
    """``text`` with its line breaks written as escapes, so a question never wraps.

    A sealed command with a line break (a reactive block of a multi-line
    command) is still shown whole: ``\\n`` stands for the break it carries.
    """
    return text.replace("\r", "\\r").replace("\n", "\\n")


def _target(item: Mapping[str, Any]) -> str:
    from gaia.redaction import mask_clear_secrets

    return _one_line(mask_clear_secrets(item.get("command") or item.get("path") or ""))


def _agent(payload: Mapping[str, Any], absent: str = _NO_AGENT) -> str:
    return (payload.get("requested_by") or {}).get("agent_id") or absent


def _home_relative(folder: str) -> str:
    home = str(Path.home())
    if home != "/" and (folder == home or folder.startswith(home + "/")):
        return "~" + folder[len(home):]
    return folder


def _folder(payload: Mapping[str, Any], item: Mapping[str, Any]) -> Optional[str]:
    """The folder a command runs in, only when it is not the requester's shell folder.

    ``requested_from`` is sealed by the request; a payload sealed without it
    (a reactive block, which seals the folder it ran in, or an older row) shows
    no folder.
    """
    origin = payload.get("requested_from")
    cwd = item.get("cwd")
    if "command" not in item or not origin or not cwd or cwd == origin:
        return None
    return cwd


def _uses_relative_path(command: str) -> bool:
    """Whether an argument of ``command`` reads as a path relative to its folder.

    A token counts when it starts at ``.``/``..`` or ends in a file name with a
    letter-led extension (``nota-6.txt``, ``src/app.py``); a bare ``a/b`` does
    not, so a branch such as ``feature/demo-login`` shows no folder.
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    for position, token in enumerate(tokens):
        value = token.split("=", 1)[1] if token.startswith("-") and "=" in token else token
        if position == 0 and not value.startswith("."):
            continue
        if not value or value.startswith(("-", "/", "~", "$")) or "://" in value:
            continue
        if _RELATIVE_START.match(value) or _FILE_NAME.search(value):
            return True
    return False


def _details_folder(payload: Mapping[str, Any], item: Mapping[str, Any]) -> Optional[str]:
    """The sealed folder, shown when it differs from the requester's or the command reads relative paths."""
    folder = _folder(payload, item)
    if folder:
        return folder
    command = item.get("command")
    cwd = item.get("cwd") or payload.get("requested_from")
    if command and cwd and _uses_relative_path(command):
        return cwd
    return None


def shown_folders(payload: Mapping[str, Any]) -> list[str]:
    """Each folder Details names for the request's commands, once each, in order: none when every command reads absolute paths in the requester's folder."""
    folders = (_details_folder(payload, item) for item in _items(payload))
    return list(dict.fromkeys(folder for folder in folders if folder))


def _allowed_exit(item: Mapping[str, Any]) -> list[str]:
    """The ``ALLOWED EXIT`` field of a command that declared non-zero exits it may end with, else none."""
    codes = item.get("expect_exit") or []
    return [f"[ ALLOWED EXIT: {','.join(str(code) for code in codes)} ]"] if codes else []


def _steps_text(payload: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]) -> str:
    """Who asks and each exact step in order, a signed one as ``COMMAND`` and any other as ``UNSIGNED STEP``.

    A signed command that declared exits it may end with non-zero shows them
    after its text, so the user signs what the set tolerates as well as what it runs.
    """
    fields = (
        " ".join([
            f"[ {'COMMAND' if is_signed(step) else 'UNSIGNED STEP'} ] [ {_target(step)} ]",
            *(_allowed_exit(step) if is_signed(step) else []),
        ])
        for step in steps
    )
    return " ".join([f"{_PREFIX} [ AGENT-REQUEST ] [ {_agent(payload)} ]", *fields])


def _question_texts(payload: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> list[str]:
    """One question text per signed item, carrying the unsigned steps of the set in their order.

    The unsigned steps before a signed item open its question and those after
    the last signed item close the last question, so the questions the user
    answers show every step while asking only the signed ones.
    """
    groups: list[list[Mapping[str, Any]]] = []
    pending: list[Mapping[str, Any]] = []
    for item in items:
        pending.append(item)
        if is_signed(item):
            groups.append(pending)
            pending = []
    groups[-1].extend(pending)
    return [_steps_text(payload, group) for group in groups]


def _forced_worktree_removal(command: str) -> Optional[str]:
    """The worktree path a ``git worktree remove --force`` command deletes, else ``None``."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    for position in range(len(tokens) - 1):
        if tokens[position:position + 2] != ["worktree", "remove"]:
            continue
        rest = tokens[position + 2:]
        forced = any(
            token == "--force" or (re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", token) is not None)
            for token in rest
        )
        paths = [token for token in rest if not token.startswith("-")]
        return paths[-1] if forced and paths else None
    return None


def _diff_summary(diff_text: str) -> str:
    """``N file(s), +added -removed`` counted from a unified diff."""
    files = diff_text.count("\ndiff --git ") + diff_text.startswith("diff --git ")
    lines = diff_text.splitlines()
    added = sum(1 for line in lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in lines if line.startswith("-") and not line.startswith("---"))
    return f"{files} file{'' if files == 1 else 's'}, +{added} -{removed}"


def _captured_work(command: Optional[str]) -> Optional[str]:
    """What a forced worktree removal would destroy that ``gaia worktree release`` already captured.

    Names the deposited diff, its size and a summary of it, or states that no
    capture is recorded, so a ``--force`` is never signed over contents the
    signer cannot see.
    """
    worktree_path = _forced_worktree_removal(command or "")
    if worktree_path is None:
        return None
    from gaia import worktree
    from gaia.evidence.fs import read_blob
    from gaia.store import writer

    metadata = worktree.read_worktree_metadata(worktree_path)
    capture = writer.get_contract_worktree_capture(metadata.contract_id) if metadata else None
    if not capture:
        return "none recorded for this worktree; its uncommitted work is not preserved"
    artifact = capture.get("artifact_path", "")
    payload = read_blob(artifact)
    summary = _diff_summary(payload.decode("utf-8", errors="replace")) if payload is not None else "diff unreadable"
    return f"{artifact} ({capture.get('size_bytes')} bytes, {summary})"


def _details_text(payload: Mapping[str, Any], item: Mapping[str, Any]) -> str:
    """One command's Details question.

    The command, what it does, its impact, how the result is verified, whether
    it rewrites shared state, the rollback, its folder when it matters, and
    for a forced worktree removal the diff already captured from it.
    """
    folder = _details_folder(payload, item)
    captured = _captured_work(item.get("command"))
    fields = [
        "[ DETAILS ]",
        f"[ {_agent(payload)} ]",
        f"[ COMMAND: {_target(item)} ]",
        *_allowed_exit(item),
        f"[ DOES: {_one_line(item.get('does') or _NO_DOES)} ]",
        f"[ IMPACT: {_one_line(item.get('impact') or _NO_IMPACT)} ]",
        f"[ VERIFICATION: {_one_line(payload.get('verification') or _NO_VERIFICATION)} ]",
        f"[ SHARED-STATE: {_one_line(payload.get('shared_state') or _NO_SHARED_STATE)} ]",
        f"[ ROLLBACK: {_one_line(payload.get('rollback_hint') or _NO_ROLLBACK)} ]",
        *([f"[ CWD: {_one_line(folder)} ]"] if folder else []),
        *([f"[ CAPTURED: {_one_line(captured)} ]"] if captured else []),
    ]
    return " ".join([_PREFIX, *fields])


def _signed_noun(items: Sequence[Mapping[str, Any]]) -> tuple[int, str]:
    """How many items a request signs and their noun, ``command(s)`` or ``file(s)``, agreeing with that count."""
    signed = [item for item in items if is_signed(item)]
    noun = "command" if any("command" in item for item in signed) else "file"
    return len(signed), f"{noun}{'' if len(signed) == 1 else 's'}"


def _request_opening(
    title: str, payload: Mapping[str, Any], items: Sequence[Mapping[str, Any]], approval_id: str,
) -> str:
    """``<title> · <short id>: <agent> requests <k> command(s)``, the title being the header the desktop app does not show."""
    from gaia.approvals.display import short_id

    count, noun = _signed_noun(items)
    return f"{title} · {short_id(approval_id)}: {_agent(payload, _ABSENT['agent'])} requests {count} {noun}"


def _approve_description(items: Sequence[Mapping[str, Any]]) -> str:
    """The Approve option of Claude Code's question, naming what one signature authorizes."""
    count, noun = _signed_noun(items)
    return f"Authorizes exactly {'this' if count == 1 else f'these {count}'} {noun}"


def _numbered_step(position: int, item: Mapping[str, Any]) -> str:
    codes = item.get("expect_exit") or []
    notes = [] if is_signed(item) else ["unsigned step"]
    if codes and is_signed(item):
        notes.append(f"allowed exit: {','.join(str(code) for code in codes)}")
    return f"{position}. {_target(item)}" + (f" ({'; '.join(notes)})" if notes else "")


def _requester_says(payload: Mapping[str, Any]) -> str:
    return f"Requester says: {_one_line(payload.get('what') or _ABSENT['does'])}"


def _elided(operand: str) -> str:
    if len(operand) <= OPERAND_SHOWN_MAX:
        return operand
    half = (OPERAND_SHOWN_MAX - 1) // 2
    return f"{operand[:half]}…{operand[-half:]}"


def _operand_summary(command: str) -> str:
    """A long command as its head, operand count, common folder and first and last operand; what it omits is in the preview and Details."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    lead = 1
    while lead < len(words) and words[lead].startswith("-"):
        lead += 1
    head = " ".join(words[:lead])
    operands = [word for word in words[lead:] if not word.startswith("-")]
    if not operands:
        return f"{head} … ({len(command)} characters)"
    if len(operands) == 1:
        return f"{head} · 1 operand: {_elided(operands[0])}"
    where = ""
    if all(operand.startswith("/") for operand in operands):
        folder = posixpath.commonpath(operands)
        if folder != "/":
            where = f" in {_home_relative(folder)}"
            operands = [posixpath.relpath(operand, folder) for operand in operands]
    return (
        f"{head} · {len(operands)} operands{where} · "
        f"first: {_elided(operands[0])} · last: {_elided(operands[-1])}"
    )


def _verdict_line(position: int, item: Mapping[str, Any]) -> str:
    if not is_signed(item):
        return f"{position}. unsigned step: runs inside the set, asks no signature"
    if "command" not in item:
        return f"{position}. write: changes the file below"
    codes = item.get("expect_exit") or []
    allowed = f" · allowed exit: {','.join(str(code) for code in codes)}" if codes else ""
    verdict = item.get("verdict")
    if not verdict:
        return f"{position}. verdict not sealed: verb, effect, target and undo unknown{allowed}"
    rule = str(verdict.get("rule") or "")
    effect = EFFECT_WORDS.get(rule, rule or "effect not sealed")
    undoable = "yes" if verdict.get("undoable") else "no"
    return (
        f"{position}. {verdict.get('verb') or 'verb not sealed'}: {effect} · "
        f"undoable: {undoable} · target: {verdict.get('target') or 'not sealed'}{allowed}"
    )


def _shown_step(item: Mapping[str, Any]) -> str:
    shown = _target(item)
    if len(shown) <= SHOWN_COMMAND_MAX or "command" not in item:
        return f"   {shown}"
    from gaia.redaction import mask_clear_secrets

    return f"   {_operand_summary(mask_clear_secrets(item['command']))}"


def _request_text(
    payload: Mapping[str, Any], items: Sequence[Mapping[str, Any]], title: str, approval_id: str,
) -> str:
    """Claude Code's first screen: two lines per step, whatever the step's length."""
    steps = [
        line
        for position, item in enumerate(items, start=1)
        for line in (_verdict_line(position, item), _shown_step(item))
    ]
    return "\n".join([
        _request_opening(title, payload, items, approval_id),
        _requester_says(payload),
        "",
        *steps,
        "",
        EXACT_BYTES_LINE,
    ])


def _request_details_text(
    payload: Mapping[str, Any], items: Sequence[Mapping[str, Any]], title: str, approval_id: str,
) -> str:
    """Claude Code's Details re-ask: each full command with the requester's does and impact, then the set's verification, shared state and rollback."""
    lines = [_request_opening(title, payload, items, approval_id), _requester_says(payload), ""]
    for position, item in enumerate(items, start=1):
        lines.append(_numbered_step(position, item))
        lines.append(f"   Requester says it does: {_one_line(item.get('does') or _ABSENT['does'])}")
        lines.append(f"   Requester says its impact: {_one_line(item.get('impact') or _ABSENT['impact'])}")
        folder = _details_folder(payload, item)
        if folder:
            lines.append(f"   Folder: {_one_line(folder)}")
        captured = _captured_work(item.get("command"))
        if captured:
            lines.append(f"   Captured: {_one_line(captured)}")
    lines += [
        "",
        *(
            f"Requester's {label}: {_one_line(payload.get(key) or _ABSENT[key])}"
            for label, key in (
                ("verification", "verification"),
                ("shared state", "shared_state"),
                ("undo", "rollback_hint"),
            )
        ),
    ]
    return "\n".join(lines)


def _fenced(text: str) -> str:
    """``text`` in a markdown code fence longer than any backtick run inside it, so the preview shows it literally."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


def _code_span(text: str) -> str:
    """``text`` as a markdown code span: literal like a fence, but wrapped where a fence scrolls."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    stripped_edge = text[0] == "`" or text[-1] == "`" or (text[0] == " " and text[-1] == " ")
    pad = " " if stripped_edge else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _fits_a_span(text: str) -> bool:
    """Whether a code span shows ``text`` exactly: markdown turns a span's line break into a space."""
    return bool(text.strip()) and "\n" not in text and "\r" not in text


def exact_preview(items: Sequence[Mapping[str, Any]]) -> str:
    """The Approve option's preview: every step's exact bytes one per line as a code span, numbered when the set has more than one; a multi-line step keeps a fence."""
    commands = [str(item.get("command") or item.get("path") or "") for item in items]
    if len(commands) == 1:
        [command] = commands
        return _code_span(command) if _fits_a_span(command) else _fenced(command)
    return "\n".join(
        f"{position}. {_code_span(command)}" if _fits_a_span(command)
        else f"{position}.\n{_fenced(command)}"
        for position, command in enumerate(commands, start=1)
    )


def _question(
    text: str, header: str, approve: Optional[str] = None,
    *, options: Sequence[tuple[str, str]] = OPTIONS, header_max: int = HEADER_MAX,
    preview: Optional[str] = None,
) -> dict:
    question = {
        "question": text,
        "header": header,
        "options": [
            {
                "label": label,
                "description": approve if label == "Approve" and approve else description,
                **({"preview": preview} if label == "Approve" and preview else {}),
            }
            for label, description in options
        ],
        "multiSelect": False,
    }
    check_question(question, header_max=header_max)
    return question


def batch_header(
    position: int, total: int, *, details: bool = False, signature: Optional[str] = None,
) -> str:
    """The header of an OpenCode question, or of its Details re-ask: ``Firma 1/2``, or ``Firma A 1/2`` inside signature ``A``.

    ``Detalle A1/2`` drops the space ``Firma A 1/2`` keeps: with it the header
    would run to 13 characters, one past the host's :data:`HEADER_MAX`.
    """
    if signature is None:
        return f"{'Detalle' if details else 'Firma'} {position}/{total}"
    if details:
        return f"Detalle {signature}{position}/{total}"
    return f"Firma {signature} {position}/{total}"


def signature_header(position: int, total: int, *, details: bool = False) -> str:
    """The header of Claude Code's question, ``Signature 1/2``, or of its Details re-ask, ``Details 1/2``."""
    return f"{'Details' if details else 'Signature'} {position}/{total}"


def signature_letter(index: int) -> str:
    """The letter naming the 0-based ``index``-th signature of a mixed call: ``A``, ``B``..."""
    return chr(ord("A") + index)


def question_count(payload: Mapping[str, Any]) -> int:
    """How many questions a sealed request asks: one per signed command."""
    return len([item for item in _items(payload) if is_signed(item)])


def render_at(
    payload: Mapping[str, Any], approval_id: str, start: int, total: int,
    *, signature: Optional[str] = None,
) -> Surface:
    """Render one request whose first question sits at 1-based ``start`` among ``total``.

    Without ``signature`` the positions count the whole call; with it they
    count only this request's commands, headed by its letter.
    """
    items = _items(payload)
    asked = [item for item in items if is_signed(item)]
    if not asked:
        raise SurfaceLimitError(f"approval {approval_id} seals nothing to present")
    if len(asked) > BATCH_MAX:
        raise SurfaceLimitError(
            f"approval {approval_id} seals {len(asked)} commands; a signature is "
            f"asked with at most {BATCH_MAX}"
        )
    texts = _question_texts(payload, items)
    details = [_details_text(payload, item) for item in asked]
    return Surface(
        approval_id=approval_id,
        text="\n".join(_steps_text(payload, [item]) for item in items),
        details="\n".join(details),
        questions=tuple(
            _question(text, batch_header(start + offset, total, signature=signature))
            for offset, text in enumerate(texts)
        ),
        details_questions=tuple(
            _question(text, batch_header(start + offset, total, details=True, signature=signature))
            for offset, text in enumerate(details)
        ),
    )


def render(payload: Mapping[str, Any], approval_id: str) -> Surface:
    """Render one sealed request asked alone; a phrase the payload does not declare is stated as absent."""
    return render_at(payload, approval_id, 1, question_count(payload))


def render_signature(
    payload: Mapping[str, Any], approval_id: str, position: int, total: int,
) -> Surface:
    """Render one request as Claude Code asks it: one question, the ``position``-th of ``total`` signatures."""
    items = _items(payload)
    asked = [item for item in items if is_signed(item)]
    if not asked:
        raise SurfaceLimitError(f"approval {approval_id} seals nothing to present")
    if len(asked) > SIGNATURE_COMMANDS_MAX:
        raise SurfaceLimitError(
            f"approval {approval_id} seals {len(asked)} commands; a signature is "
            f"asked with at most {SIGNATURE_COMMANDS_MAX}"
        )
    header = signature_header(position, total)
    details_header = signature_header(position, total, details=True)
    text = _request_text(payload, items, header, approval_id)
    details = _request_details_text(payload, items, details_header, approval_id)
    approve = _approve_description(items)
    english = {
        "options": SIGNATURE_OPTIONS, "header_max": SIGNATURE_HEADER_MAX, "preview": exact_preview(items),
    }
    return Surface(
        approval_id=approval_id,
        text=text,
        details=details,
        questions=(_question(text, header, approve, **english),),
        details_questions=(_question(details, details_header, approve, **english),),
    )


def render_signatures(
    requests: Sequence[tuple[Mapping[str, Any], str]],
) -> list[Surface]:
    """Render the requests one Claude Code question call asks: one question per signature, ``Signature N/M``, at most BATCH_MAX."""
    if not 1 <= len(requests) <= BATCH_MAX:
        raise SurfaceLimitError(
            f"a question call asks 1 to {BATCH_MAX} signatures, one question each, "
            f"not {len(requests)}; ask fewer signatures per call"
        )
    surfaces = [
        render_signature(payload, approval_id, position, len(requests))
        for position, (payload, approval_id) in enumerate(requests, start=1)
    ]
    _require_distinct(surfaces)
    return surfaces


def _require_distinct(surfaces: Sequence[Surface]) -> None:
    """Refuse a call two of whose questions read the same: the host indexes each answer by its text."""
    for kind in ("questions", "details_questions"):
        texts = [q["question"] for s in surfaces for q in getattr(s, kind)]
        if len(set(texts)) != len(texts):
            raise SurfaceLimitError(
                "two questions of one call read the same; ask those signatures in separate calls"
            )


def is_signature_question(question: Mapping[str, Any]) -> bool:
    """Whether a host question object has the shape of a signature: its header or its options."""
    header = str(question.get("header") or "")
    labels = [
        option.get("label") for option in question.get("options") or ()
        if isinstance(option, Mapping)
    ]
    return (
        header in (HEADER, DETAILS_HEADER)
        or _SIGNATURE_HEADER.fullmatch(header) is not None
        or labels == [label for label, _ in OPTIONS]
    )


def looks_like_signature(question: Mapping[str, Any]) -> bool:
    """Whether a question reads as a signature to the user, however it was typed.

    Wider than :func:`is_signature_question`: a model's copy recases or translates
    the counted header or the option triple, or types the ``[ GAIA-SECURITY ]``
    marker. A header that only names approval (``Aprobadores``) does not count.
    """
    labels = tuple(
        str(option.get("label") or "").strip().casefold()
        for option in question.get("options") or ()
        if isinstance(option, Mapping)
    )
    return (
        is_signature_question(question)
        or labels in _SIGNATURE_LABELS
        or _TYPED_PREFIX.match(str(question.get("question") or "")) is not None
    )


def reads_as_request(question: Mapping[str, Any]) -> bool:
    """Whether a Claude Code question reads as a signature: :func:`looks_like_signature`, a ``Signature N/M:`` title or a ``requests … command`` opening."""
    text = str(question.get("question") or "")
    return (
        looks_like_signature(question)
        or _SIGNATURE_HEADER.match(text.lstrip()) is not None
        or _TYPED_REQUEST.search(text) is not None
    )


def render_batch(
    requests: Sequence[tuple[Mapping[str, Any], str]],
) -> list[Surface]:
    """Render the requests asked in one question call: one question per command, at most BATCH_MAX in all.

    A call asking one signature heads each question with its position in the
    call, ``Firma N/M``; a call mixing signatures names each one by a letter
    and counts inside it, ``Firma A 1/2``, ``Firma A 2/2``, ``Firma B 1/1``.
    Question texts must differ: the host indexes each answer by its
    question text.
    """
    counts = [question_count(payload) for payload, _ in requests]
    total = sum(counts)
    if not requests or not 1 <= total <= BATCH_MAX:
        raise SurfaceLimitError(
            f"a question call asks 1 to {BATCH_MAX} questions, one per command, "
            f"and these signatures carry {total}; ask fewer signatures per call"
        )
    if len(requests) == 1:
        (payload, approval_id), = requests
        surfaces = [render_at(payload, approval_id, 1, total)]
    else:
        surfaces = [
            render_at(payload, approval_id, 1, count, signature=signature_letter(index))
            for index, ((payload, approval_id), count) in enumerate(zip(requests, counts))
        ]
    _require_distinct(surfaces)
    return surfaces


def slots(surfaces: Sequence[Surface]) -> list[tuple[str, dict, dict]]:
    """``(approval_id, question, details_question)`` for every question of a call, in order."""
    return [
        (s.approval_id, question, details)
        for s in surfaces
        for question, details in zip(s.questions, s.details_questions)
    ]
