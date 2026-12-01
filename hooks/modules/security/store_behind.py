"""What a grant lookup that raised tells the caller when gaia.db is older than this code.

A lookup that cannot read the grant tables finds no grant, so skipping it only
ever asks for more consent: the command that migrates the store goes on to its
ordinary signature, and every other T3 is refused naming the gap and the
migration that closes it. Neither path runs a command unsigned.
"""

from __future__ import annotations

from typing import Optional, Tuple

from ..tools.shell_parser import parse_command, shell_split
from .gaia_cli_invocation import gaia_cli_argvs

STORE_BEHIND_RULE = "floor.store-behind"
APPROVAL_STORE_RULE = "floor.approval-store"


def migrates_the_store(command: str) -> bool:
    """True when *command* is one Gaia CLI call that migrates gaia.db: ``install``, ``update`` or ``migrate apply``."""
    components = parse_command(command)
    if len(components) != 1:
        return False
    try:
        argvs = gaia_cli_argvs(shell_split(components[0]))
    except ValueError:
        return False
    return len(argvs) == 1 and (argvs[0][:1] in (["install"], ["update"]) or argvs[0][:2] == ["migrate", "apply"])


def lookup_refusal(command: str, error: Exception) -> Optional[Tuple[str, str]]:
    """``(reason, rule)`` refusing *command* after its grant lookup raised *error*; None lets a store-migrating command go on to its signature."""
    from gaia.paths import db_path
    from gaia.store.writer import schema_behind_message

    gap = schema_behind_message(db_path())
    if gap is None:
        return f"COMMAND_SET persistence failed closed: {error}", APPROVAL_STORE_RULE
    if migrates_the_store(command):
        return None
    return (
        f"{gap} The grant lookup cannot read it, so nothing was requested for this command; "
        f"run it again once the store is migrated.",
        STORE_BEHIND_RULE,
    )
