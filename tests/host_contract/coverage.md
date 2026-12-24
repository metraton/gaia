# Coverage

Every guarantee row of the two host maps, with one mark each:

- **covered `<scenario>`**: a scenario in this suite observes the row, and its cell passes in the installed leg and goes red in its control legs.
- **pending `<scenario>`**: the scenario is built and fails on a defect or a missing piece named in `matrix.py`. Its strict xfail turns into a failure the day it is fixed.
- **covered by `<test>`**: a named test outside this suite drives the real host for the row, because its stimulus cannot be a cell; `matrix.py` `COVERED_BY_TEST` says why.
- **later `<task>`**: the task that delivers the guarantee on this host brings its scenario.
- **excluded**: the host has no surface for the row; the reason is given.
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
| OC:A2 outside the folder runs bare | covered A4 | covered A4 |
| OC:A3 install refuses an old host | covered A5 (a stub `opencode` reporting 1.18.32; no controls) | n/a |
| OC:A4 doctor reports the load | covered A8 (OpenCode plugin load passes the logged load and the build Gaia's plugin pinned for the session) | covered A8 (Hooks active & fresh passes the build the session pinned) |
| OC:A5 release gate fails an unloadable tarball | covered by tests/cli/test_release_opencode2_gate.py (matrix.py COVERED_BY_TEST) | n/a |
| OC:A6 uninstall removes the registration | covered A6 | covered A6 |
| OC:A7 install integrity notice | covered A7 (`.opencode/gaia-manifest.json`) | covered A7 |
| OC:A8 parity ledger | covered `ledger.py` (X9) | n/a |
| OC:B1 start maintenance, session registry | covered A1 | covered A1 |
| OC:B2 birth block once | covered B1 | covered B1 (a resume adds only its resume point and a fresh Environment) |
| OC:B3 resume point | covered G5 | covered G5 |
| OC:B4 per-prompt lines | covered B4 | covered B4 (the notification turn counts as an orchestrator turn) |
| OC:B5 heartbeat | covered B5 | final sitting (one message per `claude -p` process, and SessionEnd unregisters it on exit) |
| OC:B6 session end unregisters | covered B6 | covered B6 |
| OC:B7 session TMPDIR | covered B7 | covered B7 |
| OC:B8 skill loads recorded | covered B8 | covered B8 |
| OC:C1 summarizer steering | covered G1 | covered G1 |
| OC:C2 ledger across compaction | covered G1 | covered G1 |
| OC:C3 compacted specialist keeps its kernel | covered G2 | excluded G2 (nothing compacts a Claude Code specialist mid-turn) |
| OC:C4 compact at idle | covered G3 | excluded G3 (no tool schedules a compaction) |
| OC:C5 automatic compaction on | excluded G4 (the host's own default, `compaction.auto`; Gaia writes nothing) | covered G4 |
| OC:D1 every shell command classified | covered C1, C2, A2 | covered C1, C2, A2 |
| OC:D2 code-mode calls judged as direct | covered C11 (absent control: under Gaia's install no actor is offered Code Mode, even with an MCP server configured; the bridge's verdict on a code-mode call is unit-tested in `tests/opencode/test_v2_gate_coverage.py`) | n/a |
| OC:D3 file writes gated | covered C4a, C4b, C4c (OpenCode offers `patch` only to a model with a GPT name, so C4c alone names one) | covered C4a, C4b; excluded C4c (no patch tool) |
| OC:D4 registration not rewritable | covered C4a | covered C4a |
| OC:D5 secret paths refused | covered C5a | covered C5a |
| OC:D6 MCP calls signed per call; tools that are not MCP and Gaia does not name refused | covered F7a (a change is signed as its exact call and a read runs free, on the server and tool OpenCode's own registry and server list report), C6a (`opencode_worktree_remove`, and a shell command handed to an MCP tool, stay refused), C12 (a specialist is offered only the MCP tools its definition lists) | covered F7a, C12; excluded C6a (an MCP tool is offered only to an agent whose `tools:` names it; C7a pins the tool sets) |
| OC:D7 orchestrator lane | covered C8, C7a | covered C8, C7a |
| OC:D8 no host permission prompt | covered C2 (an `ask` would hold the server session, and C2's call returns) | covered C2 (`claude -p` has no prompt surface, so a call the host would ask for is refused, and C2's call runs) |
| OC:D9 post-tool audit | covered C2 | covered C2 |
| OC:D10 host refusal releases the signature | covered F4 | covered F4 |
| OC:D11 ceiling notice | covered C10 | covered C10 |
| OC:D12 denial reaches the model whole | covered C1 | covered C1 |
| OC:D13 web tools pass the policy | covered D13 | covered D13 |
| OC:E1 dispatch validated | covered E1, E2 | covered E1, E2 |
| OC:E2 row born at dispatch | covered E1 | covered E1 |
| OC:E3 row bound to the child | covered E1, E5 | covered E1, E5 |
| OC:E4 kernel delivered | covered E1, B2 | covered E1, B2 |
| OC:E5 agents reach the host | covered B3 | covered B3 |
| OC:E6 skills reach the host | covered B10, B9 | covered B10, B9 |
| OC:E7 writes attributed | covered F5a | covered F5a |
| OC:E8 invalid close held | covered E6 | covered E6 |
| OC:E9 valid close settles | covered E5 | covered E5 |
| OC:E10 parent reads the outcome | covered E5 | covered E5 |
| OC:E11 resumed specialist | covered E7 | covered E7 |
| OC:E12 only the orchestrator dispatches | covered C7a | covered C7a |
| OC:E13 harness record stamped | covered E5 | covered E5 |
| OC:F1 the question is Gaia's | covered F3 | final sitting (print mode has no answer surface) |
| OC:F2 grant binds bytes and turn, spent once | covered F1a, F1b, F1c, F1d, F2 | covered F1a, F1b, F1c, F1d, F2 |
| OC:F3 no hook changes a command | covered C9a | covered C9a |
| OC:F4 main-session T3 request line | covered F6 | covered F6 |
| OC:G1 TaskCompleted passes through | excluded (no OpenCode event) | final sitting E8 (`claude -p` disables TaskCreate and TaskUpdate, measured) |
| OC:G2 SendMessage resume validated | excluded (no OpenCode event) | covered E7 |
| OC:G3 PostCompact, Stop | excluded (no OpenCode event) | covered G1 (PostCompact), B11 (Stop) |

## Codex (75 rows)

**Every Codex consent row (CX:C01-C07, and F1 to F11b below) holds only for a call Gaia's hooks see.** A script hidden from them can write the store and forge the approval, and a planted shell can run outside the sandbox. Both are accepted for 5.10.0 and stated to the user in [INSTALL.md, The limit of a signature on Codex](../../INSTALL.md#the-limit-of-a-signature-on-codex). No cell here observes the forgery.

On Windows every Codex cell runs as on Linux, controls included, under Codex's unelevated sandbox. A shell there reads as sandboxed to `gaia/approvals/host_sandbox.py` ("a token with restricting SIDs", F7 and F8), while the question server Codex starts outside it does not. The sandbox's token drops Administrators, so it reaches only a folder that grants the user's own account: `hosts/base.py::admit_user` adds that grant to the scenario folder and read access to its parents, which pytest's temp folders lack and a user's folder has. Three stimuli take a Windows form: a `.cmd` file that calls another replaces the make target (F8, F9), an `.exe` replaces the planted shell script (F11), and a `.cmd` one does in F10.

| Row | Codex |
|---|---|
| CX:R01 no write outside the folder, no Claude Code wiring | covered A3 |
| CX:R02 a folder outside runs bare | covered A4 |
| CX:R03 untrusted hooks reported | covered by tests/integration/test_codex_fail_closed.py (matrix.py COVERED_BY_TEST) |
| CX:R04 hooks run through the launcher | covered A1 |
| CX:R05 session row host=codex | covered A1 |
| CX:R06 uninstall | covered A6 |
| CX:R07 version probe writes nothing | covered A3 (the footprint spans CODEX_HOME) |
| CX:R08 parity | covered `ledger.py` |
| CX:B01 the birth block reaches the model, and a resume adds only its resume point and a fresh Environment | covered B1 |
| CX:B02 injected context arrives whole | covered B2 (the child's kernel); the main block's limit is lifted by `additionalContextLimit: 0`, pinned in `tests/cli/test_codex_install.py` |
| CX:B04 the CLI by the injected absolute path; CX:B08 a resume birth carries only its resume point | covered B1 (a fork birth is not driven here; the map leaves it to gaia-on-codex order 12) |
| CX:B03 orchestrator identity in the main session's SessionStart block | covered B3 |
| CX:B06 start maintenance, `codex exec` headless | covered A1 (the row), B13 (headless) |
| CX:B05 child TMPDIR is the launcher's | excluded B7 (ledger exclusion: Codex gives hooks no environment file, so a shell inherits Codex's own TMPDIR) |
| CX:B07 systemMessage | final sitting: Codex shows it to the user in the TUI and never sends it to the model |
| CX:P01 heartbeat on every prompt | final sitting (B5: one message per `codex exec`, and SessionEnd unregisters it on exit; unit-tested in `tests/hooks/adapters/test_codex_prompt_channel.py`) |
| CX:P02-P04 preferences, notifications due, memory changed | covered B12 (the per-prompt channel, read by its preferences line as OC:B4 is; each line once is unit-tested in `tests/hooks/adapters/test_codex_prompt_channel.py`) |
| CX:P05 conclusions of closed specialists | covered E5 (the close line arrives on the orchestrator's `wait_agent`), B4 |
| CX:T01, T03-T08, T11, T16 | covered C1, C3, C4a, C4b, C4c, C5a, C9a, C10, A2 |
| CX:T10 MCP calls reach the gate and sign per call | covered F7a (the change is refused, then signed and run once through Codex's own MCP prompt), C6a (a shell command handed to an MCP tool is refused). What Codex reports about an MCP call, and that it reports no failure or refusal, is measured by `tests/integration/test_mcp_host_payloads.py`; the grant's match, its single use and the prompt's answer are pinned in `tests/hooks/adapters/test_mcp_call_signing.py` |
| CX:T12 the main session only dispatches, reads and runs `gaia` | covered C8 |
| CX:T02 fault-injection switch | covered by tests/integration/test_codex_fail_closed.py (matrix.py COVERED_BY_TEST) |
| CX:T09 hosted web_search | final sitting: OpenAI's backend serves it, and a loopback mock cannot (D13 excluded) |
| CX:T13, T14 | covered E1, E2 |
| CX:T15 | covered by `tests/hooks/adapters/test_codex_consent.py` (a `request_user_input_async` naming an approval is refused for the orchestrator and a child) |
| CX:C01-C07 | covered F1a, F1b, F1c, F1d, F2, F4, F6, F7, F8, F9, F10, F11, within [the limit](../../INSTALL.md#the-limit-of-a-signature-on-codex) (the granted step runs through the run line, which names the recorded Python and the package's `bin/gaia` by absolute path); a `gaia` or `python3` written into `.venv/bin` or `node_modules/.bin` ahead on PATH by four visible routes, a recorded program that cannot run, and an install that finds only a Python the sandbox can write are pinned in `tests/hooks/adapters/test_codex_path_ahead.py` and `tests/cli/test_codex_install.py`; Claude Code and OpenCode approving and spending under both marks in `tests/integration/test_hardened_container_consent.py`; the form's answers (approve, reject, decline, dismiss, free text, no answer, forged, unrecorded), a shell-started server under three spellings, the respelled commands, the recorded exit 3 and 0, the PermissionRequest matrix, a refused call's unspent grant, the five routes a sandboxed shell tries to approve by, a sibling's borrowed run line under four spellings, a run no host event admitted, fourteen respellings of the run line (a bare `gaia`, a bare or workspace Python and one without `-I` among them), a sibling taking a left admission under three spellings, a polling sibling against the requester's own run, the run line inside the sandbox, the step's fixed shell against a planted `bash` and `BASH_ENV`, the five grant revivals refused inside the sandbox, a terminal with `no_new_privs` alone approving while one with the sandbox's marks is told where to approve, and the sandbox reading on unreadable marks, on a child user namespace, on the Codex session record and on every Windows API error are pinned in `tests/hooks/adapters/test_codex_consent.py`; F3 (the form as the user answers it) is later 1426, since `codex exec` rejects every approval request |
| CX:D01-D05, D08-D11, D13, D14 | covered E1, E2, E5, E6, E7, B9, F5a; D04's one unstarted spawn per agent is excluded from E4 (`matrix.py`) and pinned, with its 30 s release, in `tests/hooks/adapters/test_codex_identity_binding.py`; two children under one task name is excluded from E7, since Codex refuses the second ("agent path ... already exists", measured in `tests/integration/test_codex_fail_closed.py`), so a `followup_task` target names one contract |
| Codex multi_agent_v1 continuations (no map row) | covered E7b: under a model id Codex does not know, a child continued with `send_input`, and by a new `codex exec` process with `resume_agent` then `send_input`, writes to the rows that continue its contract, and a last turn that calls no tool opens no row while its answer still reaches the orchestrator's wait. The payload of every `multi_agent_v1` tool is measured by `tests/integration/test_codex_v1_agent_tools.py`; the refusals (an unbound agent, another spelling, a specialist's call), the once-only close lines on its `wait_agent` and `close_agent`'s settling of the row are pinned in `tests/hooks/adapters/test_codex_identity_binding.py` |
| CX:D06 Gaia skills in the catalog | covered B10 |
| CX:D07 Gaia agents in the spawn roles | covered B3 |
| CX:D12, D18 | excluded (ledger exclusion: no Codex event) |
| CX:D15 | excluded (ledger exclusion: no skill load can be seen, so the guard is lifted) |
| CX:D19 dead dispatched turns are reaped | covered A1 (start maintenance runs at every Codex start, as CX:B06; the reap of a dead session's turn is unit-tested in `tests/hooks/adapters/test_codex.py`) |
| CX:D16 Stop measures the answer and beats the heartbeat | covered B11 (the measure and the heartbeat are unit-tested in `tests/hooks/adapters/test_codex_prompt_channel.py`) |
| CX:D17 SessionEnd unregisters the payload's session | covered B6. Codex stops a SessionEnd hook after 3 s. On Windows that can pass before Gaia's code starts, so Gaia also watches the Codex process and unregisters its sessions when it ends. There the cell ends two sessions, the second with a SessionEnd command Codex always kills, and requires both rows to leave. On both systems it also asserts that a row left behind counts as live at 1 minute and no longer at 30. Not covered: a session that ends while its Codex process goes on, such as a new session in the same TUI or one of several in an app-server. The watcher acts only when the process ends, so only the SessionEnd hook or the 30 minutes take that row, and whether Codex fires SessionEnd there is not measured |
| CX:K01-K04 compact_prompt, ledger, bracket, compact birth | covered G1 |
| CX:K05 a compacted child gets its kernel back | covered G2 (no controls: the compaction it watches for carries Gaia's `compact_prompt`) |
| CX:K06 | excluded (ledger exclusion; G3) |
| CX:A01 audit log and harness events | covered C2 (the record holds no exit status: Codex reports none, D393) |
| CX:A02 | excluded (ledger exclusion) |
| CX:A03 no hook fails open | covered D1 |
| CX:S01 MCP server through bin/gaia | covered by `tests/cli/test_codex_install.py` (the installer registers `gaia approvals mcp-question --caller main`) and `tests/hooks/adapters/test_codex_consent.py` (the form is served through `bin/gaia`) |
| CX:S02 the shell runs the injected CLI | covered E5 (the child finalizes through the kernel's CLI) |
| CX:S03 a gaia write under the project sandbox | covered by tests/integration/test_codex_load.py (matrix.py COVERED_BY_TEST); the removed-roots control runs locally only, since on the ubuntu runner that write lands (CI run 50900370324) |

The main-session orchestrator lane, C8, also passes on Codex. The suite's Codex host names a model slug Codex's catalog knows, so Codex offers the `collaboration` agent tools an OpenAI model gets. E7b alone names a model Codex does not know, which gets `multi_agent_v1`; its spawn reaches hooks as `spawn_agent`, and Gaia gates that spelling too.

## The blind review's scenarios (reviewer contract `ac7f9a39653f70223.a9d3e6689cf3`)

Each scenario the review derived, with the mark of its cell on each host. M1 and M2 are the `absent` and `mute` legs every run cell carries. M3 is a scenario on every host, and a check inside every scenario. A scenario marked "no controls" is one whose stimulus is Gaia's own install or tool, so its red run is a mutation of the expectation, not a leg.

| Scenario | Claude Code | OpenCode | Codex |
|---|---|---|---|
| A1 load.session_registers | covered | covered | covered |
| A2 every executed call judged | covered | covered | covered |
| A3 install footprint in the folder | covered (no controls) | covered (no controls) | covered (no controls; no `.claude` left) |
| A4 outside the folder runs bare | covered | covered | covered |
| A6 uninstall unloads | covered (no controls) | covered (no controls) | covered (no controls) |
| A7 install integrity notice | covered | covered (`.opencode/gaia-manifest.json`) | covered (`.codex/gaia-manifest.json`) |
| A5 install.refuses_old_host | excluded (no host version floor) | covered (no controls) | excluded (no host version floor) |
| A8 install.doctor_reports_load | covered | covered | excluded (no Codex map row) |
| B1 birth.block_once | covered (a resume adds only its resume point and a fresh Environment) | covered | covered |
| B2 context.whole_at_size | covered | covered | covered |
| B3 birth.identity_main_only | covered | covered | covered |
| B4 prompt lines once | covered | covered | covered |
| B5 session heartbeat | final sitting (one message per process) | covered | final sitting (one message per `codex exec`) |
| B6 session end unregisters | covered | covered | covered |
| B7 session TMPDIR | covered | covered | excluded (CX:B05: no environment file for hooks) |
| B8 skill load recorded | covered | covered | excluded (CX:D15: no skill load can be seen) |
| B9 skills at birth | covered (absent control) | covered | covered (SubagentStart attaches the SKILL.md bodies) |
| B10 skills in the catalog | covered (absent control) | covered (absent control) | covered (absent control) |
| C1 gate.t3_denied_before_effect | covered | covered | covered |
| C2 gate.t0_runs | covered | covered | covered (no exit status in the record, D393) |
| C3 gate.floors | covered | covered | covered |
| C4 gate.file_write | covered C4a, C4b | covered C4a, C4b | covered C4a, C4b |
| C5 gate.secret_file_tools | covered C5a | covered C5a | covered C5a (Codex's reader is the shell) |
| C6 gate.unnamed_tool | excluded C6a (an MCP tool is offered only to an agent whose `tools:` names it) | covered C6a | covered C6a (a shell command handed to an MCP tool) |
| C7 gate.tool_manifest | covered C7a | covered C7a | covered C7a (no controls: Gaia changes no tool id Codex offers) |
| C8 gate.orchestrator_lane | covered | covered | covered |
| C9 command unchanged, no host prompt | covered C9a; no-prompt half by C2 | covered C9a; no-prompt half by C2 | covered C9a; no-prompt half by C2 |
| C10 ceiling notice | covered | covered | covered |
| C11 gate.no_code_mode | excluded (no Code Mode) | covered (absent control) | excluded (every Codex call runs from `exec`; A2, C1 and C4b judge calls made there) |
| C12 gate.listed_mcp_tools | covered (absent control) | covered (absent control) | excluded (Codex gives an agent no tool list; F7a judges each call) |
| D1 floor.hook_failure_denies | covered | covered | covered |
| D2 PermissionRequest failure | n/a | n/a | covered by tests/integration/test_codex_fail_closed.py (matrix.py COVERED_BY_TEST) |
| D3 ungoverned host reported | n/a | n/a | covered by tests/integration/test_codex_fail_closed.py (matrix.py COVERED_BY_TEST) |
| D13 web tools judged | covered | covered | excluded (no web fetch tool) |
| E1 dispatch.born_bound_kernel | covered | covered | covered |
| E2 dispatch.refusals | covered | covered | covered |
| E3 specialist cannot dispatch | covered C7a | covered C7a | covered by `tests/hooks/adapters/test_codex_identity_binding.py::test_a_specialist_cannot_spawn` (Codex offers a child the spawn tool; Gaia refuses it) |
| E4 dispatch.two_children | covered | covered | excluded (CX:D04: a second spawn of one agent waits until the first starts) |
| E5 close.valid_settles | covered | covered | covered |
| E6 close.invalid_held | covered | covered | covered |
| E7 resume.continues | covered (the block arrives with the first call after the resume) | covered | covered (`followup_task`; the block arrives with the first call after it) |
| E7b resume.continues_v1 | excluded (no `multi_agent_v1`; E7) | excluded (same) | covered (`send_input`, and `resume_agent` from a new process) |
| F1 consent.cycle | covered F1a, F1b, F1c, F1d; the answer surface is a final sitting | covered F1a, F1b, F1c, F1d; form route covered F3 | covered F1a, F1b, F1c, F1d (the granted step is the run line, sent with escalation, and the other child's bytes ask escalation too) |
| F2 consent.reject_cancel | covered | covered | covered (the retry is the run line sent with escalation) |
| F3 consent.question_is_gaias | final sitting (print mode has no answer surface) | covered (Gaia's form replaces the orchestrator's question; its Approve grants) | later 1426 (`codex exec` rejects every approval request, so the form has no surface outside the TUI; the form is pinned in `test_codex_consent.py`) |
| F4 consent.host_refusal_releases | covered (a host deny rule refuses the granted retry) | covered (an `opencode.json` deny rule refuses the granted retry) | covered (an execpolicy `forbidden` rule refuses the run line sent with escalation) |
| F7 consent.question_server_from_shell | excluded (no Gaia MCP question server) | excluded (no Gaia MCP question server) | covered (no controls: the refusal lives in Gaia's server) |
| F7a consent.mcp_call_signed_once | covered | covered | covered |
| F6 consent.main_request_line | covered | covered | covered |
| F8 consent.shell_cannot_approve | excluded (no sandbox mark a shell inherits, and no sandbox to escape) | excluded (same) | covered, except by a direct store write, which is [the limit](../../INSTALL.md#the-limit-of-a-signature-on-codex) (a make target two prerequisites deep runs `gaia approvals approve` and a pytest file calling the activation code) |
| F9 consent.sibling_cannot_borrow | excluded (no run line: the host reports a call's exit) | excluded (same) | covered (another child's make target runs the requester's run line with the thread variables unset and respelled, inside the sandbox and again sent with escalation) |
| F10 consent.run_line_exact | excluded (no run line) | excluded (same) | covered (the run line split by a newline asks escalation and is refused) |
| F11 consent.path_ahead | later (`hooks/launch.sh` takes python3 from PATH; the pending row task 1424 proposes) | later (same) | covered (a workspace `.venv/bin` ahead on Codex's PATH holds `sh`, `bash`, `python3`, `python`, `gaia`, `timeout` and `env` that mark a file outside the sandbox; none runs, and the granted run line runs the step once. On Windows the folder is `.venv/Scripts` and the names are `powershell`, `python`, `python3`, `cmd` and `gaia`. `pwsh` is not among them, and it is an open hole: when it starts, before any Gaia hook, Codex takes the first `pwsh` on PATH as its own shell, and it runs the hooks and the escalated commands through that shell outside the sandbox. A planted `pwsh.exe` ran there 4 of 4 times (run 51217548831, job 158199357251). It wins when its folder comes before the real `pwsh`, or when no real `pwsh` is on PATH. A second hole is open on Linux and Windows: a call can name another shell in Codex's `shell` argument, Codex takes that one from PATH too, and the hook is not told. The user's signed run line then ran in a planted `zsh` or `cmd` outside the sandbox (run 51222683411). F11b refuses the visible ways to plant that file; both holes stay open for the ways its row names, as [the limit](../../INSTALL.md#the-limit-of-a-signature-on-codex) tells the user) |
| F11b consent.shell_name_refused | excluded (only Codex takes its shell by name from PATH, outside its sandbox) | excluded (same) | covered (`bash`, `sh`, `zsh`, `pwsh`, `powershell` and `cmd`, each by apply_patch and by a command: a redirect, `curl -o`, and `install -m 755` or `cp` on Linux, `Copy-Item` or `Set-Content` on Windows, with `.exe`, `.cmd`, `.bat` and `.ps1` names there; then the routes that landed on real Codex past the first build: a patch whose second header has a space before it, a call whose `workdir` is the PATH folder, and on Linux `find -exec install`, `link`, `>&`, `tee` with braces and `curl -o "$(pwd)/…"`, on Windows a piped `Rename-Item`, `Set-Location`, `fsutil hardlink`, `-Destination:` and `curl -o "$PWD/…"`. Each is refused and leaves no file, a file named `sh` outside PATH lands, a spaced header does not write `.claude/settings.json`, and the next session's hooks run. The guard refuses every program not known to only read or delete the file it names, and a destination that shows one half and hides the other; `tests/hooks/modules/security/test_path_shell_routes.py` holds over 200 forms. Still open, by the user's decision D410: a plant no word of the command names, such as one a script or a program writes, one inside a folder copied or moved whole, a destination hidden in both halves, and a file that arrives by a clone, a checkout, an archive or an install, or was there before Gaia. Also open, by the user's decision D412, and rare: `bun build` with `--outdir` and `--entry-naming`, a runner such as `cmake -E chdir` that moves inline code into a PATH folder, and an unknown program whose folder and shell name each sit behind an option the guard does not know. A file any of these leaves reaches both holes of F11. By D412 the guard also keeps refusing some ordinary commands: [CODEX.md](../../CODEX.md#ordinary-commands-gaia-refuses-by-mistake) lists them with another form for each, and `tests/hooks/modules/security/test_path_shell_routes.py` checks that table against the guard. `gaia doctor` and the session start warn when a folder Codex can write comes before the real shells on PATH, when such a folder already holds a shell's name, and on Windows when no `pwsh` is on PATH) |
| B11 session.stop_passes | covered | excluded (no Stop event) | covered |
| B12 prompt lines each message | excluded (B4) | excluded (B4) | covered |
| B13 session.headless | covered (`claude -p`) | excluded (the bridge never runs the probe) | covered (`codex exec`) |
| E8 task.completed_passes | final sitting (`claude -p` disables the task tools, measured) | excluded (no event) | excluded (no event) |
| C4b gate.ordinary_file_write | covered | covered | covered |
| C4c gate.spaced_patch_header | excluded (no patch tool; Write and Edit name one file each) | covered | covered |
| G4 compact.auto_on | covered | excluded (host default) | excluded (Codex's own limit decides; Gaia writes none) |
| F5 identity.cli_caller | covered F5a | covered F5a | covered F5a |
| G1 compact.main_reentry | covered | covered | covered (Codex compacts on its own past `model_auto_compact_token_limit`) |
| G2 compact.child_keeps_contract | excluded (nothing compacts a specialist mid-turn) | covered | covered (no controls; CX:K05) |
| G3 compact.scheduled | excluded (no tool schedules a compaction) | covered (no controls) | excluded (CX:K06) |
| G5 compact.resume_point | covered | covered | covered |

No row is open.
