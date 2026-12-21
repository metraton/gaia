"""Group B (the session's life): the session's row while it lives and after the user ends it."""

from __future__ import annotations

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus, wait_for
from tests.host_contract.mock_model import dynamic, say


@scenario("B6", "session.end_unregisters", "a session the user ends leaves Gaia's session registry")
def b6_end_unregisters(host):
    live = {}

    def while_live(seen: str):
        live.update(host.registry())
        return say("HC_B6_DONE")

    host.script.on("main", 1, dynamic(while_live))
    turn = host.turn("HC_TURN=1 one message")
    answered_by_mock(host)
    stimulus(turn.session, "the host named no session", host.evidence())
    expect(turn.session in live, "the session was not registered while it ran", sorted(live))
    host.end(turn.session)
    expect(wait_for(lambda: turn.session not in host.registry(), 30), "the ended session is still registered",
           host.registry().get(turn.session), host.evidence())
