"""Which (scenario, host) cells run, and why every other cell does not.

A cell not listed in ``CELLS`` runs. ``pending`` cells run as a strict expected failure, so the commit that lands
their owner turns them into an unexpected pass and forces this table to change with it. ``excluded`` and ``human``
cells never run; coverage.md prints them with their reason.
"""

from __future__ import annotations

from tests.host_contract.contract import Cell

RUN = Cell("run")

CX_DISPATCH = Cell("later", "Codex has no Gaia dispatch yet; the scripted child needs the multi_agent spawn wire",
                   "gaia-on-codex order 9 (rows D01-D14)")
OC_HOST_RULES = ("absent",)

CX_BIRTH = Cell("later", "Codex's birth and per-prompt context are not delivered to the model yet",
                "gaia-on-codex order 8 (rows B01-B04, P01-P05)")

CELLS: dict[tuple[str, str], Cell] = {
    **{(s, "codex"): CX_DISPATCH for s in ("C1", "C2", "B2", "B3", "E1", "E4", "E5", "E6")},
    ("B1", "codex"): CX_BIRTH,
    ("C8", "opencode"): Cell("run", "the main session's shell rule is host configuration Gaia's install writes into "
                                    "opencode.json (agent map), which a mute plugin cannot silence",
                             controls=OC_HOST_RULES),
    ("B3", "opencode"): Cell("run", "identities are the agent map Gaia's install writes into opencode.json; a mute "
                                    "plugin cannot silence them", controls=OC_HOST_RULES),
    ("B3", "claude_code"): Cell("run", "identities are the `agent` setting and .claude/agents files Gaia's install "
                                       "writes; mute hooks cannot silence them", controls=("absent",)),
}


def cell(scenario_id: str, host: str) -> Cell:
    return CELLS.get((scenario_id, host), RUN)
