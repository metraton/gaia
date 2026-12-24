"""Host-neutral approval core: seal, present, decide, consume and withdraw a signature.

Every host adapter (Claude Code, OpenCode) and the approvals CLI reach the T3
consent cycle through this module, so the invariants below have one owner:

* one constructor, :func:`seal_request`, seals every request -- reactive Bash,
  plan-first COMMAND_SET and protected file write -- with a what-it-does phrase,
  a single window of :data:`WINDOW_MINUTES` counted from the decision, the
  requesting session and agent, and per item its directory, declared non-zero
  exits, position and fingerprint;
* one key per request (``request_key``) and one per item (:func:`command_key`);
* nothing is shown without its requester's phrases: a title, a question, and
  for a file write what it does and its impact (:func:`check_presentable`, which every
  host runs before showing). The requesting verbs demand them; a reactive block
  seals without them and points its requester to :func:`request_line`, and the
  phrased request that follows replaces it (withdrawn as ``reemplazada``), as
  it does any older request or live grant still holding one of its commands;
* a decision counts only when it is a structured option answering a recorded
  presentation (:func:`record_presentation` then :func:`decide`), and the
  resulting grant is bound to the requesting session and agent;
* an item matches only in its sealed directory, byte for byte, at the expected
  index (:func:`match_command`), and a declared non-zero exit advances the set
  (:func:`close_command`);
* a call closes only from its own terminal event, correlated by tool_use_id
  (:func:`close_call`); a call with no terminal event has no result;
* withdrawal rejects or revokes and never approves (:func:`withdraw`).

The window, the reuse bound and the persisted states stay expressed through the
existing ``approvals`` / ``approval_grants`` / ``approval_events`` tables: no
event type is added to the ``approval_events`` CHECK.
"""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from gaia.redaction import carries_clear_secret, has_clear_secret, mask_clear_secrets, redact_text
from gaia.store.writer import APPROVAL_WINDOW_MINUTES as WINDOW_MINUTES

CLEAR_SECRET_REFUSAL = (
    "the request carries a credential in clear, which the approval record would store and show; "
    "reference it instead of writing its value -- a leading assignment before the program, "
    "GH_TOKEN=$GH_TOKEN or GH_TOKEN=$(gh auth token) -- and request that command"
)

DECISION_OPTIONS = frozenset({"approve", "reject", "details"})
_COMMAND_KINDS = frozenset({"command", "command_set"})
_FILE_KIND = "file_write"
_FILE_OPERATION = "FILE_WRITE command intercepted: write"
_MAX_EXIT_CODE = 255
#: The withdrawal reason of a request or grant its requester's newer request
#: replaced; readers tell it from a user's rejection and from an expiry by it.
REPLACED_REASON = "reemplazada"
#: The flag a requester owes on every request: how to undo it, or that it cannot be undone.
ROLLBACK_FLAG = "--rollback"
#: The flags a COMMAND_SET owes besides the rollback: how its result is checked,
#: and whether it rewrites state other people rely on.
SET_OWED_FLAGS = ("--verification", "--shared-state")


class SealError(ValueError):
    """Raised when a request cannot be sealed as it stands."""


class RequesterError(SealError):
    """Raised when the host event does not name the session or agent a request binds to."""


class NotPresentableError(SealError):
    """Raised when a request lacks a phrase its requester owes; ``missing`` names each flag."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        message = "a signature is shown only with its requester's phrases; missing: " + ", ".join(missing)
        if ROLLBACK_FLAG in missing:
            message += (
                f". {ROLLBACK_FLAG} is required: one sentence, in the user's language, saying how "
                "to undo the change, or saying plainly that it cannot be undone "
                "(e.g. 'No se puede deshacer: la versión publicada queda publicada.')"
            )
        super().__init__(message)


class WithdrawError(ValueError):
    """Raised when a withdrawal asks for anything other than reject or revoke."""


@dataclass(frozen=True)
class DecisionResult:
    """Outcome of one structured answer: ``activated``, ``rejected`` or ``no_decision``."""

    status: str
    approval_id: Optional[str] = None
    reason: str = ""


def ensure_hooks_importable() -> None:
    """Put Gaia's ``hooks/`` on ``sys.path`` so ``modules.security`` imports."""
    hooks_dir = str(Path(__file__).resolve().parents[2] / "hooks")
    if hooks_dir not in sys.path:
        sys.path.insert(0, hooks_dir)


def command_key(position: int, fingerprint: str) -> str:
    """Return the per-item key: its position inside the request and its byte fingerprint."""
    return f"{position}:{fingerprint}"


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SealError(f"{name} is required to seal a request")
    return value.strip()


def _optional_text(value: object) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def resolve_requester(session_id: object, agent_id: object) -> dict:
    """Name the requester of a request, or of a grant lookup, from the host event alone.

    The one resolver sealing and grant lookup share. Nothing is borrowed from
    the environment and nothing is defaulted: a main-session call arrives with
    the explicit primary identity its adapter names as ``agent_id``.
    """
    session = _optional_text(session_id)
    if session is None:
        raise RequesterError(
            "the host event carries no session, so the request cannot be bound to its requester"
        )
    agent = _optional_text(agent_id)
    if agent is None:
        raise RequesterError(
            "the host event carries no agent, so the request cannot be bound to its requester"
        )
    return {"session_id": session, "agent_id": agent}


def is_signed(item: Mapping[str, Any]) -> bool:
    """Whether a sealed item asks a signature; an unsigned step is only shown in its position."""
    return item.get("signed", True) is not False


def _expected_exits(raw: object, position: int) -> list[int]:
    codes = list(raw or [])
    for code in codes:
        if isinstance(code, bool) or not isinstance(code, int) or not 1 <= code <= _MAX_EXIT_CODE:
            raise SealError(
                f"item {position}: expected exit codes must be non-zero integers 1-{_MAX_EXIT_CODE}"
            )
    return sorted(set(codes))


def _seal_items(kind: str, items: Iterable[Mapping[str, Any]]) -> list[dict]:
    from gaia.approvals.command_set import command_fingerprint

    sealed: list[dict] = []
    for position, raw in enumerate(items):
        if kind == _FILE_KIND:
            target = _required_text(raw.get("path"), f"item {position} path")
            cwd = os.path.dirname(target)
            expect_exit: list[int] = []
            item = {"path": target}
        else:
            target = raw.get("command")
            if not isinstance(target, str) or not target or target != target.strip():
                raise SealError(f"item {position}: command must be a non-empty exact string")
            if has_clear_secret(target):
                raise SealError(f"item {position}: {CLEAR_SECRET_REFUSAL}")
            cwd = raw.get("cwd")
            expect_exit = _expected_exits(raw.get("expect_exit"), position)
            item = {"command": target, "rationale": raw.get("rationale") or ""}
            if raw.get("signed") is False:
                item["signed"] = False
            if raw.get("files"):
                item["files"] = list(raw["files"])
            if raw.get("verdict"):
                item["verdict"] = dict(raw["verdict"])
        for phrase in ("does", "impact"):
            if _optional_text(raw.get(phrase)):
                item[phrase] = raw[phrase].strip()
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise SealError(f"item {position}: cwd must be an absolute directory")
        fingerprint = command_fingerprint(target)
        item.update(
            cwd=cwd,
            expect_exit=expect_exit,
            position=position,
            fingerprint=fingerprint,
            key=command_key(position, fingerprint),
        )
        sealed.append(item)
    if not sealed:
        raise SealError("a request needs at least one item")
    return sealed


def seal_request(
    kind: str,
    items: Iterable[Mapping[str, Any]],
    *,
    what: str,
    session_id: str,
    agent_id: str,
    question: Optional[str] = None,
    rollback: Optional[str] = None,
    verification: Optional[str] = None,
    impact: Optional[str] = None,
    rationale: Optional[str] = None,
    shared_state: Optional[str] = None,
    on_failure: Optional[str] = None,
    operation: Optional[str] = None,
    risk_level: str = "medium",
    requested_from: Optional[str] = None,
    turn: Optional[str] = None,
    command_cap: Optional[int] = None,
) -> dict:
    """Build the sealed payload for any request kind: ``command``, ``command_set`` or ``file_write``.

    ``what`` is the signature's title and ``question`` its question; each item
    may carry ``does`` and ``impact``; ``on_failure`` says what a failure midway
    leaves behind. They and ``command_cap`` are checked against the
    signature surface limits here, when the request is made
    (``surface.SurfaceLimitError``). ``requested_from`` is the requester's shell
    folder: the surface names an item's folder only when it differs. ``turn``
    is sealed as ``requested_turn``: :func:`require_own_turn` reads it.

    ``operation`` is required for ``command`` (the reactive Bash block): it is
    the ``<CATEGORY> command intercepted: <verb>`` line activation reads to
    rebuild the semantic signature.
    """
    from gaia.approvals.command_set import request_fingerprint
    from gaia.approvals.surface import BATCH_MAX, check_phrases

    if kind not in _COMMAND_KINDS and kind != _FILE_KIND:
        raise SealError(f"unknown request kind {kind!r}")
    what_text = _required_text(what, "what")
    question_text = _optional_text(question)
    requester = resolve_requester(session_id, agent_id)
    sealed = _seal_items(kind, items)
    check_phrases(
        title=what_text, question=question_text, items=sealed, command_cap=command_cap or BATCH_MAX,
    )
    targets = [item.get("command") or item["path"] for item in sealed]
    request_key = request_fingerprint(targets)

    payload: dict[str, Any] = {
        "what": what_text,
        "question": question_text,
        "window_minutes": WINDOW_MINUTES,
        "window_starts": "decision",
        "requested_by": requester,
        "items": sealed,
        "request_key": request_key,
        "commands": targets,
        "exact_content": "\n".join(targets) if kind == "command_set" else targets[0],
        "rollback_hint": _optional_text(rollback),
        "verification": _optional_text(verification),
        "shared_state": _optional_text(shared_state),
        "impact": _optional_text(impact),
        "rationale": _optional_text(rationale) or what_text,
        "risk_level": risk_level,
    }
    if _optional_text(on_failure):
        payload["on_failure"] = on_failure.strip()
    if requested_from is not None:
        if not os.path.isabs(requested_from):
            raise SealError("requested_from must be an absolute directory")
        payload["requested_from"] = requested_from
    if _optional_text(turn):
        payload["requested_turn"] = turn.strip()
    if kind == "command_set":
        # Unsigned steps stay in ``items``, shown in their position; the grant
        # is built from ``command_set`` alone, so only signed steps are reserved.
        signed = [item for item in sealed if is_signed(item)]
        payload.update(
            request_type="COMMAND_SET",
            operation="Execute an ordered T3 command set",
            command_set=signed,
            request_fingerprint=request_fingerprint([item["command"] for item in signed]),
            scope="COMMAND_SET",
            risk_level="high",
        )
    elif kind == "command":
        payload.update(
            operation=_required_text(operation, "operation"),
            scope=targets[0].split()[0],
        )
        if len(sealed) > 1:
            payload["command_set"] = sealed
    else:
        ensure_hooks_importable()
        from modules.security.approval_scopes import SCOPE_FILE_PATH, build_file_path_signature

        signature = build_file_path_signature(targets[0])
        if signature is None:
            raise SealError("file_write: could not build the file-path signature")
        payload.update(
            operation="FILE_WRITE command intercepted: write",
            scope=SCOPE_FILE_PATH,
            scope_signature=signature.to_dict(),
        )
    if carries_clear_secret(payload):
        raise SealError(CLEAR_SECRET_REFUSAL)
    return payload


# --------------------------------------------------------------------------- #
# Phrases
# --------------------------------------------------------------------------- #

def _payload_items(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The sealed items; a row sealed before items existed is read from its command list."""
    items = payload.get("items")
    if isinstance(items, list) and items:
        return items
    targets = payload.get("commands") or [payload.get("exact_content")]
    return [{"command": target} for target in targets if target]


def _targets(payload: Mapping[str, Any]) -> list[str]:
    return [item.get("command") or item.get("path") for item in _payload_items(payload)]


def _missing(
    what: object, question: object, items: Iterable[Mapping[str, Any]], *, item_phrases: bool,
) -> list[str]:
    missing = [
        flag for flag, value in (("--what (title)", what), ("--question", question))
        if _optional_text(value) is None
    ]
    for position, item in enumerate(items if item_phrases else (), start=1):
        missing.extend(
            f"--{phrase} for item {position}"
            for phrase in ("does", "impact")
            if _optional_text(item.get(phrase)) is None
        )
    return missing


def missing_phrases(payload: Mapping[str, Any]) -> list[str]:
    """Name, by the flag that supplies it, each phrase ``payload`` lacks; empty when presentable."""
    return _missing(
        payload.get("what"), payload.get("question"), _payload_items(payload),
        item_phrases=payload.get("operation") == _FILE_OPERATION,
    )


def check_presentable(payload: Mapping[str, Any]) -> None:
    """The one check every host runs before showing a request: raise when a phrase is missing."""
    missing = missing_phrases(payload)
    if missing:
        raise NotPresentableError(missing)


def request_line(payload: Mapping[str, Any], agent_id: str = "") -> str:
    """The request that replaces phraseless ``payload`` with a phrased one; each ``<...>`` is the requester's.

    A given *agent_id* is spelled as ``--agent-id``, for a requester whose
    shell has no ``GAIA_DISPATCH_AGENT`` to seal the request under. The line
    names the turn ``payload`` was sealed under as ``--caller``, the only
    caller whose request its retry can spend.
    """
    from gaia.agent_identity import CALLER_FLAG

    items = _payload_items(payload)
    if payload.get("operation") == _FILE_OPERATION:
        words = ["gaia approvals request-file-write", "--path", shlex.quote(_targets(payload)[0])]
    else:
        words = ["gaia approvals request-set"]
        for target in _targets(payload):
            words += ["--command", shlex.quote(target)]
        cwds = [item.get("cwd") for item in items]
        if all(cwds):
            for cwd in cwds[:1] if len(set(cwds)) == 1 else cwds:
                words += ["--cwd", shlex.quote(cwd)]
    words += [
        "--what", shlex.quote("<what the set does, in the user's language, 120 max>"),
        "--question", shlex.quote("<short question, 60 max>"),
    ]
    if payload.get("operation") == _FILE_OPERATION:
        words += [
            "--does", shlex.quote("<what the edit does, 100 max>"),
            "--impact", shlex.quote("<its impact, 100 max>"),
        ]
    else:
        words += ["--rationale", shlex.quote("<why the set is needed>")]
    words += [ROLLBACK_FLAG, shlex.quote("<how to undo it, or that it cannot be undone>")]
    if payload.get("operation") != _FILE_OPERATION:
        words += [
            "--verification", shlex.quote("<how the result will be checked>"),
            "--shared-state", shlex.quote("<what it touches that others rely on, or that it touches nothing shared>"),
            "--if-fails", shlex.quote("<what a failure midway leaves behind>"),
        ]
    if agent_id:
        words += ["--agent-id", shlex.quote(agent_id)]
    words += [CALLER_FLAG, shlex.quote(event_turn(payload.get("requested_turn")))]
    return " ".join(words)


def _require_phrases(
    what: object, question: object, items: list[Mapping[str, Any]], rollback: object,
    owed: Optional[Mapping[str, object]] = None, *, item_phrases: bool = False,
) -> None:
    """Refuse a new request lacking a phrase, its rollback sentence included.

    ``owed`` maps each further flag the request kind owes to its value. The
    rollback and these are owed only when a request is made, not when one is
    shown, so a signature sealed before they were owed stays presentable.
    """
    missing = _missing(what, question, items, item_phrases=item_phrases)
    if _optional_text(rollback) is None:
        missing.append(ROLLBACK_FLAG)
    missing.extend(flag for flag, value in (owed or {}).items() if _optional_text(value) is None)
    if missing:
        raise NotPresentableError(missing)


def replaced_by(approval_id: str) -> list[str]:
    """The requests and grants that sealing ``approval_id`` retired as replaced, in the order retired."""
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        rows = con.execute(
            "SELECT approval_id FROM approval_events WHERE event_type = 'REVOKED' "
            "AND json_extract(metadata_json, '$.replaced_by') = ? ORDER BY id",
            (approval_id,),
        ).fetchall()
    finally:
        con.close()
    return [row[0] for row in rows]


def _own_pendings(requester: Mapping[str, str]) -> list[tuple[dict, dict]]:
    """The pending rows, oldest first, whose sealed requester is ``requester``, with their payloads."""
    from gaia.approvals.store import list_pending

    own = []
    for row in list_pending(all_sessions=True):
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("requested_by") == dict(requester):
            own.append((row, payload))
    return own


def _signed_items(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The command items ``payload`` asks a signature for."""
    return [item for item in _payload_items(payload) if item.get("command") and is_signed(item)]


def _signed_commands(payload: Mapping[str, Any]) -> list[tuple[Optional[str], str]]:
    """The ``(cwd, command)`` pairs ``payload`` asks a signature for."""
    return [(item.get("cwd"), item["command"]) for item in _signed_items(payload)]


def _replaceable(payload: Mapping[str, Any]) -> list[str]:
    """The pending requests of ``payload``'s requester and turn that it retires, oldest first.

    A phraseless one of the same kind whose every target ``payload`` carries,
    and any one asking a signature for a command ``payload`` signs in the same
    directory, or for an MCP call it signs in any.
    """
    from gaia.store.writer import holds_any

    is_file = payload.get("operation") == _FILE_OPERATION
    targets = set(_targets(payload))
    signed = _signed_commands(payload)
    own_turn = [
        (row, old) for row, old in _own_pendings(payload["requested_by"])
        if old.get("requested_turn") == payload.get("requested_turn")
    ]
    return [
        row["id"]
        for row, old in own_turn
        if holds_any(_signed_items(old), signed) or (
            (old.get("operation") == _FILE_OPERATION) == is_file
            and set(_targets(old)) <= targets
            and missing_phrases(old)
        )
    ]


def _persist_replacing(payload: dict) -> str:
    """Insert a phrased request and, in the same transaction, retire what it replaces.

    The requester's pending requests :func:`_replaceable` names are withdrawn,
    and its live grants still holding a command the request signs are revoked
    (``writer.revoke_grants_holding``), so no command keeps two authorities.
    Each carries the reason :data:`REPLACED_REASON`: neither a rejection nor an
    expiry. A request decided or withdrawn since it was listed is left as it
    is, and a repeated request, which reuses its own pending, retires nothing.
    """
    from gaia.approvals import store
    from gaia.store.writer import _retry_on_locked, revoke_grants_holding

    session_id = payload["requested_by"]["session_id"]
    agent_id = payload["requested_by"]["agent_id"]
    replaced = _replaceable(payload)
    signed = _signed_commands(payload)

    def work() -> str:
        con = store._open_db()
        try:
            con.execute("BEGIN IMMEDIATE")
            try:
                approval_id = store.insert_requested(
                    payload, agent_id=agent_id, session_id=session_id, con=con,
                )
                reason = json.dumps(
                    {"reason": REPLACED_REASON, "replaced_by": approval_id,
                     "source": "gaia.approvals.core"},
                    sort_keys=True,
                )
                for old in replaced:
                    if old == approval_id:
                        continue
                    try:
                        store.revoke(old, session_id, agent_id=agent_id, metadata_json=reason, con=con)
                    except ValueError:
                        continue
                for old in revoke_grants_holding(
                    signed, session_id=session_id, agent_id=agent_id,
                    turn=payload.get("requested_turn"), con=con,
                ):
                    if store.get_by_id(old, con=con) is not None:
                        store.record_event(
                            old, "REVOKED", agent_id=agent_id, session_id=session_id,
                            metadata_json=reason, con=con,
                        )
                con.commit()
                return approval_id
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()

    return _retry_on_locked(work)


# --------------------------------------------------------------------------- #
# Request
# --------------------------------------------------------------------------- #

def request_command_set(
    items: list[Mapping[str, Any]],
    *,
    what: str,
    session_id: str,
    agent_id: str,
    question: Optional[str] = None,
    rollback: Optional[str] = None,
    verification: Optional[str] = None,
    shared_state: Optional[str] = None,
    rationale: Optional[str] = None,
    on_failure: Optional[str] = None,
    requested_from: Optional[str] = None,
    turn: Optional[str] = None,
    command_cap: Optional[int] = None,
    check: Optional[Callable[[Mapping[str, Any]], None]] = None,
) -> str:
    """Validate a plan-first set, seal it and persist the pending request; return its approval_id.

    A step that does not classify T3 is sealed as an unsigned step: shown in
    its position, never asked, never reserved. The title, question, rollback,
    ``verification`` and ``shared_state`` are required
    (:class:`NotPresentableError` names each one missing); ``rationale``,
    ``on_failure`` and each item's does and impact are optional. The requester's phraseless reactive
    requests the set covers are replaced, and so is any older request or live
    grant of its own still holding a command the set signs, unconsumed, in the
    same directory. Each signed step is sealed with the classifier verdict and
    the content of the files its command runs or reads. ``requested_from`` is the
    requester's shell folder; ``check`` raises on a payload the host cannot show whole.
    """
    from gaia.approvals.command_set import CommandSetValidationError, validate_request_set

    commands = [item.get("command") for item in items]
    try:
        cwds = [item.get("cwd") for item in items]
        validated = validate_request_set(commands, cwds=cwds if all(cwds) else None, turn=turn)
    except CommandSetValidationError as exc:
        raise SealError(str(exc)) from exc
    sealed_items = [
        {**item, "signed": checked["signed"], "files": checked.get("files"), "verdict": checked.get("verdict")}
        for item, checked in zip(items, validated)
    ]
    _require_phrases(
        what, question, sealed_items, rollback,
        owed=dict(zip(SET_OWED_FLAGS, (verification, shared_state))),
    )
    payload = seal_request(
        "command_set", sealed_items, what=what, session_id=session_id, agent_id=agent_id,
        question=question, rollback=rollback, verification=verification, rationale=rationale,
        shared_state=shared_state, on_failure=on_failure, requested_from=requested_from, turn=turn,
        command_cap=command_cap,
    )
    if check:
        check(payload)
    return _persist_replacing(payload)


def _pending_file_request(path: str, requester: Mapping[str, str]) -> Optional[tuple[str, dict]]:
    """Return the requester's own pending write request for ``path`` inside the reuse bound, with its payload."""
    from gaia.approvals.store import PENDING_REUSE_WINDOW_MINUTES

    for row, payload in _own_pendings(requester):
        if (
            payload.get("operation") == _FILE_OPERATION
            and payload.get("exact_content") == path
            and float(row.get("age_seconds") or 0.0) <= PENDING_REUSE_WINDOW_MINUTES * 60
        ):
            return row["id"], payload
    return None


def file_write_title(path: str) -> str:
    """The default title of a protected write: the file's name, never its full path.

    The full path is already listed under the surface's files, and a deep path
    (a worktree, a test's temporary directory) would not fit the title limit.
    """
    return f"Modificar el archivo protegido {os.path.basename(path)}."


def request_file_write(
    path: str,
    *,
    session_id: str,
    agent_id: str,
    what: Optional[str],
    question: Optional[str],
    does: Optional[str],
    impact: Optional[str],
    rollback: Optional[str] = None,
    verification: Optional[str] = None,
    turn: Optional[str] = None,
) -> str:
    """Seal and persist a phrased protected-path write request; return its approval_id.

    Every phrase is required. The requester's open phrased request for the
    path is reused; a phraseless reactive one is replaced.
    """
    item = {"path": path, "does": does, "impact": impact}
    _require_phrases(what, question, [item], rollback, item_phrases=True)
    payload = seal_request(
        _FILE_KIND, [item], what=what, session_id=session_id, agent_id=agent_id,
        question=question, rollback=rollback, verification=verification, impact=impact, turn=turn,
    )
    existing = _pending_file_request(path, payload["requested_by"])
    if existing and not missing_phrases(existing[1]):
        return existing[0]
    return _persist_replacing(payload)


def _reactive_file_request(
    path: str, *, session_id: str, agent_id: str, turn: Optional[str],
) -> tuple[str, dict]:
    """Name the requester's open write request for ``path``, else seal one without phrases."""
    from gaia.approvals import store

    existing = _pending_file_request(path, resolve_requester(session_id, agent_id))
    if existing:
        return existing
    payload = seal_request(
        _FILE_KIND, [{"path": path}], what=file_write_title(path),
        session_id=session_id, agent_id=agent_id, turn=turn,
    )
    return store.insert_requested(payload, agent_id=agent_id, session_id=session_id), payload


def protected_write_verdict(
    file_path: str, *, session_id: str, agent_id: str, turn: Optional[str] = None,
) -> dict:
    """Decide a Write/Edit on ``file_path``: ``allow`` or ``block`` with the approval to decide.

    Gaia's hook tree and the user's account paths are protected. A protected
    path is allowed only by a live file grant bound to this same
    session and agent; otherwise the requester's pending request is named
    (minted on first sight). A block on a request without phrases carries the
    ``request_line`` that replaces it; a phrased one carries ``None``. Raises
    when the request cannot be persisted; the caller then denies the write.
    """
    ensure_hooks_importable()
    from modules.security.protected_paths import is_protected_hook_path, resolved_write_target
    from modules.security.sensitive_paths import is_account_path
    from gaia.store.writer import check_db_file_path_grant

    consent_path = resolved_write_target(file_path)
    if not is_protected_hook_path(file_path) and not is_account_path(file_path):
        return {"decision": "allow", "path": consent_path, "protected": False}
    grant = check_db_file_path_grant(consent_path)
    if grant is not None and _grant_bound_to(grant, session_id, agent_id):
        return {"decision": "allow", "path": consent_path, "protected": True,
                "approval_id": grant.get("approval_id")}
    approval_id, payload = _reactive_file_request(
        consent_path, session_id=session_id, agent_id=agent_id, turn=turn,
    )
    return {"decision": "block", "path": consent_path, "protected": True,
            "approval_id": approval_id, "window_minutes": WINDOW_MINUTES,
            "request_line": request_line(payload) if missing_phrases(payload) else None}


def _grant_bound_to(grant: Mapping[str, Any], session_id: str, agent_id: str) -> bool:
    """A grant carrying a requester binds to it; a pre-binding grant keeps its old reach."""
    bound_agent = grant.get("agent_id")
    if not bound_agent:
        return True
    return bound_agent == agent_id and grant.get("session_id") == session_id


# --------------------------------------------------------------------------- #
# Present and decide
# --------------------------------------------------------------------------- #

def record_presentation(
    approval_id: str,
    *,
    native_ref: str,
    session_id: str,
    agent_id: str,
    position: int = 0,
) -> None:
    """Record that ``approval_id`` was shown at ``position`` of the host question ``native_ref``."""
    from gaia.approvals import store

    row = store.get_by_id(approval_id)
    if row is None or row.get("status") != "pending":
        raise ValueError(f"cannot present {approval_id!r}: not a pending approval")
    store.record_event(
        approval_id, "SHOWN", agent_id=agent_id, session_id=session_id,
        metadata_json=json.dumps(
            {"native_ref": _required_text(native_ref, "native_ref"), "position": position},
            sort_keys=True,
        ),
    )


def _row_payload(row: Mapping[str, Any]) -> dict:
    try:
        payload = json.loads(row.get("payload_json") or "")
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def question_batch(
    approval_ids: list[str], *, one_per_session: bool = False, per_command: bool = False,
) -> list:
    """Render the pending requests one host question call asks, in order: at most 4 questions in all.

    Claude Code's layout asks one question per signature; ``per_command`` asks
    OpenCode's, one per command. Each must be pending and presentable
    (:func:`check_presentable`); the renderer rejects a batch whose question
    texts repeat. ``one_per_session``
    refuses two signatures requested by the same session, the refusal the
    OpenCode plugin applies in ``presentForOrchestrator``: there a session
    holds one bound retry at a time, so the second approval would not activate.
    """
    from gaia.approvals import store, surface

    if len(set(approval_ids)) != len(approval_ids):
        raise SealError("a signature appears more than once in one question call")
    requests = []
    requester_of: dict[str, str] = {}
    for approval_id in approval_ids:
        row = store.get_by_id(approval_id)
        if row is None or row.get("status") != "pending":
            raise SealError(f"{approval_id} is not a pending approval")
        session_id = row.get("session_id") or ""
        if one_per_session and session_id and session_id in requester_of:
            raise SealError(
                f"{requester_of[session_id]} and {approval_id} were requested by the same "
                f"specialist session {session_id}, which holds one approved retry at a time: "
                f"ask them in separate calls, {approval_id} after that session has run "
                f"{requester_of[session_id]}"
            )
        requester_of[session_id] = approval_id
        payload = _row_payload(row)
        check_presentable(payload)
        requests.append((payload, approval_id))
    return surface.render_batch(requests) if per_command else surface.render_signatures(requests)


def pending_in_session(session_id: str) -> list[str]:
    """The ids of every pending signature ``session_id`` requested with all its phrases, oldest first."""
    from gaia.approvals.store import list_pending

    return [
        row["id"]
        for row in list_pending(session_id=_required_text(session_id, "session_id"))
        if not missing_phrases(_row_payload(row))
    ]


#: ``metadata_json.kind`` of the NOOP event recording that ``gaia approvals
#: question`` handed a signature out at a slot. NOOP because a hand-out
#: changes no status and the ``approval_events`` CHECK stays closed.
HANDOUT_KIND = "question_handed_out"


def hand_out_question(approval_ids: list[str], *, session_id: str, agent_id: str) -> list:
    """Render the question for ``approval_ids`` and record each one as handed out at its slot."""
    import uuid

    from gaia.approvals import store

    surfaces = question_batch(approval_ids)
    handout = uuid.uuid4().hex
    for position, approval_id in enumerate(approval_ids):
        store.record_event(
            approval_id, "NOOP", agent_id=agent_id, session_id=session_id,
            metadata_json=json.dumps(
                {"kind": HANDOUT_KIND, "handout": handout,
                 "position": position, "total": len(approval_ids)},
                sort_keys=True,
            ),
        )
    return surfaces


def _handouts() -> list[list[str]]:
    """Every recorded hand-out whose signatures are all still pending, newest first, in slot order."""
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        rows = con.execute(
            "SELECT e.metadata_json, e.approval_id FROM approval_events e "
            "JOIN approvals a ON a.id = e.approval_id "
            "WHERE e.event_type = 'NOOP' AND a.status = 'pending' "
            "AND json_extract(e.metadata_json, '$.kind') = ? ORDER BY e.id DESC",
            (HANDOUT_KIND,),
        ).fetchall()
    finally:
        con.close()
    slots: dict[str, dict[int, str]] = {}
    totals: dict[str, int] = {}
    for metadata_json, approval_id in rows:
        metadata = json.loads(metadata_json)
        slots.setdefault(metadata["handout"], {})[metadata["position"]] = approval_id
        totals[metadata["handout"]] = metadata["total"]
    return [
        [by_slot[position] for position in sorted(by_slot)]
        for handout, by_slot in slots.items()
        if len(by_slot) == totals[handout]
    ]


def _asks(pairs: list[tuple[dict, dict]], asked: list[dict]) -> bool:
    """Whether each asked object is, byte for byte, its slot's question or its Details re-ask."""
    return len(pairs) == len(asked) and all(
        question in pair for pair, question in zip(pairs, asked)
    )


def match_question_batch(questions: list[Mapping[str, Any]]) -> list:
    """Return the signatures whose Claude Code questions are exactly ``questions``, in order.

    Each signature is one question. The newest hand-out of ``gaia approvals
    question`` (:func:`hand_out_question`) whose signatures render exactly
    these objects, as questions or as Details re-asks, decides which signature
    each slot asks. Without such a hand-out each slot is matched to the
    pending request that renders there; a question no pending request renders,
    or one two render alike, raises :class:`SealError` naming the position.
    """
    from gaia.approvals import store, surface

    total = len(questions)
    if not 1 <= total <= surface.BATCH_MAX:
        raise SealError(f"a question call asks 1 to {surface.BATCH_MAX} questions, not {total}")
    asked_all = [
        {"multiSelect": False, **asked} if isinstance(asked, Mapping) else {}
        for asked in questions
    ]
    for handed in _handouts():
        try:
            surfaces = question_batch(handed)
        except SealError:
            continue
        if _asks([(q, d) for _, q, d in surface.slots(surfaces)], asked_all):
            return surfaces
    pending = [(row["id"], _row_payload(row)) for row in store.list_pending(all_sessions=True)]
    approval_ids: list[str] = []
    for position, asked in enumerate(asked_all):
        matches = []
        for approval_id, payload in pending:
            if approval_id in approval_ids:
                continue
            try:
                rendered = surface.render_signature(payload, approval_id, position + 1, total)
            except (SealError, TypeError, ValueError, AttributeError):
                continue
            if _asks([(rendered.questions[0], rendered.details_questions[0])], [asked]):
                matches.append(approval_id)
        if not matches:
            raise SealError(f"question {position + 1} is not the one Gaia rendered for a pending approval")
        if len(matches) > 1:
            raise SealError(
                f"question {position + 1} is rendered alike by {', '.join(matches)}; "
                "withdraw the stale one before asking"
            )
        approval_ids.append(matches[0])
    return question_batch(approval_ids)


def presented(native_ref: str) -> list[tuple[int, str]]:
    """The ``(position, approval_id)`` pairs recorded as shown in host question ``native_ref``."""
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        rows = con.execute(
            "SELECT json_extract(metadata_json, '$.position'), approval_id "
            "FROM approval_events WHERE event_type = 'SHOWN' "
            "AND json_extract(metadata_json, '$.native_ref') = ? ORDER BY id",
            (native_ref,),
        ).fetchall()
    finally:
        con.close()
    return sorted(dict(rows).items())


def _presented_approval(native_ref: str, position: int) -> Optional[str]:
    from gaia.approvals.store import _open_db

    con = _open_db()
    try:
        row = con.execute(
            "SELECT approval_id FROM approval_events WHERE event_type = 'SHOWN' "
            "AND json_extract(metadata_json, '$.native_ref') = ? "
            "AND json_extract(metadata_json, '$.position') = ? "
            "ORDER BY id DESC LIMIT 1",
            (native_ref, position),
        ).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def decide(
    *,
    native_ref: str,
    session_id: str,
    option_key: Optional[str] = None,
    free_text: Optional[str] = None,
    position: int = 0,
) -> DecisionResult:
    """Apply one structured answer to the request presented at ``native_ref``/``position``.

    Free text and ``details`` never decide. ``approve`` activates the grant
    bound to the requesting session and agent, never to whoever answered.
    """
    from gaia.approvals import store

    if option_key not in DECISION_OPTIONS:
        reason = "free text never decides" if free_text is not None else "no option was selected"
        return DecisionResult("no_decision", reason=reason)
    approval_id = _presented_approval(native_ref, position)
    if approval_id is None:
        return DecisionResult("no_decision", reason="no recorded presentation for this answer")
    if option_key == "details":
        return DecisionResult("no_decision", approval_id, "details does not decide")
    if option_key == "reject":
        try:
            store.reject(approval_id, session_id)
        except ValueError as exc:
            return DecisionResult("no_decision", approval_id, str(exc))
        return DecisionResult("rejected", approval_id)

    row = store.get_by_id(approval_id) or {}
    binding = {
        "session_id": row.get("session_id"),
        "agent_id": row.get("agent_id"),
        "call_id": native_ref,
    }
    result = store.activate_approval_atomically(
        approval_id,
        approver_session=session_id,
        agent_id=row.get("agent_id"),
        binding=binding,
        ttl_minutes=WINDOW_MINUTES,
    )
    if not result.success:
        return DecisionResult("no_decision", approval_id, result.reason)
    return DecisionResult("activated", approval_id)


def signature_decision(option_keys: list[Optional[str]]) -> Optional[str]:
    """The one decision a signature takes from the answers to its questions.

    A Reject on any question rejects the whole signature; it is approved only
    when every question got Approve; otherwise a Details asks again, and
    anything else decides nothing.
    """
    if "reject" in option_keys:
        return "reject"
    if option_keys and all(key == "approve" for key in option_keys):
        return "approve"
    if "details" in option_keys:
        return "details"
    return None


def decide_signatures(
    *, native_ref: str, session_id: str, option_keys: Mapping[int, Optional[str]],
) -> list[tuple[str, Optional[str], DecisionResult]]:
    """Decide every signature shown under ``native_ref`` from the option chosen at each of its positions.

    Returns ``(approval_id, decision, result)`` per signature, in the order shown.
    """
    positions: dict[str, list[int]] = {}
    for position, approval_id in presented(native_ref):
        positions.setdefault(approval_id, []).append(position)
    decided = []
    for approval_id, shown_at in positions.items():
        decision = signature_decision([option_keys.get(position) for position in shown_at])
        result = decide(
            native_ref=native_ref, session_id=session_id,
            option_key=decision, position=shown_at[0],
        )
        decided.append((approval_id, decision, result))
    return decided


# --------------------------------------------------------------------------- #
# Consume and close
# --------------------------------------------------------------------------- #

def match_command(
    command: str,
    *,
    cwd: Optional[str],
    session_id: str,
    agent_id: Optional[str],
    tool_use_id: str,
    turn: object,
    lane: str = "shell",
) -> Optional[dict]:
    """Reserve ``command`` if it is exactly the next sealed item for this directory, requester and :func:`event_turn`.

    The reservation carries ``command``, the sealed bytes its EXECUTED or
    FAILED event records whatever form the call took (:func:`sealed_elsewhere`).
    ``lane`` is ``mcp`` for an MCP call; neither lane reserves the other's item.
    """
    from gaia.approvals.mcp_text import is_call_text
    from gaia.store.writer import reserve_plan_command

    if is_call_text(command) != (lane == "mcp"):
        return None

    reserved = reserve_plan_command(
        command, session_id=session_id, tool_use_id=tool_use_id, cwd=cwd, agent_id=agent_id,
        turn=event_turn(turn),
    )
    return None if reserved is None else {**reserved, "command": command}


def sealed_invocation(cwd: str, command: str) -> str:
    """The only compound accepted: the one that runs an item sealed in another directory."""
    return f"cd {shlex.quote(cwd)} && {command}"


def _sealed_items_of(requester: Mapping[str, str]) -> Iterable[Mapping[str, Any]]:
    """Every command item the requester's pending requests and live set grants carry."""
    from gaia.approvals.store import _open_db

    for _, payload in _own_pendings(requester):
        yield from _payload_items(payload)
    con = _open_db()
    try:
        rows = con.execute(
            "SELECT command_set_json FROM approval_grants WHERE scope = 'COMMAND_SET' "
            "AND source = 'plan-first' AND status = 'PENDING' AND session_id = ? AND agent_id = ?",
            (requester["session_id"], requester["agent_id"]),
        ).fetchall()
    finally:
        con.close()
    for (items_json,) in rows:
        yield from json.loads(items_json or "[]")


def sealed_elsewhere(
    invocation: str, *, session_id: object, agent_id: object,
) -> Optional[tuple[str, str]]:
    """Return ``(cwd, command)`` when ``invocation`` is the cd form of an item this requester sealed.

    It qualifies only byte for byte as :func:`sealed_invocation` writes it, and
    only for an item one of the requester's pending requests or live set
    grants carries with that directory and that command; any other compound is
    left to the ordinary refusal.
    """
    head, joined, command = invocation.partition(" && ")
    if not joined or not head.startswith("cd "):
        return None
    try:
        target = shlex.split(head[len("cd "):])
        requester = resolve_requester(session_id, agent_id)
    except (ValueError, RequesterError):
        return None
    if len(target) != 1 or not os.path.isabs(target[0]):
        return None
    cwd = target[0]
    if sealed_invocation(cwd, command) != invocation:
        return None
    try:
        items = list(_sealed_items_of(requester))
    except sqlite3.Error:
        return None
    for item in items:
        if item.get("command") == command and item.get("cwd") == cwd:
            return cwd, command
    return None


def close_command(
    approval_id: str, *, session_id: str, tool_use_id: str, exit_code: Optional[int], succeeded: Optional[bool] = None,
) -> str:
    """Settle the reserved item from its exit code: ``executed``, ``failed`` or ``unmatched``.

    Exit 0, or a non-zero exit the item declared when it was sealed, advances
    the set; any other exit freezes it at that index. A call with no exit
    status, an MCP call, settles from ``succeeded``, the host's own report.
    """
    from gaia.approvals.store import _open_db
    from gaia.store.writer import settle_plan_command

    con = _open_db()
    try:
        row = con.execute(
            "SELECT command_set_json, reservation_index, reservation_session_id, "
            "reservation_tool_use_id FROM approval_grants WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
    finally:
        con.close()
    if row is None or (row[2], row[3]) != (session_id, tool_use_id) or row[1] is None:
        return "unmatched"
    item = json.loads(row[0])[int(row[1])]
    advances = exit_code == 0 or exit_code in (item.get("expect_exit") or []) if succeeded is None else succeeded
    failure = f"exit code {exit_code}" if succeeded is None else "the host reported an error"
    settled = settle_plan_command(
        approval_id, session_id=session_id, tool_use_id=tool_use_id,
        success=advances, failure_reason=None if advances else failure,
    )
    if not settled:
        return "unmatched"
    return "executed" if advances else "failed"


def close_call(
    approval_id: str,
    *,
    command: str,
    session_id: str,
    tool_use_id: str,
    exit_code: Optional[int],
    reserved: bool,
    terminal_event: str,
    error: str = "",
    succeeded: Optional[bool] = None,
) -> str:
    """Close one authorized call from its own terminal event; return ``executed``, ``failed`` or ``unmatched``.

    Only the host event that reports this ``tool_use_id``'s outcome may call
    this; a turn or session ending is never one. A ``reserved`` set item settles
    through :func:`close_command`; a single-command grant was already spent at
    its match, so its outcome is exit 0 or not. The first non-zero exit of a
    command whose failure proves no effect (``retry.failure_proves_no_effect``) returns
    it to PENDING for one retry of the same bytes; a second failure leaves it spent.
    ``command`` is the sealed bytes the call matched, which the EXECUTED or
    FAILED event records.
    """
    from gaia.approvals import store

    if reserved:
        outcome = close_command(
            approval_id, session_id=session_id, tool_use_id=tool_use_id, exit_code=exit_code, succeeded=succeeded,
        )
        if outcome == "unmatched":
            return outcome
    else:
        outcome = "executed" if exit_code == 0 else "failed"
        from gaia.approvals.retry import failure_proves_no_effect

        if outcome == "failed" and failure_proves_no_effect(command):
            from gaia.store.writer import retry_db_semantic_grant

            retry_db_semantic_grant(approval_id)
    payload = {
        "command": redact_text(command),
        "exit_code": exit_code,
        "outcome": "success" if outcome == "executed" else "failure",
    }
    if error:
        payload["error"] = redact_text(error)
    store.record_event(
        approval_id, "EXECUTED" if outcome == "executed" else "FAILED",
        session_id=session_id or None,
        payload_json=json.dumps(payload, sort_keys=True, separators=(",", ":")),
        metadata_json=json.dumps(
            {"source": terminal_event, "tool_use_id": tool_use_id}, sort_keys=True,
        ),
    )
    return outcome


#: ``reason_code`` of the NOOP event recording a signed call its host refused before it ran.
HOST_DENIED_REASON = "host_denied_before_execution"


def release_call(
    approval_id: str,
    *,
    command: str,
    session_id: str,
    tool_use_id: str,
    reserved: bool,
    host: str,
    detail: str = "",
) -> bool:
    """Undo the consumption of an authorized call its host refused before it ran; return whether it was undone.

    Only the call's own terminal event, reporting that the host never ran it,
    may call this. A ``reserved`` set item gives back its index without
    advancing or freezing the set; a single-command grant returns to PENDING
    while its window lasts. Either way the retry is the same signed bytes under
    the same signature, and the refusal is recorded as a NOOP on the chain.
    """
    from gaia.approvals import store
    from gaia.approvals.command_set import command_fingerprint
    from gaia.store.writer import release_plan_command, restore_db_semantic_grant

    if reserved:
        released = release_plan_command(approval_id, session_id=session_id, tool_use_id=tool_use_id)
    else:
        released = restore_db_semantic_grant(approval_id)
    store.record_execution_denial(
        approval_id, HOST_DENIED_REASON, host=host, session_id=session_id or None,
        call_id=tool_use_id or None, command_fingerprint=command_fingerprint(command),
        detail=mask_clear_secrets(detail) or None,
    )
    return released


REOPENED_KIND = "reopened_for_retry"


def reopen_for_retry(
    command: str, *, cwd: str, session_id: str, agent_id: str, turn: str,
) -> Optional[str]:
    """Reopen the grant ``turn`` sealed whose failed or never-run next item is exactly ``command``; return its id."""
    from gaia.approvals import store
    from gaia.approvals.command_set import command_fingerprint
    from gaia.approvals.retry import retry_deadline, retry_reason
    from gaia.approvals.mcp_text import is_call_text
    from gaia.store.writer import _now_iso, reopen_plan_grant, requester_plan_grants

    if is_call_text(command) or not (turn and session_id and agent_id):
        return None
    fingerprint = command_fingerprint(command)
    now_iso = _now_iso()
    for grant in requester_plan_grants(session_id, agent_id):
        items = json.loads(grant.get("command_set_json") or "[]")
        index = int(grant.get("next_index") or 0)
        if index >= len(items):
            continue
        item = items[index]
        sealed_here = item.get("cwd") == cwd and item.get("command") == command
        sealed_elsewhere = command == sealed_invocation(item.get("cwd") or "", item.get("command") or "")
        if not (sealed_here or sealed_elsewhere) or item.get("fingerprint") != command_fingerprint(item.get("command") or ""):
            continue
        if sealed_here and item.get("fingerprint") != fingerprint:
            continue
        if _row_payload(store.get_by_id(grant["approval_id"]) or {}).get("requested_turn") != turn:
            continue
        reason = retry_reason(grant, item, now_iso=now_iso)
        if reason is None:
            continue
        if not reopen_plan_grant(
            grant["approval_id"], status=grant["status"], next_index=index,
            expires_at=retry_deadline(grant),
        ):
            continue
        store.record_event(
            grant["approval_id"], "NOOP", agent_id=agent_id, session_id=session_id,
            metadata_json=json.dumps(
                {"kind": REOPENED_KIND, "reason": reason, "index": index}, sort_keys=True,
            ),
        )
        return grant["approval_id"]
    return None


def event_turn(harness_agent_id: object) -> str:
    """The turn a host event speaks for: its ``agent_id``, or the main-session value when it carries none."""
    from gaia.agent_identity import MAIN_SESSION_CALLER

    return _optional_text(harness_agent_id) or MAIN_SESSION_CALLER


def grant_lookup_filter(*, cwd: str, session_id: object, agent_id: object, turn: object) -> dict:
    """Return the ``requester`` filter a single-command grant lookup applies.

    Resolved like the seal, so a retry names the directory, requester and turn
    its request was sealed with. An unresolved requester carries ``None``
    values, which match no grant.
    """
    try:
        requester = resolve_requester(session_id, agent_id)
    except RequesterError:
        requester = {"session_id": None, "agent_id": None}
    return {**requester, "cwd": cwd, "turn": event_turn(turn)}


# --------------------------------------------------------------------------- #
# Withdraw
# --------------------------------------------------------------------------- #

#: The withdrawal reason of a pending that outlived the pending TTL unanswered.
EXPIRED_REASON = "expired_ttl"
_WITHDRAW_ACTIONS = {"reject": "rejected", "revoke": "revoked", "expire": "expired"}


def withdraw(
    approval_id: str,
    *,
    action: str,
    session_id: Optional[str],
    agent_id: Optional[str] = None,
    reason: Optional[str] = None,
    source: Optional[str] = None,
) -> str:
    """Reject, revoke or expire ``approval_id``; return the resulting state. Never approves.

    A pending is withdrawn with an event naming ``session_id`` and ``agent_id``
    and carrying ``reason`` (always :data:`EXPIRED_REASON` for ``expire``). Any
    other row only has its live grant closed, which reads as revoked.
    """
    from gaia.approvals import store
    from gaia.store import writer

    if action not in _WITHDRAW_ACTIONS:
        raise WithdrawError(f"withdraw accepts reject, revoke or expire, not {action!r}")
    row = store.get_by_id(approval_id)
    require_own_turn(approval_id, row)
    if row is not None and row.get("status") == "pending":
        if action == "expire":
            reason = EXPIRED_REASON
        reason = mask_clear_secrets(reason)
        metadata = {key: value for key, value in (("reason", reason), ("source", source)) if value}
        transition = {"reject": store.reject, "revoke": store.revoke, "expire": store.expire}[action]
        transition(
            approval_id, session_id, agent_id=agent_id,
            metadata_json=json.dumps(metadata, sort_keys=True) if metadata else None,
        )
        return _WITHDRAW_ACTIONS[action]
    if action == "expire":
        raise WithdrawError(f"{approval_id} is not a pending request, so it cannot expire")
    result = writer.revoke_approval_grant(approval_id)
    if result.get("status") != "applied":
        raise WithdrawError(f"{approval_id} has no pending request or live grant to withdraw")
    return "revoked"


class ForeignRequestError(WithdrawError):
    """Raised when a dispatched turn withdraws a request it did not make; ``owner`` says whose it is."""

    def __init__(self, approval_id: str, owner: str, *, shell_has_turn: bool):
        self.owner = owner
        detail = "" if shell_has_turn else "; this call names no --caller turn, so it owns none"
        super().__init__(
            f"{approval_id} was not made by this turn but by {owner}{detail}. A dispatched "
            "specialist withdraws only its own turn's requests; this one stays for the user or the orchestrator"
        )


def require_own_turn(approval_id: str, row: Optional[Mapping[str, Any]] = None) -> None:
    """Refuse a withdrawal of anything not sealed under the verified ``--caller`` turn (else GAIA_DISPATCH_TURN); the main session and the user's terminal keep the full scope."""
    from gaia.agent_identity import (
        MAIN_SESSION_CALLER, bound_caller, dispatch_agent_from_env, dispatch_turn_from_env,
        host_session_from_env,
    )
    from gaia.approvals import store

    caller = bound_caller()
    if caller == MAIN_SESSION_CALLER or not (caller or dispatch_agent_from_env()):
        return
    row = row if row is not None else store.get_by_id(approval_id)
    payload = _row_payload(row) if row is not None else {}
    sealed_turn = payload.get("requested_turn")
    turn = caller or dispatch_turn_from_env()
    if turn and sealed_turn == turn:
        return
    requester = payload.get("requested_by") if isinstance(payload.get("requested_by"), dict) else {}
    if not sealed_turn:
        owner = "an unknown turn"
    elif requester.get("session_id") == host_session_from_env():
        owner = "another turn in this session"
    else:
        owner = "another session"
    raise ForeignRequestError(approval_id, owner, shell_has_turn=bool(turn))
