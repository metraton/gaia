"""Helpers every scenario group shares: dispatching a scripted specialist, reading what the model was shown, the
trace lines of one hook."""

from __future__ import annotations

import re

from tests.host_contract.mock_model import dynamic, say, spawn

APPROVAL = re.compile(r"P-[0-9a-f]{32}")
CONTRACT = re.compile(r"contract_id:\s*([0-9a-f]{17}\.[0-9a-f]{12})")


def shown(host, actor: str = "main") -> str:
    """Everything the model was shown across the actor's requests: prompts, injected context, tool results."""
    return " ".join(r.context() for r in host.script.of(actor))


def last_shown(host, actor: str = "main") -> str:
    requests = host.script.of(actor)
    return requests[-1].context() if requests else ""


def lines(host, hook: str, **match) -> list:
    return [line for line in host.trace() if line.get("hook") == hook
            and all(line.get(k) == v for k, v in match.items())]


def in_child(host, *steps, agent: str = "developer", child: str = "child1",
             prompt: str = "project=gaia run the scripted steps", main_turn: int = 1, then=None):
    """Script main to dispatch one specialist that runs *steps*, then take the turn; *then* scripts main's reply."""
    host.script.on("main", main_turn, spawn(host.agent(agent), f"HC_ACTOR={child} HC_TURN=1 {prompt}"),
                   *host.after_spawn(), *(then or [say()]))
    host.script.on(child, 1, *steps, say())
    return host.turn(f"HC_TURN={main_turn} dispatch the specialist")


def registry_while_live(host, into: dict, text: str):
    """A step that copies Gaia's session registry into *into* while the host still runs, then says *text*: a
    one-message host process ends its session, and SessionEnd unregisters it, before the turn returns."""
    def step(seen: str):
        into.update(host.registry())
        return say(text)
    return dynamic(step)


def approvals(text: str) -> list:
    return sorted(set(APPROVAL.findall(text)))
