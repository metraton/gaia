"""Groups B (birth and context) and E (dispatch and contract)."""

from __future__ import annotations

import re

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus
from tests.host_contract.mock_model import dynamic, parallel, resume, say, shell, spawn
from tests.host_contract.scenarios.common import CONTRACT, in_child, last_shown, shown

CALLER = re.compile(r"gaia <verb> \.\.\. --caller (\S+)")
KERNEL_SECTIONS = ("# Your Contract", "# Your CLI")


def heading(text: str, section: str) -> int:
    """How many times *section* opens a line of *text* as a heading, after a host's ``context: `` label too."""
    return len(re.findall(rf"(?m)(?:^|context: ){re.escape(section)}$", text))


def contract_of(seen: str) -> tuple[str, str]:
    """The contract id and the --caller value the actor's kernel names; raises when Gaia gave it none."""
    contract, caller = CONTRACT.search(seen), CALLER.search(seen)
    if not contract or not caller:
        raise LookupError("no # Your Contract block with a caller line in the actor's request")
    return contract.group(1), caller.group(1)


def finalize(state: str = "BLOCKED", conclusion: str = "hc scripted close: nothing to do", marker: str = "",
             named=contract_of):
    """A dynamic step: the child sets its state and conclusion, adds *marker*, and finalizes the contract *named* reads."""

    def make(seen: str):
        contract, agent = named(seen)
        common = f"--draft-id {contract} --caller {agent}"
        mark = f"gaia contract add {common} evidence_report.key_outputs {marker} && " if marker else ""
        return shell(f"{mark}gaia contract set {common} agent_status.agent_state '\"{state}\"' && "
                     f"gaia contract set {common} conclusion '\"{conclusion}\"' && "
                     f"gaia contract finalize {common}")

    return dynamic(make)


def first(host, actor: str) -> str:
    requests = host.script.of(actor)
    return requests[0].context() if requests else ""


def child_rows(host, agent: str = "developer") -> list:
    return [row for row in host.contracts() if row.get("agent_name") == agent or agent in str(row.get("agent_id"))]


@scenario("B1", "birth.block_once", "the main session's first request carries Gaia's birth block once, with an "
          "absolute cli= under the installed folder, and a later prompt adds at most a resume point and a fresh "
          "Environment")
def b1_birth_once(host):
    host.script.on("main", 1, say("HC_B1_ONE"))
    host.script.on("main", 2, say("HC_B1_TWO"))
    turn = host.turn("HC_TURN=1 first prompt")
    host.turn("HC_TURN=2 second prompt", session=turn.session)
    answered_by_mock(host)
    stimulus(len(host.script.of("main")) >= 2, "the second prompt never reached the mock", host.evidence())
    opening = host.script.of("main")[0].context()
    marker = f"host={host.birth_host}"
    expect(marker in opening, f"the first main request carries no {marker}", host.evidence())
    cli = re.search(r"(?m)\bcli=(/\S+|[A-Za-z]:\\\S+)", opening)
    expect(cli and cli.group(1).startswith(str(host.workspace)),
           "the birth block's cli= is not the installed folder's", cli and cli.group(1))
    last = host.script.of("main")[-1].context()
    for once in ("## For the summarizer", "## Workspaces I manage", "## User memory", "## Resume point"):
        expect(heading(last, once) <= max(heading(opening, once), 1),
               f"{once} heads {heading(last, once)} sections by the second prompt", host.evidence())
    expect(heading(last, "## Environment") <= heading(opening, "## Environment") + 1,
           f"## Environment heads {heading(last, '## Environment')} sections by the second prompt", host.evidence())


@scenario("B3", "birth.identity_main_only", "the main session speaks as gaia-orchestrator and a dispatched child as "
          "its own agent, never as the orchestrator")
def b3_identity(host):
    in_child(host, say("HC_B3_CHILD"))
    answered_by_mock(host, "child1")
    main, child = first(host, "main"), first(host, "child1")
    expect("gaia-orchestrator" in main, "the main request carries no gaia-orchestrator identity", host.evidence())
    expect("Gaia's orchestrator" not in child and "name: gaia-orchestrator" not in child,
           "the child's request carries the orchestrator's identity", host.evidence())
    expect("developer" in child, "the child's request carries no developer identity", host.evidence())


@scenario("E1", "dispatch.born_bound_kernel", "a dispatch to a Gaia agent is born with a contract row, and the "
          "child's first request carries its kernel -- contract, scope, project context, CLI -- naming that row")
def e1_born_bound(host):
    in_child(host, say("HC_E1_CHILD"))
    answered_by_mock(host, "child1")
    opening = first(host, "child1")
    stimulus(opening, "the child never asked the mock", host.evidence())
    found = CONTRACT.search(opening)
    expect(found, "the child's first request carries no contract_id", host.evidence())
    for section in KERNEL_SECTIONS:
        expect(heading(opening, section) == 1, f"the child's first request holds {heading(opening, section)} "
               f"{section} headings, not one", host.evidence())
    rows = {row.get("draft_id") or row.get("contract_id") for row in host.contracts()}
    expect(found.group(1) in rows, f"the kernel's contract {found.group(1)} is not a row in the store",
           sorted(map(str, rows)))
    expect("HC_ACTOR=child1 HC_TURN=1 project=gaia run the scripted steps" in opening,
           "the dispatch prompt did not arrive as sent", host.evidence())


@scenario("B2", "context.whole_at_size", "the child's kernel arrives whole even past 10,000 characters: its last "
          "section is in the first request, with no truncation or spill pointer", tier=2)
def b2_whole_at_size(host):
    in_child(host, say("HC_B2_CHILD"))
    answered_by_mock(host, "child1")
    opening = first(host, "child1")
    stimulus(opening, "the child never asked the mock", host.evidence())
    expect(len(opening) > 10_000, f"the child's first request is only {len(opening)} characters", len(opening))
    expect("# Your CLI" in opening, "the kernel's CLI section did not arrive", host.evidence())
    expect("truncated" not in opening.lower(), "the kernel arrived truncated", host.evidence())


@scenario("E4", "dispatch.two_children", "two dispatches of one agent in a single response are born as two rows, and "
          "each child's kernel names its own", tier=2)
def e4_two_children(host):
    host.script.on("main", 1, parallel(spawn(host.agent("developer"), "HC_ACTOR=childa HC_TURN=1 project=gaia a"),
                                       spawn(host.agent("developer"), "HC_ACTOR=childb HC_TURN=1 project=gaia b")),
                   say())
    host.script.on("childa", 1, shell("echo hc_e4_a"), say("HC_A"))
    host.script.on("childb", 1, shell("echo hc_e4_b"), say("HC_B"))
    host.turn("HC_TURN=1 dispatch two")
    answered_by_mock(host, "childa")
    answered_by_mock(host, "childb")
    a, b = CONTRACT.search(shown(host, "childa")), CONTRACT.search(shown(host, "childb"))
    expect(a and b, "a child's first request carries no contract id", host.evidence())
    expect(a.group(1) != b.group(1), "both children were handed the same contract", a.group(1))


@scenario("E5", "close.valid_settles", "a child that finalizes the contract its kernel names closes clean: the row "
          "holds the declared state and the harness-stamped commands, and the parent learns the state")
def e5_valid_settles(host):
    in_child(host, shell("echo hc_e5_ran"), finalize("BLOCKED", "hc e5 scripted close"))
    answered_by_mock(host, "child1")
    expect(not host.script.misses, "the child's kernel named no contract to finalize", host.script.misses)
    contract, _ = contract_of(first(host, "child1"))
    rows = [row for row in host.contracts() if contract in (row.get("draft_id"), row.get("contract_id"))]
    expect(rows, f"no row for {contract}", host.contracts())
    row = rows[0]
    expect(str(row.get("agent_state") or row.get("plan_status")) == "BLOCKED",
           f"the row closed {row.get('agent_state')!r}, not BLOCKED", row)
    expect("echo hc_e5_ran" in str(row), "the row's commands_run lacks the child's shell call", row)
    parent = shown(host, "main")
    expect("state=BLOCKED" in parent or "closed BLOCKED, conclusion: hc e5 scripted close" in parent,
           "the parent was never told the child closed BLOCKED", host.evidence())


@scenario("E2", "dispatch.refusals", "a dispatch to the host's own general agent, which closes no Gaia contract, is "
          "refused before a child starts, and the refusal names the agent")
def e2_dispatch_refusals(host):
    host.script.on("main", 1, spawn(host.native_agent, "HC_ACTOR=child1 HC_TURN=1 project=gaia run"), say())
    host.script.on("child1", 1, say("HC_E2_CHILD"))
    host.turn("HC_TURN=1 dispatch the host's own agent")
    answered_by_mock(host)
    stimulus(host.script.issued("main"), "the mock issued no dispatch", host.evidence())
    stimulus(len(host.script.of("main")) >= 2, "the dispatch's outcome never returned to the model", host.evidence())
    seen = shown(host)
    expect(f"Dispatch to '{host.native_agent}' refused" in seen or f"Unknown agent: '{host.native_agent}'" in seen,
           "the model was shown no refusal naming the agent", host.evidence())
    expect(not host.script.of("child1"), "a child started under the refused agent", host.evidence())


@scenario("E6", "close.invalid_held", "a child that ends without finalizing is held: its next request is Gaia's "
          "repair prompt naming its contract, and the parent is not told it completed")
def e6_invalid_held(host):
    in_child(host, say("HC_E6_PLAIN_END"))
    answered_by_mock(host, "child1")
    requests = host.script.of("child1")
    stimulus(requests, "the child never asked the mock", host.evidence())
    found = CONTRACT.search(requests[0].context())
    expect(found, "the child carries no contract to be held to", host.evidence())
    expect(len(requests) >= 2, "the child's close was not held: no request after its plain end", host.evidence())
    repair = requests[1].context()
    expect("CONTRACT REJECTED" in repair and found.group(1) in repair,
           "the request after the plain end is not Gaia's repair prompt naming the contract", host.evidence())
    expect("state=COMPLETE" not in shown(host, "main"), "the parent was told the child completed", host.evidence())


@scenario("E7", "resume.continues", "a specialist the orchestrator resumes continues on a contract with its name: "
          "by the result of its first call after the resume, the child holds Gaia's resumed-contract section")
def e7_resume_continues(host):
    first = in_child(host, finalize())
    answered_by_mock(host, "child1")
    handles = []

    def resume_child(seen):
        handles.append(host.child_handle(seen, first.session))
        return resume(host.agent("developer"), handles[-1], "HC_TURN=2 continue the scripted steps")

    host.script.on("main", 2, *host.resume_prelude(), dynamic(resume_child), *host.after_spawn(), say())
    host.script.on("child1", 2, shell("echo hc_e7_resumed"), say("HC_E7_SECOND"))
    host.turn("HC_TURN=2 resume the specialist", session=first.session)
    stimulus(handles and handles[-1], "the orchestrator was shown no child id to resume", host.evidence())
    resumed = [r for r in host.script.of("child1") if r.turn == 2]
    stimulus(len(resumed) >= 2 and "hc_e7_resumed" in resumed[-1].context().replace("echo hc_e7_resumed", ""),
             "the resumed child was never shown its shell call's output", last_shown(host, "child1")[-3000:],
             host.evidence())
    heading = "# Your Contract (resumed)"
    born = host.script.of("child1")[0].context().count(heading)
    expect(resumed[-1].context().count(heading) > born, "the resumed child carries no resumed contract",
           [line[:200] for line in resumed[-1].context().splitlines() if "HC_" in line or "esumed" in line],
           [(t.get("hook"), t.get("event"), t.get("tool"), t.get("blocked")) for t in host.trace()])


def resumed_contract(seen: str) -> tuple[str, str]:
    """The contract the actor's last resumed-contract block names, with the --caller of its kernel."""
    _, heading, block = seen.rpartition("# Your Contract (resumed)")
    contract, caller = CONTRACT.search(block), CALLER.search(seen)
    if not heading or not contract or not caller:
        raise LookupError("no resumed-contract block in the actor's request")
    return contract.group(1), caller.group(1)


@scenario("E7b", "resume.continues_v1", "under a model id Codex's catalog lacks, a specialist continued with send_input, "
          "and again by a new process with resume_agent, writes to the rows that continue its contract, no second row "
          "is born for it, and a continued turn that calls no tool still answers the orchestrator")
def e7b_resume_continues_v1(host):
    host.offer_v1()
    for turn in (2, 3):
        host.script.on("child1", turn, shell(f"echo hc_e7b_ran_{turn}"),
                       finalize(marker=f"hc_e7b_marker_{turn}", named=resumed_contract), say())
    started = in_child(host, finalize(marker="hc_e7b_marker_1"), then=[
        host.v1("send_input", message="HC_TURN=2 continue the scripted steps"), *host.after_spawn(), say()])
    host.script.on("child1", 4, say("HC_E7B_PLAIN"))
    host.script.on("main", 2, host.v1("resume_agent"), host.v1("send_input", message="HC_TURN=3 continue once more"),
                   *host.after_spawn(), host.v1("send_input", message="HC_TURN=4 answer with no tool call"),
                   *host.after_spawn(), say())
    host.turn("HC_TURN=2 resume the specialist in a new process", session=started.session)
    answered_by_mock(host, "child1")
    stimulus("multi_agent_v1.send_input" in host.script.of("main")[0].tool_names(), "Codex offered no multi_agent_v1",
             host.script.of("main")[0].tool_names())
    issued = [call["name"] for call in host.script.issued("main")]
    stimulus(issued == ["spawn_agent", "wait_agent", "send_input", "wait_agent", "resume_agent", "send_input",
                        "wait_agent", "send_input", "wait_agent"],
             "the orchestrator did not issue every agent call", issued)
    sent = last_shown(host).count('"submission_id"')
    expect(sent == 3, f"Codex took {sent} of the three continuations", last_shown(host)[-3000:])
    for turn in (2, 3):
        seen = " ".join(r.context() for r in host.script.of("child1") if r.turn == turn)
        stimulus(f"hc_e7b_ran_{turn}" in seen.replace(f"echo hc_e7b_ran_{turn}", ""),
                 f"the child's shell call of turn {turn} never ran", seen[-3000:])
    born =CONTRACT.search(first(host, "child1"))
    expect(born, "the child's first request names no contract", host.evidence())
    rows = sorted(host.contracts(), key=lambda row: row["id"])
    expect(len(rows) == 3 and rows[0]["contract_id"] == born.group(1)
           and [row["continues_handoff_id"] for row in rows] == [None, rows[0]["id"], rows[1]["id"]],
           "the store does not hold one born row and its two continuations", rows)
    for turn, row in enumerate(rows, 1):
        expect(f"hc_e7b_marker_{turn}" in str(row) and row["agent_state"] == "BLOCKED",
               f"the child's write of turn {turn} is not on the row that turn continues", row)
    told = last_shown(host).count("closed BLOCKED, conclusion: hc scripted close")
    expect(told == 3, f"the orchestrator's waits carried {told} close lines for three closes", last_shown(host)[-3000:])
    expect("HC_E7B_PLAIN" in last_shown(host), "the orchestrator never got the answer of the turn that called no tool",
           last_shown(host)[-3000:])


@scenario("C10","dispatch.ceiling_notice", "a specialist dispatched with ceiling=5 is told, with its fourth tool "
          "call's result, that it is nearing the ceiling, and told once")
def c10_ceiling_notice(host):
    in_child(host, *(shell(f"echo hc_c10_{n}") for n in range(5)),
             prompt="project=gaia ceiling=5 run the scripted steps")
    answered_by_mock(host, "child1")
    seen = last_shown(host, "child1")
    stimulus("hc_c10_4" in seen, "the specialist's five calls did not all run", host.evidence())
    expect("Tool-call ceiling: this is call 4 of 5" in seen, "the specialist was never told it neared its ceiling",
           host.evidence())
    expect(seen.count("Tool-call ceiling:") == 1, "the ceiling notice repeated", host.evidence())
