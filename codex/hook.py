"""One process per Codex event. Persist correlation only, never authorization."""

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT)]


def dispatch(adapter, event, db):
    from adapters.codex import context, deny
    from adapters.types import HookResponse

    raw = event.payload
    kind = event.event_type.value
    sid = event.session_id
    turn = raw.get("turn_id", "")
    agent = event.host_agent_id or ""
    call = event.call_id or ""
    outcome = ""
    response = HookResponse({})
    db.execute("""CREATE TABLE IF NOT EXISTS events(
        session TEXT, turn TEXT, agent TEXT, kind TEXT, call TEXT, outcome TEXT)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS calls ON events(session,call,kind)
                  WHERE kind IN ('PreToolUse','PostToolUse')""")
    db.execute("""CREATE TABLE IF NOT EXISTS bindings(
        session TEXT, call TEXT, fingerprint TEXT, PRIMARY KEY(session,call))""")
    fingerprint = hashlib.sha256(
        json.dumps(
            [raw.get(k) for k in ("cwd", "agent_type", "tool_name", "tool_input")],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    db.execute("BEGIN IMMEDIATE")
    if kind == "PreToolUse":
        if db.execute("SELECT 1 FROM events WHERE session=? AND call=? AND kind='PreToolUse'", (sid, call)).fetchone():
            return deny("Duplicate Codex call")
        response = adapter.adapt_pre_tool_use(event)
        outcome = "denied" if adapter.read_permission_decision(response.output) == "deny" else "pending"
        if outcome == "pending":
            db.execute("INSERT INTO bindings VALUES(?,?,?)", (sid, call, fingerprint))
    elif kind == "PostToolUse":
        match = db.execute(
            """SELECT 1 FROM events JOIN bindings USING(session,call)
                              WHERE session=? AND turn=? AND agent=? AND call=? AND fingerprint=?
                              AND kind='PreToolUse' AND outcome='pending'""",
            (sid, turn, agent, call, fingerprint),
        ).fetchone()
        if (
            not match
            or db.execute(
                "SELECT 1 FROM events WHERE session=? AND call=? AND kind='PostToolUse'", (sid, call)
            ).fetchone()
        ):
            return response
        result = adapter.parse_post_tool_use(raw)
        outcome = "unknown" if result is None else ("success" if result.exit_code == 0 else "failed")
        response = adapter.adapt_post_tool_use(event)
        db.execute("DELETE FROM bindings WHERE session=? AND call=?", (sid, call))
    elif kind == "SessionStart":
        response = adapter.format_bootstrap_response(adapter.adapt_session_start(raw))
    elif kind == "SubagentStart":
        response = adapter.format_context_response(adapter.adapt_subagent_start(raw))
    elif kind == "SubagentStop":
        outcome = "paused" if "APPROVAL_REQUEST" in (raw.get("last_assistant_message") or "") else "stopped"
        response = adapter.adapt_subagent_stop(event)
    elif kind not in {"SessionEnd", "UserPromptSubmit", "PreCompact", "PostCompact", "Stop"}:
        raise ValueError("Unsupported event")
    if kind in {"SessionStart", "UserPromptSubmit"}:
        # Restore metadata, never reissue a call or infer a grant from a summary.
        counts = db.execute(
            """SELECT outcome,count(*) FROM events WHERE session=?
                               AND outcome IN ('denied','paused','unknown') GROUP BY outcome""",
            (sid,),
        ).fetchall()
        if counts:
            notice = response.output.get("hookSpecificOutput", {}).get("additionalContext", "")
            response = context(kind, f"{notice} Gaia session history: {dict(counts)}. No permissions restored.")
    if kind == "UserPromptSubmit" and str(raw.get("prompt", "")).strip().casefold() == "prueba gaia":
        from codex.install import demo_config

        config = Path(raw["cwd"]) / ".codex/config.toml"
        if config.is_file() and config.read_bytes() == demo_config():
            outcome = "GAIA-" + secrets.token_hex(4).upper()
            response = context(
                kind,
                (
                    f"Prueba local. Muestra el código de este turno {outcome}. "
                    "Usa la herramienta gaia_preview_approval del servidor gaia con approval_id igual a demo. "
                    "Deja que la persona elija la respuesta en el formulario. Informa el resultado de la herramienta. "
                    "Si falta la herramienta, avisa al usuario. No ejecutes comandos. Esta prueba no da permisos."
                ),
            )
    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (sid, turn, agent, kind, call, outcome))
    return response


def run():
    from adapters.registry import get_adapter

    from gaia.paths import data_dir

    os.environ["GAIA_HOST"] = "codex"
    # Never read another client's grants, or walk upwards to .claude.
    directory = data_dir() / "codex"
    os.environ.update(
        GAIA_DATA_DIR=str(directory),
        GAIA_DB=str(directory / "gaia.db"),
        GAIA_HOOK_STATE_DIR=str(directory),
        CLAUDE_PLUGIN_DATA=str(directory),
    )
    adapter = get_adapter()
    event = adapter.parse_event(sys.stdin.buffer.read().decode("utf-8"))
    os.environ["CLAUDE_SESSION_ID"] = event.session_id
    directory.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(directory / "events.sqlite")) as db, db:
        return dispatch(adapter, event, db).output


if __name__ == "__main__":
    try:
        with contextlib.redirect_stdout(sys.stderr):
            output = run()
    except Exception as error:
        print(f"Gaia hook failed: {type(error).__name__}: {error}", file=sys.stderr)
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "Gaia validation failed",
            }
        }
    print(json.dumps(output))
