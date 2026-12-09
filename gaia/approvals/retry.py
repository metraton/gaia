"""When a signed command may run again under the signature it already used: never after a success."""

from __future__ import annotations

import shlex
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from gaia.store.writer import APPROVAL_WINDOW_MINUTES, _plan_grant_is_live

RETRY_WINDOW_MINUTES = APPROVAL_WINDOW_MINUTES
_STAMP = "%Y-%m-%dT%H:%M:%SZ"

_ONE_CALL_FORGE_ACTIONS = frozenset({
    ("pr", "merge"), ("pr", "close"), ("pr", "reopen"), ("pr", "ready"), ("pr", "comment"),
    ("issue", "close"), ("issue", "reopen"), ("issue", "comment"),
    ("workflow", "run"), ("run", "rerun"), ("run", "cancel"),
})
_SECOND_EFFECT_FLAGS = frozenset({"-d", "--delete-branch"})
_ONE_REF_PUSH_FLAGS = frozenset({
    "-u", "--set-upstream", "-f", "--force", "--force-with-lease", "--atomic",
    "--no-verify", "-q", "--quiet", "-d", "--delete",
})


def _words(command: str) -> Optional[list[str]]:
    from gaia.approvals.command_set import pipe_stages, split_assignment_prefix

    if len(pipe_stages(command)) > 1:
        return None
    try:
        return shlex.split(split_assignment_prefix(command)[1])
    except ValueError:
        return None


def _past_folder_option(words: list[str]) -> list[str]:
    return words[2:] if len(words) > 2 and words[0] == "-C" else words


def _one_ref_push(args: list[str]) -> bool:
    flags = [arg for arg in args if arg.startswith("-")]
    operands = [arg for arg in args if not arg.startswith("-")]
    known = all(flag.split("=", 1)[0] in _ONE_REF_PUSH_FLAGS for flag in flags)
    return known and len(operands) == 2


def _one_forge_call(args: list[str]) -> bool:
    operands = [arg for arg in args if not arg.startswith("-")]
    return (
        tuple(operands[:2]) in _ONE_CALL_FORGE_ACTIONS
        and not any(arg.split("=", 1)[0] in _SECOND_EFFECT_FLAGS for arg in args)
    )


def failure_proves_no_effect(command: str) -> bool:
    """Whether a non-zero exit of ``command`` proves nothing landed: only one ``git push`` of one ref, or one forge API call."""
    from gaia.approvals.core import _ensure_hooks_importable

    _ensure_hooks_importable()
    from modules.security.cli_aliases import is_cli

    words = _words(command)
    if not words:
        return False
    program = words[0].rsplit("/", 1)[-1]
    args = _past_folder_option(words[1:])
    if is_cli(program, "git"):
        return bool(args) and args[0] == "push" and _one_ref_push(args[1:])
    if is_cli(program, "gh"):
        return _one_forge_call(args)
    return False


def _parse(stamp: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.strptime(stamp or "", _STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def retry_deadline(grant: Mapping[str, Any]) -> Optional[str]:
    """The last moment a retry may reopen ``grant``: its own deadline, or the approval window plus :data:`RETRY_WINDOW_MINUTES` after it began, whichever is later."""
    created = _parse(grant.get("created_at"))
    if created is None:
        return None
    bound = created + timedelta(minutes=APPROVAL_WINDOW_MINUTES + RETRY_WINDOW_MINUTES)
    deadline = _parse(grant.get("expires_at"))
    return max(bound, deadline).strftime(_STAMP) if deadline else bound.strftime(_STAMP)


def retry_reason(
    grant: Mapping[str, Any], item: Mapping[str, Any], *, now_iso: str,
) -> Optional[str]:
    """Why the item at the grant's next index may run again (``failed`` or ``never_ran``), else ``None``."""
    status = grant.get("status")
    if status not in ("FAILED", "EXPIRED", "PENDING") or grant.get("reservation_tool_use_id"):
        return None
    deadline = retry_deadline(grant)
    if deadline is None or deadline <= now_iso:
        return None
    index = int(grant.get("next_index") or 0)
    if grant.get("failed_index") is not None and int(grant["failed_index"]) == index:
        return "failed" if failure_proves_no_effect(item.get("command") or "") else None
    if status == "FAILED" or _plan_grant_is_live(dict(grant), now_iso):
        return None
    return "never_ran"
