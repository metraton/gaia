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


def _lands(command, verb, rule="sign.lands", target="none", cwd="/srv"):
    return _step(command, rule=rule, verb=verb, target=target, cwd=cwd)


@pytest.mark.parametrize("item, line", [
    (_step("gh pr comment 7 --body x", rule="sign.speaks", verb="comment"),
     "↑ Comments on pull request #7  (Gaia cannot undo it)"),
    (_step("gh pr merge 41 --squash", rule="sign.lands", verb="merge"), "↑ Merges pull request #41  (Gaia cannot undo it)"),
    (_step("gh pr close 44 --repo o/r", rule="sign.lands", verb="close"),
     "⚠ Closes pull request #44 in o/r  (Gaia cannot undo it)"),
    (_step("gh release create v1.4.0 --generate-notes", rule="sign.lands", verb="create"),
     "↑ Publishes release v1.4.0  (Gaia cannot undo it)"),
    (_step("gh workflow run deploy.yml", rule="sign.lands", verb="run"), "⚠ Runs workflow deploy.yml  (Gaia cannot undo it)"),
    (_step("python3 deploy.py", rule="sign.foreign-code", verb="script-file"),
     "⚠ Runs code with python3 (deploy.py)  (Gaia cannot undo it)"),
    (_step("kubectl apply -f x.yaml", rule="sign.lands", verb="apply", target="prod (context)"),
     "↑ Publishes on prod (context) with kubectl (apply)  (Gaia cannot undo it)"),
    (_step("kubectl delete pod web-1", rule="sign.destroys", verb="delete", target="could not be determined"),
     "✖ Deletes with kubectl (delete pod web-1)  (target unknown, cannot be undone)"),
    (_step("mv /srv/a.txt /srv/b.txt", rule="sign.lands", verb="move"),
     "⚠ Moves 1 path to /srv/b.txt  (Gaia cannot undo it)"),
    ({"command": "rm -r /srv/x", "cwd": "/srv"}, "⚠ Runs an unjudged step with rm  (verdict not sealed)"),
])
def test_each_effect_is_named_in_words(item, line):
    from gaia.approvals.effects import effect_line

    assert effect_line(item) == line


@pytest.mark.parametrize("item, line", [
    (_lands("git -C /srv/repo tag -d probe-tag", "tag"), "✖ Deletes tag probe-tag in /srv/repo  (cannot be undone)"),
    (_lands("git -C /srv/repo tag -f v1", "tag"), "⚠ Repoints tag v1 in /srv/repo  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo branch -D probe-branch", "branch"),
     "✖ Deletes branch probe-branch in /srv/repo  (cannot be undone)"),
    (_lands("git -C /srv/repo branch -M old new", "branch"),
     "⚠ Renames branch old to new in /srv/repo  (overwrites an existing branch, Gaia cannot undo it)"),
    (_lands("git -C /srv/repo push origin --delete feat", "push"),
     "✖ Deletes remote branch origin/feat  (cannot be undone)"),
    (_lands("git -C /srv/repo push origin :feat", "push"), "✖ Deletes remote branch origin/feat  (cannot be undone)"),
    (_lands("git -C /srv/repo push --force origin feat", "push", rule="sign.destroys"),
     "✖ Overwrites remote branch origin/feat  (force push, cannot be undone)"),
    (_lands("git -C /srv/repo push origin HEAD:release", "push"),
     "↑ Publishes to origin/release  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo push --tags origin", "push"), "↑ Publishes every tag to origin  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo reset --hard HEAD~2", "reset", rule="sign.destroys"),
     "✖ Discards uncommitted changes in /srv/repo and moves the branch to HEAD~2  (cannot be undone)"),
    (_lands("git -C /srv/repo checkout -B main origin/main", "checkout"),
     "⚠ Resets branch main to origin/main in /srv/repo  (commits only it held are left behind, Gaia cannot undo it)"),
    (_lands("git -C /srv/repo checkout -f main", "checkout"),
     "✖ Discards uncommitted changes in /srv/repo and checks out main  (cannot be undone)"),
    (_lands("git -C /srv/repo clean -fdx", "clean", rule="sign.destroys"),
     "✖ Deletes untracked and ignored files and folders in /srv/repo  (count unknown, cannot be undone)"),
    (_lands("git -C /srv/repo stash drop", "drop"), "✖ Deletes stash stash@{0} in /srv/repo  (cannot be undone)"),
    (_lands("git -C /srv/repo stash clear", "clear"),
     "✖ Deletes every stash in /srv/repo  (count unknown, cannot be undone)"),
    (_lands("git -C /srv/repo worktree remove --force /srv/wt", "remove"),
     "✖ Deletes worktree /srv/wt  (its uncommitted work is lost, cannot be undone)"),
    (_lands("git -C /srv/repo remote set-url origin git@host:o/r.git", "set-url"),
     "⚠ Points remote origin at git@host:o/r.git in /srv/repo  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo rebase main", "rebase"),
     "⚠ Rewrites the history of the checked-out branch onto main in /srv/repo  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo merge -s ours feat", "merge"),
     "⚠ Merges feat into the checked-out branch in /srv/repo  (Gaia cannot undo it)"),
    (_lands("git -C /srv/repo gc --prune=now", "prune", rule="sign.destroys"),
     "✖ Deletes with git (gc) in /srv/repo  (cannot be undone)"),
])
def test_a_git_step_names_its_verb_on_its_ref(item, line):
    from gaia.approvals.effects import effect_line

    assert effect_line(item) == line


@pytest.mark.parametrize("item, line", [
    (_step("rm -r /srv/p/setA-*"), "✖ Deletes everything matching setA-* in /srv/p  (cannot be undone)"),
    (_step("rm /srv/logs/*.log"), "✖ Deletes files matching *.log in /srv/logs  (cannot be undone)"),
    (_step("rmdir /srv/p/a /srv/p/b", verb="rmdir"), "✖ Deletes 2 folders in /srv/p  (cannot be undone)"),
    (_step("find /srv/p/setA-3 -delete", verb="find"), "✖ Deletes 1 folder in /srv/p  (cannot be undone)"),
    (_step("find /srv/app -name '*.pyc' -delete", verb="find"),
     "✖ Deletes everything matching -name '*.pyc' under /srv/app  (count unknown, cannot be undone)"),
    (_step("find /srv/tmp -type f -mtime +7 -exec rm {} +", verb="find"),
     "✖ Deletes files matching -mtime +7 under /srv/tmp  (count unknown, cannot be undone)"),
    (_lands("cp -r /srv/a /srv/b", "cp"), "⚠ Copies 1 path to /srv/b  (Gaia cannot undo it)"),
    (_lands("mv /srv/in/*.csv /srv/done", "mv"), "⚠ Moves everything matching *.csv to /srv/done  (Gaia cannot undo it)"),
])
def test_a_file_step_says_what_it_removes_where_and_how_many_or_which_pattern(item, line):
    from gaia.approvals.effects import effect_line

    assert effect_line(item) == line


@pytest.mark.parametrize("item, line", [
    (_lands("npm install left-pad lodash", "install", cwd="/srv/app"),
     "+ Installs packages left-pad, lodash in /srv/app with npm  (Gaia cannot undo it)"),
    (_lands("npm install -g typescript", "install", cwd="/srv/app"),
     "+ Installs package typescript globally with npm  (Gaia cannot undo it)"),
    (_lands("npm ci", "install", cwd="/srv/app"), "+ Installs the dependencies of /srv/app with npm  (Gaia cannot undo it)"),
    (_lands("pnpm remove zod", "remove", cwd="/srv/app"),
     "✖ Uninstalls package zod in /srv/app with pnpm  (reinstall to undo)"),
    (_lands("npm publish", "publish", cwd="/srv/app"),
     "↑ Publishes the package in /srv/app to the npm registry  (Gaia cannot undo it)"),
    (_lands("pip install requests", "install"), "+ Installs package requests with pip  (Gaia cannot undo it)"),
    (_lands("uv add httpx", "add", cwd="/srv/app"), "+ Installs package httpx in /srv/app with uv  (Gaia cannot undo it)"),
    (_lands("/srv/wt/bin/gaia dev --channel plugin --workspace /srv/ws --caller t1", "dev", cwd="/srv/ws"),
     "⚠ Installs Gaia from /srv/wt into /srv/ws  (plugin channel, Gaia cannot undo it)"),
    (_lands("gaia memory add --replace --name atom_x --type atom --kind fact --body y", "add"),
     "⚠ Rewrites memory row atom_x in place  (Gaia cannot undo it)"),
    (_lands("gaia approvals approve P-0123456789abcdef0123456789abcdef", "approve"),
     "⚠ Grants approval P-01234567  (Gaia cannot undo it)"),
    (_lands("gaia worktree prune-branches --repo /srv/repo", "prune-branches"),
     "✖ Deletes every local branch already merged in /srv/repo  (count unknown, cannot be undone)"),
    (_lands("gaia migrate restore", "migrate"), "⚠ Restores the Gaia database from a backup  (Gaia cannot undo it)"),
])
def test_a_package_or_gaia_write_names_what_it_installs_or_rewrites(item, line):
    from gaia.approvals.effects import effect_line

    assert effect_line(item) == line


PROBE = "/srv/scratch/ui-probe2"
LONG = f"{PROBE}/setC-very-long-directory-name-to-exercise-the-wrapping-of-paths-in-the-signature-question-preview"
LONG_SHOWN = "/srv/scratch/…/setC-very-long-directory-name-to…"
REPO = f"{PROBE}/setB-repo"


@pytest.mark.parametrize("steps, lines", [
    ([_step(f"mkdir {PROBE}/setA-1 {PROBE}/setA-2 {PROBE}/setA-3", signed=False),
      _step(f"mkdir {PROBE}/setA-4 {PROBE}/setA-5", signed=False),
      _step(f"rmdir {PROBE}/setA-1 {PROBE}/setA-2", signed=False),
      _step(f"find {PROBE}/setA-3 -delete", verb="find"),
      _step(f"rm -r {PROBE}/setA-*")],
     [f"✖ Deletes 1 folder in {PROBE}  (cannot be undone)",
      "✖ Deletes everything matching setA-* there  (cannot be undone)",
      "✖ Deletes 2 folders there  (no signature needed)",
      "+ Creates 5 folders there  (no risk)"]),
    ([_step(f"mkdir {PROBE}/setB-work", signed=False),
      _step(f"git init {REPO}", signed=False),
      _step(f"git -C {REPO} commit --allow-empty -m probe", signed=False),
      _step(f"git -C {REPO} tag probe-tag", signed=False),
      _step(f"git -C {REPO} branch probe-branch", signed=False),
      _lands(f"git -C {REPO} tag -d probe-tag", "tag"),
      _lands(f"git -C {REPO} branch -D probe-branch", "branch"),
      _step(f"rm -r {PROBE}/setB-*")],
     [f"✖ Deletes tag probe-tag in {REPO}  (cannot be undone)",
      f"✖ Deletes branch probe-branch in {REPO}  (cannot be undone)",
      f"✖ Deletes everything matching setB-* in {PROBE}  (cannot be undone)",
      "+ Creates 1 folder there  (no risk)",
      "· Runs 4 local steps  (no risk)"]),
    ([_step(f"mkdir {LONG}", signed=False),
      _step(f"mkdir {LONG}/folder-one {LONG}/folder-two", signed=False),
      _step(f"mkdir {LONG}/folder-three", signed=False),
      _step(f"mkdir -p {LONG}/nested-a/nested-b/nested-c", signed=False),
      _step(f"mkdir {LONG}/folder-four", signed=False),
      _step(f"rmdir {LONG}/folder-one", signed=False),
      _step(f"rmdir {LONG}/folder-two", signed=False),
      _step(f"find {LONG}/nested-a -delete", verb="find"),
      _step(f"rm -r {LONG}/folder-thre*"),
      _step(f"find {LONG} -delete", verb="find")],
     [f"✖ Deletes 2 folders in {PROBE}  (cannot be undone)",
      f"✖ Deletes everything matching folder-thre* in {LONG_SHOWN}  (cannot be undone)",
      "✖ Deletes 2 folders there  (no signature needed)",
      f"+ Creates 6 folders in {PROBE}  (no risk)"]),
])
def test_the_three_live_probe_sets_name_each_deletion_with_its_object(steps, lines):
    from gaia.approvals.effects import effect_lines

    assert effect_lines(steps) == lines


def test_more_effects_than_the_screen_holds_fold_the_least_severe_into_one_line(monkeypatch):
    from gaia.approvals import form_question, store, surface

    steps = [
        _step("rm -r /srv/a"),
        _lands("git -C /srv/repo tag -d t", "tag"),
        _lands("git -C /srv/repo branch -D b", "branch"),
        _lands("git push origin main", "push", target="main (branch)"),
        _lands("gh pr merge 41", "merge"),
        _lands("gaia migrate apply --consent-chain v1..v2", "migrate"),
        _lands("gh workflow run x.yml", "run"),
        _lands("npm install lodash", "install"),
        _step("git -C /srv status", signed=False),
    ]
    payload = {"what": "Release", "requested_by": {"agent_id": "developer"}, "items": steps}
    lines = surface.render_signature(payload, "P-" + "f" * 32, 1, 1).questions[0]["question"].split("\n")

    assert len(lines) == 12
    assert lines[5] == "✖ Deletes 1 folder in /srv  (cannot be undone)"
    assert lines[-1] == "⚠ 3 more effects, each above its step in the Approve preview"
    monkeypatch.setattr(store, "get_by_id", lambda approval_id: {"payload_json": json.dumps(payload)})
    monkeypatch.setattr(form_question, "MESSAGE_ROWS", 99)
    assert "⚠ 3 more effects, each above its step at the top\n\nWhy: " in form_question.message("P-" + "f" * 32)


def test_the_lines_come_from_the_verdict_the_classifier_seals_today():
    from gaia.approvals.command_set import validate_request_set
    from gaia.approvals.effects import effect_lines

    items = validate_request_set([
        "git -C /srv/repo tag -d probe-tag",
        "git -C /srv/repo branch -D probe-branch",
        "find /srv/p/x -delete",
        "rm -r /srv/p/setA-*",
    ], cwd="/srv", scratch_owner="")

    assert effect_lines(items) == [
        "✖ Deletes tag probe-tag in /srv/repo  (cannot be undone)",
        "✖ Deletes branch probe-branch in /srv/repo  (cannot be undone)",
        "✖ Deletes 1 folder in /srv/p  (cannot be undone)",
        "✖ Deletes everything matching setA-* there  (cannot be undone)",
    ]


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
