# Bin

The `bin/` directory holds the command-line surface of Gaia. There is one user-facing binary -- `gaia` -- and every operation is reached through a subcommand of it. The subcommands are not separate scripts you maintain individually; they are Python modules in `bin/cli/` that the dispatcher discovers at runtime.

The diagnostic model to learn first is `gaia doctor`. Every subcommand follows the same pattern -- parse args, resolve paths, run checks, exit with a status code -- so reading `bin/cli/doctor.py` once tells you how every other subcommand here works.

## When it runs

```
User runs: gaia <subcommand> [args]
        |
bin/gaia (Python entry point) loads the dispatcher
        |
bin/gaia imports the bin/cli/<name>.py named by the first argument as `cli.<name>` (every module but the `_`-prefixed helpers for --help, no argument or an unknown name) and keeps those that define register()
        |
Each module's register(subparsers) attaches its argparse + cmd_<name>() handler
        |
Dispatcher routes to the matched handler, which exits with a status code
```

There is **no npm `postinstall` hook** — install is non-invasive and bootstrap is lazy. The DB is created on the first `gaia` CLI use (`_ensure_db_bootstrapped` in `bin/gaia`, skipped for `install`, `uninstall`, `migrate`, `now` and `lint`, `_LAZY_BOOTSTRAP_SKIP`), and the install folder's `.claude/` config is written by `gaia install`. Every SessionStart also writes there (`run_first_time_setup` in `hooks/modules/core/plugin_setup.py`): it creates `plugin-registry.json` if missing (plugin data dir, else `.claude/`), merges Gaia's permissions and attribution into `.claude/settings.local.json` and adds `autoCompactEnabled: true` when the file lacks the key (a local `false` is kept), and syncs the npm channel's hook entries into it; the `.claude/hooks` link is the only link SessionStart creates or repairs (`ensure_workspace_hooks_link` in `hooks/modules/core/workspace_bootstrap.py`):

```
npm install @jaguilar87/gaia@<version> --save-exact   (or: pnpm add @jaguilar87/gaia@<version> --save-exact)
        |
(no postinstall — nothing runs automatically)
        |
First `gaia <cmd>` -> _ensure_db_bootstrapped() seeds ~/.gaia/gaia.db (lazy)
        |
gaia install [--channel npm|opencode|codex] -> backup + migrate, merges permissions/hooks,
                                       recreates symlinks, writes registry + .claude/gaia-manifest.json
                                       (without a Claude Code channel the manifest goes in .codex/
                                       or .opencode/; codex writes only the folder's real .codex/)
```

The one lifecycle script that remains is `preuninstall`:

```
npm uninstall @jaguilar87/gaia
        |
preuninstall script -> python3 bin/gaia uninstall --preuninstall
        |
Reverts the install manifest, removes Gaia-owned links, cleans caches /
logs / __pycache__, and surgically removes only Gaia's contributions from
settings.local.json and plugin-registry.json
```

npm 7 and later do not run a package's `preuninstall`, so the documented order is `gaia uninstall` first, then `npm uninstall`.

No Claude Code session is involved in either case. The subcommands run in a normal Python process and interact with the filesystem directly.

## What's here

```
bin/
├── gaia                       # Python entry point — dispatches to bin/cli/<name>; its --help epilog is the lane map the orchestrator guard enforces;
│                              #   main sets GAIA_STORE_ENTRY_POINT, so it and its children may write the real gaia.db (gaia/store/writer.py::real_store_refusal)
├── plugin-dryrun.sh           # Plugin dry-run harness used by the release gate
├── pre-publish-validate.js    # Pre-publish gate for the release pipeline
├── python-detect.js           # Python runtime detection helper for npm lifecycles
├── validate-sandbox.sh        # End-to-end consumer-install verification harness
├── README.md
└── cli/                       # Subcommand modules (one file per subcommand)
    ├── __init__.py            # Package marker; discovery lives in bin/gaia
    ├── _install_helpers.py    # Shared helpers for install/update (private, leading _)
    ├── _codex_install.py      # The Codex row of the install host table: .codex/hooks.json behind the launcher, config.toml, agents, skills; refuses Codex below 0.178.0; also the version, hook and trust state gaia doctor's Codex check reports (private)
    ├── _codex_load.py         # A packed tarball installed for Codex in an isolated home, one codex exec turn against a loopback scripted model, judged by its host-codex session row while live, the birth block the model received and the hook trace; backs release check's codex:load gate (private)
    ├── _legacy_cleanup.py     # What install removes of a 5.3 or 5.4 workspace: .claude runtime data and approval grant files; a launcher an earlier install put on PATH is left for gaia doctor to name (private)
    ├── _manifest.py           # The install manifest (.claude/gaia-manifest.json, or .codex/ or .opencode/ in a folder no Claude Code channel was installed in): record on install, revert on uninstall, per-channel ownership (private)
    ├── _leftovers.py          # What uninstall removes or lists as left beyond the manifest: package lines, gaia dev caches (private)
    ├── _dev_plugin.py         # gaia dev --channel plugin: the local gaia-dev marketplace and its undo (private)
    ├── _brief_scope.py        # Shared brief lookup by name across workspaces (private)
    ├── _converge.py           # Shared drift-free convergence primitives for dev/release (private, no register())
    ├── _install_state.py      # Read-only install state per channel (declared/registered/installed/running), splits, and the --target plan; backs `gaia doctor --channels` (private)
    ├── _opencode_load.py      # OpenCode 2's server-log record of loading Gaia: read by doctor, and a server started in an isolated home for release check's opencode:load gate (private)
    ├── _pack_helpers.py       # shared `npm pack` primitive for dev/release (private, no register())
    ├── ac.py                  # gaia ac         — acceptance criteria for briefs (DB-canonical)
    ├── approvals.py           # gaia approvals  — list/pending/show/question/request-set/request-file-write/approve/revoke/reject/reject-all/history/replay/clean/stats/audit-secrets T3 grants
    ├── brief.py               # gaia brief      — feature briefs / specs lifecycle (close verifies, retire archives overtaken work), set-project, history (brief_events)
    ├── cleanup.py             # gaia cleanup    — preuninstall: caches, logs, __pycache__; --sweep runs the session-start sweep
    ├── context.py             # gaia context    — show / scan / get / query / wipe / prune-workspaces project context from gaia.db
    ├── contract.py            # gaia contract   — build/validate an agent_contract_handoff draft by-value: init/set/add/view (--field for one subtree)/validate/finalize + fill --json, plus reconcile for hook-written residue rows
    ├── contract_proposals.py  # gaia contract proposals — list/accept/dismiss/backfill what turns proposed (update_contracts, memory_delta, recurring-gap threads), one by id or a whole contract with --contract-id, and reconcile the context ones their contract already wrote; attached to contract.py's parser
    ├── defects.py             # gaia defects    — row-level triage of subagent anomalies and graded hook-log failures
    ├── dev.py                 # gaia dev        — fast local dev loop: pack/link + install + wire, one command, per --channel
    ├── doctor.py              # gaia doctor     — system health check (the model to learn); --channels is the install verdict alone, --target <v> the steps to that version
    ├── evidence.py            # gaia evidence   — per-AC evidence (three-tier storage)
    ├── history.py             # gaia history    — recent agent sessions
    ├── install.py             # gaia install    — migrate the DB, wire settings and symlinks, record the manifest (run manually; no postinstall; declares no workspace)
    ├── lint.py                # gaia lint       — read-only checks over a branch; `lint comments` is the pre-push comment limit
    ├── login.py               # gaia login      — start a CLI login in its own session and print its link as JSON; status reports pending/complete/failed
    ├── map.py                 # gaia map        — what is live now with the verb that moves it, the five habits, intent -> capability; read-only
    ├── memory.py              # gaia memory     — curated memory, append-only (add/append/reclassify/link/move/checkpoint, --from-file batches for reclassify/link/move; add --replace and link --delete signed; declare, signed, records a tool's effect or a project command form that no hook reads yet) + reads (show [--links|--history], story) + episodic log (stats, search, episode-show)
    ├── memory_story.py        # backs `gaia memory story` (lineage narration); imported by memory.py, no register() of its own
    ├── metrics.py             # gaia metrics    — usage analytics (DB-canonical episodes/anomalies + audit-log tier/commands)
    ├── migrate.py             # gaia migrate    — plan [--json] | apply | restore --from <backup> | backup | diagnose [--json]: backup, one transaction, --consent-chain for data-reaching chains; MIGRATION_RULE, the one statement of who applies a chain, which README.md, INSTALL.md, scripts/migrations/README.md, skills/gaia-release and the session start repeat; plan_report() for other commands
    ├── milestone.py           # gaia milestone  — milestone management for briefs (DB-canonical)
    ├── notifications.py       # gaia notifications — reports, reminders and routines (add/list/show/ack/snooze/cancel)
    ├── now.py                 # gaia now        — local time, UTC offset and zone; opens no database
    ├── open.py                # gaia open       — resolve one KIND:SCOPE/ID#FIELD reference to anything Gaia stores, read-only
    ├── paths.py               # gaia paths      — report the resolved storage paths and create the ~/.gaia layout
    ├── plan.py                # gaia plan       — manage plans (one per brief, DB-canonical); change approve over a failed gate takes --rewrites-failed-gate, signed
    ├── project.py             # gaia project    — move a project, its briefs and its profile into another declared workspace
    ├── query.py               # gaia query      — cross-surface read-only query (memory, episodes, harness_events)
    ├── release.py             # gaia release    — check (Layer 2 local gate) | publish (Layer 3 trigger sequence) | set-stable | smoke
    ├── scan.py                # gaia scan       — project scanner over a declared workspace; writes scan results to gaia.db (DB-canonical)
    ├── session.py             # gaia session    — preview the SessionStart birth block, print a session's ledger (snapshot), set its resume point
    ├── signals.py             # gaia signals    — curated changes other sessions made, each with the command that opens it; never moves the cursor
    ├── status.py              # gaia status     — quick installation snapshot
    ├── task.py                # gaia task       — manage tasks within plans (DB-canonical)
    ├── uninstall.py           # gaia uninstall  — full, one channel (--channel), or preuninstall removal
    ├── update.py              # gaia update     — re-wire the channels the manifest records after a package upgrade
    ├── usage.py               # gaia usage      — ingest Claude Code transcripts into token_usage | show tokens per plan or session
    ├── workspace.py           # gaia workspace  — declare/list/current/info, curate, retire (with undo) and merge of workspace files
    └── worktree.py            # gaia worktree   — create/release/list/show a specialist's isolated git worktree
```

**`gaia contract` (by-value contract construction):** a turn born at dispatch already has an `agent_contract_handoffs` row before it runs anything, so `init` is no longer the required first step -- `set`/`add`/`fill --json` adopt that identity implicitly on their own first call against the same `--draft-id` (`_maybe_adopt_draft`: only converges an id whose row already exists, never mints one, and recovers the row's real mirrored evidence instead of a blank envelope when the row already carries any), each call validating the full resulting envelope on write (no false-pass) before persisting; `view` is pure read and never adopts or materializes a draft file -- it prints the current draft (or, with `--field <dotted-path>`, ONLY that subtree of the envelope, addressed with the same dotted-path scheme `set` uses -- an absent path is a clean non-zero-exit error), falling back to the row's own `raw_handoff_json` (`_freshest_envelope`) when no draft file exists, without ever writing one; `validate` reports the verdict without mutating (and, like `view`, never auto-adopts); `finalize` confirms the verdict and writes the SOLE, idempotent `agent_contract_handoffs` row. `reconcile` is a different door for a different kind of row and is deliberately NOT a relaxation of `finalize`: the SubagentStop backstop keys a residue row `hook-backstop.{agent_id}.{session_id}`, whose first dot-segment is the literal `hook-backstop` — a value `AGENT_ID_PATTERN_TEXT` forbids, so `_maybe_adopt_draft` cannot materialize a draft for it and `finalize`'s identity-coherence check could never be satisfied by any value. Such a row was unclosable by every route, and it accumulates in `gaia contract list --cut` as a false positive for a turn whose verdict already closed clean on another row. `reconcile --contract-id <id> [--harness-id <id>] [--superseded-by <contract_id>]` clears only the cut mark (via `gaia.store.writer.reconcile_cut_row`, which writes `cut_reason` and `raw_handoff_json` and nothing else), NEVER touches `agent_state`, and refuses any row lacking a hook-capture marker — so a genuinely cut turn stays visible where the signal is meant to find it. `gaia contract init --agent-id <id>` still mints a draft (its own contract id, never `CLAUDE_SESSION_ID`) and remains the explicit path for a turn with no identity injected at all. Every verb delegates to the single combined validator entry point (`gaia.contract.crosscheck.validate`, which layers `gaia.contract.validator`'s pure-stdlib shape check under a gaia.db cross-check) — this CLI never re-implements shape rules. See `skills/agent-contract-handoff/SKILL.md` for the field schema and `gaia/contract/validator.py` for the SSOT repair message.

**Fast local dev loop and release flow (`gaia dev`, `gaia release`):** `gaia dev --channel npm|plugin|opencode [--workspace <path>]` collapses the manual `npm pack` + `npm/pnpm add <tarball>` + `gaia install --channel npm` sequence into one command. `gaia release check [--functional] [--local-suite] [--gh PROGRAM]` runs the full Layer 2 pre-release gate (drift check, npm-sandbox install, plugin dry-run, tests, convergence) as one command; the tests gate reuses a green `CI verdict` for HEAD's tree and runs `npm test` only without one, or with `--local-suite`. `gaia release publish [version] [--dry-run] [--local-suite] [--gh PROGRAM] [--branch NAME]` runs the Layer 3 trigger sequence -- version bump, tests (same CI-verdict reuse), commit, tag, then the Tier-3 `git push --atomic origin HEAD:refs/heads/<branch> refs/tags/v<version>` and `gh release create` that hand off to `.github/workflows/publish.yml`; a stable runs from `main`'s tip, already at its version, and pushes only its tag. `gaia release set-stable [version] [--branch NAME]` moves `release/x.y.z` from `x.y.z-rc.N` to `x.y.z` (bump, commit, push of that branch) before its PR merges into `main`. Every `gh` call goes through `--gh` (default `gh`), so with several accounts name a wrapper that sets the account for its own process (`gaia release publish <version> --gh <wrapper>`); it never runs npm's own registry-publish step itself, that stays in CI, which publishes through npm trusted publishing (OIDC). See `skills/gaia-release/SKILL.md` for the full three-layer model these commands implement.

## Conventions

**Subcommand contract:** Every file in `bin/cli/` that exposes a subcommand defines two functions:

```python
def register(subparsers) -> None:
    """Attach this subcommand's argparse parser. Called by bin/gaia."""
    p = subparsers.add_parser("<name>", help="...")
    p.add_argument(...)
    p.set_defaults(func=cmd_<name>)

def cmd_<name>(args) -> int:
    """Handler. Receives parsed argparse Namespace, returns exit code."""
```

Modules whose name starts with `_` (e.g. `_install_helpers.py`) are private helpers, never registered as subcommands. Files that expose only utilities and no `register()` are also skipped by the dispatcher.

**Lanes:** a new subcommand that the orchestrator may run belongs in the READ or orchestrator-WRITE lane of the `_EPILOG` in `bin/gaia` AND in `ALLOWED_READ_PHRASES`/`ALLOWED_WRITE_PHRASES` of `hooks/modules/security/gaia_cli_only_guard.py`; `tests/cli/test_help_lanes_match_guard.py` fails when the two differ. Anything else is denied to the orchestrator and is named under the lane of the specialist that owns it.

**Caller:** every write names who runs it with `--caller`, anywhere after `gaia`: a dispatched turn names the id its kernel's `# Your CLI` block gives (the host payload's `agent_id`), the main session names `main`. `bin/gaia` removes the argument before any parser runs, so no subcommand declares it, and exports the turn as `GAIA_DISPATCH_TURN` for the readers in `gaia/agent_identity.py`. A turn is judged as the agent its hook-born contract row records (`gaia/agent_identity.py::bind_caller_agent`; a resumed turn reads its continuation row, which inherits the name): with no `GAIA_DISPATCH_AGENT` that name becomes it, an exported one must agree with it, and a turn whose rows record no agent is refused with exit `2` -- it needs a fresh dispatch -- rather than run as a human. Under a host session (`CLAUDE_CODE_SESSION_ID`, `GAIA_HOST_SESSION_ID`) a write naming no caller is refused with exit `2` and the form to run, unless OpenCode's plugin exported `GAIA_DISPATCH_AGENT` under its `GAIA_HOST_SESSION_ID` (Claude Code exports no identity, so there the variable names no one; `gaia/agent_identity.py::host_exported_agent`); a caller that disagrees with the exported turn is refused too, and so is `--caller main` from a process whose nearest ancestor started with a dispatch identity under the same host session, read from `/proc` on Linux (`gaia/agent_identity.py::inherited_dispatch`), so a script that unsets the identity still runs as its turn. What reads is decided per verb path of the CLI's own grammar (`hooks/modules/events/gaia_cli_grammar.py`, generated from these parsers): `cli_caller_guard.py::READ_VERBS` and `WRITE_VERBS` classify every path, a path the CLI does not define runs nothing, and `--dry-run` on a verb that defines it is a simulation; a contract write names its turn through `--draft-id`. Another install's CLI is exempt only for its own `install`/`update`. A terminal with no host session names none. The PreToolUse hook holds the same argument to the payload (`cli_caller_guard.py::check`).

**Lifecycle binding:** Only `gaia uninstall` (preuninstall) is wired to an npm event via `package.json` `scripts`. There is no `postinstall` — install bootstraps lazily on first `gaia` use (`_ensure_db_bootstrapped` in `bin/gaia`) and via explicit `gaia install`. The `--postinstall` flag on `gaia install` still exists for fail-soft non-interactive callers, but nothing in the npm/pnpm lifecycle invokes it automatically.

**Path resolution:** Subcommands resolve paths through symlinks to the source package using `Path.resolve()`. The pattern is visible in `cli/doctor.py`.

**Exit codes:** `0` on success, `1` on warnings, `2` on errors -- do not print a success line and exit non-zero, or vice versa. Plain `gaia doctor` is the exception: warnings exit `0` and show as `status: degraded` in `--json`, which is what the release sandbox harness (`validate-sandbox.sh`) reads; `gaia doctor --channels` keeps `1` for install residue.

**Cleanup footprint:** Full cleanup (the default, used by `gaia uninstall`) reverts the install manifest (`.claude/gaia-manifest.json`, or `.codex/` or `.opencode/` where no Claude Code channel is installed) -- every file, link and settings key `gaia install` wrote returns to its prior state, and files Gaia did not create are kept -- and removes a `.claude/.plugin-initialized` marker an earlier version left there (the marker now lives in the Gaia data home, `~/.gaia` or `GAIA_DATA_DIR`, beside the logs and session state every channel shares, and uninstall does not touch it). Two files are handled surgically because they are shared with Claude Code: `settings.local.json` has only Gaia-injected keys removed (agent identity, its env var, Gaia's permission entries, the permission mode, hidden attribution and `autoCompactEnabled` while they hold Gaia's values; user content is preserved); `plugin-registry.json` has only Gaia's `installed[]` entry removed and is deleted only if it contained nothing else. The user DB at `~/.gaia/gaia.db` is NEVER deleted by `gaia uninstall` -- there is no purge path. By default, uninstall takes a gzip snapshot of the DB before it runs (pass `--no-backup` to skip that snapshot); `SessionStart` independently snapshots the DB at most once per 24 h (`hooks/modules/session/db_backup.py::maybe_backup_db`, throttled on the newest `sessionstart` snapshot). The session only decides: a due backup runs in a detached child that verifies the copy before publishing it, and a throttled launch starts nothing and writes no status. Session snapshots keep 7 daily, 4 weekly and 3 monthly (`prune_gfs`), `uninstall` snapshots are exempt, and pre-migration and workspace backups keep the newest 3 of each kind; all of them are verified gzip files written by `gaia/paths/backup.py`. The canonical sources for what gets removed are `cli/_manifest.py`, `cli/_leftovers.py` and `cli/cleanup.py` (`_clean_settings_local_json`, `_remove_plugin_registry_entry`). `gaia uninstall --channel npm|plugin|opencode` is the per-channel cleanup (`_manifest.uninstall` -> `_uninstall_channel`): npm and the plugin share `.claude/`, so uninstalling either takes back every Claude Code entry in the manifest, while OpenCode owns `opencode.json` and `.opencode/` and is removed on its own with `--channel opencode`. The remaining channel stays recorded, the package copy stays while it runs from it, and hook state and `gaia dev` caches stay; once the named channel is the last one recorded, the full cleanup runs.

**`package.json` `bin` field:**

```json
{
  "bin": {
    "gaia": "bin/gaia"
  }
}
```

A single binary; subcommands are discovered, not registered.

## See also

- [`package.json`](../package.json) -- exposes `bin/gaia`; `scripts.preuninstall` wires the one lifecycle subcommand (no `postinstall`; see `_install_note`)
- [`INSTALL.md`](../INSTALL.md) -- installation workflow that calls `gaia install`, `gaia workspace declare` and `gaia scan`
- [`hooks/README.md`](../hooks/README.md) -- `gaia doctor` verifies the hook registrations are valid
- [`hooks/modules/security/gaia_cli_only_guard.py`](../hooks/modules/security/gaia_cli_only_guard.py) -- the allowlist the `gaia --help` lane map must equal
- [`bin/validate-sandbox.sh`](./validate-sandbox.sh) -- end-to-end harness that drives `gaia` subcommands against a fresh tarball install
- [`skills/gaia-release/SKILL.md`](../skills/gaia-release/SKILL.md) -- the three-layer install/release model `gaia dev` and `gaia release check|publish` implement
- [`skills/gaia-verify/SKILL.md`](../skills/gaia-verify/SKILL.md) -- how to validate what `gaia dev` / `gaia release check|publish` just installed or triggered
- [`skills/agent-contract-handoff/SKILL.md`](../skills/agent-contract-handoff/SKILL.md) -- the field schema `gaia contract` builds and validates by-value
- [`gaia/contract/validator.py`](../gaia/contract/validator.py) -- the portable form-layer validator (SSOT for `CANONICAL_REPAIR_MESSAGE`) every `gaia contract` write delegates to
