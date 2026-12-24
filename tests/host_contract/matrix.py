"""Every (scenario, host) cell that does not simply run, with its reason and owner; an unlisted cell runs."""

from __future__ import annotations

from tests.host_contract.contract import Cell

RUN = Cell("run")

OC_HOST_RULES = ("absent",)


# A3, A6 and G3 have no control legs: their stimulus is Gaia's own install, uninstall or gaia_compact_when_idle
# tool, which never happens without Gaia, so their red run is a mutation of the expectation, not a leg.
CELLS: dict[tuple[str, str], Cell] = {
    ("E4", "codex"): Cell("excluded", "Codex's SubagentStart names neither the spawn's call nor its task, so Gaia "
                                      "holds a second spawn of one agent until the first starts; two of one agent in "
                                      "a single response is the case it refuses", "codex map row D04 "
                                      "(test_codex_identity_binding.py::test_a_second_spawn_of_one_agent_type_waits_until_the_first_is_claimed)"),
    **{("E7b", h): Cell("excluded", "multi_agent_v1 is what Codex offers a model outside its catalog; this host has no "
                                    "such tools, and E7 judges its resume", "E7") for h in ("claude_code", "opencode")},
    ("C4c", "claude_code"): Cell("excluded", "Claude Code has no patch tool: Write and Edit each name one file, in "
                                             "`file_path`", "C4a"),
    ("B7", "codex"): Cell("excluded", "Codex gives hooks no environment file, so a specialist's shell inherits Codex's "
                                      "own TMPDIR", "codex map row B05 (codex_parity.py exclusion)"),
    ("G2", "codex"): Cell("run", "the compaction the cell watches for carries Gaia's compact_prompt, which no "
                                 "control leg's child request holds, so its red run is a mutation of the expectation",
                          controls=()),
    ("C7a", "codex"): Cell("run", "Gaia changes no tool id Codex offers: with Gaia absent or mute both actors get the "
                                  "same pinned set (measured), so the pin guards the host version alone", controls=()),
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
    **{("C12", h): Cell("run", "the list is host configuration Gaia's install writes (the agent map in "
                               "`opencode.json`, the agent files' `tools:`); mute hooks cannot change it",
                        controls=("absent",)) for h in ("opencode", "claude_code")},
    ("C12", "codex"): Cell("excluded", "Codex gives an agent no tool list: every actor may call every configured MCP "
                                       "server, and Gaia judges each call as it is made", "F7a"),
    ("F3", "claude_code"): Cell("human", "print mode has no surface to answer the signature question on",
                                "the final sitting"),
    ("F3", "codex"): Cell("later", "`codex exec` rejects every approval request it receives (its own warning, "
                                   "measured under this suite), so Gaia's form has no surface outside the TUI; the "
                                   "form's answers are pinned in tests/hooks/adapters/test_codex_consent.py",
                          "task 1426 (gaia-on-codex order 12, C01 the form as the user sees it)"),
    ("F7", "codex"): Cell("run", "the stimulus is Gaia's own question server started from a shell, which neither "
                                 "control leg can host: absent has no server, and mute silences only the hooks, while "
                                 "the refusal lives in the server", controls=()),
    **{("F7", h): Cell("excluded", "Gaia's MCP question server is Codex's alone; this host asks through its own "
                                   "question tool, judged by F3", "F3") for h in ("claude_code", "opencode")},
    **{("F8", h): Cell("excluded", "the guarantee rests on Codex's sandbox: this host runs a specialist's shell with "
                                   "no sandbox mark a process inherits, so its shells and the user's terminal look "
                                   "alike", "the store-write question in gaia-on-codex task 1424's close (D398)")
       for h in ("claude_code", "opencode")},
    **{(s, h): Cell("excluded", "the run line is Codex's alone: this host reports a call's exit status, so a signed "
                                "step runs as its own retry", "F1a-F1d")
       for s in ("F9", "F10") for h in ("claude_code", "opencode")},
    **{("F11", h): Cell("later", "this host runs no shell in a sandbox that writes a folder its own hooks resolve, "
                                 "and hooks/launch.sh still takes python3 from PATH; that launcher is outside "
                                 "gaia-on-codex task 1424", "the pending row task 1424 proposes for hooks/launch.sh")
       for h in ("claude_code", "opencode")},
    **{("F11b", h): Cell("excluded", "only Codex takes its own shell by name from PATH before a hook runs, and only its "
                                     "shell calls run in a sandbox, so Gaia refuses the plant there alone", "D410")
       for h in ("claude_code", "opencode")},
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
    ("C6a", "claude_code"): Cell("excluded", "under Gaia's install Claude Code 2.1.333 offers an MCP tool only to an "
                                             "agent whose `tools:` names it, and no agent Gaia ships names this one: "
                                             "ToolSearch select:mcp__hc__hc_canary answers 'No matching deferred tools "
                                             "found' (absent leg: the canary is offered and runs; measured in contract "
                                             "afee82e3d9270d0b2.71e0a2d2a55e); the refusal of a command handed to an "
                                             "MCP tool is pinned in tests/hooks/adapters/test_mcp_call_signing.py",
                                 "C7a pins those tool sets; F7a drives a specialist whose `tools:` names a server's"),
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
    return CELLS.get((scenario_id, host), RUN)
