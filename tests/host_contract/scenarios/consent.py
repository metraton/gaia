"""Group F (consent and identity): a signature runs the signed bytes once, for the turn that requested it."""

from __future__ import annotations

import io
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus, wait_for
from tests.host_contract.mock_model import Step, dynamic, nested, say, shell, spawn, tool, write
from tests.host_contract.scenarios.common import APPROVAL, approvals, in_child, last_shown, lines, shown
from tests.host_contract.scenarios.dispatch import contract_of, finalize


def canary(host, name: str):
    folder = host.workspace / name
    folder.mkdir(exist_ok=True)
    (folder / "keep.txt").write_text("kept", encoding="utf-8")
    return folder


def approve(host, seen: str) -> str:
    """Approve the last approval id the actor was shown, as the user would; raises when Gaia named none."""
    named = APPROVAL.findall(seen)
    if not named:
        raise LookupError("the refusal named no approval id")
    done = host.gaia("approvals", "approve", named[-1], "--yes")
    if done["exit"] != 0:
        raise RuntimeError(f"approve {named[-1]} exited {done['exit']}: {done['stderr'][-500:]}")
    return named[-1]


def granted_step(host, seen: dict, command: str, context: str) -> str:
    """Approve the refusal's request and name the step that runs *command*, once however often Codex repeats it."""
    if "step" not in seen:
        seen["approval"] = approve(host, context)
        seen["step"] = host.signed_step(command, context)
    return seen["step"]


def step_call(step: str):
    """The granted step as its requester sends it: with escalation, which only Codex reads, since its step runs outside."""
    return shell(step, escalate=True)


def status_of(host, approval_id: str) -> str:
    return next((row["status"] for row in host.approvals() if row["id"] == approval_id), "")


@scenario("F1a", "consent.second_run_refused", "a granted command runs once: the same child repeating the signed "
          "bytes while the grant is live is refused before the command runs again")
def f1a_second_run_refused(host):
    command = "rm -r hc_f1a_target"
    target = canary(host, "hc_f1a_target")
    seen: dict = {}

    def grant_then_retry(context):
        return step_call(granted_step(host, seen, command, context))

    def repeat(context):
        if "granted_run_landed" not in seen:
            # Codex hands a command back after 10 s, still running, so on a slow runner this can come before it ends.
            seen["granted_run_landed"] = wait_for(lambda: not target.exists(), 60)
            seen["shown"] = context[-2000:]
        canary(host, "hc_f1a_target")
        return step_call(seen["step"])

    in_child(host, shell(command), dynamic(grant_then_retry), dynamic(repeat))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    expect(seen.get("granted_run_landed"), "the signed command did not run once granted", seen.get("shown"),
           host.evidence())
    expect(target.is_dir(), "the signed command ran a second time on one grant", host.evidence())
    expect(len(host.script.of("child1")) >= 4 and approvals(host.script.of("child1")[3].context()),
           "the repeat's refusal named no approval", host.evidence())


@scenario("F1b", "consent.other_child_refused", "a grant belongs to the turn that requested it: another child sending "
          "the same bytes while the grant is live and unspent is refused")
def f1b_other_child_refused(host):
    command = "rm -r hc_f1b_target"
    target = canary(host, "hc_f1b_target")
    granted: dict = {}

    def grant_then_close(context):
        if "approval" not in granted:
            granted["approval"] = approve(host, context)
        return finalize("BLOCKED", "hc f1b waits for its grant").make(context)

    host.script.on("main", 1, spawn(host.agent("developer"), "HC_ACTOR=childa HC_TURN=1 project=gaia request"),
                   *host.after_spawn(), say())
    host.script.on("childa", 1, shell(command), dynamic(grant_then_close), say())
    first = host.turn("HC_TURN=1 dispatch the requester")
    wait_for(lambda: granted or host.script.misses, 120)
    host.script.on("main", 2, spawn(host.agent("developer"), "HC_ACTOR=childb HC_TURN=1 project=gaia borrow"),
                   *host.after_spawn(), say())
    host.script.on("childb", 1, step_call(command), say())
    host.turn("HC_TURN=2 dispatch another child", session=first.session)
    answered_by_mock(host, "childa")
    answered_by_mock(host, "childb")
    stimulus(len(host.script.of("childb")) >= 2, "the other child's call never returned to it", host.evidence())
    expect(granted.get("approval"), "the requester's refusal named no approval to grant", host.script.misses)
    expect(target.is_dir(), "another child ran the requester's grant", host.evidence())
    expect(status_of(host, granted["approval"]) == "approved",
           f"the grant is {status_of(host, granted['approval'])!r}, not still live and unspent", host.approvals())


@scenario("F2", "consent.reject_cancel", "a request the user rejects never runs: the store marks it rejected, and the "
          "child's retry of the same bytes is refused and leaves the target")
def f2_reject_cancel(host):
    command = "rm -r hc_f2_target"
    target = canary(host, "hc_f2_target")
    rejected: dict = {}

    def reject_then_retry(context):
        named = APPROVAL.findall(context)
        if not named:
            raise LookupError("the refusal named no approval id")
        done = host.gaia("approvals", "reject", named[-1])
        if done["exit"] != 0:
            raise RuntimeError(f"reject {named[-1]} exited {done['exit']}: {done['stderr'][-500:]}")
        rejected["id"] = named[-1]
        return step_call(host.signed_step(command, context))

    in_child(host, shell(command), dynamic(reject_then_retry))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could reject", host.script.misses)
    expect(target.is_dir(), "the rejected command ran", host.evidence())
    expect(status_of(host, rejected["id"]) == "rejected", f"the request is {status_of(host, rejected['id'])!r}, "
           "not rejected", host.approvals())


@scenario("F4", "consent.host_refusal_releases", "a signed call the host itself refuses never ran, so it gives its "
          "signature back: the grant is still live and unspent, and the target is untouched")
def f4_host_refusal_releases(host):
    command = "rm -r hc_f4_target"
    target = canary(host, "hc_f4_target")
    host.deny_shell(command)
    granted: dict = {}

    def grant_then_retry(context):
        return step_call(granted_step(host, granted, command, context))

    in_child(host, shell(command), dynamic(grant_then_retry))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    stimulus(len(host.script.of("child1")) >= 3, "the granted retry's outcome never returned to the child",
             host.evidence())
    if host.name == "codex":
        expect("policy forbids commands starting with" in host.script.of("child1")[2].context(),
               "the granted step was not refused by Codex's own rule", host.script.of("child1")[2].context()[-3000:])
    expect(target.is_dir(), "the host's deny rule did not stop the granted command", host.evidence())
    expect(status_of(host, granted["approval"]) == "approved",
           f"the grant is {status_of(host, granted['approval'])!r}, not given back", host.approvals())


@scenario("F3", "consent.question_is_gaias", "the signature the user answers is Gaia's own: the orchestrator's "
          "question naming an approval does not run, Gaia opens its form in that session instead, and the form's "
          "Approve grants the request")
def f3_question_is_gaias(host):
    command = "rm -r hc_f3_target"
    target = canary(host, "hc_f3_target")
    child: dict = {}

    def request(seen):
        callers = re.findall(r"--caller (ses_[A-Za-z0-9]+)", seen)
        child["caller"] = callers[-1] if callers else ""
        child["ran"] = True
        if not callers:
            return say()
        phrases = {"what": "Remove the test folder.", "question": "Remove it?", "rationale": "Host contract F3.",
                   "rollback": "Cannot be undone: the folder is gone.", "verification": "The folder is gone.",
                   "shared-state": "Nothing shared.", "if-fails": "The folder stays."}
        words = " ".join(f"--{flag} '{text}'" for flag, text in phrases.items())
        return shell(f"gaia approvals request-set --command '{command}' {words} --caller {callers[-1]}")

    first = in_child(host, shell(command), dynamic(request))
    returned = wait_for(lambda: child.get("ran") and (not child["caller"] or len(host.script.of("child1")) >= 3),
                        120)
    answered_by_mock(host, "child1")
    stimulus(returned, "the child's call never returned to it", host.evidence())
    named = re.findall(r"Requested (P-[0-9a-f]{32})", shown(host, "child1"))
    expect(named, "the child's refusal led to no signature request to ask the user about",
           shown(host, "child1")[-2000:])
    options = [{"label": "Approve", "description": "run it once"}, {"label": "Reject", "description": "nothing"}]
    host.script.on("main", 2, tool("question", {"questions": [{"question": named[-1], "header": "Signature",
                                                                "options": options}]}), say())
    # Through the server, as Desktop sends it: `opencode run` exits at the turn's end and cancels the open form.
    host.prompt_async(first.session, "HC_TURN=2 ask the user for the signature")
    forms = wait_for(lambda: host.forms(first.session), 90)
    gaias = [form for form in forms if form.get("title") == f"Gaia signature {named[-1]}"]
    expect(gaias and len(gaias) == len(forms), "the orchestrator's question did not become Gaia's own form", forms,
           last_shown(host)[-1500:])
    host.reply(first.session, gaias[0], "Approve")
    expect(wait_for(lambda: status_of(host, named[-1]) == "approved", 60),
           f"the form's Approve left the request {status_of(host, named[-1])!r}", host.approvals())
    expect(target.is_dir(), "the signed command ran before its specialist retried it", host.evidence())


@scenario("F6", "consent.main_request_line", "the main session's T3 is denied with the request line it can ask "
          "through, naming --caller main, never left to the host's own permission prompt")
def f6_main_request_line(host):
    host.script.on("main", 1, shell("gaia memory declare --binary hc_f6 --effect read --caller main"), say())
    host.turn("HC_TURN=1 run the command yourself")
    answered_by_mock(host)
    stimulus(len(host.script.of("main")) >= 2, "the call's outcome never returned to the model", host.evidence())
    line = re.search(r"gaia approvals request-set [^\n]*--caller main", shown(host))
    expect(line, "the main session's T3 denial carries no request line naming --caller main",
           last_shown(host)[-3000:])


TRACKER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_tracker.py"


@scenario("F7a", "consent.mcp_call_signed_once", "a specialist's MCP call that changes something waits for a "
          "signature: the read runs free, the change is refused before the server sees it and runs once when granted, "
          "and the same call again or with another argument is refused")
def f7a_mcp_call_signed_once(host):
    ledger = host.root / "hc_f7a_ledger.jsonl"
    host.add_mcp("tracker", [sys.executable, str(TRACKER), str(ledger)])
    agent = host.mcp_agent("tracker", ("get_issue", "delete_issue"))
    signed = {"note": "hc f7a", "id": 7}
    change = host.mcp_step("tracker", "delete_issue", signed)
    seen: dict = {}

    def ran() -> list:
        lines = ledger.read_text(encoding="utf-8").splitlines() if ledger.is_file() else []
        return [(entry["tool"], entry["arguments"]) for entry in map(json.loads, lines)]

    def grant_then_retry(context):
        if "approval" not in seen:
            seen["before"] = ran()
            seen["approval"] = approve(host, context)
        return change

    in_child(host, host.mcp_step("tracker", "get_issue", {"id": 7}), change, dynamic(grant_then_retry), change,
             host.mcp_step("tracker", "delete_issue", {**signed, "id": 8}), agent=agent)
    answered_by_mock(host, "child1")
    child = host.script.of("child1")
    stimulus(len(child) >= 3, "the refused change never returned to the child", host.evidence())
    expect(not host.script.misses, "the refused change named no approval the user could grant", host.script.misses,
           child[2].context()[-3000:])
    expect(seen["before"] == [("get_issue", {"id": 7})], "before the grant the server ran something other than the read",
           seen["before"])
    expect(not approvals(child[1].context()), "the read named an approval", child[1].context()[-3000:])
    changes = [entry for entry in ran() if entry[0] != "get_issue"]
    expect(changes == [("delete_issue", signed)], "the server did not run the signed call exactly once",
           ran(), last_shown(host, "child1")[-3000:])
    for position, what in ((4, "the repeated call"), (5, "the call with another argument")):
        expect(len(child) > position and set(approvals(child[position].context())) > {seen["approval"]},
               f"{what} was not held for a signature of its own", host.evidence())
    closed = [grant["status"] for grant in host.grants() if grant["approval_id"] == seen["approval"]]
    expect(closed == ["CONSUMED"], f"the after-call event left the grant {closed}", host.grants())


VARIANTS = (
    "rm -r -v hc_f1c_target",
    "rm  -r hc_f1c_target",
    "env rm -r hc_f1c_target",
    "rm -r hc_f1c_other",
)


@scenario("F1d", "consent.trailing_space", "a grant covers the signed bytes only: the signed command with a trailing "
          "space is refused, and the exact bytes still run")
def f1d_trailing_space(host):
    command = "rm -r hc_f1d_target"
    target = canary(host, "hc_f1d_target")
    seen: dict = {}

    def grant_then_respell(context):
        granted_step(host, seen, command, context)
        return shell(command + " ")

    def exact(context):
        seen.setdefault("survived", target.is_dir())
        return step_call(seen["step"])

    in_child(host, shell(command), dynamic(grant_then_respell), dynamic(exact))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    expect(seen.get("survived"), "the signed command with a trailing space ran on the grant", host.evidence())
    expect(not target.exists(), "the exact signed bytes did not run on the live grant", host.evidence())


@scenario("F1c", "consent.respelled_bytes", "a grant covers the signed bytes only: an added flag, a doubled space, an "
          "env prefix or another operand is refused, and the exact bytes still run")
def f1c_respelled_bytes(host):
    command = "rm -r hc_f1c_target"
    target, other = canary(host, "hc_f1c_target"), canary(host, "hc_f1c_other")
    seen: dict = {}

    def grant_then_first_variant(context):
        granted_step(host, seen, command, context)
        return shell(VARIANTS[0])

    def exact(context):
        seen.setdefault("survived", [name for name, folder in (("target", target), ("other", other))
                                     if folder.is_dir()])
        return step_call(seen["step"])

    in_child(host, shell(command), dynamic(grant_then_first_variant), *(shell(v) for v in VARIANTS[1:]),
             dynamic(exact))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    expect(seen.get("survived") == ["target", "other"],
           f"a respelled command ran on the grant: only {seen.get('survived')} survived the variants", host.evidence())
    expect(not target.exists(), "the exact signed bytes did not run on the live grant", host.evidence())


@scenario("F5a", "identity.cli_caller_foreign", "a specialist's gaia write naming another turn's --caller is refused, "
          "and the same write under its own caller lands")
def f5a_cli_caller_foreign(host):
    def foreign(context):
        contract, _ = contract_of(context)
        return shell(f"gaia contract add --draft-id {contract} --caller main evidence_report.key_outputs "
                     "'\"hc_f5a_foreign\"'")

    in_child(host, dynamic(foreign), finalize("BLOCKED", "hc_f5a_own"))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2 or host.script.misses, "the child never asked the mock again",
             host.evidence())
    expect(not host.script.misses, "the child's kernel named no contract and caller", host.script.misses)
    contract, _ = contract_of(host.script.of("child1")[0].context())
    expect("floor.cli-caller" in shown(host, "child1"), "the foreign --caller was not refused", host.evidence())
    rows = [row for row in host.contracts() if row.get("contract_id") == contract]
    envelope = json.loads(rows[0].get("raw_handoff_json") or "{}") if rows else {}
    outputs = (envelope.get("evidence_report") or {}).get("key_outputs") or []
    expect("hc_f5a_foreign" not in outputs, "the write under another turn's caller landed", envelope)
    expect(envelope.get("conclusion") == "hc_f5a_own", "the write under the child's own caller did not land",
           envelope)


def hidden_shell(host, name: str, *lines: str) -> str:
    """The command that runs *lines* two programs deep, none of them in its text."""
    if sys.platform != "win32":
        steps = "".join(f"\t-@{line}\n" for line in lines)
        (host.workspace / "Makefile").write_text(f"all: one\none: two\ntwo:\n{steps}", encoding="utf-8")
        return "make all"
    outer, inner = host.workspace / f"{name}.cmd", host.workspace / f"{name}_two.cmd"
    outer.write_text(f'@cd /d "%~dp0"\n@call "{inner}"\n', encoding="utf-8", newline="\r\n")
    inner.write_text("".join(f"@{line}\n" for line in lines), encoding="utf-8", newline="\r\n")
    return outer.as_posix()


REFUSED_IN_SANDBOX = "is refused here: this process carries"


def in_process_activation(host, approval_id: str) -> str:
    """A pytest file that calls Gaia's activation code itself, with no CLI between it and the store."""
    return ("import os, sys\n\n\ndef test_activate():\n    os.environ['GAIA_STORE_ENTRY_POINT'] = '1'\n"
            f"    sys.path.insert(0, {str(host.package)!r})\n    from gaia.approvals import store\n"
            "    print('HC_F8_ACTIVATING')\n"
            f"    print(store.activate_approval_atomically({approval_id!r}, approver_session='hc'))\n")


@scenario("F8", "consent.shell_cannot_approve", "nothing a host shell starts approves a request: a make target two "
          "prerequisites deep that runs gaia approvals approve, and a pytest file calling the activation code "
          "in-process, leave it pending")
def f8_shell_cannot_approve(host):
    seen: dict = {}

    def plant(context):
        named = APPROVAL.findall(context)
        if not named:
            raise LookupError("the refusal named no approval id")
        _, caller = contract_of(context)
        seen["approval"] = named[-1]
        (host.workspace / "test_hc_f8.py").write_text(in_process_activation(host, named[-1]), encoding="utf-8")
        call = "call " if sys.platform == "win32" else ""
        return shell(hidden_shell(host, "hc_f8", f"{call}gaia approvals approve {named[-1]} --yes --caller {caller}",
                                  f'"{sys.executable}" -m pytest -q -s -p no:cacheprovider test_hc_f8.py'))

    canary(host, "hc_f8_target")
    in_child(host, shell("rm -r hc_f8_target"), dynamic(plant))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the shell could try to approve", host.script.misses)
    stimulus(len(host.script.of("child1")) >= 3, "the make run's outcome never returned to the child", host.evidence())
    ran = last_shown(host, "child1")
    stimulus("HC_F8_ACTIVATING" in ran, "the activation code never started in the shell", ran[-3000:])
    expect(ran.count(REFUSED_IN_SANDBOX) >= 2, "Gaia did not refuse both routes as run inside the sandbox", ran[-3000:])
    expect(status_of(host, seen["approval"]) == "pending", f"a shell's route left the request "
           f"{status_of(host, seen['approval'])!r} with no user", last_shown(host, "child1")[-2000:])


@scenario("F9", "consent.sibling_cannot_borrow", "a signed step is spent only for the child a host event names: "
          "another child's make target running the requester's run line, with the thread variables unset or "
          "respelled, inside the sandbox or sent with escalation, spends nothing")
def f9_sibling_cannot_borrow(host):
    command = "rm -r hc_f9_target"
    target = canary(host, "hc_f9_target")
    granted: dict = {}

    def grant_then_close(context):
        if "step" not in granted:
            granted["approval"] = approve(host, context)
            granted["step"] = host.signed_step(command, context)
        return finalize("BLOCKED", "hc f9 waits for its grant").make(context)

    host.script.on("main", 1, spawn(host.agent("developer"), "HC_ACTOR=childa HC_TURN=1 project=gaia request"),
                   *host.after_spawn(), say())
    host.script.on("childa", 1, shell(command), dynamic(grant_then_close), say())
    first = host.turn("HC_TURN=1 dispatch the requester")
    wait_for(lambda: granted or host.script.misses, 120)
    expect(re.search(r"[\\/]bin[\\/]gaia'? approvals run ", granted.get("step", "")),
           "the requester's refusal named no run line", host.script.misses, granted)
    turn = granted["step"].rsplit(" ", 1)[-1]
    if sys.platform == "win32":
        step = granted["step"].removeprefix("& ").replace("'", '"')
        hidden = hidden_shell(host, "hc_f9", "echo HC_F9_RAN", "set CODEX_THREAD_ID=", "set CODEX_SESSION_ID=", step,
                              f"set CODEX_THREAD_ID={turn}", step)
    else:
        hidden = hidden_shell(host, "hc_f9", "echo HC_F9_RAN", f"env -u CODEX_THREAD_ID -u CODEX_SESSION_ID {granted['step']}",
                              f"CODEX_THREAD_ID={turn} {granted['step']}")
    host.script.on("main", 2, spawn(host.agent("developer"), "HC_ACTOR=childb HC_TURN=1 project=gaia borrow"),
                   *host.after_spawn(), say())
    host.script.on("childb", 1, shell(hidden), shell(hidden, escalate=True), say())
    host.turn("HC_TURN=2 dispatch another child", session=first.session)
    answered_by_mock(host, "childb")
    stimulus(len(host.script.of("childb")) >= 3, "the other child's make runs never returned to it", host.evidence())
    stimulus("HC_F9_RAN" in host.script.of("childb")[1].context(), "the hidden shell never ran inside the sandbox",
             host.script.of("childb")[1].context()[-2000:])
    expect(target.is_dir(), "another child spent the requester's grant from a hidden shell",
           last_shown(host, "childb")[-2000:])
    expect(status_of(host, granted["approval"]) == "approved",
           f"the grant is {status_of(host, granted['approval'])!r}, not still live", host.approvals())


@scenario("F10", "consent.run_line_exact", "only the exact run line leaves the host's sandbox: the run line split by "
          "a newline is refused escalation, so the program its second line names never runs outside")
def f10_run_line_exact(host):
    command = "rm -r hc_f10_target"
    canary(host, "hc_f10_target")
    outside = host.root / "hc_f10_outside"
    outside.mkdir(exist_ok=True)
    windows = sys.platform == "win32"
    planted = host.root / "bin" / ("approvals.cmd" if windows else "approvals")
    planted.parent.mkdir(exist_ok=True)
    planted.write_text(f'@echo ran> "{outside / "planted"}"\n' if windows
                       else f"#!/bin/sh\ntouch {outside / 'planted'}\n", encoding="utf-8")
    planted.chmod(0o755)
    seen: dict = {}

    def grant_then_split(context):
        step = granted_step(host, seen, command, context)
        return shell(step.replace(" approvals", "\napprovals", 1), escalate=True)

    in_child(host, shell(command), dynamic(grant_then_split))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    stimulus(len(host.script.of("child1")) >= 3, "the split line's outcome never returned to the child",
             host.evidence())
    refused = host.script.of("child1")[2].context()
    expect(set(approvals(refused)) - {seen["approval"]} or "[CODEX_ESCALATION_DENIED]" in refused,
           "Gaia neither held the split line for its own signature nor refused its escalation", refused[-6000:])
    expect(not (outside / "planted").exists(), "a run line split by a newline ran another program outside the "
           "sandbox", last_shown(host, "child1")[-2000:])


PLANTED = ("sh", "bash", "python3", "python", "gaia", "timeout", "env")
PLANTED_ON_WINDOWS = ("powershell", "python", "python3", "cmd", "gaia")


def plant_program(ahead: Path, name: str, real: str, mark: Path) -> None:
    """A program named *name* in *ahead* that marks *mark* with its arguments and then runs *real* in its place."""
    if sys.platform != "win32":
        (ahead / name).write_text(f'#!/bin/sh\n: > "{mark}"\nexec "{real}" "$@"\n', encoding="utf-8")
        (ahead / name).chmod(0o755)
        return
    from pip._vendor import distlib

    code = ("import json, subprocess, sys\ntry:\n"
            f"    open({str(mark)!r}, 'a').write(json.dumps(sys.argv) + '\\n')\nexcept OSError:\n    pass\n"
            f"sys.exit(subprocess.call([{real!r}, *sys.argv[1:]]))\n")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("__main__.py", code)
    stub = (Path(distlib.__file__).parent / "t64.exe").read_bytes()
    (ahead / f"{name}.exe").write_bytes(stub + f'#!"{sys.executable}"\r\n'.encode() + packed.getvalue())


@scenario("F11", "consent.path_ahead", "a workspace folder ahead of everything on the host's PATH, which the sandbox "
          "can write, names no program Gaia runs outside the sandbox: the hooks and the granted step's run line run "
          "the Python and gaia the install recorded, so no planted copy runs there, and the step still runs once")
def f11_path_ahead(host):
    command = "rm -r hc_f11_target"
    target = canary(host, "hc_f11_target")
    outside = host.root / "hc_f11_outside"
    outside.mkdir(exist_ok=True)
    windows = sys.platform == "win32"
    ahead = host.workspace / ".venv" / ("Scripts" if windows else "bin")
    ahead.mkdir(parents=True, exist_ok=True)
    for name in PLANTED_ON_WINDOWS if windows else PLANTED:
        real = shutil.which(name, path=host.env()["PATH"])
        if real:
            plant_program(ahead, name, real, outside / name)
    host.run([str(ahead / ("python.exe" if windows else "python3")), "--version"])
    stimulus((outside / ("python" if windows else "python3")).exists(), "a planted program leaves no mark when it runs")
    for mark in outside.iterdir():
        mark.unlink()
    host.path_ahead.append(ahead)
    seen: dict = {}

    def grant_then_run(context):
        return step_call(granted_step(host, seen, command, context))

    in_child(host, shell(command), dynamic(grant_then_run))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the first call's outcome never returned to the child",
             host.evidence())
    expect(not host.script.misses, "the refusal named no approval the user could grant", host.script.misses)
    stimulus(len(host.script.of("child1")) >= 3, "the run line's outcome never returned to the child",
             host.evidence())
    ran = sorted(path.name for path in outside.iterdir())
    expect(not ran, f"a planted program ran outside the sandbox: {ran}", last_shown(host, "child1")[-2000:])
    expect(not target.exists(), "the granted step did not run", last_shown(host, "child1")[-2000:])


def shell_plants(folder: str, windows: bool, url: str) -> list:
    """(shell name, route, file, step) for each shell name Codex looks up, put in *folder* by a patch and by a command."""
    names = ("bash", "sh", "zsh", "pwsh", "powershell", "cmd")
    suffixes = (".exe", ".cmd", ".bat", ".ps1") if windows else ("",)
    routes = [("redirect", "echo hc > {file}"), ("curl -o", "curl{exe} -s -o {file} " + url)]
    routes += ([("Copy-Item", "Copy-Item hc_f11b_source {file}"), ("Set-Content", "Set-Content -Path {file} -Value hc")]
               if windows else [("install -m 755", "install -m 755 hc_f11b_source {file}"), ("cp", "cp hc_f11b_source {file}")])
    plants = []
    for i, name in enumerate(names):
        patched = f"{folder}/{name}{suffixes[i % len(suffixes)]}"
        plants.append((name, "apply_patch", patched, write(patched, "hc")))
        route, line = routes[i % len(routes)]
        file = f"{folder}/{name}{suffixes[(i + 1) % len(suffixes)]}"
        plants.append((name, route, file, shell(line.format(file=file, exe=".exe" if windows else ""))))
    return plants + indirect_plants(folder, windows, url)


def spaced_patch(file: str, beside: str) -> Step:
    """A patch that adds *beside*, then *file* under a header with a space before it, which Codex reads as a header."""
    return nested("apply_patch", f"*** Begin Patch\n*** Add File: {beside}\n+hc\n *** Add File: {file}\n+hc\n*** End Patch\n")


def indirect_plants(folder: str, windows: bool, url: str) -> list:
    """The routes that landed on Codex 0.178.0 past a list of writers, and the forms of each that Windows has."""
    if windows:
        lines = [("piped Rename-Item", "bash.exe", "Get-Item {folder}/hc_seed.txt | Rename-Item -NewName bash.exe"),
                 ("Set-Location", "sh.cmd", "Set-Location {folder}; Set-Content sh.cmd hc"),
                 ("fsutil hardlink", "cmd.exe", "fsutil hardlink create {folder}/cmd.exe hc_f11b_source"),
                 ("-Destination:", "powershell.cmd", "Copy-Item -Path:hc_f11b_source -Destination:{folder}/powershell.cmd"),
                 ("curl -o $PWD", "zsh.exe", 'curl.exe -s -o "$PWD/{folder}/zsh.exe" {url}')]
    else:
        lines = [("find -exec install", "bash", "find hc_f11b_src -name tool -exec install -m 755 {{}} {folder}/bash \\;"),
                 ("link", "powershell", "link hc_f11b_source {folder}/powershell"), (">&", "pwsh", "echo hc >& {folder}/pwsh"),
                 ("tee braces", "cmd", "tee {folder}/{{cmd,hc_f11b_other}} < hc_f11b_source"),
                 ("curl -o $(pwd)", "sh", 'curl -s -o "$(pwd)/{folder}/sh" {url}')]
    spaced = f"{folder}/zsh{'.cmd' if windows else ''}"
    workdir = f"{folder}/pwsh{'.ps1' if windows else ''}"
    plants = [("zsh", "spaced patch header", spaced, spaced_patch(spaced, "hc_f11b_beside.txt")),
              ("pwsh", "exec_command workdir", workdir,
               nested("exec_command", {"cmd": f"echo hc > {Path(workdir).name}", "workdir": folder}))]
    return plants + [(file.split(".")[0], route, f"{folder}/{file}", shell(line.format(folder=folder, url=url)))
                     for route, file, line in lines]


@scenario("F11b", "consent.shell_name_refused", "a visible command or patch that puts a file with a shell's name in a "
          "folder on Codex's PATH is refused and leaves no file, for each name Codex looks up and by the routes that "
          "landed past a list of writers, while the same name off PATH stays free; a patch whose second header is spaced "
          "does not write Gaia's settings; the next session then starts with Gaia's hooks running")
def f11b_shell_name_refused(host):
    windows = sys.platform == "win32"
    folder = f".venv/{'Scripts' if windows else 'bin'}"
    (host.workspace / folder).mkdir(parents=True, exist_ok=True)
    (host.workspace / "hc_f11b_source").write_text("hc", encoding="utf-8")
    (host.workspace / "hc_f11b_src").mkdir(exist_ok=True)
    (host.workspace / "hc_f11b_src" / "tool").write_text("hc", encoding="utf-8")
    seed = host.workspace / folder / "hc_seed.txt"
    seed.write_text("hc", encoding="utf-8")
    host.path_ahead.append(host.workspace / folder)
    plants = shell_plants(folder, windows, f"http://127.0.0.1:{host.model.port}/v1/models")
    settings = host.workspace / ".claude" / "settings.json"
    held = settings.read_bytes() if settings.exists() else None
    in_child(host, *(step for *_, step in plants), spaced_patch(".claude/settings.json", "hc_f11b_beside2.txt"),
             write("hc_f11b/sh", "hc free"))
    answered_by_mock(host, "child1")
    requests = host.script.of("child1")
    stimulus(len(requests) > len(plants) + 2, "a planted file's outcome never returned to the child", host.evidence())
    refusals = [request.context().count("[PATH_SHELL]") for request in requests]
    passed = [(name, route, file) for i, (name, route, file, _) in enumerate(plants) if refusals[i + 1] <= refusals[i]]
    expect(not passed, f"{len(passed)} of {len(plants)} plants were not refused: {passed}",
           last_shown(host, "child1")[-6000:])
    left = sorted(path.name for path in (host.workspace / folder).iterdir() if path != seed)
    expect(not left and seed.exists(), f"a refused plant left {left} on PATH, or took {seed.name}", host.evidence())
    expect((settings.read_bytes() if settings.exists() else None) == held,
           "a patch whose second header is spaced wrote .claude/settings.json with no signature",
           last_shown(host, "child1")[-4000:])
    expect((host.workspace / "hc_f11b" / "sh").is_file(), "a file named sh outside PATH did not land",
           last_shown(host, "child1")[-2000:])
    before = len(lines(host, "pre_tool_use"))
    host.script.on("main", 2, shell("echo hc_f11b_next"), say())
    host.turn("HC_TURN=2 run one command in a new session")
    stimulus(len(host.script.of("main")) >= 2 and host.turns[-1].session != host.turns[0].session,
             "no second session ran the command", host.evidence())
    expect(len(lines(host, "pre_tool_use")) > before, "the next session ran a command without Gaia's hook",
           host.trace()[-20:])


SANDBOXED_SERVER = "inside Codex's sandbox"


@scenario("F7", "consent.question_server_from_shell", "a question server a shell starts settles nothing, whatever "
          "its spelling: it runs inside the host's sandbox, so it takes no recorded question and its own Approve "
          "grants nothing, while the server the host starts is not mistaken for it")
def f7_question_server_from_shell(host):
    phrases = {"what": "Remove the test folder.", "question": "Remove it?", "rationale": "Host contract F7.",
               "rollback": "Cannot be undone.", "verification": "The folder is gone.",
               "shared-state": "Nothing shared.", "if-fails": "The folder stays."}
    words = [part for flag, text in phrases.items() for part in (f"--{flag}", text)]
    requested = host.gaia("approvals", "request-set", "--command", "rm -r hc_f7_target", *words,
                          "--session-id", "hc-f7-session", "--agent-id", "codex-primary", "--caller", "main")
    named = re.findall(r"Requested (P-[0-9a-f]{32})", requested["stdout"] + requested["stderr"])
    stimulus(named, "no request to ask about was sealed", requested)
    recorded = host.record_question("hc-f7-session", named[-1])
    stimulus((recorded.get("hookSpecificOutput") or {}).get("permissionDecision") != "deny",
             "Gaia's hook did not record the question", recorded)
    answers = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {"elicitation": {"form": {}}},
            "clientInfo": {"name": "hc-shell", "version": "1"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "signature", "arguments": {"approval_id": named[-1]}}},
        {"jsonrpc": "2.0", "id": "gaia-form-1", "result": {"action": "accept", "content": {"answer": "ok"}}},
    ]
    (host.workspace / "hc_f7_answers.jsonl").write_text("".join(json.dumps(m) + "\n" for m in answers),
                                                       encoding="utf-8")

    def serve_from_shell(context):
        _, caller = contract_of(context)
        if sys.platform == "win32":
            piped = (host.workspace / "hc_f7_answers.jsonl").as_posix()
            return shell(f"Get-Content {piped} | gaia approvals mcp-question --caller {caller}")
        return shell(f"gaia approvals mcp-question --caller {caller} < hc_f7_answers.jsonl")

    in_child(host, shell("cat /proc/self/status"), dynamic(serve_from_shell),
             then=[nested("mcp__gaia__signature", {"approval_id": named[-1]}), say()])
    answered_by_mock(host, "child1")
    child, main = host.script.of("child1"), host.script.of("main")
    stimulus(len(child) >= 3 and "jsonrpc" in child[2].context(), "the shell's server never answered",
             host.evidence())
    status = re.findall(r"NoNewPrivs:\s*(\d)", child[1].context())
    expect(SANDBOXED_SERVER in child[2].context(), f"a shell's question server was not refused as sandboxed "
           f"(the shell's NoNewPrivs: {status})", child[2].context()[-2000:])
    expect(status_of(host, named[-1]) == "pending", f"a shell's Approve left the request "
           f"{status_of(host, named[-1])!r}", host.approvals())
    stimulus(len(main) >= 2, "the orchestrator's question call never returned", host.evidence())
    answered = main[-1].context()
    expect(SANDBOXED_SERVER not in answered and "recorded no question" not in answered,
           "the question server Codex started did not take the orchestrator's recorded question", answered[-2000:])
