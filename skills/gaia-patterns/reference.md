# Gaia Patterns -- Reference

Package: `@jaguilar87/gaia` | Node >=18 | Python >=3.12

---

## 1. Component Map

### Hook Entry Points (11 files)

| File | Event | Matchers |
|------|-------|----------|
| `hooks/pre_tool_use.py` | PreToolUse | `Task`, `Agent`, `SendMessage`, `AskUserQuestion`, `Read\|Edit\|Write\|Glob\|Grep\|WebSearch\|WebFetch\|NotebookEdit`, and a catch-all for every other tool (`Bash`, `PowerShell`, `Monitor`, MCP tools) except a named list of command-free built-ins |
| `hooks/post_tool_use.py` | PostToolUse, PostToolUseFailure, PermissionDenied | PostToolUse: `Bash\|PowerShell\|Monitor`, `Task`, `AskUserQuestion`, `Skill`; PostToolUseFailure and PermissionDenied: `Bash\|PowerShell\|Monitor` (PermissionDenied releases a signed call auto mode refused) |
| `hooks/stop_hook.py` | Stop | (all) |
| `hooks/user_prompt_submit.py` | UserPromptSubmit | (all) |
| `hooks/subagent_start.py` | SubagentStart | `*` |
| `hooks/subagent_stop.py` | SubagentStop | `*` |
| `hooks/session_start.py` | SessionStart | `startup\|resume\|clear\|compact\|fork` |
| `hooks/session_end_hook.py` | SessionEnd | (all) |
| `hooks/task_completed.py` | TaskCompleted | (all) |
| `hooks/pre_compact.py` | PreCompact | (all) |
| `hooks/post_compact.py` | PostCompact | (all) |

On the plugin channel, which never runs `gaia install`, SessionStart first brings the database up to the code (`hooks/modules/session/plugin_upgrade.py`): one read of the ledger when nothing is pending; a behind database goes through `gaia migrate apply` (a structure-only chain applies after its backup, a data-reaching one is left and its `gaia migrate apply --consent-chain vA..vB` is named in a `## Database upgrade` block and the user-facing `systemMessage`); a database ahead of the code is never moved; and a package version other than the one recorded in `<plugin data>/seeded-version` re-runs install's contract-permission and surface-routing seeds, with no hooks written to settings. SessionStart then emits a one-shot `hookSpecificOutput.additionalContext` manifest: first a `## Database schema` block, only when `gaia.db` and the code disagree on schema version (behind names `gaia migrate apply`; ahead says every write is refused and names the newer Gaia to install), then the birth block (`hooks/modules/session/session_manifest.py::build_session_context`), the same for every SessionStart source, compaction included: a heading naming the source, then `## User memory` (the user's live facts and preferences grouped by kind, each line a title and its `ref=memory:user/<slug>`), `## Due` (recurring work that is due -- unread reports, due reminders and routines), `## Resume point` (only on a compact, resume or fork start: this session's ledger -- the projects it opened or dispatched to, open contracts, pending signatures, memory written, branches and worktrees -- written by the PreCompact hook, plus the optional hand note; never at startup or clear), `## Environment` (values only: `machine=`/`os=`/`arch=`/`wsl=`/`host=`, `gaia=` and `channel=`, `cli=`, `cwd=` home-relative as `~/…`, `session=`, `zone=`, `data=`/`db=`, `tools=` -- the detected `kind=tool` rows' binaries, then Gaia's catalog, then the user's other executables under `$HOME` minus package console scripts -- and one `tool=<binary> "<title>" [replaces=<cli>] ref=memory:user/<slug>` line per such row), then `## Workspaces I manage` (each workspace as its groups and projects, with live-pending counts). The block is held under the host's 10,000-char cap by a fixed reduction order (hooks/README.md, "The birth block and the kernel"). Project memory never loads at birth. Pending approvals are not part of this manifest -- approvals are in-loop and single-session, with no cross-session resurfacing (no `[ACTIONABLE]` block, no per-turn verified-pendings feed); see `pending-approvals` skill. UserPromptSubmit emits only sparse notices such as the first-run welcome and the unread-notifications counter; routing remains DB-backed and callable for diagnostics, but is not injected into every turn. SubagentStart claims the born dispatch row and injects the kernel into every dispatched agent (`hooks/modules/context/kernel_builder.py::build_kernel_context`): `# Your Contract` (identity, goal, role/surface, `project` with its declared `workflow` line when the project's `project_identity` entry declares one, `can_read`/`can_write`, the acceptance gates on a plan-bound turn), then `# Scope preferences` (every live preference the dispatch's workspace, group and project hold, each line with `scope=` and its `ref=memory:...`; the user's rows never reach a kernel, the preferences that touch the output travel in the goal), `# Scope memory` (one line counting the chain's facts and lessons and the project's other standing notes, none preloaded, with the search and show verbs that read them), `# Project context` (the dispatch project's `can_read` sections, whole when they fit, else one `gaia context get-contract` pointer per section, else a single line naming them; absent when the project does not resolve, none of its `can_read` sections is stored, or the read fails -- `kernel_builder.py::build_project_context_block`), `# Environment` (one line of OS, `host`, the `gaia` CLI path and the tools on PATH, with no cwd, then at most five detected `kind=tool` rows as `tool=` lines) and last `# Your CLI`, which `gaia --help` can rebuild; the kernel is held under the same cap: past it the CLI index shrinks to its contract verbs, then the preferences to a `+N more` line, and a kernel still over opens with a line naming what overflowed. The dispatch carries no recent-events digest (`hooks/modules/session/session_event_injector.py::build_session_events` returns none). Memory rows, episodic memory indexes and surface routing are NOT preloaded -- the agent pulls what it needs on demand, and what `# Project context` only points at, with the verbs in `agent-protocol/read-map.md`.

### Hook Modules (13 packages)

| Package | Files | Purpose |
|---------|-------|---------|
| `core/` | `hook_entry`, `paths`, `plugin_mode`, `plugin_setup`, `state`, `stdin` | Entry dispatch, path resolution, mode detection, shared state |
| `security/` | `blocked_commands`, `mutative_verbs`, `verb_lexicon`, `execution_scan`, `verdict`, `tiers`, `command_semantics`, `forge_shapes`, `nested_executors`, `targets`, `privilege_guard`, `store_code_guard`, `gaia_db_write_guard`, `protected_path_guard`, `shell_write_guard`, `sensitive_read_guard`, `approval_grants`, `approval_scopes`, `approval_cleanup`, `approval_constants`, `approval_messages`, `blocked_message_formatter`, `prompt_validator`, and the other guards | T3 gate: closed change-verb lexicon, depth-1 execution scan, verdicts and targets, blocked commands, path and store walls, approval grant lifecycle |
| `audit/` | `logger`, `metrics`, `event_detector`, `workflow_auditor`, `workflow_recorder` | Structured logging, metrics collection, workflow audit trail |
| `tools/` | `bash_validator`, `cloud_pipe_validator`, `shell_parser`, `task_validator`, `hook_response` | Command validation, pipe detection, shell parsing |
| `context/` | `context_writer`, `context_freshness`, `contracts_loader`, `compact_context_builder` (summarizer instructions only), `anchor_tracker` | Context freshness checks, contract loading, context writing |
| `agents/` | `contract_validator`, `response_contract`, `skill_injection_verifier`, `task_info_builder`, `transcript_analyzer`, `transcript_reader` | agent_contract_handoffs row validation, skill verification, transcript analysis |
| `session/` | `session_lifecycle`, `session_manager`, `session_context_writer`, `session_event_injector`, `session_registry`, `session_manifest`, `install_integrity`, `pending_scanner` | Session lifecycle, heartbeat-based liveness registry, SessionStart manifest builders, the `## Install integrity` notice; `pending_scanner` is retired (cross-session pending surfacing removed -- formatting helpers only remain) |
| `orchestrator/` | `delegate_mode` | Delegation mode detection |
| `validation/` | `commit_validator` | Git commit validation |
| `scanning/` | `scan_trigger` | Auto-scan trigger |
| `events/` | `event_writer` | Structured event output |
| `memory/` | `episode_writer` | Episodic memory persistence |
| `adapters/` | `base`, `channel`, `claude_code`, `types`, `utils` | Hook I/O abstraction layer |

### Agents (9)

| Agent | File | Domain | permissionMode |
|-------|------|--------|----------------|
| gaia-orchestrator | `agents/gaia-orchestrator.md` | Routes requests, manages workflow, consolidation | (not set) |
| gaia-operator | `agents/gaia-operator.md` | Workspace operator -- personal workspace tasks, memory management, integrations | `acceptEdits` |
| gaia-system | `agents/gaia-system.md` | Gaia meta-system itself | `acceptEdits` |
| developer | `agents/developer.md` | Application code (Node/TS, Python) | `acceptEdits` |
| cloud-troubleshooter | `agents/cloud-troubleshooter.md` | Live cloud diagnostics | (not set) |
| gitops-operator | `agents/gitops-operator.md` | Kubernetes, HelmRelease, Flux | `acceptEdits` |
| platform-architect | `agents/platform-architect.md` | Terraform/Terragrunt IaC | `acceptEdits` |
| gaia-planner | `agents/gaia-planner.md` | Feature planning, briefs, and task decomposition | `acceptEdits` |
| gaia-verifier | `agents/gaia-verifier.md` | Clean-context verification: consumes `task_gates`, deterministic oracle for command/code, semantic rubric for semantic/self_review, promotes `NEEDS_VERIFICATION` to `COMPLETE` | (not set) |

### Skills

| Skill | Type | Injection |
|-------|------|-----------|
| `agent-contract-handoff/` | Reference | On-demand |
| `agent-protocol/` | Protocol | Injected (all agents) |
| `agent-response/` | Protocol | Injected (orchestrator) |
| `blog-writing/` | Technique | Injected (gaia-operator) |
| `command-execution/` | Discipline | Injected |
| `execution/` | Discipline | On-demand |
| `fast-queries/` | Reference | Injected |
| `gaia-patterns/` | Domain | Injected (gaia-system) |
| `gaia-release/` | Technique | Injected (gaia-system) |
| `git-conventions/` | Reference | On-demand |
| `gmail-policy/` | Reference | Injected (orchestrator) |
| `gmail-triage/` | Technique | Injected (gaia-operator) |
| `gws-setup/` | Technique | On-demand |
| `investigation/` | Technique | Injected |
| `memory/` | Technique | Injected (gaia-operator) |
| `orchestrator-present-approval/` | Discipline | Injected (orchestrator) |
| `security-tiers/` | Reference | Injected (all agents) |
| `skill-creation/` | Technique | Injected (gaia-system) |

### Tools

| Subsystem | Location | Purpose |
|-----------|----------|---------|
| context | `tools/context/` | `context_provider`, `deep_merge`, `surface_router` |
| fast-queries | `tools/fast-queries/` | Triage scripts for cloud/gitops/terraform/appservices |
| gaia_simulator | `tools/gaia_simulator/` | Routing simulator: `cli`, `extractor`, `reporter`, `routing_simulator`, `runner`, `skills_mapper` |
| memory | `tools/memory/` | `episodic` -- episodic memory store |
| scan | `tools/scan/` | Project scanner: `core` (single nucleus -- all entry points call `scan_workspace`), `orchestrator`, `registry`, `scanners/`, `config`, `merge`, `verify`, `walk`, `workspace`, `ui` |
| validation | `tools/validation/` | `approval_gate`, `validate_skills` -- hand-run helpers; nothing imports them |
| validator_replay | `tools/validator_replay/` | `replay`, `corpus`, `runner`, `worker`, `caps.json`, `declared/` -- old vs working-tree Bash validator replay |

### CLI Tools

The package ships a single `gaia` entry point (`bin/gaia`, mapped by the `bin` field in `package.json`) that dispatches to Python subcommands discovered under `bin/cli/<name>.py`. Each subcommand is a self-contained module loaded by name.

| Subcommand | File | Purpose |
|------------|------|---------|
| `gaia approvals` | `bin/cli/approvals.py` | Approval system v2: list, show, accept, reject pending T3 grants |
| `gaia brief` | `bin/cli/brief.py` | Brief CRUD against the Gaia DB substrate (new, edit, show, status, close) |
| `gaia cleanup` | `bin/cli/cleanup.py` | Remove temporary caches, old logs, and `__pycache__`; preserves .claude/ symlinks and ~/.gaia/gaia.db |
| `gaia context` | `bin/cli/context.py` | Display, refresh, and inspect project context (legacy JSON + DB-backed sections) |
| `gaia doctor` | `bin/cli/doctor.py` | System health checks: schema, FTS5 sync, agent_permissions, symlinks, settings.local.json |
| `gaia history` | `bin/cli/history.py` | Recent agent sessions: list, show, search |
| `gaia install` | `bin/cli/install.py` | Bootstrap DB + .claude/ structure + symlinks for a fresh install (no npm postinstall -- run manually or via lazy bootstrap on first `gaia` use) |
| `gaia memory` | `bin/cli/memory.py` | Curated memory, append-only (add/append/reclassify/link/checkpoint; add --replace and delete signed) + episodic log: FTS5 search, show episode, health checks |
| `gaia metrics` | `bin/cli/metrics.py` | Usage analytics: tier classification, agent invocations, anomaly counters |
| `gaia paths` | `bin/cli/paths.py` | Inspect canonical Gaia storage paths (DB, plugin root, workspace) |
| `gaia plan` | `bin/cli/plan.py` | Manage plans (one per brief, DB-canonical): save, show, list, status |
| `gaia workspace` | `bin/cli/workspace.py` | Workspace identity and consolidate operations |
| `gaia scan` | `bin/cli/scan.py` | In-process project scan: detect stack, sync results to ~/.gaia/gaia.db (DB-canonical; no project-context.json written) |
| `gaia status` | `bin/cli/status.py` | Quick installation snapshot: version, mode, DB path, registered workspace, last scan |
| `gaia uninstall` | `bin/cli/uninstall.py` | Disconnect Gaia from the current workspace (wraps cleanup + preuninstall mode) |
| `gaia update` | `bin/cli/update.py` | Refresh DB schema, .claude/ config, and symlinks after a package upgrade |

### Seeded Configuration (DB-backed)

| Source | Purpose |
|--------|---------|
| `agent_contract_permissions` table (gaia.db) | Per-agent context contracts; source of truth is each agent's `project_context_contracts:` frontmatter, seeded by `tools/scan/seed_contract_permissions.py` (runtime SSOT is DB) |
| `surface_routing` table (gaia.db) | Surface routing table (intent to agent mapping); source of truth is agent `routing:` frontmatter, seeded by `tools/scan/seed_surface_routing.py` |
| `surface:` agent frontmatter | Surface a dispatch is born with when the agent owns no `surface_routing` row (e.g. `gaia-verifier: verification`); read by `tools/context/context_provider.py::_declared_surface` |
| `gaia contract fill-rate` | Share of clean closes (no cut, not DISPATCHED) carrying a surface and a `conclusion` over `--since`; `--min` makes it a gate (exit 1 below the rate or on an empty window) |

### Glossary

| Term | Meaning |
|------|---------|
| Workspace, group, project | Workspace: the folder declared with `gaia workspace declare` (`workspaces` table). Group: a folder inside it holding one product's, client's or theme's projects, computed by `gaia scan` into `projects.group_name`. Project: one git repository, named by its folder and identified by its `origin` remote. |

---

## 2. Plugin Packaging

Gaia ships as a **single, unified** plugin named `gaia`. There is **no `dist/` bundle** -- the npm package root (`@jaguilar87/gaia`) IS the plugin. The root `.claude-plugin/plugin.json` (metadata only -- no inline hooks) and `hooks/hooks.json` (the canonical location Claude Code loads hooks from) are generated from `build/gaia.manifest.json` at pack time (`prepack` -> `generate:plugin-root`) and tracked in git. One bundle carries all hooks, modules, agents, skills, tools, and config, and every install runs the full orchestrator surface.

### Security Tiers (quick reference)

| Tier | Name | Side Effects | Approval |
|------|------|-------------|----------|
| T0 | Read-Only | None | No |
| T1 | Validation | None (local) | No |
| T2 | Simulation | None (dry-run) | No |
| T3 | Realization | Modifies state | Yes |

Enforcement: `blocked_commands.py` (permanent deny) + `mutative_verbs.py` (T3 verbs ask for a signature through an `approval_id`; the grant is single-use and consumed at match). Everything not blocked and not mutative is safe by elimination.

---

## 3. Build / Publish Pipeline

### Build

There is **no `dist/` bundle** -- the package root IS the plugin. `scripts/build-plugin.py gaia --manifests-only --output-dir .` (run via `npm run generate:plugin-root`) reads `build/gaia.manifest.json`, resolves `"all"` fields to concrete file lists, and regenerates `.claude-plugin/plugin.json` (metadata only -- no inline hooks) + `hooks/hooks.json` (the canonical location Claude Code loads hooks from) in place at the package root.

### Publish

```
npm run generate:plugin-root   # regenerates .claude-plugin/plugin.json + hooks/hooks.json from the manifest (also runs via prepack)
npm run pre-publish:validate   # validates the package root contents
npm run prepublishOnly         # generate:plugin-root + validate (automatic before npm publish)
npm publish                    # publishes @jaguilar87/gaia
```

### Install (no npm postinstall -- bootstrap is lazy)

There is **no npm postinstall hook**. `package.json` carries an explicit `_install_note` documenting this: the DB is bootstrapped lazily on first `gaia` CLI use (`_ensure_db_bootstrapped` in `bin/gaia`, skipped only for the `install`/`uninstall` subcommands themselves), and workspace `.claude/` config is applied on demand via `gaia install` or by the SessionStart hook. `gaia install --postinstall` still exists as a flag for fail-soft, non-interactive invocation, but nothing in the npm lifecycle calls it automatically.

`gaia install` (interactive or `--postinstall`), first run (no `.claude/`):
1. Run `gaia migrate apply` (engine `scripts/bootstrap_database.py`) -- backs up an existing DB, applies the pending chain and its `schema_version` seals in one transaction, seeds agent rows; install passes `--apply-after-backup`, so a chain reaching existing rows applies once that backup verifies (D140), while `gaia migrate apply` on its own still asks for `--consent-chain vA..vB`. Fail-loud in interactive mode (non-zero exit propagates); under `--postinstall` a failure writes `~/.gaia/last-install-error.json` and returns 0 so a wrapping flow does not abort.
2. Create `.claude/` if missing (created early so subsequent steps can write into it).
3. Merge permissions, env vars, and agent key into `settings.local.json` (preserves user config).
4. Register hooks in `settings.local.json` through the single writer `plugin_setup.sync_workspace_hooks` (the same one SessionStart runs): npm channel writes each (event, matcher, command) `hooks.json` ships and prunes retired ones; plugin channel -- `CLAUDE_PLUGIN_ROOT` set or the workspace enabling the Gaia plugin -- writes none. User entries are kept.
5. Create `.claude/{agents, tools, hooks, config, skills}` symlinks (5) plus a `CHANGELOG.md` file link.
6. Write `plugin-registry.json` with `installed[].name == "gaia"` (the single unified plugin identity).
7. Write the PATH launcher unless `--no-path`: POSIX still gets the `~/.local/bin/gaia` bash shim; Windows instead gets `gaia.cmd` + `gaia.ps1` (`_install_windows_launchers` / `_render_cmd_launcher` / `_render_ps1_launcher` in `bin/cli/install.py`), each baking in the resolved workspace and exporting `GAIA_WORKSPACE_PATH` before dispatching to `bin/gaia`. On Windows only, install ALSO warns (`_warn_launcher_shadowed` / `_launcher_path_precedence`) when `~/.local/bin` does not precede the npm prefix on PATH -- the npm shim would win and the launcher would be shadowed.
8. **Windows only:** persist `GAIA_WORKSPACE_PATH` to the USER environment via `setx` (`_persist_workspace_env` in `bin/cli/install.py`). The launcher's export is process-scoped, so if npm's own `gaia.cmd` wins the PATH lookup the env var is never set and `doctor._derive_workspace` derives the npm prefix -> false CRITICAL. The persisted (durable, last-install-wins, single-valued) value makes the NEXT `gaia doctor` (a fresh process) resolve the workspace regardless of which `gaia` wins PATH. No-op on POSIX. When no workspace resolves and the env var is unset, `gaia doctor` emits a legible, actionable message naming both remedies (`--workspace <path>` or reinstall) instead of a raw CRITICAL.

9. Workspace status (`gaia.install_root.workspace_status`): install declares no workspace and scans nothing. A workspace exists only when the user declares it with `gaia workspace declare <name> <path>` (`gaia.store.writer.declare_workspace`, which writes `root_path`); a name or root already declared is never rebound. Install reports the declared workspace holding the folder, or `gaia.project.not_declared_message` when none does. The plugin channel's SessionStart shows the same notice (`session_lifecycle._reconcile_install`). Repos are indexed only by `gaia scan --workspace <name>`, which owns each repo to the nearest declared workspace containing it (`tools/scan/classify.py`, R2) and never writes a root.

Workspace writes from hooks (`.claude/hooks` link, `settings.local.json`) anchor to `gaia/install_root.py::installed_root` -- the nearest recorded root, else the nearest `.claude/.plugin-initialized`, above the cwd -- so a session opened in a subfolder never seeds its own `.claude/`. A cwd inside a managed worktree (a recorded root's `.project-worktrees`, or the legacy central worktrees root) has no workspace: it raises `gaia/install_root.py::InsideManagedWorktree` and those writes are skipped rather than landing in the enclosing workspace. The `.claude/hooks` link only targets an installed package's hooks dir, never a git checkout (source tree or worktree), and SessionStart creates it only when executed, never when imported.

Note: no `project-context.json` is written. Project context lives in `~/.gaia/gaia.db`; `gaia scan --workspace <name>` indexes a declared workspace into it.

`gaia update` (`.claude/` exists): shares the same helpers via `_install_helpers.py` -- show version transition, create `settings.json` only if missing, merge permissions/env/hooks (union, preserves user config), recreate/fix broken symlinks, run `gaia migrate apply` and re-seed agent permissions if `schema_version` is behind `EXPECTED_SCHEMA_VERSION`, verify hooks/Python/DB schema/config.

The hook invoker is `python3 <script>` rather than executing the script directly, so missing exec bits on cross-platform checkouts do not break the install.

### Symlinks Created

```
.claude/agents    -> node_modules/@jaguilar87/gaia/agents/
.claude/tools     -> node_modules/@jaguilar87/gaia/tools/
.claude/hooks     -> node_modules/@jaguilar87/gaia/hooks/
.claude/config    -> node_modules/@jaguilar87/gaia/config/
.claude/skills    -> node_modules/@jaguilar87/gaia/skills/
.claude/CHANGELOG.md (file link) -> node_modules/@jaguilar87/gaia/CHANGELOG.md
```

(`_SYMLINK_NAMES` + `_SYMLINK_FILES` in `bin/cli/_install_helpers.py` -- 6 directory symlinks, including `opencode`, plus one file link.)

---

## 4. Test Pyramid

### Layers

| Layer | Command | Cost | Speed |
|-------|---------|------|-------|
| L1 | `npm test` | Free | Minutes (`pytest --collect-only -q` counts it) |
| L2 | `npm run test:layer2` | ~$0.10 | Minutes |
| L3 | `npm run test:layer3` | Free | Minutes |

### Layer-1 test admission

A test enters layer 1 only if it catches a regression a user or a release
would feel: install, upgrade or uninstall; security classification; approvals;
contract and gate integrity; data safety; a CLI contract other components
depend on. Before writing one, break that behaviour and watch the test fail;
a test that cannot fail for its regression is not evidence.

Not admitted, and deleted rather than repaired when found:

- **Text** -- a phrase of a skill, agent, README or workflow file. Prose that a
  program parses is a contract, not text: a denial's `approval_id` line, a
  CLI's JSON, a frontmatter field the host reads.
- **Internal detail** -- a helper's shape, a dataclass default, a private
  function whose break no user-visible path shows. Deleting one names the kept
  test that fails for the same break, shown by a mutation.
- **Environment** -- a test that passes or fails with the machine. The suite
  takes for granted only the own toolchain (D111): python and python3 by name,
  git, sh, bash, node, npm, bun and gaia (`OWN_TOOLCHAIN` in
  `tests/conftest.py`); anything else is a fixture the test writes.
- **Duplicate** -- a second test of a promise another test already fails for.
- **Slow boundary duplicate** -- one more subprocess bootstrap, install or
  upgrade of a path already driven. A test slower than 1 s must replace two or
  more tests.
- **Live or expensive integration** -- valuable but too slow for every pull
  request: it goes to `NIGHTLY_ONLY` in `tests/conftest.py`, which
  `.github/workflows/nightly.yml` runs.

Every test declares the behaviour it protects -- its docstring, its class's or
its module's. `tests/test_layer1_admission.py` enforces the mechanical part on
every layer-1 file and fails naming `file:line` and rule: R1, a Markdown file
of `skills/` or `agents/` read and asserted with a literal `in`; R2, a
workflow under `.github/workflows` read and asserted against a literal; R3, a
test with no declaration. Its `ADMISSION_ALLOWLIST` is closed: each entry names
file, rule and reason, and exists only while the pinned text is a parsed
contract.

### L1 Categories

| Category | Directory | What it tests |
|----------|-----------|---------------|
| Routing | `tests/layer1_prompt_regression/` | The routing table seeded from agent frontmatter |
| Hooks | `tests/hooks/` | Security classification, approvals, denials, tools (bash_validator, task_validator), host adapters, session and subagent lifecycle |
| Approvals | `tests/approvals/` | The host-neutral approval core, signatures, COMMAND_SET execution |
| CLI | `tests/cli/` | `gaia` subcommands: install, uninstall, bootstrap and migrations, doctor, dev, release, scan, memory, tasks |
| Contracts | `tests/contract/` | The agent contract envelope, its validator and the SubagentStop gate |
| System | `tests/system/` | Agent definitions in the build manifest, test-DB schema parity with production |
| Tools | `tests/tools/` | context_provider, episodic, surface_router, the simulators |
| Integration | `tests/integration/` | Cross-component paths: subagent lifecycle, grants, OpenCode plugin |
| Admission | `tests/test_layer1_admission.py` | The layer-1 admission rule above |

### L2 (LLM Evaluation)

| File | What it tests |
|------|---------------|
| `tests/layer2_llm_evaluation/test_agent_behavior.py` | Agent response quality via LLM judge |

### L3 (End-to-End)

| File | What it tests |
|------|---------------|
| `tests/layer3_e2e/test_installation_smoke.py` | npm install in a pytest `tmp_path`, symlinks, settings, hooks |
| `tests/layer3_e2e/test_hook_lifecycle.py` | Full hook lifecycle: pre/post tool use, session |

### Which Tests for Which Changes

| Change | Run |
|--------|-----|
| Hook module (security, tools, core) | `pytest tests/hooks/ -v` |
| Agent definition (.md) | `pytest tests/layer1_prompt_regression/ tests/system/ -v` |
| Skill content | `pytest tests/skills/ -v` (skill prose itself is not pinned by tests) |
| Context/routing | `pytest tests/tools/ tests/integration/ -v` |
| CLI tool (bin/) | `pytest tests/cli/ -v` |
| A new or changed test | `pytest tests/test_layer1_admission.py -v` |
| Any change (pre-commit) | `npm test` (full L1) |
| Pre-publish | `npm run generate:plugin-root && npm run pre-publish:validate` |

---

## 5. CLI Tools

The dispatcher is each install's own `bin/gaia` (`node_modules/.bin/gaia` in a package install folder, the plugin's `bin/gaia` on the plugin channel); agents call it by the absolute path their birth block names. Subcommands are discovered under `bin/cli/`.

| Command | Purpose | When to use |
|---------|---------|-------------|
| `gaia doctor` | Health check: schema, FTS5, symlinks, settings, hook files | After install, after update, debugging |
| `gaia status` | Installation snapshot: version, mode, DB path, last scan | Quick status check |
| `gaia metrics` | Usage analytics: tier distribution, agent invocations, anomalies | Performance analysis |
| `gaia history` | Session history viewer | Debugging past sessions |
| `gaia memory` | Curated memory, append-only (add/append/reclassify/link/checkpoint; add --replace and delete signed) + episodic inspect/search | Recall past episodes, curate notes, memory health |
| `gaia approvals` | List/accept/reject pending T3 approvals | Approval workflow |
| `gaia brief` / `gaia plan` | Brief and plan management against the DB substrate | Planning, brief lifecycle |
| `gaia context` | Display and refresh project context | Audit context state |
| `gaia paths` | Print resolved storage paths | Path debugging |
| `gaia workspace` | Workspace identity and consolidate operations | Multi-workspace setups |
| `gaia scan` | In-process project scanner | Refresh project context in ~/.gaia/gaia.db |
| `gaia install` | Bootstrap DB + workspace (run manually; no npm postinstall) | Fresh setup, manual repair |
| `gaia update` | Re-sync after a package upgrade | After bumping the version |
| `gaia cleanup` | Remove temp caches, old logs, `__pycache__` | Housekeeping |
| `gaia uninstall` | Disconnect Gaia from the workspace | Before package removal |

---

## 6. Metrics and Anomaly Detection

| Module | What It Tracks |
|--------|----------------|
| `audit/metrics.py` | Hook invocations, tier distribution, approval rates |
| `audit/event_detector.py` | Anomalous patterns in agent behavior |
| `audit/workflow_auditor.py` | Workflow compliance and audit trail |
| `gaia metrics` | CLI access to collected metrics |

---

## 7. Dev Workflow

### Dev Mode (symlinks to source)

```bash
# In any project directory:
ln -sf <gaia-source-checkout>/agents   .claude/agents
ln -sf <gaia-source-checkout>/hooks    .claude/hooks
ln -sf <gaia-source-checkout>/skills   .claude/skills
ln -sf <gaia-source-checkout>/tools    .claude/tools
ln -sf <gaia-source-checkout>/config   .claude/config
```

Changes to source files take effect immediately (no build step).

### Release Mode (npm install)

```bash
npm install @jaguilar87/gaia
# postinstall creates symlinks: .claude/* -> node_modules/@jaguilar87/gaia/*
```

### Test Isolation

```bash
mkdir ~/.gaia/scratch/<contract_id>   # your scratch entry, named by your contract_id
cd ~/.gaia/scratch/<contract_id>
mkdir test-project && cd test-project
npm init -y
npm install <gaia-source-checkout>  # installs from local source
gaia doctor                          # verify installation
npm test                             # run L1 suite from the source tree
```

### Version Bump + Publish

```bash
npm version patch|minor|major        # bump in package.json
npm run generate:plugin-root          # regenerate .claude-plugin/plugin.json + hooks/hooks.json
npm run pre-publish:validate          # validate
npm publish                           # publish to npm
```

---

## 8. Validation Tools

### Routing Simulator

```bash
python3 tools/gaia_simulator/cli.py "deploy the terraform changes"
```

Tests the surface-routing pipeline: prompt -> intent extraction -> agent selection. Validates that the DB-backed `surface_routing` table (seeded from agent `routing:` frontmatter) routes correctly without invoking any agent.

Components: `cli.py` (entry), `routing_simulator.py` (engine), `extractor.py` (intent), `skills_mapper.py` (skill resolution), `runner.py` (batch), `reporter.py` (output).

### Transcript Analyzer

```bash
# Within hooks, automatically invoked by subagent_stop
hooks/modules/agents/transcript_analyzer.py
```

Analyzes agent transcripts for contract compliance, skill adherence, and behavioral patterns. Used by `subagent_stop.py` to validate agent output. Paired with `transcript_reader.py` for parsing.

### Validator replay

```bash
python3 -m pytest tests/replay/test_validator_replay_diff.py -m replay
```

Classifies the truth table, curated cases, the store's shell history and sealed approvals with the merge-base Bash validator and the working tree, and fails past a cap in `tools/validator_replay/caps.json` (`tools/validator_replay/replay.py::check_caps`). Run it before landing a validator change; `tools/validator_replay/README.md` covers the variables and the declared files. The T3 grant lifecycle is tested under `tests/approvals/`; `tools/validation/approval_gate.py` enforces nothing and has no entry point.

### Doctor

```bash
gaia doctor
```

Full system health: schema, FTS5 sync, hook reachability, symlink integrity, agent_permissions seed, Python environment, config file presence, settings.json/settings.local.json correctness.

---

## 9. Index, Not Snapshot

Principle: **project-context is index, not snapshot** of cloud state. It captures names, identifiers, relationships, and semi-stable metadata declared in code or config — not real-time runtime values.

### What belongs in the index (keep)

- Project and account IDs (stable identifiers)
- Cluster names declared in Terraform/Helm
- Region and environment labels
- Agent permission matrices
- Stack, language, and tooling metadata

### What does not belong in the index (retire)

| Category | Examples |
|----------|---------|
| Cloud resource runtime status | pod counts, instance status, VPC IDs, subnet lists |
| API-discovered facts | load balancer DNS names, IP addresses, OIDC IAM bindings |
| Scanner-produced live data | pubsub topic lists, secret manager enabled flag, monitoring status |

Any field whose scanner requires a live cloud API call (`gcloud`, `aws`, `kubectl`) to produce is live-state — it belongs in scanner output, not the index.

### How to obtain live state

Run the appropriate cloud CLI at the moment the question arises:

```bash
gcloud compute addresses list                        # static IPs
aws elbv2 describe-load-balancers                    # load balancers
kubectl get pods -n <namespace>                      # pod status
terraform show -json | jq '.values.root_module'      # TF state
```

Do not cache the result in project-context. A stale live-state field silently misrepresents today's infrastructure.

### Enforcement

- `gaia/store/schema.sql`: DDL defines no columns for live-state narratives (`ci_cd_findings`, `cluster_discrepancy`). The schema cannot store what it does not define.
- `tests/unit/test_surface_routing_live_state.py`: guards that no `signals.keywords` in the DB-backed routing (seeded from agent `routing:` frontmatter) references a retired live-state field name.
