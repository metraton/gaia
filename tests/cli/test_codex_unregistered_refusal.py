"""A gaia write from a Codex shell whose session Gaia never registered is refused naming the trust step (D399)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_REFUSAL = "this Codex session never registered with Gaia"


def _gaia(tmp_path: Path, *argv: str, session: str | None = "019b-codex-session", host: str | None = None):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    if host is not None:
        (data / "session_registry.json").write_text(json.dumps(
            {"sessions": {"019b-codex-session": {"started_at": "2026-12-21T00:00:00+00:00", "host": host,
                                                  "is_headless": True, "last_heartbeat": 0}}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GAIA_", "CLAUDE", "CODEX"))}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), GAIA_DATA_DIR=str(data), EDITOR="false", VISUAL="false",
               GAIA_DB=str(data / "gaia.db"))
    if session:
        env["CODEX_SESSION_ID"] = session
    return subprocess.run([sys.executable, str(_REPO / "bin" / "gaia"), *argv], capture_output=True, text=True,
                          timeout=120, env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("host", [None, "claude-code"], ids=["no-row", "row-of-another-host"])
def test_a_write_from_an_unregistered_codex_session_is_refused_naming_the_trust_step(tmp_path, host):
    run = _gaia(tmp_path, "task", "set-status", "--caller", "main", host=host)

    assert run.returncode == 2
    assert f"gaia: {_REFUSAL} (its hooks did not run), so 'gaia task set-status' did not run." in run.stderr
    assert "Trust this folder's project and hooks in Codex, then start a new session." in run.stderr
    assert not (tmp_path / "data" / "gaia.db").exists()


def test_a_read_from_an_unregistered_codex_session_still_runs(tmp_path):
    run = _gaia(tmp_path, "brief", "list")

    assert _REFUSAL not in run.stderr


@pytest.mark.parametrize("session,host", [("019b-codex-session", "codex"), (None, None)],
                         ids=["registered-codex-session", "no-codex-session"])
def test_a_registered_or_non_codex_shell_is_not_refused(tmp_path, session, host):
    write = _gaia(tmp_path, "task", "set-status", "--caller", "main", session=session, host=host)

    assert _REFUSAL not in write.stderr
