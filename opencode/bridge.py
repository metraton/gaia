"""JSON bridge between the OpenCode plugin and Gaia's policy adapters.

The plugin owns OpenCode's native APIs and supplies the session, call and tool
identifiers it holds. What identifies the host run itself is not among them: it
is derived here, from this process's own lineage, because a value the plugin
sent would be a value the plugin's own caller could name. This process
normalizes what it is given, evaluates Gaia policy, and returns a small JSON
response; it never exposes the database to the plugin or an agent.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


_ROOT = Path(__file__).resolve().parent.parent
_HOOKS = _ROOT / "hooks"
for _path in (str(_ROOT), str(_HOOKS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


_ATTEST_EVENT = "identity.attest"

# Must stay equal to plugin.ts's UNCORRELATED_PERMISSION_EVENT,
# CONTROL_OPENED_EVENT, CONTROL_CLOSED_EVENT, DECISION_APPLIED_EVENT and
# CONSENT_RETRY_REFUSED_EVENT: the two halves of this adapter exchange the
# names by value, and a rename on one side silently stops the audit rather
# than failing.
_UNCORRELATED_PERMISSION_EVENT = "permission.uncorrelated"
_CONTROL_OPENED_EVENT = "control.opened"
_CONTROL_CLOSED_EVENT = "control.closed"
_DECISION_APPLIED_EVENT = "decision.applied"
_CONSENT_RETRY_REFUSED_EVENT = "retry.refused"
_DECIDE_STAGE = "decide"

# The lane named here is permission.ask, not decision_audit's
# LANE_OPENCODE_PERMISSION ("opencode.permission_replied"): what is recorded is
# a request refused before any user reply existed, so reusing the reply lane's
# name would misreport where the decision was lost.
PERMISSION_ASK_LANE = "opencode.permission_ask"


def _deny(reason: str) -> dict[str, object]:
    return {"action": "deny", "reason": reason}


def _attest(raw: dict[str, object]) -> dict[str, object]:
    """Mint one identity claim inside this Gaia-side process.

    The plugin asks for a claim and never composes one: the token is a nonce
    this process generates and records, so what the plugin later presents is
    resolvable against host state rather than derived from a tool argument.

    The ledger the claim is written to is named by ``host_run_id``, which reads
    the process that started this one. Nothing in the request selects it: a
    caller that invokes this bridge itself mints under its own launcher and
    cannot reach the namespace the legitimate host run resolves against.
    """
    from modules.security.host_attestation import (
        AttestationDenied,
        host_run_id,
        issue,
    )

    try:
        issued = issue(
            host_run=host_run_id(),
            session_id=str(raw.get("sessionID") or raw.get("session_id") or ""),
            role=str(raw.get("role") or ""),
            issuer=str(raw.get("issuer") or ""),
            parent_attestation=raw.get("parentAttestation")
            or raw.get("parent_attestation"),
        )
    except AttestationDenied as exc:
        return _deny(f"Gaia refused to attest this OpenCode identity: {exc}")
    return {
        "action": "allow",
        "attestation": issued.token,
        "granted_by": issued.granted_by,
        "delegation_depth": issued.depth,
    }


# PostCompact has no per-host adapter method on ANY host yet -- Claude Code's
# own compact hook (hooks/pre_compact.py, hooks/post_compact.py) returns the
# same schema-valid empty acknowledgment without adapter dispatch. Routed
# here rather than denied, so a genuinely open lifecycle point is not
# misreported as this bridge's "Unsupported" placeholder.
_ACKNOWLEDGED_EVENT_KINDS = {"PostCompact"}


def _ack() -> dict[str, object]:
    return {"action": "allow"}


def _record_uncorrelated_permission(raw: dict[str, object]) -> dict[str, object]:
    """Record one host permission request that matched no Gaia verdict.

    The plugin has already denied it by the time this runs, so nothing here can
    change the outcome and the acknowledgment is unconditional -- an audit write
    that failed must not be reported to the plugin as a policy answer.

    Three denials share this channel. Without a ``cause`` the request carried
    no binding to any session Gaia ruled on (REASON_NO_SESSION_BINDING). With
    one, either ``gaia approvals opencode-present`` refused to present
    ``approvalID`` (REASON_PRESENTATION_FAILED) or, when ``stage`` is
    ``decide``, the user answered and ``gaia approvals opencode-decide``
    refused the reply (REASON_DECIDE_FAILED). The cause is recorded verbatim
    so the refusal is queryable by approval.
    """
    from gaia.approvals.decision_audit import (
        REASON_DECIDE_FAILED,
        REASON_NO_SESSION_BINDING,
        REASON_PRESENTATION_FAILED,
        record_decision_not_activated,
    )

    call_id = str(raw.get("callID") or "")
    cause = str(raw.get("cause") or "")
    stage = raw.get("stage")
    if not cause:
        reason = REASON_NO_SESSION_BINDING
    elif stage == _DECIDE_STAGE:
        reason = REASON_DECIDE_FAILED
    else:
        reason = REASON_PRESENTATION_FAILED
    record_decision_not_activated(
        reason=reason,
        lane=PERMISSION_ASK_LANE,
        session_id=str(raw.get("sessionID") or ""),
        approval_id=str(raw.get("approvalID") or "") or None,
        detail=cause or "host permission request correlated to no Gaia verdict",
        details={"call_id": call_id},
    )
    return _ack()


def _record_control_opened(raw: dict[str, object]) -> dict[str, object]:
    """Record that the host accepted the consent question for one approval.

    Acknowledged unconditionally for the same reason as the denial channel: the
    control is already open, and an audit write must not become a policy answer.
    """
    from gaia.approvals.decision_audit import record_control_opened

    record_control_opened(
        approval_id=str(raw.get("approvalID") or ""),
        session_id=str(raw.get("sessionID") or ""),
        call_id=str(raw.get("callID") or ""),
        control_session_id=str(raw.get("controlSessionID") or ""),
        lane=PERMISSION_ASK_LANE,
    )
    return _ack()


def _record_control_closed(raw: dict[str, object]) -> dict[str, object]:
    """Record that the plugin released the control for one approval, and why.

    Acknowledged unconditionally: the control is already closed on the plugin
    side, and an audit write must not become a policy answer.
    """
    from gaia.approvals.decision_audit import record_control_closed

    record_control_closed(
        approval_id=str(raw.get("approvalID") or ""),
        session_id=str(raw.get("sessionID") or ""),
        call_id=str(raw.get("callID") or ""),
        control_session_id=str(raw.get("controlSessionID") or ""),
        reason=str(raw.get("reason") or "") or "unspecified",
        detail=str(raw.get("detail") or ""),
        lane=PERMISSION_ASK_LANE,
    )
    return _ack()


def _record_decision_applied(raw: dict[str, object]) -> dict[str, object]:
    """Record that the plugin armed a grant and which session it told.

    Acknowledged unconditionally: the grant is already armed, and an audit
    write must not become a policy answer.
    """
    from gaia.approvals.decision_audit import record_decision_applied

    next_index = raw.get("nextIndex")
    record_decision_applied(
        approval_id=str(raw.get("approvalID") or ""),
        session_id=str(raw.get("sessionID") or ""),
        call_id=str(raw.get("callID") or ""),
        control_session_id=str(raw.get("controlSessionID") or ""),
        reply=str(raw.get("reply") or ""),
        lane=str(raw.get("lane") or ""),
        next_index=next_index if isinstance(next_index, int) else None,
        notified_session_id=str(raw.get("notifiedSessionID") or ""),
        notify_failure=str(raw.get("notifyFailure") or ""),
    )
    return _ack()


def _record_consent_retry_refused(raw: dict[str, object]) -> dict[str, object]:
    """Record that the plugin refused a claimed consent retry, and on what.

    Acknowledged unconditionally: the plugin throws the refusal to the
    specialist whether or not this write lands, and an audit write must not
    become a policy answer.
    """
    from gaia.approvals.decision_audit import (
        LANE_OPENCODE_PLUGIN_GATE,
        record_consent_retry_refused,
    )

    record_consent_retry_refused(
        approval_id=str(raw.get("approvalID") or ""),
        session_id=str(raw.get("sessionID") or ""),
        call_id=str(raw.get("callID") or ""),
        reason=str(raw.get("reason") or "") or "unspecified",
        expected=str(raw.get("expected") or ""),
        received=str(raw.get("received") or ""),
        lane=LANE_OPENCODE_PLUGIN_GATE,
    )
    return _ack()


_SIGNATURE_PRESENT_EVENT = "signature.present"
_SIGNATURE_DECIDE_EVENT = "signature.decide"


def _approvals_cli():
    import importlib.util

    spec = importlib.util.spec_from_file_location("gaia_cli_approvals", _ROOT / "bin" / "cli" / "approvals.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_approvals_verb(handler: str, **fields: object) -> dict[str, object]:
    import argparse
    import contextlib
    import io

    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        code = getattr(_approvals_cli(), handler)(argparse.Namespace(json=True, **fields))
    lines = printed.getvalue().strip().splitlines()
    emitted = json.loads(lines[-1]) if lines else {}
    if code != 0:
        raise ValueError(emitted.get("error") or f"{handler} refused the approval")
    return emitted


def _form(title: str, questions: object) -> dict[str, object]:
    fields = []
    for index, question in enumerate(questions if isinstance(questions, list) else []):
        fields.append({
            "key": f"q{index + 1}",
            "type": "string",
            "title": str(question.get("header") or title),
            "description": str(question.get("question") or ""),
            "options": [
                {"value": option["label"], "label": f"{option['label']}: {option.get('description', '')}".rstrip(": ")}
                for option in question.get("options") or ()
            ],
            "custom": False,
        })
    if not fields:
        raise ValueError("the signature has no question to ask")
    return {"title": title, "fields": fields}


def _signature_present(raw: dict[str, object]) -> dict[str, object]:
    """Record SHOWN and return the signature and its Details as forms; the requester comes from the row, never the event."""
    from gaia.approvals.store import get_by_id

    approval_id = str(raw.get("approvalID") or "")
    approval = get_by_id(approval_id) or {}
    requester = str(approval.get("session_id") or "")
    try:
        shown = _run_approvals_verb(
            "cmd_opencode_present",
            approval_id=approval_id, session_id=requester, call_id=str(raw.get("callID") or ""),
            token=str(raw.get("token") or ""), agent_id=str(approval.get("agent_id") or ""),
            presenter_session_id=str(raw.get("sessionID") or ""), signature=None, preview=False,
        )
        if "presentation_error" in shown:
            raise ValueError(shown["presentation_error"])
        signature = shown.get("signature") or {}
        title = f"Gaia signature {approval_id}"
        return {
            "action": "allow",
            "requesterSessionID": requester,
            "form": _form(title, signature.get("questions")),
            "detailsForm": _form(f"{title} (details)", signature.get("details_questions")),
        }
    except Exception as exc:
        return _deny(f"Gaia could not present {approval_id}: {exc}")


def _signature_decide(raw: dict[str, object]) -> dict[str, object]:
    answer = raw.get("answer") if isinstance(raw.get("answer"), dict) else {}
    picks = [str(value) for value in answer.values()]
    if not picks:
        return _deny("the signature form came back with no answer")
    if "Reject" in picks:
        reply = "reject"
    elif all(pick == "Approve" for pick in picks):
        reply = "once"
    else:
        return {"action": "allow", "reply": "details"}
    approval_id = str(raw.get("approvalID") or "")
    requester = str(raw.get("requesterSessionID") or "")
    try:
        decided = _run_approvals_verb(
            "cmd_opencode_decide",
            approval_id=approval_id, session_id=requester, call_id=str(raw.get("callID") or ""),
            token=str(raw.get("token") or ""), reply=reply, decision_lane="preferred",
        )
    except Exception as exc:
        return _deny(f"Gaia did not apply the answer to {approval_id}: {exc}")
    if decided.get("status") == "approved":
        notice = (
            f"Gaia: the user approved {approval_id}. Resume the specialist in its child session "
            f"(subagent with sessionID {requester}); its exact command now runs once, in that session only."
        )
    else:
        notice = f"Gaia: the user rejected {approval_id}; nothing runs. Tell the specialist it was rejected."
    return {"action": "allow", "reply": reply, "status": decided.get("status"), "notice": notice}


def handle(raw: dict[str, object], *, shell_env_transport: bool = False) -> dict[str, object]:
    """Evaluate one OpenCode event with GAIA_HOST=opencode scoped to this call only."""
    previous_host = os.environ.get("GAIA_HOST")
    os.environ["GAIA_HOST"] = "opencode"
    try:
        return _handle(raw, shell_env_transport=shell_env_transport)
    finally:
        if previous_host is None:
            os.environ.pop("GAIA_HOST", None)
        else:
            os.environ["GAIA_HOST"] = previous_host


def _preloaded_skills(agent: str) -> list[str]:
    """The shipped skills *agent*'s definition preloads, which the plugin attaches to its child's first prompt."""
    from modules.context.kernel_builder import agent_frontmatter

    declared = agent_frontmatter(agent, None).get("skills")
    names = [str(name).strip() for name in declared] if isinstance(declared, list) else []
    return [name for name in names if (_ROOT / "skills" / name / "SKILL.md").is_file()]


_REFUSING_ACTIONS = {"deny", "approval_required"}


def _judge_and_trace(adapter, event, handler):
    from modules.core.hook_trace import record_hook_invocation

    traced = {**event.payload, "tool_name": adapter._policy_tool_name(event.payload.get("tool_name", ""))}
    try:
        response = handler(event)
    except Exception:
        record_hook_invocation("pre_tool_use", payload=traced, exit_code=2, blocked=True,
                               extra={"fail_open": "bridge_failed"})
        raise
    action = response.output.get("action") if isinstance(response.output, dict) else None
    record_hook_invocation("pre_tool_use", payload=traced, exit_code=response.exit_code,
                           blocked=action in _REFUSING_ACTIONS or response.exit_code == 2,
                           extra={"decision": action} if action else None)
    return response


def _handle(raw: dict[str, object], *, shell_env_transport: bool) -> dict[str, object]:
    """Evaluate one OpenCode event and return a plugin-safe response."""
    if raw.get("event") == _ATTEST_EVENT:
        return _attest(raw)
    if raw.get("event") == _UNCORRELATED_PERMISSION_EVENT:
        return _record_uncorrelated_permission(raw)
    if raw.get("event") == _CONTROL_OPENED_EVENT:
        return _record_control_opened(raw)
    if raw.get("event") == _CONTROL_CLOSED_EVENT:
        return _record_control_closed(raw)
    if raw.get("event") == _DECISION_APPLIED_EVENT:
        return _record_decision_applied(raw)
    if raw.get("event") == _CONSENT_RETRY_REFUSED_EVENT:
        return _record_consent_retry_refused(raw)
    if raw.get("event") == _SIGNATURE_PRESENT_EVENT:
        return _signature_present(raw)
    if raw.get("event") == _SIGNATURE_DECIDE_EVENT:
        return _signature_decide(raw)
    from adapters.registry import get_adapter

    adapter = get_adapter("opencode")
    event = adapter.parse_event(json.dumps(raw))
    kind = event.event_type.value

    if kind == "PreToolUse":
        if shell_env_transport:
            handler = getattr(adapter, "_adapt_pre_tool_use_with_shell_env", None)
            if handler is None:
                return _deny("Gaia shell-env transport requires the matching policy adapter")
        else:
            handler = adapter.adapt_pre_tool_use
        response = _judge_and_trace(adapter, event, handler)
    elif kind == "PostToolUse":
        response = adapter.adapt_post_tool_use(event)
    elif kind == "SubagentStop":
        response = adapter.adapt_subagent_stop(event)
    elif kind == "SessionEnd":
        response = adapter.adapt_session_end(event)
    elif kind == "SessionStart":
        response = adapter.format_bootstrap_response(adapter.adapt_session_start(event.payload))
    elif kind == "SubagentStart":
        started = adapter.adapt_subagent_start(event.payload)
        response = adapter.format_context_response(started)
        if started.context_injected and raw.get("event") == "subagent.start":
            return {**response.output, "skills": _preloaded_skills(str(raw.get("agent") or ""))}
    elif kind == "UserPromptSubmit":
        response = adapter.adapt_user_prompt_submit(event)
    elif kind == "PreCompact":
        response = adapter.adapt_pre_compact(event)
    elif kind in _ACKNOWLEDGED_EVENT_KINDS:
        return _ack()
    else:
        return _deny(f"Unsupported OpenCode bridge event: {raw.get('event', '')}")

    if not isinstance(response.output, dict):
        return _deny(str(response.output))
    return dict(response.output)


def main() -> int:
    """Read one JSON request from stdin and emit one JSON response."""
    try:
        raw = json.load(sys.stdin)
        if not isinstance(raw, dict):
            raise ValueError("OpenCode bridge input must be a JSON object")
        if sys.argv[1:] not in ([], ["--shell-env-v1"]):
            raise ValueError("Unsupported Gaia bridge transport arguments")
        output = handle(raw, shell_env_transport=sys.argv[1:] == ["--shell-env-v1"])
    except Exception as exc:  # The plugin must fail closed on bridge failures.
        output = _deny(f"Gaia OpenCode policy bridge failed: {exc}")
    print(json.dumps(output, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
