"""Every scenario against every selected host, in the installed leg and in the absent and mute control legs.

Installed: every stimulus and every expectation holds. Absent and mute: every stimulus still holds and at least one
expectation fails -- the scenario observed Gaia, not the host. A stimulus failure fails the cell in every leg.
"""

from __future__ import annotations

import pytest

import tests.host_contract.scenarios  # noqa: F401  (registers the scenarios)
from tests.host_contract.contract import Expectation


def test_cell(driven):
    scenario, host = driven
    if host.leg == "installed":
        scenario.fn(host)
        return
    with pytest.raises(Expectation):
        scenario.fn(host)
