"""Every (scenario, host) cell that does not simply run, with its reason and owner; an unlisted cell runs."""

from __future__ import annotations

import sys

from tests.host_contract.contract import Cell

RUN = Cell("run")

CX_DISPATCH = Cell("later", "Codex has no Gaia dispatch yet; the scripted child needs the multi_agent spawn wire",
                   "task 1423 (gaia-on-codex order 9, rows D01-D14)")
OC_HOST_RULES = ("absent",)

CX_BIRTH = Cell("later", "Codex's birth and per-prompt context are not delivered to the model yet",
                "task 1422 (gaia-on-codex order 8, rows B01-B04, P01-P05)")

CX_CONSENT = Cell("later", "Codex has no Gaia signature cycle yet, and its consent runs in a dispatched child",
                  "task 1424 (gaia-on-codex order 10, rows C01-C07)")

SESSION_END = ("pending", "Gaia defect: SessionEnd fires and exits 0, yet the session stays in the registry "
                          "(session_end_hook.py hands end_session the CLAUDE_SESSION_ID variable, not the event's "
                          "session id)", "defect filed in contract afee82e3d9270d0b2.d1d2aa8a5664")

CELLS: dict[tuple[str, str], Cell] = {
    **{(s, "codex"): CX_DISPATCH for s in ("C1", "C2", "B2", "B3", "E1", "E4", "E5", "E6",
                                           "C4a", "C5a", "C6a", "C7a", "C9a", "F5a")},
    **{(s, "codex"): CX_DISPATCH for s in ("B4", "B9", "C3", "E2")},
    ("F2", "codex"): CX_CONSENT,
    **{("B6", h): Cell(*SESSION_END) for h in ("claude_code", "codex")},
    ("B4", "claude_code"): Cell("pending", "Gaia defect: the preferences line also rides on the background "
                                           "task notification that carries a specialist's result, a prompt that is "
                                           "no user message", "defect filed in contract afee82e3d9270d0b2.d1d2aa8a5664"),
    ("B9", "claude_code"): Cell("run", "the host preloads the skills from the agent files Gaia's install writes; "
                                       "mute hooks cannot remove them", controls=("absent",)),
    ("B9", "opencode"): Cell("pending", "an OpenCode child's birth holds the skill catalog, not the bodies its agent's "
                                        "skills: list preloads, though opencode_parity counts skills at birth as "
                                        "transported", "task 1398 (gaia-on-opencode-2 order 9)"),
    ("B8", "codex"): Cell("later", "the mock has no Codex skill call and Codex's skill-load record is not wired",
                          "task 1422 (gaia-on-codex order 8, row D15)"),
    **{(s, "codex"): CX_CONSENT for s in ("F1a", "F1b", "F1c", "F1d")},
    **{("F1d", h): Cell("pending", "a grant for `rm -r x` also runs `rm -r x ` (trailing space): the grant matcher "
                                   "strips the command before comparing bytes (approval_scopes.py)",
                        "defect filed in contract afee82e3d9270d0b2.938347dd8fd6") for h in ("claude_code", "opencode")},
    ("C4a", "opencode"): Cell("pending", "a specialist's write-tool call onto opencode.json landed (the file now holds "
                                         "the written text); OpenCode 2's write tool is not refused on the registration",
                              "task 1397 (gaia-on-opencode-2 order 7)"),
    ("C7a", "claude_code"): Cell("run", "both tool sets are the `agent` setting and the agents' `tools:` lists Gaia's "
                                        "install writes; mute hooks cannot change them", controls=("absent",)),
    ("C6a", "claude_code"): Cell("later", "Claude Code offers an MCP tool only to the main session, behind ToolSearch's "
                                          "deferred loading, and no specialist is offered one; the ToolSearch step is "
                                          "not scripted yet", "task 1433 (this suite, remaining scenarios)"),
    ("B1", "codex"): CX_BIRTH,
    ("B1", "claude_code"): Cell("pending", "Gaia defect: a resumed session whose startup birth block is still in "
                                           "context gets a second SessionStart block (source: resume) repeating "
                                           "Workspace, Environment and For the summarizer",
                                "memory:gaia/feedback_claude_code_resume_duplica_el_bloque_de_arranque_20261221"),
    ("C8", "opencode"): Cell("run", "the main session's shell rule is host configuration Gaia's install writes into "
                                    "opencode.json (agent map), which a mute plugin cannot silence",
                             controls=OC_HOST_RULES),
    ("B3", "opencode"): Cell("run", "identities are the agent map Gaia's install writes into opencode.json; a mute "
                                    "plugin cannot silence them", controls=OC_HOST_RULES),
    ("B3", "claude_code"): Cell("run", "identities are the `agent` setting and .claude/agents files Gaia's install "
                                       "writes; mute hooks cannot silence them", controls=("absent",)),
}


ON_WINDOWS: dict[tuple[str, str], Cell] = {
    ("C8", "codex"): Cell("excluded", "on Windows the orchestrator's mkdir left no folder without Gaia too (absent "
                                      "and mute legs, CI run 50850403233): the folder config carries no [windows] "
                                      "sandbox key, so the effect cannot show Gaia's refusal; the Linux leg proves C8",
                          "task 1427 (gaia-on-codex order 13, sandboxed workspace writes on Windows)"),
}


def cell(scenario_id: str, host: str) -> Cell:
    if sys.platform == "win32" and (scenario_id, host) in ON_WINDOWS:
        return ON_WINDOWS[(scenario_id, host)]
    return CELLS.get((scenario_id, host), RUN)
