"""One driver per host; ``DRIVERS`` maps the host name the suite's ``--host`` option takes to its driver."""

from tests.host_contract.hosts.claude_code import ClaudeCode
from tests.host_contract.hosts.codex import Codex
from tests.host_contract.hosts.opencode import OpenCode

DRIVERS = {driver.name: driver for driver in (ClaudeCode, OpenCode, Codex)}
