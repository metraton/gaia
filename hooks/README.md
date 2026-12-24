# Hooks

Hooks are the event-driven spine of Gaia. Every significant moment in a Claude Code session — a prompt arriving, a tool being called, an agent completing — has a corresponding hook file in this directory. The hooks are not optional middleware; they are the security gate, the context injector, the audit system, and the memory writer. Remove them, and Gaia becomes a collection of agent definitions with no enforcement.

Each hook is a Python script that reads a JSON event from stdin, processes it, and writes a JSON response to stdout. Claude Code calls these scripts synchronously before or after each tool execution, which means the hook can allow, deny or abstain on the operation; it never changes the command it judges, nor anything the user signs, and a command it could correct is denied naming the command to run instead (`modules/tools/bash_validator.py::_correctable_form_denial`). The hook cannot do complex async work — it runs inline, in the critical path, so every module it calls must complete quickly.

The hooks form a pipeline. A session opens at `session_start.py`, which hands the event to the host-agnostic `modules/session/session_lifecycle.py::start_session`; that core emits a one-shot `additionalContext` birth block for the orchestrator, the same one for every source, compaction included, except a resume: Claude Code and Codex replay the conversation, first block included, so a resume gets only `## Resume point` and a fresh `## Environment`, whose `cli=` and Gaia version an update in between can change (see "The birth block and the kernel" below). Each prompt then enters at `user_prompt_submit.py`, gets routed to an agent, triggers `pre_tool_use.py` before each tool call, generates audit records in `post_tool_use.py`, and closes out in `subagent_stop.py` when the agent finishes. The session closes at `session_end_hook.py`. The remaining event handlers (`stop_hook.py`, `subagent_start.py`, `task_completed.py`, `pre_compact.py`, `post_compact.py`) fire at lifecycle transitions and carry lighter responsibilities. Approval-grant activation is not among them: it rides the `AskUserQuestion` matcher on PostToolUse, in `adapters/claude_code.py::_handle_ask_user_question_result`, and an Approve that activates no grant comes back to the orchestrator in that response's `additionalContext`, naming the approval, the reason and how to sign again. The question itself is Gaia's: the orchestrator opens exactly what `gaia approvals question <approval_id>` printed -- one question per signature whose text is the requester's `Detail:` and the effects Gaia computes from each step's sealed verdict, whose Approve preview holds each step's effect and exact bytes, whose Details preview explains the set and whose Reject preview says nothing runs, at most four signatures per call (`gaia/approvals/surface.py::render_signatures`) -- and the PreToolUse `AskUserQuestion` matcher refuses any other question that reads as a signature (`surface.reads_as_request`). No T3 falls to the host's own permission prompt, for a subagent or for the main session (`modules/tools/bash_validator.py::decide_t3_outcome`): the command is denied with an `approval_id`, the denial carries the `gaia approvals request-set` line that phrases the request, ending with `--caller` and the turn it was sealed under (with `--agent-id` and `--caller main` for the main session, whose shell has no dispatch identity), and the orchestrator opens the result with `gaia approvals question`. A host event that names no requester is denied with no `approval_id` (`floor.no-requester`).

Every registered command runs through `hooks/launch.sh`, which picks the first of `python3`, `python` or `py -3` that is Python 3 and exports `GAIA_STORE_ENTRY_POINT` first, so a hook is a store entry point even from a copied `.claude/hooks` whose real path sits beside no package root (`gaia/store/writer.py::_runs_as_entry_point`). OpenCode loads none of these entry points: `opencode/index.ts` registers OpenCode 2 hooks that send the host's events to `opencode/bridge.py`, and `adapters/opencode.py` maps them onto the same host-neutral cores (session lifecycle, tool policy, the SubagentStop close). For a main session it registers the prompt hook (birth block and per-prompt lines, sent as synthetic messages ahead of the user's), the compaction hook (summary steering), the idle hook (turn-end heartbeat), `tool.execute.after` for skill loads, the `gaia_compact_when_idle` tool and the `session.deleted` event; `adapters/opencode_parity.py` lists every other capability as a gap with the plan task that closes it. The plugin's memory dies with its server, so which birth a message carries is kept on disk per session (`adapters/opencode_birth.py`): the full block on the first message and after a compaction, only `## Resume point` on the first message a new server carries.

Codex (0.178.0 and later) runs these same entry points. `gaia install --channel codex` writes `<ws>/.codex/hooks.json`, whose commands go through `hooks/codex_launch.sh` by `/bin/sh` (or `.ps1` by the system PowerShell on Windows), with the absolute Python and `timeout` the install recorded outside every folder Codex's sandbox can write (`bin/cli/_codex_install.py::runtime_for`, which says so and writes nothing when it finds only a Python inside one). Hooks run outside the sandbox, so the launcher never searches PATH, and a recorded program that cannot run, an install from before the record included, is a deny naming `gaia install --channel codex` as the repair. A reinstall that records another Python changes the hook commands, so Codex asks to trust them again. The launcher exports `GAIA_HOST=codex` and gates PreToolUse and PermissionRequest: each runs under a 55 s deadline, inside Codex's 60 s hook timeout and above Gaia's own 50 s verdict deadline, and `hooks/codex_floor.py` turns a crash, a non-zero exit, the overrun, or any exit-0 PreToolUse output other than silence or an object Gaia's hook prints (context alone, an allow or a deny; `null`, an `ask` and a foreign object included) into a JSON deny; a PermissionRequest that decides nothing is denied too, since silence hands the call to Codex's own prompt. SessionEnd is best effort: Codex stops that hook after 3 s whatever `hooks.json` asks, so `hooks.json` asks 3 s. On Windows those 3 s also cover the start of two PowerShells, Codex's own and the launcher's, and can pass before Gaia's code starts. SessionStart has no such limit, and Codex leaves running what a finished hook started, so there SessionStart starts one watcher per Codex process (`modules/session/session_watch.py`). The watcher waits for that process to end and removes the registry rows that name it by pid and creation time. It opens no store, runs no command, and leaves alone a session since resumed in another Codex process. A session whose hook did not finish while its Codex process goes on, or on Linux, stops counting as live when its last heartbeat is 30 minutes old (`modules/session/session_registry.py::get_live_sessions`). `hooks/codex_permission_request.py` allows only the orchestrator's `mcp__gaia__signature` call, the run line of a step signed for the calling turn, and an MCP call PreToolUse let through (a read, or the exact call the turn's signature is held by), and denies every other escalation (`adapters/codex.py::permission_decision`); it never grants. Consent on Codex: `mcp__gaia__signature {approval_id}` is recorded at PreToolUse with its session and call id (`gaia/approvals/form_question.py::record_asked`), and Gaia's MCP server (`hooks/codex_mcp.py`, started as `gaia approvals mcp-question`) opens an elicitation form with one empty text box, settling only a question the hook recorded. A typed `ok` approves; a typed `no` or a declined form rejects; anything else, an empty answer and Esc decide nothing (`form_question.py::answer_choice`). It is a text box because in a Codex list one digit chooses and submits. The commands come first and must fit what an 80x24 terminal shows, since Codex cuts the rest: `gaia approvals request-set` refuses a set that does not fit (`form_question.py::check_request`). A server a shell starts, under any spelling, runs inside Codex's sandbox, whose marks every descendant inherits (on Linux `no_new_privs` together with a seccomp filter, read by `prctl`, in a child user namespace, as Codex's bubblewrap runs, or in the initial one beside a Codex session the session registry records, so a hardened container running Claude Code or OpenCode still approves and spends; a restricted token on Windows; `gaia/approvals/host_sandbox.py::in_host_sandbox`, which reads marks it cannot read as sandboxed), so it takes no question and settles nothing. For the same reason no process inside the sandbox records an approval, mints a grant or makes a spent one usable again, whether it goes through the CLI or calls Gaia's code itself: `gaia/approvals/chain.py::insert_event` refuses an APPROVED event there, which every activation needs, and the grant writers in `gaia/store/writer.py` refuse there too, the restore, retry, reopen, release and confirm of a grant included. A user's terminal that carries only `no_new_privs` still approves; one that also carries a seccomp filter (a container started with no-new-privileges) approves in the initial user namespace while no Codex session is recorded beside the store, and is otherwise refused with a message naming the marks, so a terminal under both marks cannot approve a Codex request. Codex reports no exit status, so a granted command's retry is refused with the run line, `<python> -I <package>/bin/gaia approvals run <id> --caller <turn>`: the recorded Python (`GAIA_PYTHON`, which the launcher exports) and the package's `bin/gaia` by absolute path, never names PATH resolves. It runs the signed bytes once for that turn in `/bin/bash --noprofile --norc` (the system PowerShell on Windows) without `BASH_ENV` or `ENV`, and records their real exit (`gaia/approvals/signed_step.py`, D393). The requester sends the line with escalation, and only that exact text leaves the sandbox (`adapters/codex.py::run_line_request`); a run inside the sandbox is refused before it reads the admission or the grant. The requester's PreToolUse of the line records one admission for its turn and session (`signed_step.py::admit`), and the run spends the step only by taking a fresh admission (`_take_admission`), so a run no host event admitted, from another child's hidden shell or with the thread variables unset, spends nothing. A `request_user_input_async` that names an approval is refused. With `CODEX_SESSION_ID` set and no host-codex row for it in `session_registry.json`, `bin/gaia` refuses every write and names the trust step, and a session Codex starts with `permission_mode` `bypassPermissions` gets a `## Approvals bypassed` notice at birth. Codex sends Claude Code's event shapes, so `adapters/codex.py::CodexAdapter` reuses the Claude Code adapter. It changes three things: it names the host, it uses Codex's tool vocabulary, and it puts Codex's own tools through delegate mode and the shared gates: every file an `apply_patch` adds, updates, deletes or moves to goes through the write gate (`CodexAdapter._patch_verdict`), so `.codex/hooks.json`, `.codex/config.toml` and the other protected paths ask for a signature, where the patch is read line by line as Codex and OpenCode read it, a header with spaces before it included (`modules/security/patch_reader.py::read_patch`, which the OpenCode adapter uses too), one with a line neither host accepts is refused whole, and `apply_patch` started from a shell command is sent back to its tool; a `view_image` path goes through the secret-read check; an `mcp__` call gets delegate mode, the command check and the per-call signature; a shell command that starts a shell or interpreter naming no program, with nothing feeding its stdin, is refused (`adapters/codex.py::reads_stdin`), since Codex sends a command no input. Codex has no agent setting for the main session, so its SessionStart block opens with `agents/gaia-orchestrator.md` under `# Your identity: gaia-orchestrator` (`adapters/codex.py::with_main_identity`), on every source but a resume, which replays the first one; only the main session fires SessionStart, so no child gets it. A `codex exec` among the hook's ancestors registers the session as headless (`session_start.py::_is_codex_exec`). `adapters/codex_parity.py` answers every Claude Code registration with a Codex event or a named exclusion (B05, T09, D12, D15, D18, K06, A02; D15 because no skill load can be seen on Codex, so its memory-skill guard is lifted and no human-register reminder is shown, `memory_skill_guard.py::skill_loads_observable`), and `tests/hooks/adapters/test_codex_parity_alarm.py` fails on a registration that has neither. A session row in `session_registry.json` carries its host, and SessionStart and UserPromptSubmit each leave a `hook-trace.jsonl` line, so a Codex load can be observed (`bin/cli/_codex_load.py`).

Codex takes its own shell by name from PATH, for the hooks and the escalated commands too, so a file named `pwsh` or `zsh` in a PATH folder its sandbox can write would run outside the sandbox and before Gaia. On Codex alone, a command or an `apply_patch` that visibly puts a file with a shell's name in a folder on PATH, or in a venv's `bin` or `Scripts` or a `node_modules/.bin`, is refused with no signature (`modules/security/path_shell_guard.py`, `floor.path-shell`). The guard holds no list of writers: a word that names such a file is refused for every program it does not know to only read or delete it, after it resolves the line's `cd`, variables, loops, braces, globs and pipes. A destination that shows one half, the folder or the shell's name, and hides the other in a variable or `$(...)` is refused too, because writing it out costs one retry and a signature would ask the user about a file nobody can read there. The PATH it judges is Codex's own, read past what a login shell or PowerShell changes for the hook (`gaia/path_shells.py::codex_path`). The refusal does not see a file no word of the command names: one a script writes, one a clone, a checkout, an archive or an install brings, one inside a folder copied or moved whole, or a destination hidden in both halves, so the birth block's `## Shells on PATH` and `gaia doctor`'s `Codex shells` check warn when a folder Codex can write comes before the real shells, when one already holds a shell's name, or on Windows when no `pwsh` is on PATH. Neither stops a file already there from running.

On Codex the orchestrator dispatches with `collaboration.spawn_agent`, and the identity's `## My tools on Codex` section tells it how (`adapters/codex.py::CODEX_TOOLS`). PreToolUse for `collaborationspawn_agent` (bare `spawn_agent` when Codex does not know the model and offers `multi_agent_v1`, `codex.SPAWN_TOOLS`) takes the Claude Code dispatch gate (`tool_policy._task_verdict`): a spawn with no Gaia `agent_type` (Codex's own default, worker or explorer) is refused, as is one without `project=` or a spawn from a child. It births the row under the key `codex-spawn:<session>:<agent_type>` (`codex.spawn_key`). Codex's SubagentStart carries neither a task name nor a call id, so it claims the row by that key, and a second spawn of the same agent waits until the first has started; a row unstarted after `codex.SPAWN_START_SECONDS` (30 s) is reaped at the next spawn of that agent. The child's kernel, followed by the SKILL.md body of each skill in its agent's `skills:` (`codex.preloaded_skill_bodies`), arrives in SubagentStart's `additionalContext`. A child's call is checked against its agent's `tools:` (`codex.agent_tool_refusal`), so an agent with no Edit or Write cannot `apply_patch`. SubagentStop runs the host-neutral close with no transcript: an invalid close comes back as `{"decision": "block"}` until the rejection circuit trips, and a valid one settles the row. A `followup_task` or `send_message` to a finished child marks it resumed, and its next call carries the contract again; Codex allows one child per task name in a session, so the target names one row. A model outside Codex's catalog gets `multi_agent_v1`, whose hook spellings and child-naming keys are measured in `adapters/codex_parity.py::V1_AGENT_TOOLS`: `multi_agent_v1send_input {target}` and `multi_agent_v1resume_agent {id}` name the child by the `agent_id` its hooks carry, so each marks that child resumed as `followup_task` does (`CodexAdapter._v1_verdict`). One naming an agent no contract of the session is bound to is refused, as is one from a specialist, or a continuation under any other spelling (`codex.misspelled_continuation`). `multi_agent_v1close_agent` settles the named child's row before the call, since Codex fires no SubagentStop for a child it closes mid-turn; a later resume writes on that same row. A continued turn that calls no tool, under either tool set, opens no row: SubagentStop finds the closed one and lets the turn end, and its answer reaches the orchestrator only in the status Codex's wait returns. A child's PreCompact only marks it (`modules/agents/child_compaction.py`), and its next PreToolUse carries the kernel again. The orchestrator reads closed specialists' conclusion lines on its next `wait_agent` or `list_agents`. In a Codex shell `CODEX_THREAD_ID` names the calling thread, and `gaia.agent_identity.caller_conflict` refuses a `--caller` that names another one.

## When it runs

```
Session opens
        |
[session_start.py] <- fires on SessionStart (matcher: startup|resume|clear|compact|fork)
        |  Creates or repairs the .claude/hooks link
        |  Merges Gaia's permissions and hidden attribution into
        |  .claude/settings.local.json and adds autoCompactEnabled: true when
        |  the file lacks it (a local false is kept), recorded in the install
        |  manifest (modules/core/plugin_setup.py::run_first_time_setup)
        |  Registers session in heartbeat-based session_registry
        |  Sweeps stale registry entries, marks expired approval grant rows
        |  EXPIRED in gaia.db (no grant files exist on disk), snapshots
        |  gaia.db at most once per 24 h, starts the detached leftover
        |  sweep (gaia.retention.session_sweep: Gaia tmp, scratch and
        |  worktrees of ended owners), warns when temp space is low;
        |  reaps dead DISPATCHED turns of sessions the registry no longer
        |  holds live (session_lifecycle._reap_dead_turns);
        |  on the plugin channel, which runs no gaia install, migrates a database
        |  that is behind by a structure-only chain and names the consent command
        |  for one that reaches rows (modules/session/plugin_upgrade.py::reconcile)
        |  Emits one-shot hookSpecificOutput.additionalContext birth block
        |  (## User memory + ## Due + ## Resume point + ## Environment + ## Workspaces I manage,
        |   and ## Database schema when the database and the code disagree)
        v
User sends prompt
        |
[user_prompt_submit.py] <- fires on UserPromptSubmit event
        |  Refreshes the session heartbeat (throttled, non-fatal)
        |  Emits the unread-notification counter and, when another session
        |  changed curated memory, the "~ user/project memory changed:" lines;
        |  nothing when there is neither
        v
Orchestrator dispatches agent (Task/Agent tool call)
        |
[pre_tool_use.py] <- fires on PreToolUse for: Task, Agent, SendMessage, AskUserQuestion,
        |                 Read|Edit|Write|Glob|Grep|WebSearch|WebFetch|NotebookEdit, and a
        |                 catch-all for every other tool (Bash, PowerShell, Monitor, MCP tools)
        |                 except a named list of command-free built-ins
        |  AskUserQuestion calls: an approval question must be the exact object
        |        `gaia approvals question` printed; the hook shows each signature's text
        |  Bash calls: security gate (modules/tools/bash_validator.py::BashValidator.validate):
        |        phase 0 gaia_cli_only_guard for the orchestrator's Gaia coordination console;
        |        then the guards host_consent_verb, publish_attribution,
        |        gaia_db_write, subagent_memory_write, memory_skill, subagent_resume_point,
        |        contract_ownership, cli_caller (a gaia write names its --caller, the payload's
        |        turn or main), protected_path, shell_write (system paths sign), sensitive_read;
        |        a correctable form (attribution footers, nohup, trailing &, whitespace around
        |        a command that needs a signature) is denied naming the command to run; no lane
        |        rewrites a call, and a grant matches only the bytes the host runs;
        |        then the signing lanes (signing_guards.py; a push over the comment limit signs,
        |        and so does an rsync, scp, robocopy, xcopy, unzip or 7z into a .claude or .gaia folder);
        |        a signed script runs only as its set item: once, for the requesting turn;
        |        then unwrap -> decompose -> classify (blocked_commands, cloud_pipe_validator,
        |        mutative_verbs with the closed verb lexicon and the depth-1 execution scan)
        |        -> composition -> aggregate, where privilege_guard (sudo/su/doas) and
        |        production targets can only add a signature
        |  Task/Agent calls: validates the dispatch and births its contract row; the context
        |        kernel is injected later, at SubagentStart. A dispatch to a seeded specialist
        |        whose prompt carries neither `project=NAME` nor `project=none`, or names a
        |        project the store does not hold, is refused before the row is born, on both
        |        hosts (adapters/tool_policy.py::ToolPolicy._dispatch_refusal); a SendMessage
        |        resume and an OpenCode `task_id` resume are not asked. The same function
        |        refuses a dispatch to `general-purpose`, `Explore` or `Plan` whose prompt
        |        declares neither `host_native=message` nor `host_native=m365`, and names
        |        the seeded route (modules/agents/dispatch_binding.py::host_native_refusal)
        |  SendMessage calls: run as written, never with updatedInput; the resumed agent's first
        |        tool call carries `# Your Contract (resumed)` as additionalContext, opening the
        |        continuation when its contract closed (ClaudeCodeAdapter._with_late_claim)
        |  Write/Edit calls: protected path validation (protected_paths.is_protected_hook_path)
        |  NOTE: .claude/ tree is protected on BOTH surfaces -- is_protected_hook_path for Write/Edit
        |        file_path, protected_path_guard.py and protected_write_guard.py for Bash command
        |        strings (categorical deny)
        |  Write/Edit calls, subagent-only, non-protected path: advisory
        |        artifact-skill reminder (artifact_skill_map + artifact_skill_reminder) --
        |        always "allow", never blocks
        v
    ALLOWED / BLOCKED / DENIED with an approval_id (T3)
        |
Tool executes
        |
[post_tool_use.py] <- fires on PostToolUse for: Bash|PowerShell|Monitor|mcp__.*, Task, AskUserQuestion, Skill,
        |                 and on PostToolUseFailure and PermissionDenied for: Bash|PowerShell|Monitor|mcp__.*
        |  Audits result, logs to the data home's logs/ (~/.gaia/logs, or GAIA_DATA_DIR); a signed call closes on its own
        |        terminal event (success or failure), matched by tool_use_id; a call auto mode refused
        |        (PermissionDenied) never ran, so its set item or single grant is released at once and
        |        the host's reason is recorded on the approval
        |  Every gaia CLI call appends a `cli.invoked` harness event (verb, flag names, agent, role, session,
        |        outcome, exit code; never argument values); a call PreToolUse denied is recorded there instead,
        |        since no terminal event follows it. Every skill load appends `skill.loaded`
        |        (modules/events/capability_usage.py). A `gaia context project` call of the orchestrator that
        |        exits 0 also appends `project.card_opened` with the project name and workspace it named,
        |        which the session ledger reads to list the cards the session opened
        v
[subagent_stop.py] <- fires on SubagentStop for all agents
        |  Validates the turn's own agent_contract_handoffs row
        |  (a turn that ended with its hand-back tool is a close, not a cut)
        |  Records workflow metrics
        |  Writes to episodic memory
        v
[subagent_start.py] <- fires on SubagentStart for all agents, a resumption included
        |  Injects the kernel; on a resumption whose contract closed, opens the
        |  continuation it writes (modules/agents/dispatch_lifecycle.py::open_resumed_turn);
        |  Claude Code shows a resumed run none of it, so there the resumed agent's first
        |  tool call carries the block (see SendMessage above)
```

## The birth block and the kernel

Claude Code replaces a hook's `additionalContext` over 10,000 chars with a 2,000-char preview and a file path, and never asks the model to read the file. Everything Gaia injects is therefore held under `CONTEXT_BUDGET` (9,500, `modules/context/user_sections.py`) on both hosts, so the model always reads it whole.

**The birth block** (`modules/session/session_manifest.py::build_session_context`) is one assembler for every start source. A compaction is one more birth of the same session, not a special refresh: `session_lifecycle.start_context` calls the same function for `startup`, `clear`, `fork` and `compact` (a `resume` takes only the resume point and the environment, above), and OpenCode's `adapt_session_start` calls it, through `session_lifecycle.birth_context` with the notices that only read, for its first message and for the first message after a compaction. `modules/context/compact_context_builder.py` keeps only the instructions for the summarizer: they ask the summary for two fixed sections, `## Backed changes not yet stored` (each line with the fact, code, artifact or conclusion that backs it) and `## Unconcluded` (copied whole from the previous summary's section, then only extended or struck), and end it with the same `gaia map` pointer. The block reads, in order:

1. a heading naming the source (`# Gaia session context (source: compact)`), which is the orchestrator's cue that the context was compacted;
2. the alarms that condition every write (database upgrade, data home, workspace, install integrity, schema mismatch). `## Install integrity` names each install link or Gaia settings key that drifted from the hashes the install recorded (`modules/session/install_integrity.py::integrity_notice`); it is a notice, never a block. A database at a newer schema than this install gets `## Database schema` with one line (`session_manifest.py::install_behind_line`): this Gaia is behind gaia.db, whether it still writes or refuses every write, and the update command for its channel, pinned to an exact `<version>` that `gaia doctor --target <version>` resolves. A database at an older schema gets the same heading with the migration rule (`bin/cli/migrate.py::MIGRATION_RULE`), the `gaia migrate apply --consent-chain vA..vB` command for its exact chain and `gaia migrate diagnose` for when that fails;
3. `## User memory`, the user's live facts and preferences, each a title and its `ref=` (`user_sections.USER_HEADER`);
4. `## Due`: the reminders and routines due now (`build_due_section`), absent when none is;
5. `## Resume point`, only for `compact`, `resume` and `fork` (`build_resume_section`): this session's ledger (`gaia/session_ledger.py::render_resume_point`). After a compaction it is the ledger `pre_compact.py` stored at `<data_dir>/session_ledger/<session_id>.json`; on resume or fork it is rebuilt from the database with the stored compaction count. Lines are `session=` and `compactions=`, then `projects:` the projects whose card the orchestrator opened in this session (`card=opened`, from the `project.card_opened` events) joined with the projects its contracts were dispatched to (`turns=`), each with the `gaia context project` command that opens the card (`gaia/session_ledger.py::_projects`), `in_flight:` this session's open contract chains (a turn still running or waiting, or a task-bound one whose task is pending; an unbound NEEDS_VERIFICATION and a cut or dead turn are left to `gaia contract list`, `gaia/session_snapshot.py::_open_contracts`), `pending:` approvals pending or approved and unused, `written:` every memory row this session wrote, with no time window (`origin_session_id`, or a signal this session wrote), `changed:` memory rows other sessions changed since this one was born, `branches:` worktrees whose sidecar names one of its contracts, `plan_tasks:` the plan tasks its turns were bound to (`gaia/session_ledger.py::_plan_tasks`), `proposals:` the proposals its turns left pending (`gaia/session_ledger.py::_proposals`), each list capped by `gaia/session_ledger.py::LIST_CAPS` with `(+N)`; `projects:` and `written:`, which no other verb lists, end instead with a `(+N) listed by` line naming `gaia session snapshot --session-id <id> --list <list>`, which prints that list whole; then `note:`, the hand note, only when this session wrote it. After a compaction, and for no other source, one line follows the section (`build_after_compaction_line`): it tells the orchestrator to store in silence each line under its summary's `Backed changes not yet stored` and to leave the `Unconcluded` section as it is, so a compaction carries unconcluded matters forward and never asks the user about them. Startup and clear carry no resume section and no global count of plans, proposals or signatures;
6. `## Environment` (`build_environment_section`): values only. `machine=`, `os=`, `arch=`, `wsl=` and `host=`; `gaia=` and `channel=`; `cli=`; `cwd=` relative to the home as `~/…`; `session=`; `zone=`; `data=` and `db=`; `tools=`, which is Gaia's detected catalog plus the binaries of the detected user `kind=tool` rows; then one `tool=<binary> "<title>" [replaces=<cli>] ref=memory:user/<slug>` line per such row;
7. `## For the summarizer` (`build_summarizer_section`), on every source: one line saying the instructions are for the summary of this conversation, neither a task for the current turn nor an earlier summary, then `build_summary_instructions` whole inside a code fence. The compaction mod hands the same text to the summarizer directly, but the desktop app on Claude Code 2.1.347 drops it, while hook context does reach that session; in the conversation the summarizer reads it on any host, the second compaction after a first included, since the compact start carries it again;
8. `## Workspaces I manage`.

The order defends what matters most if the block is ever cut. Over the budget it shrinks in a fixed order, and each step runs only when the previous one was not enough:

1. the `## Leftovers` notice leaves the model context; the host still shows it to the user as a system message;
2. the project index (names only: each workspace as its groups, each group as its projects) degrades to one line per workspace naming its groups, then one line naming every group, then a line that counts projects, groups and workspaces; each level is tried first with the line pointing at `gaia map <word>`, then without it, so the line never costs a richer level. When user rows are trimmed, the index takes the richest of these that fits what they leave;
3. whole user rows leave, stalest first (the reader orders them by `updated_at`), and one line names them. No row is ever cut mid-text, and only the rows the block carries count an injection;
4. `## Due` keeps its `overdue=` count and its first three items (`session_lifecycle.DUE_ITEMIZED_MAX`), then one `(+N) listed by` line naming `gaia notifications list --unread`, and the steps above run again with the room it freed;
5. only when the block still does not fit does `## For the summarizer` leave it, so the block never crosses the host's cap.

**The kernel** (`modules/context/kernel_builder.py::build_kernel_context`) holds the same budget, with OpenCode's `# Your skills` block counted inside it (`with_skills=True`). It carries none of the user's own rows: those reach the orchestrator through the birth block. In order it renders `# Your Contract`, `# Scope preferences: <workspace > group > project> (N)`, `# Scope memory: <chain>`, `# Project context`, `# Environment` and `# Your CLI`, then `# Your skills` where the host asks for it. `# Scope preferences` lists every live preference of the dispatch's workspace, group and project (`gaia.store.reader.scope_memory_rows`), each a title and its `ref=`. `# Scope memory` is one line counting the chain's facts and lessons and the project's other standing notes (`gaia.store.reader.anchor_index_by_project`), none of them preloaded, with the `gaia memory search` and `gaia memory show` commands that read them. `# Environment` is one line (`<OS>; host <host>; gaia CLI <path>; tools on PATH: <names>`, capped at 400 chars, carrying the host but no cwd or session) plus up to `KERNEL_TOOL_LINES` of the user's `tool=` lines. `# Project context` carries the dispatch project's `can_read` sections in the room left once every other block is at full size; when those blocks alone exceed the budget the skills lose their descriptions first. It degrades in three stages: sections whole where they fit and a `gaia context get-contract --section <s> --workspace <w> --project <identity>` line for the rest, then pointer lines only, then one line that names the sections and is shown whatever the room. A dispatch born with no project carries one line under that heading instead (`kernel_builder.py::build_no_project_block`): that it names no project, the workspace its scope is, and `gaia context project <name>`, which prints a project's workspace. A kernel still over the budget shrinks in this order: `# Your CLI` keeps its contract verbs and `gaia --help`, which rebuilds the rest, then `# Scope preferences` drops rows from the end of the reader's order, counted in a `+N more` line with the command that lists them. Only the preferences it still carries count a kernel access. `# Your Contract`, the `# Scope memory` line and `# Environment` are never shrunk, so a dispatch prompt over about 7,500 chars can still exceed the cap. That kernel opens with one line, so it survives the host's preview: its size, its blocks largest first, and the `gaia contract view --contract-id <id> --row` read that prints the goal whole.

## Entry point -> adapter -> module

Every hook entry point is thin by design. The entry point reads stdin, calls the adapter, and writes stdout. All logic lives in the adapter and module layers.

```
hooks/pre_tool_use.py              <- Entry point: stdin/stdout glue only
  -> adapters/claude_code.py       <- Adapter: parses event, dispatches to modules
    -> modules/security/           <- blocked_commands, mutative_verbs, verb_lexicon, execution_scan, privilege_guard, protected_path_guard, shell_write_guard
    -> modules/context/            <- context_injector, contracts_loader
    -> modules/agents/             <- contract_validator, skill_injection, artifact_skill_map, artifact_skill_reminder
    -> modules/validation/         <- commit_validator
    -> modules/audit/              <- logger, metrics
```

To add a new behavior to an existing hook: write a module in `modules/<package>/`, import it in the adapter, and call it from the relevant adapter method. Modules receive parsed context as arguments and return results. They never read stdin or write stdout directly.

`hooks/mods/` holds Claude Code mods, hooks modules the host loads in-process and that `hooks/hooks.json` names under its top-level `modules` key (generated from the build manifest's `host_mods` list); `mods/compaction/` adds Gaia's steering to every compaction's instructions and nothing else; the Resume point after a compaction comes only from the SessionStart(compact) refresh, which renders the ledger `pre_compact.py` wrote. OpenCode's `compaction` hook (bridge event `session.compacting`) writes the same ledger from `adapters/opencode.py::adapt_pre_compact` and the next main-session message renders it; what the ledger holds and where the hand note is written are in ARCHITECTURE.md's Session ledger and Resume point rows.

To add a new hook entry point: create `hooks/<event_name>.py`, register it in `build/gaia.manifest.json` under `hooks.entries` and `hooks.matchers`, then write the adapter method. The entry point pattern is always the same: read stdin JSON, call adapter, print response.

## What's here

```
hooks/
├── launch.sh              # Launcher every registered command runs through; exports GAIA_STORE_ENTRY_POINT, then picks the first Python 3 of python3, python, py -3
├── codex_launch.sh        # Codex launcher (hooks.json `command`): sets GAIA_HOST=codex; PreToolUse runs under a 55 s deadline behind the D392 floor
├── codex_launch.ps1       # The same launcher for Windows (hooks.json `commandWindows`), stdin and stdout copied as raw bytes
├── codex_floor.py         # The floor's rule: silence or an object Gaia prints passes, every other PreToolUse outcome (exit 2 included) becomes a JSON deny
├── codex_mcp.py           # Gaia's MCP server for Codex ([mcp_servers.gaia]): the signature form
├── user_prompt_submit.py  # Sparse notices + heartbeat refresh
├── pre_tool_use.py        # Security gate + context injection (PreToolUse)
├── post_tool_use.py       # Audit logging (PostToolUse, PostToolUseFailure, PermissionDenied)
├── subagent_stop.py       # Contract validation + approval cleanup + memory (SubagentStop)
├── subagent_start.py      # Subagent start — additional context injection
├── session_start.py       # SessionStart entry; points CLAUDE_ENV_FILE's TMPDIR at the session's tmp folder, and runs manifest and registry work in modules/session/session_lifecycle.py
├── session_end_hook.py    # Unregister session from heartbeat registry (SessionEnd)
├── stop_hook.py           # Stop event handler
├── task_completed.py      # Task completed event handler
├── pre_compact.py         # Writes the session ledger the post-compaction birth renders as ## Resume point
├── post_compact.py        # Post-compaction event handler
├── hooks.json             # Plugin-channel hook configuration — GENERATED, never hand-edited
├── adapters/              # Adapter layer — event parsing and module dispatch
└── modules/               # Module layer — security, context, validation, audit logic
```

**`hooks.json` is a generated artifact — do not edit it by hand.** Its single source of truth is `build/gaia.manifest.json` (`hooks.matchers` + `hooks.entries`); the file is produced by `generate_hooks_json()` in `scripts/build-plugin.py` and regenerated by `npm run generate:plugin-root`. A hand edit that is not also made in the manifest is reverted by the next regeneration, silently: the file comes back byte-identical to its committed state, so `git status` shows nothing and only the runtime behaviour changes. To change a matcher or add an event, edit `build/gaia.manifest.json` and regenerate. Two guards enforce this: `scripts/check_hooks_drift.py` at publish time (via `bin/pre-publish-validate.js`), and `TestHooksJsonManifestSync` in `tests/hooks/adapters/test_plugin_manifests.py` in the suite.

**`modules/events/gaia_cli_grammar.py` is generated too.** It holds the `gaia` CLI's subcommand tree, declared options and the options that take values, which the `cli.invoked` recorder uses to name a call without storing argument values and `modules/security/cli_caller_guard.py` uses to resolve a call's verb path as the parser does. Its source of truth is `bin/gaia`'s argparse parser; after adding or renaming a subcommand or an option, or changing what an option takes, regenerate it with `python3 scripts/generate_gaia_cli_grammar.py` (`--check` reports drift without writing). `test_the_grammar_is_the_cli_parser_tree_and_its_declared_options` in `tests/hooks/modules/events/test_capability_usage.py` fails on any drift and names that command.

Neither `pre_compact.py` nor `post_compact.py` can deliver model-facing `additionalContext`: Claude Code's hook-output validator has no `PreCompact`/`PostCompact` case in its discriminated union, and its response-consumption switch never applies their output even when the JSON is otherwise well-formed — so both emit a schema-valid empty `{}`. The post-compaction context is delivered by `session_start.py` when SessionStart fires with `source == "compact"` (see above). No hook shape can inject in the moment *before* compaction erases context, so `pre_compact.py` stores instead of speaking: it writes the session ledger (`gaia.session_ledger.write_ledger`) that the compact birth renders.

## Conventions

**Security tiers enforced by pre_tool_use:**

| Tier | Operation Type | Approval | Hook action |
|------|----------------|----------|-------------|
| T0 | Read-only (get, list) | No | Allow immediately |
| T1 | Local validation (validate, lint) | No | Allow immediately |
| T2 | Simulation (plan, diff) | No | Allow immediately |
| T3 | Execution (apply, delete) | Yes — Gaia's own signature | Deny with an `approval_id`; the request goes through `gaia approvals request-set` |
| T3-blocked | Irreversible (delete-vpc, drop db) | Permanently blocked | Exit 2 (hard block) |

**Protected paths** (blocked regardless of permissionMode):
- `.claude/hooks/` — hooks cannot be modified by any agent
- `.claude/settings.json` and `.claude/settings.local.json` — settings cannot be modified by any agent

**Artifact-skill reminder (advisory, never blocking):** on a subagent's Write/Edit to a non-protected path, `pre_tool_use.py` resolves the file's extension to a governing skill via `modules/agents/artifact_skill_map.py` (`expected_skill_for_path`), and — if that skill has not already been reminded this turn — returns `permissionDecision: "allow"` with the reminder text in `hookSpecificOutput.additionalContext`. It is restricted to subagents (`is_subagent=True` with a non-empty `agent_id`); the orchestrator's own foreground writes never trigger it. The reminder always travels in `additionalContext`, never in `permissionDecisionReason`: with `permissionDecision: "allow"`, Claude Code's own hook contract surfaces `permissionDecisionReason` only in logs and the debug transcript, not to the model, so a reminder placed there would never reach the agent it is meant for (see `code.claude.com/docs/en/hooks.md`, "PreToolUse decision control"). Noise is bounded by `modules/agents/artifact_skill_reminder.py` (`should_remind`, `cleanup_stale_markers`): it fires at most once per (session, agent, skill) — once per turn, per artifact class, never per file — via a marker file under `gaia-artifact-skill-reminders/` in Gaia's tmp dir (`gaia.paths.tmp_dir()`). This per-turn dedup is not something Claude Code's hooks provide natively; Gaia implements it itself. The reminder cannot verify whether the agent actually loaded the skill: a subagent's Write/Edit payload carries no `transcript_path` (only `SubagentStop` gets `agent_transcript_path`), and the `Skill` tool is not wired into any `PreToolUse` matcher in `hooks.json`, so a `Skill(...)` call never reaches this hook. That real gap-detection — did the transcript actually show the skill's fingerprint — still lives at `SubagentStop`, in `modules/agents/skill_injection_verifier.py`; this PreToolUse reminder only reminds, it never accuses.

**MCP calls are signed one by one, on every host.** `modules/security/mcp_calls.py::judge` reads the tool's name with the change lexicon: a change verb asks, a read verb alone runs free, and a name with neither asks. The signature covers one text, `mcp__<server>__<tool> <arguments as JSON with sorted keys>` (`gaia/approvals/mcp_text.py`), requested with `gaia approvals request-set` like a command; a name outside ASCII is refused, and a character or word that passes for another is written as its `\uXXXX` escape. `adapters/tool_policy.py::ToolPolicy._mcp_verdict` lets that exact call run once for the turn that asked, and the main session gets reads only. Gaia's own MCP tools (`OWN_MCP_TOOLS`) are never judged, and an MCP input with a `command` string is refused as `[UNGATED_SHELL]`.

- **The end of the call closes the signature.** Claude Code gives it back on PermissionDenied, and OpenCode when `execute.after` carries the host's own `Permission.*` tag. The error text never does, since the server writes it. With no event (any failure or refusal on Codex 0.178.0, a tool OpenCode's `deny` rule withholds) the signature stays spent with its outcome unknown, however old, and the next call is told to read the server first.
- **OpenCode names no MCP server in the event**, so `opencode/index.ts::mcpCall` looks the tool up in the host's registry and server list. A tool that does not lead to exactly one server is refused as `[UNGATED_TOOL]`.
- **A call has no folder.** The folder its request was sealed with binds nothing: a new request for the same call by the same turn withdraws the earlier one, or revokes its unspent signature, whatever folder each names (`gaia/store/writer.py::holds_any`). This is how a call whose outcome stayed unknown is signed again. A shell command still keeps one signature per folder.
- **The question names the effect before the call.** `gaia/approvals/effects.py` computes it on every host: under "What will happen" and above each exact command on Claude Code (in the Approve preview) and in Codex's form (`gaia/approvals/form_question.py::message`), and as an `EFFECT` field in OpenCode's questions (`gaia/approvals/surface.py::_call_effect`).
- **Hebrew and Arabic arguments are shown as written, not escaped.** They are read right to left, so a screen may show the numbers and signs beside them in another order than the one that runs. The signed text keeps the real order.
- **A change verb glued to the next word** (`search_deleteissue`) asks for `delete`, `destroy`, `remove`, `purge`, `erase`, `revoke`, `uninstall`, `create`, `update`, `modify` and `overwrite` only. Beside a read verb, any other glued verb (`list_postmessage`) runs free, because gluing the whole lexicon would ask for reads such as `get_deployments`.

**Tool-call ceiling notice (advisory, never blocking):** a dispatch prompt may carry `ceiling=<N>` beside `project=` and `task_id=` (`modules/agents/dispatch_binding.py::extract_dispatch_binding`); without it the ceiling is the dispatched agent's frontmatter `maxTurns` (`agents/<name>.md`, the name read from the row's birth envelope), and with neither there is none. One resolution, `modules/agents/call_ceiling.py::effective_ceiling`, feeds both the counter and the `ceiling:` line the kernel renders in `# Your Contract`. Each host passes a subagent's call that is allowed to run, with its harness id -- Claude Code at PreToolUse with the payload `agent_id` (`adapters/claude_code.py::_with_ceiling_notice`), OpenCode at `tool.execute.after` with the child session id -- to `modules/agents/call_ceiling.py::record_call`, which resolves the ceiling from the turn's row on its first call, counts the call in `<data_dir>/state/call_ceiling/<harness id>.json`, and on the call that reaches 80% of that ceiling returns, once, a notice to write the evidence lists and close. On Claude Code it travels in PreToolUse `additionalContext`, which the host adds to the model's context with the tool result; on OpenCode in `additional_context`, appended to the tool output. PreToolUse is the counting point because its matchers reach Read, Edit, Write, Glob and Grep, which PostToolUse's (Bash|PowerShell|Monitor|mcp__.*, Task, AskUserQuestion, Skill) do not. The orchestrator carries no harness id and is never counted, and SubagentStop deletes the count once it accepts the close. Limits: on Claude Code the built-ins the catch-all matcher excludes (Skill, TodoWrite, ...), other tools outside the adapter's `_POLICY_TOOLS` (an MCP call is counted), and AskUserQuestion are not counted, while OpenCode counts every tool that ran; the `maxTurns` fallback counts tool calls, not the host's turns; and a dispatch with no token to an agent with no `maxTurns` gets no notice, because neither host gives a hook the turn's context use.

**Two identifier spaces at SubagentStop — and why draft rescues used to miss.** The harness stamps `hook_data['agent_id']` (e.g. `aac5be534edc91e44`), while `gaia contract init` mints its OWN agent id and keys the on-disk draft by `{minted-agent-id}.{token}`. Both match `^a[0-9a-f]{16,}$`, so confusing them fails SILENTLY: `resolve_draft_id` globs `{harness-id}.*`, matches no file, and returns `None`. That single silent miss disabled BOTH draft rescues at once — the M4 missing-fence reconstruction (`adapters/subagent_stop_core.py::reconstruct_contract_from_finalized_draft`) and step 1a of the T9 backstop (`modules/agents/handoff_persister.py::persist_handoff`), the two paths designed for exactly the lost-fence case. The turn's transcript is one place the spaces meet: `modules/agents/transcript_reader.py::extract_minted_agent_id_from_transcript` recovers the minted id from it, `task_info_builder` precomputes it once per turn as `task_info['minted_agent_id']`, and `handoff_persister.resolve_minted_agent_id` prefers it. **The ROW is the other, and it is the one the current dispatch shape needs.** A turn born with its draft already open never runs `gaia contract init`, so there is no mint report in its transcript to scan; what it does have is a row carrying BOTH identities — `agent_id` (minted, stamped at birth) and `harness_agent_id` (stamped at the SubagentStart claim by `gaia.store.writer.stamp_harness_agent_id`). `handoff_persister.dispatch_row_by_harness_id` is that bridge, shared by the minted-id resolver and by `subagent_stop_core.resolve_dispatch_row`'s first lane, so the gate and the rescues can never disagree about which row is this turn's. It joins on `harness_agent_id` alone — the harness mints that id per dispatch run, so it already names one turn — and treats `session_id` as an after-the-fact consistency check rather than a SQL filter, which cannot make the match more exact but can lose a correct row. Ambiguity (2+ rows under one harness id) is DECLINED with a warning, never resolved by recency. **The harness id is never a fallback identity.** `resolve_minted_agent_id` returns `None` — and logs why — when nothing minted is recoverable; it used to return the harness id as a "last-resort label", and because that value is non-empty it satisfied every `if not minted_agent_id` guard downstream, silently carrying a value that can never key a draft (measured: handoff row 11304 lost a complete `update_contracts` proposal with no log line at all). A caller that genuinely needs a non-empty label for a degraded row supplies its own fallback (the agent NAME). **Mentioning a draft id is not owning it.** The recovery scans ONLY for the `gaia contract init` mint report (its text and `--json` forms), never for the bare dotted draft-id shape: a turn routinely names another agent's draft — an operator asked to recover a peer's contract runs `gaia contract view --draft-id <peer>` after its own `init` — and taking the last match would hand the reconstruction a peer's finalized envelope to seal as this turn's outcome, since `reconstruct_contract_from_finalized_draft` checks only that a terminal row exists, never who owns it. That would trade a silent miss for a silent misattribution, which is worse: a lost contract is noticed, an adopted one is not. Ambiguity therefore fails CLOSED — zero mint reports, or two naming different ids, both yield `None`, which is the pre-existing "no draft found" path.

**A rejected turn no longer loses its work.** When the full-verdict gate rejects a turn (exit 2, because its own `agent_contract_handoffs` row is missing or was never cleanly finalized), the harness delivers the rejection to the SUBAGENT, and the repair turn it produces REPLACES the rejected message in everything the orchestrator receives — so a full diagnosis can be silently swapped for a thin "this only adds the envelope" re-emission. The gate is unchanged; the cost of a rejection is not. `modules/agents/rejected_turn_relay.py` strips any envelope-shaped fence from the rejected message — since the fence was retired there is usually nothing to strip, which costs only a stricter preservation — persists the remaining substantive text under `<data_dir>/rejected_turns/<session>.<agent_id>.txt`, and reinjects it VERBATIM into the rejection message the harness hands back, with an explicit instruction to reproduce it — the only in-band route to an orchestrator that reads the subagent's final message and nothing else. A second rejection carries the ORIGINAL text forward rather than letting a thinner repair overwrite it, and a turn that finally passes reports (`preserved_output_relayed`) whether the text actually came back.

**Harness-observed defect events.** Failures visible only from outside a
subagent are persisted in `harness_events` and appear through `gaia defects
--origin=orchestrator`. `agent.cut` means the Task result claimed completion
but contained no parseable contract fence; it is observational and does not
recover the lost work. `agent.contract_rejected` means the full-verdict gate
rejected the emitted contract; its substantive output may have been preserved
by `rejected_turn_relay.py` as described above. Both are warning-grade by
default and can be isolated with `gaia defects --type=<event>`.

## Project context is keyed by project (schema v69)

A context section describes one project, so it is stored under that project's
identity in `project_context` (`gaia/store/project_context.py`). Before v69 it was
keyed by workspace in `project_context_contracts`, and a section proposed from a
session opened in another workspace landed where no reader of the project looked.

- **Routing** (`modules/context/context_writer.py::_route`): a proposal lands
  under the project the entry names (`"project"`), else, for `project_identity`,
  the project each key names, else the dispatch project of the proposing turn.
  Nothing falls back to the caller's workspace. A part with no resolvable
  project is refused, and SubagentStop stamps the reason on the proposing row
  as `update_contracts_refused`, so the proposal and the refusal both stay on
  the contract for a later proposal store.
- **History**: the writer, not a trigger, appends to `project_context_history`
  on every write, the first insert included, naming the agent and the
  proposing contract id (`gaia context accept` passes both).
- **A written entry closes its proposal**
  (`modules/context/context_writer.py::apply_proposal`): the outcome lists
  under `landed` each entry written whole, and `gaia context accept` marks
  the pending proposal holding that entry accepted
  (`gaia/store/proposals.py::accept_landed`). An entry refused or failed in
  any part is not in `landed`, so its proposal stays pending. A proposal whose
  contract wrote its section before this existed is found from the history
  row that contract left (`gaia/store/proposals.py::reconcile_applied`,
  `gaia contract proposals reconcile`, a dry run without `--apply`).
- **Fallback per section, not per project**: until the old rows are moved
  and the old table is retired, a project reads its own row
  for a section and otherwise the old row of its workspace. A per-project
  fallback would hide every unmoved section of a project as soon as one
  section was written. For the same reason a first write merges into the
  section the project's readers saw, so a delta never hides old keys.
- **A `project_identity` delta lands in the project's own entry**
  (`modules/context/context_writer.py::merge_into_section`): the project's row
  is merged whole, so a key the delta does not name survives. A delta key that
  matches no top-level key of that row, in either underscore or hyphen
  spelling, becomes a field of the entry keyed by the project's slug
  (`_own_identity_entry`); a row with no such entry keeps its flat keys and
  takes the delta beside them. Only a first write, read from the old workspace
  row, takes a subset: the project's entry and the keys the delta names, never
  the entries of sibling projects.
- **A `project_identity` key that names another project is refused**
  (`modules/context/context_writer.py::_other_projects_named`, called from
  `_route`): an entry that names one project while one of its keys names
  another registered project is written nowhere. Folded into the named
  project's entry, that key would be a field no later write can remove, and
  the project it is about would never read it. The refusal names that project
  and the `"project"` value that reaches it, and the accept verbs leave the
  proposal pending.
  - A key names a project by itself (identity, path, name, or the slug of an
    entry in that project's row), by the `local_path` its value carries, or by
    the `local_path` or `name` of the entry the named project's readers
    already see under it.
  - The last case is what covers an old workspace row that still holds
    several projects' entries: a first write takes the project's own entry,
    under whatever slug it is stored, and any entry no registered project
    owns, and is refused for a sibling's entry instead of copying it into the
    wrong row.
  - A key that names no registered project is still a field of the entry. A
    top-level key holding text is not a slug
    (`gaia/store/project_context.py::_holds_slug`), so a flat key another
    project's row holds does not name that project.
- **A payload that wraps an entry is refused**
  (`modules/agents/contract_validator.py::update_contracts_entry_problem`): a
  `payload` holding its own `payload` and `drift` objects would store both as
  section keys, so `gaia contract set/add/fill`, `finalize` and the accept
  verbs drop the entry and name the repair.
- **A workspace is a container, not an owner**: `project_context` holds
  project facts only. Scanner promotion (`tools/scan/promote.py`) moves each
  `project_identity` entry that resolves to a project (path, then name) into
  that project's row. The `_workspace` reserved key, anything describing the
  workspace itself, and any entry no project owns (reported as a warning)
  stay in the workspace-keyed row, which remains the store for
  workspace-level data. `gaia context accept` and SubagentStop both stamp
  refusals on the proposing row as `update_contracts_refused`.
- **Workspace readers** (`workspace_sections`: the context provider, the
  contracts loader, freshness, the session roster, `get-contract --workspace`)
  read the old row merged with the rows of that workspace's projects.
- **Compatibility**: `v68_to_v69.sql` is declared breaking. Code older than v69
  would keep writing the old table, which readers no longer prefer, so it must
  stop writing. Ship it with an install of every local host that shares
  `gaia.db` (Claude Code and OpenCode).

## See also

- [`build/gaia.manifest.json`](../build/gaia.manifest.json) — hook registration and matchers
- `surface_routing` table (`~/.gaia/gaia.db`) — DB-backed routing read by `tools/context/surface_router.py`; seeded from agent `routing:` frontmatter by `tools/scan/seed_surface_routing.py` (replaced `config/surface-routing.json`)
- [`hooks/modules/README.md`](modules/README.md) — the module layer: validation order, guards and what each package holds
- [`skills/security-tiers/SKILL.md`](../skills/security-tiers/SKILL.md) — tier classification that agents use; hook enforces the same tiers
