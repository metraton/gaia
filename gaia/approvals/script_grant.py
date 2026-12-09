"""Script grants: a signed run of a script file frees later runs of that file, bound to its path and content and those of the local files it names."""

from __future__ import annotations

import os
import re
import shlex
from typing import Any, Iterable, Mapping, Optional

from gaia.approvals.command_set import CommandSetValidationError, _file_seal, _hooks_importable

_SHELL_COMPUTED = re.compile(r"[$`<>|;&(){}*?\[\]~\\!#\n]")
_SCRATCH_REDIRECT = re.compile(r"\s+(?:&>>?|>>?|1>>?)\s*(?P<path>/[^\s$`<>|;&(){}*?\[\]~\\!#]+)(?:\s+2>&1)?\s*$")


def _without_scratch_redirect(command: str) -> str:
    """*command* without a trailing output redirect onto a scratch entry, which writes only the user's local work."""
    found = _SCRATCH_REDIRECT.search(command)
    if found is None:
        return command
    from gaia.paths.resolver import scratch_dir

    scratch = os.path.realpath(str(scratch_dir()))
    target = os.path.realpath(found.group("path"))
    if not target.startswith(scratch + os.sep):
        return command
    return command[:found.start()]


def script_seal(command: str, cwd: str) -> Optional[dict]:
    """What a signature of ``command`` binds when it runs a script file: the code it runs, never its literal arguments or a scratch log."""
    command = _without_scratch_redirect(command)
    if _SHELL_COMPUTED.search(command):
        return None
    _hooks_importable()
    from modules.security.execution_scan import script_files

    files = script_files(command, cwd)
    if not files:
        return None
    entry = files[0]
    words = shlex.split(command)
    position = next(
        (index for index, word in enumerate(words)
         if os.path.realpath(os.path.join(cwd, os.path.expanduser(word))) == entry),
        None,
    )
    if position is None:
        return None
    try:
        seals = [_file_seal(path) for path in files]
    except (CommandSetValidationError, OSError):
        return None
    return {"command": command, "prefix": [*words[:position], entry], "entry": entry, "files": seals}


def record_signed_scripts(
    approval_id: str, items: Iterable[Mapping[str, Any]], *, agent_id: Optional[str],
    session_id: Optional[str], con,
) -> list[str]:
    """Record a script grant for each signed item running a script file still as sealed; one that cannot be sealed asks again."""
    from gaia.store import writer

    recorded = []
    for item in items:
        command, cwd = item.get("command"), item.get("cwd")
        try:
            seal = script_seal(command, cwd) if isinstance(command, str) and cwd else None
        except Exception:
            seal = None
        if seal is None or not _sealed_as_requested(seal, item.get("files") or ()):
            continue
        result = writer.insert_script_grant(approval_id, seal, agent_id=agent_id, session_id=session_id, con=con)
        if result.get("status") == "applied":
            recorded.append(result["approval_id"])
    return recorded


def _sealed_as_requested(seal: Mapping[str, Any], requested: Iterable[Mapping[str, Any]]) -> bool:
    now = {os.path.realpath(entry["path"]): entry for entry in seal["files"]}
    return all(
        now.get(os.path.realpath(entry["path"]), {}).get("sha256") == entry.get("sha256")
        for entry in requested if os.path.realpath(entry["path"]) in now
    )


def signed_script_grant(command: str, cwd: str) -> Optional[str]:
    """The id of a live script grant covering this run of ``command``, else None."""
    from gaia.store import writer

    seal = script_seal(command, cwd)
    return None if seal is None else writer.find_script_grant(seal)
