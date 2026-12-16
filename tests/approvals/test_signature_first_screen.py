"""Claude Code's signature question opens on a first screen Gaia computes (plan 104, task 11, AC-5)."""

from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from gaia.store import writer

P7251 = json.loads((Path(__file__).parent / "fixtures" / "approval_p7251_payload.json").read_text())
SESSION = "ses-requester"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GAIA_DB", raising=False)
    con = sqlite3.connect(tmp_path / "gaia.db")
    con.executescript(writer._SCHEMA_PATH.read_text())
    con.commit()
    con.close()
    return tmp_path / "gaia.db"


def _request_p7251() -> str:
    """Request P-7251's command and phrases again, so the classifier seals today's verdict on it."""
    from gaia.approvals import core

    payload = P7251["payload"]
    return core.request_command_set(
        [dict(item) for item in payload["items"]],
        what=payload["what"], question=payload["question"], session_id=SESSION,
        agent_id=payload["requested_by"]["agent_id"], rollback=payload["rollback_hint"],
        verification=payload["verification"], shared_state=payload["shared_state"],
        requested_from=payload["requested_from"],
    )


def _shown_short_id(approval_id: str) -> str:
    from bin.cli.approvals import cmd_show_v2

    out = io.StringIO()
    with redirect_stdout(out):
        assert cmd_show_v2(argparse.Namespace(approval_id=approval_id, json=False, consent_surface=False)) == 0
    return re.search(r"Classifier verdict \((P-[0-9a-f]{8})\):", out.getvalue()).group(1)


def test_the_p7251_rm_reopens_on_a_computed_first_screen_of_at_most_twelve_lines(db):
    from gaia.approvals import core, store

    command = P7251["payload"]["items"][0]["command"]
    assert len(command.split()) == 78
    approval_id = _request_p7251()
    verdict = json.loads(store.get_by_id(approval_id)["payload_json"])["items"][0]["verdict"]
    assert verdict["rule"] == "sign.destroys" and verdict["undoable"] is False

    [surface] = core.question_batch([approval_id])
    [question] = surface.questions
    lines = question["question"].split("\n")

    assert len(lines) <= 12, question["question"]
    assert lines[0] == f"Signature 1/1 · {_shown_short_id(approval_id)}: gaia-operator requests 1 command"
    assert lines[1] == "Requester says: Delete 76 host transcript folders of the identity-eval run workspaces"
    assert lines[3] == f"1. {verdict['verb']}: destroys data · undoable: no · target: {verdict['target']}"
    assert lines[4].startswith(
        "   rm -r · 76 operands in /home/user/.claude/projects · first: -var-tmp-gaia-identity-"
    )
    assert "P1-1-ws · last: " in lines[4] and lines[4].endswith("SMOKE-1-ws")
    assert lines[-1] == "Exact bytes: the Approve preview, and Details."
    assert command not in question["question"]


def test_the_exact_bytes_are_the_approve_preview_and_details_holds_them(db):
    from gaia.approvals import core

    command = P7251["payload"]["items"][0]["command"]
    [surface] = core.question_batch([_request_p7251()])

    for asked in (surface.questions[0], surface.details_questions[0]):
        approve, reject, details = asked["options"]
        assert approve["preview"] == f"`{command}`"
        assert "preview" not in reject and "preview" not in details
    assert f"\n1. {command}\n" in surface.details_questions[0]["question"]


@pytest.mark.parametrize("commands, preview", [
    (["rm -r /a/*_b_*"], "`rm -r /a/*_b_*`"),
    (["echo `id` x"], "``echo `id` x``"),
    (["`id`", " a "], "1. `` `id` ``\n2. `  a  `"),
    (["mkdir /p", "cat <<'E'\nx\nE", "rm -r /p"],
     "1. `mkdir /p`\n2.\n```\ncat <<'E'\nx\nE\n```\n3. `rm -r /p`"),
])
def test_the_preview_puts_each_step_on_its_own_wrapping_line_with_its_bytes_literal(commands, preview):
    from gaia.approvals import surface

    assert surface.exact_preview([{"command": command} for command in commands]) == preview


def test_a_row_sealed_before_verdicts_says_its_verdict_is_not_sealed():
    from gaia.approvals import surface

    rendered = surface.render_signature(P7251["payload"], P7251["approval_id"], 1, 1)
    lines = rendered.questions[0]["question"].split("\n")

    assert len(lines) <= 12
    assert lines[0] == "Signature 1/1 · P-7251c163: gaia-operator requests 1 command"
    assert lines[3] == "1. verdict not sealed: verb, effect, target and undo unknown"


def _payload(command: str, verdict=None):
    item = {"command": command, "cwd": "/srv", "verdict": verdict or {
        "verb": "rm", "rule": "sign.destroys", "target": "none", "undoable": False,
    }}
    return {"what": "Clean the build folders", "requested_by": {"agent_id": "developer"}, "items": [item]}


def test_the_first_screen_keeps_its_size_however_long_the_step_is():
    from gaia.approvals import surface

    short = "rm -r /srv/build/a /srv/build/b"
    long = "rm -r " + " ".join(f"/srv/build/part-{n}" for n in range(500))

    texts = [
        surface.render_signature(_payload(command), "P-" + "b" * 32, 1, 1).questions[0]["question"]
        for command in (short, long)
    ]

    assert texts[0].split("\n")[4] == f"   {short}"
    assert texts[1].split("\n")[4] == (
        "   rm -r · 500 operands in /srv/build · first: part-0 · last: part-499"
    )
    assert len(texts[0].split("\n")) == len(texts[1].split("\n"))


@pytest.mark.parametrize("rule, words", [
    ("sign.lands", "changes shared or protected state"),
    ("sign.speaks", "sends something in your name"),
    ("sign.foreign-code", "runs code from outside the project"),
    ("unknown.dynamic-span", "effect could not be fully determined"),
])
def test_each_effect_is_named_in_words(rule, words):
    from gaia.approvals import surface

    verdict = {"verb": "push", "rule": rule, "target": "main (branch)", "undoable": False}
    text = surface.render_signature(_payload("git push origin main", verdict), "P-" + "c" * 32, 1, 1)

    assert text.questions[0]["question"].split("\n")[3] == (
        f"1. push: {words} · undoable: no · target: main (branch)"
    )


def test_the_requester_words_are_labelled_as_the_requester_s():
    from gaia.approvals import surface

    payload = {**_payload("rm -r /srv/build/a"), "rollback_hint": "Rebuild with make."}
    payload["items"][0].update(does="Deletes the build folder.", impact="Next build is slower.")

    rendered = surface.render_signature(payload, "P-" + "d" * 32, 1, 1)
    first, details = rendered.questions[0]["question"], rendered.details_questions[0]["question"]

    assert "Requester says: Clean the build folders" in first.split("\n")
    assert "Deletes the build folder." not in first and "Rebuild with make." not in first
    assert "   Requester says it does: Deletes the build folder." in details.split("\n")
    assert "   Requester says its impact: Next build is slower." in details.split("\n")
    assert "Requester's undo: Rebuild with make." in details.split("\n")
