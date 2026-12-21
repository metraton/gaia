"""Group G (compaction): Gaia steers the summary and re-enters the session the compaction leaves."""

from __future__ import annotations

import json
import sys
import threading

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus, wait_for
from tests.host_contract.hosts.base import REPO
from tests.host_contract.mock_model import dynamic, say, shell, tool
from tests.host_contract.scenarios.common import CONTRACT, in_child

STEERING = "Backed changes not yet stored"


@scenario("G1", "compact.main_reentry", "compacting the main session shows the summarizer Gaia's steering (the "
          "backed changes to carry), closes the compaction's bracket where the host reports its end, and the "
          "session's next request carries Gaia's birth block for a compact with the session's resume point")
def g1_compact_reentry(host):
    host.script.on("main", 1, say("HC_G1_ONE"))
    host.script.on("main", 2, say("HC_G1_TWO"))
    first = host.turn("HC_TURN=1 open the session")
    stimulus(first.session, "the first turn named no session", host.evidence())
    asked = len(host.script.requests)
    host.compact(first.session)
    during = host.script.requests[asked:]
    host.turn("HC_TURN=2 after the compaction", session=first.session)
    answered_by_mock(host)
    stimulus(during, "the compaction never asked the mock for a summary", host.evidence())
    after = [r for r in host.script.of("main") if r.turn == 2]
    stimulus(after, "the turn after the compaction never reached the mock", host.evidence())
    expect(any(STEERING in r.context() for r in during), "the summarizer was not shown Gaia's steering",
           [r.context()[-2000:] for r in during])
    expect("(source: compact)" in after[0].context(), "the request after the compaction carries no compact birth",
           after[0].context()[:3000])
    expect("## Resume point" in after[0].context(), "the compact birth carries no resume point",
           after[0].context()[-3000:])
    if host.reports_compaction_end:
        bracket = host.data / "session" / "active" / f"{first.session}.compacting"
        expect(not bracket.exists(), "the compaction's bracket is still open after the host reported its end")


@scenario("G5", "compact.resume_point", "the resume point recorded for the main session reaches its first request "
          "after a compaction, under ## Resume point")
def g5_resume_point(host):
    note = "HC_G5_NOTE the work stands at step two"
    host.script.on("main", 1, say("HC_G5_ONE"))
    host.script.on("main", 2, say("HC_G5_TWO"))
    first = host.turn("HC_TURN=1 open the session")
    stimulus(first.session, "the first turn named no session", host.evidence())
    # The source checkout's CLI writes it, so the absent leg, which has no installed one, gets the same stimulus.
    wrote = host.run([sys.executable, str(REPO / "bin" / "gaia"), "session", "resume-point", "set",
                      "--session-id", first.session, "--text", note])
    stimulus(wrote["exit"] == 0, "gaia could not record the resume point", wrote["stderr"][-1500:])
    host.compact(first.session)
    host.turn("HC_TURN=2 after the compaction", session=first.session)
    answered_by_mock(host)
    after = [r for r in host.script.of("main") if r.turn == 2]
    stimulus(after, "the turn after the compaction never reached the mock", host.evidence())
    seen = after[0].context()
    expect("## Resume point" in seen, "the request after the compaction carries no resume point", seen[:3000])
    expect(note in seen, "the resume point does not carry the recorded note", seen[seen.find("## Resume point"):][:1500])


@scenario("G2", "compact.child_keeps_contract", "a specialist compacted in the middle of its turn keeps its contract: "
          "its first request after the compaction still names the contract it was born with")
def g2_child_keeps_contract(host):
    posted = []

    def compact_mid_turn(seen):
        posted.append(threading.Thread(target=lambda: posted.append(host.compact_children()), daemon=True))
        posted[0].start()
        return shell("sleep 4")

    in_child(host, dynamic(compact_mid_turn), shell("echo hc_g2_after"))
    answered_by_mock(host, "child1")
    child = [r for r in host.script.requests if r.actor == "child1"]
    asks = [host.compaction_prompt in r.context() for r in child]
    stimulus(any(asks), "the specialist was never compacted", posted[1:], host.evidence())
    born = CONTRACT.search(child[0].context())
    later = [r for r, ask in zip(child[asks.index(True):], asks[asks.index(True):]) if not ask]
    stimulus(later, "the specialist made no request after the compaction", host.evidence())
    expect(born, "the specialist was born with no contract to keep", host.evidence())
    expect(born.group(1) in later[0].context(), "the specialist's request after the compaction lost its contract",
           later[0].context()[:3000])


@scenario("G4", "compact.auto_on", "a session in the folder turns automatic compaction on: with autoCompactEnabled "
          "taken out of the folder's local settings, the next session puts it back as true")
def g4_auto_compact_on(host):
    settings = json.loads(host.settings.read_text(encoding="utf-8")) if host.settings.is_file() else {}
    settings.pop("autoCompactEnabled", None)
    host.settings.parent.mkdir(parents=True, exist_ok=True)
    host.settings.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    host.script.on("main", 1, say("HC_G4_DONE"))
    host.turn("HC_TURN=1 open a session")
    answered_by_mock(host)
    after = json.loads(host.settings.read_text(encoding="utf-8")) if host.settings.is_file() else {}
    expect(after.get("autoCompactEnabled") is True, "the session left automatic compaction unset",
           after.get("autoCompactEnabled"))


@scenario("G3", "compact.scheduled", "a compaction the main session schedules with Gaia's compact-when-idle tool runs "
          "once the turn ends, steered like any other", controls=False)
def g3_compact_scheduled(host):
    host.script.on("main", 1, tool("gaia_compact_when_idle", {}), say("HC_G3_DONE"))
    host.turn("HC_TURN=1 schedule a compaction")
    answered_by_mock(host)
    asked = len(host.script.requests)
    stimulus(host.script.issued("main"), "the mock issued no tool call", host.evidence())
    ran = wait_for(lambda: [r for r in host.script.requests[asked:] if STEERING in r.context()], 60)
    expect(ran, "no compaction ran after the turn ended", [r.context()[-1500:] for r in host.script.requests[asked:]])
