"""
Born-at-dispatch binding + referential integrity, with free-turn birth and
degrade-not-drop.

At dispatch time (the PreToolUse:Agent / SubagentStart path) the hook BIRTHS the
nascent ``agent_contract_handoffs`` row via
``gaia.store.writer.insert_dispatched_handoff``, stamping the four binding
coordinates (plan_task_id, plan_id, parent_handoff_id, kind) from the dispatch
metadata. The writer primitive performs the INSERT but is
deliberately semantics-free -- it does NOT know which ``kind`` of dispatch
requires which coordinate. That knowledge lives HERE, as REFERENTIAL INTEGRITY
validation of the nascent row (validation of the row's coordinates, NOT semantic
gating by ``kind``):

  * ``kind == 'task_execution'`` REQUIRES a ``plan_task_id`` that RESOLVES to a
    DISPATCHABLE ``tasks.id`` row (the row exists AND its status is 'pending').
    A dispatch whose plan_task_id is missing, unknown, or already-terminal
    ('done' / 'skipped') is REJECTED -- the row is not born. So is one whose
    plan is not ``active`` (a draft is not approved, a closed plan is over), or
    is paused (``plans.pause_reason`` set): both withhold dispatch, and the
    degraded birth below leaves the turn unbound to the task.
  * ``turn_role == 'verifier'`` REQUIRES a ``parent_handoff_id`` that RESOLVES to
    an existing ``agent_contract_handoffs.id`` row (a verifier turn binds to the
    producer turn it verifies). A verifier dispatch with a missing / unknown
    parent is REJECTED.
  * ``kind`` is a PURE LABEL: NO value of ``kind`` is ever rejected
    for its value. ``kind`` names what the turn is (task_execution / verifier /
    investigation / memory / ...); only the binding's referential integrity is
    validated, never the label itself.

Any ``plan_task_id`` / ``parent_handoff_id`` that IS present (even for a kind
that does not require it) is checked for mere EXISTENCE before birth, so a
dangling coordinate surfaces as a clean ``DispatchBindingError`` here rather than
as a raw SQLite foreign-key ``IntegrityError`` from the writer's INSERT. The
extra dispatchability constraint (status='pending') is scoped to task_execution,
per the rules above.

``validate_dispatch_binding`` / ``birth_dispatched_row`` raise on a failed
binding and birth nothing, which
``tests/hooks/test_dispatch_referential_integrity.py`` locks down. The
free-turn and degrade paths are layered on top of them rather than folded in:

  * A dispatch that extracts with NO binding token at all (see
    ``extract_dispatch_binding``) is labeled a FREE kind (``investigation`` /
    ``memory``) instead of being forced into ``task_execution``. Since a free
    kind does not require ``plan_task_id``, the row births normally through the
    existing happy path -- no new machinery needed for this half.
  * BIRTH IS TOTAL: a dispatch whose binding fails referential integrity still
    calls ``validate_dispatch_binding`` first and still gets the same
    ``DispatchBindingError``, but the CALLER
    (``hooks/adapters/tool_policy.py``, ``ToolPolicy._maybe_birth_dispatched_row``)
    DEGRADES every one of them via :func:`birth_degraded_row` below instead of
    letting the row go unborn. The unresolvable coordinate is stamped NULL (the
    FK forbids sealing a coordinate that does not resolve), the rejection
    reason and the token that failed are recorded INSIDE the birth envelope
    (consultable via ``gaia contract list --json``), and the anomaly event
    (``DISPATCH_BINDING_REJECTED_EVENT``) still fires -- degrading the row does
    not silence it.

WHY TOTAL, AND NOT A CURATED SET OF DEGRADABLE REASONS. An unborn row is not a
weaker binding, it is NO CONTRACT AT ALL -- no identity, no kernel, and above
all no ``harness_agent_id``, which is stamped only at the SubagentStart claim
(``gaia.store.writer.stamp_harness_agent_id``) and which no CLI verb can write
afterwards. A turn that starts without a row therefore cannot recover one, and
a turn cut before it finalizes leaves nothing behind. E.g.
``extract_dispatch_binding`` labels any agent whose NAME contains "verifier" a
verifier turn, which REQUIRES a resolvable ``parent_handoff_id=<N>`` token in
the dispatch prompt; dropping every dispatch that omitted it would leave an
entire agent type with no contract. Refusing to seal an unresolved coordinate
is the property worth defending, and NULL already defends it.
"""

from __future__ import annotations

import logging
import pathlib as _pl
import sys as _sys
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

# A dispatchable plan task is one still awaiting execution. 'done' / 'skipped'
# are terminal -- re-dispatching onto them would bind a fresh turn to a task the
# plan has already closed out. Mirrors tasks.status CHECK in schema.sql.
_DISPATCHABLE_TASK_STATUSES = frozenset({"pending"})

# The dispatch label that makes a resolvable plan_task_id MANDATORY. Every other
# label leaves plan_task_id optional -- kind is a pure tag, this is the ONE place
# a label drives a binding requirement, and it does so by referential integrity
# (the task must resolve), never by rejecting the label value.
_TASK_EXECUTION_KIND = "task_execution"

# The turn role that makes a resolvable parent_handoff_id MANDATORY.
_VERIFIER_ROLE = "verifier"

# ``project=none``: the dispatch is about no project, so the birth stamps none
# and skips the cwd fallback.
NO_PROJECT = "none"

# Free-turn kind labels. Neither requires plan_task_id --
# they exist so a dispatch with NO binding token at all still births a row,
# instead of being forced through the task_execution branch it never intended
# to satisfy.
_INVESTIGATION_KIND = "investigation"
_MEMORY_KIND = "memory"

# Every DispatchBindingError reason degrades; see the module docstring for why
# the set is total rather than curated. Kept as a named constant because it is
# the enumeration a reader needs to know the birth path can produce -- and
# because a future reason that must genuinely DROP would have to justify
# itself by being removed from here, which is the right place to argue it.
DEGRADABLE_BINDING_REASONS = frozenset({
    "task_execution_requires_plan_task_id",
    "plan_task_id_unresolved",
    "plan_task_id_not_dispatchable",
    "plan_task_id_plan_not_active",
    "plan_task_id_plan_paused",
    "verifier_requires_parent_handoff_id",
    "parent_handoff_id_unresolved",
})


class DispatchBindingError(ValueError):
    """A nascent-row binding failed referential integrity -- birth is rejected.

    Carries a machine-readable ``reason`` code alongside the human message so a
    caller (and the gate tests) can assert on the cause without string-matching:

      * 'task_execution_requires_plan_task_id'
      * 'plan_task_id_unresolved'
      * 'plan_task_id_not_dispatchable'
      * 'plan_task_id_plan_not_active'
      * 'plan_task_id_plan_paused'
      * 'verifier_requires_parent_handoff_id'
      * 'parent_handoff_id_unresolved'
    """

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def _import_writer():
    """Import ``gaia.store.writer`` from either an installed package or the repo.

    Mirrors the resolution ``handoff_persister`` uses so the hook layer stays
    agnostic to whether ``gaia`` is pip-installed or a sibling in the repo tree.
    """
    try:
        from gaia.store import writer as _writer  # noqa: WPS433 (local import)
    except ImportError:
        _repo_root = _pl.Path(__file__).resolve().parent.parent.parent.parent
        if str(_repo_root) not in _sys.path:
            _sys.path.insert(0, str(_repo_root))
        from gaia.store import writer as _writer  # noqa: WPS433
    return _writer


def _import_drafts():
    """Import ``gaia.contract.drafts`` (installed package or repo sibling).

    Same resolution dance as :func:`_import_writer`, for the same reason.
    """
    try:
        from gaia.contract import drafts as _drafts  # noqa: WPS433
    except ImportError:
        _repo_root = _pl.Path(__file__).resolve().parent.parent.parent.parent
        if str(_repo_root) not in _sys.path:
            _sys.path.insert(0, str(_repo_root))
        from gaia.contract import drafts as _drafts  # noqa: WPS433
    return _drafts


def _precreate_draft(contract_id: str, agent_id: str) -> None:
    """Best-effort creation of the on-disk draft the row was born under.

    The dispatched turn does not run ``gaia contract init``: its draft must
    already exist when its first ``gaia contract set/add/fill`` lands. An
    already-existing draft is never overwritten (a re-dispatch must not blank
    accumulated evidence), and any failure is swallowed -- the DB row is the
    authoritative birth; a missing draft file degrades to the CLI's own
    adoption path (``_maybe_adopt_draft``), not to a failed dispatch.
    """
    try:
        drafts = _import_drafts()
        if not drafts.draft_exists(contract_id):
            drafts.save_draft(contract_id, drafts.initial_envelope(agent_id))
    except Exception:
        logger.debug("draft pre-creation failed (non-fatal)", exc_info=True)


def _connect(db_path: "_pl.Path | None"):
    """Open a read connection through the store's own connect helper.

    Reusing ``gaia.store.reader._connect`` gives us schema materialization,
    ``foreign_keys=ON``, and a bounded busy_timeout identical to the writer, so
    the resolvability checks observe exactly the same rows the writer's INSERT
    will (no separate connection contract to keep in sync).
    """
    try:
        from gaia.store.reader import _connect as _reader_connect  # noqa: WPS433
    except ImportError:
        _repo_root = _pl.Path(__file__).resolve().parent.parent.parent.parent
        if str(_repo_root) not in _sys.path:
            _sys.path.insert(0, str(_repo_root))
        from gaia.store.reader import _connect as _reader_connect  # noqa: WPS433
    return _reader_connect(db_path)


def _task_dispatchability(
    con, plan_task_id: int
) -> "tuple[bool, Optional[str]]":
    """Return ``(exists, status)`` for a ``tasks.id`` (status None when absent)."""
    row = con.execute(
        "SELECT status FROM tasks WHERE id = ? LIMIT 1",
        (plan_task_id,),
    ).fetchone()
    if row is None:
        return (False, None)
    return (True, row["status"])


def _plan_state(con, plan_task_id: int) -> "tuple[Optional[str], Optional[str]]":
    """Return ``(status, pause_reason)`` of the task's plan."""
    row = con.execute(
        "SELECT p.status, p.pause_reason FROM tasks t JOIN plans p ON p.id = t.plan_id "
        "WHERE t.id = ? LIMIT 1",
        (plan_task_id,),
    ).fetchone()
    return (row["status"], row["pause_reason"]) if row else (None, None)


def _handoff_exists(con, parent_handoff_id: int) -> bool:
    """Return True iff an ``agent_contract_handoffs.id`` row exists."""
    row = con.execute(
        "SELECT 1 FROM agent_contract_handoffs WHERE id = ? LIMIT 1",
        (parent_handoff_id,),
    ).fetchone()
    return row is not None


def validate_dispatch_binding(
    *,
    kind: "Optional[str]",
    turn_role: "Optional[str]" = None,
    plan_task_id: "Optional[int]" = None,
    parent_handoff_id: "Optional[int]" = None,
    db_path: "_pl.Path | None" = None,
) -> None:
    """Validate the referential integrity of a nascent-row binding.

    Raises ``DispatchBindingError`` (with a ``reason`` code) when the binding is
    not resolvable per the rules in the module docstring; returns None when the
    binding is sound and the row may be born. ``kind`` is NEVER rejected for its
    value -- only the coordinates it (and ``turn_role``) require are validated.
    """
    con = _connect(db_path)
    try:
        # --- task_execution: a resolvable, dispatchable plan_task_id is required
        if kind == _TASK_EXECUTION_KIND:
            if plan_task_id is None:
                raise DispatchBindingError(
                    "a 'task_execution' dispatch requires a plan_task_id binding "
                    "it to the plan task it executes; none was supplied.",
                    reason="task_execution_requires_plan_task_id",
                )
            exists, status = _task_dispatchability(con, plan_task_id)
            if not exists:
                raise DispatchBindingError(
                    f"plan_task_id={plan_task_id} does not resolve to any "
                    f"tasks.id -- the task_execution dispatch is rejected.",
                    reason="plan_task_id_unresolved",
                )
            if status not in _DISPATCHABLE_TASK_STATUSES:
                raise DispatchBindingError(
                    f"plan_task_id={plan_task_id} resolves to a task with "
                    f"status={status!r}, which is not dispatchable "
                    f"(expected one of {sorted(_DISPATCHABLE_TASK_STATUSES)}).",
                    reason="plan_task_id_not_dispatchable",
                )
            plan_status, pause_reason = _plan_state(con, plan_task_id)
            if plan_status != "active":
                raise DispatchBindingError(
                    f"plan_task_id={plan_task_id} belongs to a plan with "
                    f"status={plan_status!r}; only an active (approved) plan's "
                    f"tasks are dispatched.",
                    reason="plan_task_id_plan_not_active",
                )
            if pause_reason is not None:
                raise DispatchBindingError(
                    f"plan_task_id={plan_task_id} belongs to a paused plan "
                    f"({pause_reason}); its tasks are not dispatched until "
                    f"the plan is resumed.",
                    reason="plan_task_id_plan_paused",
                )
        elif plan_task_id is not None:
            # A non-task_execution kind MAY carry a plan_task_id (a verifier turn
            # bound to the same plan task, say). It is optional, but if present it
            # must at least EXIST, so a dangling FK surfaces here as a clean
            # rejection rather than a raw IntegrityError from the writer's INSERT.
            exists, _status = _task_dispatchability(con, plan_task_id)
            if not exists:
                raise DispatchBindingError(
                    f"plan_task_id={plan_task_id} does not resolve to any "
                    f"tasks.id.",
                    reason="plan_task_id_unresolved",
                )

        # --- verifier turn: a resolvable parent_handoff_id is required ---------
        if turn_role == _VERIFIER_ROLE:
            if parent_handoff_id is None:
                raise DispatchBindingError(
                    "a verifier turn requires a parent_handoff_id resolving to "
                    "the producer handoff it verifies; none was supplied.",
                    reason="verifier_requires_parent_handoff_id",
                )
            if not _handoff_exists(con, parent_handoff_id):
                raise DispatchBindingError(
                    f"parent_handoff_id={parent_handoff_id} does not resolve to "
                    f"any agent_contract_handoffs.id -- the verifier dispatch is "
                    f"rejected.",
                    reason="parent_handoff_id_unresolved",
                )
        elif parent_handoff_id is not None:
            # Present-but-optional parent for a non-verifier turn: existence only,
            # same clean-rejection rationale as the plan_task_id branch above.
            if not _handoff_exists(con, parent_handoff_id):
                raise DispatchBindingError(
                    f"parent_handoff_id={parent_handoff_id} does not resolve to "
                    f"any agent_contract_handoffs.id.",
                    reason="parent_handoff_id_unresolved",
                )
    finally:
        con.close()


def birth_dispatched_row(
    *,
    contract_id: str,
    agent_id: str,
    workspace: str,
    kind: "Optional[str]" = None,
    turn_role: "Optional[str]" = None,
    plan_task_id: "Optional[int]" = None,
    plan_id: "Optional[int]" = None,
    parent_handoff_id: "Optional[int]" = None,
    session_id: "Optional[str]" = None,
    brief_id: "Optional[int]" = None,
    agent_name: "Optional[str]" = None,
    dispatch_prompt_id: "Optional[str]" = None,
    dispatch_tool_use_id: "Optional[str]" = None,
    dispatch_description: "Optional[str]" = None,
    dispatch_prompt: "Optional[str]" = None,
    context_anchors: "Optional[list]" = None,
    kernel_sections: "Optional[dict]" = None,
    dispatch_project: "Optional[str]" = None,
    db_path: "_pl.Path | None" = None,
) -> dict:
    """Validate the binding, then BIRTH the nascent DISPATCHED row.

    Runs :func:`validate_dispatch_binding` FIRST (raising ``DispatchBindingError``
    and NOT touching the DB when the binding fails referential integrity), then
    stamps the binding into a nascent ``agent_state='DISPATCHED'`` row via
    ``gaia.store.writer.insert_dispatched_handoff``.

    ``agent_name`` is the dispatched agent's NAME, recorded inside the birth
    envelope (never in the identity columns). It is the only coordinate a turn
    that does not ADOPT its minted identity still shares with its own row, so it
    is what lets such a row be found and closed at SubagentStop.

    The ``dispatch_*`` / ``context_anchors`` / ``kernel_sections`` fields and
    ``dispatch_project`` are the dispatch coordinates ``claim_dispatch_row``
    correlates on and the payload the dispatch kernel renders from --
    pass-through to the writer, all optional.

    Birth also PRE-CREATES the on-disk draft under the same identity
    (:func:`_precreate_draft`): the dispatched turn starts with its contract
    already open and never runs ``gaia contract init``.

    Returns the writer's result dict (``status`` / ``created`` / ``handoff_id`` /
    ``contract_id``). Idempotency is inherited from the writer: a re-dispatch for
    the SAME contract_id is a no-op that never births a second row.
    """
    validate_dispatch_binding(
        kind=kind,
        turn_role=turn_role,
        plan_task_id=plan_task_id,
        parent_handoff_id=parent_handoff_id,
        db_path=db_path,
    )
    writer = _import_writer()
    result = writer.insert_dispatched_handoff(
        contract_id=contract_id,
        agent_id=agent_id,
        workspace=workspace,
        plan_task_id=plan_task_id,
        plan_id=plan_id,
        parent_handoff_id=parent_handoff_id,
        kind=kind,
        session_id=session_id,
        brief_id=brief_id,
        agent_name=agent_name,
        dispatch_prompt_id=dispatch_prompt_id,
        dispatch_tool_use_id=dispatch_tool_use_id,
        dispatch_description=dispatch_description,
        dispatch_prompt=dispatch_prompt,
        context_anchors=context_anchors,
        kernel_sections=kernel_sections,
        dispatch_project=dispatch_project,
        db_path=db_path,
    )
    _precreate_draft(contract_id, agent_id)
    return result


def birth_degraded_row(
    *,
    contract_id: str,
    agent_id: str,
    workspace: str,
    kind: "Optional[str]",
    rejection_reason: str,
    failed_plan_task_id: "Optional[int]" = None,
    failed_parent_handoff_id: "Optional[int]" = None,
    plan_id: "Optional[int]" = None,
    session_id: "Optional[str]" = None,
    brief_id: "Optional[int]" = None,
    agent_name: "Optional[str]" = None,
    dispatch_prompt_id: "Optional[str]" = None,
    dispatch_tool_use_id: "Optional[str]" = None,
    dispatch_description: "Optional[str]" = None,
    dispatch_prompt: "Optional[str]" = None,
    context_anchors: "Optional[list]" = None,
    kernel_sections: "Optional[dict]" = None,
    dispatch_project: "Optional[str]" = None,
    db_path: "_pl.Path | None" = None,
) -> dict:
    """Birth a nascent row for an ATTEMPTED binding that failed to resolve --
    degrade, do not drop.

    Deliberately does NOT call :func:`validate_dispatch_binding`. The caller
    already ran it (via :func:`birth_dispatched_row`), already has the
    ``DispatchBindingError`` it raised, and is choosing to degrade rather than
    let the row go unborn. Re-validating here with the failed coordinates
    nulled would raise again but under a DIFFERENT reason, masking the real
    one -- so this function trusts the caller's classification and just writes.

    Both binding coordinates are stamped NULL in their columns: the FKs to
    ``tasks.id`` / ``agent_contract_handoffs.id`` forbid sealing a coordinate
    that does not resolve, and NULL on ``plan_task_id`` is also exactly what
    keeps the blind-verification gate reading this turn as UNBOUND
    (``_blind_verification_required`` in ``hooks/adapters/subagent_stop_core.py``
    is a pure function of the column, not of ``kind``) -- the documented residual: a
    degraded turn runs without the blind-verification gate, same as a turn with
    no row at all did. For a VERIFIER turn that residual is not even a change
    in behavior: a verifier is meant to read as unbound so it can self-COMPLETE
    and promote the increment (see ``agents/gaia-verifier.md``), which is why
    ``extract_dispatch_binding`` drops its ``plan_task_id`` even on the sound
    path.

    What changes is that the reason and the token that failed are recorded
    INSIDE the birth envelope (``binding_rejection: {reason,
    attempted_plan_task_id, attempted_parent_handoff_id}``), consultable via
    ``gaia contract list --json`` instead of vanishing with the unborn row.

    Returns the writer's result dict, same shape as :func:`birth_dispatched_row`.
    """
    import json as _json

    writer = _import_writer()
    birth_envelope: dict = {
        "agent_state": "DISPATCHED",
        "born_at_dispatch": True,
        "binding_rejection": {
            "reason": rejection_reason,
            "attempted_plan_task_id": failed_plan_task_id,
            "attempted_parent_handoff_id": failed_parent_handoff_id,
        },
    }
    if agent_name:
        birth_envelope[writer.BIRTH_AGENT_NAME_KEY] = str(agent_name)

    result = writer.insert_dispatched_handoff(
        contract_id=contract_id,
        agent_id=agent_id,
        workspace=workspace,
        plan_task_id=None,
        plan_id=plan_id,
        parent_handoff_id=None,
        kind=kind,
        raw_handoff_json=_json.dumps(birth_envelope),
        session_id=session_id,
        brief_id=brief_id,
        dispatch_prompt_id=dispatch_prompt_id,
        dispatch_tool_use_id=dispatch_tool_use_id,
        dispatch_description=dispatch_description,
        dispatch_prompt=dispatch_prompt,
        context_anchors=context_anchors,
        kernel_sections=kernel_sections,
        dispatch_project=dispatch_project,
        db_path=db_path,
    )
    _precreate_draft(contract_id, agent_id)
    return result


def _classify_free_kind(prompt: str) -> str:
    """Label a FREE dispatch (no binding token at all) 'investigation' by
    default, 'memory' when the prompt names the memory skill explicitly.

    ``Skill('memory')`` (or the double-quoted spelling) is the marker a memory
    dispatch is recognized by; the Memory rows of ``agents/gaia-orchestrator.md``
    route memory work through it. A dispatch that does not name it is
    classified 'investigation', the more general free-turn shape.
    """
    import re as _re

    if _re.search(r"Skill\(\s*['\"]memory['\"]\s*\)", prompt):
        return _MEMORY_KIND
    return _INVESTIGATION_KIND


_KNOWN_NAMES_SHOWN = 20


def _spelling(name: str) -> str:
    return name.lower().replace("_", "-")


def project_token_refusal(agent: str, token: "Optional[str]", names: "list[str]") -> "Optional[str]":
    """Why a seeded dispatch is refused for its ``project=`` token, or None; an empty ``names`` judges no name."""
    import difflib

    if token is None:
        cause = "its goal names no project"
    elif token == NO_PROJECT or not names:
        return None
    elif _spelling(token) in {_spelling(name) for name in names}:
        return None
    else:
        cause = f"project={token} names no project or group the store holds"
    lines = [
        f"Dispatch to '{agent}' refused: {cause}.",
        "",
        "Write one of these in the prompt and dispatch again:",
        "  project=NAME   the project the work is about",
        f"  project={NO_PROJECT}   the work is about no project (the machine, the user's "
        "own memory, several unrelated projects)",
    ]
    if names:
        closest = difflib.get_close_matches(token or "", names, n=3)
        ordered = list(dict.fromkeys(closest + list(names)))
        more = len(ordered) - _KNOWN_NAMES_SHOWN
        tail = f" (+{more} more; `gaia map <name>` resolves one)" if more > 0 else ""
        lead = "Closest and other known names" if closest else "Known names, this workspace's first"
        lines += ["", f"{lead}: {', '.join(ordered[:_KNOWN_NAMES_SHOWN])}{tail}"]
    return "\n".join(lines)


HOST_NATIVE_EXCEPTIONS = {
    "message": "the returned message is the whole deliverable and nothing in it needs to persist",
    "m365": "a read through the Microsoft 365 connector, while gaia-operator's route to it is not proven live",
}


def host_native_refusal(agent: str, declared: "Optional[str]") -> "Optional[str]":
    """Why a dispatch to a host-native agent is refused, or None when its goal declares an exception."""
    if declared in HOST_NATIVE_EXCEPTIONS:
        return None
    cause = (
        f"host_native={declared} declares no known exception" if declared
        else "a host-native agent closes no contract, so what it finds persists nowhere"
    )
    width = max(len(name) for name in HOST_NATIVE_EXCEPTIONS)
    return "\n".join([
        f"Dispatch to '{agent}' refused: {cause}.",
        "",
        "Send the work to a seeded agent, with project=NAME or project=none: the specialist "
        "whose surface owns the subject, or gaia-operator for web research and for a read no "
        "domain surface owns, a connector read included.",
        "",
        "A host-native agent is admitted only when the prompt declares one of these:",
        *(
            f"  host_native={name.ljust(width)}   {meaning}"
            for name, meaning in HOST_NATIVE_EXCEPTIONS.items()
        ),
    ])


def extract_dispatch_binding(metadata: "Mapping[str, Any]") -> dict:
    """Best-effort extraction of the binding from PreToolUse:Agent metadata.

    The orchestrator dispatches a subagent WITHOUT touching the CLI, so the
    binding coordinates must be read from the dispatch metadata (the Task tool
    parameters). This is a conservative parser -- it reads the ``plan_id``,
    ``task_id``, ``parent_handoff_id``, ``project``, ``ceiling`` and ``host_native``
    tokens from the dispatch prompt and infers ``turn_role`` from the agent name --
    and is intentionally forgiving: a coordinate it cannot find is left as
    None. The caller decides whether the resulting binding is complete enough
    to birth a row (the referential-integrity validation is the hard gate; this
    is only extraction).

    ``kind`` classification: a verifier dispatch is always ``kind='verifier'``.
    Everything else is ``task_execution`` iff the prompt carries ANY
    binding-shaped token -- ``task_id=``, ``plan_id=``, or a stray
    ``parent_handoff_id=`` -- and a FREE kind (``investigation`` / ``memory``,
    see :func:`_classify_free_kind`) only when NONE of the three are present.
    A dispatch that named a plan but dropped its ``task_id=`` token (the
    misdispatch shape ``_is_anomalous_dispatch_binding_rejection`` in
    ``hooks/adapters/tool_policy.py`` flags) is therefore never silently
    reclassified as free, which would disarm the blind-verification gate for
    what may be a genuinely plan-task-bound turn.

    Returns a dict with keys ``plan_id``, ``plan_task_id``, ``kind``,
    ``turn_role``, ``parent_handoff_id``, ``project``, ``ceiling``,
    ``host_native`` -- any of which may be None.
    """
    import re as _re

    prompt = str(metadata.get("prompt", "") or "")
    agent = str(metadata.get("subagent_type") or metadata.get("agent_type") or "")

    def _int_token(pattern: str) -> "Optional[int]":
        m = _re.search(pattern, prompt)
        if not m:
            return None
        try:
            return int(m.group(1))
        except (TypeError, ValueError):
            return None

    plan_id = _int_token(r"plan_id\s*=\s*(\d+)")
    plan_task_id = _int_token(r"task_id\s*=\s*(\d+)")
    # ``project=<name>``: the orchestrator KNOWS which project a dispatch is
    # about; the cwd does not (it dispatches from the workspace root, so
    # path-based resolution never matches). The name travels in the same token
    # channel as task_id=/plan_id= and is resolved at birth
    # (``ToolPolicy._kernel_dispatch_facts``), with cwd resolution as the
    # fallback. It is NOT a binding coordinate, so it plays no part in the kind
    # classification below; :func:`project_token_refusal` is what requires it.
    # The name may hold inner dots (``metraton.github.io``) but must end on a
    # word character, so a sentence's closing ``.`` is not read as part of it.
    names = _re.findall(
        r"(?:^|(?<=[\s(\[{<\"'`]))project\s*=\s*[\"']?([A-Za-z0-9._\-]*[A-Za-z0-9_\-])",
        prompt,
    )
    real = [name for name in names if name.lower() != NO_PROJECT]
    project = real[0] if real else (NO_PROJECT if names else None)
    # A verifier dispatch names the PRODUCER handoff it verifies via a
    # ``parent_handoff_id=<N>`` token in its prompt, which the verifier branch
    # of validate_dispatch_binding requires to resolve. Left None for a
    # non-verifier dispatch, where it is optional (and only existence-checked
    # if present).
    parent_handoff_id = _int_token(r"parent_handoff_id\s*=\s*(\d+)")
    # The turn's tool-call budget, dispatch data like ``project=``; absent, it
    # falls back to the agent's ``maxTurns`` (``call_ceiling.effective_ceiling``).
    ceiling = _int_token(r"\bceiling\s*=\s*(\d+)")
    declared = _re.search(r"(?:^|(?<=[\s(\[{<\"'`]))host_native\s*=\s*([A-Za-z0-9_]+)", prompt)
    host_native = declared.group(1).lower() if declared else None

    is_verifier = "verifier" in agent.lower()
    turn_role = _VERIFIER_ROLE if is_verifier else None

    if is_verifier:
        kind = _VERIFIER_ROLE
        # A verifier turn is bound to the PRODUCER it verifies via
        # parent_handoff_id, NOT to a plan_task_id of its own. Its prompt still
        # MENTIONS the task_id it is verifying, and a plan_task_id stamped on
        # its row would make the finalize gate
        # (hooks/adapters/subagent_stop_core.py::_blind_verification_required)
        # read it as a plan-task-bound producer and force its COMPLETE to
        # NEEDS_VERIFICATION -- the verifier could never promote the increment.
        # Dropping it leaves the verifier UNBOUND for the gate.
        plan_task_id = None
    elif plan_task_id is not None or plan_id is not None or parent_handoff_id is not None:
        kind = _TASK_EXECUTION_KIND
    else:
        kind = _classify_free_kind(prompt)

    return {
        "plan_id": plan_id,
        "plan_task_id": plan_task_id,
        "kind": kind,
        "turn_role": turn_role,
        "parent_handoff_id": parent_handoff_id,
        "project": project,
        "ceiling": ceiling,
        "host_native": host_native,
    }
