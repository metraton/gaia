"""Signed declarations of a tool's effect or a project's exact command form; the validator reads only a
form declared a read, free while its script seals as declared (:func:`is_declared_read`)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

EFFECTS: Tuple[str, ...] = ("read", "local", "runs-project-code")

# Words the shell hands over unchanged: no quoting, expansion, glob, brace,
# tilde, redirect or operator character can appear in one.
_LITERAL_WORD = re.compile(r"^[A-Za-z0-9_./:@%+,=-]+$")


class DeclarationRefused(ValueError):
    """A declaration the channel does not accept, with the reason to show."""


def literal_form(command: str) -> Optional[Tuple[str, ...]]:
    """The words of *command* when each is a literal and the first names a program; None otherwise."""
    words = tuple((command or "").split())
    if not words or "=" in words[0] or words[0].startswith("-"):
        return None
    if not all(_LITERAL_WORD.match(word) for word in words):
        return None
    return words


def script_seals(command: str, cwd: str) -> Optional[List[dict]]:
    """How the script *command* runs and the local files it names seal now, resolved from *cwd*; None for any other command."""
    from gaia.approvals.command_set import CommandSetValidationError, _file_seal, _hooks_importable

    _hooks_importable()
    from modules.security.execution_scan import script_files

    files = script_files(command, cwd)
    if not files:
        return None
    try:
        return [_file_seal(path) for path in files]
    except (CommandSetValidationError, OSError):
        return None


def _refuse_dispatched_caller() -> None:
    if os.environ.get("GAIA_DISPATCH_AGENT"):
        raise DeclarationRefused(
            "a subagent never writes a declaration; propose it in your contract and the user "
            "signs `gaia memory declare` from the main session"
        )


def _effect(effect: Optional[str]) -> Optional[str]:
    if effect is not None and effect not in EFFECTS:
        raise DeclarationRefused(f"effect must be one of {', '.join(EFFECTS)}")
    return effect


def declare_tool_effect(binary: str, effect: Optional[str], db_path: Optional[Path] = None) -> int:
    """Set (or, with None, withdraw) the effect of the user's live tool rows for *binary*; returns the rows changed."""
    _refuse_dispatched_caller()
    effect = _effect(effect)
    from gaia.store.writer import _connect

    con = _connect(db_path)
    try:
        with con:
            changed = con.execute(
                "UPDATE memory SET effect = ? WHERE owner_level = 'user' AND kind = 'tool' "
                "AND binary = ? AND deleted_at IS NULL",
                (effect, binary),
            ).rowcount
    finally:
        con.close()
    if not changed:
        raise DeclarationRefused(
            f"no live tool row names {binary!r}; add it first with "
            f"`gaia memory add --type=user --kind=tool --binary={binary}`"
        )
    return changed


def declare_command(
    workspace: str, project: str, command: str, effect: Optional[str], db_path: Optional[Path] = None,
) -> str:
    """Declare (or, with None, withdraw) *command* as a form of *project* with *effect*, sealing its script from the project's root."""
    _refuse_dispatched_caller()
    effect = _effect(effect)
    words = literal_form(command)
    if words is None:
        raise DeclarationRefused(
            "a declared command is literal words only: no quote, variable, glob, brace, tilde, "
            "redirect or operator, and it starts with the program"
        )
    form = " ".join(words)
    from gaia.store.writer import _connect, _now_iso

    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT path FROM projects WHERE workspace = ? AND name = ? AND status = 'active'",
            (workspace, project),
        ).fetchone()
        if row is None:
            raise DeclarationRefused(f"no active project {project!r} in workspace {workspace!r}")
        seals = script_seals(form, row[0]) if effect and row[0] else None
        if effect == "read" and seals is None:
            raise DeclarationRefused(
                "a read declaration binds the script the form runs; this form runs no script file "
                "Gaia can read and seal from the project's root"
            )
        with con:
            if effect is None:
                con.execute(
                    "DELETE FROM command_declarations WHERE workspace = ? AND project = ? AND command = ?",
                    (workspace, project, form),
                )
            else:
                con.execute(
                    "INSERT INTO command_declarations (workspace, project, command, effect, declared_at, files) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(workspace, project, command) "
                    "DO UPDATE SET effect = excluded.effect, declared_at = excluded.declared_at, "
                    "files = excluded.files",
                    (workspace, project, form, effect, _now_iso(), None if seals is None else json.dumps(seals)),
                )
    finally:
        con.close()
    return form


def tool_effects(db_path: Optional[Path] = None) -> Dict[str, str]:
    """``{binary: effect}`` over the user's live declared tools that replace no CLI; ``{}`` when the read fails."""
    try:
        from gaia.store.reader import _ro_connect, not_superseded

        con = _ro_connect(db_path)
    except Exception:
        return {}
    try:
        rows = con.execute(
            "SELECT m.binary, m.effect FROM memory m WHERE m.owner_level = 'user' AND m.kind = 'tool' "
            "AND m.effect IS NOT NULL AND m.replaces IS NULL AND m.deleted_at IS NULL "
            f"AND {not_superseded('m')}"
        ).fetchall()
        return {binary: effect for binary, effect in rows}
    except Exception:
        return {}
    finally:
        con.close()


def project_commands(
    cwd: Optional[str], db_path: Optional[Path] = None,
) -> Dict[Tuple[str, ...], Tuple[str, Optional[str]]]:
    """``{words: (effect, files JSON)}`` declared by the active project holding *cwd*; ``{}`` with no such project or a failed read."""
    if not cwd:
        return {}
    try:
        from gaia.store.reader import _ro_connect

        here = Path(cwd).resolve()
        con = _ro_connect(db_path)
    except Exception:
        return {}
    try:
        rows = con.execute(
            "SELECT workspace, name, path FROM projects WHERE status = 'active' AND path IS NOT NULL"
        ).fetchall()
        holding = [(Path(r[2]).resolve(), r) for r in rows]
        holding = [(root, r) for root, r in holding if here == root or root in here.parents]
        if not holding:
            return {}
        workspace, name, _ = max(holding, key=lambda pair: len(pair[0].parts))[1]
        declared = con.execute(
            "SELECT command, effect, files FROM command_declarations WHERE workspace = ? AND project = ?",
            (workspace, name),
        ).fetchall()
        return {tuple(command.split()): (effect, files) for command, effect, files in declared}
    except Exception:
        return {}
    finally:
        con.close()


def is_declared_read(command: str, cwd: Optional[str], db_path: Optional[Path] = None) -> bool:
    """True when *command* is a form the project holding *cwd* declared a read and its files seal as declared."""
    words = literal_form(command)
    if words is None or not cwd:
        return False
    effect, files = project_commands(cwd, db_path).get(words, (None, None))
    if effect != "read" or not files:
        return False
    try:
        return script_seals(" ".join(words), cwd) == json.loads(files)
    except Exception:
        return False
