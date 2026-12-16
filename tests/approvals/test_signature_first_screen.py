"""Claude Code's signature question opens on a first screen Gaia computes (plan 104, task 11, AC-5).

The question carries who asks, the requester's Detail and what will happen, one
line per effect, most severe first. The Approve preview holds each step's effect
and exact bytes, the Details preview the set explained with its short id, and
the Reject preview says nothing runs.
"""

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
    approval_id = _request_p7251()
    verdict = json.loads(store.get_by_id(approval_id)["payload_json"])["items"][0]["verdict"]
    assert verdict["rule"] == "sign.destroys" and verdict["undoable"] is False

    [surface] = core.question_batch([approval_id])
    [question] = surface.questions

    assert question["question"].split("\n") == [
        "Approval request · gaia-operator · 1 command",
        "",
        "Detail: Delete 76 host transcript folders of the identity-eval run workspaces",
        "",
        "What will happen:",
        "✖ Deletes 76 folders in /home/user/.claude/projects  (cannot be undone)",
    ]
    assert command not in question["question"] and "P-" not in question["question"]
    approve, reject, details = question["options"]
    assert approve["preview"] == (
        "Step 1: ✖ Deletes 76 folders in /home/user/.claude/projects  (cannot be undone)"
        f"\n\n`{command}`"
    )
    assert reject["preview"] == "Nothing runs."
    assert details["preview"].split("\n\n") == [
        "Why: not declared",
        f"What it touches: {P7251['payload']['shared_state']}",
        "If it fails midway: not declared; do not assume a failure leaves nothing behind",
        f"How to undo: {P7251['payload']['rollback_hint']}",
        f"How to check: {P7251['payload']['verification']}",
        f"Reference: {_shown_short_id(approval_id)}",
    ]


def test_details_re_asks_the_first_screen_with_the_set_explained_under_it(db):
    from gaia.approvals import core

    [surface] = core.question_batch([_request_p7251()])
    asked, again = surface.questions[0], surface.details_questions[0]

    assert again["question"] == f"{asked['question']}\n\n{asked['options'][2]['preview']}"
    assert again["options"] == asked["options"] and again["header"] == "Details 1/1"


def _step(command, rule="sign.destroys", verb="rm", target="none", signed=True, cwd="/srv"):
    item = {"command": command, "cwd": cwd}
    if signed:
        item["verdict"] = {"verb": verb, "rule": rule, "target": target, "undoable": False}
    else:
        item["signed"] = False
    return item


FIVE_STEPS = [
    _step("mkdir /srv/probe/a /srv/probe/b", signed=False),
    _step("git push origin main", rule="sign.lands", verb="push", target="main (branch)"),
    _step("rm -r /srv/probe/a /srv/probe/b"),
    _step("gaia migrate apply --consent-chain v77..v78", rule="sign.lands", verb="migrate"),
    _step("git -C /srv status", signed=False),
]


def test_a_five_step_set_lists_its_effects_most_severe_first():
    from gaia.approvals import surface

    payload = {"what": "Preparar y publicar la sonda", "requested_by": {"agent_id": "developer"},
               "items": FIVE_STEPS, "on_failure": "Lo hecho queda; se reintenta desde el paso fallido."}
    rendered = surface.render_signature(payload, "P-" + "e" * 32, 1, 1)
    question = rendered.questions[0]

    assert question["question"].split("\n") == [
        "Approval request · developer · 5 commands",
        "",
        "Detail: Preparar y publicar la sonda",
        "",
        "What will happen:",
        "✖ Deletes 2 folders in /srv/probe  (cannot be undone)",
        "↑ Publishes to origin/main  (protected branch)",
        "⚠ Migrates the Gaia database v77 → v78  (restore from backup only)",
        "+ Creates 2 folders in /srv/probe  (no risk)",
        "· Runs 1 local step  (no risk)",
    ]
    assert question["options"][0]["description"] == "Authorizes exactly these 5 commands"
    preview = question["options"][0]["preview"].split("\n\n")
    assert preview[:4] == [
        "Step 1: + Creates 2 folders in /srv/probe  (no risk)", "`mkdir /srv/probe/a /srv/probe/b`",
        "Step 2: ↑ Publishes to origin/main  (protected branch)", "`git push origin main`",
    ]
    assert "If it fails midway: Lo hecho queda; se reintenta desde el paso fallido." in (
        question["options"][2]["preview"].split("\n\n"))


def test_the_first_screen_keeps_its_size_however_long_the_step_is():
    from gaia.approvals import surface

    payload = {"what": "Clean", "requested_by": {"agent_id": "developer"}}
    texts = [
        surface.render_signature({**payload, "items": [_step(command)]}, "P-" + "b" * 32, 1, 1)
        .questions[0]["question"]
        for command in (
            "rm -r /srv/build/a /srv/build/b",
            "rm -r " + " ".join(f"/srv/build/part-{n}" for n in range(500)),
        )
    ]

    assert texts[0].split("\n")[-1] == "✖ Deletes 2 folders in /srv/build  (cannot be undone)"
    assert texts[1].split("\n")[-1] == "✖ Deletes 500 folders in /srv/build  (cannot be undone)"


def test_a_destructive_step_is_never_hidden_among_harmless_ones():
    from gaia.approvals.effects import effect_lines

    steps = [_step("git -C /srv status", signed=False)] * 6 + [_step("rm /srv/notes.txt")]

    assert effect_lines(steps)[0] == "✖ Deletes 1 file in /srv  (cannot be undone)"


def test_a_line_on_the_folder_of_the_line_above_says_there():
    from gaia.approvals.effects import effect_lines

    steps = [_step("rm -r /srv/p/a"), _step("mkdir /srv/p/a", rule="sign.lands", verb="mkdir")]

    assert effect_lines(steps) == [
        "✖ Deletes 1 folder in /srv/p  (cannot be undone)",
        "+ Creates 1 folder there  (Gaia cannot undo it)",
    ]


@pytest.mark.parametrize("item, line", [
    (_step("gh pr comment 7 --body x", rule="sign.speaks", verb="comment"),
     "↑ Sends with gh  (Gaia cannot undo it)"),
    (_step("python3 deploy.py", rule="sign.foreign-code", verb="script-file"),
     "⚠ Runs code with python3  (Gaia cannot undo it)"),
    (_step("kubectl apply -f x.yaml", rule="sign.lands", verb="apply", target="prod (context)"),
     "↑ Publishes on prod (context)  (Gaia cannot undo it)"),
    (_step("mv /srv/a.txt /srv/b.txt", rule="sign.lands", verb="move"),
     "⚠ Moves 1 path to /srv/b.txt  (Gaia cannot undo it)"),
    ({"command": "rm -r /srv/x", "cwd": "/srv"}, "⚠ Runs an unjudged step with rm  (verdict not sealed)"),
])
def test_each_effect_is_named_in_words(item, line):
    from gaia.approvals.effects import effect_line

    assert effect_line(item) == line


@pytest.mark.parametrize("commands, preview", [
    (["rm -r /a/*_b_*"], "`rm -r /a/*_b_*`"),
    (["echo `id` x"], "``echo `id` x``"),
    (["`id`"], "`` `id` ``"),
    ([" a "], "`  a  `"),
    (["cat <<'E'\nx\nE"], "```\ncat <<'E'\nx\nE\n```"),
])
def test_the_preview_keeps_each_step_s_bytes_literal(commands, preview):
    from gaia.approvals import surface

    [item] = [{"command": command, "cwd": "/srv"} for command in commands]
    assert surface.approve_preview([item]).split("\n\n", 1)[1] == preview


def test_the_requester_words_are_labelled_and_per_command_phrases_stay_out_of_the_question():
    from gaia.approvals import surface

    payload = {"what": "Clean the build folders", "requested_by": {"agent_id": "developer"},
               "rationale": "The disk is full.", "rollback_hint": "Rebuild with make.",
               "items": [{**_step("rm -r /srv/build/a"), "does": "Deletes the build folder."}]}

    rendered = surface.render_signature(payload, "P-" + "d" * 32, 1, 1)
    first, body = rendered.questions[0]["question"], rendered.questions[0]["options"][2]["preview"]

    assert "Detail: Clean the build folders" in first.split("\n")
    assert "Deletes the build folder." not in first + body
    assert body.split("\n\n")[0] == "Why: The disk is full."
    assert "How to undo: Rebuild with make." in body.split("\n\n")
    assert body.split("\n\n")[-1] == "Reference: P-dddddddd"
