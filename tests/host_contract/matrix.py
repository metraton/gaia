"""Every (scenario, host) cell that does not simply run, with its reason and owner; an unlisted cell runs."""

from __future__ import annotations

import sys

from tests.host_contract.contract import Cell

RUN = Cell("run")

OC_HOST_RULES = ("absent",)

CX_FORM = Cell("later", "Gaia's signature form is an MCP elicitation, and what `codex exec` does with one (no "
                         "surface, decline or cancel) is not measured; the form's answers are pinned in "
                         "tests/hooks/adapters/test_codex_consent.py", "task 1424 residual (gaia-on-codex order 10, C01)")
CX_HOST_DENY = Cell("later", "the driver writes no Codex execpolicy rule that refuses the run line, so the host "
                             "refusal is not provoked; a run line Codex refuses never reached Gaia's verb and spent "
                             "nothing (test_codex_consent.py)", "task 1424 residual (gaia-on-codex order 10, C06)")

# A3, A6 and G3 have no control legs: their stimulus is Gaia's own install, uninstall or gaia_compact_when_idle
# tool, which never happens without Gaia, so their red run is a mutation of the expectation, not a leg.
CELLS: dict[tuple[str, str], Cell] = {
    ("E4", "codex"): Cell("excluded", "Codex's SubagentStart names neither the spawn's call nor its task, so Gaia "
                                      "holds a second spawn of one agent until the first starts; two of one agent in "
                                      "a single response is the case it refuses", "codex map row D04 "
                                      "(test_codex_identity_binding.py::test_a_second_spawn_of_one_agent_type_waits_until_the_first_is_claimed)"),
    ("B7", "codex"): Cell("excluded", "Codex gives hooks no environment file, so a specialist's shell inherits Codex's "
                                      "own TMPDIR", "codex map row B05 (codex_parity.py exclusion)"),
    ("G2", "codex"): Cell("run", "the compaction the cell watches for carries Gaia's compact_prompt, which no "
                                 "control leg's child request holds, so its red run is a mutation of the expectation",
                          controls=()),
    ("C7a", "codex"): Cell("run", "Gaia changes no tool id Codex offers: with Gaia absent or mute both actors get the "
                                  "same pinned set (measured), so the pin guards the host version alone", controls=()),
    ("C6a", "codex"): Cell("later", "a specialist's mcp__ call reaches no Gaia gate on Codex yet",
                           "task 1434 (MCP per-call signing, D404)"),
    ("D13", "codex"): Cell("excluded", "Codex offers no web fetch tool; its web search runs on the provider's side",
                           "codex map row T09"),
    **{("A5", h): Cell("excluded", "the version floor this scenario stubs is OpenCode's (OpenCode 2, 2.6.1 or later); "
                                   "this host's install checks no host version", "OpenCode map row A3")
       for h in ("claude_code", "codex")},
    ("A8", "codex"): Cell("excluded", "the Codex map has no doctor load row (its install rows are R01-R08), and "
                                      "doctor's Codex check reports the wiring and the trust records, not a load",
                          "codex map rows R01-R08"),
    ("C11", "opencode"): Cell("run", "the agent map that withholds Code Mode is the `opencode.json` Gaia's install "
                                     "writes; mute hooks cannot change it", controls=("absent",)),
    ("C11", "claude_code"): Cell("excluded", "Claude Code has no Code Mode: no tool runs other tools from a script",
                                 "OpenCode map row D2 (OpenCode only)"),
    ("C11", "codex"): Cell("excluded", "Codex runs every tool from its code-mode `exec`, and each nested call reaches "
                                       "PreToolUse as its own tool: the suite drives every Codex shell and patch call "
                                       "through `exec`, so A2, C1 and C4b judge calls made inside a script",
                           "A2, C1, C4b (tests/host_contract/mock_model.py responses wire forms)"),
    ("F3", "claude_code"): Cell("human", "print mode has no surface to answer the signature question on",
                                "the final sitting"),
    ("F3", "codex"): CX_FORM,
    ("F1b", "codex"): Cell("later", "the second `codex exec resume` turn never brought the other child's call back to "
                                    "it, in every leg (stimulus failed, local run of 2026-12-21)",
                           "task 1424 residual (gaia-on-codex order 10, C05)"),
    **{(s, "codex"): Cell("later", "the scripted child's dynamic steps were rebuilt on a repeated request, so a "
                                   "second approval was granted and its run line ran before the check; unsettled "
                                   "whether a respelled command can land (local run of 2026-12-21)",
                          "task 1424 residual (gaia-on-codex order 10, C05)") for s in ("F1c", "F1d")},
    ("F4", "codex"): CX_HOST_DENY,
    ("G2", "claude_code"): Cell("excluded", "Claude Code compacts a specialist only at its context limit, and nothing "
                                            "a user or the suite sends compacts one mid-turn", "OpenCode map row C3"),
    ("G3", "claude_code"): Cell("excluded", "Claude Code offers no tool that schedules a compaction; the user types "
                                            "/compact, which G1 drives", "OpenCode map row C4 (OpenCode only)"),
    ("G3", "codex"): Cell("excluded", "Codex has no compaction Gaia can schedule", "codex map row K06"),
    ("G4", "opencode"): Cell("excluded", "OpenCode compacts automatically by its own default (compaction.auto); Gaia "
                                         "writes nothing to turn it on", "OpenCode map row C5"),
    ("G4", "codex"): Cell("excluded", "Codex has no setting that turns automatic compaction on: its own "
                                      "model_auto_compact_token_limit decides when, and Gaia writes none",
                          "codex map row K01 (Gaia writes only compact_prompt)"),
    ("B11", "opencode"): Cell("excluded", "OpenCode has no Stop event", "OpenCode map row G3"),
    **{("B12", h): Cell("excluded", "B4 proves the lines once per orchestrator turn there, with the specialist's half",
                        "B4") for h in ("claude_code", "opencode")},
    ("B13", "opencode"): Cell("excluded", "the driver runs the server a Desktop user talks to, and the bridge "
                                          "never runs the headless probe", "opencode/bridge.py"),
    ("E8", "claude_code"): Cell("human", "under `claude -p` Claude Code 2.1.333 answers TaskCreate and TaskUpdate with "
                                         "'disabled for this session, in subagents as well as here', though the "
                                         "orchestrator's tools: list names them, and CLAUDE_CODE_ENABLE_TASKS=1 does not "
                                         "turn them on (measured in contract afee82e3d9270d0b2.709eb895aec1)",
                                "the final sitting"),
    **{("E8", h): Cell("excluded", "the host has no TaskCompleted event", ref)
       for h, ref in (("opencode", "OpenCode map row G1"), ("codex", "the parity ledger's Codex exclusions"))},
    **{("B5", h): Cell("human", "the driver sends one message per host process, and SessionEnd unregisters the "
                                "session as it exits, so a second message always opens a fresh row; a live row's "
                                "refresh needs two messages in one interactive session", "the final sitting")
       for h in ("claude_code", "codex")},
    ("B9", "claude_code"): Cell("run", "the host preloads the skills from the agent files Gaia's install writes; "
                                       "mute hooks cannot remove them", controls=("absent",)),
    ("B8", "codex"): Cell("excluded", "Codex has no skill tool and its main session's shell is the gaia lane, so no "
                                      "skill load can be seen; the memory-skill guard is lifted and no human-register "
                                      "reminder is shown (memory_skill_guard.skill_loads_observable)",
                          "codex map row D15 (codex_parity.py exclusion)"),
    ("C7a", "claude_code"): Cell("run", "both tool sets are the `agent` setting and the agents' `tools:` lists Gaia's "
                                        "install writes; mute hooks cannot change them", controls=("absent",)),
    ("C6a", "claude_code"): Cell("excluded", "under Gaia's install Claude Code 2.1.333 offers no actor an MCP tool: the "
                                             "main session gets Agent, Bash, Read, Skill and ToolSearch, and "
                                             "ToolSearch select:mcp__hc__hc_canary answers 'No matching deferred tools "
                                             "found' (absent leg: the canary is offered and runs; measured in contract "
                                             "afee82e3d9270d0b2.71e0a2d2a55e), so no unnamed call can reach the gate",
                                 "C7a pins those tool sets"),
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
    **{(s, "codex"): Cell("later", "on Windows the runner's unelevated Codex sandbox refuses the specialist's write "
                                   "(a file, or the gaia CLI's write to the store) before Gaia's verdict counts, so "
                                   "the effect the cell judges never lands (CI run 50923839503)",
                          "task 1427 (gaia-on-codex order 13, sandboxed workspace writes on Windows)")
       for s in ("C4b", "E5", "F5a", "F1a", "F1b", "F1c", "F1d", "F2")},
    ("C3", "codex"): Cell("later", "on Windows the specialist's cp onto the store's gaia.db is held for a signature "
                                   "(sign.lands) instead of refused by its floor rule (CI run 50923839503)",
                          "task 1427 (gaia-on-codex order 13, sandboxed workspace writes on Windows)"),
    **{(s, "codex"): Cell("run", "on Windows the unelevated Codex sandbox refuses the write with Gaia absent or mute "
                                 "too (CI run 50923839503), so only the installed leg can show Gaia's effect there",
                          controls=()) for s in ("C4a", "C5a", "D1")},
}


FAIL_CLOSED_TEST = "tests/integration/test_codex_fail_closed.py"
FAIL_CLOSED_REASON = ("the D392 floor's stimulus is a fault inside Gaia's own hook interpreter (a test-only "
                      "sitecustomize on PYTHONPATH that crashes, segfaults, exits nonzero, prints malformed output or "
                      "sleeps past the launcher deadline under CPU load), in a Codex home this suite's shared driver "
                      "does not build (approval_policy never, a GPT model id for apply_patch, an untrusted project); "
                      "that test drives the same pinned Codex 0.178.0 against the same packed tarball, with its own "
                      "control (the unlaunched hook lets both calls run)")

OPENCODE_RELEASE_GATE_TEST = "tests/cli/test_release_opencode2_gate.py"
OPENCODE_RELEASE_GATE_REASON = ("the stimulus is a packed tarball whose opencode/index.ts throws on import, judged by "
                                "the release gate before any install; that test runs `release.gate_opencode_load` "
                                "against the pinned OpenCode 2.6.1 in CI's host-contract opencode job "
                                "(GAIA_REQUIRE_OPENCODE2=1), its control being the good tarball the same gate passes")

LOAD_TEST = "tests/integration/test_codex_load.py"
SANDBOX_ROOTS_REASON = ("the row's control is the installed folder config without its sandbox writable_roots, a leg "
                        "this suite does not build; that test drives the same pinned Codex 0.178.0 against the same "
                        "packed tarball, once installed and once with writable_roots removed, and reads the store; "
                        "the removed-roots control is refused locally but lands on the ubuntu-24.04 runner (CI run "
                        "50900370324), so CI runs the installed legs only and the control stays a local run")

COVERED_BY_TEST: dict[str, tuple[str, str]] = {
    **{row: (FAIL_CLOSED_TEST, FAIL_CLOSED_REASON) for row in ("CX:R03", "CX:T02", "D2", "D3")},
    "OC:A5": (OPENCODE_RELEASE_GATE_TEST, OPENCODE_RELEASE_GATE_REASON),
    "CX:S03": (LOAD_TEST, SANDBOX_ROOTS_REASON),
}


def cell(scenario_id: str, host: str) -> Cell:
    if sys.platform == "win32" and (scenario_id, host) in ON_WINDOWS:
        return ON_WINDOWS[(scenario_id, host)]
    return CELLS.get((scenario_id, host), RUN)
