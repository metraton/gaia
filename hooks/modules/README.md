# Hooks Modular Architecture

This directory contains the modular hook system for Gaia.

## What is this?

The logic of the Claude Code hooks, split into modules the entry points in `hooks/` and the adapters in `hooks/adapters/` import.

## Where does this fit?

```
Claude Code invokes hook
        |
        v
[session_start.py] --------> [modules/session/session_lifecycle] -> Registry, sweeps, birth block
        |
        v
[pre_tool_use.py] ---------> [modules/security/*] -> Tier classification
        |                     [modules/tools/*]   -> Bash/Task validation
        v
    Tool executes
        |
        v
[post_tool_use.py] --------> [modules/audit/*]    -> Logging & event detection
                              [modules/session/*]  -> Session context updates
                              [modules/agents/*]   -> Task result observation
```

`context/context_freshness.py` and `scanning/scan_trigger.py` have no caller: SessionStart scans no workspace.

## Module Structure

```
modules/
├── __init__.py           # Package marker
├── core/                 # Shared utilities
│   ├── paths.py          # find_claude_dir() - single source of truth
│   ├── plugin_setup.py   # Plugin channel's session settings merge (allow list, no ask or deny rule, hidden attribution, autoCompactEnabled when absent)
│   └── state.py          # Pre/post hook state sharing
│
├── security/             # Classification, guards and approval
│   ├── tiers.py          # SecurityTier enum (T0-T3)
│   ├── verdict.py        # FREE / SIGNED / BLOCKED / UNKNOWN and the rule ids with their remediation
│   ├── blocked_commands.py # Permanently blocked patterns by category
│   ├── mutative_verbs.py   # CLI-agnostic verb detector; a T3 is denied with an approval_id
│   ├── verb_lexicon.py     # The closed change-verb lexicon, the ambiguous words and the closed exception table
│   ├── execution_scan.py   # The short depth-1 scan of an execution and its literal local callees for six signals
│   ├── store_code_guard.py # Python runs free only with a proven import closure; Python reaching the store is refused
│   ├── privilege_guard.py  # sudo, su and doas sign under sign.privilege
│   ├── nested_executors.py # kubectl/docker exec, op run, ... take the verdict of the command they run
│   ├── unseen_code.py    # Where each argv's program comes from: shown (literal word, file, heredoc) or unseen (stream, process substitution, computed word)
│   ├── targets.py        # Where a command lands: context, project, account, branch; production detection
│   ├── canonical_path.py # One canonical form of a path for every path guard (Windows spellings included), and the line with the backslashes of its rooted Windows paths read as separators (`rooted_reading`; `floor_reading` adds a relative `.claude\` and ignores the word's position)
│   ├── windows_operands.py # The line as PowerShell and cmd read its paths (`windows_reading`): every backslash of a word in a file position is a separator, and a search pattern, message or printed value is text; the guards judge this reading and the floor reading (`windows_readings`)
│   ├── gaia_cli_only_guard.py # The orchestrator's Bash lane: the trusted gaia binary and an allowlist of verbs
│   ├── gaia_db_write_guard.py # Runs sqlite3 only in an allowlisted subset (sqlite_subset.py; writes to another database included) and signs it; refuses gaia.db, shell writes to it, and a relative operand unless sqlite3 is the line's first command and only sqlite3 run ("could not prove"; absolute paths as written)
│   ├── subagent_memory_write_guard.py # Refuses `gaia memory` writes from subagents
│   ├── memory_skill_guard.py # Refuses the main session's memory writes until Skill('memory') is loaded
│   ├── subagent_resume_point_guard.py # Classifies `gaia session` per verb; refuses a subagent's session writes
│   ├── cli_caller_guard.py # Refuses a `gaia` write whose `--caller` is missing or not the payload's turn (`main` for the main session); `request-set` refuses a missing one before sealing (`unnamed_write_refusal`)
│   ├── verifier_scratch_guard.py # Confines the verifier's Write to its own scratch entry
│   ├── protected_path_guard.py # Refuses Bash writes into the .claude/ hooks/settings tree (categorical); a change in an installed Gaia root signs
│   ├── protected_write_guard.py # Refuses a line that shows a .claude settings or hook file, gaia.db or their folder to any program not proven to only read it; the readers and text are what it lists. Also finds the .claude or .gaia folder an rsync, scp, robocopy, xcopy, unzip or 7z puts files in, for signing_guards to ask
│   ├── visible_commands.py # Every command a line shows, read once for bash, cmd and PowerShell: words, redirect targets, heredocs, nested groups
│   ├── shell_write_guard.py # Refuses a shell-authored file write into a git working tree (categorical); a shell write under /etc, /usr or /boot signs
│   ├── patch_reader.py # The files an `apply_patch` touches, read by Codex's and OpenCode's own rules, or None when a line is not one they accept; both adapters and `path_shell_guard.py` use it
│   ├── path_shell_guard.py # On Codex, refuses a visible command or patch that puts a file with a shell's name in a PATH folder, for every program not known to only read or delete it (categorical, `floor.path-shell`); names and folders come from `gaia/path_shells.py`
│   ├── sensitive_read_guard.py # Refuses reading or listing a path where secrets live (categorical)
│   ├── comment_push_gate.py # Measures a `git push` of a branch against the comment limit; over it, signing_guards asks the user's signature (fails open with a warning)
│   ├── source_lexer.py     # Per-language comment/string lexer for the script lanes
│   ├── approval_grants.py  # Approval grant management
│   ├── store_behind.py     # A grant lookup that raised on a gaia.db behind the code: install/update/migrate apply go on to their signature, any other T3 is refused naming the migration (floor.store-behind)
│   ├── approval_scopes.py  # Approval scope matching
│   └── command_semantics.py  # Command semantic analysis
│
├── tools/                # Tool-specific validators
│   ├── shell_parser.py   # Quote-aware split of compound commands and shell words
│   ├── shell_commands.py # Every simple command bash could run from a text: compounds, groups, functions, substitutions, heredoc and here-string stdin
│   ├── bash_validator.py # Bash command validation (orchestrates the pipeline below); decide_t3_outcome
│   ├── task_validator.py # Task/Agent dispatch validation
│   ├── cloud_pipe_validator.py # Cloud pipe/redirect/chain check
│   ├── background_guard.py # Refuses a run_in_background command whose output is not routed to Gaia scratch/tmp,
│   │                     #   /dev/null or a bounded head/tail; holds a turn's close while a task it started runs
│   └── hook_response.py  # Standardized hook response formatting
│
├── context/              # Context management
│   ├── kernel_builder.py # The subagent kernel, # Project context block included
│   ├── user_sections.py  # ## User memory for the birth block, and the shared context budget
│   ├── compact_context_builder.py # Instructions for the compaction summarizer
│   ├── context_writer.py # Writes project-context updates under the project each one names
│   └── context_freshness.py # Staleness check for SessionStart
│
├── session/              # Session lifecycle
│   ├── session_lifecycle.py # Host-neutral SessionStart core: registry, sweeps, the dead-turn reaper, the birth block
│   ├── session_manifest.py  # Assembles the birth block, the behind-gaia.db line included
│   ├── install_integrity.py # Session-start notice when install links or settings keys drift from the install manifest
│   ├── session_tmpdir.py    # Writes export TMPDIR=<data dir>/tmp/s-<hash> into the host's session env file
│   └── session_registry.py  # Heartbeat-based registry of live sessions
│
├── events/
│   └── capability_usage.py # Records cli.invoked, skill.loaded and project.card_opened harness events
│
├── validation/           # Commit validation
│   └── commit_validator.py # Conventional Commits enforcement
│
├── audit/                # Logging and metrics
│   ├── logger.py         # AuditLogger
│   ├── metrics.py        # MetricsCollector + generate_summary
│   └── event_detector.py # CriticalEventDetector
│
└── agents/               # Subagent support
    ├── dispatch_binding.py   # Born-at-dispatch row: extract + validate + birth the handoff row from dispatch metadata
    ├── dispatch_lifecycle.py # Dispatch row lifecycle, including reap_stale_turn
    ├── handoff_persister.py  # Persist/finalize the terminal agent_contract_handoffs row
    ├── contract_validator.py # Legacy fence parser (no closing role) + envelope field resolvers
    ├── skill_injection_verifier.py # Verify declared and inferred skills were loaded
    ├── call_ceiling.py       # Tool-call ceiling notice
    ├── state_tracker.py      # Legal agent_state transitions (_LEGAL_TRANSITIONS)
    ├── task_info_builder.py  # Build task_info from SubagentStop hook data
    └── transcript_reader.py  # Read the subagent transcript file
```

The tree names the modules a change most often touches; `git ls-files hooks/modules` lists all of them. Beside `modules/`, `hooks/mods/` holds the Claude Code mods the host loads in-process (`mods/compaction/register.ts`, named under `host_mods` in `build/gaia.manifest.json`).

### `dispatch_binding.py` (born-at-dispatch)

At dispatch time (PreToolUse:Agent / SubagentStart), the hook BIRTHS the
nascent `agent_contract_handoffs` row from the dispatch metadata, stamping the
four binding coordinates (`plan_task_id`, `plan_id`, `parent_handoff_id`,
`kind`) and validating their REFERENTIAL INTEGRITY before the row is born:

- `extract_dispatch_binding(metadata)` — best-effort parse of the dispatch
  prompt: `plan_id=`, `task_id=` (dropped for a verifier turn, which binds by
  parent), `parent_handoff_id=`, and `turn_role`/`kind` inferred from the
  target agent name. It also reads the dispatch data that binds nothing:
  `project=`, `ceiling=` and `host_native=`.
- `host_native_refusal(agent, declared)` — the denial for a dispatch to
  `general-purpose`, `Explore` or `Plan`
  (`tools/task_validator.py::DECLARED_NATIVE_AGENTS`) whose prompt declares
  neither `host_native=message` nor `host_native=m365`; it names the seeded
  route. `adapters/tool_policy.py::ToolPolicy._dispatch_refusal` calls it
  before the row is born.
- `validate_dispatch_binding(...)` — a `task_execution` kind requires a
  resolvable, dispatchable (`status='pending'`) `plan_task_id` whose plan is
  `active` (a draft or closed plan refuses it with
  `plan_task_id_plan_not_active`) and not paused (`gaia plan pause` refuses it
  with `plan_task_id_plan_paused` until `gaia plan resume`); a verifier turn
  (`turn_role='verifier'`) requires a resolvable `parent_handoff_id` (the
  producer handoff it verifies). `kind` is a pure label — never rejected for its
  value. Raises `DispatchBindingError` (with a machine-readable `reason`) when a
  coordinate does not resolve; the dispatch is never blocked.
- `birth_degraded_row(...)` — **birth is total.** Every `DispatchBindingError`
  degrades instead of dropping the row: the caller
  (`hooks/adapters/tool_policy.py::_maybe_birth_dispatched_row`) births the row
  anyway with the unresolvable coordinate NULL and the rejection reason plus the
  failed token recorded inside the birth envelope, and the
  `dispatch.binding_rejected` anomaly event still fires. An unborn row is not a
  weaker binding but no contract at all — and an unrecoverable one, since
  `harness_agent_id` is stamped only at the SubagentStart claim and no CLI verb
  writes it.
- `birth_dispatched_row(...)` — validates the binding, then writes one
  `agent_state='DISPATCHED'` row via `gaia.store.writer.insert_dispatched_handoff`.
  Idempotent: a re-dispatch of the same `contract_id` never births a second row.

The finalize gate keys on this binding's `plan_task_id`
(`hooks/adapters/subagent_stop_core.py::_blind_verification_required`), not on the
emitting agent's role.

## Key Features

### Orchestrator Gate
The orchestrator's tools are the `tools:` list of `agents/gaia-orchestrator.md`: `Read`, `Bash`, `Agent`, `SendMessage`, `AskUserQuestion`, `Skill`, the `Task*` and `Cron*` tools, `WebSearch`, `WebFetch`, `ToolSearch` and `mcp__gaia__compact_when_idle`; `disallowedTools` removes `Glob`, `Grep`, `Edit`, `Write`, `NotebookEdit` and the plan and worktree modes. Its `Bash` is a lane, not a shell: `security/gaia_cli_only_guard.py` admits only the trusted `gaia` binary and an allowlist of verbs (`ALLOWED_READ_PHRASES`, `ALLOWED_WRITE_PHRASES`), and refuses everything else categorically. Domain work still goes to a specialist.

### SendMessage Validation (PreToolUse matcher)
SendMessage is validated as a PreToolUse event (not a separate hook event):
- Agent ID format check (must match `/^a[0-9a-f]{16,}$/`, imported from `gaia.contract.validator.AGENT_ID_PATTERN_TEXT` via `agents/response_contract.py` -- never re-spelled inline)
- Non-empty message required
- The message runs as written: the hook returns no `updatedInput`, which under auto mode would invalidate the other calls of the same response. Claude Code gives a resumed run no SubagentStart context, so the resumed agent's first tool call carries `# Your Contract (resumed)` as `additionalContext` (`adapters/claude_code.py::ClaudeCodeAdapter._with_late_claim`, through `agents/dispatch_lifecycle.py::open_resumed_turn`, which opens the continuation when the contract closed)
- Grant activation is not part of this validation. It happens on PostToolUse, when the `AskUserQuestion` matcher reaches `adapters/claude_code.py::_handle_ask_user_question_result`, which decides each signature shown in that call by the option chosen at its own position; an Approve that activates no grant is named back to the orchestrator in the same response

### Context Enforcement
A dispatched subagent receives its project context at SubagentStart, as the `# Project context` block of the kernel `context/kernel_builder.py` renders: the dispatch project's `can_read` sections, whole when they fit, else one `gaia context get-contract` pointer per section, else a count line. A dispatch with no project gets one line saying so (`context/kernel_builder.py::build_no_project_block`); a project that resolves to no stored section gets no block.

### State Sharing
Pre-hook saves a `HookState` per `(session_id, tool_use_id)` under `.claude/.hooks_state/` (`.claude/.hooks_state.json` when either id is missing), which post-hook reads to get:
- Security tier assigned
- Command executed
- Timestamp for duration calculation

### Metrics
`generate_summary()` reads the audit logs and aggregates:
- Total executions
- Average duration
- Top command types
- Tier distribution
- Security events

## Usage

### Entry Points

The host runs each hook with the event JSON on stdin. The metrics summary:

```bash
gaia metrics
```

### Importing Modules

```python
from modules.security import SecurityTier, classify_command_tier, is_blocked_command
from modules.security import CATEGORY_MUTATIVE, CATEGORY_READ_ONLY
from modules.tools import BashValidator
from modules.audit import generate_summary

# Check if command is permanently blocked
result = is_blocked_command("kubectl delete namespace production")
print(f"Blocked: {result.blocked}, Reason: {result.reason}")

# Classify command tier
tier = classify_command_tier("kubectl get pods")
print(f"Tier: {tier}")  # SecurityTier.T0_READ_ONLY

# Validate Bash command (full pipeline: blocked -> mutative verbs -> safe by elimination)
validator = BashValidator()
result = validator.validate("kubectl get pods")
print(f"Allowed: {result.allowed}, Tier: {result.tier}")

# Get metrics summary
summary = generate_summary(days=7)
print(f"Executions: {summary['total_executions']}")
```

## Architecture Notes

The modular architecture maintains full backward compatibility with Claude Code's hook interface (stdin JSON format).

All security rules (blocked patterns, mutative verbs, tiers) are hardcoded in the Python modules for performance and simplicity - no external JSON config files needed.

### Validation Order (Defense-in-Depth)
`BashValidator.validate` checks commands in this order (short-circuit on first match):
0. **Orchestrator lane** (gaia_cli_only_guard.py) — for the orchestrator role only, ahead of everything else: the trusted `gaia` binary and its allowlisted verbs, or a categorical deny
0a. **Host consent verbs** (host_consent_verb_guard.py) — the OpenCode plugin's own consent verbs are refused from any shell; a Gaia CLI started by the path of another installed Gaia, such as the previous version after an upgrade, is refused naming the current CLI (`gaia_cli_invocation.py::other_install_entry`, `floor.other-gaia-copy`; `gaia approvals request-set` refuses it too, and on Codex both refuse first a shell's name put in a PATH folder, path_shell_guard.py), except its `install` and `update`, which the new copy runs to wire itself and which still ask; then a sealed retry of an approved command is recognized. The validator never changes the command it judges: a command carrying AI attribution footers, a `nohup` prefix or a trailing background `&`, or one that needs a signature and has whitespace around it, is denied naming the exact command to run instead (`bash_validator.py::_correctable_form_denial`, `floor.correctable-form`), once the publish-attribution and permanent floors have read that command; a grant is matched against the bytes the host runs, never their stripped text; the redactor form a `[SECRET_OUTPUT]` denial names is judged as the command it runs (`gaia/secret_reads.py::redacted_inner`), ahead of every other lane
0b. **Categorical guards**, in this order — publish attribution, gaia_db_write_guard.py (the `sqlite3` CLI on gaia.db whatever its SQL, the store found by name, realpath or inode in any word of a line that runs sqlite3 or of a file it reads as SQL (`<`, `-init`, `.read` targets, the sqliterc under an assigned `HOME`/`XDG_CONFIG_HOME`, the files a `cat` of literal paths on the line prints, recursively; an unreadable one is not read and signs), a database argument, `.open` or `ATTACH`/`VACUUM INTO` target it cannot resolve to a literal path refused as "could not prove", the denial naming `gaia context query`; every relative path judged also in each folder a literal sqlite3 `.cd` enters, and any relative file operand after a `.cd` it cannot resolve refused as "could not prove"; on another database, a `.shell`/`.system` command, any dot-command operand starting with `|`, `edit()`'s second argument, a `VISUAL`/`EDITOR` the line assigns, or a `.once`/`.output`/`.log`/`.save`/`.backup`/`writefile()` file the shell itself would be refused; plus shell writers over the file and Python that reaches the store in-process, `store_code_guard.py::check`), subagent_memory_write_guard.py (`gaia memory` writes from subagents), memory_skill_guard.py (main-session memory writes before `Skill('memory')`), subagent_resume_point_guard.py (a subagent's `gaia session` writes), contract ownership, cli_caller_guard.py (a `gaia` write naming no `--caller`, or another turn's; a read and a contract write's `--draft-id` need none; the verb path is read as the CLI's parser reads it, each option taking its values with it (`gaia_cli_grammar.py::VALUE_OPTIONS`), so `gaia brief --workspace show new x` is `brief new`; a call is a gaia program word the shell walk reaches, found by `tools/shell_commands.py::simple_commands` inside `if`/loops/`case`, `( )`, `{ }`, functions, `!`, `$( )`, backticks, process substitution, a shell's heredoc or here-string, an array or string assignment, through every program the classifier reads as running its argument as a command (`mutative_verbs.py::commands_run_by`: the wrappers of `_COMMAND_WRAPPERS` with an `env -S` string split, the executors of `COMMAND_EXECUTORS`, `find -exec` and the prefix runners such as `uv run`, so the guard keeps no list of its own), or the string a shell runs after `-c`, or a gaia entry point a python interpreter runs as its script or `-m` module; every other argument of a program is data, a `bin/cli/<group>.py` path or a gaia phrase included, and a call whose verb a computed word could still pick is a write (`_unproven_write`), except a call found among a shell's or interpreter's arguments, which counts only when it names a caller or spells a write; under a subagent payload a gaia call in a shell or Python script the line runs, followed through the files it names and every script, sourced file or extensionless helper it starts up to `execution_scan.py::MAX_CALLEES`, meets the same rule, a shell text read by the same parse and Python by the classifier's AST argv reader (`inline_ast_analyzer.py::literal_process_argvs`); code in a language with no argv reader here (node, go and the rest) is not read for calls, so its strings are data, `check_scripts`), protected_path_guard.py (Bash writes into the `.claude/` hooks/settings tree), protected_write_guard.py (the same files, `gaia.db` and their folders shown to any program not proven to only read them), shell_write_guard.py (shell-authored writes into a git working tree), sensitive_read_guard.py (secret reads; a jq/yq filter, a grep/rg pattern and an awk/sed program are text, not a file, when every option is known, `_without_program_text`) → exit 2, not approvable. A `cp`, `rsync` or creating `tar` whose every option is known only reads its sources (`protected_path_guard.py::copied_sources`), so a protected path counts there only as the destination. A shell write whose target resolves under `/etc`, `/usr` or `/boot` signs (`shell_write_guard.py::system_path_target`, `sign.system-path`); so does a line naming or running inside an installed Gaia root that is not all known readers, judged after substituting line assignments and well-known environment variables and expanding brace and glob words, and the signature names the install (`protected_path_guard.py::install_root_change`, verb `install-root-change`); a write target starting with a variable nothing resolves is T3 instead (`unprovable_write_target`), and so is every other sqlite3 call, whatever its flags, since `-safe` still reads files through fsdir() (`sqlite_unproven_effect`, verb `sqlite-reach`). A subagent's script that runs a file Gaia cannot read (a binary, a partial or unreadable file, one past the callee budget) signs too, since a gaia write in it would escape the caller rule (`cli_caller_guard.py::runs_unread_script`, verb `unread-script`, `unknown.dynamic-span`). These guards split the line with the quote-aware `tools/shell_parser.py`, so an operator or a path inside quotes is text: a quoted CLI argument is data, not a command. The store, protected-path and secret-read guards also judge the line with its backslashes read as the separators PowerShell and cmd take them for (`windows_operands.py::windows_reading`), and which backslashes count depends on the word's position. In a file position every one does, relative and mixed paths included (`config\.env`, `docs\.claude/hooks`): a redirect target, an operand of a program that reads, writes, copies, moves or deletes files, and an operand of a program no guard models. In a text position only a rooted path counts (`canonical_path.py::rooted_reading`: a drive `C:\`, a UNC `\\host\`, `%VAR%\`, `$env:VAR\` or `~\` at a word boundary), so a search pattern such as `process\.env`, a message, a printed value and a `gaia` option that names no file keep their POSIX meaning; inside bash single quotes a backslash right before `"` stays, so a JSON `\"` in a `gaia contract fill --json` keeps the document whole. A command line handed to a wrapper or a shell, in a quoted word or a heredoc, is read by the same positions. The guards refuse when either reading names their path, so an unquoted `cp x C:\Users\x\.gaia\gaia.db` is refused like its quoted twin; the store is still free as a copy source. The protected-path guard also judges each command a component hands a local wrapper or shell (`sudo`, `cmd /c`, `bash -c`, `powershell -Command`; `protected_path_guard.py::_handed_commands`), and the parser splits a heredoc body as a script of its own, so a quote the body leaves open cannot hide the commands after its delimiter. A `<` or `>` inside an arithmetic span (`(( ))` at a command's start, `$(( ))`, `$[ ]`) is an operator, not a redirection, for the shell-write guard, the cloud pipe check, the composition rules and the heredoc scan (`tools/shell_parser.py::without_arithmetic`); `((a) > f)`, a subshell to bash, is not arithmetic
00. **Size bound** — a command longer than `MAX_JUDGED_COMMAND_CHARS` (64 KiB) is refused unjudged (`floor.unjudgeable`), ahead of phase 0, because parsing cost grows faster than length; `pre_tool_use.py` denies any verdict that does not land within its deadline (50s, `GAIA_HOOK_JUDGE_TIMEOUT`), and every PreToolUse handler carries a host `timeout` of 60s
1. **Indirect execution detection** — every argv the line starts is read for where its program comes from (`security/unseen_code.py::program_source`): the peeled command and, behind an executor or a program no rule models (a multi-call binary), each argument naming a shell, an interpreter, `source`, `.` or `eval`. Code the line does not show (a pipe or `<` redirect into a runner from anything but a literal file, a process substitution, a computed code word, a `/dev/stdin` or `/dev/fd` path) and a shell or `eval` handed a string are refused for a subagent with the correct form; for the main session one whose command mutates goes on to the T3 gate, and one that does not asks the host. A network producer feeding the program is refused for every role (`floor.composition-network-to-exec`). Literal inline interpreter code and a heredoc program are shown, and their content lanes judge them; so are a pipe fed by a read of literal files and a `<` redirect of a literal file into a runner (`SHOWN_FILE`), which both sign as `file_to_exec`. A chain is never weaker than its strongest part: each component's refusal (this one and the flag classifier's) is read before any T3 component turns the chain into a signature
2. **Blocked commands** (blocked_commands.py) — permanently denied patterns, exit 2
3. **Commit message validation** — conventional commits enforcement
4. **Cloud pipe/redirect/chain check** (cloud_pipe_validator.py) — corrective deny, then pipe composition (composition_rules.py)
5. **Mutative verbs** (mutative_verbs.py) — `detect_mutative_command` runs the verb ladder over the closed lexicon and exception table (`security/verb_lexicon.py`), then the execution scan (`_check_execution_scan`, which only adds asks and frees only a `_NO_MODEL_VERBS` ask, never on inline code), then the Python closure check (`store_code_guard.py::unproven_reason`); then `privilege_guard.py::privilege_verdict` makes a command under sudo, su or doas ask (`sign.privilege`) and the production-target check makes one landing on production ask. Every T3 converges on `bash_validator.py::decide_t3_outcome`: a deny carrying an `approval_id` and the `gaia approvals request-set` line, for a subagent and for the main session alike, never the host's permission prompt; a chain of several T3 commands is denied whole and asks for a plan-first request-set
6. **Everything else** — SAFE by elimination (auto-approved)

### Heredoc readers

Every `<<` on a line is paired with the command segment that reads it, and bodies are taken in the order the shell reads them (`_heredoc_openers`, `_scan_heredocs` in `tools/bash_validator.py`). A segment starts after `;`, `|`, `&`, `&&`, `||` or `(`.

A heredoc body is data only when that reader, after its wrappers (`sudo`, `env`, `timeout`, `nice`, `command`, `builtin`, `exec`), provably cannot execute or write what it reads (`_heredoc_reader`):

- **Pure data readers.** `cat`, `head`, `tail`, `wc`, `sort`, `uniq`, `tr`, `cut`, `nl`, `rev`, `fold`, `tee`, and `base64` encoding or decoding. A `tee` that writes a protected or account path is still refused or signed by the write guards, which read the command line.
- **`jq`**, even with `-f /dev/stdin`: a jq program cannot run a command.
- **`grep`/`egrep`/`fgrep` without `-f`/`--file`.**
- **Message flags**, keyed by program, subcommand path and flag (`_HEREDOC_MESSAGE_FLAGS`). Any other path, alias or extension (`gh x`, `gh myext run`, `gh api`) is code, because it may run stdin.

`awk`, `gawk`, `sed` and `yq` are not on the list, whatever their flags. Their languages run commands or write files (`system()`, sed's `e` and `w`, `print >`), so a heredoc they read fails closed even when it only feeds them input.

A heredoc that `ruby`, `perl` or `php` reads as its program asks: no parser here can prove what that code does.

`xargs` is never relief. Each body line is evaluated through the whole validator as `<target> <line>`, the command xargs would run (`_xargs_payload`, value flags such as `-d`, `-I` and `--arg-file` skipped). `xargs cat` with `~/.ssh/id_rsa` is refused as a secret read, `xargs tee` with `~/.bashrc` signs as an account write, and `xargs cat` with `notes.txt` runs free. Each line is checked in the caller's working directory, the one the hook payload carries, so `xargs tee` with `notes.txt` inside a git repository is refused exactly as `tee notes.txt` is there. When that directory is unknown, a line with a relative word (neither `/`, `~` nor `-` first) asks for a signature instead of resolving against the hook's own directory.

| Program | Subcommand path | Flag reading `-` |
|---------|-----------------|------------------|
| `git` | `commit`, `tag`, `notes` | `-F`, `--file` |
| `gh` | `pr` or `issue` + `create`, `edit`, `comment`; `release` + `create`, `edit` | `--body-file`, `--notes-file`, `-F` |
| `glab` | `mr` or `issue` + `create`, `update`, `note` | `--description` |

A data heredoc's command keeps its own verdict: `git commit -F - <<EOF` runs free, while `git tag -a v1 -F -` still signs for the tag. A data body is never read as commands, by the blocked-command floor, the secret-read guard, the cloud-pipe check and the kubectl secret-output check alike, so a commit message that names `kubectl delete ns prod` is not refused. Only a line of an unquoted body that holds `$` or a backtick is checked, because the shell expands it before the reader sees it. A data reader whose output is piped on (`cat <<EOF | sh`) keeps its body as commands, and so does one whose line ends in a backslash: the shell joins the next line (`| sh`) to the command before it reads the body.

Every other reader makes the body code, and the heredoc fails closed (`_fail_closed_on_code_heredoc`):

- Each body line is read as a shell command.
- A reading that hits a floor blocks the command. A mutative reading signs it, with the rule of its strongest effect.
- With neither, the command asks as UNKNOWN (`unknown.dynamic-span`). Gaia does not parse another language: Python behind `timeout` or `nice` is code it cannot read.

One reader is read in full: an interpreter that takes its program from the heredoc with nothing before it (`python3 -`, `node -`, `bash -s`, bare `sh`; `security/program_heredoc.py`). Its body goes through the inline-code or script lanes like a script file, wherever the heredoc sits on the line (`_heredoc_as_program`). That holds only while the body is the program that runs. An unquoted delimiter whose body carries `$` or a backtick lets the shell rewrite the body first, so it asks as UNKNOWN too.

awk (`awk`, `gawk`, `mawk`, `nawk`, `goawk`, `original-awk`, `onetrue-awk`, `bwk-awk`; `AWK_PROGRAMS`) runs free only when its whole program is proven read-only by construction (`security/flag_classifiers.py::_classify_awk`). Every program text must be proven verbatim by the line, and none may contain `>`, `|`, `system`, `@` or `/inet` anywhere, line breaks ignored (`_AWK_EFFECT_TOKENS`). Anything else signs.

- **Sources.** The program can come from an inline word or `-e` that is a literal word: no expansion, no ANSI-C `$'...'`, no backslash outside single quotes, no `$` even inside double quotes (`_literal_word`). It can also come from a `-f` file that reads whole, or from stdin (`-f` naming `-`, `/dev/stdin`, `/dev/fd/0` or `/proc/self/fd/0`) through the one source the line proves (`_awk_stdin_program`). That source is a quoted heredoc body, a literal here-string, a readable `< file`, or the single stage piped into awk (`_piped_program`). A piped stage counts only as an `echo` with no `-e` flag and no backslash, a `printf` whose format holds no backslash and no directive but `%s` and `%%`, or a `cat` of readable files.
- **Tokens.** `|` also covers `cmd | getline` and `|&`. `@` covers `@include`, `@load` and gawk's indirect call `@f()`, which reaches `system()` without naming it. A `>` or `||` used as an operator, and the word `system` in a string, sign too, an accepted over-ask.
- **Options.** `-i`, `-l` and `-E` (and `--include`, `--load`, `--exec`) always sign, as do `-d`, `-o`, `-p`, `-D`, `-W` and a long option gawk would not resolve (`_AWK_UNPROVEN_OPTIONS`).
- **Program lookup.** gawk looks a `-f` name with no slash up through `AWKPATH`, so under `awk`, `gawk` or `nawk` (names a gawk install can take; `_AWK_NAMES_GAWK_CAN_HOLD`) such a name signs and only `./prog.awk` or an absolute path is read. An `AWKPATH` assigned or exported anywhere earlier on the line signs every later awk (`mutative_verbs.py::_CODE_INJECTING_ENVIRONMENT`). An `AWKPATH` inherited from the tool's environment is not visible to the line.
- **What signs.** An unreadable `-f` file, an unquoted heredoc, an inherited stdin, more than one source, and a line that cannot be read word by word all sign. `close()` alone runs free, since it has no effect by itself.

The flag classifiers read a stage as bash runs it (`classify_by_flags`): a comment is dropped only where bash ends it, never inside a heredoc body, a quote or a substitution, and from where the tokeniser cannot prove bash's reading the text is kept whole (`shell_parser.strip_comment`, the one comment rule every caller shares), and the `{`, `}`, `(` and `)` that group the stage with others are not its words (`shell_parser.strip_grouping`), so `{ awk ...; }` and `( awk ... )` are judged as awk, and the first stage of a `{ ... }` group fed by a pipe keeps that feeder.

The flag classifier keys every program it knows by base name (`classify_by_flags`), so `/usr/bin/gawk`, `/bin/tar` or `./sed` is judged as the bare name. A `~` in an awk `-f` path is expanded only where bash expands it: an unquoted leading `~` of its own word, never `'~/x'`, `~'/x'` or `--file=~/x`.

The list is short on purpose. A reader left off it over-asks, which is the cost of failing closed. A reader wrongly on it would run a body nobody classified.

### Tier Classification
- **T0**: Read-only (get, list, describe, show)
- **T1**: Local validation (validate, lint, fmt, check)
- **T2**: Simulation (plan, template, diff, --dry-run)
- **T3**: State-modifying (apply, delete, push); `git commit` and `git add` are local-only and free
