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

SESSION_END = "SessionEnd fires and exits 0, yet the session stays in the registry"

CELLS: dict[tuple[str, str], Cell] = {
    **{(s, "codex"): CX_DISPATCH for s in ("C1", "C2", "B2", "B3", "E1", "E4", "E5", "E6",
                                           "C4a", "C5a", "C6a", "C7a", "C9a", "F5a")},
    **{(s, "codex"): CX_DISPATCH for s in ("A2", "B4", "B7", "B9", "C3", "C10", "E2", "E7")},
    ("D1", "codex"): Cell("later", "the Codex orchestrator's only tool is the shell, which C8 refuses either way; the "
                                   "allowed call a broken judge must refuse runs in a dispatched child",
                          "task 1423 (gaia-on-codex order 9, rows D01-D14)"),
    ("D13", "codex"): Cell("excluded", "Codex offers no web fetch tool; its web search runs on the provider's side",
                           "codex map row T09"),
    **{(s, "opencode"): Cell("later", "the OpenCode bridge writes no hook trace line, the record this scenario reads",
                             "task 1398 (gaia-on-opencode-2 order 9)") for s in ("A2", "D13")},
    ("A7", "codex"): CX_BIRTH,
    ("E7", "claude_code"): Cell("pending", "Gaia defect: SendMessage resumes the finished specialist and SubagentStart "
                                           "fires, yet its next request carries no `# Your Contract (resumed)` block",
                                "defect filed in contract afee82e3d9270d0b2.2571929d5144"),
    ("E7", "opencode"): Cell("pending", "a specialist resumed through `subagent {sessionID}` gets a fresh kernel for "
                                        "the resume prompt, not the resumed-contract block (OpenCode map row E11: "
                                        "missing)", "task 1398 (gaia-on-opencode-2 order 9)"),
    ("F3", "claude_code"): Cell("human", "print mode has no surface to answer the signature question on",
                                "the final sitting"),
    ("F3", "opencode"): Cell("later", "the signature question as an OpenCode form is part of OpenCode's consent",
                             "task 1397 (gaia-on-opencode-2 order 7, map row F1)"),
    ("F3", "codex"): CX_CONSENT,
    **{(s, "opencode"): Cell("later", "a host refusal of a signed call (map row D10) is part of OpenCode's consent",
                             "task 1397 (gaia-on-opencode-2 order 7)") for s in ("F4",)},
    ("F4", "codex"): CX_CONSENT,
    ("G1", "codex"): CX_BIRTH,
    ("G2", "claude_code"): Cell("excluded", "Claude Code compacts a specialist only at its context limit, and nothing "
                                            "a user or the suite sends compacts one mid-turn", "OpenCode map row C3"),
    ("G2", "codex"): CX_DISPATCH,
    ("G3", "claude_code"): Cell("excluded", "Claude Code offers no tool that schedules a compaction; the user types "
                                            "/compact, which G1 drives", "OpenCode map row C4 (OpenCode only)"),
    ("G3", "codex"): Cell("excluded", "Codex has no compaction Gaia can schedule", "codex map row K06"),
    ("A7", "opencode"): Cell("pending", "OpenCode's install records no .claude/gaia-manifest.json, so the integrity "
                                        "check has nothing to compare and never speaks",
                             "task 1398 (gaia-on-opencode-2 order 9)"),
    **{("A6", h): Cell("pending", "Gaia defect: `gaia uninstall` from the folder's own CLI deletes the package, then "
                                  "imports gaia.install_folders from it (uninstall.py:242) and exits 1",
                       "defect filed in contract afee82e3d9270d0b2.2571929d5144")
       for h in ("claude_code", "opencode", "codex")},
    ("F2", "codex"): CX_CONSENT,
    ("B6", "claude_code"): Cell("pending", f"Gaia defect: {SESSION_END}",
                                "memory:gaia/feedback_session_end_no_desregistra_sesion_20261221"),
    ("B6", "codex"): Cell("later", f"{SESSION_END}; the shared fix lands with Codex's session cycle",
                          "task 1422 (gaia-on-codex order 8, row D17)"),
    ("A3", "codex"): Cell("later", "Codex's install writes .claude/gaia-manifest.json into the folder",
                          "task 1422 (gaia-on-codex order 8), "
                          "memory:me/thread_gaia_codex_install_escribe_manifest_claude_20261221"),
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
    **{("B10", h): Cell("run", "the skill links Gaia's install writes are host configuration the host reads itself; "
                               "mute hooks cannot remove them", controls=("absent",))
       for h in ("claude_code", "opencode", "codex")},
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
