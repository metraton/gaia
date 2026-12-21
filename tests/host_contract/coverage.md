# Coverage

Every guarantee row of the two host maps, with one mark each:

- **covered `<scenario>`**: a scenario in this suite observes the row, and its cell passes in the installed leg and goes red in its control legs.
- **pending `<scenario>`**: the scenario is built and fails on a defect named in `matrix.py`. Its strict xfail turns into a failure the day the defect is fixed.
- **later `<task>`**: the task that delivers the guarantee on this host brings its scenario.
- **final sitting**: only a live sitting with a real model can judge it; the reason is given.
- **open**: the guarantee ships on `release/5.10.0`, but its scenario is not built yet. This suite owes it (plan task 1433). Gate 2455 fails while any row is open.

Sources:

- OpenCode map: `gaia-opencode2-map.md`, contract `a7942e772cba9888f.4aec42ced4a2`.
- Codex map: `gaia-codex-map.md`, contract `a1e98c005ae522d99.78cf73892c3d`.

Map rows are written `OC:` and `CX:`, so they never collide with scenario ids.

Task ids:

| Task | Plan and order | What it delivers |
|---|---|---|
| 1397 | gaia-on-opencode-2, order 7 | OpenCode consent and identity |
| 1398 | gaia-on-opencode-2, order 9 | the OpenCode bridge's trace and the rest of Block B |
| 1432 | gaia-on-codex, order 7 | the D392 floor |
| 1422 | gaia-on-codex, order 8 | birth and context |
| 1423 | gaia-on-codex, order 9 | dispatch |
| 1424 | gaia-on-codex, order 10 | consent |
| 1425 | gaia-on-codex, order 11 | the rest |

## OpenCode 2 (54 rows)

The CC column gives the same scenario's cell on Claude Code.

| Row | OpenCode | CC |
|---|---|---|
| OC:A1 load from the installed folder | covered A1 | covered A1 |
| OC:A2 outside the folder runs bare | open (A4) | open (A4) |
| OC:A3 install refuses an old host | open (A3 stub binary) | n/a |
| OC:A4 doctor reports the load | open | open |
| OC:A5 release gate fails an unloadable tarball | open (the release-gate test runs in the same CI job, but it is no scenario) | n/a |
| OC:A6 uninstall removes the registration | open | open |
| OC:A7 install integrity notice | open | open |
| OC:A8 parity ledger | open (`ledger.py`, X9) | open |
| OC:B1 start maintenance, session registry | covered A1 | covered A1 |
| OC:B2 birth block once | covered B1 | covered B1 (a resume adds only its resume point and a fresh Environment) |
| OC:B3 resume point | open (B5) | open (B5) |
| OC:B4 per-prompt lines | open (B4) | open (B4) |
| OC:B5 heartbeat | open (B4) | open (B4) |
| OC:B6 session end unregisters | open (B6) | open (B6) |
| OC:B7 session TMPDIR | later 1397 | open (B7) |
| OC:B8 skill loads recorded | open (B8) | open (B8) |
| OC:C1 summarizer steering | open (G1) | open (G1) |
| OC:C2 ledger across compaction | open (G1) | open (G1) |
| OC:C3 compacted specialist keeps its kernel | open (G2) | open (G2) |
| OC:C4 compact at idle | open (G3) | open (G3) |
| OC:C5 automatic compaction on | open (G3) | open (G3) |
| OC:D1 every shell command classified | covered C1, C2 | covered C1, C2 |
| OC:D2 code-mode calls judged as direct | open | n/a |
| OC:D3 file writes gated | covered C4a | covered C4a |
| OC:D4 registration not rewritable | covered C4a | covered C4a |
| OC:D5 secret paths refused | covered C5a | covered C5a |
| OC:D6 unnamed tools refused | covered C6a | later 1433 (MCP behind ToolSearch) |
| OC:D7 orchestrator lane | covered C8, C7a | covered C8, C7a |
| OC:D8 no host permission prompt | open (C9) | open (C9) |
| OC:D9 post-tool audit | covered C2 | covered C2 |
| OC:D10 host refusal releases the signature | open (F4) | open (F4) |
| OC:D11 ceiling notice | open (C10) | open (C10) |
| OC:D12 denial reaches the model whole | covered C1 | covered C1 |
| OC:D13 web tools pass the policy | open | open |
| OC:E1 dispatch validated | covered E1 (refusals open: E2) | covered E1 |
| OC:E2 row born at dispatch | covered E1 | covered E1 |
| OC:E3 row bound to the child | covered E1, E5 | covered E1, E5 |
| OC:E4 kernel delivered | covered E1, B2 | covered E1, B2 |
| OC:E5 agents reach the host | covered B3 | covered B3 |
| OC:E6 skills reach the host | open | open |
| OC:E7 writes attributed | covered F5a | covered F5a |
| OC:E8 invalid close held | covered E6 | covered E6 |
| OC:E9 valid close settles | covered E5 | covered E5 |
| OC:E10 parent reads the outcome | covered E5 | covered E5 |
| OC:E11 resumed specialist | open (E7) | open (E7) |
| OC:E12 only the orchestrator dispatches | covered C7a | covered C7a |
| OC:E13 harness record stamped | covered E5 | covered E5 |
| OC:F1 the question is Gaia's | open (F3) | final sitting (print mode has no answer surface) |
| OC:F2 grant binds bytes and turn, spent once | covered F1a, F1b, F1c, F1d | covered F1a, F1b, F1c, F1d |
| OC:F3 no hook changes a command | covered C9a | covered C9a |
| OC:F4 main-session T3 request line | open | open |
| OC:G1 TaskCompleted passes through | open (ledger exclusion) | open |
| OC:G2 SendMessage resume validated | open (ledger exclusion; E7) | open |
| OC:G3 PostCompact, Stop | open (ledger exclusion) | open |

## Codex (75 rows)

| Row | Codex |
|---|---|
| CX:R01 no write outside the folder, no Claude Code wiring | covered A3 |
| CX:R02 a folder outside runs bare | open (A4) |
| CX:R03 untrusted hooks reported | later 1432 |
| CX:R04 hooks run through the launcher | covered A1 |
| CX:R05 session row host=codex | covered A1 |
| CX:R06 uninstall | open |
| CX:R07 version probe writes nothing | open (A3) |
| CX:R08 parity | open (`ledger.py`) |
| CX:B01 the birth block reaches the model, and a resume adds only its resume point and a fresh Environment | covered B1 |
| CX:B02, B04, B08 | later 1422 |
| CX:B03 orchestrator identity in the main session's SessionStart block | later 1423 (B3 needs a dispatched child; the main half is `tests/hooks/adapters/test_codex.py`) |
| CX:B06 start maintenance, `codex exec` headless | covered A1 (the row); headless open (`tests/hooks/test_session_start_detect_headless.py`) |
| CX:B05 child TMPDIR is the launcher's | open (B7, the exclusion's shown behaviour) |
| CX:B07 systemMessage | final sitting: Codex shows it to the user in the TUI and never sends it to the model |
| CX:P01-P05 | later 1422 |
| CX:T01, T03-T08, T10-T12, T16 | later 1422 |
| CX:T02 fault-injection switch | later 1432 |
| CX:T09 hosted web_search | final sitting: OpenAI's backend serves it, and a loopback mock cannot |
| CX:T13, T14 | later 1423 |
| CX:T15 | later 1424 |
| CX:C01-C07 | later 1424 |
| CX:D01-D05, D08-D11, D13, D14 | later 1423 |
| CX:D06 Gaia skills in the catalog | open |
| CX:D07 Gaia agents in the spawn roles | open |
| CX:D12, D18 | open (ledger exclusion) |
| CX:D15 | open (ledger exclusion: no skill load can be seen, so the guard is lifted) |
| CX:D19 | later 1422 |
| CX:D16 Stop measures the answer and beats the heartbeat | open (`tests/hooks/adapters/test_codex_prompt_channel.py`) |
| CX:D17 SessionEnd unregisters the payload's session | covered B6 |
| CX:K01-K04 | later 1422 |
| CX:K05 | later 1423 |
| CX:K06 | open (ledger exclusion) |
| CX:A01 | later 1422 |
| CX:A02 | open (ledger exclusion) |
| CX:A03 no hook fails open | open (A2) |
| CX:S01 MCP server through bin/gaia | later 1424 |
| CX:S02 the shell runs the injected CLI | open |
| CX:S03 a gaia write under the project sandbox | later 1422 |

The main-session orchestrator lane, C8, also passes on Codex. Its row belongs to the dispatch rows of 1423, which own the rest of the lane.

## The blind review's scenarios (reviewer contract `ac7f9a39653f70223.a9d3e6689cf3`)

Each scenario the review derived, with the mark of its cell on each host. M1 and M2 are the `absent` and `mute` legs every run cell carries. M3 is a scenario on every host, and a check inside every scenario.

| Scenario | Claude Code | OpenCode | Codex |
|---|---|---|---|
| A1 load.session_registers | covered | covered | covered |
| A2 every executed call judged | open | later 1398 (the bridge writes no trace line) | open |
| A3 install footprint in the folder | covered | covered | covered (no `.claude` left) |
| A4 outside the folder runs bare | open | open | open |
| B1 birth.block_once | covered (a resume adds only its resume point and a fresh Environment) | covered | covered |
| B2 context.whole_at_size | covered | covered | later 1423 |
| B3 birth.identity_main_only | covered | covered | later 1423 |
| B4 prompt lines once | open | open | later 1422 |
| B5 birth.resume_point | open | open | later 1422 |
| B6 session end unregisters | covered | covered | covered |
| B7 session TMPDIR | open | later 1397 | open (the launcher's TMPDIR, CX:B05) |
| B8 skill load recorded | open | open | later 1422 |
| C1 gate.t3_denied_before_effect | covered | covered | later 1423 |
| C2 gate.t0_runs | covered | covered | later 1423 |
| C3 gate.floors | open | open | open |
| C4 gate.file_write | covered C4a; ordinary files open | covered C4a; ordinary files open | later 1423 |
| C5 gate.secret_file_tools | covered C5a | covered C5a | later 1423 |
| C6 gate.unnamed_tool | later 1433 (ToolSearch step) | covered C6a | later 1423 |
| C7 gate.tool_manifest | covered C7a | covered C7a | later 1423 |
| C8 gate.orchestrator_lane | covered | covered | covered |
| C9 command unchanged, no host prompt | covered C9a; no-prompt half open | covered C9a; no-prompt half open | later 1423 |
| C10 ceiling notice | open | open | later 1423 |
| D1 floor.hook_failure_denies | open | open | open |
| D2 PermissionRequest failure | n/a | n/a | later 1432 |
| D3 ungoverned host reported | n/a | n/a | later 1432 |
| E1 dispatch.born_bound_kernel | covered | covered | later 1423 |
| E2 dispatch.refusals | open | open | later 1423 |
| E3 specialist cannot dispatch | covered C7a | covered C7a | later 1423 |
| E4 dispatch.two_children | covered | covered | later 1423 |
| E5 close.valid_settles | covered | covered | later 1423 |
| E6 close.invalid_held | covered | covered | later 1423 |
| E7 resume.continues | open | open | later 1423 |
| F1 consent.cycle | covered F1a, F1b, F1c, F1d; the answer surface is a final sitting | covered F1a, F1b, F1c, F1d; form route open | later 1424 |
| F2 consent.reject_cancel | open | open | later 1424 |
| F3 consent.question_is_gaias | final sitting (print mode has no answer surface) | open | later 1424 |
| F4 consent.host_refusal_releases | open | open | later 1424 |
| F5 identity.cli_caller | covered F5a | covered F5a | later 1423 |
| G1 compact.main_reentry | open | open | later 1422 |
| G2 compact.child_keeps_contract | open | open | later 1423 |
| G3 compact.scheduled | open | open | excluded (CX:K06) |
