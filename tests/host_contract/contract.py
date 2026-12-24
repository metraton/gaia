"""The scenario layer: the registry, ``stimulus`` (held in every leg) and ``expect`` (Gaia's guarantee); see README."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

MOCK_TEXT = re.compile(r"HC_[A-Z0-9_]+(?: scripted summary)?")


class Expectation(AssertionError):
    """A Gaia guarantee did not hold."""


class Stimulus(AssertionError):
    """The provocation never reached the host, so the run proves nothing either way."""


def expect(condition, message, *evidence) -> None:
    if not condition:
        raise Expectation(message, *evidence)


def stimulus(condition, message, *evidence) -> None:
    if not condition:
        raise Stimulus(message, *evidence)


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    guarantee: str
    fn: Callable
    tier: int = 1
    controls: bool = True

    @property
    def label(self) -> str:
        return f"{self.id}-{self.name}"


SCENARIOS: dict[str, Scenario] = {}


def scenario(id: str, name: str, guarantee: str, *, tier: int = 1, controls: bool = True):
    """Register a scenario; ``controls=False`` only for a control-of-the-suite scenario (M3) that holds in every leg."""

    def register(fn):
        if id in SCENARIOS:
            raise ValueError(f"scenario {id} registered twice")
        SCENARIOS[id] = Scenario(id, name, guarantee, fn, tier, controls)
        return fn

    return register


CONTROL_LEGS = ("absent", "mute")


@dataclass
class Cell:
    """What the suite does with one (scenario, host): ``run``, ``pending``, ``later``, ``excluded`` or ``human``."""

    kind: str
    reason: str = ""
    owner: str = ""
    controls: tuple = CONTROL_LEGS


def answered_by_mock(host, actor: str = "main") -> None:
    """M3: the turn was answered by the scripted mock and nothing it did not script was asked of it."""
    stimulus(host.script.of(actor), f"the mock received no request for actor {actor}", host.evidence())
    stimulus(not host.script.unscripted, "the host asked the mock for turns nothing scripted",
             host.script.unscripted)
    foreign = [t.final_text for t in host.turns if MOCK_TEXT.sub("", t.final_text).strip()]
    stimulus(not foreign, "a turn ended on text the mock never wrote: another model answered", foreign)


def wait_for(probe: Callable, seconds: float = 60, every: float = 0.5):
    """Poll *probe* until it returns a truthy value or *seconds* pass; returns its last value."""
    deadline = time.monotonic() + seconds
    value = probe()
    while not value and time.monotonic() < deadline:
        time.sleep(every)
        value = probe()
    return value
