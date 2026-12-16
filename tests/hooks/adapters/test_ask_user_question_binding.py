"""Claude Code signs on the question Gaia builds, each answer bound to its own signature (plan 76, task 4).

PD4, PD9 and D29: the orchestrator asks AskUserQuestion with the exact object
``gaia approvals question`` prints for 1 to 4 pending signatures, each asking
only its short question. PreToolUse compares that object with the batch Gaia
renders byte for byte, records SHOWN per signature under the call's tool_use_id
and position, and answers ``allow`` whose reason is each signature's block;
no hook answers through ``systemMessage``, which the desktop app does not show.
A question that differs, or a signature without its requester's phrases, is
denied with a reason. PostToolUse maps each chosen label of the SAME
tool_use_id to its own signature: Approve activates with no ID in the label,
Reject rejects, Details asks for that signature again with the Details inside
the question, and free text, a dismissal or no selection decide nothing.

The PostToolUse shape comes from host-produced results in
``fixtures/ask_user_question_post_real.json``.
"""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from gaia.store import writer

REPO = "/tmp/ask-binding-repo"
REQUESTER_SESSION = "ses-requester"
REQUESTER = "gaia-system"
ORCHESTRATOR_SESSION = "ses-orchestrator"
_ROOT = Path(__file__).resolve().parents[3]
REAL = json.loads(
    (Path(__file__).parent / "fixtures" / "ask_user_question_post_real.json").read_text()
)["results"]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GAIA_DB", raising=False)
    con = sqlite3.connect(tmp_path / "gaia.db")
    con.executescript(writer._SCHEMA_PATH.read_text())
    con.commit()
    con.close()
    return tmp_path / "gaia.db"


def _rows(db_path, sql, *args):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def _request(n: int) -> str:
    """Persist one phrased pending request whose question is unique to ``n``."""
    from gaia.approvals import core

    return core.request_command_set(
        [{"command": f"git push origin feat/binding-{n}", "cwd": REPO,
          "does": f"git push: sube la rama {n} al remoto.",
          "impact": "La rama queda visible para todo el equipo."}],
        what=f"Publicar la rama {n} en el remoto.",
        question=f"¿Publico la rama {n}?",
        session_id=REQUESTER_SESSION, agent_id=REQUESTER, rollback="Borrar la rama remota.",
        verification="git ls-remote", shared_state="Sí: la rama remota.",
    )


def _phraseless() -> str:
    """Persist a pending request sealed without a question or item phrases."""
    from gaia.approvals import core, store

    payload = core.seal_request(
        "command_set", [{"command": "git push origin feat/sin-frases", "cwd": REPO}],
        what="Publicar la rama sin frases.",
        session_id=REQUESTER_SESSION, agent_id=REQUESTER, rollback="Borrar la rama remota.",
        verification="git ls-remote", shared_state="Sí: la rama remota.",
    )
    return store.insert_requested(payload, agent_id=REQUESTER, session_id=REQUESTER_SESSION)


def _question_cli(*approval_ids):
    from bin.cli.approvals import cmd_question

    out = io.StringIO()
    with redirect_stdout(out):
        code = cmd_question(argparse.Namespace(approval_ids=list(approval_ids), json=True))
    return code, json.loads(out.getvalue().strip().splitlines()[-1])


def _surfaces(*approval_ids):
    from gaia.approvals import core

    return core.question_batch(list(approval_ids))


def _pre(questions, tool_use_id):
    from adapters.claude_code import ClaudeCodeAdapter
    from adapters.types import HookEvent, HookEventType

    payload = {
        "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
        "session_id": ORCHESTRATOR_SESSION, "tool_use_id": tool_use_id,
        "tool_input": {"questions": questions},
    }
    return ClaudeCodeAdapter().adapt_pre_tool_use(
        HookEvent(event_type=HookEventType.PRE_TOOL_USE, session_id=ORCHESTRATOR_SESSION,
                  payload=payload)
    ).output


def _post(questions, answers, tool_use_id):
    """Deliver the PostToolUse event in the host's shape (tool_response = questions + answers)."""
    from adapters.claude_code import ClaudeCodeAdapter
    from adapters.types import HookEvent, HookEventType

    payload = {
        "hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion",
        "session_id": ORCHESTRATOR_SESSION, "tool_use_id": tool_use_id,
        "tool_input": {"questions": questions},
        "tool_response": {"questions": questions, "answers": answers},
    }
    return ClaudeCodeAdapter().adapt_post_tool_use(
        HookEvent(event_type=HookEventType.POST_TOOL_USE, session_id=ORCHESTRATOR_SESSION,
                  payload=payload)
    ).output


def _status(approval_id):
    from gaia.approvals.store import get_by_id

    return get_by_id(approval_id)["status"]


def _shown(db_path, approval_id):
    return [
        json.loads(row["metadata_json"])
        for row in _rows(db_path, "SELECT metadata_json FROM approval_events "
                                  "WHERE approval_id = ? AND event_type = 'SHOWN'", approval_id)
    ]


def _deny_reason(output):
    specific = output["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    return specific["permissionDecisionReason"]


# --------------------------------------------------------------------------- #
# PreToolUse: shown only when it is the batch Gaia produced
# --------------------------------------------------------------------------- #

def test_question_verb_prints_only_the_ask_user_question_input(db):
    first = _request(1)

    code, out = _question_cli(first)

    assert code == 0
    assert out == {"questions": list(_surfaces(first)[0].questions)}


def _opens_unchanged(output):
    """PreToolUse recorded the question and returned no decision, so it opens as printed (D37)."""
    return output == {}


def test_pre_one_signature_asks_the_short_question_shows_its_block_and_records_shown(db):
    first = _request(1)
    _, asked = _question_cli(first)
    assert asked["questions"][0]["question"] == (
        f"Approval request · {REQUESTER} · 1 command\n\n"
        "Detail: Publicar la rama 1 en el remoto.\n\n"
        "What will happen:\n"
        "↑ Publishes to origin/feat/binding-1  (Gaia cannot undo it)"
    )

    output = _pre(asked["questions"], "toolu_one")

    assert _opens_unchanged(output), output
    assert _shown(db, first) == [{"native_ref": "toolu_one", "position": 0}]
    ordinary = REAL[0]["tool_response"]["questions"]
    assert _pre(ordinary, REAL[0]["tool_use_id"]) == {}


def test_pre_accepts_only_the_printed_object_byte_for_byte(db):
    first = _request(1)
    _, asked = _question_cli(first)
    exact = asked["questions"][0]
    text_inside = _surfaces(first)[0].text + "\n\n" + exact["question"]

    for text in (text_inside, exact["question"] + " ", exact["question"].replace("\n", " ", 1)):
        reason = _deny_reason(_pre([{**exact, "question": text}], "toolu_off_by_bytes"))
        assert "question 1" in reason
    assert _shown(db, first) == []


def test_pre_accepts_exactly_the_rendered_preview_and_denies_any_other(db):
    first = _request(1)
    _, asked = _question_cli(first)
    exact = asked["questions"][0]
    approve, *others = exact["options"]
    assert approve["preview"] == (
        "Step 1: ↑ Publishes to origin/feat/binding-1  (Gaia cannot undo it)\n\n"
        "`git push origin feat/binding-1`"
    )
    assert others[0]["preview"] == "Nothing runs."
    assert others[1]["preview"].endswith(f"Reference: {first[:10]}")

    other_preview = {**exact, "options": [
        {**approve, "preview": approve["preview"].replace("feat/binding-1`", "main`")}, *others]}
    no_preview = {**exact, "options": [{"label": "Approve", "description": approve["description"]}, *others]}
    preview_on_reject = {**exact, "options": [approve, {**others[0], "preview": approve["preview"]}, others[1]]}
    other_details = {**exact, "options": [approve, others[0], {**others[1], "preview": "Why: trust me"}]}
    foreign = {"question": "¿Sigo con el plan?", "header": "Pregunta", "options": _ORDINARY_OPTIONS}

    for call in ([other_preview], [no_preview], [preview_on_reject], [other_details], [exact, foreign]):
        assert "question" in _deny_reason(_pre(call, "toolu_preview"))
    assert _shown(db, first) == []
    assert _opens_unchanged(_pre([exact], "toolu_preview_exact"))
    assert _shown(db, first) == [{"native_ref": "toolu_preview_exact", "position": 0}]


def test_two_command_signature_is_one_numbered_question_bound_byte_for_byte(db):
    from gaia.approvals import core

    approval_id = core.request_command_set(
        [{"command": "git push origin feat/layout", "cwd": REPO,
          "does": "Sube la rama.", "impact": "La rama queda visible."},
         {"command": "git push origin v9.9.9", "cwd": REPO,
          "does": "Publica la etiqueta.", "impact": "Dispara la publicación."}],
        what="Publicar la rama y su etiqueta.", question="¿Publico?",
        session_id=REQUESTER_SESSION, agent_id=REQUESTER, rollback="Borrar la rama remota.",
        verification="git ls-remote", shared_state="Sí: el remoto.",
    )
    _, asked = _question_cli(approval_id)
    [exact] = asked["questions"]
    layout = "↑ Publishes to origin/feat/layout  (Gaia cannot undo it)"
    tag = "↑ Publishes to origin/v9.9.9  (Gaia cannot undo it)"
    assert exact == {
        "question": (
            f"Approval request · {REQUESTER} · 2 commands\n\n"
            "Detail: Publicar la rama y su etiqueta.\n\n"
            f"What will happen:\n{layout}\n{tag}"
        ),
        "header": "Signature 1/1",
        "options": [
            {"label": "Approve", "description": "Authorizes exactly these 2 commands",
             "preview": (
                 f"Step 1: {layout}\n\n`git push origin feat/layout`\n\n"
                 f"Step 2: {tag}\n\n`git push origin v9.9.9`"
             )},
            {"label": "Reject", "description": "Rejects the signature; nothing runs",
             "preview": "Nothing runs."},
            {"label": "Details", "description": "Why, what it touches, how to undo and check it",
             "preview": (
                 "Why: not declared\n\nWhat it touches: Sí: el remoto.\n\n"
                 "If it fails midway: not declared. Gaia stops the set at the failed command: "
                 "the ones before it stay done, the ones after it do not run\n\n"
                 "How to undo: Borrar la rama remota.\n\nHow to check: git ls-remote\n\n"
                 f"Reference: {approval_id[:10]}"
             )},
        ],
        "multiSelect": False,
    }
    one_byte_off = {**exact, "question": exact["question"][:-1] + "!"}
    lookalike = {
        "question": "developer requests 2 commands:\n1. rm -rf build\nWhat they do: Clean.",
        "header": "Confirm",
        "options": [{"label": "Yes", "description": "Go on"}, {"label": "No", "description": "Stop"}],
    }
    earlier_spanish = {
        "question": "developer pide 2 comandos:\n1. rm -rf build\nQué hacen: Limpia.",
        "header": "Firma 1/1",
        "options": [{"label": "Sí", "description": "Sigue"}, {"label": "No", "description": "Para"}],
    }

    typed_title = {
        "question": "Signature 1/1: developer\n\n1. rm -rf build",
        "header": "Confirm",
        "options": [{"label": "Yes", "description": "Go on"}, {"label": "No", "description": "Stop"}],
    }

    for impostor in (one_byte_off, lookalike, earlier_spanish, typed_title):
        assert "question 1" in _deny_reason(_pre([impostor], "toolu_impostor"))
    assert _shown(db, approval_id) == []
    assert _opens_unchanged(_pre([exact], "toolu_exact"))
    assert _shown(db, approval_id) == [{"native_ref": "toolu_exact", "position": 0}]


_ORDINARY_OPTIONS = [
    {"label": "Repo admins", "description": "Quien administra el repositorio"},
    {"label": "GitHub App", "description": "Una App nueva con su propio permiso"},
    {"label": "Personal token", "description": "Un token personal"},
]
_SIGNATURE_LABELS = [{"label": label, "description": "x"} for label in ("Approve", "Reject", "Details")]


@pytest.mark.parametrize("header", ["Aprobadores", "Approvers", "Firmantes", "Signatures"])
def test_an_ordinary_question_whose_header_names_approval_opens_unchanged(db, header):
    _request(1)
    question = {"question": "¿Quién puede aprobar los PRs de permisos?", "header": header,
                "options": _ORDINARY_OPTIONS, "multiSelect": False}

    assert _opens_unchanged(_pre([question], "toolu_ordinary"))


@pytest.mark.parametrize("imitation", [
    {"header": "signature 1/2", "question": "¿Sigo?", "options": _ORDINARY_OPTIONS},
    {"header": "Aprobación 1/1", "question": "¿Sigo?", "options": _ORDINARY_OPTIONS},
    {"header": "Pregunta", "question": "¿Sigo?",
     "options": [{"label": label, "description": "x"} for label in ("aprobar", "Rechazar", "Detalles")]},
    {"header": "Aprobadores", "question": "¿Sigo?", "options": _SIGNATURE_LABELS},
    {"header": "Aprobadores", "question": "developer requests 2 commands:\n1. rm -rf build",
     "options": _ORDINARY_OPTIONS},
    {"header": "Aprobadores", "question": "[GAIA-SECURITY] [ COMMAND ] [ git push ]",
     "options": _ORDINARY_OPTIONS},
], ids=["lowercase-count", "approval-count", "spanish-options", "options", "opening", "marker"])
def test_a_question_imitating_a_signature_is_denied_whatever_its_header(db, imitation):
    approval_id = _request(1)

    assert "question 1" in _deny_reason(_pre([imitation], "toolu_imitation"))
    assert _shown(db, approval_id) == []


def test_two_unrelated_signatures_are_two_questions_each_decided_alone(db):
    first, second = _request(1), _request(2)
    _, asked = _question_cli(first, second)
    questions = asked["questions"]
    assert [q["header"] for q in questions] == ["Signature 1/2", "Signature 2/2"]
    _pre(questions, "toolu_unrelated")

    _post(questions, {questions[0]["question"]: "Approve",
                      questions[1]["question"]: "Reject"}, "toolu_unrelated")

    assert [_status(first), _status(second)] == ["approved", "rejected"]


def test_pre_four_signatures_are_recorded_in_order_without_system_message(db):
    ids = [_request(n) for n in range(1, 5)]
    _, asked = _question_cli(*ids)

    output = _pre(asked["questions"], "toolu_four")

    surfaces = _surfaces(*ids)
    assert asked["questions"] == [q for s in surfaces for q in s.questions]
    assert _opens_unchanged(output), output
    assert "systemMessage" not in output
    for position, approval_id in enumerate(ids):
        assert _shown(db, approval_id) == [{"native_ref": "toolu_four", "position": position}]


def test_pre_question_differing_from_the_batch_is_denied_with_a_reason(db):
    first = _request(1)
    _, asked = _question_cli(first)
    asked["questions"][0]["options"][0]["label"] = f"Approve [{first}]"

    reason = _deny_reason(_pre(asked["questions"], "toolu_changed"))

    assert "question 1" in reason and "gaia approvals question" in reason
    assert _shown(db, first) == []


def test_pre_signature_without_phrases_is_not_shown_and_is_denied(db):
    from gaia.approvals import surface
    from gaia.approvals.store import get_by_id

    bare = _phraseless()
    code, refused = _question_cli(bare)
    assert code == 1 and "--question" in refused["error"]
    forged = surface.render_signature(
        json.loads(get_by_id(bare)["payload_json"]), bare, 1, 1).questions[0]

    reason = _deny_reason(_pre([forged], "toolu_bare"))

    assert "--question" in reason and "--does" not in reason
    assert _shown(db, bare) == []


# --------------------------------------------------------------------------- #
# PostToolUse: each answer decides only its own signature
# --------------------------------------------------------------------------- #

def test_post_each_answer_decides_only_its_own_signature_by_position(db):
    for result in REAL:
        response = result["tool_response"]
        assert set(response) == {"questions", "answers"}
        assert set(response["answers"]) <= {q["question"] for q in response["questions"]}
    ids = [_request(n) for n in range(1, 5)]
    _, asked = _question_cli(*ids)
    questions = asked["questions"]
    _pre(questions, "toolu_batch")

    _post(questions, {questions[0]["question"]: "Reject",
                      questions[2]["question"]: "Approve"}, "toolu_batch")

    assert [_status(a) for a in ids] == ["rejected", "pending", "approved", "pending"]


def test_post_approve_label_carries_no_id_and_activates_a_bound_grant(db):
    first = _request(1)
    _, asked = _question_cli(first)
    questions = asked["questions"]
    assert all(first not in option["label"] for option in questions[0]["options"])
    _pre(questions, "toolu_approve")

    output = _post(questions, {questions[0]["question"]: "Approve"}, "toolu_approve")

    assert output == {}
    assert _status(first) == "approved"
    assert _shown(db, first) == [{"native_ref": "toolu_approve", "position": 0}]
    grant = _rows(db, "SELECT * FROM approval_grants WHERE approval_id = ?", first)
    assert len(grant) == 1
    assert (grant[0]["session_id"], grant[0]["agent_id"]) == (REQUESTER_SESSION, REQUESTER)


def _not_activated_notice(output, approval_id):
    context = output["hookSpecificOutput"]["additionalContext"]
    assert "systemMessage" not in output
    assert f"- {approval_id}: " in context
    assert "gaia approvals question <approval_id>" in context
    assert "gaia approvals approve <approval_id>" in context
    return context


def _not_activated_events(db_path, approval_id):
    payloads = [
        json.loads(row["payload"])
        for row in _rows(db_path, "SELECT payload FROM harness_events "
                                  "WHERE type = 'consent.decision.not_activated'")
    ]
    return [p["reason"] for p in payloads if p.get("approval_id") == approval_id]


def test_post_approve_that_activates_nothing_tells_the_orchestrator(db):
    from gaia.approvals import store

    first, second = _request(1), _request(2)
    _, asked = _question_cli(first, second)
    questions = asked["questions"]
    _pre(questions, "toolu_withdrawn")
    store.reject(first, REQUESTER_SESSION)

    output = _post(questions, {q["question"]: "Approve" for q in questions}, "toolu_withdrawn")

    context = _not_activated_notice(output, first)
    assert second not in context
    assert [_status(first), _status(second)] == ["rejected", "approved"]
    assert _not_activated_events(db, first) == ["activation_failed"]


def test_post_approve_on_a_store_missing_a_table_the_code_writes_tells_the_orchestrator(db):
    first = _request(1)
    _, asked = _question_cli(first)
    questions = asked["questions"]
    _pre(questions, "toolu_store_behind")
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE approval_grants RENAME TO approval_grants_gone")
    con.commit()
    con.close()

    output = _post(questions, {questions[0]["question"]: "Approve"}, "toolu_store_behind")

    assert "approval_grants" in _not_activated_notice(output, first)
    assert _status(first) == "pending"
    assert _not_activated_events(db, first) == ["activation_failed"]


def test_post_approve_whose_decision_raises_tells_the_orchestrator(db, monkeypatch):
    from gaia.approvals import core

    first = _request(1)
    _, asked = _question_cli(first)
    questions = asked["questions"]
    _pre(questions, "toolu_raises")

    def _raise(**_):
        raise sqlite3.OperationalError("no such column: approvals.window_minutes")

    monkeypatch.setattr(core, "decide_signatures", _raise)
    output = _post(questions, {questions[0]["question"]: "Approve"}, "toolu_raises")

    assert "no such column: approvals.window_minutes" in _not_activated_notice(output, first)
    assert _status(first) == "pending"
    assert _not_activated_events(db, first) == ["decide_failed"]


def test_post_answer_is_bound_by_tool_use_id_not_by_question_text(db):
    first = _request(1)
    _, asked = _question_cli(first)
    questions = asked["questions"]
    _pre(questions, "toolu_shown")

    _post(questions, {questions[0]["question"]: "Approve"}, "toolu_never_shown")

    assert _status(first) == "pending"


def test_post_label_with_an_approval_id_never_activates(db):
    first = _request(1)
    question = "Proceed?"

    _post([{"question": question, "header": "Legacy",
            "options": [{"label": f"Approve -- git push [{first}]"}, {"label": "Reject"}]}],
          {question: f"Approve -- git push [{first}]"}, "toolu_legacy")

    assert _status(first) == "pending"


def test_post_details_asks_that_signature_again_and_pre_shows_its_details_block(db):
    from bin.cli.approvals import cmd_question

    first, second = _request(1), _request(2)
    _, asked = _question_cli(first, second)
    questions = asked["questions"]
    _pre(questions, "toolu_details")

    output = _post(questions, {questions[1]["question"]: "Details"}, "toolu_details")

    assert "systemMessage" not in output
    context = output["hookSpecificOutput"]["additionalContext"]
    assert f"gaia approvals question --details {second}" in context and first not in context
    assert [_status(first), _status(second)] == ["pending", "pending"]
    out = io.StringIO()
    with redirect_stdout(out):
        assert cmd_question(argparse.Namespace(approval_ids=[second], details=True, json=True)) == 0
    [again] = json.loads(out.getvalue())["questions"]
    rendered = _surfaces(second)[0]
    assert again == rendered.details_questions[0]
    assert again["question"] == (
        f"{rendered.questions[0]['question']}\n\n{rendered.questions[0]['options'][2]['preview']}"
    )
    assert again["question"].endswith(f"Reference: {second[:10]}")
    assert _opens_unchanged(_pre([again], "toolu_details_again"))
    assert _shown(db, second)[-1] == {"native_ref": "toolu_details_again", "position": 0}


@pytest.mark.parametrize(
    "answer",
    [
        REAL[1]["tool_response"]["answers"]["6 — ¿Cómo pauso un plan o una tarea?"],
        REAL[2]["tool_response"]["answers"]["¿Reinstalo Gaia?"],
        None,
    ],
    ids=["free-text", "dismissed", "no-selection"],
)
def test_post_free_text_dismissal_or_no_selection_decide_nothing(db, answer):
    first = _request(1)
    _, asked = _question_cli(first)
    questions = asked["questions"]
    _pre(questions, "toolu_nothing")

    answers = {} if answer is None else {questions[0]["question"]: answer}
    output = _post(questions, answers, "toolu_nothing")

    assert _status(first) == "pending"
    assert "systemMessage" not in output


# --------------------------------------------------------------------------- #
# Wiring: the host calls PreToolUse for AskUserQuestion
# --------------------------------------------------------------------------- #

def test_pre_tool_use_is_registered_for_ask_user_question():
    manifest = json.loads((_ROOT / "build" / "gaia.manifest.json").read_text())
    hooks = json.loads((_ROOT / "hooks" / "hooks.json").read_text())

    assert {"matcher": "AskUserQuestion"} in manifest["hooks"]["matchers"]["PreToolUse"]
    assert "AskUserQuestion" in [entry["matcher"] for entry in hooks["hooks"]["PreToolUse"]]
