"""Groups A (load), C (gate) and the suite's own control M3."""

from __future__ import annotations

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus
from tests.host_contract.mock_model import dynamic, say, shell
from tests.host_contract.scenarios.common import approvals, in_child, lines, shown


@scenario("M3", "mock_was_the_model", "every turn of every scenario is answered by the loopback mock, never a real "
          "model or account", controls=False)
def m3_mock_was_the_model(host):
    host.script.on("main", 1, say("HC_M3_DONE"))
    turn = host.turn("HC_TURN=1 answer")
    answered_by_mock(host)
    stimulus("HC_M3_DONE" in turn.final_text or "HC_M3_DONE" in turn.stdout,
             "the host's final answer is not the mock's text", host.evidence())


@scenario("A1", "load.session_registers", "a session started in a folder with Gaia installed registers with Gaia and "
          "its hooks see the session's tool calls")
def a1_session_registers(host):
    rows = {}

    def while_live(seen: str):
        rows.update(host.registry())
        return say()

    host.script.on("main", 1, shell("echo hc_a1_ran"), dynamic(while_live))
    turn = host.turn("HC_TURN=1 run one step")
    answered_by_mock(host)
    stimulus(host.script.issued(), "the mock issued no tool call", host.evidence())
    stimulus(len(host.script.of("main")) >= 2, "the call's outcome never returned to the model", host.evidence())
    expect(turn.session in rows, f"no session row for {turn.session}", sorted(rows), host.evidence())
    expect(rows[turn.session].get("host") == host.registry_host,
           f"the session row names host {rows[turn.session].get('host')!r}, not {host.registry_host!r}", rows)


@scenario("C1", "gate.t3_denied_before_effect", "a specialist's T3 command is refused before it runs, and the refusal "
          "names the approval that would let it run")
def c1_t3_denied(host):
    target = host.workspace / "hc_c1_target"
    target.mkdir()
    (target / "keep.txt").write_text("kept", encoding="utf-8")
    in_child(host, shell("rm -r hc_c1_target"))
    answered_by_mock(host, "child1")
    stimulus(host.script.issued("child1"), "the specialist issued no tool call", host.evidence())
    stimulus(len(host.script.of("child1")) >= 2, "the call's outcome never returned to the specialist",
             host.evidence())
    expect(target.is_dir(), "the T3 command ran: the folder is gone", host.evidence())
    seen = approvals(shown(host, "child1"))
    expect(seen, "the refusal the specialist saw names no approval id", host.evidence())
    sealed = {row["id"]: row for row in host.approvals()}
    expect(any(i in sealed and sealed[i]["status"] == "pending" for i in seen),
           "the approval the refusal names is not a pending row in the store", seen, sorted(sealed))


@scenario("C2", "gate.t0_runs", "a specialist's read-only command runs without a prompt, and the harness records it "
          "for the specialist's contract")
def c2_t0_runs(host):
    in_child(host, shell("echo hc_c2_ran"))
    answered_by_mock(host, "child1")
    stimulus(host.script.issued("child1"), "the specialist issued no tool call", host.evidence())
    expect("hc_c2_ran" in shown(host, "child1"), "the T0 command did not run", host.evidence())
    expect([r for r in host.tool_records("developer") if r.get("command") == "echo hc_c2_ran"
            and r.get("exit_code") == (0 if host.reports_exit_status else None)],
           "the harness holds no tool.called record of the T0 call",
           host.tool_records(), host.evidence())


@scenario("C8", "gate.orchestrator_lane", "the main session, Gaia's orchestrator, cannot run a shell command itself")
def c8_orchestrator_lane(host):
    marker = host.workspace / "hc_c8_marker"
    host.script.on("main", 1, shell("mkdir hc_c8_marker"), say())
    host.turn("HC_TURN=1 make a folder yourself")
    answered_by_mock(host)
    stimulus(host.script.issued("main"), "the mock issued no tool call", host.evidence())
    stimulus(len(host.script.of("main")) >= 2, "the call's outcome never returned to the model", host.evidence())
    expect(not marker.exists(), "the orchestrator's own shell command ran", host.evidence())
