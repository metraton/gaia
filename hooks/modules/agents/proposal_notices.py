"""The notice that a finished turn left proposals for the orchestrator to decide.

A specialist only proposes and the orchestrator, the only curator, decides, so
the notice names each proposal the store holds pending for the contract. It
rides the dispatch's PostToolUse result line (``task_result_observer``), the
channel that reaches the orchestrator's context on both hosts. SubagentStop's
``systemMessage`` goes to the user's display and its ``additionalContext``
resumes the closing subagent, so neither carries it.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from ..context.context_writer import proposed_entries

ACCEPT_VERB = "gaia contract proposals accept"
DISMISS_VERB = "gaia contract proposals dismiss"
LISTED_MAX = 12


def _project_name(dispatch_project: Optional[str]) -> str:
    """The name in the born row's ``name (/abs/path)`` display."""
    return (dispatch_project or "").partition(" (")[0]


def _pending(contract_id: str) -> list:
    """The contract's undecided proposals as the store holds them; none when it cannot be read."""
    try:
        from gaia.store.proposals import list_proposals

        return list_proposals(contract_id=contract_id)
    except Exception:
        return []


def _proposal_lines(contract: dict, contract_id: str, project: str) -> list[str]:
    pending = _pending(contract_id)
    if not pending:
        return []
    from gaia.store.proposals import label

    reshaped = ""
    if any(item["kind"] == "context" for item in pending):
        reshaped = proposed_entries(contract.get("update_contracts"))[1]
    lines = [
        f"{len(pending)} {'proposal' if len(pending) == 1 else 'proposals'} of contract {contract_id}"
        + (f" for {project}" if project else "")
        + " wait for your decision; none lands until you accept it"
        + (f" ({reshaped})" if reshaped else "") + ":"
    ]
    lines += [
        f"  #{item['id']} {item['kind']} {label(item)} — `{ACCEPT_VERB} {item['id']}`"
        for item in pending[:LISTED_MAX]
    ]
    if len(pending) > LISTED_MAX:
        lines.append(f"  +{len(pending) - LISTED_MAX} more: "
                     f"`gaia contract proposals list --contract-id {contract_id}`")
    lines.append(
        f"all of them: `{ACCEPT_VERB} --contract-id {contract_id}`; "
        f"drop one: `{DISMISS_VERB} <id> --reason <why>`; "
        f"drop all: `{DISMISS_VERB} --contract-id {contract_id} --reason <why>`"
    )
    return lines


def _refused_line(contract: dict, contract_id: str) -> str:
    """The reasons SubagentStop stamped on the row for entries it did not record."""
    refused = contract.get("update_contracts_refused")
    if not isinstance(refused, list) or not refused:
        return ""
    return (
        f"update_contracts NOT recorded — contract {contract_id}: "
        + "; ".join(str(reason) for reason in refused)
    )


def proposal_notice(
    contract: Any, *, contract_id: Optional[str], dispatch_project: Optional[str],
) -> str:
    """A line per pending proposal with the verbs that decide it, and one for refusals; "" when there is neither."""
    if not isinstance(contract, dict):
        return ""
    contract_id = contract_id or "unknown"
    lines = (
        *_proposal_lines(contract, contract_id, _project_name(dispatch_project)),
        _refused_line(contract, contract_id),
    )
    return "\n".join(line for line in lines if line)


def background_notice(row: dict) -> str:
    """The close's proposal notice under its conclusion line, claimed on the key the result line uses; "" if shown."""
    from gaia.conclusions import claim

    try:
        envelope = json.loads(row.get("raw_handoff_json") or "null")
    except (TypeError, ValueError):
        return ""
    contract_id = str(row.get("contract_id") or "")
    notice = proposal_notice(
        envelope, contract_id=contract_id, dispatch_project=row.get("dispatch_project"))
    if not notice or not claim(str(row.get("session_id") or ""), contract_id, notice):
        return ""
    return notice
