# Architecture

## What is Gaia?

Gaia is an orchestration system for Claude Code agents. It turns a single Claude Code session into a coordinated multi-agent system with security enforcement, context injection, surface-based routing, episodic memory, and deterministic response contracts.

The package is published as `@jaguilar87/gaia` on npm and installed into a project's `.claude/` directory via symlinks. Gaia ships as a **single, unified plugin** named `gaia` — one artifact carrying the full orchestrator, all agents, all skills, all hooks, all tools, and all config. Every install runs the full orchestrator surface, and the T3 mutation-safety floor for the main session is unconditional (see `skills/gaia-patterns/reference.md` → "Plugin Packaging").

## Core Concepts

| Concept | Definition |
|---------|-----------|
| **Agent** | A Markdown file in `agents/` defining identity, scope, skills, and delegation rules |
| **Skill** | Injected procedural knowledge (in `skills/`) -- the HOW for agents |
| **Hook** | Python scripts that intercept tool calls before and after execution |
| **Tool** | Python modules in `tools/` providing context assembly, memory, and validation |
| **Config** | `config/` is reserved for data files and holds only its README; contracts, routing and security rules live in `gaia.db` and in the Python modules that enforce them |
| **Orchestrator** | Agent definition in `agents/gaia-orchestrator.md`, activated via `settings.json: { "agent": "gaia-orchestrator" }`; routes requests to the correct agent via on-demand skills |

## Runtime Flow

```
User request
    |
    v
Orchestrator (agents/gaia-orchestrator.md, activated via settings.json agent config)
    |  Identity defined in agent definition file
    |  Routes from agent identity plus DB-backed surface configuration
    |  Skills loaded on-demand: agent-response
    v
Orchestrator dispatches to agent
    |  Routes by surface classification
    v
pre_tool_use.py  (PreToolUse hook)
    |  1. Validate the Task/Agent dispatch and birth the contract row its turn will claim
    |  2. Validate Bash commands (security gate)
    |  3. Validate SendMessage (agent resumption)
    v
subagent_start.py  (SubagentStart hook)
    |  Claim the born row and inject the dispatch kernel:
    |  # Your Contract, # Scope preferences, # Scope memory, # Project context, # Environment, # Your CLI
    v
Agent executes
    |  Pulls project context and memory on demand (gaia context, gaia memory),
    |  fills its contract row with gaia contract set|add|fill, closes with finalize
    v
subagent_stop.py  (SubagentStop hook)
    |  1. Gate the turn's own agent_contract_handoffs row
    |  2. Clean up the agent's approval, process update_contracts
    |  3. Record workflow metrics, audit the workflow, store the episode
    v
Orchestrator reads the row's closing state (via agent-response skill)
    |  COMPLETE -> summarize to user
    |  APPROVAL_REQUEST (with approval_id) -> get approval -> resume via SendMessage
    |  NEEDS_INPUT -> ask user -> resume via SendMessage
    |  NEEDS_VERIFICATION -> dispatch an independent verifier
    |  BLOCKED -> report blocker
```

## Hook Pipeline: pre_tool_use.py

Entry point for all Bash and Task/Agent tool validation. With `Bash(*)` in the settings.json allow list, the hook is the sole security gate.

### Bash Command Validation (BashValidator)

`BashValidator.validate` (`hooks/modules/tools/bash_validator.py`) runs in this order, and the first refusal ends it:

```
0. gaia_cli_only_guard     --> the orchestrator's closed Gaia CLI lane, on the raw string
1. Guards                  --> host consent verbs, then a correctable form (AI-attribution
   |                           footers, nohup, trailing &) denied naming the command to run,
   |                           never rewritten; publish attribution, comment-push
   |                           limit, gaia.db writes, subagent memory writes, memory skill
   |                           loaded, subagent resume point, contract ownership, gaia CLI
   |                           caller (cli_caller_guard.py), protected
   |                           paths, shell writes into a git tree, secret reads; a shell write under
   |                           /etc, /usr or /boot asks (sign.system-path)
2. Unwrap + decompose      --> wrapper-shell depth, indirect execution, operator-linked stages
3. Classify                --> blocked_commands (exit 2), conventional commit message,
   |                           cloud_pipe_validator, then mutative_verbs:
   |                             a word in the closed change-verb lexicon (verb_lexicon.py),
   |                             a program or verb word the shell expands asks,
   |                             the depth-1 execution scan (execution_scan.py) only adds asks
4. Composition             --> pipe rules (exfiltration, decode or download into exec)
5. Aggregate               --> privilege_guard (sudo/su/doas) and production targets add a
   |                           signature; mutative + no active grant -> deny with an approval_id
   |                           mutative + active grant -> allow (T3)
   |                           not mutative -> safe by elimination (T0)
```

### Task/Agent Validation

```
1. Session events digest    --> recent git commits, pushes, file mods, built first
2. TaskValidator            --> validate agent name, check available agents; a refusal ends here
3. Row birth                --> birth the agent_contract_handoffs row the turn will claim
                                (hooks/adapters/tool_policy.py::_maybe_birth_dispatched_row);
                                a failed birth degrades the row and never blocks the dispatch
4. Digest delivery          --> the digest, when not empty, is handed to the host
```

The subagent's context is not assembled here: it is rendered at SubagentStart
from the born row (see Dispatch Kernel).

### SendMessage Validation (PreToolUse matcher)

```
1. Agent ID format check    --> must match /^a[0-9a-f]{16,}$/
                                (gaia.contract.validator.AGENT_ID_PATTERN_TEXT,
                                 the single source of truth for every copy)
2. Message presence check   --> non-empty message required
```

Grant activation is not part of SendMessage validation: the user's answer to the
approval question is read by the PostToolUse `AskUserQuestion` handler
(`hooks/adapters/claude_code.py::_handle_ask_user_question_result`).

## Agent Completion Pipeline: subagent_stop.py

Fires after every agent tool completes:

```
1. Gate the turn's own agent_contract_handoffs row
   |  Found unfinalized, or no row at all -> reject the close (exit 2)
   |  A rejected turn's substantive text is preserved and relayed back
   |  (modules/agents/rejected_turn_relay.py)
2. Clean up the agent's approval --> modules/security/approval_cleanup.py
3. Process update_contracts     --> modules/context/context_writer.py
4. Record workflow metrics      --> modules/audit/workflow_recorder.py
5. Audit the workflow           --> modules/audit/workflow_auditor.py; anomalies reach the episode
6. Store the episode            --> modules/memory/episode_writer.py
```

The agent writes its contract during the turn with `gaia contract set|add|fill`
and promotes it with `gaia contract finalize`; the hook gates that row and does
not parse the final message (`hooks/adapters/subagent_stop_core.py::run_subagent_stop`).

## Surface Routing: surface_router.py

Classifies user tasks into surfaces using whole-token signal matching against the DB-backed `surface_routing` table in `~/.gaia/gaia.db`. The source of truth is each agent's `routing:` frontmatter block; `tools/scan/seed_surface_routing.py` seeds the table at install time (mirror of `seed_contract_permissions.py`). The retired `config/surface-routing.json` previously held this table.

| Surface | Primary Agent | Typical Signals |
|---------|--------------|-----------------|
| `live_runtime` | cloud-troubleshooter | pods, services, logs, kubectl, gcloud |
| `gitops_desired_state` | gitops-operator | manifests, Flux, Helm, Kustomize |
| `iac` | platform-architect | Terraform, Terragrunt, IAM, modules |
| `app_ci_tooling` | developer | CI/CD, Docker, package tooling |
| `planning_specs` | gaia-planner | briefs, plans |
| `gaia_system` | gaia-system | hooks, skills, agents/, CLAUDE.md |
| `workspace` | gaia-operator | memory, email, file transfers |

**Classification algorithm:**
1. Normalize task text
2. Score each surface by command (1.5) and artifact (1.0) matches
3. Keep surfaces with score >= 1.0 and >= 55% of top score
4. If no match and current agent maps to a surface, use agent-fallback (score 0.2)
5. If still no match, dispatch reconnaissance agent

**Investigation brief** is generated per agent from routing results. It contains role assignment (primary/cross_check/adjacent), required evidence fields, stop conditions, and whether a CONSOLIDATION_REPORT is required.

## Dispatch Kernel: kernel_builder.py

A dispatched subagent starts with a small, data-only kernel, not a preloaded
project-context snapshot. At PreToolUse the hook births the turn's
`agent_contract_handoffs` row; at SubagentStart `claim_dispatch_row`
correlates the starting subagent to that row and
`hooks/modules/context/kernel_builder.py` renders these blocks from it, in this
order (the host keeps the head of an over-long hook context, so the CLI index,
which `gaia --help` can rebuild, comes last):

```
# Your Contract       identity, goal, role and surface, the dispatch project and the
                      workflow it declared, can_read / can_write section scope, and the
                      acceptance gates when the turn is bound to a plan task
# Scope preferences   every live preference the dispatch's workspace, group and
                      project hold, each line a title, scope= and ref=; never the
                      user's rows
# Scope memory        one line counting the chain's facts and lessons and the project's
                      other standing notes, none preloaded, with the search and show
                      verbs that read them
# Project context     the dispatch project's can_read sections: whole when they fit,
                      else one get-contract pointer each, else one line naming them
# Environment         one capped line (ENVIRONMENT_LINE_MAX): OS (WSL named), the gaia
                      CLI path, and the tools on PATH: the known-tool probe, then the
                      user's own executables from PATH entries under $HOME that are
                      not package-manager trees
# Your CLI            the gaia verbs the turn uses to pull context (gaia context),
                      memory (gaia memory) and its own contract (gaia contract)
```

`can_read` is the menu of `project_context_contracts` sections the turn pulls on
demand. A further block, `# Your skills`, is rendered only for a host that
preloads no skill body (OpenCode). A kernel still over the budget once the
project context is down to one line shrinks the CLI index to its contract verbs
and `gaia --help`, then the preferences from the end, counted as `+N more`; one
that no shrink fits opens with a line naming what overflowed
(`build_kernel_context`). Every builder is fail-safe: a failed read shrinks the
block and never fails SubagentStart.

## Approval Flow

T3 approval lifecycle, the same on Claude Code and OpenCode:

```
1. A specialist's T3 command is blocked by the Bash gate with an approval_id,
   or the specialist requests it plan-first with `gaia approvals request-set`,
   sealing its phrases (what it does, impact, rollback, verification, shared
   state) and the sha256 of every file the command runs or reads.
2. The specialist ends its turn APPROVAL_REQUEST with the approval_id; it asks
   the user nothing.
3. The orchestrator runs `gaia approvals question <approval_id> ...` and opens
   its output unchanged: AskUserQuestion on Claude Code, `question` on
   OpenCode. On Claude Code each signature is one question whose first
   screen Gaia computes: who asks and the short id, the requester's title
   labelled as theirs, each step's sealed verdict and the step (summarised
   when long), with the exact bytes in the Approve preview; a signature holds
   at most ten commands there (gaia/approvals/surface.py::command_cap).
   `--details` re-asks with each full command and the requester's phrases.
   On OpenCode the plugin refuses the `question` call and opens Gaia's own
   form in its place, one per signature with one field per command, at most
   four (opencode/index.ts::presentSignatures).
4. Gaia checks the call before it opens -- the PreToolUse hook on Claude Code,
   the plugin on OpenCode, where only the orchestrator may open it -- and ties
   each answer to its signature. Approve on every question of a signature
   approves it; Reject on any one rejects the whole signature.
5. The orchestrator resumes the same specialist, which retries the
   byte-identical command; the grant is single-use, spent only by the turn
   that requested it and consumed at match, and a sealed file that changed
   asks for a new signature. A call Claude Code's auto mode refuses
   (PermissionDenied) never ran, and releases its reservation at once.
```

The orchestrator's own T3 takes the same route with no specialist in it. No T3 falls to the host's permission prompt (`hooks/modules/tools/bash_validator.py::decide_t3_outcome`): the command is denied with an `approval_id`, and the denial carries the `gaia approvals request-set` line with `--agent-id` and `--caller main`, because the main session's shell has no dispatch identity to seal the request under. The orchestrator runs that line with its phrases, which its Bash lane admits, then steps 3 to 5 above, retrying the command itself. A host event that names no requester is denied with no `approval_id` (`floor.no-requester`), and a chain of several T3 commands is denied whole, to be requested plan-first as one set.

Pending approvals and grants are rows in `~/.gaia/gaia.db` (`gaia/approvals/store.py`), read with `gaia approvals pending|show`.

## Response Contract Validation

Every turn persists one contract in its `agent_contract_handoffs` row, filled during the turn with `gaia contract set|add|fill` and promoted by `gaia contract finalize`; the final message carries no envelope. SubagentStop gates the row (`hooks/adapters/subagent_stop_core.py`), and `hooks/modules/agents/contract_validator.py` checks the envelope:

- **agent_status**: `agent_state` is one of IN_PROGRESS, BLOCKED, NEEDS_INPUT, APPROVAL_REQUEST, NEEDS_VERIFICATION, COMPLETE (only COMPLETE is terminal), with `agent_id`, `pending_steps` and `next_action`
- **evidence_report**: the seven lists `patterns_checked`, `files_checked`, `commands_run`, `key_outputs`, `verbatim_outputs`, `cross_layer_impacts`, `open_gaps`, plus `verification`; a COMPLETE turn needs `verification.result` of `pass`
- **consolidation_report**: carried when the task is multi-surface or a cross-check

A row that is missing or was never cleanly finalized rejects the close (exit 2); the rejected turn's substantive text is preserved and relayed back (`hooks/modules/agents/rejected_turn_relay.py`). An accepted close whose row left `commands_run` or `files_checked` empty gets them filled from the Bash commands and Read paths of the transcript segments that belong to the closing row (a resumed agent's transcript spans every segment, which `_is_resume_boundary` in `hooks/modules/agents/transcript_analyzer.py` numbers; a finalized row is never modified, so a segment whose `gaia contract finalize` did not come back as an error closed its row, and the closing row runs from the segment after the previous such close to its own), each entry prefixed `[recovered from transcript] ` (`hooks/modules/agents/evidence_recovery.py`, written by `gaia/store/writer.py::fill_empty_contract_evidence`, the one writer that edits a closed row, which is why `gaia contract view` reads a closed turn from its row and not from the agent's leftover draft file); a list the agent filled is never touched, the contract's own `gaia contract` calls are not evidence, and `verbatim_outputs` is never recovered, because the transcript reliably records a call's input but not its literal output. OpenCode passes the stop hook no transcript and no per-turn tool record (`OpenCodeAdapter._gate_child_turn` sends `transcript_path=""`), so there nothing is recovered. A COMPLETE turn bound to a plan task cannot seal itself: `_blind_verification_required` makes it close NEEDS_VERIFICATION for an independent verifier.

## Adapter Layer

The adapter layer decouples business logic from CLI-specific protocols. Located at `hooks/adapters/`.

### Components
- `types.py` -- Normalized dataclasses (HookEvent, ValidationRequest, ValidationResult, etc.)
- `base.py` -- Abstract HookAdapter interface
- `claude_code.py` -- Claude Code adapter (stdin JSON <-> normalized types)
- `channel.py` -- Distribution channel detection (plugin vs npm)

### Flow
```
Claude Code stdin JSON -> ClaudeCodeAdapter.parse_event() -> normalized HookEvent
    -> Business logic (unchanged) ->
ClaudeCodeAdapter.format_validation_response() -> Claude Code stdout JSON
```

### Plugin Distribution
Gaia ships as the single unified `gaia` plugin. There is **no `dist/` bundle** --
the npm package root (`@jaguilar87/gaia`) IS the plugin. The root
`.claude-plugin/plugin.json` (metadata only, no hooks) and `hooks/hooks.json`
are generated from `build/gaia.manifest.json` at pack time
(`prepack` -> `generate:plugin-root`) and tracked in git. Claude Code
auto-discovers agents, skills, commands, and hooks from their respective
directories at the package root.

`.claude-plugin/marketplace.json` advertises the one `gaia` plugin with
`source: "."`, so a marketplace added at a git ref installs that ref's tree into
Claude Code's plugin cache (`cache/gaia-marketplace/gaia/<version>`). The
package and OpenCode channels install the same tree from npm. Gaia never runs
the host's install commands: `gaia doctor --channels`
(`bin/cli/_install_state.py::read`) reads what each channel declares,
registers, installs and runs, and `gaia doctor --target <version>`
(`bin/cli/_install_state.py::plan`) names the host steps that would bring the
machine there. `skills/gaia-release` carries the install flow.

### Workspace settings ownership
`gaia install`/`gaia update` (`_install_helpers.merge_local_permissions`) and the
plugin's session setup (`plugin_setup.setup_project_permissions`) write the
workspace `.claude/settings.local.json` through one merge,
`plugin_setup.merge_gaia_permissions`; `gaia uninstall` (`cleanup`) and
`gaia doctor` (`check_settings`) read the same constants. Ownership is decided
per key:

- `permissions.allow` -- by tool name: every entry for a tool name Gaia allows,
  or for one in `RETIRED_TOOL_NAMES`, is Gaia's; the rest are the user's.
- `permissions.deny` -- by exact string: an entry in `RETIRED_DENY_RULES`, the
  rules releases up to 5.5 wrote, is Gaia's and is removed; any other entry is
  the user's and is kept in order. Gaia writes no deny rule, because a harness
  deny refuses a command before the hook can offer it for consent; destructive
  commands are refused or signed by the hook layer instead.
- `hooks` -- by `plugin_setup.is_gaia_hook_command`.
- `autoCompactEnabled` -- supplied only when the file lacks it: both writers add
  `plugin_setup.AUTO_COMPACT` (`true`), so auto-compact is on in a Gaia
  workspace even when the user's own `~/.claude/settings.json` turns it off,
  since the local file outranks it. A value already in the file, `false`
  included, is the user's and is kept. The install manifest records the add, so
  `gaia uninstall` removes it; an install that predates the manifest is adopted
  by `cleanup.strip_gaia_local_settings`, which counts a `true` as Gaia's.

`cleanup.strip_gaia_local_settings` is the one list of what Gaia owns there:
`gaia cleanup` strips with it too (`_clean_settings_local_json`), and so does
the adoption of a pre-manifest install, dropping every list or object it
leaves empty -- the `permissions.ask: []` releases before 5.9.1 wrote included.
The manifest records the value of every key Gaia adds, and `gaia uninstall`
removes such a key only while it still holds that value, so a value the user
changed after install stays (`_manifest.revert_json`). Gaia does not create
`.claude/settings.json`; the empty one earlier releases created goes on
uninstall or `gaia cleanup` while it is still empty.

A value Gaia stops writing joins a frozen retired set rather than being
dropped from the code, so a later install can still recognise and remove it.

## Adapter Coupling Points

The adapter layer connects Claude Code's hook protocol to Gaia business logic through 5 coupling points. Each coupling point is a thin entry point that delegates to the adapter for JSON parsing/formatting and to business logic modules for decisions.

### CP-1: `hooks/pre_tool_use.py` -- Command Validation Entry Point

| Attribute | Value |
|-----------|-------|
| **File** | `hooks/pre_tool_use.py` |
| **Hook event** | PreToolUse |
| **What it does** | Security gate for all Bash, Task, and Agent tool invocations. Validates commands (blocked patterns, mutative verbs, approval grants), validates Task/Agent dispatches and births the contract row each dispatched turn claims. |
| **Adapter methods called** | `ClaudeCodeAdapter.parse_event()`, `ClaudeCodeAdapter.parse_pre_tool_use()`, `ClaudeCodeAdapter.format_validation_response()` |
| **Business logic modules** | `security/blocked_commands.py`, `security/mutative_verbs.py`, `security/approval_grants.py`, `tools/bash_validator.py`, `tools/task_validator.py`, `agents/dispatch_identity.py` (row birth) |
| **Shell words** | `tools/shell_parser.py` is the single place shell words are decided, for the classifier (`command_semantics.tokenize_command`, the `--help` exemption) and every guard (`stage_decomposer`, `subagent_resume_point_guard`, `subagent_memory_write_guard`): an unquoted `#` at word start begins a comment (`strip_comment`), a lone `&` separates commands (`is_lone_ampersand`), and redirections with their targets are not argv (`drop_redirections`, `program_argv`). A `--help` counts only in the program's own argv and not as a short option's value. A change to how a word is read (Windows backslashes included) lands here once. |

### CP-2: `hooks/post_tool_use.py` -- Audit Logging Entry Point

| Attribute | Value |
|-----------|-------|
| **File** | `hooks/post_tool_use.py` |
| **Hook event** | PostToolUse, PostToolUseFailure, PermissionDenied |
| **What it does** | Records execution audit logs, detects critical events (git commits, pushes, file modifications), updates active session context. Reads pre-hook state for timing and tier classification. Closes a signed call on its terminal event; on PermissionDenied, a call auto mode refused before it ran, it releases the call's set item or single grant at once and records the host's reason on the approval. |
| **Adapter methods called** | `ClaudeCodeAdapter.parse_event()`, `ClaudeCodeAdapter.parse_post_tool_use()` |
| **Business logic modules** | `audit/logger.py` (`log_execution`), `audit/event_detector.py` (`detect_critical_event`), `core/state.py` (`get_hook_state`, `clear_hook_state`) |

### CP-3: `hooks/subagent_stop.py` -- Contract Validation + Memory Entry Point

| Attribute | Value |
|-----------|-------|
| **File** | `hooks/subagent_stop.py` |
| **Hook event** | SubagentStop |
| **What it does** | Fires after every agent completes. Gates the turn's own agent_contract_handoffs row, records workflow metrics, audits the workflow, stores the episode, processes `update_contracts`, and cleans up the agent's approval. |
| **Adapter methods called** | `ClaudeCodeAdapter.adapt_subagent_stop()` (delegates to `adapters/subagent_stop_core.py::run_subagent_stop`) |
| **Business logic modules** | `audit/workflow_recorder.py`, `audit/workflow_auditor.py`, `memory/episode_writer.py`, `context/context_writer.py` (`process_update_contracts`), `security/approval_cleanup.py`, `agents/rejected_turn_relay.py` |

### CP-4: `hooks/modules/tools/hook_response.py` -- Response Formatting

| Attribute | Value |
|-----------|-------|
| **File** | `hooks/modules/tools/hook_response.py` |
| **Hook event** | (shared utility, used by PreToolUse callers) |
| **What it does** | Provides `build_hook_permission_response()` -- a shared builder for hookSpecificOutput JSON. Delegates to the adapter's `format_validation_response()` so all permission responses share a single code path. |
| **Adapter methods called** | `ClaudeCodeAdapter.format_validation_response()` |
| **Business logic modules** | None (pure formatting bridge) |

### CP-5: `hooks/hooks.json` -- Hook Configuration

Besides the `hooks` event table, `hooks/hooks.json` carries a top-level `modules` key naming the Claude Code mods under `hooks/mods/` (generated from the build manifest's `host_mods` list and checked by `scripts/check_hooks_drift.py`).

| Attribute | Value |
|-----------|-------|
| **File (plugin channel)** | `hooks/hooks.json` -- paths use `${CLAUDE_PLUGIN_ROOT}/hooks/` prefix |
| **File (npm channel)** | `hooks/hooks.json` (symlinked into `.claude/hooks/`) |
| **What it does** | Maps Claude Code hook events to handler scripts. Defines which events fire which entry points, and the tool matchers, generated from `build/gaia.manifest.json`. It holds no permissions: the plugin's settings merge is `hooks/modules/core/plugin_setup.py`. |
| **Compaction delivery** | A compaction is one more birth of the same session: the SessionStart(compact) start, which the host raises after manual and automatic compactions, delivers the same birth block as any start (`session_manifest.build_session_context`, see hooks/README.md "The birth block and the kernel"), held under the host's 10,000-char cap. Its `## Resume point` section carries this session's ledger once, the one the PreCompact hook wrote, with the session's own hand note whole, up to the 2000 characters `write_resume_point` accepts; so a compaction is safe at any moment, manual or automatic, with no reflection first. A compaction carries and never resolves: the summary instructions (`compact_context_builder.build_summary_instructions`) end the summary with two fixed sections, `## Backed changes not yet stored` (what the conversation settled that no row, brief, plan or task holds, each with its backing) and `## Unconcluded` (what it discussed and did not conclude, copied whole from the previous summary's section and only extended or struck), and neither asks the user anything; the compact start adds one line after `## Resume point` (`session_manifest.build_after_compaction_line`) telling the orchestrator to store the first section in silence and leave the second as it is, which only a session close resolves. Every birth, a compact one included, also carries those instructions fenced under `## For the summarizer` (`session_manifest.build_summarizer_section`), so they sit in the conversation the summarizer reads: the mod hands them over directly where the host honors it, and the desktop app on Claude Code 2.1.347 drops the mod's copy while hook context still reaches that session. Under pressure `## Due` keeps three items and a `(+N) listed by` line before the section is given up, which happens only when the block would otherwise cross the host's cap. The block also brings back `## Environment`, so the `gaia CLI:` path survives the compaction, and the user's rows, so the user's standing rules survive it too. On OpenCode the summary is a model's text that may drop or paraphrase both, so the compacting hook gives the summarizer only `build_summary_instructions` and the plugin attaches the same birth block, once, to the main session's first user message after the compaction (`chat.message` with `source: compact`). The compaction mod (`hooks/mods/compaction/`) adds Gaia's steering to the summarizer's instructions and registers `mcp__gaia__compact_when_idle`; a call from the main session makes the mod start a compaction (`$.session.compact`) once that turn ends. Only the host's "a turn is running" is retried (growing waits, then the next main turn end, for at most 15 minutes); any other refusal (DISABLE_COMPACT, turnHeld, a vetoing hook) or an expiry is final and is reported as a toast to the user and as context on the orchestrator's next prompt, both naming `/compact`. It appends nothing and starts no process, so the birth block stays the only deliverer. OpenCode's counterpart is the plugin tool `gaia_compact_when_idle`, run on the next `session.idle`. Both replies name the session id the resume point is written under. The tool is registered only in an interactive session (`SessionStartInput.isInteractive`): a headless one -- `-p`, the SDK, and the desktop app, which drives Claude Code through the SDK -- refuses `$.session.compact()` ("not available in a headless (-p / SDK) session yet"). There, and without the mod (mods disabled, Claude Code older than 2.1.287), no tool is listed and the user types `/compact`. |
| **Resume point** | Rendered only for `compact`, `resume` and `fork` starts, never `startup` or `clear`: this session's ledger plus the orchestrator's optional hand note. On a `compact` start alone it is followed by the after-compaction line (`session_manifest.build_after_compaction_line`), which names the summary's two sections and asks nothing of the user. The note is `gaia session resume-point set --session-id <id> --text <text>` (at most 2000 characters, replaced on every write), stored as `{text, written_by}` at `<data_dir>/session_resume/<session_id>.json` by `gaia/session_snapshot.py::write_resume_point`. A write from a host session other than `<id>` is refused, and `read_resume_point` returns the note only when `written_by` is the session reading it. Notes older than 30 days are pruned on the next write. Only this session's own plan tasks, pending proposals and signatures reach the birth, as the ledger's `plan_tasks:`, `proposals:` and `pending:` lines; the rest are `gaia plan list --status active`, `gaia contract proposals list` and `gaia approvals list`. |
| **Session ledger** | `gaia/session_ledger.py`, built from the database for one session id: `projects` (the projects whose card its orchestrator opened, from the `project.card_opened` events `hooks/modules/events/capability_usage.py` records, then the ones it only dispatched to), `in_flight` (its open contract chains, `session_snapshot._open_contracts`: a link stays open only while it runs or waits, and a task-bound one only while its task is pending and it is the task's latest row; an unbound NEEDS_VERIFICATION and a cut or dead turn are closed here and left to `gaia contract list`), `pending` (its approvals `pending`, or `approved` with outcome `unused`), `written` (live memory rows whose `origin_session_id` is the session, or that a `signals` row this session wrote names, whatever their age), `branches` (worktrees under each declared workspace's `.project-worktrees` whose `gaia-worktree.json` sidecar names one of its contracts; gaia.db records no worktree), `changed` (memory rows other sessions changed since this one was born, `gaia.signals.changed_since_birth`), `plan_tasks` (the plan tasks its turns were bound to, with their brief, plan and status, `session_ledger._plan_tasks`; a brief or plan the orchestrator edited leaves no trace, since `cli.invoked` keeps no operand), `proposals` (the pending proposals its turns made, `session_ledger._proposals`) and `compactions`. `hooks/pre_compact.py`, and OpenCode's `adapt_pre_compact` for the main session, write it to `<data_dir>/session_ledger/<session_id>.json` with the count raised by one; any failure is logged and never blocks the compaction. Each list is capped by `LIST_CAPS` (projects 5, in_flight 8, pending 6, written 5, changed 6, branches 5, plan_tasks 3, proposals 3) with a `(+N)` remainder, which for `projects` and `written` is a `(+N) listed by` line naming `gaia session snapshot --session-id <id> --list <list>`. `gaia session snapshot --session-id <id> [--json]` prints the ledger as it stands now under `## Session ledger`, `--json` with every list whole, and `--list <list>` prints one of the first six lists whole. |
| **Dead-turn reaper** | Every SessionStart runs `session_lifecycle._reap_dead_turns`, which closes `DISPATCHED` contract rows that have shown no sign of life for `STALE_TURN_SECONDS` (two hours) through `dispatch_lifecycle.reap_stale_turn`. A row is spared when its harness agent made a tool call in that window, when an attestation ledger modified in it names the row's session, when its session is one the approvals registry holds live (`gaia.approvals.reading.live_sessions`), or, on a `compact` or `resume` start, when it belongs to the starting session. An unreadable registry reaps nothing. |
| **Schema direction** | `session_manifest.build_schema_direction_block` compares `gaia.db`'s schema with the one this code expects, reading the database without creating it. Behind, it names `gaia migrate plan` and `gaia migrate apply`; ahead, `install_behind_line` says whether this install still writes and gives its own channel's update command (`install_update_command`: `claude plugin update gaia@gaia-marketplace --scope local` from the install folder, `npm install --prefix <workspace>` followed by `gaia update`, or `gaia dev` from a checkout; a global npm copy is named for removal, `npm uninstall -g`, and replaced by an install in each folder), which the orchestrator hands to the user. SessionStart writes nothing to a newer database. |
| **Events configured** | PreToolUse (Task, Agent, SendMessage, AskUserQuestion, the file and web tools, and a catch-all negative-lookahead matcher that reaches every other tool -- Bash, PowerShell, Monitor, MCP tools -- except a named list of built-ins that carry no command), PostToolUse (`Bash\|PowerShell\|Monitor`, Task, AskUserQuestion, Skill), PostToolUseFailure (`Bash\|PowerShell\|Monitor`), PermissionDenied (`Bash\|PowerShell\|Monitor`), SubagentStop, SubagentStart, SessionStart (`startup\|resume\|clear\|compact\|fork`), SessionEnd, PreCompact, PostCompact, Stop, TaskCompleted, UserPromptSubmit (sparse notices) |

### HookAdapter ABC Contract

The abstract interface in `hooks/adapters/base.py` defines the adapter contract. Each CLI backend provides a concrete implementation.

| Method | Signature | Description |
|--------|-----------|-------------|
| `parse_event` | `(stdin_data: str) -> HookEvent` | Parse raw stdin JSON into a normalized, CLI-agnostic event |
| `format_validation_response` | `(result: ValidationResult) -> HookResponse` | Format a validation result for the CLI's permission protocol |
| `format_completion_response` | `(result: CompletionResult) -> HookResponse` | Format a completion result for SubagentStop |
| `format_context_response` | `(result: ContextResult) -> HookResponse` | Format a context injection result |
| `detect_channel` | `() -> DistributionChannel` | Detect whether Gaia is running as NPM or PLUGIN |

Additional abstract methods for P1/P2 events: `adapt_session_start`, `format_bootstrap_response`, `adapt_subagent_start`. `adapt_stop`, `adapt_task_completed`, `format_quality_response` and `format_verification_response` belong to the Claude Code adapter alone, the only host whose Stop and TaskCompleted hooks call them.

**Invariants:**
1. Business logic modules NEVER see `HookResponse`. They produce `ValidationResult`, `CompletionResult`, etc.
2. The adapter NEVER modifies business logic results -- it only translates format.
3. Adding a new hook event requires ONLY a new adapter method. Zero changes to business logic modules.

### Adding a New Hook Event

To add support for a new Claude Code hook event (one not yet in `HookEventType`):

1. **Add enum value** to `HookEventType` in `hooks/adapters/types.py` (already present for all 19 known events).
2. **Add adapter method** to `ClaudeCodeAdapter` in `hooks/adapters/claude_code.py` -- implement `adapt_<event_name>(raw: dict) -> <ResultType>` and the corresponding `format_<result>_response()` if a new result type is needed.
3. **Add extract/format methods** for the event type -- the extract method pulls typed data from the raw payload, the format method builds the CLI response JSON.
4. **Create hook script entry point** -- a new `hooks/<event_name>.py` file that reads stdin, calls `adapter.parse_event()`, delegates to business logic, and writes the response to stdout.
5. **Add entry to `hooks/hooks.json`** mapping the event name to the new script.

**Zero changes to business logic modules required.** The adapter is the only layer that touches CLI-specific JSON.

### Adding a New CLI Backend

To support a CLI other than Claude Code (e.g., a hypothetical Cursor or Windsurf integration):

1. **Subclass `HookAdapter`** from `hooks/adapters/base.py`.
2. **Implement `parse_event()`** and all `format_*()` methods to translate between the new CLI's JSON protocol and the normalized types in `hooks/adapters/types.py`.
3. **No changes to business logic or adapter interface.** The same `ValidationResult`, `CompletionResult`, `ContextResult`, etc. flow through unchanged.

**Business logic modules remain untouched.** They consume and produce normalized types; only the adapter layer changes.

## Key Files Reference

| File | Purpose |
|------|---------|
| `agents/gaia-orchestrator.md` | Orchestrator identity and routing (activated via settings.json agent config) |
| `surface_routing` table (gaia.db) | Surface routing (agent table, signals, dispatch); seeded from agent `routing:` frontmatter by `tools/scan/seed_surface_routing.py` |
| `skills/agent-response/SKILL.md` | Contract status handling protocol (on-demand) |
| `hooks/pre_tool_use.py` | PreToolUse hook entry point |
| `hooks/subagent_stop.py` | SubagentStop hook entry point |
| `hooks/modules/tools/bash_validator.py` | Bash command security gate |
| `hooks/modules/tools/task_validator.py` | Task/Agent invocation validator |
| `hooks/modules/security/blocked_commands.py` | Permanently denied command patterns |
| `hooks/modules/security/mutative_verbs.py` | CLI-agnostic mutative verb detector |
| `hooks/modules/security/verb_lexicon.py` | Closed change-verb lexicon and the effect-over-verb exceptions |
| `hooks/modules/security/execution_scan.py` | Depth-1 scan of what a script or package script runs |
| `tools/validator_replay/` | Old vs working-tree validator replay, held to friction caps |
| `hooks/modules/security/approval_grants.py` | Approval grant lifecycle management |
| `hooks/adapters/subagent_stop_core.py` | SubagentStop contract gate and close |
| `hooks/modules/agents/contract_validator.py` | Agent contract envelope validator |
| `hooks/modules/context/kernel_builder.py` | Dispatch kernel rendered at SubagentStart |
| `hooks/modules/context/context_writer.py` | Progressive context enrichment |
| `tools/context/surface_router.py` | Surface classification and investigation briefs (reads DB-backed `surface_routing`) |
| `tools/scan/seed_surface_routing.py` | Install-time seeder: agent `routing:` frontmatter -> `surface_routing` table |
| `tools/memory/episodic.py` | Episodic memory storage |
| `agents/*.md` | Agent identity definitions |
| `skills/*/SKILL.md` | Injected procedural knowledge |
| `bin/gaia` + `bin/cli/*.py` | Unified `gaia` CLI; subcommands auto-discovered from `bin/cli/` |
