# Changelog: CLAUDE.md

All notable changes to the gaia-ops orchestration system are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Gaia runs on Codex 0.178.0 or later, in the one folder where you install it.** `gaia install --channel codex` writes the folder's `.codex/` and nothing in `~/.codex`; you then open Codex in that folder and trust the project and its hooks. The orchestrator, the specialists, memory and signatures work there: a command or an MCP call that changes something waits for your answer in a form Gaia opens inside Codex. By default Codex asks before leaving its sandbox, writes only in the folder, the temp folder and Gaia's data folder, and has network access. On Windows it passes Gaia's tests in CI with Codex's `unelevated` sandbox and is not yet confirmed on a user's machine; `gaia install` and `gaia doctor` say so there. [CODEX.md](./CODEX.md) is the guide.
- **Known limit: on Codex, a script whose contents Gaia's hooks do not see can forge your approval.** It can write Gaia's database, record an approval you never gave, and so get a command run outside Codex's sandbox.
  - *Why:* Gaia's data folder has to be writable inside the sandbox, and approvals are kept there. The same script can also change Gaia's list of open sessions or its installed copy, or use an approval you gave before the specialist does. Claude Code and OpenCode have the same direct write, with no sandbox to escape.
  - *A false shell is a second way out.* Codex looks up its shell by name on `PATH` before any Gaia hook runs, so a file with a shell's name in a `PATH` folder Codex can write can run outside the sandbox. Gaia refuses a command or an edit that visibly puts one there, and `gaia doctor` and the session start warn. A file that a hidden script writes, that arrives with a clone, a checkout, an archive or a package install, or that was already there is not stopped, and a few rare commands get past too: a build that takes the folder and the name through separate options, or a runner that enters the folder and runs other code there. The check also refuses some ordinary commands by mistake; [CODEX.md](./CODEX.md#ordinary-commands-gaia-refuses-by-mistake) gives another form for each.
  - *What still holds:* without such a script or file, a command Gaia's hooks see that changes something needs your signature, and runs once and only as you signed it.
  - *On Windows,* the tests used Codex's `unelevated` sandbox: signed commands ran once and only as signed, and a planted `pwsh` ran outside the sandbox. The `elevated` and `mxc` sandboxes were not measured, and the forged approval was measured on Linux only.
  - *What to do:* do not use Gaia on Codex with a repository whose scripts you do not trust. The limit is accepted for 5.10.0; closing it is later work, with no version or date set. [INSTALL.md](./INSTALL.md#the-limit-of-a-signature-on-codex) has the detail.
- **`gaia release set-stable` moves a release branch from its last RC to the stable before the PR merges.** CI fails a pull request into `main` that declares a pre-release version, and nothing moved `release/x.y.z` off `x.y.z-rc.N`. Run from the branch's tip, it bumps every version source to `x.y.z` and folds the CHANGELOG, commits, and pushes the branch with no tag. It refuses a branch that is not at an RC, another version, and any push target but `release/x.y.z`. `gaia release publish x.y.z` then runs from `main`'s tip: it refuses unless `main` already declares `x.y.z` and HEAD is `main`'s tip, bumps and commits nothing, and pushes only the tag, never `main`.

### Changed

- **A shell command that shows a protected file is refused unless its program only reads it.** The guards refused the writers they listed, so `mytool --out=.claude/settings.json`, `git rm .claude/settings.json`, `scp h:x .claude/settings.json` or `git restore .gaia/gaia.db` ran. Now a line that names a `.claude` settings or hook file, the Gaia store or the folder that holds one is refused with no signature request for any program Gaia does not know as a reader, on Claude Code, OpenCode and Codex, in either slash and inside any wrapper. Reads, text that mentions the path, the `gaia` CLI and the other files of `.claude` keep their verdict. Change a `.claude` file with Edit or Write, which asks for your signature, and the store with the `gaia` CLI. A script handed the path is refused too, even when it only reads it; one that writes the file from its own code, with nothing on the command line to show it, is still not stopped. A copy that brings in a whole `.claude` or `.gaia` folder and shows it asks for your signature or is refused: `rsync`, `scp`, `robocopy`, `xcopy`, `unzip` and `7z` ran it without asking. One that brings the folder without showing it, by a wildcard or inside an archive, can still run. Taking a copy out runs with `rsync`, asks with `cp` and `tar`, and is refused for `.claude` with other programs, such as `zip` or `robocopy`. Some ordinary commands can still read a file of secrets: closing those reads is planned for the next version. [INSTALL.md](./INSTALL.md#what-gaia-refuses-and-what-it-asks-you-to-sign) lists what each check covers and what gets past it.
- **An MCP call that changes something waits for your signature, on Claude Code, OpenCode and Codex.** Before, a specialist's call ran with no signature from Gaia. Now a call that changes something, or whose name does not say whether it does, shows you the server, the tool, the exact arguments and the effect. Your signature runs that call once, for the specialist that asked. A call that only reads runs freely. One whose arguments carry a password or a token Gaia recognizes is refused.
- **A compaction carries what was not concluded, and closing the session resolves it.** Before, the summary was asked to keep conversation-only facts under a label nothing read afterwards, and the `memory` skill had the orchestrator ask before superseding a decision you had stated. Now every compaction's summary ends with two sections: `## Backed changes not yet stored`, each line with the fact, code, artifact or conclusion that backs it, and `## Unconcluded`, copied whole from one compaction to the next. The session start after a compaction tells the orchestrator to store the first in silence and leave the second as it is, and a compaction asks you nothing. When you close the session (`session-reflection`), each unconcluded matter that now has a fact is stored, the rest reach you as a short list, this session's briefs, plans, tasks and pending specialist proposals are reconciled, and the reflection fits one screen: one line of what was saved, the open matters that need you, and at most two sentences on how the session was orchestrated and two for you, each naming a real moment of the session and what to do next time; what any user would want is filed as a Gaia defect instead of a sentence. "Cierra la sesión", "reflexionemos" and "close the session" start the close. A change with backing supersedes the stored row with no question, as a new row; only a genuine and important conflict is asked, at close. A session that ends with no close loses its unconcluded list. The summary instructions no longer say the resume point carries the active plan and task, which the session ledger never held.
- **Installing Gaia turns Claude Code's auto-compact on in the workspace.** `gaia install` and `gaia update`, and every session start of the plugin channel, add `"autoCompactEnabled": true` to the workspace `.claude/settings.local.json` when the file does not set it, so a long session compacts instead of hitting the context limit. The workspace file outranks your user settings, so a `false` in `~/.claude/settings.json` no longer applies in a Gaia workspace. To keep auto-compact off there, write `"autoCompactEnabled": false` into the workspace `.claude/settings.local.json`; Gaia keeps that value. A workspace already installed gets the key at its next session start or `gaia update`, and `gaia uninstall` removes it. The `DISABLE_AUTO_COMPACT` and `DISABLE_COMPACT` environment variables still turn it off.
- **Gaia lives per folder.** Every Claude Code setting Gaia writes goes into the folder's `.claude/settings.local.json`; no Gaia writer touches the folder's `.claude/settings.json` or the user's. Every plugin command Gaia prints or documents passes `--scope local`, and none installs Gaia with `npm -g`. `gaia install`, `gaia dev` and the first-time setup refuse the home folder, its ancestors and the host's user configuration folders (`gaia/install_root.py::machine_wide_target`). `gaia doctor` warns on Gaia registered at user, project or global scope, a global npm copy or a global OpenCode entry, and `gaia doctor --target` lists the move of each into the folder instead of upgrading it in place. All folders still share `~/.gaia/gaia.db`.
- **No `gaia` launcher on `PATH`.** `gaia install` writes no `~/.local/bin/gaia` and runs no `setx`, and `--path` is gone. Each session runs its folder's own CLI: Claude Code's session start puts the install's `bin/` on the session's `PATH`, as OpenCode's plugin already did. `gaia doctor` names a launcher an earlier install left, with the command that removes it; `gaia uninstall` removes one that runs this folder's copy.
- **Signing a plan change over a failed gate (schema v80).** `gaia plan change approve` on a change that reaches a gate whose latest verdict is fail is refused unless it carries `--rewrites-failed-gate`, a form that asks for your signature; the orchestrator asks you before it requests such a change. The signed approve records the failed gates it covered, and `apply` refuses any other failed gate it reaches, naming the withdraw. Migration v79 -> v80 adds `plan_changes.signed_failed_gates` and is backward compatible.
- **The `gaia-release` skill follows the per-folder rule and promotes a stable through the PR.** `gaia dev --channel plugin` may target the folder you work in; release commands run from the checkout's `bin/gaia` with `--gh ghx`; an RC is installed in a plugin folder and an npm folder for the live smoke; a stable is set on the release branch with `gaia release set-stable`, merges the release PR into `main` once CI is green, then publishes from `main`'s tip.
- **Gaia no longer writes empty settings.** Installing no longer creates an empty `.claude/settings.json`, and neither channel adds an empty `"ask": []` to the permissions in `.claude/settings.local.json`; both configured nothing. What an earlier release wrote is removed by `gaia uninstall` or `gaia cleanup` while it is still empty. `gaia update --dry-run --json` no longer reports a `settings_json` step, and `gaia scan` no longer flags a missing `.claude/settings.json`.

### Fixed

- **`npx gaia doctor` no longer warns about the folder's own `node_modules/.bin`.** npx puts it on `PATH` for its own run. When your terminal's `PATH` has it, the `Codex shells` warning still shows.
- **`gaia scan` of a declared folder with no git repository yet exits 0 and says what to do next.** It used to fail with `no git repos under root`, as any other folder without one still does.
- **The commands Gaia prints to declare and scan a workspace run as printed.** They start with `npx gaia` or `pnpm exec gaia` where the package is installed in the folder.
- **`gaia uninstall` backs up the database Gaia uses, in a file only you can read.** It ignored `GAIA_DATA_DIR` and `GAIA_DB`, and created the backup readable by every user of the machine. `gaia dev` and `gaia release` now read `GAIA_DATA_DIR` too.
- **`gaia install` and `gaia doctor` no longer ask for an OpenCode environment variable.** OpenCode 2 runs subagents in the background without it.
- **A protected path written with backslashes is checked like the same path with slashes.** A command such as `type config\.env` or `cp x .claude\settings.json` could pass, because the check read the line only as bash does, without its backslashes. Gaia now reads it as bash and as Windows do, on every host, and refuses when either one reaches a file of secrets, a protected `.claude` file or the store. Text that only holds a backslash, such as a search pattern or a commit message, still runs freely.
- **On OpenCode a specialist is offered the MCP tools its definition lists, and your own rules survive a reinstall.** The install dropped every `mcp__` tool from the agent map, so `gaia-operator` never saw its Microsoft 365 reads, and each install rewrote Gaia's agents whole, losing any permission you had added to them in `opencode.json`. Now the listed MCP tools are allowed by the name OpenCode gives them, a rule you added or made stricter stays through install, update, dev and uninstall, and one you loosened returns to Gaia's value. `INSTALL.md` (Surface 3) says where to write your own rules.
- **`gaia doctor` tells the truth in a folder with only Codex or only OpenCode.** It looked for Claude Code's files there, so a healthy install ended in `CRITICAL`, and `--workspace` refused the folder. Now the checks that only concern Claude Code say they did not run, `Workspace initialized` fails naming any file of the install that is missing, and `--workspace` accepts the folder. A folder with Claude Code reports as before.
- **`gaia update`, `gaia uninstall` and `gaia cleanup` work on the folder you run them in when it has only Codex or only OpenCode.** They looked for a `.claude/` and climbed to the first parent folder that had one, so `gaia uninstall` could take Gaia out of that parent instead. `gaia status`, `gaia history` and `gaia metrics` climbed the same way, often to your home folder, where Claude Code keeps its own `.claude/`, and reported on that folder; with no `.claude/` above, they said Gaia was not installed. They now use the folder with the install too.
- **`gaia context scan` works again.** Without `--dry-run` it crashed on every host with `'Namespace' object has no attribute 'root'`. It now runs `gaia scan` on the folder you are in, for the declared workspace that holds it. In a folder no workspace declares, it writes nothing, exits 1 and names `gaia workspace declare <name> <path>`. `--dry-run` still scans nothing; it names the same folder and its workspace, where it used to name the nearest parent with a `.claude/`.
- **A specialist's turn that ended before its closing checks is no longer recorded as complete on OpenCode and Codex.** When the host closed a specialist that had written "complete" but never passed Gaia's checks, or had failed them, the turn was stored as complete and could not be corrected. It is now stored as cut and in progress, as on Claude Code, and the specialist can still close it properly afterwards.
- **`gaia doctor`'s "OpenCode plugin load" passes only when Gaia's plugin ran in your session.** It passed on OpenCode's server log line alone, which OpenCode writes for any plugin file at the registered path, so a file that runs none of Gaia passed too. Now an OpenCode session's first message pins the build its bridge runs in the session registry, as Claude Code's session start does, and the plugin exports the root session to every shell as `GAIA_HOST_ROOT_SESSION_ID`. The check still names the OpenCode version and the log line, and passes only when this shell's session pinned the current build of the copy OpenCode loaded; run from a terminal or from a session Gaia did not start it reports info, and a session pinned to another copy or an older build warns.
- **The session registry lives in Gaia's data home.** `session_registry.json` moved from `~/.claude` to `~/.gaia` (or `GAIA_DATA_DIR`); a registry an older Gaia left in `~/.claude` is moved on first use, and once both exist `gaia doctor` warns with the step that removes the old one.
- **`gaia dev` keeps the signed `--caller` in the processes it starts.** `--from-worktree` re-runs the worktree's `gaia dev`, and every dev runs the installed copy's `gaia install`; both dropped `--caller`, so a signed dev run by a specialist was refused. An installed copy older than this release still drops it on `--from-worktree`.
- **First-time setup writes into the folder it checks, never your home.** A workspace root recorded at the home folder made setup write `settings.local.json` into Claude Code's user folder; such a root is now skipped.
- **Plain `gaia doctor` flags a plugin registered in the folder's shared `.claude/settings.json`**, with the `--scope project` uninstall or disable and the local add that move it; only `gaia doctor --target` did before.
- **`gaia uninstall` keeps a Gaia setting you changed.** Uninstall used to remove every key Gaia had added to `.claude/settings.local.json`, including one whose value you had changed since, such as `autoCompactEnabled` turned to `false`. It now removes such a key only while it still holds the value Gaia wrote. Installs recorded before this release keep the old behavior until their next `gaia install` or `gaia update`, or a plugin session that writes the settings, rewrites the manifest.
- **`gaia cleanup` removes every Gaia setting `gaia uninstall` removes.** Its full mode left the hidden `attribution`, `permissions.defaultMode`, `worktree.bgIsolation` and `autoCompactEnabled` in `.claude/settings.local.json`. It now uses the same list of Gaia keys as uninstall, and keeps your own keys.
- **Release gate 5 accepts a store a newer release already migrated, when that release still admits this code.** `gaia release check` failed whenever the shared `~/.gaia/gaia.db` was ahead of the code, though the bootstrap opens such a store while its `min_code_version` admits the code. The gate now follows the same rule, and fails only a store whose floor is above this code.
- **A breaking chain from one folder can no longer strand another folder unseen.** `gaia install`, `gaia dev` on every channel and the first-time setup record their folder under `~/.gaia/state/install-folders`, and a full `gaia uninstall` forgets it. The stranding check of `gaia install` and `gaia doctor --channels` and `--target` now count the copies of every recorded folder, and name the `gaia doctor --target <version> --workspace <folder>` that moves each one.
- **The plugin channel runs the stranding check before it migrates the store.** A plugin session that found the shared store behind migrated it without asking whether another copy would be stranded; it now refuses the same way `gaia install` does, and says to start the session again once the other copies move.
- **A migration number reused on another release line is refused, not skipped (schema v81).** The ledger kept only each migration's number, so a store sealed by one line's v81 skipped a different v81 from another line without a word. Migration v80 -> v81 adds `schema_version.checksum`; each migration applied from now on records the checksum of its file, rows applied before stay without one (unverified), and a checksummed number whose file differs or is missing stops the bootstrap and shows as `diverged` in `gaia migrate plan`. The migration is backward compatible.
- **The release's live smoke runs on the RC installed in two folders.** `gaia release smoke --live` and gate 7 expected a global npm copy, which the per-folder rule forbids. They now take the plugin cache of the folder that installed the RC as a plugin and the `node_modules` of the folder that installed it with npm, named with `--workspace`. Gate 5 and `gaia dev`'s convergence report no longer count a global npm copy as an install surface.

- **The desktop app's compactions follow Gaia's summary instructions again.** Since Claude Code 2.1.347 the desktop app drops the instructions the compaction mod hands the summarizer, so its summaries came out in the default format, without `## Backed changes not yet stored` and `## Unconcluded`. Every session start, a compaction's included, now also carries the same instructions under `## For the summarizer`, so the summarizer finds them in the conversation on any host, the second compaction after a first included. To make room in a full start block, `## Due` keeps its count, its first three items and a line naming `gaia notifications list --unread`; the instructions are left out only when the block would otherwise cross the host's 10,000-character cap.

## [5.9.0] - 2026-12-16

### Added

- **`gaia brief retire <name> --descope-open --reason <why>` retires an overtaken brief in one command.** In the same transaction it resumes a paused plan, skips every open task and descopes every open AC that does not compute done once those skips count, records each as a brief decision carrying the reason, then retires. Still curator-only and still needs `--reason`; the orchestrator's lane admits the flag.
- **`gaia plan change withdraw <brief> <id> --reason <why>` drops an open change.** A requested, proposed or approved change stays in `plan change list` as `withdrawn` with its reason, a brief decision records it, and the plan takes the next request; an applied change is refused. The orchestrator's lane admits it with a `--reason`.
- **`gaia plan change propose --affects ORDER/GATE[,GATE]:WHY` scopes a change to gates.** `apply` then stales only the named gates of that task, and every gate of a task named alone, as before; it prints the gates it staled.
- **Schema v76 (backward).** `plan_changes.withdrawn_at` and `withdrawn_reason` record a withdrawal, and the `plan_change_gates` table holds the gates a proposal names. A withdrawn change keeps the status it was withdrawn from and reads as `withdrawn`; widening the status CHECK would need a breaking table rebuild. Older code sees a withdrawn change as still open.
- **`gaia contract proposals accept` lands every kind of proposal, one by id or a whole contract with `--contract-id`.** Before, a memory `append`, `reclassify` or `link` was handed back to be run by hand, a recurring-gap thread proposal could only be dismissed, a create lost its `measured_at` and `method`, and each proposal took its own command. Now `accept <id>` applies a non-create operation to the row it names and opens a thread proposal as a pending thread row of its project, a create carries every field `gaia memory add` takes, and `accept --contract-id <contract>` lands each pending proposal of that contract in turn; `dismiss --contract-id <contract> --reason <why>` drops them all. A write that is refused leaves its proposal pending, names the reason and exits 1, and the others still land. Both verbs stay refused for a subagent, so nothing reaches curated memory without the orchestrator; its CLI lane admits the new flag.
- **A memory row a specialist leaves in an open gap reaches the orchestrator as a correction or a confirmation to decide.** Before, a turn whose open gap said a stored row was wrong finalized clean and the row stayed wrong: in one measured session two specialists wrote the contradiction as an open gap and proposed nothing. Now `gaia contract finalize` refuses (`memory_row_unanswered`) a row whose `open_gaps` name a live memory row, by slug or `memory:<ws>/<slug>` and whatever the wording, while `memory_delta` has no entry for that row. The refusal prints two `gaia contract add ... memory_delta.proposals` commands: a correction (an `append` marked `"correction": true`) and a confirmation (the new `confirm` operation) that the row was checked and holds. Either needs a body in the turn's own words; a `<...>` placeholder body is refused. The return's notice lists them as `correction to <slug>` and `<slug> holds, checked`; `gaia contract proposals accept <id>` appends a correction as `Correction: ...` in the workspace the entry names and records a confirmation as decided, writing nothing. `report_prose` never triggers the check, and the stale-context warning skips a sentence about a row the turn answers.
- **`gaia evidence add --gate <id>` takes the AC from the gate.** `--ac` may be omitted when the gate's task covers exactly one AC; it is refused, naming them, when it covers several or none.
- **`gaia brief retire <name> --reason <why>` archives a brief whose work was overtaken or abandoned.** A draft, open or in-progress brief whose tasks are all done or skipped and whose ACs are all done or descoped ends `archived` with its plan `closed`, in one transaction, and the reason is recorded as a brief decision (`Retired without completion: ...`). A pending AC that computes done is synced to done, as `close` does. It needs no completion handoff, since nothing was completed; `gaia brief close` still requires one and still verifies. It refuses, writing nothing, while a task or an AC is live or the plan is paused, and names each blocker. The orchestrator's CLI lane admits it with a `--reason`, `gaia brief verify` no longer flags the closed plan of an archived brief as missing its handoff, and the refusals of `set-status archived` and `set-status closed` name the new verb.
- **`gaia ac set-status` takes an optional `--reason`.** When the status changes, the reason is recorded as a brief decision (`AC-3 pending -> descoped: ...`), so a descope keeps its why.
- **`gaia approvals question` with no ids asks every pending signature of the Claude Code session at once.** It asks the pending signatures this session's specialists requested, oldest first, 4 per call, leaves out a request still missing its phrases, and says on stderr how many stay pending for the next call. In OpenCode it refuses and asks for the ids. Of 5689 approved signatures, 5443 were asked in a question of their own; 470 of them were pending beside another signature that was asked separately.

### Changed

- **Gaia never changes a command it judges or anything you sign, and every `gaia` write names who runs it.** A Bash, PowerShell or Monitor call runs exactly as written or not at all: a commit with AI attribution footers, a `nohup` or trailing `&` form, and a command that can print secrets are denied, and the denial names the exact command to run instead; a `SendMessage` resume runs as written; Claude Code shells no longer receive an injected identity. Every `gaia` CLI write takes `--caller`: the turn id a specialist's kernel names, or `main` from the main session. The hook denies a write it reads with a missing or wrong caller, and under a host session the CLI refuses an unnamed write; a specialist's command that runs code Gaia cannot read asks for a signature. A signature runs once, only for the turn that requested it, and its question opens on a first screen Gaia computes: who asks with the short id, the requester's title labelled as theirs, each step's verb, effect, undoability and target, and the step or a summary of a long one, with the exact bytes in the Approve preview and in Details. A call auto mode refuses releases its signed step at once (`PermissionDenied`), and every shell of a session shares one `TMPDIR` under the Gaia data dir. The skills, hook READMEs and `gaia dev --help` describe this behaviour; the hook does not find a gaia call hidden from its reader, and `security-tiers` names those forms.
- **A signed script runs once (schema v78, breaking).** Before, signing a run of a script file also recorded a `SCOPE_SCRIPT` grant with no turn, session, folder or expiry, and any later run of the unchanged file went free with any arguments: of 72 such grants, 4 freed 6 runs, one in another session three days later. Now the signed set item is the whole signature: the exact command, in its folder, once, for the turn that requested it; a second run, other arguments or another turn ask again, and the approval question no longer says later runs go free. Migration v77 -> v78 revokes every live `SCOPE_SCRIPT` grant with the reason in `failure_reason`. It rewrites rows, so it waits for `gaia migrate apply --consent-chain v77..v78` outside `gaia install`/`update`, and Gaia copies older than v78 stop writing until they update.
- **A declaration never frees a command (schema v77).** `gaia memory declare` records a form and, in `command_declarations.files`, the seals of the script it runs and the local files it names; the validator reads neither, so a declared form is judged exactly as an undeclared one. Migration v76 -> v77 adds the column and is backward compatible.
- **A signed command that failed with no effect, or never started, runs again without a new signature.** Before, a signed set froze at its first failed command, and an expired set with steps that never ran was spent. Now the turn that requested the set can rerun the same sealed bytes, in the same folder, until an hour after Approve (or the signature's own deadline, if later), however long the request waited for Approve, and the rest of the set then runs in order; a resumed turn counts as the same turn. For a failed command this applies only when its class proves the failure landed nothing: a `git push` of one ref, or one `gh` call, by `gh` or a tool declared to replace it (`pr merge|close|reopen|ready|comment`, `issue close|reopen|comment`, `workflow run`, `run rerun|cancel`) without `--delete-branch`. A failed script, test or build runner, pipeline, apply, cloud command or push of several refs still needs a new signature. The single-command retry after a failure follows the same class rule. A command that succeeded needs a new signature to run again, since the same text can carry different content. In the approval history, 139 of 525 identical re-requests by the same specialist would have run free: 125 whose previous signature never ran and 14 failures with no effect. 131 failed runs stay signed because their exit cannot prove what landed.
- **Signatures follow five principles by effect and target instead of shape lists.** From the audit of all 5689 signed commands (decision `decision_gaia_cinco_principios_de_firma_y_agrupar_20261209`):
  - A push is judged by the refs it updates. A refspec (`a:b`, `HEAD:b`), a bare `git push` with a working upstream, `--no-verify` and `gh pr update-branch` run free. A default, declared protected, tag, forced or deleted ref still signs.
  - A git command that writes no remote is local: `apply`, `am`, `rm`, `tag` create, `update-index`, `sparse-checkout`, and `worktree add` into scratch or a managed root run free. `tag -d/-f`, `apply --unsafe-paths`, `remote add|set-url|rename|remove` and forced destroys still sign.
  - Your own code is judged by what it reaches: a literal `import('./x')` is a closure edge, not hidden code.
  - Every scratch entry is the user's local work, whichever agent named it.
  - A runner reading its program through `<` from a literal file (`bash -s < script.sh`) signs as `cat script.sh | bash` does, instead of being refused. A stream or a computed feeder stays refused.
- **A Claude Code signature carries up to 10 commands, so one task asks for one signature.** Claude Code lists a signature's commands one per line in a single question, so the 4-command cap OpenCode needs (one question per command, 4 questions per call) no longer applies there; `gaia approvals request-set` takes the cap of the shell's host, and OpenCode keeps 4. Every command is still shown exactly, the grant still binds each command's bytes and folder in order, nothing runs before Approve, and Reject still rejects the whole signature. The `subagent-request-approval` skill now asks a specialist to request its task's whole known route up front, and `orchestrator-present-approval` to ask every pending signature together. In the approval history, 1544 of the 3350 signatures that came within 30 minutes of another in the same session were the same specialist asking its next step, and 81 more were a set split at 4 commands.
- **The notice on a specialist's return names each pending proposal with its id, its kind and the verb that lands it.** Before, the dispatch result said `N project facts proposed` or `N project-context updates proposed` with a contract id, counted from the contract's text, and never mentioned a thread proposal. Now it lists what the store holds pending for that contract, one line each (`#<id> <kind> <what it would write>` with `gaia contract proposals accept <id>`), then the per-contract accept and the dismiss forms; past 12 proposals it names `gaia contract proposals list --contract-id <contract>`. A proposal refused at the close, or already applied, is no longer announced. A background close carries the same notice once.
- **A fact, preference, decision or lesson written for a workspace, group or project is born `anchor`.** Before, every row that was not the user's was born `log` unless `--class` said otherwise, and the project card and the kernel read anchors only, so a fact written with `gaia memory add --project <name>` was missing from `gaia context project <name>` (347 of 838 live facts were `log`). Now `gaia memory add` with no `--class` gives those four kinds class `anchor` at those three owners, and a proposal landed with `gaia contract proposals accept` gets the same default; a pending, a defect and a lesson owned by gaia are still born `log`, and so is anything written with `--class=log`. Every `add` prints the class the row holds, and warns `log_indexed_nowhere` when it is `log`, a row corrected in place with `--replace` included. Existing rows keep their class: `gaia memory reclassify <slug> --class=anchor` indexes one. More anchor preferences now reach the kernels of their scope.
- **An empty `gaia memory search` outside every project says where it looked.** When a search matches nothing and its workspace holds no registered project, it now prints the workspace it read and the other workspaces holding rows, with their counts, so the next search can name one with `--workspace`; `--json` carries the same under a `searched` key. A search with a match, and an empty one in a project's workspace, print what they printed before, and no search returns different rows. A specialist dispatched with no project is also told so: its kernel carries one line under `# Project context` naming the workspace its scope is and `gaia context project <name>`. Before, a specialist sent with no project searched the launch folder's workspace, found nothing and reported that no prior knowledge existed.
- **The Resume point names the session's projects and accounts for every memory row it wrote.** After a compaction, a resume or a fork, `projects:` lists the projects whose card the orchestrator opened and the ones it dispatched to, each with the `gaia context project` command that opens the card. `written:` no longer drops a row by age or by an earlier compaction: the newest five are named and a `(+N) listed by` line carries `gaia session snapshot --session-id <id> --list written`, which prints them all. `gaia session snapshot --list <list>` prints any one list of the ledger whole.

### Fixed

- **On OpenCode a specialist's turn is its child session, so a signature it requested survives its resumes and no other specialist can spend it.** Before, the turn a signature was sealed for was the call id of the `task` that started the specialist, and a resume runs under a new call id, so the resumed specialist could no longer run what it was signed for. The plugin now sends the child session as the turn, the bridge seals and spends a grant only for the session the host reports for the call (the value the plugin sends counts only as "this is a specialist"), and `GAIA_DISPATCH_TURN`, and the `--caller` a resumed or compacted specialist's kernel names, are that session. A `--caller` naming the old call id is refused, naming the session. The specialist's agent name now resolves from the contract row its dispatch wrote, which is keyed by that session. The main session still exports no turn and names `main`.
- **A note beside a project's identity entry no longer makes every `gaia scan` nest the workspace row deeper.** A project whose `project_identity` held a text key next to its entry (`workflow_drift_note` on gaia's) made the whole workspace read as a flat identity, so each scan parked the workspace's row under `_workspace` one level further, and copied the note into it. Now a text value beside the entries leaves the payload a map, the note stays in its project's row, and a second scan rewrites nothing. A row an earlier scan already nested keeps its one `_workspace` level: the entries inside it were duplicates, and nothing reads them.
- **The project card no longer lists the worktrees agents work in.** `gaia scan` recorded every linked worktree of a repository as a `worktree` facet, so gaia's card carried 18 checkouts under `~/.gaia/scratch`. A worktree under Gaia's data folder, or reached through a folder the repository walk skips (`.project-worktrees`, `.claude`, `.worktrees`, ...), is now left out; `gaia worktree list` and the retention sweep account for those. A worktree someone placed beside the repository is still recorded.
- **`gaia context accept` closes the proposals it applied.** The verb wrote the section and its history and left the proposal pending, so `gaia contract proposals list` and the count in `gaia map` kept showing updates that were already in project context (26 of 40 pending context proposals). Now each entry written whole marks its proposal accepted and the verb prints `closed proposal #<id>` (`closed` under `--json`); an entry refused or failed in any part stays pending, and `--dry-run` closes nothing. For the ones applied before this, `gaia contract proposals reconcile` names every pending context proposal whose contract already wrote its section, with the project and the time of that write, and `--apply` marks them accepted; without `--apply` it changes nothing, and it never writes project context.
- **A project's facets come only from the files git tracks in its repository.** `gaia scan` stamped `infrastructure.aws`, `gcp` and `azure` from the cloud CLI configuration and environment variables of the machine, `orchestration.kubernetes` from the machine's kubeconfig, and read git-ignored folders and test fixtures as the project's own stack (95 of 101 projects carried an `aws` facet, all 101 `kubernetes`). The stack, infrastructure and orchestration scanners now read one list per run, `tools/scan/walk.py::project_files`: files in the git index that are still on disk, outside `fixtures`, `__fixtures__` and `testdata` folders; a folder that is no git repository is still walked whole. A file not yet added to git is not evidence until it is added. The machine detections are removed, a rescan prunes the facets they left, and `gaia context project` prints a facet with no value as `detected` instead of `(none)`.
- **A version bump read seconds after its push still reuses its parent's CI verdict.** `.github/scripts/ci_verdict.py` read the commit's file list once, and when the GitHub commits API had not listed the files yet it decided the bump was not version-only, so the suite ran again with no trace of why (the likely cause of the 2026-10-06 non-reuse in runs 37474977973, 37497589331 and 37500373492). It now reads the commit up to 3 times, 2 then 4 seconds apart, while the list is empty or covers fewer changed lines than the commit's `stats.total`; a list that never settles still runs the suite and prints `commit API returned <what> for <sha> after 3 tries`. A partial list is no longer taken for the whole diff.
- **A brief with no plan retires with `--descope-open`.** `gaia brief retire <name> --descope-open` crashed with a `TypeError` on a brief that was never planned, because it skipped the open tasks of a plan that does not exist. It now descopes the open ACs, records each and the reason as brief decisions, archives the brief and says there was no plan to close. `gaia brief close` on a planless brief no longer claims it closed "its plan".
- **Code a command does not show is refused however it is launched.** `source <(...)`, `. <(curl ...)`, `bash <(curl ...)`, `echo ls | sh`, `bash -s < f.sh`, `python3 -c "$(curl ...)"` and `toybox sh -c x` ran free or merely asked, because the validator matched a list of spellings (`INDIRECT_EXEC_PATTERNS`). It now reads, for every argv the line starts (behind known wrappers, executors and any program no rule models, such as a multi-call binary), where the program a shell, interpreter, `source`, `.` or `eval` runs comes from: a pipe or `<` redirect, a process substitution, a computed code word or a `/dev/stdin`-style path is code the line does not show, refused for a specialist as a shell wrapper is (`floor.indirect-execution`), and fed from the network it is refused for every role (`floor.composition-network-to-exec`). Literal inline code (`python3 -c 'print(1)'`), a heredoc program and a script file the line names are still judged by their content, and a shell string run inside a container or pod (`kubectl exec ... sh -c`) keeps the nested executor's verdict.
- **A chain is never weaker than its strongest part.** A command refused on its own (a shell wrapper, `git stash drop`) became a signature request when another component of the same chain was T3, because the chain checked only for mutation. Every component's refusal is now read first, so `npm install x && git stash drop` is refused with the rule `git stash drop` gets alone.
- **The Bash gate's cost is bounded and a check that cannot finish denies.** A command longer than 64 KiB is refused unjudged (`floor.unjudgeable`), since admission time grew faster than length (a 2M-character command took 98 minutes to be admitted). The PreToolUse hook denies a verdict that does not land within 50 seconds (`GAIA_HOOK_JUDGE_TIMEOUT`) and records it as a gate failure, and every PreToolUse handler in `hooks.json` now carries a 60-second host `timeout`.
- **A frozen install runs free only inside the caller's own worktree or scratch entry.** `npm ci`, `bun install --frozen-lockfile` and the other lockfile installs ran free in any folder whose lifecycle scripts were clean, so a specialist's install in the session folder rewrote `~/ws/node_modules` unsigned. Elsewhere, or with no folder the hook can prove, it now signs (`sign.lands`).
- **A skipped task no longer covers its ACs.** `derive_brief_state` counted every linked task, so an AC with a done task and a skipped one never computed done and `gaia brief close` refused with `ac_status_contradicts_computed`. `brief show` names the skipped tasks of an AC left with no live coverage.
- **`gaia evidence add` refuses an AC the brief does not have,** and with `--gate` an AC the gate's task does not cover, naming the valid ones; evidence filed under a phantom AC was never read by any close. `gaia worktree release --ac` meets the same check.
- **`gaia plan change apply` no longer stales gates the change did not touch** when the proposal names them (see `--affects ORDER/GATE` above), and its summary lists the staled gates.
- **Finalize compares `verification.command` as shell words,** so a command quoted or spaced differently from its run is recognized; a refusal now lists the commands the turn ran.
- **`gaia task gate list` prints each gate's `evidence_shape`** in its text output, not only `evidence_type`.
- **`gaia brief new` from a specialist lane exits with `Error: forbidden: ...`** instead of a `ContentWriteForbidden` traceback.
- **`gaia worktree release <id>` resolves a bare id to the registered worktree of that name, or refuses.** It read the id as a path in the current folder, found nothing there and reported a live worktree "recycled, already absent".
- **`gaia scan` rooted at a subfolder judges only the repositories under it.** Projects elsewhere in the workspace count as surviving, so a dry-run on `aaxis/rnd` no longer marks its siblings missing.
- **`gaia doctor` reports what it verified.** "Hooks active & fresh" re-digests the tree the session pinned at start instead of the npm `.claude/hooks` copy, and the build identity covers hooks with their mods, skills and the `gaia` package. Warnings alone exit 0 (`--json` status `degraded`; the release sandbox gate reads that status). A check that verified nothing reports info instead of pass, two `--fix` hints that did nothing now name `gaia install --skip-workspace`, and `--channels` shows the source commit `gaia dev` recorded for a dev plugin instead of `commit ?`.
- **A plugin session re-seeds routing and permissions when the build changes**, not only when the version string does, so a dev build that keeps its version refreshes them.
- **`gaia memory append --description` restates a thread's title** in the same write, and an append to a graduated or closed thread warns that open-thread readers will not see it.
- **A database another session holds is waited out, then reported in one line.** Project upserts retry with bounded backoff, and a lock that outlasts it exits 1 with a clean message instead of a sqlite traceback.
- **`gaia context project <workspace>/<project>`** accepts the qualified name its own not-found message suggests.
- **The gaia-release and gaia-verify skills say what the code does:** one signature on `gaia release publish` covers the push and the GitHub release, and plain `gaia doctor` exits 0 on warnings.
- **A specialist resumed with `SendMessage` reads its new contract on its first tool call.** Claude Code gives a resumed run no SubagentStart context, so the `# Your Contract (resumed)` block never reached it and the agent had to look its contract up with `gaia contract list`. Now the orchestrator's message runs as written, and the resumed agent's first tool call carries the block as context, opening the continuation when its last contract closed and naming the live contract and the one it continues. A write or `finalize` addressed to the closed id still lands on the live contract and says so on stderr.
- **An Approve that activates no grant is said in the conversation.** When the user chose Approve in the signature question but Gaia could not activate the grant (the request was no longer pending, activation refused it, or the store failed the decision), the hook only logged it, so the signature looked given while the command stayed blocked. The orchestrator now gets the approval id and the reason in that same answer, with the two ways to sign again: present it once more with `gaia approvals question`, or approve it from a terminal with `gaia approvals approve`. An Approve that activates stays silent, as before.
- **A comparison inside `(( ))` or `$(( ))` is no longer refused as a file write.** `(( x > 0 ))` and `echo $(( x > 0 ))` were read as output redirects into a file named `0` and refused by the shell-write guard, and `echo $(( 1 << 2 ))` was read as a heredoc. The `<` and `>` inside an arithmetic span are now operators to the shell-write guard, the redirect check, the composition rules and the heredoc scan; a real redirect beside or after the arithmetic (`(( x > 0 )) > out.txt`) is still refused, and arithmetic on a subscript holding a command substitution keeps `eval`'s verdict.
- **An ordinary question whose header names approval is no longer refused as a signature copy.** A header such as `Aprobadores` or `Approvers` used to be read as a signature because it started with `aprob`/`approv`. Now only what imitates a signature is refused: a counted header (`Signature 1/2`, `Firma 1/2`, `Aprobación 1/1`, in any case), the Approve/Reject/Details options (in English or Spanish, in any case), the `requests N commands` opening or the `[ GAIA-SECURITY ]` marker.
- **Calling the previous Gaia's CLI by its path after an upgrade is refused and names the current one.** A command that starts the `gaia` CLI, or one of its `bin/cli` scripts, from another installed Gaia (the previous version's plugin-cache folder after a mid-session upgrade, say) used to ask for a signature as if it destroyed something. It is now refused with no approval id, naming the current CLI path (`floor.other-gaia-copy`), and `gaia approvals request-set` refuses it too, so nothing is requested for it. A path named `gaia` that is no installed Gaia still asks, as before, and so does another copy's `install` or `update`, the step `gaia doctor --target` names for the new copy to wire itself.
- **`gaia approvals request-set` accepts a token read into the environment however the assignment is spelled.** `VAR="$(gcloud auth print-access-token)" cmd` and `env VAR="$(...)" cmd` were refused as a chain while `VAR=$(...) cmd` was accepted, although all three run the same command with the same variable. All three are now accepted under the same rule: the substitution must be one read-only command and the command itself is what gets signed. `env VAR=$(...) cmd` without quotes is still refused, because there the shell splits the token into words and its output could change which program runs.
- **`gaia doctor --target` names the step for a `gaia` on PATH that runs an older plugin folder.** The plan used to skip a launcher in Claude Code's plugin cache and print "nothing to change" while its own report failed that launcher as stale. It now names the new plugin copy's `gaia` with `install --path --workspace <workspace>`, spelled to run on the machine (`python "<copy>\bin\gaia" ...` on Windows, where `bin\gaia` has no extension), and a report that holds an error no step closes no longer reads "nothing to change".
- **A workflow dispatch asks for a signature whatever the flag order.** `gh --repo owner/repo workflow run deploy.yml` ran free, because the repository named before the subcommand was read as the subcommand, so a deploy could start unsigned. It now signs like `gh workflow run deploy.yml --repo owner/repo`, for `gh` and for any tool declared to replace it (`ghx`); `workflow list` and `workflow view` stay free in either order.
- **Trashing or marking mail as spam asks for a signature.** A Gmail `modify` that adds `TRASH` or `SPAM` ran free, and `gaia approvals request-set` refused to even request it; it now signs, as archiving already did. A `batchModify` or `batchDelete` used to run free whatever it did, because no rule read the verb in a batch method's name; it is now judged as the single-message form. Adding or removing ordinary labels stays free.
- **`${var@P}` gets the same verdict as `eval`.** Prompt expansion runs the command substitutions stored in the variable, so `echo "${var@P}"` ran hidden code free; a specialist's command is now refused as a shell wrapper is. Inside single quotes, or `${var@Q}`, nothing runs and it stays free.
- **Arithmetic on a variable that holds a subscript with a command substitution gets `eval`'s verdict.** In `x='a[$(id)]'; echo $((x))` the shell expands the subscript while it evaluates the arithmetic and runs `id`, yet the line ran free. Such a line, in `$(( ))`, `(( ))`, `let`, `[[ -eq ]]` or an indexed subscript, is now refused for a specialist as a shell wrapper is; arithmetic on numbers or on variables that hold them stays free.
- **A non-interactive `ssh` command can be requested for a signature.** `gaia approvals request-set` refused every `ssh` step as interactive, so a remote command such as `ssh -o BatchMode=yes host 'taskkill /F /PID 4242'` could never be signed and had to be run by hand. A step with a remote command and no terminal request is now accepted; `ssh host` with no command, `-t` and `-o RequestTTY=yes|force` are still refused.
- **A read-only `gh api graphql` in a script no longer asks for a signature because its query path uses a variable.** A line such as `gh api graphql -F query=@"$here/board.graphql"` was signed as a mutation, because the classifier could not read a path holding `$here`. When the script assigns that variable once, to a literal, the path is resolved and the document read, so a query runs free and a mutation still signs; a path built any other way (`$(dirname "$0")`, a reassigned or read variable, a script that sources another) still signs.
- **`npm test` with no `package.json` where it runs asks for a signature.** npm then runs the test script of the nearest folder above that has one, a body the classifier never read, so it now signs as any package script that cannot be read does. A `package.json` that lacks the script still runs free, as before.
- **The work a specialist does after a signature it requested lands on a contract row.** A specialist resumed after the user signs now starts with `# Your Contract (resumed)`, naming a new contract opened at the resumption's start that continues the closed one; the signed command, its checks and its close go there, and the contract that requested the approval keeps it unchanged. A turn that ends by calling its hand-back tool is no longer read as a host cut, so the stop gate rejects a resumed turn that recorded nothing instead of salvaging the old row, and a row the agent finalized itself is never re-marked as a salvaged truncation.
- **Promoting to stable reuses a green CI run again.** The promotion merges the release branch into `main` locally and publishes from that merge, which GitHub has never seen, so the CI lookup failed on it and `gaia release publish` fell back to the local `npm test`. A commit GitHub does not know now has its tree read from the checkout and reuses a green CI run with that same tree; a different tree still runs the suite.
- **A probe test a specialist wrote in its own scratch entry runs against the repository without a signature.** `pytest --rootdir <repo> -c <repo>/pyproject.toml ~/.gaia/scratch/<contract_id>/test_probe.py` used to sign as foreign code because the test file lies outside the repository, so each falsification probe a verifier ran cost the user a signature that executed nothing new. It now runs free when the probe is a `.py` file in a scratch entry the caller's contract owns, the configuration is pinned inside the repository with `-c`, no `__init__.py` sits beside it, and no conftest outside that entry would load; the probe and the conftests of its entry are judged as `python3 <file>`, so a probe that changes state, one in another agent's entry and one run without `-c` still sign.
- **A finished turn's tmp folder is reclaimed while its session still runs.** The session-start sweep kept every `~/.gaia/tmp` folder whose session was still registered, whatever its age, so one orchestrator session open for days shielded all its subagents' temporaries (38 GB seen). A tmp folder now goes once its owning turn closed `COMPLETE` and nothing inside it changed for the grace window (24h), even while the session runs; a turn still running or paused, a folder a process holds open, and a finished turn's scratch entry in a live session are kept as before.
- **`gaia contract proposals accept` lands a proposal owned by Gaia with no scope flag.** A memory proposal whose `initiative` is `gaia_system` (a defect or a lesson) failed with `missing_scope` however `--project` and `--workspace` were passed, so the orchestrator retyped each one with `gaia memory add`. It now writes the row host-scoped, as `gaia memory add --initiative gaia_system --workspace <ws>` does; a project proposal still needs its project.
- **The migration guard names a DROP of a table the chain filled.** The row census is taken before the chain runs, so a table that one migration created and filled and a later one dropped counted zero rows and its DROP was never listed, as with `memory_deliberate_capture_v50` in v49 to v51. The guard now follows rows copied into a table the chain creates (`INSERT ... SELECT`, `CREATE TABLE ... AS SELECT`, through `RENAME TO`) and lists the `DROP TABLE` or `ALTER TABLE ... DROP` with "up to N rows" in `gaia migrate plan`, `plan --json` (`moved`) and the consent block. A table created and never filled, or filled from literal values or an empty table, still drops silently, so a fresh install is not gated.
- **A `gaia.db` older than the installed code names the migration instead of failing every signature and every close.** When the grant lookup could not read a column the store lacks yet, every T3 was refused with `COMMAND_SET persistence failed closed: no such column: ...`, including `gaia install`, `gaia update` and `gaia migrate apply`, the commands that would migrate it. A T3 on such a store is now refused naming the store's schema, the one this Gaia expects and `gaia migrate apply --consent-chain vA..vB` (`floor.store-behind`, no request recorded), while `gaia install`, `gaia update` and `gaia migrate apply` skip the unreadable lookup and get their ordinary signature request; no command runs unsigned. Approving a request on a store whose grant table is too old to hold the grant says so and that the migration runs from a terminal outside the agent session, instead of printing the missing column. `gaia contract finalize` checks the store's schema before reading or writing anything and names the same command instead of raw SQL, and `gaia doctor` grades a store behind the code as an error.

- **`gaia update` and `gaia uninstall` claim the hook commands an old installer baked at `node_modules/@jaguilar87/gaia/hooks`.** A command whose script path ends in `@jaguilar87/gaia/hooks/<name>.py`, with a name Gaia ships, was kept as a user's hook beside the `.claude/hooks` set, so each Gaia hook ran twice and, when `.claude/hooks` was a stale copy, as two different builds. Both now treat it as Gaia's (the same ownership test as `.claude` and `${CLAUDE_PLUGIN_ROOT}`), so update leaves one set and uninstall removes them. A script under that folder with a name Gaia does not ship, and a hook of another package, are still left alone.
- **`gaia dev --channel plugin` registers the dev plugin with the Claude Code it runs under.** It used to call the `claude` on PATH, so a machine whose PATH held an older CLI than the running host (2.1.87 beside a 2.1.330 desktop app) stopped at `register gaia-dev`, because the old CLI rejects the marketplace Gaia writes today. Inside a Claude Code session it now runs the host's own binary when that file is executable, and falls back to the `claude` on PATH otherwise; outside a session nothing changes.
- **`gaia update` no longer leaves a `.claude` copy with no version stamp as it found it.** On Windows without the symlink privilege, a copy of `agents`, `skills`, `hooks`, `config` or `tools` made before 5.2.0 has no entry in `.claude/.gaia-symlink-fallback.json`, and was counted valid forever while the workspace ran the old hooks and skills. Its content now decides: a copy equal to the package is stamped (and linked when links work); one sharing more than half of its files with the package is moved aside as `<name>.unstamped-<UTC time>` and refreshed, so nothing the user put in it is lost; a folder with less than that is left as it is and `update` and `install` print it with the step that hands it to Gaia (move it aside, run `gaia update`). `gaia update --dry-run` lists these changes, and `gaia doctor` warns about an unstamped `.claude/hooks` that differs from the installed package instead of reporting "version unknown" as info.

## [5.8.0] - 2026-12-01

### Added

- **A script is signed once, a long set item no longer strands the rest, and a push over the comment limit can be signed.** Approving a run of a script file records a script grant (`SCOPE_SCRIPT` in `gaia approvals list`, revocable): later runs of that file run free while it and the local files it names keep their bytes, and an edit, another file, inline code or a computed argument asks again. A signed set's window does not close while one of its items runs and grows by that item's run time. A `git push` over the comment limit now asks for the user's signature instead of a refusal no signature could lift; a push under the limit is unchanged.
- **When a migration fails, `gaia migrate diagnose` says why and `gaia migrate backup` keeps a copy.** `diagnose` opens the database read-only, replays the pending chain on a verified scratch copy inside a transaction that is always rolled back, and prints each step's result, the failing step (`vN-1->vN` and its file), the SQLite error and the commands left. It needs no signature, exits non-zero when the chain cannot apply, and `--json` prints the same as one object; where no automatic route exists it says so and names the backup to keep. `backup` writes one verified copy of the database that rotation never prunes; `plan` lists it, `restore --from` takes it, and it asks for a signature like `apply`. A failed `apply` now names the failing step and `diagnose`, and every failure of `gaia install`, `gaia update` and `gaia migrate` names a next command an agent can run.
- **`gaia doctor --channels` describes the install on this machine, channel by channel.** For the Claude Code plugin (each `gaia@<marketplace>`), npm in the workspace and globally, OpenCode's plugin entries and the `gaia` on PATH, it prints what is declared, registered, installed and running, each with its version and origin. Every disagreement is an error that names both sides: a declared marketplace source that differs from the registered one in form or ref, an install that is not the version its marketplace is pinned to, a copy npm did not record, an OpenCode entry in a plugin-cache folder that is gone or marked orphaned, two enabled Gaia plugins, or two Gaia versions running on one machine. The store is one more row: the schema `gaia.db` is at and, for each copy, whether it writes that schema, would migrate it, or is refused (an error, since every channel shares one database). Where it can be decided locally, it checks provenance: the installed plugin's commit against the commit of its tag in the marketplace clone, and npm's two records of the package integrity. Its exit code is the install verdict alone (0 aligned, 1 residue, 2 split), so warnings elsewhere in doctor no longer hide or fake it; a plain `gaia doctor` shows the same verdict as the `Channel versions` check and under `install` in `--json`.
- **`gaia doctor --target <version>` lists what would have to change on this machine to run that version.** Per channel present, it names each gap and the host command or settings edit that closes it, in order. A marketplace is re-added with its source spelled exactly as declared (`owner/repo#vX` or `<git URL>#vX`, at the declaring scope) and each install is updated at its scope from its project folder; `gaia migrate plan` is named as the read that shows what the data goes through. It describes and never runs anything.
- **`gaia migrate restore --from <backup>` puts a database backup back, and `gaia migrate plan --json` shows the pending change as data.** Restore checks the backup with `integrity_check` before anything changes, keeps the database it replaces as a verified `pre-restore` backup beside the `pre-migrate` ones, and copies the pages with SQLite's backup API under the database's lock, so a process holding the database open sees the old one or the restored one, never a swapped file. It accepts the `.db.gz` backups Gaia writes and a plain `.db`, and asks for a signature. This is the route the 5.7 notes give for going back past a breaking migration. `plan` now lists the backups on hand, newest first. `plan --json` prints the direction (`fresh`, `current`, `behind`, `ahead-compatible`, `ahead-refused`, `missing-migrations`), the chain, what each migration reaches, the consent command and the backups; `bin/cli/migrate.py::plan_report` returns the same dict to other commands. Each kind of backup keeps its newest 3.

### Changed

- **Gaia talks to people as a colleague talks to a colleague, by default.** On every surface a person reads, the answer opens with its conclusion in one or two sentences, then short bullets with one idea each, with no paragraph past two sentences, no closing recap and no menu of options. Several questions get one short statement each; a mechanism or a design is shown with a plain-text flow; detail comes when asked; things are named in plain words instead of by plan, task or approval numbers; a technical term the reader has not used is explained in a few words the first time, with the term in parentheses, and used alone after that. The register (`human-register`) now names the ideas it rests on: plain language, Grice's maxims, audience design, bottom line up front, progressive disclosure and the curse of knowledge. Conversation preferences still replace this shape where they differ.
- **A specialist is born with what binds its turn and one line counting the rest.** The dispatch kernel carries the scope's preferences whole under `# Scope preferences`, with their count. The scope's facts and lessons and the project's other standing notes are no longer preloaded: one `# Scope memory` line counts them and names `gaia memory search`, `show` and `list --kind`, each with the dispatch's `--workspace`. The `# Standing notes` block and the recent-events digest are gone. The project context shrinks first, to one pointer per section and then one line naming the sections. A kernel still over its 9,500-character budget then cuts in a fixed order: skills to their names, the CLI index to the contract verbs and `gaia --help`, preferences from the stalest to a `+N more` line; one that still does not fit opens with a line giving its size by block. The CLI index writes `gaia contract view`, `set`, `add`, `fill` and `finalize` with the turn's own contract id, and the workflow line carries the date it was last written.
- **Each specialist's identity states a rule once, with its reason, and the protocol says when to read memory.** The eight specialist identities name how a turn ends, how two rules that disagree are settled, and the situation that triggers each handoff. `agent-protocol` names the three moments a turn reads what its kernel only counts: before a choice the project may have settled, before a diagnosis that may have been run, and when a rule or a slug is cited without its body. It also gives the call shape of `gaia contract set`, `add` and `fill`. A memory search from a specialist passes `--workspace`, because a search reads the workspace of the directory it runs in.
- **`gaia install` and `gaia update` refuse a migration that would strand another Gaia copy.** A chain with a breaking migration raises the oldest schema that may write the database. Before any database or link write, install and update now read every Gaia copy on the machine and refuse when the chain would leave one unable to write; the refusal names each copy (label, version, folder, the schema it writes) and the `gaia doctor --target <version>` steps that upgrade it, and `--accept-stranding` migrates anyway. `gaia doctor --target` puts every copy upgrade before the step that migrates the database and marks that step, and `gaia migrate plan --json` reports `min_code_version_after`.
- **One migration rule, stated the same everywhere, and no install command that floats.** `gaia migrate --help`, the session-start `## Database schema` block, README.md, INSTALL.md, `scripts/migrations/README.md` and the `gaia-release` skill carry the same rule; several said install and update stop on a chain that reaches existing rows, while they apply it once the backup verifies. The block for a database behind the code names `gaia migrate apply --consent-chain vA..vB` for its exact chain, instead of a plain `apply` that refuses it, and `gaia migrate diagnose` if that fails. Every documented or printed install that writes `package.json` pins an exact version with `--save-exact`, and the line for an install behind the database names `gaia doctor --target <version>` instead of `@latest`. README.md, INSTALL.md and `gaia-release` now give, after the normal route, what to do when an install or update fails: diagnose, back up, take the route it prints, and report; INSTALL.md's hand copy of `gaia.db` is replaced by `gaia migrate backup` and `gaia migrate restore --from <backup>`.

### Fixed

- **A changed user preference can be written when the user is at the 25-preference cap.** `gaia memory add --supersedes=<old>` writes the new row and its `supersedes` link in one command, under the same rules as `link` (same owner and kind, no loop; an absent or deleted target is refused and nothing is written), and the cap counts the preference without the one it replaces, so 25 live stay 25. A 26th preference that supersedes nothing is still refused with the same message. The orchestrator's CLI lane admits the flag.
- **A dispatched specialist withdraws only the approval requests its own turn made.** The hook now exports the turn's harness id as `GAIA_DISPATCH_TURN` beside `GAIA_DISPATCH_AGENT`, every request a turn makes is sealed with it, and the approvals core checks it on every withdrawal. From a specialist, `gaia approvals reject <id>` and `revoke <id>` on another turn's or another session's request fail naming whose it is, and `reject --all` and `reject-all` reject only its own and say how many requests they left and whose. A request sealed without a turn stays for the user or the orchestrator, who keep the full scope; nothing here approves anything. A subagent command that sets, empties or unsets `GAIA_DISPATCH_TURN` is refused like one that touches `GAIA_DISPATCH_AGENT`.
- **On OpenCode too, a specialist withdraws only its own turn's approval requests, and the orchestrator all of them.** The bridge now returns the turn it sealed into the child's requests (its dispatch handle) with the shell-environment delivery, and the plugin exports it as `GAIA_DISPATCH_TURN` only when it equals the handle the plugin itself sent for that session and call, refusing the shell otherwise; nothing the shell or the tool input supplies is read. The orchestrator's own shell no longer carries `GAIA_DISPATCH_AGENT=gaia-orchestrator`, as on Claude Code: with that identity and no turn it could withdraw nothing, and now it keeps the full scope.
- **A background command can no longer fill the host's temp volume or outlive its turn.** A `run_in_background` Bash or PowerShell call is refused (`[BACKGROUND_OUTPUT]`) unless every stream it prints reaches a file under Gaia's scratch or tmp, `/dev/null`, or ends in `head`, `tail` without follow, or `sleep`; the denial names `<command> &> ~/.gaia/scratch/<contract_id>.log`. A turn whose own shell task is still listed in the Stop or SubagentStop `background_tasks` is held (`[BACKGROUND_TASK_LIVE]`) until it stops it with TaskStop, which every agent with Bash now has, or the task ends; a dispatched subagent in flight never holds a turn. A foreground command the host moves to the background at its timeout gets a notice naming its task. A subagent's rewritten Bash input now keeps `run_in_background`, `timeout` and `description` (the host replaces the whole input), and a vetted trailing redirect, background or foreground, is no longer stripped from the command that runs (a stripped `&` still makes it run in the foreground).
- **Hooks installed as a copy reach the database.** On Windows without the symlink privilege `.claude/hooks` is a copy, and the database's accidental-write wall refused its writes, so approvals, the specialists' contracts and the harness events were lost or denied on that layout. `hooks/launch.sh` now declares every hook it starts a writer of the database; a stray script that imports the store writer is still refused.
- **`gaia update` turns same-version copies into links, and Windows installs find Git Bash off `PATH`.** When links can be created (Developer Mode or the Create symbolic links privilege), `gaia update` replaces a `.claude` copy at the package version with a link (`--dry-run` lists it as `copy to link`); while copies remain, `gaia doctor`'s `Symlinks freshness` check warns, naming them and `gaia update`. `gaia install`, `gaia update` and `gaia doctor` share one resolver for the `sh` the hooks start with -- `CLAUDE_CODE_GIT_BASH_PATH` (environment or a settings file's `env`), `PATH`, the Git beside `git` on `PATH`, and the standard Git for Windows folders -- and each prints the `sh` it found and how. An OpenCode-only install is no longer refused for a missing `sh`.
- **A signature covers the command exactly as it runs.** A command signed with a trailing redirect runs under its own signature, a signature for the bare command no longer runs it with `< f`, `> f` or `&> f` added, a `< file` stdin is sealed by its content, and a signed step of a set that runs free still advances the set.
- **`gaia approvals request-set` judges each step as the run-time gate will.** A privileged or production step is signed; a step the gate runs free under the local-work relief is shown unsigned; a form a run-time floor refuses (a redirect the gate refuses, a shell write into a working tree) is refused at request naming the floor; `nohup` and a trailing `&` are refused naming the form the host runs; a missing `< file` is refused. A signed step run from another folder is denied with the exact `cd <sealed dir> && <command>` line the same signature covers, and `request-set` prints that line (JSON: `run_as`) for each step sealed elsewhere.
- **Specialists of the same type dispatched in one message are each born with their own contract.** The start shows a `# Your Contract (unresolved)` block naming the candidates, the contract arrives with the subagent's first tool call, and a resumed turn never takes a sibling's contract.
- **The skills teach bounded output and stop teaching `/tmp` paths.** `command-execution` gains a rule: a command whose output grows with what it walks (a recursive listing, a search over a root, a checksum of every file, a remote enumeration) keeps its detail in a file in the agent's scratch entry and prints only a bounded summary, and a command started in the background is finished or stopped before the turn closes, because the host keeps spooling its output without a cap after the turn is gone. One unbounded remote search filled a small temp volume that way and stopped every session on the machine. The examples in `gmail-policy` (the `.eml` of a reply) and `memory` (the append body and the checkpoint payload) now use the agent's scratch entry, `gaia-patterns` uses it for the install-isolation project, and `gaia-verify` and `gaia-release` say where the install sandbox lands as `bin/validate-sandbox.sh` picks it: `$TMPDIR` first, then `/tmp`, then `$HOME/.cache/gaia-sandbox`, skipping a volume mounted `noexec`.
- **`gaia doctor` no longer tells anyone to install a floating tag, and the release smoke finds a moved plugin cache.** The remedies of `Package integrity`, `Schema version` and the PATH-gaia comparison pointed at `npm install @jaguilar87/gaia@latest`, or at `latest` when the workspace version was unknown; they now point at `gaia doctor --target <version>`, which lists the steps to an exact version. `CLAUDE_CODE_PLUGIN_CACHE_DIR` moves Claude Code's plugins root, and `gaia release smoke --live` and the doctor's reads of `installed_plugins.json` and `known_marketplaces.json` now honour it the way `gaia doctor --channels` already did, through one resolver (`bin/cli/_install_state.py::claude_plugins_dir`).
- **A signed set can run the program an earlier step of it reinstalled.** A step that runs a program by path seals that file when the set is signed; when an earlier step of the same set settles, a later step's sealed file that changed and that only a signed call can write (an installed Gaia, a `.claude` hook tree) is sealed again, and a `files_resealed` event on the approval names it. So `npm install @jaguilar87/gaia@<v>` followed by `node_modules/.bin/gaia update` runs both steps under one signature. Any other changed file still refuses its step. When an approved step cannot run, the denial names the check that refused it: a file that changed since signing, another directory, a call that already reserved, a reservation another call holds, or a step out of order.
- **A malformed `update_contracts` or `memory_delta` is refused while it can still be repaired.** `gaia contract set`, `add`, `fill` and `finalize` refuse an `update_contracts` entry whose keys are not literally `contract` and `payload`, and a `memory_delta` whose shape would record nothing, each naming the repair. Before, the entry was dropped when the turn closed. A closed contract that Gaia had marked with `update_contracts_refused` is no longer rejected at its next stop.
- **Claude Code's own forks of the main thread no longer trip the contract gate.** A prompt-suggestion or compaction-summary fork ends without a contract and leaves one `agent.host_fork` event, instead of a rejection, an episode and an open rejection circuit. A dispatched turn is gated as before.
- **A signature authorises only the exact command it showed.** A single-command grant matches its exact command bytes in the directory it was sealed for, so a retry that adds, drops or changes a redirect, a flag value or the flag order asks again. A grant approved before the upgrade asks again inside its 30-minute window. A re-blocked command names a pending request only when that request was sealed for the same bytes.
- **A new request retires the one it replaces.** `gaia approvals request-set` withdraws the same requester's older pending request, and revokes its live grant, when that one still holds one of the new commands unconsumed in the same directory, so a command never has two live authorities.
- **Reading an installed Gaia, and working on a file in a workspace worktree, stop asking for a signature.** `cut`, `tr`, `nl`, `sort` and `uniq` in shapes that cannot write, a print-only `sed`, a read-only `awk` and git plumbing reads such as `git hash-object` without `-w` run free on an installed Gaia; a `sed` under `.claude` is still refused. `chmod`, `rm`, `cp` and `mv` on a file inside a worktree under `<workspace>/.project-worktrees` count as local work. A folder holding a `package.json` that names Gaia is an install only in a plugin cache entry or where the running hook lives, so an extracted source tree is an ordinary folder. A `hooks` folder is protected directly under `.claude` or under a plugin root in `.claude/plugins`, not at any depth.
- **A read command that writes a file or starts a program asks for a signature.** `sort -o`, `tree -o`, a second operand of `uniq` or `xxd` and `find -fls` sign; `fd -x`, `rg --pre` and `bat --pager` take the verdict of the command they start; `sed` signs on a script with `e`, `w`, `W`, `s///e` or `s///w`, on a script the line does not show, and on `--in-place=SUF`. A subagent's command is read as a Gaia call only where the line starts a program, so an argument that merely names `gaia` is no longer refused. Clearing the environment around a Gaia call is refused in every spelling env accepts: a bundled `env -iS '...'`, `-i` given apart or inside the split string, and abbreviated long options such as `--ignore-env` and `--split`. A long command with a prose argument, such as a pull request body, classifies in seconds instead of stalling the hook.
- **A release candidate is published only from a release branch, never `main`.** `gaia release publish` refuses a pre-release whose push target is `main`, as it refuses a stable anywhere else, and `--dry-run` shows the refusal. CI runs on pushes to `release/**`, so the RC's commit carries the CI verdict `publish.yml` requires. Promoting a stable fetches the RC commit by its tag when the release branch was squash-merged or deleted. `gaia-release` and `gaia-verify` document the flow and how a tester installs an RC.
- **A fix into a release branch is tested before it lands, and a pre-release cannot reach `main`.** CI now runs on pull requests into `release/**` as well as `main`, and a push to a release branch is no longer cancelled by the next one, so stacked merges each get their own verdict. A new `No pre-release on main` job fails a pull request into `main`, or a push to it, when `package.json`, `.claude-plugin/plugin.json` or `pyproject.toml` declares a version with a hyphen suffix; release branches skip it.
- **`memory_delta` accepts a Gaia defect or lesson** under initiative `gaia_system`; accepting it writes the row to owner `gaia`.
- **Retention reclaims what it used to leave behind.** `~/.gaia/tmp` folders are attributed to their contracts and collected with them; scratch and tmp entries with no owner on record, and entries of a paused owner whose session can no longer be read, are reclaimed after 7 untouched days (`GAIA_FS_RETENTION_STALE_DAYS`); entries a process holds open are skipped; a scratch database `<contract_id>.db` keeps its backups beside it in `<contract_id>.backups`.
- **The validator frees an agent's own local work.** `chmod` in the caller's own scratch entry or worktree and `rm` in its own worktree run free; `uv --directory <repo> run pytest` and a bare `pytest` anchored at an absolute `--rootdir` run Gaia's own tests free; `gaia approvals request`, `request-set` and `request-file-write` store their words as data.
- **`gaia --version`, `--help` and a bare `gaia` no longer warn that `_install_smoke.py` could not load.** The dispatcher imports each subcommand as `cli.<name>`, the module plugins and tests import too, and skips the `_`-prefixed helpers, which are not subcommands. The release gates now fail on that class of warning: the install smoke, the sandbox check and the Windows CI launcher step require `gaia --version` to print only its version line with an empty stderr.
- **The PATH launcher keeps running the current Gaia after a plugin upgrade.** A launcher (`~/.local/bin/gaia`, or `gaia.cmd` and `gaia.ps1` on Windows) left on a plugin version Claude Code no longer records is moved to the recorded version of the same marketplace when that version starts a session; a dev plugin, a pinned version and a file the user wrote are never rewritten. `gaia install --path` now writes the launcher in a workspace served only by the plugin, replaces a launcher an earlier `gaia install` wrote, and refuses to point it at a temporary, scratch, worktree, source-checkout or dev-plugin copy. `gaia doctor` warns when the `gaia` on PATH runs a version Claude Code no longer records, even when the doctor itself was started through it.
- **Every session start removes what a dead run left, by owner, and lists what it cannot remove.** A detached sweep (`gaia/retention/session_sweep.py`) starts at most once every 15 minutes, one at a time across sessions. It removes Gaia's per-dispatch temp folders, scratch entries and worktrees whose owner ran in a session that ended and that are quiet for the grace window (24 h). That covers a killed run's `DISPATCHED` or reaped row and an owner closed `NEEDS_VERIFICATION` or `APPROVAL_REQUEST`. A worktree with uncommitted or unpushed work, and anything whose owner cannot be read, is listed and kept, and so is everything of a session still registered. No locked worktree was ever collected for two reasons. SessionStart and `gaia cleanup --prune` handed the collector the workspace folder, which is not a git repository, so it enumerated nothing; they now walk every repository of the declared workspaces. Also, a session that ended has no registry entry left to read as dead; `liveness.session_ended` takes that absence as proof once the store shows no activity of the session for the grace window. `gaia cleanup --sweep --dry-run` prints each item the sweep would remove or refuse, with its size and reason, and the totals.
- **The session-start sweep has a switch, measures nothing, and lists before its first removal.** `GAIA_SESSION_SWEEP` is `on` (the default, removes), `list` (records what it would remove, shown by `gaia doctor` and `gaia cleanup --sweep --dry-run`) or `off`; an unknown value lists, and `gaia doctor`'s `Sweep leftovers` names the position in force. The automatic sweep no longer walks sizes: only `gaia cleanup --sweep --dry-run` measures them, and `--no-sizes` judges exactly as the automatic sweep does. `gaia doctor` measures at most 20 listed items within 3 seconds and marks the rest "size not measured". The first sweep on a machine, after an install or an upgrade, only lists, and the next session start says in one line what it would remove and that the following sweep removes it. Whether a worktree carries unpushed work is now read from `git status` and a count of commits no other branch holds, instead of a `git log -p` over every ref per worktree.
- **`gaia doctor` checks the temp space and lists the sweep's refusals.** `Temp space` reports the size, free space and medium (in memory or on disk) of the folder the host spools to and of Gaia's own tmp. It warns under 1 GiB free, over 80% full, or in memory under 4 GiB, and names the remedy for Linux, WSL, macOS, Windows or a container; Gaia never changes the machine's temp. Session start shows the same warning as one line, only when it fires. `Sweep leftovers` lists what the last sweep refused, each with size and reason.
- **Host-persisted tool output is read-only evidence.** Inspecting `~/.claude/projects/*/tool-results` with a viewing filter (`grep`, `rg`, `head`, `tail`, `cat`, `wc`, a print-only `sed -n`) stays free; copying it out or feeding it to a program (`jq`, an interpreter, `awk`, `sed`, `xargs`) is refused. A subagent's `mkdir` or `touch` in the home folder outside scratch and every git worktree asks for a signature (`stranded-creation`).
- **Three reads no longer read as writes or secret reads because of their words.** `claude <any subcommand path> --help` (or `-h`) is a read at any depth, so `claude plugin marketplace remove --help` runs free. A `cp`, `rsync` or creating `tar` whose every option is known only reads its sources: copying an installed Gaia, a `.claude` hook tree or a settings file out to scratch no longer asks or is refused, while a destination inside one, a hard link (`cp -l`, `rsync --link-dest`), a removed source (`--remove-source-files`, `--remove-files`) or an unknown option still asks. A jq or yq filter, a grep or rg pattern and an awk or sed program are text, not a file: `jq '.data.key' f`, `ghx api ... --jq '.[] | .key'`, a script whose jq names `\(.key)`, and a `gaia ... --json '<object>'` no longer hit the key-file refusal; a key or credential named as a file operand, an `-f` program file or a `--rawfile` is still refused.

## [5.7.2-rc.2] - 2026-11-08

## [5.7.2-rc.1] - 2026-11-07

## [5.7.2] - 2026-11-07

### Added

- **`gaia release check` proves every install channel the way users install it** (`install:smoke`, which replaces `marketplace:identity`). The packed tarball is laid out in a throwaway home as the marketplace plugin cache, a workspace's `node_modules` with its `.bin` launcher, the npm global prefix with its launchers (`gaia.cmd`, `gaia.ps1` and `gaia` on Windows) and a dev-plugin cache entry. For each, that copy's own hooks must let the orchestrator and a subagent run `--version`, `now`, `doctor`, `memory show` and `approvals question`, and the subagent `contract finalize`, by path and as a bare `gaia`, from a workspace outside the install; the commands must then work, `gaia doctor` must show no install-identity error, and the prompt hook must name a seeded conversation preference. `gaia release publish` runs it after the sandbox install, CI runs it on Windows, and `gaia release smoke` runs it alone.
- **A stable is promoted only from a live-tested RC.** `gaia release publish rc` publishes the next release candidate. `gaia release smoke --live --version <rc>` runs the same smoke set on the copies of that RC installed on this machine through the marketplace plugin and npm, and records the pass. `gaia release publish <stable>` refuses unless origin holds a `v<stable>-rc.N` tag whose live smoke passed here and HEAD holds that RC's code.

### Fixed

- **A bare `gaia` reaches the orchestrator's read lane when the hook's PATH has no `gaia`.** The Claude Code marketplace plugin's hooks run without Gaia on PATH; a bare `gaia` now resolves to the installed Gaia the hook runs from.
- **npm's Windows launchers count as the trusted CLI.** A `gaia.cmd` or `gaia.ps1` that runs the package's declared `bin/gaia` is judged as that `bin/gaia`.
- **Switching from `gaia dev` to a published build no longer leaves `gaia doctor` failing.** `gaia install` and `gaia update` retire the dev-install record once the workspace declares a registry version, and the plugin channel's record counts only while `gaia@gaia-dev` serves the workspace.
- **A stable release folds its own changelog section with its release candidates** instead of writing a second section of the same version.
- The security-tiers skill and `hooks/modules/README.md` say what 5.7.1 does: a change inside an installed Gaia asks for a signature naming it, and only `.claude` hook trees and settings stay refused.

## [5.7.1] - 2026-11-07

### Fixed

- **The installed `gaia` CLI runs free again from every channel.** 5.7.0 recognised an install only under `node_modules/@jaguilar87/gaia` or the dev-plugin cache, so with the Claude Code marketplace plugin every call to its `bin/gaia` by path, `gaia --version` included, asked for a signature as `gaia-by-path`, and the orchestrator, which may only call Gaia by absolute path, could run nothing. An install is now any directory whose `package.json` names `@jaguilar87/gaia` and holds no `.git`, so the marketplace cache (`~/.claude/plugins/cache/<marketplace>/gaia/<version>`), the dev-plugin cache and npm local or global installs are recognised alike. The identity check also reads Windows spellings of the path: a Git Bash drive (`/c/Users/...`), backslashes and any letter case, in the classifier, the heredoc data lane and the orchestrator's CLI guard.
- **A change inside an installed Gaia asks for a signature instead of being refused.** A Bash command that writes into an install, or names one or runs inside one without being a plain read, now asks for a signature that names the install it changes. Running or reading the install stays free. A write to a `.claude` hook tree or `.claude` settings file is still refused outright.

### Added

- **`gaia release check` lays the packed plugin out as the marketplace cache** (`marketplace:identity`) and fails unless the installed hook runs that copy's own `bin/gaia --version` free for the orchestrator and for a subagent. `gaia release publish` runs the same check after the sandbox install.

## [5.7.0] - 2026-11-07

### Upgrading from 5.6

1. **The database migrates from schema v67 to v75, so run `gaia install` or `gaia update` after upgrading.** The migration writes a verified backup of the database first. `v68_to_v69` is breaking, so 5.6 cannot write a migrated database: going back to 5.6 means restoring that backup.
2. **Memory writes need a kind.** `gaia memory add` requires `--kind`, and `--audience` is gone. `GAIA_CLI_ALIASES` is removed: declare a wrapper as a `kind=tool` row with `--binary` and `--replaces`.
3. **A contract closes with `conclusion`.** It replaces `user_facing_summary`, which finalize still accepts for this release only.
4. **A push can be refused for its comments.** A branch whose net comment and docstring lines exceed max(2, 2% of added code) is refused at `git push`; `gaia lint comments` measures it first.
5. **Two skills are renamed.** `readme-writing` is now `technical-writing` and `diagram-builder` is now `deck-builder`.
6. **More commands ask for a signature, and coding-CLI credentials are refused.** These now ask: `gcloud auth login` without `--no-activate`, `sudo`, `su` and `doas`, a shell write under `/etc`, `/usr` or `/boot`, data piped into a network sender, and a command that lands on a production target. Reading the token files of Claude Code, Codex, Gemini CLI, Qwen Code, OpenCode and Copilot CLI is refused outright.

### Added

- **The user's conversation preferences set the form of every answer (schema v75).** A preference names the surface whose output it shapes with `gaia memory add --surface conversation|sent|document`, and a stored row gains one with `gaia memory reclassify <slug> --surface=<s>`, since a user row is never rewritten. Each prompt carries one line with the titles of the conversation preferences, always in full and within 660 characters (past four rows it adds the count of the rest with their coordinates), and the clause that norm 7's shape and the host's output style give way to them, plus a reminder to load `human-register` until it has been loaded since the last compaction. The birth block lists them first and never cuts them. A preference's description is refused over 120 characters or holding two sentences. At most four preferences may carry `surface=conversation` (`memory add --surface` and `memory reclassify --surface` refuse a fifth, naming the four) and the user keeps at most 25 live preferences (`memory add` refuses the 26th, listing the oldest to merge or retire). The Stop hook counts bold spans, headers and tables in the final answer when a conversation preference forbids them and records an `answer.form_measured` event; it never blocks. Norm 7 and `human-register` state the order: the user's rows, then the host's output style, then norm 7. Migration v74 -> v75 adds `memory.surface` and its two triggers, so an install must migrate.
- **Compaction is safe at any moment: the Resume point is this session's ledger.** Before every compaction, manual or automatic, the PreCompact hook writes a ledger of the session from the database: its open contract chains (an unbound NEEDS_VERIFICATION and a cut or dead turn are left out), its approvals pending or approved and unused, the memory rows it wrote, the memory rows other sessions changed, the worktrees its agents opened and a compaction count. The births after a compaction, a resume or a fork render it as `## Resume point`, one capped list per kind, with the orchestrator's hand note only when this session wrote it. Startup and clear carry no Resume point and no global count of plans, proposals or signatures; those are read with `gaia plan list --status active`, `gaia contract proposals list` and `gaia approvals list`. `gaia session snapshot` prints the same ledger, and reflection is no longer a step before compacting.
- **Gaia's own use of its CLI and its skills is recorded.** Every `gaia` call through a shell tool, from the main session or a subagent and T0 included, appends one `cli.invoked` row to `harness_events` with the subcommand path (`memory search`, `task gate list`), the flag names, the agent (`gaia-orchestrator` for the main session), the role, the session and the outcome: `allowed` with the exit code the host reports, `denied` by Gaia's gate, `refused` at the host prompt, or `interrupted`. Every skill load (Claude Code's `Skill` tool, OpenCode's `skill` tool) appends one `skill.loaded` row with the skill, agent, role and session; `memory.skill_loaded` and the memory-write guard are unchanged. Argument values, skill arguments included, are never recorded. Both are read with `gaia query --surface harness_events --workspace all --type cli.invoked --agent gaia-orchestrator --command-like '%session=<id>%'` (or `--type skill.loaded`). Recording fails open, and the 90-day `harness_events` retention covers the new types.
- **Signals: a working session hears what other sessions changed in curated memory (schema v68).** When another session, or the user from a terminal, writes a user row or a memory row keyed by an initiative, the next prompt of every other session carries the change after the reminders line: under `~ user memory changed:` one line per user row (`added`, `updated` or `retired`, its kind, title and `ref=`), and under `~ project memory changed:` the rows grouped by the place `## Workspaces I manage` names, three per place and then a count, the last line ending `— gaia signals`. It is shown once, with no acknowledgement, and a session never hears of its own writes, including those of the subagents it dispatched. `gaia signals` lists the rows behind the line with the command that opens each, and is in the orchestrator's read lane; the orchestrator attends a signal only when it concerns the user's preferences or a project it is working on. Migration v67 -> v68 adds the `signals` table and three triggers on `memory`. Migration v72 -> v73 (backward compatible, table unchanged) reports as `retired` every way a row leaves the live set -- a tombstone, a hard delete, a demotion to class `log`, or a `supersedes` link naming it as the old row -- and makes a workspace-level row raise signals as user and project rows do. Read telemetry and a move of a row to another workspace raise no signal. With nothing changed, the per-prompt context is unchanged.
- **The verifier tries to break the claim it judges.** After the declared check, `gaia-verifier` writes at least three probes of its own that would falsify the gate's claim if the work were wrong, and runs them through the real instrument. A probe that falsifies the claim fails the gate with `--cause=product` and is recorded as negative evidence; one that finds something outside the claim goes to `open_gaps`; taste never fails a gate; the contract names which probes ran and which could not. The verifier now has `Write`, confined by a new tool-policy guard (`verifier_scratch_guard`) to `~/.gaia/scratch/<its contract_id>` and `<contract_id>.<ext>`, resolved from the host agent id; any other verifier Write or Edit, the worktree under test included, is refused with no signature to request. `verification-oracle` says the oracle never relaxes the gate and leaves probes to the verifier. The planner uses `self_review` only when no command can observe the outcome and no rubric can judge it, lists a task whose only gate is `self_review` under Risks, returns an AC with no observable state or threshold as a question with a measurable rewrite, and offers a cheap harder version of an AC with its cost instead of adding a task. `gaia-operator`'s identity drops its persona phrase.
- **gcloud login from an agent turn.** `gaia login start gcloud --account <email>` runs `gcloud auth login <email> --no-activate` in its own session and prints the login link as JSON at once. The login outlives the turn that started it and stops after 10 minutes; `gaia login status <id>` reports `pending`, `complete` or `failed`. A start whose link is not a localhost redirect, meaning gcloud fell back to the copy-code flow, is stopped and exits 1. Skill `cli-login` teaches the cycle: start, close `NEEDS_INPUT` on the link, confirm on resume. `gaia login` runs without a signature. `gcloud auth login` without `--no-activate` now asks for one, because it switches the active account for every session on the machine; `--no-activate` frees it only when no `--activate` follows it, and `--update-adc` or `--flags-file` always ask. Every gcloud anchor now also matches behind a global flag written with a separate value (`gcloud --project p secrets versions add ...`), which before read the value as the command group and passed free.
- **The orchestrator's memory writes wait for the memory skill.** `gaia memory add|append|reclassify|link` from the main session is refused, with no signature to request, until `Skill('memory')` has been loaded in that session since its last compaction; the refusal says to load the skill and retry the same command. Reads and `--help` stay free, and subagents are still decided by the subagent memory-write guard alone. Claude Code reports the load through a new PostToolUse `Skill` matcher, OpenCode through its `skill` tool, and a compaction on either host drops it. When that state cannot be read, the write is allowed and a warning is logged, so curation never stops because the database is down. Skill `memory` gains a *Where it goes* router for "save this" requests, and the orchestrator's identity says the destination is its own to decide.
- **Skill `session-channels` explains every line the orchestrator is handed.** Each section of the birth block (`## User memory`, `## Due`, `## Environment`, `## Workspaces I manage`, `## Resume point`) and each line beside a prompt (`~ user memory changed:`, `~ project memory changed:`, the notifications counter, a `closed <state>, conclusion:` line, a task result, a denial, a ceiling notice, an install notice) has one row naming the renderer that writes it. The two glossaries the orchestrator's identity carried move here; the rows that change its behaviour on sight stay in the identity.
- **`gaia memory move` re-homes a row in place, and curation runs in batches.** `gaia memory move <slug> --to <owner>` (or `add`'s scope flags, `--kind`, `--from`) re-keys the row's workspace, type, initiative, project and kind in one transaction; its links and history follow it and the history records the old owner. It refuses a kind the new owner cannot hold (naming where it can live), a slug already taken there, and a kind change alone. `move`, `reclassify` and `link` take `--from-file` (`-` for stdin), one line per row, each line in its own transaction and reported, exit 1 when any was refused; a `reclassify` line may carry a note appended to the body with the change, and `link --delete` stays one signed call. `memory list --json` names each row's workspace, initiative, project and owner, and lists the user's rows only with `--include-user` or `--type=user`; `memory show --no-count` reads without counting a deliberate read. `move` is in the orchestrator's write lane and refused to specialists.
- **Walls stand behind the command classifier.** A write to the account's real `gaia.db`, creating a missing one included, is refused from any process that is not one of Gaia's entry points: `bin/gaia` and every child it starts, a `hooks/*.py` script, or the OpenCode bridge (`gaia/store/writer.py::real_store_refusal`). A pytest run never writes it. It guards against stray scripts and tests, and is not a privilege boundary. `sudo`, `su` and `doas` ask for a signature under `sign.privilege`, while the command they run still meets every floor (`hooks/modules/security/privilege_guard.py::privilege_verdict`). A shell writer whose target resolves under `/etc`, `/usr` or `/boot` asks under `sign.system-path`. Session start compares the install links and Gaia's settings keys with the hashes the install recorded, and reports any drift under `## Install integrity` with `gaia doctor` and `gaia update` as the next steps (`hooks/modules/session/install_integrity.py::integrity_notice`). That report is a notice and never blocks.
- **A replay measures every validator change before it lands.** `python3 -m pytest tests/replay/test_validator_replay_diff.py -m replay` classifies the same commands with an older validator and with the working tree: the effect truth table, curated cases, the shell commands in the store's history and the commands sealed in approvals. It writes `report.md` and `report.json` outside the repository and fails when the difference passes a cap in `tools/validator_replay/caps.json`. The caps are 50 history commands that newly ask (and 0.25% of history), no undeclared change to a truth row or curated case, no unreviewed loosening, and no new classification error. The default suite skips it. The `GAIA_REPLAY_*` variables and the declared files a change passes are described in `tools/validator_replay/README.md`.
- **`gaia memory declare` records a tool's effect or a project's exact command form (schema v74).** `--binary <name> --effect read|local|runs-project-code` sets the effect of a live `kind=tool` row, and `--project <p> --command '<literal form>' --effect ...` stores one form of that project. `--withdraw` removes either. It asks for a signature from every caller, and a subagent is refused and proposes it instead. The declaration is recorded, not read by the validator yet: no hook consults it, so a declared command is judged exactly as before. Migration v73 -> v74 adds the `memory.effect` column and the `command_declarations` table, and is backward compatible.
- **An install behind the shared database names its own update at birth.** When `gaia.db` is at a newer schema than this install expects, the birth block's `## Database schema` is one line: the install is behind, whether it still writes, and the command that updates it through its own channel (`claude plugin update gaia@gaia-marketplace`, `npm install` into the workspace or the global prefix, or `gaia dev` from a checkout). The orchestrator hands the command to the user, who signs it, since it fetches code; SessionStart writes nothing to a newer database.
- **A command that lands on production asks, and a signature binds where it lands.** The validator reads the cluster context, project, account, workspace, stack and pushed branch a command targets, from its flags, its variables and the tool's own configuration. A name listed under `production` in the project's `targets` context section, or one with a `prod`, `production` or `prd` word and not listed under `development`, is production, and a verb that would run free there asks; reads and simulations keep their verdict. A branch listed under `protected_branches` makes its push ask. A grant matches only the target it was approved for, and a target nobody can read matches no grant.
- **`gaia lint comments` and a push gate on comment volume.** It counts the net comment and docstring lines a branch adds over its merge-base against max(2, 2% of added code lines); one-line docstrings on public units are free, and a banner or a comment block over two lines always fails. Commits a remote already holds and merge commits are not counted. A `git push` of a branch over the limit is refused with the offending lines listed; if the counter itself fails, the push goes ahead with a warning.
- **Verified, bounded backups of `gaia.db`.** Session start copies the database with SQLite's online backup, checks the copy with `integrity_check`, compresses it and publishes it by atomic rename, in a detached process that never delays or fails the session. Snapshots are pruned to 7 daily, 4 weekly and 3 monthly; pre-migration and workspace backups keep the newest 3 of each kind. `gaia doctor` reports the newest backup's age, size and verification, and warns past 48 hours or after a failed run.
- **One store for what specialists propose (schema v70).** Every `memory_delta` and `update_contracts` entry a closing turn carries is recorded as a proposal. `gaia contract proposals list|accept|dismiss` lets the orchestrator decide; an accepted memory proposal is written through `gaia memory add`, and the decision shows on the proposing contract in `gaia contract view`. A dispatched specialist cannot accept or dismiss.

### Changed

- **A word changes state only when it is in a closed change-verb lexicon.** `hooks/modules/security/verb_lexicon.py::CHANGE_VERB_CLASSES` lists five classes, `create`, `update`, `delete`, `publish` and `exec`, and a word outside them is not a change verb. That is why `add`, `commit` and `stash` stay free. The words `set`, `copy`, `start`, `tag`, `label` and `annotate` are relieved only on docker, the one family proven local, so `rclone copy` still asks. Every shape where the effect outranks the verb (a push of one's own branch, a local merge, opening a change request, `gaia approvals revoke`) is listed in `EFFECT_OVER_VERB_EXCEPTIONS` with the function that decides it.
- **The word that decides what runs must be literal.** When the program word, or the verb word of a CLI that picks its action by word, is a shell expansion (`$TOOL get`, `kubectl $VERB pod`), the command asks as `unknown.dynamic-span`. A variable as an operand keeps its verdict.
- **Scripts and package scripts are read one level deep, and that read can only add asks.** For a script file, inline `-c`/`-e` code, a heredoc program, a package script with its `pre`/`post` scripts, a `make` target or `just` recipe, `go run` or `cargo run`, the validator reads the entry and the literal local files it names, once each. It reads at most 32 of those files, up to 512 KiB each, and never their own callees (`hooks/modules/security/execution_scan.py::scan_execution`). It looks for six signals: a change verb on a remote family, a write onto a system, account or harness path, a download piped into an interpreter, code built at runtime, a recursive delete outside the project or Gaia scratch, and data sent over the network. Any one of them makes the command ask. The scan frees only an ask the older lanes raised because they had nothing to read, such as an unresolved `npm run` script or an unreadable script file, and only when it reads that entry clean; inline code is never freed this way. A file read only in part asks.
- **Every denial names its rule and what to do next.** A verdict is one of FREE, SIGNED, BLOCKED or UNKNOWN, and every refusal or signature request ends with `Rule: <id>. Remediation: <sentence>`. A signature names the leg it stands on (`sign.destroys`, `sign.speaks`, `sign.lands`, `sign.foreign-code`), and a permanent refusal names its `floor.*` rule. UNKNOWN asks like SIGNED but names what could not be determined -- an unresolved push ref, a dynamic program or verb, an unreadable script -- and never lowers a block or relieves a signature.
- **Nested executors take the verdict of the command they run.** `kubectl`, `oc`, `docker` and `podman exec`, `gcloud compute ssh --command`, `op run --`, `aws-vault exec` and an unmodelled `<cli> run|exec --` are judged by their inner command: a fully parsed read runs free, a change asks under its own rule, an interactive shell or no command asks as `sign.speaks`, and an option outside the executor's grammar asks as UNKNOWN. The permanent floor and the secret-read guard see the inner command too.
- **Coding-CLI credentials are refused, and data sent over the network asks.** Reading or listing the token and API-key files of Claude Code (`.credentials.json` wherever it sits), the Anthropic profiles, Codex, Gemini CLI, Qwen Code, OpenCode and GitHub Copilot CLI is refused with nothing to sign, and writing them asks. Any pipeline that feeds data into a network sender (`nc`, a `curl` with a body) asks as `sign.speaks`; a secret piped into one is still refused.
- **A contract's evidence lists are built from what the turn actually ran.** Every subagent tool call is recorded with its command, exit code, path and a redacted excerpt of its output. `gaia contract finalize` rebuilds `commands_run` and `files_checked` from that record, keeping the agent's own entries only as marked annotations, and refuses a `command` or `code` verification that names neither a command the turn ran nor an existing evidence id; a quoted excerpt must appear in the recorded output of the command it cites.
- **A contract closes with a `conclusion` for the orchestrator.** `user_facing_summary` is renamed `conclusion`, required at a clean close, and is no longer relayed to the user's screen by the stop hook; the orchestrator reads it and validates it before answering. Finalize still accepts `user_facing_summary` for this release.
- **`code-standards` Rule 9 states how much to test and when.** Find the tests that exercise the change and read them before editing, make the change, run only those tests locally, push, and let CI run the whole suite; then fix every CI failure in one round, re-running only the failing tests. A change in a central path is done when CI on the pushed branch is green, and a verifier re-runs only the gates the producer declared.
- **In Claude Code a signature is one English question that lists its commands.** `gaia approvals question` asks each signature as one AskUserQuestion question. Its first line carries the title, `Signature N/M: <agent> requests <k> command(s)`, because the Claude Code desktop app does not show the question's header (the header still says `Signature N/M` for detection and the terminal). Then each command is numbered on its own line, then `What it does:` or `What they do:` gives the request's title, using real line breaks and no bracket tags. When every command of the block is `git -C` of the same absolute folder, the first line names that folder once (`Signature 1/2: gaia-system requests 2 commands in ~/.gaia/scratch/t3-demo`, `~` only for an exact home prefix) and each numbered line drops its `-C <folder>`; any other block, including different folders, other programs, `terraform -chdir`, an absolute program path or a relative `-C`, is shown verbatim. An unsigned step is marked `(unsigned step)` and a declared exit `(allowed exit: N)`. The options read `Authorizes exactly this command` (or `these N commands`), `Rejects the signature; nothing runs` and `What it does, impact, verification and how to undo it`. Details, opening `Details N/M:`, re-asks with each full command, its `Does:` and `Impact:`, a `Folder:` when it matters, then `Verification:`, `Shared state:` and `Undo:`. Only the display changes: the grant still binds each full sealed command and its folder. One call asks up to 4 signatures, each approved or rejected on its own. A signature still holds at most 4 signed commands, refused when requested. The PreToolUse hook now also refuses a typed question that reads as a signature but is not exactly what Gaia printed: a `Signature`, `Firma` or `Aprobación` header, Approve/Reject/Details options, a `[ GAIA-SECURITY ]` or `Signature N/M:` opening, or a `requests N commands` or earlier `pide N comandos` opening (`surface.reads_as_request`). OpenCode keeps its one-line question per command, its `Firma N/M` headers and its Spanish options, unchanged. A request's phrases (`--what`, `--does`, `--impact`, `--rationale`, `--rollback`, `--verification`, `--shared-state`) are written in English and shown verbatim; `subagent-request-approval` and the `request-set` help say so, and that a request groups only the commands of one purpose.
- **`gaia scan` runs free.** The orchestrator refreshes its workspace substrate without a signature again: `gaia scan`, with or without `--workspace`, a root or `--json`, is no longer anchored T3, since it rewrites only the workspace and project rows a rescan restores and touches no repository, and `gaia context scan` already ran the same handler free. Since T3 stopped falling to the host prompt, the main session's scan had been denied with an `approval_id`.
- **A T3 never falls to the host's own permission prompt.** In the main session a command that needs a signature is denied with an `approval_id` and the `gaia approvals request-set` line to file it, which the orchestrator's CLI lane now admits; the orchestrator then asks through `gaia approvals question`, as it does for a specialist's request. A caller with no session or agent is refused with nothing to sign (`floor.no-requester`). A compound T3 and a protected Write or Edit from the main session are denied with the instruction to dispatch a specialist, and a file-write request that cannot be stored fails closed. On OpenCode the orchestrator may present an approval it requested itself.
- **A turn closes in the state it means, and dead turns are reaped at session start.** `gaia contract finalize` refuses `NEEDS_VERIFICATION` on a turn with no `plan_task_id` and no `parent_handoff_id` (`NEEDS_VERIFICATION_UNBOUND`): with no task gate for a verifier to settle, it closes `COMPLETE` with a verification it stands behind, or `BLOCKED` or `NEEDS_INPUT`. SessionStart reaps dispatched turns idle for two hours, sparing any turn whose agent made a tool call or whose session holds a live attestation in that window, every session the registry holds live, and the starting session after a compaction or resume; when the registry cannot be read nothing is reaped.
- **Rebasing an unpushed branch in a Gaia-managed worktree runs free; discarding changes on a switch asks.** A rebase whose rewritten commits no remote holds, inside a managed worktree, needs no signature; a pushed branch or any other repository still asks. `git switch --discard-changes`, and the abbreviations git accepts for it and for `checkout --force`, ask as `-f` does.
- **Memory rows carry a kind and an owner, and each session or agent reads only the rows its owner chain holds (schema v71, v72).** Every row has one kind from a closed list -- `fact`, `preference`, `decision`, `lesson`, `pending`, `defect`, `tool` -- and one owner -- user, workspace, group, project or gaia -- and each owner holds only some kinds (user: fact, preference, tool; workspace: fact, preference, decision; group and project: fact, preference, decision, lesson, pending; gaia: lesson, defect). Workspace is a new owner level: `--workspace` alone places the row there and warns `workspace_owner`. `gaia memory add` now requires `--kind` and refuses a pair the matrix does not allow with the right home; `atom`, `decision` and `negative` rows keep the one kind their slug prefix names until the type column is retired; a preference may carry `--until` (a date, or a `memory:<ws>/<slug>` row while which it holds). `kind=tool` describes a program built for the user: `--binary` names it (verified on PATH, one row per binary), `--replaces` the CLI the hooks judge it as, and the title says how to use it. `GAIA_CLI_ALIASES` is removed; the classifier reads `replaces` from tool rows. The birth block carries `## User memory` (the user's facts and preferences, titles and `ref=` only), `## Due`, `## Resume point`, `## Environment` with values only plus each detected tool, and `## Workspaces I manage`; its pointer lines moved into the orchestrator's identity. A dispatched agent gets `# Scope memory` (the preferences, facts and lessons of its workspace, group and project, each line with `scope=`) and never the user's rows; `# How the user works` is gone. `--audience` is retired from `memory add` and `memory list`, and `memory list --kind` filters by kind. A `memory_delta` create must name a kind its type and owner hold, and accepting one passes it to `gaia memory add`. `preference_or_bug` now follows `--kind=preference`. `gaia map memory` is the tour of the whole model.
- **One reference opens anything Gaia stores, the orchestrator's shell lane admits only an allowlist of characters, contract rows open by any of their ids, and each context section names its WHAT keys.** `gaia open KIND:SCOPE/ID#FIELD` resolves a contract, memory row, context section, brief, plan, task, evidence, approval or notification read-only. It accepts any id spelling of the row and prints the canonical reference, every sibling id with its label, the verb that acts on it and the row, or only `#FIELD`. `--line` prints one why line, `--json` the same as data. A scope the row has moved out of still resolves and says where it lives now, and an unresolvable reference exits 1 naming the nearest match without echoing raw input. The orchestrator may run `gaia open` with `--line` or `--json` and no other option, and `agent-protocol/read-map.md` names it. The orchestrator's Bash lane now accepts a character allowlist instead of recognizing shell forms. Unquoted text holds only letters, digits, whitespace and `_ . / : = @ , + % -` (a `#` only mid-word), single quotes hold anything, and double quotes refuse a backtick, a backslash and an expanding dollar. The one backslash admitted is inside the leading double-quoted program word, read byte for byte and accepted by the guard's trust check as the gaia binary, so the published Windows path `"C:\Users\...\bin\gaia"` runs while a backslash in any argument is still refused. So every redirect and heredoc, every expansion, glob, brace and leading tilde, a value on a flag that takes none and a positional beyond the parser's fixed count are refused categorically, with no `approval_id`. `gaia contract view --contract-id` now also opens a row by its agent id, harness id or numeric handoff id, names the row it opened, and lists every link of a resumed chain oldest first. New `gaia/context_keys.py` declares, per context section, the key paths that name what a request is about (WHAT) as opposed to how it is done (HOW). It provides `what_keys`, `is_what_path` and `project_what`, and nothing reads it yet. The CLI grammar is regenerated for `open`.
- **Standing rules that lived in the user's rows move into the skills, and five fixes to the birth index, the project token and memory.** `code-standards` gains Rule 10: everything versioned (identifiers, comments, docstrings, CHANGELOG, commits, PR titles and bodies, branch names) is written in English unless a client project declares another language, and `git-conventions` points to it. The orchestrator's identity adds dispatch fact 7, the model chosen per turn through the Agent tool's override (light for read-only checks and verifications, middle for routine edits and PR mechanics, the default for design, root cause and security; a resume keeps its model), and the branch-or-PR row now shapes the route so the user signs as little as the work allows: one pull request per logical block, one signature for what is already known. `agent-protocol/read-map.md` and a new glossary in `gaia-patterns/reference.md` define workspace, group and project; `dispatch`, `memory`, the README and INSTALL follow the same wording. The `project=` token is recognized only at the start of the goal or after whitespace or an opening bracket or quote, so a `project=` inside a URL query or a path (`logs?project=aaxis-bildwiz-project`, `/logs/project=x`) no longer binds a dispatch to a project. The birth index skips identity entries marked as copies, and its two pointer lines are now in English (`A project's card: ... context project <name>`, `A name that is not listed here: ... map <word>`). `gaia memory reclassify` warns, as `user_log_reaches_no_session`, when it makes a user row class `log`, since no session carries such a row. The memory flag census now pins the hit path of `get-relevant --group` as well as the miss.
- **The orchestrator places what the user names against a workspace > group > project index, the CLI answers at group level, and an installed Gaia is recognized only on positive evidence.** The birth block's `## Projects` lists each workspace as its groups (the folders inside it) and their projects (the git repositories inside a group), and the orchestrator places what was said against it before acting: one of its projects, a new one, or nothing a project holds. `gaia map <word>` resolves a name the index does not place, or places at two levels, and prints the verb that reaches each match. A goal about no project carries `project=none`, so the birth stamps no project instead of guessing from the cwd, and a real `project=` token anywhere in the goal outranks it. `gaia memory get-relevant --group <name>` reads the group key and every member project's key at once; a group no project carries exits 1 naming the closest groups, or pointing at `--initiative` when the name is a memory initiative. `gaia context show` lists each project with its group, `gaia context project` says when a name is both a group and a project, and `gaia scan` closes with the workspace as groups of projects and the words that name each level. `bin/gaia` and `bin/cli/<group>.py` run by path count as the installed Gaia only when the hook's root sits at a known install location and git, with every `GIT_*` variable removed, answers that it is not a repository; any other git outcome counts as a checkout and is not cached, which also ends the test-order leak where a cached verdict let a checkout script run free.
- **Project names resolve, stale project context gets corrected, and the context docs match the kernel.** A project is found by the slug its `project_identity` entry gives it as well as by name, path or identity, and `gaia context project` matches a name or basename exactly first and then ignoring case, two rows equal ignoring case being ambiguous. A group name answers as its members: `gaia context project <group>` lists each member with the sections it holds and the `get-contract --project <member>` line that reads one, `get-contract --project <group>` names the members instead of saying the project does not exist, and a dispatch to a group gets a `# Project context` block with one pointer per member section. The orchestrator runs `gaia context project <name>` whenever the user names a project, before answering or dispatching, and `gaia map` states that habit by its event. A specialist whose read contradicts injected context now proposes the correction in `update_contracts` with a `drift` object (`agent-protocol` principle 3), and finalize warns when the prose calls the context stale while `update_contracts` is empty. At the close such a correction is applied without the orchestrator only when every guard holds -- a HOW key in the dispatch's own project, nothing deleted or replaced, a T0 `kubectl`/`oc` get or describe or a `gcloud` describe or list in a project-scoped group that the harness recorded exiting 0 with each new value in its output, and the context, namespace or project named in the goal (`gaia/context_drift.py::auto_apply_refusals`); it is marked accepted by `auto:<agent_id>` and announced as a `project context` signal, and anything else stays pending with its failed guards in `gaia contract proposals list`, which now shows the drift and a count per kind. The handoff skill, `agent-protocol/read-map.md`, `investigation`, `fast-queries`, `agent-creation`, `gaia-patterns`, the agents README and the cloud-troubleshooter, gitops-operator and platform-architect definitions now describe the `# Project context` block the kernel injects and say that an agent proposes context changes through `update_contracts` and never writes them.
- **Gaia speaks to people in one register.** New skill `human-register` holds how anything a person reads is written -- as a competent colleague writes by hand, conclusion first and the grave thing on top, form by the shape of the idea, each claim marked and pointing at its coordinate, the first level complete on its own -- with the catalogue of forms, the list of what marks a machine and the checks a verifier runs; a user's own habits (a medium's look, a time standard, a heading set) stay in their preference rows and are applied on top. New skill `ghostwriting` writes text another person receives in the user's name -- casual and direct in a chat message, more formal with proper spacing in an email, adjusted to the recipient -- handed over to send, never sent unasked. `readme-writing` becomes `technical-writing`, with one door per document: README (root, folder, template), runbook, PR body (absorbed from `git-conventions`, which now points there), report or status, CHANGELOG entry. `diagram-builder` becomes `deck-builder`. The orchestrator's identity is rewritten into five sections -- *Who I am*, *What a turn meets*, *Who owns what*, *What changes my behaviour on sight* and *When something fails* -- with each rule stated once: a voiced doubt, pending or id is saved and its place said in one line, a mentioned time becomes an offered reminder, one event table opens `gaia map` on a birth block and reloads `human-register` after a compaction, and the dispatch craft the identity carried moves into skill `dispatch`. No user is named in the identity.
- **The factories ask for instruments, raw sources and an outside judge.** Skill `agent-creation` drops its "You are a ..." identity template and rewrites both worked examples as activities, matching its own finding that a persona buys no accuracy. Its component inventory adds *Instruments and sources* (the trade's real tools and the rawest source it can reach), its Termination item and template now end at a judge the agent did not author (a command it runs, a verifier gate, or the user), and the skills catalog path points at `skills/` instead of the installed `.claude/skills/`. Skill `skill-creation` gains Step 3.5: every artifact-producing skill names its raw source and a judge that is not the producer, and writes steps as activities; its anti-patterns add the self-grading close, persona phrasing and the depth mandate. Skill `gaia-audit` gains a step that names how a component judges its own output and flags self-grading and persona phrasing.
- **The orchestrator offers one thing beyond the answer when the request merits it.** Principle 1, which owns the user's intent, now adds scope fidelity (deliver what was asked at the scope intended, and say in a sentence when the request seems mistaken or a better approach exists) and a one-line offer after the answer: the goal the request serves beyond itself, a better question, or another trade's angle named as an activity, never a persona. The offer is acted on only on the user's yes; a lookup, status, signature, confirmation, in-flight talk or blind exercise carries none, and there is at most one per turn. The orchestrator stays at seven always-on norms, the ceiling skill `agent-creation` sets. Dispatch item 1c, mirrored in skill `dispatch`, has a goal that produces work name the rawest source, the trade's instrument, a target precise enough to miss and the outside check, only where they change the work. Item 12 describes craft lenses in a fan-out as activities ("red-team the diff"). Skill `brief-spec` step 1 asks about the hard parts the user may not have considered, never the obvious, and offers the goal beyond the goal once at capture.
- **Domain specialists go deeper inside the goal.** Skill `investigation` gains a *Deeper, not bigger* section: restate the acceptance measurably, use the trade's real instrument and its raw output, predict a read before running it, let the judge be something you did not write to pass, and name an unasked expert addition in one line as an offer instead of doing it; `agent-protocol` points to it in one sentence. cloud-troubleshooter starts triage from the supplied evidence and the smallest read-only query (the per-provider `fast-queries` triage path it named does not exist), and puts events on one timeline, checking each root-cause candidate with at most one read-only query whose expected result is written down first. developer sets its judge before coding: a reproduction for a bug, a before/after measurement for a named quality, or a one-line acceptance. platform-architect reads the plan as a prediction and checks it after apply, and runs a cost or policy checker when one is installed. gitops-operator runs a schema validator when one is installed and offers a post-reconcile read of the changed object. All four carry the same one-line offer rule.
- **Opening a PR, pushing a feature branch and merging locally no longer ask for a signature.** Opening a change request runs free on any repository and through any binary (`gh`, `ghx`, `glab`, `tea`, `az repos`, a renamed copy): `pr|mr|pulls|pull-request|merge-request create`. Editing one runs free when it is on this checkout's origin and carries no retarget, ready, draft or status flag (`--base`, `-B`, `--ready`, `--draft`, ...). An edit on another repository, any landing flag (`--auto-merge`, `--auto-complete`, `--bypass-policy`), and `merge`, `close`, `comment` or a review still ask. `git push [-u|--set-upstream] <remote> <branch>` runs free when the branch is named, is a local branch no tag shares, is not main, master or the branch `refs/remotes/<remote>/HEAD` points at (read with `git symbolic-ref`; unresolved, only main and master count), the repository is given by an absolute `-C` or the caller's cwd, its `remote.<remote>.push`, `remote.<remote>.mirror` and `push.default` upstream settings send the branch to itself (read with `git config --get`; a failed read asks), nothing precedes `git` (no `GIT_DIR=`, `HOME=`, `env`, `sudo`), and the push carries no other flag or global option, no `+`/`:` refspec and no second operand, so bare `git push`, `HEAD`, force, delete, `--mirror`, `--all` and `--tags` still ask. A force push asks and is no longer refused. `git merge` runs free in any repository when every flag is a plain one (`--no-ff`, `--ff`, `--ff-only`, `--squash`, `--no-edit`, `--no-commit`, `-q`, `--stat`, `--no-stat`, plus `-m <msg>`) and every operand is a literal ref, and so do a bare `--abort`, `--continue` or `--quit`: a merge changes only the checked-out branch, and publishing it is a push. A strategy option (`-s`, `-X`), any other flag, an operand the shell computes (`$BRANCH`), or an assignment or wrapper before `git` still asks. A wrapper declared as a `kind=tool` memory row with `--replaces` whose name no classifier rule names, and that is not a destructive or command-running program (`shred`, `dd`, `ssh`, `xargs`, ...), is now classified as the CLI it wraps, so it inherits that CLI's exceptions as well as its gates; any other declared name keeps its own gates.
- **An agent acts on an object the way its owner's implementation says.** `agent-protocol` principle 3 now separates where an agent looks from who decides: its ladder orders the sources, while what governs an object is its owner's implementation of the act. What is readable from the side that consumes an object is its inventory, not its procedure; what a goal asserts about the world is a claim the agent's reads may refute however it is filed, and only what it asks of the agent's conduct binds; a procedure for an object the agent does not own, run or handed on, goes in `cross_layer_impacts` naming the owner and never in its steps. `investigation` adds that a command handed to the user to run is a mutation the agent authored and owes the same forecast as one it would request. `skill-creation` Step 1.5 pointed at an `agent-protocol` section, "Frame before action", that never existed; it now points at principle 3. `dispatch` no longer calls the goal the only place a false premise can be caught: the reader owes the refutation under principle 3, and writing the premise as a claim is the writer's half. `skill-creation` no longer cites the anchor checker removed in 5.5.0; it says no check resolves `file::symbol` anchors today and that they are verified by hand and by `gaia-audit`. `command-execution` says why commands name their own folder (`git -C`, absolute paths): a subagent's Bash folder resets between calls, chains are refused, and a signature binds the exact bytes plus the sealed folder.
- **Bringing a checkout up to date no longer asks for a signature, in any repository.** `git merge --ff-only <remote>/<branch>` runs free when `<branch>` is the checked-out branch, so `git -C <base checkout> merge --ff-only origin/main` is free on main. The branch and remotes are read with `git symbolic-ref` and `git remote` on every call, outside the classifier cache. On another branch or a detached HEAD the same merge is still free under the local-merge rule above; behind an assignment or wrapper it asks. `git fetch`, `git pull`, `git pull --ff-only` and `git checkout <branch>` were already free and keep their verdicts, as do `checkout -- <path>`, `restore` and a dirty-tree switch; the relief adds no signature. `git -C <path> switch <branch>` no longer asks by mistake: the global `-C` was read as `switch -C`.

### Removed

- **The shadow effect lattice.** `hooks/modules/security/effect_lattice.py` and `declared_effects.py`, added earlier in this cycle, computed an effect set beside every verdict and decided nothing, so no verdict changes. With them went the only reader of the declarations `gaia memory declare` writes.
- **The network host classifier and `architecture.json`.** `hooks/modules/security/network_hosts.py` had no caller: no classifier consulted a host allowlist, so a GET's verdict is unchanged. The root `architecture.json` was read by nothing.

### Fixed

- **A signature's Approve option names what it authorizes.** In Claude Code, where one question signs the whole set, Approve reads `Authorizes exactly these N commands` for a signature of N commands, and `this file` for a file write, instead of always the singular; the question Gaia renders and the one the hook binds against change together. OpenCode asks one question per command and keeps `Autoriza exactamente este comando`. The Claude Code question and its Details re-ask also leave a blank line after the `requests N commands` opening and before the `What they do:` line, so the numbered commands stand apart; OpenCode's one-line questions are unchanged.
- **`gaia approvals show` names a folder only where the signature does.** Its `Directory` line listed every command's sealed folder, so a two-command set printed the same folder twice and a set of commands that name their own paths (`git -C`, an absolute script) printed the requester's shell folder as if it mattered. It now uses the folder rule of the signature's Details: no `Directory` line when every command runs in the requester's folder with absolute paths, and each folder that does matter once. The JSON `reading.cwd` list is unchanged.
- **Prose is no longer judged as a command.** The secret-read, shell-write and composition guards split a command with the quote-aware shell parser, so a path or an operator inside a quoted argument is text. The text values of one plain `gaia memory` write (a title, a body, a note) are read as data, so a memory row that names `~/.ssh` or `> file` is stored instead of refused.
- **`gaia scan` of a whole workspace reconciles it when none of its repositories is left on disk.** Its indexed projects are marked missing and the report counts the ones already missing as `already_missing`; a scan root with no repositories that is not a whole workspace still exits with an error.
- **The v70 -> v71 migration is backward compatible again.** For the compatibility mark, an `UPDATE` that fills only columns the same script adds no longer counts as a rewrite, since older code neither reads nor writes them, so v71 and later keep minimum schema 69; the consent gate still stops on it when the table holds rows. The shell bootstrap now reaches v71: the migration drops the placement triggers before its backfill.
- **`gaia login start gcloud` on an account gcloud already holds.** gcloud re-uses the stored credential and prints a warning instead of a link; the start now exits 0 with `state: already_signed_in` and no `url`, and `gaia login status` reports the same. Before, it exited 1 with "printed no login link within 20s" while status said `complete`. The new `--force` flag runs `gcloud auth login <email> --no-activate --force` to fetch a fresh link for an expired or stale credential. Both stay free of signature: `--force` on `gcloud auth login` and on `gaia login start` no longer escalates, while activation and `--update-adc` still ask. The start JSON now always carries `state`.
- **`gaia install` fails on a workspace folder that does not exist.** `gaia install --workspace <missing>` (and `gaia update --channel ... --workspace <missing>`) exits 1 naming the folder, before the database is bootstrapped or the install lock is taken, with or without `--strict-wiring`. Before, it bootstrapped the database, printed a skip line and exited 0. `--postinstall` keeps exiting 0 with the skip warning, unless `--strict-wiring` is also set; `--skip-workspace` needs no workspace (#46).
- **A specialist's `update_contracts` is a proposal the orchestrator accepts, and a `project_identity` key lands in the workspace that owns its project.** SubagentStop writes nothing for the clause: it checks the shape, and the dispatch result tells the orchestrator how many project-context updates were proposed and in which contract. `gaia context accept <contract-id>` (`--dry-run` lists the target workspaces) deep-merges the payload, splitting a `project_identity` entry by project key into the workspace whose project it is, even when the dispatch named no project or an unknown one. Before, SubagentStop wrote each key into the dispatch's workspace, which left a stray fragment there that shadowed the real entry for readers of that workspace. A malformed entry, an unparseable clause or a key no workspace owns is stamped on the contract row as `update_contracts_refused` and named in the dispatch result, instead of being dropped with a log line.
- **The post-compaction refresh drops the user's rows.** After a compaction, the context Claude Code and OpenCode give back to the orchestrator now carries the `## User memory` section, selected and rendered exactly as at session start, so standing rules such as the answer language survive the compaction. Each row counts one injection per refresh, as at start. Before, only the true session start carried them.

## [5.6.0] - 2026-10-15

### Upgrading from 5.5

1. **Hooks fail closed and need Claude Code 2.1.295 or later.** PreToolUse registrations carry `onFailure: "block"`, so a gate that cannot start (no `sh`, no Python, a broken import) or crashes denies the call and names `gaia doctor` instead of letting it run unchecked. The plugin declares `claude-code >=2.1.295`; `gaia install` warns when the `claude` it reads is older, and `gaia doctor` reports an older running host as an error with the fix `claude update`. On Windows without a resolvable `sh`, `gaia install` refuses and doctor's Hook shell check errors.
2. **One bare `gaia install` upgrades a 5.3 or 5.4 install.** Without `--channel`, install takes the channels its manifest recorded, else npm, plus OpenCode when `opencode.json` is present; with the Gaia plugin enabled it drops npm and prunes the npm hook wiring from `settings.local.json`. A migration chain that reaches existing rows is applied after a verified backup (integrity check and per-table row counts) instead of stopping for `--consent-chain`; `gaia migrate apply` on its own still asks. Runtime data 5.3/5.4 kept under `.claude/{logs,events,memory,session}` is merged into the data dir, their grant files under `.claude/cache/approvals` are removed, and their launchers (the `~/.local/bin/gaia` wrapper, Windows `gaia.cmd`/`gaia.ps1`) are replaced; files of any other shape are left alone. `INSTALL.md` describes upgrading from an older Gaia and going back.
3. **Install writes no deny list.** The ~140 `Bash(...)` deny rules earlier releases merged into `.claude/settings.local.json`, and the retired tool names `BashOutput`, `KillShell`, `SlashCommand` and `Task`, are removed on the next install or plugin session; deny rules the user added are kept. Commands those rules refused before any hook ran now reach the hook layer, which asks for a signature or blocks them permanently.
4. **PowerShell, Monitor and any other command-carrying tool are gated.** Claude Code's PowerShell and Monitor tools and OpenCode's `shell` tool go through the same validator as Bash, so expect signatures where PowerShell ran ungated. Any other tool whose input carries a command string is refused (`[UNGATED_SHELL]`), and a PowerShell command whose output needs secret redaction is refused and routed to Bash (`[SECRET_OUTPUT]`).
5. **Windows disk wipers are permanently blocked.** `format`, `diskpart`, `vssadmin delete shadows`, `vssadmin resize shadowstorage`, `Format-Volume` and `Clear-Disk` join `mkfs` and `dd` in the never-approvable floor, bare, under `cmd /c`, `powershell -Command`, `pwsh -c` and in the PowerShell tool.
6. **Compaction runs from `session-reflection`.** Skill `gaia-compact` is removed. `session-reflection` records the resume point and starts the compaction through the host's tool, or asks the user to type `/compact` where the tool is withheld.

### Added

- **Session snapshot and resume point.** `gaia session snapshot` shows one session's open contracts, pending signatures, active brief, plan and task, and resume point; `gaia session resume-point set --session-id <id> --text <text>` writes the resume point (orchestrator only, at most 2000 characters, pruned after 30 days). It replaces the unfiltered workspace episodes block after a compaction.
- **Session id in the Environment block.** `## Environment` carries `- Session id:` at session start and after every compaction on both hosts. In a headless session (the desktop app, `-p`, the SDK), where the compaction tool is withheld, the orchestrator writes the resume point under that id before asking for `/compact`, so the next snapshot carries it.
- **Claude Code compaction mod** (`hooks/mods/compaction`). It adds Gaia's instructions to every compaction summary and, in interactive sessions only, registers `mcp__gaia__compact_when_idle`, which starts the compaction when the turn ends. It retries only while a turn is still running and reports any other refusal as a toast and on the next prompt, naming `/compact`. `hooks/hooks.json` gains a top-level `modules` key.
- **OpenCode compaction.** `gaia_compact_when_idle` summarizes the session on its next idle, retrying a busy session; the main orchestrator is allowed the tool.
- **Tool-call ceiling.** A dispatch may carry `ceiling=<N>`; the kernel renders it, and at 80% of it the turn is told once to write its evidence and finalize. Claude Code counts at PreToolUse, file tools included; OpenCode at `tool.execute.after`.
- **Evidence recovery at close.** When a turn finalizes with `commands_run` or `files_checked` empty, SubagentStop fills them from the transcript's Bash calls and Read paths, prefixed `[recovered from transcript]`, reading only the segments that belong to the closing row. OpenCode's stop path carries no transcript, so nothing is recovered there.
- **Measurement provenance (schema v67).** `gaia memory add --measured-at <date> --method <text>`; `memory show` and `get-relevant --initiative` print both, and a description opening with Measured/Medido warns when either is missing.
- **Worktree leftovers.** SessionStart reports each declared-workspace repo's linked worktrees, idle branches and scratch entries in one line, from a count refreshed in the background. `gaia worktree prune-branches [--keep-branch <name>] [--dry-run]` deletes local branches whose content is already integrated. `gaia worktree release` counts a commit as integrated when another ref reaches it or carries a patch-id twin of it, and deletes the integrated branch.
- **Approvals.** A signature shows the exits declared with `--expect-exit` (`ALLOWED EXIT`), and codes declared twice for one position accumulate. The Details of a forced worktree removal show the captured diff.
- `gaia contract fill --json-file -` reads the patch from stdin.
- `bin/plugin-dryrun.sh --marketplace <tag>` installs `gaia@gaia-marketplace` from a published tag into a throwaway config and checks its version.

### Changed

- **Windows executable identity.** A program is recognized by its name with any directory, separator, case or PATHEXT suffix, and `py` as Python; `cmd`, `cmd.exe` and `start` are transparent wrappers, and every stage of a quoted `cmd /c` payload is classified. `RM.EXE -rf /`, `C:\tools\git.exe push --force` and `cmd /c "dir && del x"` get the verdict of their POSIX twins.
- **PowerShell lane.** Every command position of a payload is judged: statements, pipeline stages, script blocks and subexpressions. A cmdlet is judged by its verb, an alias as its cmdlet, a `.ps1` through the script lane, any other word as its POSIX twin, and a .NET method call asks. A read cmdlet no longer frees a payload that also deletes.
- **Canonical paths.** Every path guard compares one canonical form (`hooks/modules/security/canonical_path.py`): Git Bash `/c/...`, backslashes, `\\?\` and `\\localhost\C$\` prefixes, alternate data streams, trailing dots and spaces, 8.3 aliases by shape, and case. Windows profile entries (APPDATA GitHub CLI, gcloud and gnupg read-refused; the PowerShell profiles and Startup folder write-signed) and the Windows readers and writers (`type`, `Get-Content`, `findstr`, `certutil`, `copy`, `Set-Content`, `Out-File`, ...) are recognized.
- **UTF-8 in every Python Gaia starts.** `hooks/launch.sh`, the Windows launchers and OpenCode's spawns set `PYTHONUTF8=1`; `bin/gaia` restarts in UTF-8 mode under a non-UTF-8 locale; `gaia.ps1` is written with a BOM. Accented approval questions, settings files with non-ASCII text and `gaia dev` work under cp1252.
- **Windows files and git.** Atomic replaces retry while another process holds the target (`gaia.atomic_replace.replace_retrying`); file locks give up after 10 s instead of waiting forever; every git call passes `core.longpaths=true` on Windows and doctor warns when the user's config leaves it off; `.gitattributes` pins LF and the source-parity and hooks-build hashes fold CRLF.
- **Install self-knowledge on Windows.** The launchers pin the Python that ran the install instead of a bare `python` the Store alias can answer, and doctor checks that it still starts. Doctor resolves npm's copied shims and global prefix (`NPM_CONFIG_PREFIX`, `npm config get prefix`), checks the folder a bare install wired when run from a global install, names the `sh`, Python and PATH `gaia` the hooks run with, and quotes its fixes for cmd.exe and PowerShell. A PATH `gaia` of the same version is info, not a warning.
- **Remote triggers by shape.** `<workflow|pipeline|ci> run`, `<cli> run rerun|cancel`, `config <write verb>` and `auth switch|logout` ask for a signature for any binary; `gcloud secrets versions add` asks; a Gmail modify that removes INBOX or reads its payload from a file or stdin asks.
- `gaia session` is classified per verb; a subagent's session write is refused categorically, and `gaia ... --help` is a read at any depth.
- A single-command grant whose command fails returns to PENDING for one byte-identical retry; a terminal grant stays terminal.
- `node --test` over directories or globs runs free when every option is on a test-runner allowlist and nothing is preloaded or set through `NODE_OPTIONS`.
- CI pins Linux runners to ubuntu-24.04 and moves the artifact actions to Node 24; a parent CI verdict is reused only when the bump commit changes version lines alone.

### Removed

- Skill `gaia-compact`, folded into `session-reflection`.
- The harness deny list and the retired tool names in workspace settings.

### Fixed

- **Bash-script consent guard.** A subagent holding an approved grant could not run `bash <script>` or `bash -n <script>` when the script used `[ "$VAR" = value ]`: the guard read `[` as a glob and refused it as an unknown program. `[` is a glob only when a `]` closes it in the same word, a shell run with `-n` reads no program, and each refusal names the rule that fired.
- **Security.**
  - Shell words are read as bash passes them, through one parser: an unquoted `# --help`, a `--help` after a lone `&`, a redirect target or a wrapper's option value no longer frees a mutation.
  - The resume-point guard decides on the shell's words and resolves `gaia` only at the command position: `resume""-point` is refused, and `rg pattern /x/gaia` runs free.
  - A literal argv that starts a shell or interpreter without naming its program, an unprovable `urlopen` request and a recursive `cp` into scratch ask. A Python script's literal-argv `subprocess.run` and body-less GET are judged by what they do, and a single-file `cp`, `rmdir` and `tar -x` inside scratch run free.
  - `format` is blocked with its drive anywhere among its arguments, quoted, or with a switch glued to it (`format C:/q`).
  - False positives: `Grep --glob '*.json'` is no longer a secret read; `git show/log/diff -M` and `gh repo deploy-key list` are free; a refused redirect in a `gaia` call no longer calls it a cloud command.
- **Compaction.**
  - The snapshot reaches the next turn once and whole: from SessionStart(compact) on Claude Code and on the first user message after an OpenCode compaction, never through the summarizer. The resume point is no longer cut at 600 characters.
  - The Environment block, with the trusted `gaia CLI:` path, returns after a compaction on both hosts.
  - The snapshot lists only live work: a task-bound row while its task is pending, other unbound rows for 24 hours, and unbound rows waiting on the orchestrator (NEEDS_INPUT, APPROVAL_REQUEST, BLOCKED) always.
- **Contracts.** `gaia contract view` shows a closed turn from its row; a resumed turn keeps its dispatch project, so `update_contracts` lands in the project's workspace; a `project=` token no longer takes a sentence's closing period; a write to another turn's contract is refused at the attempt on both hosts.
- **OpenCode.** One contract block per dispatched prompt; a `task_id` resume links to the row it continues; a background run and a Reject resume the same specialist; the host agent is read with the v1 request shape.
- **Windows paths.** Backslashes inside double quotes survive tokenizing (#44), doctor's hook-command check keeps them, project names come out right from a Windows git dir, OpenCode uninstall removes backslash prompts, and the secret-read runner starts Git Bash instead of System32's WSL launcher.
- **Install.** A failed chain on an unversioned database restores the verified backup; `install.lock` keeps two installs from migrating or wiring one database at once.
- **Briefs.** `gaia brief close` verifies first and writes nothing when it refuses; the orchestrator's `brief/plan set-status closed` points at `brief close`.
- `gaia migrate` honors `GAIA_DATA_DIR`; `gaia defects --count` ignores `--limit`; `gaia query` accepts `--workspace all`; `gaia metrics` labels commands past the dispatch prefix.

## [5.5.0] - 2026-10-06

### Upgrading from 5.4

What a user of 5.4.0-rc.1 (or of 5.3.0, the last stable) meets after upgrading. Items marked *since 5.5.0-rc.1* already reached the 5.5.0 release candidates; everything else is new in this release.

1. **Only declared workspaces exist, and installing declares none.** `gaia install`, the plugin's first session and `gaia scan` no longer create a workspace, and install no longer scans. Declare each workspace once, then index it: `gaia workspace declare <name> <path>`, then `gaia scan --workspace <name> <path>`. A folder resolves to the declared root nearest above it; outside every declared root, the session start, `gaia install`, `gaia workspace current` and `gaia worktree create` say so and name the declare command, and `gaia scan` refuses an undeclared name. A workspace an earlier version recorded with no declared root is a phantom: `gaia workspace curate --dry-run` lists what it would hide or retire.
2. **Projects are recognised by their remote.** A project's identity is its normalized `origin` remote, then its git common dir, then its path; a second clone of the same remote is recorded as a copy of the existing project, not a new one. A group is the full folder path between the workspace root and the repository, at any depth. Migration v63 -> v64 recomputes existing identities and folds colliding clones into copies, keeping their memory attached; project names and groups listed by `gaia context project` may change.
3. **`gaia schedule` is gone; recurring work is a reminder or a routine.** Nothing runs unattended any more: no cron entries, no headless runs. `gaia notifications add --kind reminder --at <local time>` or `--kind routine --cron '<expr>' | --every <dur>` records it, and it comes due the next time Gaia is used after its time (session start and the per-prompt counter). Migration v62 -> v63 turns each enabled scheduled task into one due routine pointing at the skill of the same name. The `scheduled-task` skill is replaced by `reminders`. An `--at` without a date is refused; run `gaia now` first.
4. **Curated memory is append-only.** `gaia memory edit` is retired (it exits 1 with `verb_retired`). A changed agreement is a new row linked to the old one with `gaia memory link <new> <old> --kind=supersedes`. `gaia memory add` over an existing name is refused with `name_exists`; `add --replace` is the one in-place rewrite left and asks for a signature from every caller, as does `memory link --delete`. New `type=user` rows live in a workspace-less `_gaia_user` scope and are read from every workspace; existing user rows are not moved.
5. **Package runners ask for a signature unless the code comes from the project.** `npx`, `bunx`, `bun x`, `npm exec`/`npm x`, `pnpm exec` and `bun exec` run free only for an explicit local path or a package installed under the project's `node_modules`, with no option that can change which copy runs; a pinned version, an uninstalled name or a GitHub shorthand is signed. `pnpm dlx`, `pnpx`, `yarn dlx`, `pipx run`, `uvx` and `uv tool run` always fetch, so they are signed for anything but a local path. `uv run` is signed with a non-local `--with`, inline PEP 723 dependencies or an option outside its safe set. Initializers (`npm init <x>`, `npm create`, `yarn`/`pnpm`/`bun create`) are signed, every spelling of install (`npm i`, `npm add`, `bun add`, bare `yarn`) is signed like `npm install`, and `bun`/`pnpm`/`yarn run` are judged by the `package.json` script body, `pre`/`post` scripts included. Expect signatures where these ran free in 5.4.
6. **Approval questions have a new format** *(since 5.5.0-rc.1)*. Each command of a signature is its own one-line question, opened by `[ GAIA-SECURITY ]`, at most four per signature. The orchestrator only opens what `gaia approvals question <approval_id>` prints, in AskUserQuestion on Claude Code or `question` on OpenCode; Details re-asks with `gaia approvals question --details` and shows what the command does, its impact, its verification and how to undo it. Approve on every question approves the signature; Reject on any one rejects it. On OpenCode only the orchestrator opens signature questions.
7. **Signed sets carry more, and seal their files.** `gaia approvals request-set` requires `--verification` and `--shared-state`, accepts scripts and pipelines, and seals the sha256 of every file a command runs or reads; a sealed file that changes before the run needs a new signature.
8. **A specialist's shell wrapper is refused.** A subagent's `bash -c`, `sh -c` (any sh-family shell) or `eval` is denied with no `approval_id` and a message naming the correct form: run the command directly, or commit a script file. The orchestrator keeps its ask dialog.
9. **Secret-bearing read output is redacted.** `kubectl get`/`describe` of Secrets, Deployments and ConfigMaps, `vault`/`bao` reads and recursive `grep`/`rg`/`git grep` run under a runner that redacts stdout and stderr; a T3 command carrying a credential in clear is refused before any approval is recorded.
10. **The install channel is explicit.** `gaia install` and `gaia dev` fail without `--channel`, and the npm package and the Claude Code plugin refuse each other in one install folder (see Added). `gaia install` records what it writes in `.claude/gaia-manifest.json`, `gaia update` re-wires the recorded channels, and the `~/.local/bin` launcher is written only with `--path`.
11. **Database upgrades go through `gaia migrate`.** `GAIA_MIGRATION_CONSENT=v{N-1}_to_v{N}` no longer exists: a chain that reaches existing rows stops and names `gaia migrate apply --consent-chain vA..vB`, which consents to that whole chain once (`gaia migrate plan` shows it). Every apply backs the database up to `<database dir>/backups/` and runs the chain in one transaction; the plugin migrates at SessionStart. A database newer than the code is never moved down, and writes to it are refused, reads kept, once it is past the code's compatibility window.
12. **Uninstall reverts a manifest.** Run `gaia uninstall` before `npm uninstall` or `claude plugin uninstall`: it puts back every file, link and settings key the manifest records and keeps what Gaia did not write. npm 7 and later do not run a package's `preuninstall`.
13. **Hooks start through a launcher.** Every registered hook command is now `sh "<root>/hooks/launch.sh" "<root>/hooks/<entry>.py"`, which runs the first of `python3`, `python` or `py -3` that is Python 3, so `sh` must be on `PATH`. Each install folder re-renders the command on its next install (npm) or session (plugin).
14. **The orchestrator identity is settled at install.** Installing makes `gaia-orchestrator` the host's default agent. `gaia install` checks the package: it refuses to wire one whose `agents/gaia-orchestrator.md` is missing or does not declare `name: gaia-orchestrator` (`verify_orchestrator_artifact` in `bin/cli/_install_helpers.py`). `gaia dev --channel plugin` checks the packed plugin tree: it refuses one that fails the same agent check or whose root `settings.json` does not set `agent` to `gaia-orchestrator` (`bin/cli/_dev_plugin.py`). No session or prompt is refused per session on identity grounds.
15. **The session opens with a new block.** SessionStart (now also on `/clear` and fork) leads with `## Projects`, `## Environment` (machine, install, folder, `gaia` CLI path, data home, recurring work due), `## The user` and `## User preferences`, plus a `## Database schema` block when the database and the code disagree.

### Added

- **Token usage ledger and brief history (schema v58).** `token_usage` keeps one row per API message, keyed by `(session_id, message_id)`, so re-ingesting a transcript adds nothing; plan, brief and workspace binding is resolved at read time through `agent_contract_handoffs.harness_agent_id`. `gaia usage ingest` (a gaia-operator write, outside the orchestrator's lane) loads Claude Code transcripts under `~/.claude/projects`, main thread and subagents, and is idempotent; hooks do not ingest new transcripts on their own yet. `gaia usage show --plan N | --session ID` (orchestrator READ lane) reports tokens per session and per agent type, and for a plan splits them into bound, unbound and main. `brief_events` triggers record every change to briefs, acceptance criteria, decisions and plan versions as it happens, with before/after for AC edits; `gaia brief history <slug>` reads them. The migration reconstructs what existing rows still prove and marks it `source='reconstructed'`. `gaia metrics` still sums `episodes`.
- **Declared workspaces.** `gaia workspace declare <name> <path> [--dry-run]` and `gaia workspace list`; `gaia workspace current` answers the nearest declared root above the folder. A name or root already declared is never rebound.
- **`gaia workspace retire <source> --into <target>`** re-keys what a workspace owns (projects, briefs and plans, context contracts, integrations, notifications, memory and its links) into another without rewriting history: an alias (schema v60) keeps the source's episodes, events and contract rows readable under the target. It backs the database up and writes an undo ledger first; `--undo <ledger>` reverts it, `--dry-run` reports per table. T3.
- **`gaia workspace curate [--into NAME=TARGET] [--on-conflict keep-target] [--dry-run] [--yes]`** hides phantom workspaces that own nothing, retires the ones that do into their owner, drops stale retire aliases and worktree/copy facets whose folder is gone, in one transaction after one backup; a retire that collides is listed as REFUSED and the rest applies. T3. `gaia doctor` gains a workspace-registry check and a project-copies warning.
- **`gaia project move <project> --into <workspace> [--from <workspace>] [--dry-run]`** moves a project, its briefs and its profile, declared workflow included, into another declared workspace in one transaction; memory is read by project from every workspace and is not copied. Schema v65 adds `briefs.project`, written by `gaia brief new --project`; `gaia brief set-project <brief> <project>` tags an existing brief (`--force` retags, `--clear` clears).
- **`gaia migrate plan | apply [--consent-chain vA..vB] [--db PATH]`** is the one path between schema versions, used by `gaia install`, `gaia update`, `gaia dev` and the plugin's SessionStart. Each seal records `min_code_version` (schema v59), so an older Gaia keeps writing to a newer database inside the compatibility window and is refused past it.
- **Reminders and routines (schema v62).** `gaia notifications add --kind reminder|routine` with `--at`, `--cron` or `--every` and an optional `--skill`, `--memory` or `--project` pointer; new `snooze` and `cancel` verbs and `list --upcoming`. A reminder is global unless `--workspace` is given, and global rows are now visible to every workspace-scoped read. Skill `reminders` teaches it.
- **Install manifest.** `gaia install` records every file, link and settings key it writes in `.claude/gaia-manifest.json` and derives the pre-Gaia baseline, so a reinstall keeps the original state; `gaia uninstall` reverts it exactly, also removes what the package manager and `gaia dev` left (the package and its `.bin` shim, Gaia's `package.json`/`package-lock.json` lines, cached tarballs), and lists with a reason what it leaves. The plugin's sessions record their writes in the same manifest.
- **`gaia dev --channel npm|plugin|opencode|all`.** The plugin channel serves a branch as a local `gaia-dev` marketplace at local scope, applied with `/reload-plugins`; `gaia uninstall --channel plugin` takes it back.
- **The dispatch kernel carries the project's declared workflow.** A `project_identity` entry may declare a `workflow` (integration, target branch, channel); the kernel renders it under `project:`. `gaia memory get-relevant --initiative <k> --sections anchor` returns a project's standing notes with bodies from every workspace.
- **`GAIA_CLI_ALIASES`** declares a wrapper (`mywrapper=gh`); a command through it is classified both as written and as the wrapped CLI, the stricter verdict standing, permanent blocks included.
- Skill `dispatch`, for the orchestrator's dispatch of a turn that writes to a repository, runs beside others or carries acceptance.
- **Gaia sees the machine's time.** `gaia now` prints the local time, UTC offset and zone name (`--json` adds the UTC instant) and opens no database, not even the first-use bootstrap; it is in the orchestrator's READ lane in both hosts. Reminders keep an absolute `--at` only: `notifications add`, `snooze`, `list` and `show` each print a `now:` line, an `--at` without a date is refused with the current time and a pointer to `gaia now`, and `list`/`show --json` carry `due_local` and `now_local`. The birth block's Environment names the local zone and `gaia now`, never a time, and the orchestrator's denial of a non-gaia binary names what to run instead: `gaia now` for `date`/`timedatectl`, a specialist's evidence for `gh`/`glab`/`bb`, the `gaia --help` lanes for anything else.
- **OpenCode runs Claude Code's session lifecycle.** `opencode/plugin.ts` forwards the host's events to `opencode/bridge.py`, and `hooks/adapters/opencode.py` maps them onto the same cores Claude Code's hooks call (`_EVENT_TYPES`). A main session's first user message (`chat.message`) runs the start maintenance (session registry, approvals, backups, drafts, worktrees) and attaches the birth block -- alarms, `## Projects`, `## Environment` with the `gaia CLI:` path, the user's standing notes -- recording the injected memory rows as Claude Code does. Every main-session message, the first included, is also forwarded as `chat.prompt`, which refreshes the session heartbeat and carries the due-notifications line, so OpenCode main sessions count as live for orphaned approvals and worktree reclaim. A dispatched specialist gets the dispatch kernel prepended to its Task prompt plus a `# Your skills` block naming the skills its definition declares, which it loads with the `skill` tool because OpenCode preloads none; the orchestrator gets the contract summary back and the specialist the session-events digest. A child's turn closes through the same SubagentStop gate on `session.idle` / `session.error`, and compaction re-injects the kernel (child) or the post-compaction refresh (main session). Claude Code's TaskCompleted hook, a logging passthrough, has no OpenCode counterpart. Measured on OpenCode 1.18.32; no minimum OpenCode version is declared or checked.
- **Explicit install channels.** `gaia install`, `gaia dev` and `gaia uninstall` take `--channel npm|plugin|opencode` (`gaia install` takes `npm|opencode`); there is no default and no `all`, and a missing channel fails listing them. The npm package and the Claude Code plugin refuse each other in one workspace, naming the command that removes the other; OpenCode joins either and is removed on its own with `gaia uninstall --channel opencode`. `gaia update` re-wires every channel `gaia install` recorded in `.claude/gaia-manifest.json` (npm, OpenCode); the plugin updates through `claude plugin update`. `gaia install --channel opencode` prints, and `gaia doctor` names without failing, the `OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true` line OpenCode 1.18.32 needs in its environment to run subagents in the background.

### Changed

- **Package runners are classified by where their code comes from** (`_check_prefix_runner`, `_RUNNER_CODE_ORIGIN` in `hooks/modules/security/mutative_verbs.py`): a runner is free only when the whole command fits the shape that provably runs the project's code; see Upgrading item 5. A package tool run under a leading `npm_config_*`, `UV_*`, `PIP_*`, `PNPM_*`, `YARN_*` or `BUN_*` assignment is signed, frozen-lockfile installs (`npm ci`, `--frozen-lockfile`, `--immutable`) are judged by the project's install lifecycle scripts, and `npm cit` is a frozen install that also classifies the `test` script.
- **Curated memory is append-only** in the store writer, checkpoint included; by-name verbs act only on the named row, and links and appends never touch a deleted row. A `type=user` row written without `--class` is born `anchor`, so it reaches the birth block and every dispatch kernel. `gaia memory conflicts` reads the curated rows in `gaia.db` instead of `.md` files under `~/.claude`.
- **Workspace resolution** goes through one resolver: the declared root nearest above the folder, or none. `gaia scan` walks a declared workspace at any depth (dot-folders included, tool folders and symlinked folders not), keeps the full group path, leaves repositories of a nested declared workspace to it, moves a project recorded under another workspace into its nearest declared owner, and no longer writes `workspaces.root_path`.
- **The session birth block** is built in the host-neutral core (`session_manifest.build_session_context`) and shared by both hosts; the dispatch kernel renders the user's standing rows through the same renderer. SessionStart fires on `startup|resume|clear|compact|fork`.
- **Hooks launch through `hooks/launch.sh`**, and hook caches that lived under a fixed `/tmp` moved into the data home (`gaia paths`), so they follow `GAIA_DATA_DIR` and exist on Windows. Logs, session state and the init marker share that one data home on every channel.
- **The orchestrator identity is ensured at install**: install makes `gaia-orchestrator` the default agent and refuses a tree whose `agents/gaia-orchestrator.md` does not declare that name. `gaia doctor`'s Identity check reports the configuration verdict.
- **The npm package and the plugin channel write hooks through one writer each**, the plugin and OpenCode channels coexist in one install folder and uninstall apart, and `gaia doctor` judges hooks and schema by the active channel. A new package version re-runs the plugin's permission and routing seeds at SessionStart.
- **OpenCode**: a dispatched child gets Claude Code's full kernel (`# Your Contract`, `# Your CLI`, the user's rows, `# Your skills`), also after compaction; `apply_patch` deletes and moves are refused naming the `rm`/`mv` to run instead.
- **Approvals**: a subagent's shell wrapper is refused with the correct form; secret-bearing read output is redacted before the host sees it; a large or compiled program is pinned by stat and Details shows the unsigned steps of a signed pipeline.
- **Release**: a stable version publishes only from `main`; `publish.yml` requires a green `CI verdict` for the tagged tree and publishes through npm trusted publishing (OIDC). `gaia release check` inspects the packed OpenCode surface.
- **A release is signed as one command, from any worktree.** `gaia release check` and `gaia release publish` take `--gh <program>` (default `gh`); every `gh` call they make -- the push-permission preflight, the CI-verdict lookup and `gh release create` -- runs through that program in the repository, so `gaia release publish <version> --gh ghx` lets a wrapper pick the account for its own process only. The documented `GH_TOKEN="$(gh auth token --user ...)"` prefix is gone: the approval validator refuses it as a chain. The push is `git push --atomic origin HEAD:refs/heads/<branch> refs/tags/v<version>`, never forced, replacing a bare `git push --follow-tags`; the branch is `--branch`, else the current branch's upstream, else the one origin branch whose tip is HEAD, and a stable passes only when that target is `main`. The permission check now blocks on a missing `--gh` program, an account it cannot resolve or an unauthenticated `gh`; only network failures stay non-blocking.
- **diagram-builder** is rewritten around phases A-F with one property reference, `toolbox.md`, checked against the engine by `tests/skills/test_diagram_builder_toolbox.py`; the seed takes the v8 deck's check and video pipeline (Chatterbox voice by default, Kokoro as an option, a 480p quality, per-page loudness normalization, `--pages` scoping). A diagram is accepted on its build, model, census and contrast checks; no agent or skill asks for it to be opened in a browser.

### Removed

- `gaia schedule`, the scheduler package with its cron backend, the headless wrapper and the session-start schedule, suspension and reconciliation blocks. The four scheduler tables stay in the schema, unused and marked retired.
- Skill `scheduled-task` (replaced by `reminders`).
- `gaia memory edit`.
- `GAIA_MIGRATION_CONSENT`, replaced by `gaia migrate apply --consent-chain vA..vB`.
- diagram-builder's `conversation.md`, `review.md`, `look.md`, `reference.md` and `GLOSSARY.md`; their content moved into the phases, `toolbox.md`, `build.md` and `video.md`.

### Fixed

- **Session-start snapshots are kept.** Retention sorted every `*.db.gz` across prefixes, so a new `sessionstart-*` snapshot could be pruned the moment it was written, and an old snapshot of another prefix held the 24 h throttle open. `gaia/paths/snapshot.py` now keeps the newest 5 snapshots of each prefix and ages only that prefix's newest.
- **Commands quoted as data no longer ask for consent**: `git grep` with a mutative word as its pattern, a Gaia CLI value or data heredoc naming a mutation, `claude plugin <verb> --help`. Quoted argument text and heredoc bodies are read the way bash reads them, and an interpreter heredoc is judged by the program it runs.
- `gaia uninstall` removes or names everything an install left, including the `gaia dev --channel plugin` registration, and keeps the user's files.
- `gaia contract view --harness-id` resolves to the latest link of a resume chain and names the expected id when none matches.
- SubagentStop applies `update_contracts` in the dispatch workspace and surfaces refusals.
- The session banner omits the global workspace and shows the `gaia` CLI that is running.
- `gaia workspace retire` releases the source root, and a scan keeps a project's declared workflow across promotion.
- **A stale gate no longer reads as passing, and one task's turns are one query away.** `gaia task gate list` printed only `status=pass` for a gate whose verdict had gone stale, so a task looked green while it could not close; its text now appends `stale since <ts> (<reason>)` and `fail_cause`. `gaia task show` lists the task's gates with that mark, a `VERDICT:` line from `gaia.state.task_closure.derive_gate_verdict` naming each blocking gate (worded as the gate verdict only, since `set-status done` also weighs who closes), and the `gaia contract list --plan-task <id>` pointer; `--json` carries `gates`, `gates_pass` and `blockers`, and `--id <tasks.id>` addresses a task without its brief and order. `gaia contract list` gains `--plan-task` (resumed rows included through their `continues_handoff_id` chain) and `--brief` (resolved through the brief's plan tasks, since `brief_id` is not stamped on dispatch rows), and `--since`/`--until` now take the shared `parse_when` grammar (`24h`, `7d`, dates) and filter in SQL before `--limit`, which previously let `--until` return nothing past the newest 20 rows. The dispatch and agent-response skills now have the pushing specialist return the CI table with the SHA it covers, and the orchestrator compare that SHA with the PR head, instead of running `gh pr checks` itself.
- **Plugin-prefixed agent names are recognised in every identity check (#40).** Claude Code renames every agent a plugin ships to `<plugin>:<name>`, so under the plugin install of 5.5.0-rc.1 the orchestrator arrived as `gaia:gaia-orchestrator` and was refused its own CLI as if it were a specialist started on its own, the operator was refused curated-memory writes, and the SubagentStop gate skipped the contract check on every Gaia agent. `gaia/agent_identity.py::canonical_agent_name` now strips Gaia's own `gaia:` namespace, and nothing else, at each point a name enters Gaia: hook payloads, dispatches, and the CLI process's dispatch identity. A foreign prefix such as `other:gaia-orchestrator` is left unchanged and refused everywhere.

## [5.4.0-rc.1] - 2026-08-18

### Added

- **OpenCode host adapter**: Gaia agents can now run on OpenCode alongside Claude Code. `gaia install`/`gaia update` register a packaged `opencode/plugin.ts`, symlink Gaia's canonical `skills/` into `.opencode/skills/` (never copied), and derive `opencode.json` agent entries from the same Markdown agent sources Claude Code reads, translating each agent's `tools`/`disallowedTools`/`skills` frontmatter into OpenCode's `permission` map (`bin/cli/_install_helpers.py::_opencode_agents`/`_opencode_frontmatter_permissions`).
- **Plan-first `COMMAND_SET`**: `gaia approvals request-set --command ...` requests a set of T3 commands before any of them runs. `gaia/approvals/command_set.py` refuses shell composition, protected paths, interactive programs and non-mutative or permanently blocked commands before an approval row is minted, and fingerprints each command; the hook runs only the exact next command whose fingerprint matches (`reserve_plan_command` in `gaia/store/writer.py`). A compound Bash chain no longer discovers a set by running: it is requested plan-first.

### Removed

- **`memory_deliberate_capture_v50` (schema v51).** `scripts/migrations/v50_to_v51.sql` drops the table `v49_to_v50.sql` created, and the declaration is removed from `gaia/store/schema.sql` in the same commit -- load-bearing, because bootstrap replays `schema.sql` unconditionally before the migration loop, so a surviving `CREATE TABLE IF NOT EXISTS` would resurrect the table empty on the next arbitrary CLI call. The table was the only surviving record of the deliberate-read axis as it stood before v50 zeroed it (the source columns are already at zero), so the drop is irreversible by construction: on the live corpus it discards 1124 captured rows, of which 1030 (91.6%) are the residue of a two-minute verification sweep and 94 carry two or more genuine reads. Because `DROP TABLE` classifies as row-reaching, the file is refused on any database where the table holds rows until `GAIA_MIGRATION_CONSENT=v50_to_v51` names it; a fresh install walks `v49_to_v50` -> `v50_to_v51` unattended and lands in the v51 shape with nothing lost.

### Fixed

- **A migration that reaches user DATA is no longer applied unattended.** Section 3c of `scripts/bootstrap_database.py` applied every pending file in `scripts/migrations/` on any invocation that bootstraps, with no classification of what the file did. That was harmless while migrations only added structure; `v49_to_v50.sql` was the first that also rewrote rows, and committing it was enough for the next arbitrary CLI call to capture and zero the deliberate-read counter on 1359 live curated memory rows before anyone was asked. The new `scripts/migration_guard.py` classifies each pending file before it runs, and **the classification depends on nothing an author has to declare**: the verb comes from the migration's own SQL (`UPDATE`, `DELETE`, `DROP TABLE`, `ALTER TABLE ... DROP/RENAME`, `INSERT OR REPLACE`, or any statement the guard does not recognise -- silence is gated, never assumed structural) and the rows at risk come from a census of the target database taken in Section 1.4, before schema.sql and before any migration. A file is refused only where those meet. Because the census predates everything this run creates, a fresh install or a throwaway test database reports zero everywhere and applies the whole chain alone -- no flag to set and no branch to skip. A refusal names the statement, the table, the row count, the untouched ledger version, and the way through: `GAIA_MIGRATION_CONSENT=v{N-1}_to_v{N}`, which approves that one file and nothing shipped after it. `gaia update` now spills bootstrap stderr on failure so the refusal is not swallowed, and the `gaia doctor` remediation hint that pointed at the ungated `bootstrap_database.sh` now points at `gaia install`. Pinned by `tests/cli/test_migration_consent_gate.py`, including a test that no file currently in `scripts/migrations/` produces an unrecognised statement.
- `_opencode_frontmatter_permissions` (`bin/cli/_install_helpers.py`) no longer denies the skill-permission wildcard and allow-lists only an agent's frontmatter `skills:` names. On Claude Code that list means PRELOAD ONLY -- an agent can invoke any installed skill regardless of what is listed (code.claude.com/docs/en/sub-agents.md). On OpenCode, `skill` permission is real access control, and `deny` hides a skill from the tool's listing (opencode.ai/docs/skills). The old translation carried the Claude Code preload list over as an OpenCode allow-list, so any skill loaded on demand rather than preloaded -- including `agent-protocol`'s own branch-routed skills (`agent-contract-handoff`, `subagent-request-approval`, `execution`), absent from every agent's frontmatter -- was invisible and unreachable on OpenCode, breaking Gaia's own on-demand routing there. The wildcard now allows unconditionally (`{"*": "allow"}`), matching Claude Code's reachability.

## [5.3.0] - 2026-07-27

## [5.3.0-rc.1] - 2026-07-27

## [5.2.0] - 2026-07-21

### Added

- **Windows compatibility**: Gaia now installs and runs on Windows. `hooks/modules/core/filelock.py` adds a cross-platform `exclusive_file_lock` (msvcrt on Windows, fcntl on POSIX) and replaces the POSIX-only `import fcntl` in `session_context_writer.py` that crashed every hook on Windows. `scripts/bootstrap_database.py` is a section-by-section parity port of `bootstrap_database.sh` that bootstraps `gaia.db` through Python's stdlib `sqlite3` module -- no `sqlite3` CLI and no `bash` on PATH required; `bin/gaia`, `gaia install`, and `gaia update` now invoke it via `sys.executable` (the `.sh` is retained as the shell/test reference, and the canonical schema source stays `gaia/store/schema.sql`). `bin/cli/_install_helpers.py` writes forward-slash (`.as_posix()`) hook paths into `settings.local.json` -- fixing the `re.sub` bad-escape on Windows backslashes -- and falls back from `symlink_to` to a version-stamped real copy (`.gaia-symlink-fallback.json`) on hosts without the symlink privilege, refreshing the copy on reinstall when the stamp drifts. It also fixes a pre-existing install defect where `settings.local.json` was written with empty deny rules: the `plugin_setup` import now runs with `hooks/` on `sys.path` via the runtime `modules.core.plugin_setup` form, so the full `_DENY_RULES` set is merged. `bin/cli/doctor.py` gains a symlink/copy freshness check and a hooks-importable check. A `windows-compat` CI job on `windows-latest` (`.github/workflows/ci.yml`) drives `tests/ci/windows_smoke.py` (import-every-hook, `gaia doctor --json` red-check parse, runtime post_tool_use / T3-grant / FTS5 smoke). The `npm pack` tarball reference is pinned to `${npm_package_version}` (the `*.tgz` glob does not expand on Windows), and CI test scripts run under `pytest-xdist` (`-n auto`).

### Changed

- `GAIA_SOURCE_ROOT` removed: no Gaia product command is env-var-dependent anymore. `resolve_source_root` (`gaia release check`/`publish`) now resolves the SOURCE checkout only via the executing copy or its git worktree root -- tier 2/3 of the old three-tier lookup; the env-override tier is gone, with no escape hatch. `gaia dev` now fails loud at its entrypoint when the copy it is physically loaded from is not a real source checkout (no `build/gaia.manifest.json` + `tests/`), instead of suggesting `export GAIA_SOURCE_ROOT=...`; it points the caller at `python3 <checkout>/bin/gaia dev` instead. `gaia doctor`'s install-provenance check no longer compares installed-vs-source mtimes (which needed `GAIA_SOURCE_ROOT` to locate source outside a git repo) -- it now only verifies a local (`file:`) install's `node_modules/@jaguilar87/gaia` resolves, self-sufficiently from the workspace's own `package.json`. Losing the "install is STALE vs source" nudge is an accepted trade-off for a fully self-sufficient product surface.

### Removed

- `GAIA_SOURCE_ROOT` environment variable, and `doctor`'s freshness check (`_newest_source_mtime`) that depended on it.
- `metadata:` block (`user-invocable`, `type`) from every skill's SKILL.md frontmatter (all 34 skills under `skills/`). The block was inert -- no consumer in build, `doctor`, tests, or `skill-creation` ever read it -- so removing it drops dead schema rather than changing behavior. Frontmatter now carries only `name` + `description`. `skills/README.md` is reconciled: the SKILL.md format example no longer shows the block, and prose that described a skill as directly invocable via the Skill tool now says so in plain language instead of citing the retired `user-invocable` field.

### Fixed

- Schema v33 (workspace FK cascade): four audit-trail tables (`memory_history`, `agent_contract_handoffs`, `project_context_contracts_history`, `project_history`) referenced `workspaces(name)` without `ON DELETE CASCADE`, so `gaia context prune-workspaces` could fail on an FK violation and roll back the whole prune when a phantom workspace still carried residual audit rows. Added `ON DELETE CASCADE` to those four FKs, bumped `EXPECTED_SCHEMA_VERSION` to 33 (refreshed `schema.checksum`), and added the forward migration `scripts/migrations/v32_to_v33.sql` (table rebuild with `PRAGMA legacy_alter_table=ON`, since SQLite cannot alter a FK in place).
- `gaia context prune-workspaces --yes` is now correctly classified T3 (state-mutating): it hard-deletes `workspaces` rows, but the `context` group carried no mutative verb and classified read-only by elimination. Only the destructive subcommand is anchored (`COMMAND_SUBCOMMAND_MUTATIVE_UPGRADES[("gaia","context")]`); other `context` subcommands stay read-only. Separately, the Step 5 ALWAYS-dangerous flag scan now runs before the read-only-verb early return, so `git fetch --prune` (a read-only verb with a destructive flag) escalates to T3 instead of being skipped.
- SubagentStop M4 fence footgun: a turn that built its contract via the `gaia contract` CLI and ran `gaia contract finalize` (valid terminal row) but forgot to echo the fenced `agent_contract_handoff` in its response text was hard-rejected by the full-verdict gate. `adapt_subagent_stop` now reconstructs the envelope from the agent's own finalized draft when the fence is missing, so the gate parses the completed contract; non-fatal (falls back to the unchanged gate when no finalized row exists). The minted-agent-id resolver was factored into a shared `resolve_minted_agent_id` reused by the backstop, truncation salvage, and this path.

## [5.2.0-rc.5] - 2026-07-20

## [5.2.0-rc.4] - 2026-07-20

## [5.2.0-rc.3] - 2026-07-17

## [5.2.0-rc.2] - 2026-07-17

## [5.2.0-rc.1] - 2026-07-17

## [5.1.3] - 2026-07-07

### Changed

- `gaia dev` now prints an explicit restart notice on success (both modes), since the Claude Code harness pins hook commands at session start and does not hot-reload -- an open session keeps running the OLD hooks until restarted. It also prints a stateless `export GAIA_SOURCE_ROOT=<source>` suggestion (no sidecar, nothing persisted) for when the user wants `gaia doctor`/`release check` freshness from a workspace whose source lives outside a git repo.
- Docs: `gaia-release` skill consolidated -- documents that `gaia dev` is T3 and blocks for approval, runs no tests by design (the fast loop stays cheap), and prints the restart notice on success; documents that `release check`/`release publish` resolve the canonical source via `resolve_source_root` and fail loud when no source checkout is reachable; adds a troubleshooting entry for a T3 grant re-blocking on retry when the signing cwd differs from the retry cwd (use absolute paths).

## [5.1.2] - 2026-07-07

### Added

- `gaia doctor`: new install-provenance check that distinguishes a local working-tree install from an npm install, plus structural checks — component-naming (component name vs. its directory) and skill-cross-refs (dangling cross-references between skills).

### Changed

- `gaia dev` is now classified as T3 (state-mutating) and the `bin/gaia` dispatcher re-dispatches through the security classifier, giving launcher parity between the `gaia` launcher and `python3 <path>/bin/gaia` — the same command is classified identically no matter which entry point invokes it.
- `resolve_source_root`: `gaia release check` and `gaia release publish` now validate the canonical source tree rather than the installed copy under `.claude/`, so release validation no longer inspects a stale installed artifact.
- Docs: `security-tiers` and `gaia-release` updated for the new install flows.

### Fixed

- Dev-pack tarballs are now content-addressed, and stale-but-present symlinks are freshened/repointed on install. Previously a stale symlink left the installed copy diverged from source, so a local install was not reflected in the runtime; the install now repoints those symlinks so the running system matches the packed source.

### Removed

- `gaia release sync-local` subcommand, along with the workspace marker it relied on.

## [5.1.1] - 2026-07-06

### Changed

- Approval grants redesign: a grant is single-use and consumed at match (before the command executes), TTL cut from 60 to 5 minutes. Approving is now coupled to execution — approval triggers an automatic verbatim re-dispatch of the approved command instead of a separate resume step. `COMMAND_SET` batches simplified to the hook-minted path only (>= 2 T3 sub-commands blocked in one compound Bash call, content-derived `approval_id`, 5-minute TTL); the plan-first batch declaration flow and the `gaia approvals derive-id` CLI are retired — there is no agent-declared or CLI-derived batch id, only the one the hook mints from the blocked chain.

### Removed

- Cross-session surfacing of pending approvals: the SessionStart `[ACTIONABLE]` pending-approvals block and the per-turn pending feed are removed. Pending approvals (24h TTL, unchanged) no longer surface outside the turn that produced them.
- `consume_session_grants` mechanism, superseded by the consumed-at-match single-use grant model.

## [5.1.0] - 2026-07-03

## [5.1.0-rc.4] - 2026-07-03

## [5.1.0-rc.3] - 2026-07-03

## [5.1.0-rc.2] - 2026-07-02

## [5.1.0-rc.1] - 2026-07-02

## [5.0.11] - 2026-06-30

### Changed

- Host decoupling (#88): the core logic (T0–T3 classification, grants, validation, audit) is decoupled from Claude Code behind the adapter layer. What is host-specific lives in seams: `host_session`, `host_transcript`, `registry`/`get_adapter`, `request_consent`/`ConsentRequest`, `HostCapability`/degradation, `HostDistribution`. Supporting a new host of the hook-interception family means writing an adapter and declaring its capabilities, without touching the core.

### Added

- Terminal state `descoped` for acceptance criteria (deliberate descope, hard-terminal), plus `verify_brief` invariants (`closed_brief_nonterminal_ac`, `closed_brief_open_plan`) that keep brief, plan and AC coherent at close.

### Fixed

- Security core hardened to 100% killable (mutation testing) in `blocked_commands`, `mutative_verbs`, `tiers` and `approval_grants`. The equivalent-mutant skip file now matches by stable identity (`operator|position|occurrence`) instead of regenerated `job_ids`, which removes the silent zero exclusion ("false 100%") after every `cosmic-ray init`.
- Corrected the `brief close` help (verify is advisory, no state cascade).

## [5.0.10] - 2026-06-29

## [5.0.9] - 2026-06-25

### Changed

- Harness events now persist exclusively to the `harness_events` table in `~/.gaia/gaia.db`. `event_writer.py` writes through `gaia/store/writer.py::write_harness_event`; the legacy `events.jsonl` append path is retired. The SessionStart "Recent Events" block in `context_injector.py` reads from `harness_events` via `cross_surface_query` and is remapped to the reader's row shape (`surface, timestamp, type, agent, summary, raw`).

### Removed

- Legacy `gaia plans` CLI subcommand (`bin/cli/plans.py`) — superseded by the plan tables and `gaia plan`.
- One-shot migration tooling `tools/migration/migrate_04_harness_events.py` and `.sh` — the harness-events cutover is complete and the migration is no longer needed.

## [5.0.8] - 2026-06-24

## [5.0.7] - 2026-06-12

### Fixed

- `gaia doctor` now passes (rc=0) on a clean install: the `commands` symlink (a removed surface) was dropped from the symlink checks, and `memory_fts5_count` now reads the canonical gaia.db store instead of the legacy search.db — eliminating the two warnings that made a fresh install report "degraded" in 5.0.5/5.0.6.

### Changed

- Release pipeline: the sandbox validation harness is now a PRE-publish gate (runs against the packed tarball before `npm publish`), and the harness fails if `gaia doctor` returns rc>=1 — so a degraded build can no longer be published.

## [5.0.6] - 2026-06-12

### Fixed

- **`gaia doctor` no longer reports a freshly-installed workspace as "degraded"
  (rc=1)** — an empty project-context contracts table is now `info` (an advisory
  to run `gaia scan`) instead of `warning`, so a clean install passes doctor with
  rc=0. Fixes the post-publish sandbox-validation failure seen in 5.0.5.

## [5.0.5] - 2026-06-11

### Repository Hygiene, Python 3.11 Floor, v18 Schema Floor + Drift Guard, Release-Pipeline Hardening

Maintenance release focused on shrinking the surface area and hardening the release pipeline. Dead and redundant surfaces are removed, Python 3.9 support is dropped (minimum is now 3.11), the database migration history is collapsed to a v18 floor backed by a new build-time schema-drift guard, git-format rules are inlined into their single consumer, and several release-pipeline bugs that caused CI re-triggers and stale local installs are fixed.

#### Added

- **Schema-drift guard wired into pre-publish validation** — a new build/pre-publish
  check (`scripts/check_schema_drift.py` + a recorded fingerprint in
  `scripts/migrations/schema.checksum`, wired into pre-publish-validate **Step 5c**)
  fails the build if `gaia/store/schema.sql` changes without a matching schema version
  bump and migration. This makes silent schema drift impossible to ship: any edit to
  the schema must be accompanied by a version bump, or the gate stops the release.

#### Changed

- **Python minimum is now 3.11 (Python 3.9 dropped)** — `pyproject.toml`
  `requires-python`, the ruff target version, and the CI test matrix all move to 3.11
  as the floor. The dead `scripts/check-py39-compat.py` compatibility checker and its
  npm alias are removed along with the 3.9 support.

- **Database migration history collapsed to a v18 floor** — fresh installs now stamp
  schema **v18** directly instead of replaying the full migration chain. Databases below
  the v18 floor are rejected cleanly with guidance to recreate, rather than attempting an
  unsupported incremental upgrade. The per-step `vN_to_vN+1` migration SQL and their
  obsolete version-specific tests are removed.

- **Git commit-format rules inlined into their single consumer** — the commit-format
  rules previously in `config/git_standards.json` are inlined directly into
  `commit_validator.py` (its only reader), and the standalone config file is removed.
  Forbidden-footer enforcement is consolidated into `bash_validator` (the duplicate dead
  check is removed); runtime AI-attribution footer stripping continues to live in
  `bash_validator`. The git-conventions skill is updated to match.

- **Release pipeline hardened** — `publish.yml` now runs on Python 3.11 and appends
  `[skip ci]` to the dist commit-back, stopping the CI re-trigger / version-churn loop
  that re-ran the pipeline on every published dist commit. `gaia:install-local` now
  rebuilds plugins before packing so a local install can never carry a stale `dist/`.
  `ci.yml` drops the obsolete `settings.json` build assertions, and the gaia-release
  skill drift is corrected.

- **pytest tmp uses the default OS tmpdir** — the in-repo pytest `basetemp` that
  polluted the working tree (and broke scanner project-identity isolation) is removed;
  tests now use the default OS temporary directory. `config/README.md` is rewritten to
  match the actual directory contents.

#### Removed

- **Dead and redundant surfaces and artifacts** — removed `evidence/`, `docs/`,
  `git-hooks/` (the `commit-msg` sed copy, redundant ONLY for the in-Bash
  command-string path that `bash_validator` already strips; note the residual gap —
  footers on `-F <file>` bodies, plain-terminal, and IDE/editor commits are no longer
  backstopped by any layer), `tools/agentic-loop/`, `tools/review/`, `logs/`, the `commands/`
  slash-command surface (including `/gaia`), the `templates/` managed-settings surface,
  and `config/crons-schema.md`. These were either unused, duplicated by an active code
  path, or superseded surfaces with no remaining consumer.

## [5.0.4] - 2026-06-06

### COMMAND_SET Batch Approval, Consent-Reducing Approval Verbs, Contract Advisory Field, Version Source Sync

Patch release superseding 5.0.3 (which was never published to npm due to a pyproject.toml version drift that failed pre-publish validation). This release adds the version source sync fix on top of all 5.0.3 changes: COMMAND_SET batch-approval wired end-to-end, consent-reducing approval verbs reclassified out of T3, advisory contract field added, redundant `gitops_validator` removed, and all version sources (package.json, pyproject.toml, .claude-plugin/plugin.json, .claude-plugin/marketplace.json, CHANGELOG.md) aligned. Full suite green (4555 passed).

#### Added

- **COMMAND_SET batch approval, end-to-end** — a payload carrying a `command_set`
  of more than one mutative command now activates into ONE `COMMAND_SET` grant
  covering the whole batch instead of being degraded to a single command. The
  create side (`activate_db_pending_by_prefix` Step 3b in `approval_grants.py`,
  fed by `_intake_command_set_pending` in `handoff_persister.py` and persisted via
  `gaia/store/writer.py`) was previously orphaned; it is now wired to the
  byte-for-byte consume path in `bash_validator`. The batch is consumed
  item-by-item under a single consent.

- **Advisory `user_facing_summary` field on the agent contract** — an additive,
  optional field in the `agent_contract_handoff` envelope (`contract_validator.py`,
  `response_contract.py`) carrying a human-readable summary for the orchestrator to
  surface. Purely additive; absence does not affect validation.

#### Changed

- **Consent-reducing approval verbs are no longer T3** — `gaia approvals
  revoke|reject|reject-all|clean` only revoke or discard grants Gaia itself issued
  (they reduce capability, never reach remote state), so they are reclassified out
  of T3 via `CONSENT_REDUCING_SUBCOMMAND_EXCEPTIONS` in `mutative_verbs.py`. `gaia
  approvals approve` *grants* capability and remains T3.

- **`gaia approvals revoke` unified with auto-detect** — `revoke` now auto-detects
  a pending approval (pending → grant) and the separate `revoke-v2` command was
  removed. Behavior is otherwise unchanged.

- **Plan-first heuristic** — COMMAND_SET is now treated as a judgment call, not a
  default, when deciding how to present batched mutative work.

#### Fixed

- **Guard empty/None `transcript_path`** — `transcript_reader.py` now guards against
  an empty or `None` transcript path instead of failing downstream during nonce
  extraction.

- **Harden AI-attribution footer stripping** — the attribution-footer stripping in
  `bash_validator.py` is hardened against additional footer shapes.

#### Removed

- **Redundant `gitops_validator`** — `hooks/modules/security/gitops_validator.py` and
  its test are removed; its responsibilities are covered by the unified bash
  validation path. All references (security `__init__`, `bash_validator` import/call,
  simulator extractor, surface-routing config, architecture docs, and skill/README
  references) are cleaned up.

## [5.0.2] - 2026-06-03

### Approval-Flow Hardening, mkdir Reclassification, Jira Skill

Patch release accumulating security and approval-flow fixes, one new skill, and a quality-of-life exemption for Gaia's own planning bookkeeping commands. All 4575 tests pass on a clean install.

#### Fixed

- **Stop double-approval on re-dispatched T3 grants** — a T3 command that was
  re-dispatched after approval could be blocked a second time with a fresh nonce,
  forcing the user to approve the same operation twice. Two gaps caused the grant miss:
  `command_semantics` was not normalizing output-redirect tokens out of the semantic
  signature (causing the retry signature to drift from the approved one), and
  `bash_validator._find_pending_in_db` was matching too narrowly and minting a new
  nonce instead of reusing the granted one. Both gaps are closed; a regression test
  reproduces the redirect-normalization grant miss.

- **Flag-classifier grants + cross-session grant matching** — the flag-classifier
  branch in `bash_validator` was never consulting approval grants, so curl-family T3
  commands that had been approved were blocked again on retry. `check_db_semantic_grant`
  is now session-agnostic (session is audit-only); `_find_pending_in_db` accepts
  `all_sessions=True`; grant insert is fingerprint-idempotent so cross-session
  block→approve→retry converges. `matches_approval_signature` derives identity from
  `analyze_command` only; `_normalize_flag_token` binds long `--flag=value` tokens to
  fix a critical over-match. Grant TTL raised from 5 to 60 minutes
  (`APPROVAL_GRANT_TTL_MINUTES`), kept distinct from the 1440-minute pending TTL.

- **Unify T3 decision across bash validator classifiers** — mutative-verb,
  `file_to_exec` composition, and flag-mutation classifiers now all route through a
  single `decide_t3_outcome()` keyed on `has_orchestrator_above` (is_subagent AND
  is_ops_mode). `file_to_exec` and curl flag-mutations no longer hardcode the native
  CC approval dialog; in ops+subagent mode they produce `deny+approval_id` like
  mutative verbs, keeping them inside the Gaia approval/audit trail. Local workspace
  data files (`.json`/`.yaml`/`.csv`/`.txt`) are degraded to ALLOW for the
  `file_to_exec` composition; network/decode→exec pipelines still BLOCK.

- **`mkdir` reclassified as T0 for non-sensitive working-tree paths** — `mkdir` on
  relative, home-relative, or absolute non-system paths is non-destructive and
  idempotent with `-p`; it no longer triggers T3. `mkdir` targeting kernel
  pseudo-filesystems or privileged OS directories (`/dev`, `/sys`, `/proc`, `/etc`,
  `/boot`, `/usr`, `/bin`, `/sbin`, `/lib`, `/lib64`, `/root`) retains T3. Scratch
  space (`/tmp`, `/run`) is excluded — ephemeral, world-writable by design. Adds
  `MKDIR_SENSITIVE_PATH_PREFIXES` (11 prefixes) and `_mkdir_targets_sensitive_path()`
  in `mutative_verbs.py`.

#### Added

- **Schema v18 — stable project identity** — `project_identity` column and a partial
  unique index on the `projects` table collapse the same physical repo scanned from
  different vantages into one row. `store_populator.resolve_project_identity()` derives
  stable identity from git-common-dir → normalized remote → realpath. Migration files:
  `scripts/migrations/v17_to_v18.sql` and `v17_to_v18_fresh.sql`.

- **Skill `jira-ticket-writing`** — technique skill for writing human-readable Jira
  Stories and Subtasks following Atlassian conventions: structured title formula,
  acceptance criteria, story points, label taxonomy, and worked examples. User-invocable
  (`user-invocable: true`); not injected into any agent frontmatter by default.

#### Changed

- **`gaia brief` / `gaia ac` exempted from T3 gate** — `gaia brief <verb>` and
  `gaia ac <verb>` (`edit`/`set-status`/`set-field`/`add`/`remove`/`new`/`show`/`list`)
  now classify as non-mutative. Local planning bookkeeping that is reversible and has no
  external side effects is treated like `git commit`. The exemption is anchored to
  `(base_cmd, subcommand)` — not a generic `gaia *` pattern — so the consent layer
  (`gaia approvals approve/revoke`) and other groups (`gaia memory`) remain T3.
  Whole-record destruction (`gaia brief delete`) and dangerous flags (`--force`) still
  re-gate.

## [5.0.0] - 2026-06-02

### Stable Release: Scan Overhaul, Zero-Dep Install, Soft-Delete, DB-Canonical Context

Fifth major release of Gaia. Promotes the rc.7 release candidate to stable after passing the full dry-run, CI, and live-install gate. The headline work is a ground-up rewrite of the workspace scanner, a zero-dependency NPM install path, a soft-delete model for projects and workspaces, and the retirement of `project-context.json` in favour of the DB as the single canonical source of project context.

#### Added

- **Scan overhaul — taxonomy and recursive discovery** — `gaia scan` now classifies
  discovered items across three orthogonal dimensions: *workspace* (the Claude Code
  working environment), *project* (the user's source tree), and *installation* (the
  Gaia artefacts wired into `.claude/`). Discovery walks recursively so nested
  monorepo structures and workspace-within-workspace layouts are captured correctly.
  Taxonomy is defined in `tools/scan/` and tested independently of the CLI.

- **On-demand `gaia scan <path>`** — the scan subcommand now accepts an explicit
  target path, enabling agents to scan a directory that is not the current working
  directory without changing cwd. Useful for multi-root workspaces and cross-project
  context enrichment.

- **Scan/install separation + scan-core** — the scan pipeline is now split into a
  pure discovery core (`scan-core`) with no install-time side effects, and a
  separate install phase that consumes core output. This makes scan deterministic
  and testable without triggering postinstall hooks, and lets the install phase be
  skipped when scanning for context only.

- **Pure-NPM zero-dependency install** — `postinstall` now completes with zero
  runtime npm dependencies. All install-time logic runs through `python3 bin/gaia
  install --postinstall` (Python stdlib only). The devDependencies remain for build
  tooling (`chalk`, `eslint`) but consumers take no transitive runtime deps.

- **Soft-delete for projects and workspaces** — `gaia scan` handles pruning
  automatically: when a previously-registered project path is no longer found on
  disk, the prune pass marks it missing; scanning a directory that has no Gaia
  installation demotes the workspace (marks it missing) and tombstones its
  projects. No explicit remove or demote commands exist — lifecycle state flows
  from the scanner. Soft-deleted rows are hidden from list views. Schema migrated
  from v12 to v17 to carry the new columns and the `project_workspace_archive`
  table.

- **`project-context.json` retired — DB is canonical** — the on-disk
  `project-context.json` file is no longer written or read by any Gaia component.
  Project context lives exclusively in `~/.gaia/gaia.db` (tables `projects`,
  `workspaces`, `project_resources`). The context provider and all CLI subcommands
  read directly from the DB. Existing `project-context.json` files are ignored on
  upgrade; run `gaia scan` to populate the DB.

#### Fixed

- **`gaia approvals list` crash** — `bin/cli/approvals.py` raised an unhandled
  exception when the `approval_grants` table contained rows with a `None` nonce
  (rows inserted by older schema versions). Added a null-guard before nonce
  formatting; the command now lists all rows cleanly and marks legacy rows as
  `(no nonce)`.

#### Changed

- **Schema v12 → v17** — five incremental migrations applied in lockstep with
  `EXPECTED_SCHEMA_VERSION` in `bin/cli/doctor.py` and the bootstrap insert in
  `scripts/bootstrap_database.sh`. The `test_schema_version_lockstep.py` test
  confirms all three agree.

- **CI hardening** — `ci.yml` now runs the full pytest suite on Python 3.9, 3.11,
  and 3.12 in parallel, blocks merges on any failure, and verifies `build:plugins`
  produces valid `dist/` artefacts. The `validate-sandbox.sh` harness is wired
  into the publish gate.

- **Suite green** — all Layer 1 tests pass on the three supported Python versions.
  The scan-core and soft-delete paths are covered by dedicated test modules.

- **`bin/validate-sandbox.sh`** -- harness now drives `gaia` subcommands end
  to end (no `gaia-X.js` callers remain). The 8-check matrix is unchanged.
  Sandbox DB is now isolated via `GAIA_DATA_DIR` so memory checks run against
  a seeded fixture DB rather than the global `~/.gaia/gaia.db`.

- **CLI docstrings** -- `bin/cli/*.py` modules dropped the
  "Mirrors gaia-X.js" parity comments now that there is no JS counterpart on
  disk to mirror.

#### Removed

- **Legacy JS CLI binaries** -- `bin/gaia-doctor.js`, `bin/gaia-status.js`,
  `bin/gaia-history.js`, `bin/gaia-metrics.js`, `bin/gaia-cleanup.js`,
  `bin/gaia-update.js`, `bin/gaia-uninstall.js`, `bin/gaia-skills-diagnose.js`,
  `bin/gaia-review.js`, `bin/gaia-evidence`, `bin/gaia-scan` (Node wrapper),
  and `bin/gaia-scan.py` are gone. The `bin` field in `package.json` now
  exposes a single binary: `gaia`. Every subcommand previously available as
  `npx gaia-X` is now reached through `gaia X` -- subcommands are discovered
  automatically from `bin/cli/*.py` via the `register()` / `cmd_<name>()`
  contract. Lifecycle scripts (`postinstall`, `preuninstall`) call
  `python3 bin/gaia install --postinstall` and `python3 bin/gaia uninstall
  --preuninstall` directly. `gaia-skills-diagnose`, `gaia-review`, and
  `gaia-evidence` had no Python successor and are not migrated; for general
  health checks use `gaia doctor`.

#### Internal

- Regenerated `dist/gaia-ops/` and `dist/gaia-security/` for 5.0.0.
- `pyproject.toml` version aligned with `package.json` at `5.0.0`.

---

## [5.0.0-rc.3] - 2026-04-26

### Release Candidate 3: Python 3.9 Compatibility Fix

Hotfix for rc.2. The previous release shipped successfully to npm under
the `@rc` dist-tag but failed its post-publish sandbox harness gate
because `bin/cli/approvals.py` used PEP 604 union syntax (`X | None`)
which requires Python 3.10+ at module-import time. The publish.yml
runner pins Python 3.9, and the `ci.yml` test matrix also includes 3.9.
The plugin loader caught the resulting `ImportError` and emitted a
`Warning:` line that leaked into stdout, breaking JSON parsing for
several `gaia` subcommands on 3.9-only environments.

#### Fixed
- **Python 3.9 compatibility** — added `from __future__ import annotations`
  to 7 files that used PEP 604 union syntax without it. With deferred
  annotation evaluation, the type hints become string literals and no
  longer execute the `|` operator at definition time. A repo-wide audit
  of 21 PEP-604 files confirmed 14 were already safe (had `__future__`)
  and 7 were the actual 3.9 breakers; all 7 are now fixed:
  - `bin/cli/approvals.py` (the publish.yml-failing one)
  - `bin/cli/plans.py`
  - `bin/cli/context.py`
  - `tests/cli/test_gaia_context.py`
  - `tests/cli/test_gaia_plans.py`
  - `tools/scan/tests/conftest.py`
  - `tools/agentic-loop/record-iteration.py`

The audit also confirmed no PEP 634 `match` statements, no `TypeAlias`,
no runtime PEP 604 in `isinstance()`, and no runtime parameterized
stdlib generics, so the `__future__` route is sufficient — no actual
type-hint rewrites required.

5.0.0-rc.2 is superseded by this release. Users on Python 3.10+ were
unaffected by the bug; users on Python 3.9 should upgrade to rc.3.
Failing run for reference:
https://github.com/metraton/gaia/actions/runs/24951053090

## [5.0.0-rc.2] - 2026-04-26

### Release Candidate 2: Converger Identity, Session Liveness, Install-Gate Hardening

Second release candidate for v5.0.0. Adds the orchestrator's Converger
("Cerrar") conversational closure identity, real-PID session liveness in the
registry, the `agent-creation` and `session-reflection` skills, and an
end-to-end consumer-install validation harness that now actually exercises the
gate. Three install-time bugs surfaced and were fixed alongside the harness
that found them.

#### Added
- **Converger identity for orchestrator** — "Cerrar" conversational closure
  framing. Brief-spec reframed as closure ritual (Size gate removed),
  `planning_specs` surface routing narrowed to explicit artifact keywords,
  architecture docs aligned with closure framing.
- **session-reflection skill** — conversational session-close ritual. Surfaced
  by orchestrator at session end; complements `gaia-compact`.
- **agent-creation skill** — coach skill for designing new agents end-to-end:
  identity, tool surface, contract, and verification.
- **SessionEnd hook + PID liveness** — `session_end_hook.py` for clean
  unregister; session_registry now uses real PID + `/proc` starttime to detect
  liveness across sessions. `Stop` hook no longer mutates the registry (was
  causing premature unregister mid-conversation).
- **validate-sandbox.sh** — end-to-end consumer-install verification harness.
  Two targets: `--target sandbox` (ephemeral fixture project) and
  `--target local` (real workspace install with `--workspace` override). Eight
  pass/fail checks: version, doctor, status, context show, memory stats,
  memory search, scan, settings preservation. Wired into `publish.yml` so
  every release smoke-tests the published tarball before notifying success.
- **`gaia:verify-install:{local,rc,latest}` and `gaia:install-local`** scripts
  in package.json for manual local validation against tarballs or registry.

#### Changed
- **REVIEW → APPROVAL_REQUEST** rename across active doctrine (state machine,
  skills, hooks). Comments and references in `hooks/**` updated. The previous
  `REVIEW` state caused confusion with the human review activity; the new name
  reflects what the state actually represents (an agent requesting human
  approval for a specific T3 operation).
- **Stop hook decoupled from registry** — Stop event no longer mutates
  session_registry. SessionEnd handles unregister cleanly; this avoids the
  Stop-then-resume race where the registry would drop a still-active session.
- **`publish.yml`** — sandbox harness step added after npm publish; waits for
  registry propagation, then runs validate-sandbox.sh against the freshly
  published tarball as a smoke test.

#### Fixed
- **Sandbox harness on noexec /tmp** — validate-sandbox.sh now detects
  `noexec` mounts via `findmnt` (with `/proc/mounts` fallback) and falls back
  to `$TMPDIR` → `/tmp` → `$HOME/.cache/gaia-sandbox`. Previously the harness
  was unrunnable on WSL/Linux setups with `noexec /tmp` (rc=126 Permission
  denied on the installed bin shims); the gate appeared to validate but never
  actually ran.
- **`gaia scan` harness check** — was invoking bare `gaia-scan --dry-run`,
  which routes to `gaia-scan.py` whose argparse rejects `--dry-run`. Now uses
  `gaia context scan --dry-run` (the higher-level CLI subcommand that does
  accept `--dry-run`); drops the dead fallback.
- **doctor `<lambda>` check** — `cmd_doctor` wrapped each check in a bare
  `lambda`, so any exception surfaced as `'<lambda>'` in the JSON output
  hiding which check actually failed. Replaced with `functools.partial` so
  `__name__` resolves to the wrapped function (e.g. `check_project_dirs`).
- **doctor `check_project_dirs` PosixPath/list TypeError** — code did
  `project_root / dir_path` while iterating `paths.items()`; when a value was
  a list (e.g. `"scan_targets": ["."]`), `Path / list` raised TypeError.
  Values are now normalized to a flat sequence of `(label, str)` pairs before
  joining; list values expand into `label[0]`, `label[1]`, ...
- **postinstall FTS5 backfill on fresh install** — `maybeBackfillFts5()`
  returned early when `search.db` was missing with comment "doctor --fix will
  create it on first use", but nothing in the install flow runs `doctor --fix`
  automatically. A consumer reinstalling after `gaia uninstall` (which scrubs
  search.db) would have an empty FTS5 index until manual intervention. The
  early return is gone; missing search.db now falls through to `doctor --fix`
  which creates and populates the index.
- **postinstall dynamic package resolution** — `gaia-update.js` now resolves
  the gaia package name from `node_modules/@jaguilar87/` instead of
  hardcoding, supporting both the v5+ `gaia` name and legacy `gaia-ops`. Also
  detects and repairs symlinks pointing at the legacy path.
- **memory sentinel return** — sentinel value returned with a surfaced warning
  instead of a silent failure when memory paths fail to resolve.

#### Internal
- **Regenerated plugin artifacts** — `dist/gaia-ops/` and `dist/gaia-security/`
  rebuilt for rc2.
- **Cross-session liveness test** — real PID isolation in
  `session_registry` test fixtures.

## [5.0.0-rc1] - 2026-04-21

### Release Candidate: Context Evals, Planner M1-M6, Memory CLI, Security Hardening

First release candidate for v5.0.0. Consolidates the agentic-loop evaluation
framework, the closed gaia-planner milestones, the unified `gaia memory` CLI,
and a round of security hardening covering approval lifecycle, Gmail policy,
and session compaction.

#### Added
- **Context-evals framework** — full pytest-driven evaluation suite for agent
  context consumption. 5 graders (code, contract, trace, routing,
  skill-injection), 3 backends (static, headless, live), 10 scenarios in
  catalog, baseline snapshot with drift detection, and reporter for CI-friendly
  output. Tests under `tests/evals/` with `baseline.json` tracked and
  `{timestamp}-smoke.json` gitignored.
- **gaia-planner M1-M6 closed** — brief-spec + gaia-planner agent pipeline
  end-to-end. Includes plan state machine, REVIEW -> APPROVAL_REQUEST split,
  session_registry liveness filter, and approvals-drift-fix closed 2026-04-20.
- **gaia memory CLI** — `python3 bin/gaia memory` subcommand with search
  (`gaia memory search`), episode inspection (`gaia memory show <id>`), FTS5
  full-text index, scoring overhaul, and session context orientation.
- **gaia-compact skill** — structured session compaction preserving decisions,
  components, gaps, file map, and next steps. Invoked via `/compact` or
  orchestrator-level "compacta" triggers.
- **tools/__init__.py** — namespace marker for pytest rootdir parity. Resolves
  8 collection errors when running full suite (tests goes to 3702 passed,
  36 skipped, 0 errors).

#### Changed
- **Gmail policy** — macro-prefix fix: `+` in label prefixes now correctly
  strips before state-machine classification. Reply classified as mutative
  (was previously read-only, causing false negatives in T3 flow).
- **Approval workflow docs** — documented that `permissionMode` does not
  survive SendMessage resume. Subagents emitting APPROVAL_REQUEST mid-task
  require orchestrator to re-dispatch fresh (mode does not inherit on resume).
- **Package version** — `package.json` aligned with `pyproject.toml` at
  `5.0.0-rc1` (previously drifted at `5.0.0-beta.9`).

#### Fixed
- **pytest collection** — `tools/__init__.py` prevents rootdir walk-up mismatch
  between `tests/` and `tools/scan/tests/`. Full suite now collects cleanly.
- **Evals smoke JSONs** — transient artifacts no longer tracked in git;
  `tests/evals/results/*-smoke.json` gitignored, `baseline.json` preserved.

### Unified Python CLI + JS CLI Deprecation (inherited from beta cycle)

The JS CLIs (`gaia-status`, `gaia-doctor`, `gaia-cleanup`, `gaia-update`, `gaia-history`, `gaia-metrics`) are now deprecated in favor of the unified `bin/gaia` Python CLI. The JS CLIs remain functional but print deprecation warnings to stderr on every invocation.

#### Migration: Old Command → New Command

| Old JS command | New unified command |
|---|---|
| `npx gaia-status` | `python3 bin/gaia status` |
| `npx gaia-doctor` | `python3 bin/gaia doctor` |
| `npx gaia-cleanup` | `python3 bin/gaia cleanup` |
| `npx gaia-update` | `python3 bin/gaia update` |
| `npx gaia-history` | `python3 bin/gaia history` |
| `npx gaia-metrics` | `python3 bin/gaia metrics` |

#### New commands with no JS equivalent

The unified CLI also provides subcommands that did not exist as standalone JS CLIs:

| New command | Description |
|---|---|
| `python3 bin/gaia approvals list` | List pending T3 approval requests |
| `python3 bin/gaia approvals show APPROVAL_ID` | Show approval detail |
| `python3 bin/gaia approvals reject NONCE` | Reject a pending approval |
| `python3 bin/gaia approvals clean` | Remove expired grants |
| `python3 bin/gaia approvals stats` | Show approval statistics |
| `python3 bin/gaia plans list` | List all feature briefs |
| `python3 bin/gaia plans show BRIEF_NAME` | Show a brief and plan |
| `python3 bin/gaia context show` | Display project-context.json summary |
| `python3 bin/gaia context scan` | Refresh project-context via the scanner |

#### Deprecation timeline

- **Now (M6):** JS CLIs print `[DEPRECATED]` warnings to stderr. All functionality remains intact.
- **Future version (TBD):** JS CLIs will be removed from `package.json` bin field.

#### Why a unified CLI?

- Zero external dependencies (stdlib only, Python 3.9+)
- Single entry point: `bin/gaia --help` for all subcommands
- Machine-readable `--json` output on all subcommands
- Consistent exit codes: 0=ok, 1=warnings, 2=errors
- Extensible: add subcommands by dropping a `bin/cli/<name>.py` file

---

## [4.5.0] - 2026-03-24

### Settings Architecture Redesign + Multi-Cloud Security

Unified approach for permissions across NPM and plugin installation modes. Permissions now live in `settings.local.json` (union merge, preserves user config). `settings.json` contains only hooks.

#### Added
- **Azure deny rules** — 39 rules covering resource groups, networking, AKS, Key Vault, CosmosDB, Service Bus, and more
- **Generic wildcard deny rules** — 20 rules that catch all present and future cloud services (`aws * delete-*`, `az * delete`, `gcloud * delete`, etc.)
- **Indirect execution detection** — Catches `bash -c`, `eval`, `python3 -c`, `node -e`, `ruby -e`, `perl -e` wrappers that bypass regex patterns
- **Managed settings template** — `templates/managed-settings.template.json` for enterprise deployment via Claude.ai Admin Console
- **`updateLocalPermissions()`** in `gaia-update.js` — NPM postinstall now merges permissions into `settings.local.json` (same approach as plugin SessionStart)
- **Plugin mode detection via `plugin.json`** — `plugin_setup.py` and `plugin_mode.py` now read `.claude-plugin/plugin.json` for reliable name/version/mode detection with `--plugin-dir`
- **First-run welcome message** — `user_prompt_submit.py` detects first run and injects a welcome explaining that restart is needed to activate permissions

#### Changed
- **`settings.template.json`** — Removed permissions block; template now contains only hooks + environment
- **`_DENY_RULES` centralized in Python** — Single source of truth in `plugin_setup.py`, shared by both OPS and SECURITY modes
- **T3 approval flow** — All T3 mutative operations now use native `ask` dialog (both ops and security mode). Nonce workflow removed from direct conversation; kept for subagent use via skills.
- **`approval_messages.py`** — Simplified T3 block message to minimal data (tier + nonce). Workflow instructions live in skills, not hook messages.
- **`pre_tool_use.py`** — Simplified: passes through `block_response` from `bash_validator` directly, no more mode-specific branching
- **`bash_validator.py`** — T3 mutative returns `ask` response directly (no nonce generation, no pending files)
- **`session_start.py`** — Uses `mark_done=False` so `user_prompt_submit.py` can detect first-run and show welcome before marking initialized
- **`gaia-update.js` registry path** — Fixed to write `plugin-registry.json` in `.claude/` (same path Python hooks expect)
- **`gaia-doctor.js`** — Now checks permissions in `settings.local.json` (not just `settings.json`). Updated agent and config file lists.
- **`gaia-update.js` health check** — Updated config files (`surface-routing.json`) and agent list (`gaia-system.md`, `speckit-planner.md`)

#### Fixed
- **Registry path mismatch** — `gaia-update.js` wrote to `.claude/project-context/`, Python read from `.claude/`. Now both use `.claude/`.
- **Orphaned nonce files** — `bash_validator` no longer writes pending approval files for `ask` responses
- **Plugin mode detection** — `--plugin-dir` now correctly detects `gaia-ops` vs `gaia-security` via `plugin.json` instead of path parsing
- **First-run welcome race condition** — `SessionStart` no longer marks initialized; `UserPromptSubmit` marks after showing welcome
- **`_build_welcome()` framing** — Rewritten to explain WHY the user needs to restart (permissions not active yet), making Claude naturally relay the message

## [4.4.0-rc.5] - 2026-03-19

### Identity Redesign

Orchestrator identity is now minimal (~900 chars) and delegates to on-demand skills. CLAUDE.template.md deleted -- the UserPromptSubmit hook is the single source of truth for orchestrator identity.

#### Added
- **`skills/project-dispatch/SKILL.md`** (Reference type) -- agent routing table and dispatch rules, loaded on-demand via Skill tool
- **`skills/agent-response/SKILL.md`** (Protocol type) -- contract status handling, loaded on-demand via Skill tool
- Plugin distribution: `.claude-plugin/plugin.json` manifest with engines + categories for Claude Code native plugin system
- Self-hosted marketplace: `.claude-plugin/marketplace.json` with 2 sub-plugin tiers (gaia-security, gaia-ops)
- Adapter layer: `hooks/adapters/` with normalized types, abstract base, and Claude Code adapter
- `hooks/hooks.json` for plugin-channel hook configuration
- Distribution channel detection (`hooks/adapters/channel.py`)
- Integration tests for adapter -> business logic -> response flow
- Plugin manifest validation tests

#### Changed
- **`hooks/modules/identity/ops_identity.py`** -- reduced to ~900 chars; tells orchestrator to load skills on-demand instead of embedding all instructions inline
- **SendMessage validation** -- moved from invalid hook event to PreToolUse matcher (agent ID format + nonce approval check)
- **`hooks/modules/scanning/scan_trigger.py`** -- imports `tools.scan` directly (no `bin/` dependency), works in both npm and plugin mode
- **Agent namespace support** -- accepts both `cloud-troubleshooter` and `gaia-ops:cloud-troubleshooter` forms
- **`hooks/user_prompt_submit.py`** -- calls `ensure_plugin_registry()` as fallback if SessionStart didn't fire
- **`hooks/modules/context/context_injector.py`** -- path fixes for plugin mode
- **`hooks/modules/session/session_event_injector.py`** -- path fixes for plugin mode
- Hook entry points (pre_tool_use.py, post_tool_use.py, subagent_stop.py) now use adapter layer for stdin/stdout
- hook_response.py delegates to ClaudeCodeAdapter internally
- npm dist-tag now derived from version suffix (rc -> next, beta -> beta, etc.)

#### Removed
- **`templates/CLAUDE.template.md`** -- identity now injected dynamically; no generated CLAUDE.md
- **`copy_claude_md()`** in `tools/scan/setup.py` -- deprecated to no-op (callers still reference it for backward compat)

## [4.0.0] - 2026-03-03

### Breaking: Contracts as Single Source of Truth

Contracts now fully control what context each agent receives. Removed the progressive disclosure layer that was silently overriding contract definitions, and cleaned up ~400 lines of dead code from context_provider.py.

#### Changed
- **context_provider.py**: Contracts are the single source of truth -- removed progressive disclosure filtering that overrode contract-defined sections
- **context_provider.py**: Simplified output payload -- removed `enrichment` and `progressive_disclosure` keys from response
- **contracts/platform-architect.json**: Now reads `cluster_details` and `application_services` sections
- **contracts/gitops-operator.json**: Now reads `gcp_services` section (GCP overlay)
- **pre_tool_use.py**: Updated log message to show sections count and rules count
- **templates/CLAUDE.template.md**: Synced agent routing descriptions with CLAUDE.md

#### Fixed
- **context_provider.py `get_contracts_dir()`**: Path traversal went up 2 levels instead of 3, producing wrong directory -- masked by legacy fallback that silently compensated

#### Removed
- **context_provider.py**: ~400 lines of dead code:
  - Progressive disclosure engine (section filtering, phase-based visibility)
  - `LEGACY_AGENT_CONTRACTS` dictionary (hardcoded fallback contracts)
  - Semantic enrichment pipeline
  - `validate_project_paths()` function
  - Path resolution utility functions

#### Tests
- **tests/tools/test_context_provider.py**: Complete rewrite -- 8 tests covering all 6 agents, payload structure, and invalid agent handling

## [3.15.1] - 2026-02-24

### Fix: Cross-Layer Consistency & Dead Code Cleanup

Comprehensive audit of skills, hooks, and security modules. Fixed inconsistencies between layers that caused silent failures (tests pass but system broken).

#### Fixed
- **bash_validator**: Check blocked commands BEFORE safe commands (defense-in-depth order was inverted)
- **tiers.py**: Split `VALIDATION_PATTERNS` into `T1_PATTERNS` (validate, lint, fmt, check) and `T2_PATTERNS` (plan, template, diff) — aligns with security-tiers skill
- **tiers.py**: Removed `terraform plan` from `ULTRA_COMMON_T0_COMMANDS` fast-path (was T0, should be T2)
- **safe_commands.py**: Removed `terraform plan`/`terragrunt plan` from `ALWAYS_SAFE_MULTIWORD` (simulation, not read-only)
- **safe_commands.py**: Removed `python3`, `python` from `always_safe` (can execute arbitrary code)
- **safe_commands.py**: Removed `tar`, `gzip`, `gunzip`, `zip`, `unzip` from `always_safe` (modify filesystem)
- **task_validator.py**: Removed legacy `APPROVAL_INDICATORS` (`'validation["approved"] == True'`, `"Phase 5: Realization"`)
- **task_validator.py**: Added `speckit-planner` to `META_AGENTS`
- **pre_tool_use.py**: Resume regex `{6,7}` → `{5,}` to accept real Claude Code agent IDs
- **pre_tool_use.py**: Session events now inject BEFORE `# User Task` marker (was after)
- **post_tool_use.py**: Added `fcntl.flock` to prevent race conditions on `context.json`
- **post_tool_use.py**: Guard empty timestamps in retention filter
- **subagent_stop.py**: Fixed indentation bug in consecutive failure detection
- **subagent_stop.py**: Use `deque(f, maxlen=7)` instead of `f.readlines()` for metrics.jsonl
- **settings.json**: Moved 7 T3 commands from `allow` → `ask`: kubectl exec/label/annotate/uncordon, helm rollback, flux suspend/resume
- **settings.json**: Added `flux create` to `ask` list (was unprotected)
- **agent-protocol skill**: Removed `CURRENT_PHASE` from AGENT_STATUS (redundant with `PLAN_STATUS`)
- **agent-protocol skill**: `PLANNING` state now explicitly emitted in Phase 2
- **execution skill**: Scope clarified as T3-only (was accidentally broadened to T2)
- All 3 hooks: Removed `logging.StreamHandler()` (was sending noise to stderr)

#### Removed
- **`config_loader.py`** — Dead code, never imported by any module
- **`discovery_classifier.py`** — Deprecated, replaced by context_writer.py (609 lines)
- **`exhaustion_detector.py`** — Never worked (wrong glob pattern, wrong file format parsing, 200K thresholds obsolete with 1M context)
- **`detect_speckit_milestone()`** in event_detector.py — Dead code (post_hook only runs for Bash, not Skill)
- **`SPECKIT_MILESTONE`** enum value from EventType
- **`test_config_loader.py`** — Tests for deleted module
- **`test_discovery_classifier.py`** — Tests for deleted module
- Slow execution detection in subagent_stop.py (duration_ms always None)

#### Added
- **`test_cross_layer_consistency.py`** — 24 tests validating consistency between settings.json ↔ safe_commands ↔ blocked_commands ↔ tiers ↔ skills ↔ task_validator

#### Metrics
- Dead code removed: ~1,500 lines (config_loader + discovery_classifier + exhaustion_detector + dead test files)
- All 890 tests pass, 0 failures

## [3.12.0] - 2026-02-17

### Refactor: Principle-First Skills & Agent Deduplication

Major redesign of skills and agents. Skills now teach principles instead of enumerating commands. Agents delegate process knowledge to skills, keeping only domain identity.

#### Removed
- **`skills/anti-patterns/`** - Merged into `command-execution` skill as defensive execution principles

#### Changed
- **`skills/command-execution/SKILL.md`** - Complete rewrite with defensive execution framework
  - Timeout hierarchy (tool-native → shell wrapper → abort)
  - Pre-flight checklist ("Can this hang?" / "Do I know the timeout?")
  - 7 numbered rules: no pipes, one command per step, Claude Code tools over bash, validate before mutate, absolute paths, files over inline data, quote variables
- **`skills/security-tiers/SKILL.md`** - Changed from command enumeration to decision framework
  - Classification by question: "Does it modify live state?" → T3
- **`skills/terraform-patterns/SKILL.md`** - Split into slim SKILL.md (86 lines) + reference.md
- **`skills/gitops-patterns/SKILL.md`** - Split into slim SKILL.md (94 lines) + reference.md
- **`skills/fast-queries/SKILL.md`** - Cut from 256 to 41 lines (essentials only)
- **`skills/investigation/SKILL.md`** - Fixed to use Glob/Grep/Read tools, removed duplicated content
- **`skills/output-format/SKILL.md`** - Removed dead escalation protocol
- **`skills/execution/SKILL.md`** - Consolidated commit format to git-conventions reference
- **`skills/approval/SKILL.md`** - Removed duplicated commit standards and AskUserQuestion section
- **All 6 agents** - Removed duplicated Before Acting, Investigation Protocol, Pre-loaded Standards, and command enumeration tier tables

#### Added
- **`skills/reference.md`** - Agent template and npm release checklist (moved from gaia agent)
- **`skills/terraform-patterns/reference.md`** - Full HCL examples
- **`skills/gitops-patterns/reference.md`** - Full YAML examples
- **`investigation` skill** assigned to cloud-troubleshooter, platform-architect, gitops-operator, devops-developer, gaia
- **`git-conventions` skill** assigned to platform-architect, gitops-operator, devops-developer
- **`agent-protocol` + `security-tiers` skills** assigned to speckit-planner

#### Metrics
- Skills: 1,865 → 725 lines (-61%)
- Agents: 1,914 → 1,007 lines (-47%)
- Total injected tokens significantly reduced
- All 882 tests pass

## [3.11.0] - 2026-02-16

### feat: 3-Layer E2E Testing System

Added Layer 1 prompt regression tests (86 tests) validating agent frontmatter, prompt content, skill cross-references, context contracts, security tier consistency, routing table, and skill content rules.

## [3.7.0] - 2026-01-20

### Refactor: Commit Validator Architecture

Moved commit validation to hooks system for better encapsulation and clearer separation of concerns.

#### Changed
- **commit_validator.py location**: Moved from `tools/validation/` to `hooks/modules/validation/`
- **bash_validator.py imports**: Updated to use relative import from sibling module
- **Module structure**: commit_validator.py now exclusively used by bash_validator.py (no direct imports)
- **Documentation**: Updated tools/validation/README.md to reflect new architecture

#### Technical Details
- bash_validator.py now uses relative import: `from ..validation.commit_validator import validate_commit_message`
- commit_validator.py path resolution updated for new location (4 dirname calls instead of 3)
- pre-publish-validate.js updated to validate new path
- tools/validation/__init__.py no longer exports commit_validator (internal use only)

#### Benefits
- Better encapsulation: commit validation only accessible through bash_validator
- Clearer architecture: validation logic properly contained within hooks system
- No breaking changes: commit validation continues to work identically

## [3.6.1] - 2026-01-20

### Fix: Include skills/ directory in npm package

#### Fixed
- **package.json files array**: Added `"skills/"` to ensure skills directory is published to npm
- This was preventing skills/standards/ from being available in v3.6.0

## [3.6.0] - 2026-01-20

### Standards Migration to Skills System

Major architectural change: migrated from dual context system (standards + skills) to unified skills-based architecture.

#### Added
- **New skills directory**: `skills/standards/` with 4 standards skills:
  - `security-tiers/` - T0-T3 operation classification (auto_load)
  - `output-format/` - Global output contract for all agents (auto_load)
  - `command-execution/` - Shell security rules and timeout guidelines (triggered)
  - `anti-patterns/` - Common mistakes by tool: kubectl, terraform, gcloud, helm, flux, npm, docker (triggered)
- **Standards loader in skill_loader.py**: New `_load_standards_skills()` method
- **Standards config in skill-triggers.json**: New `standards` section with auto_load and triggers

#### Changed
- **Unified loading system**: All context now loaded via `skill_loader.py` (skills only)
- **skill-triggers.json**: Added `standards` section with 4 skills configuration

#### Removed
- **build_standards_context()**: Removed 91 lines from `context_provider.py`
- **Standards system**: Deleted `get_standards_dir()`, `read_standard_file()`, `should_preload_standard()`, `build_standards_context()`
- **--no-standards flag**: Removed from context_provider.py (no longer needed)
- **docs/ directory**: Eliminated symlink `.claude/docs` (standards now in skills/)
- **Obsolete tests**: Removed 66 lines of standards-specific tests from `test_context_provider.py`
- **Duplicate content**: Removed docs/standards reference from universal-protocol skill

#### Migration Notes
- **Breaking change**: Systems relying on `.claude/docs/standards/` must update to use skills system
- **Skills auto-load**: `security-tiers` and `output-format` now load for ALL agents (not just PROJECT_AGENTS)
- **No functional impact**: Same content, different delivery mechanism
- **Benefits**: Single loading system, better versioning, no duplication

## [3.3.2] - 2025-12-11

### Read-Only Auto-Approval & Code Optimization

Major improvements to the permission system with compound command support and code quality optimizations.

#### Added
- **Compound command auto-approval**: Safe compound commands (`cat file | grep foo`, `ls && pwd`, `tail file || echo error`) now execute WITHOUT ASK prompts
- **Extended safe command list**: Added `base64`, `md5sum`, `sha256sum`, `tar`, `gzip`, `time`, `timeout`, `sleep` to always-safe commands
- **Multi-word command support**: Added `kubectl get/describe/logs`, `helm list/status`, `flux check/get`, `docker ps/images`, `gcloud/aws describe/list` as always-safe

#### Changed
- **R1: Unified safe command configuration** (`SAFE_COMMANDS_CONFIG`) - Single source of truth for all safe commands, eliminating ~150 lines of duplicate patterns
- **R2: Unified validation flow** - `classify_command_tier()` now uses `is_read_only_command()` for T0 classification
- **R4: Singleton ShellCommandParser** - Single instance reused across all validations

#### Removed
- **R3: Dead code removal** - Removed unused `_contains_command_chaining()` method (~30 lines)
- **Removed tenacity dependency** - Simplified capabilities loading (retry logic was over-engineering)
- **Removed duplicate `allowed_read_operations`** - Now derived from `SAFE_COMMANDS_CONFIG`

#### Fixed
- Compound commands with safe components no longer trigger ASK prompts
- More consistent tier classification between auto-approval and security validation

#### Technical Details
- **Lines reduced**: ~200 lines removed through deduplication
- **Maintainability**: Single source of truth for safe commands
- **Performance**: Singleton parser avoids repeated instantiation

#### Test Results
All previous tests continue to pass:
- Simple read-only commands: NO ASK (auto-approved)
- Safe compound commands: NO ASK (NEW - auto-approved)
- Dangerous commands: BLOCKED correctly
- Compound with dangerous components: BLOCKED correctly

---

## [3.3.1] - 2025-12-11

### Granular AWS Permissions & Command Chaining Block

Refined AWS permission patterns to read-only operations and blocked command chaining to ensure predictable permission evaluation.

#### Changed
- **AWS permissions**: Replaced broad service wildcards with granular read-only patterns
  - `Bash(aws ec2:*)` → 40 specific `describe-*` and `get-*` commands
  - `Bash(aws s3:*)` → `s3 ls`, `s3api get-*`, `s3api list-*`, `s3api head-*`
  - `Bash(aws rds:*)` → `describe-*`, `list-tags-for-resource`
  - `Bash(aws iam:*)` → `get-*`, `list-*`, `generate-*`, `simulate-*`
  - Similar granular patterns for Lambda, Logs, CloudWatch, CloudFormation, ELB, Route53, SecretsManager, SSM, SNS, SQS, DynamoDB, ECR, EKS, ElastiCache

#### Added
- **Command chaining block** in `pre_tool_use.py`:
  - Blocks `&&`, `;`, `||` operators to prevent bypassing permission checks
  - Allows pipes `|` (don't affect permissions)
  - Smart detection avoids false positives in quoted strings
  - Clear error message: "Execute each command separately"

#### Fixed
- Moved `agents/README.md` files to `docs/` to resolve Claude Code parse errors

#### Security Impact
- Modification commands (create, start, stop) now properly require ASK confirmation
- Chained commands can no longer bypass individual permission evaluation
- Read-only operations execute without confirmation

---

## [3.2.3] - 2025-12-09

### Service-Level Permission Wildcards

Simplified permission patterns using service-level wildcards for better Claude Code compatibility.

#### Changed
- **AWS patterns**: Simplified from `Bash(aws rds describe-:*)` to `Bash(aws rds :*)`
  - Service-level wildcards: `aws ec2`, `aws rds`, `aws s3`, `aws iam`, etc.
  - Works around Claude Code pattern matching issues with hyphens
- **GCP patterns**: Simplified to `Bash(gcloud compute :*)`, `Bash(gcloud container :*)`, etc.
- **Format standardization**: Removed spaces before `:*` for commands without arguments

#### Fixed
- Agent README files renamed back to `README.md` (underscore prefix removed)
- Pattern matching now works for `aws rds describe-db-instances` and similar commands

#### Impact
- **Read-only commands**: Execute automatically ✓
- **Modification commands** (start/stop, upload, resize): Now execute automatically (Option A1)
- **Destructive commands** (delete, terminate): Still blocked ✓

#### Philosophy (Option A1 - Permissive with guardrails)
- Wide `allow[]` for entire services (e.g., `aws ec2 :*`)
- Strict `deny[]` for destructive operations
- Trade-off: Modification commands no longer require confirmation

---

## [3.2.2] - 2025-12-09

### Enhanced Permissions System

Complete overhaul of the permissions configuration to implement "permissive-with-guardrails" strategy.

#### Changed
- **Comprehensive allow[] rules**: 331 specific read-only patterns for shell, git, kubernetes, helm, flux, terraform, aws, gcp, docker commands
- **Granular ask[] rules**: 162 modification operations that require user confirmation
- **Strict deny[] rules**: 73 destructive operations that are completely blocked

#### Fixed
- Removed duplicate patterns (`uname:*`, `xargs:*`)
- Fixed `gsutil rm -r:*::*` → `gsutil rm -r:*` (incorrect double colon)
- Added missing `git branch:*` to allow[] for `git branch -a`

#### Added
- **New test suite**: `tests/permissions-validation/test_permissions_validation.py`
  - Emulates Claude Code's actual permission matching behavior
  - 114 test cases across 13 categories
  - Tests prefix matching with `:*` wildcard
  - Validates precedence: Deny → Allow → Ask

#### Philosophy
- **Allow**: Read-only commands execute automatically (no confirmation)
- **Ask**: Modification commands require user approval (can be approved)
- **Deny**: Destructive commands are blocked (cannot be approved)

---

## [3.2.1] - 2025-12-06

### Security Fix - Permission Bypass Bug

**Critical security fix** for permission enforcement in `settings.template.json`.

#### Fixed
- **Removed generic `"Bash"` from `allow[]`**: The generic `"Bash"` permission was bypassing all specific `ask[]` rules like `"Bash(git push:*)"`, allowing T3 operations (git push, git commit) to execute without user confirmation.
- **Changed hook matcher from `"BashTool"` to `"Bash"`**: The PreToolUse and PostToolUse hooks were configured with matcher `"BashTool"` but Claude Code invokes the tool as `"Bash"`, causing hooks to never execute.

#### Root Cause Analysis
- See post-mortem: Generic permission `allow: ["Bash"]` has higher precedence than specific `ask: ["Bash(git push:*)"]` in Claude Code's permission evaluation.
- Hook matchers must match the exact tool name used by Claude Code.

#### Impact
- All git operations (push, commit, add) now correctly trigger "ask" confirmation
- PreToolUse hooks now execute for bash commands
- Security tier enforcement restored

---

## [3.2.0] - 2025-12-06

### Added - Episodic Memory P0+P1 Enhancements

Inspired by [memory-graph](https://github.com/gregorydickson/memory-graph) analysis, selective feature adoption.

- **P0: Outcome Tracking** (`tools/4-memory/episodic.py`)
  - New fields: `outcome`, `success`, `duration_seconds`, `commands_executed`
  - Valid outcomes: "success", "partial", "failed", "abandoned"
  - New method: `update_outcome()` - Update episode results after execution
  - Search boost: 10% relevance increase for successful episodes

- **P1: Simple Relationships** (`tools/4-memory/episodic.py`)
  - New field: `related_episodes` - List of related episode IDs with types
  - Relationship types: SOLVES, CAUSES, DEPENDS_ON, VALIDATES, SUPERSEDES, RELATED_TO
  - New method: `add_relationship()` - Link episodes together
  - New method: `get_related_episodes()` - Query related episodes (outgoing/incoming/both)
  - Search enhancement: `include_relationships=True` parameter

- **Statistics Enhancements**
  - Outcome counts by type
  - Total relationships count
  - Relationship types breakdown

- **CLI Commands**
  - `store --outcome --duration` - Store with outcome tracking
  - `update-outcome <id> <outcome>` - Update episode outcome
  - `add-relationship <source> <target> <type>` - Create relationship
  - `get-related <id>` - Query related episodes
  - `search --include-relationships` - Search with relationship context

### Design Decisions

- Backward compatible: All new fields optional with None defaults
- Audit trail: Relationship and outcome events logged to JSONL
- Performance limits: 1000 episodes, 5000 relationships in index
- No external dependencies: Pure Python implementation

## [3.1.1] - 2025-12-06

### Fixed

- **package.json** - Added `docs/` to files array (was missing in 3.1.0)
  - `docs/standards/` now included in npm package
  - Required for hybrid pre-loading in `context_provider.py`

## [3.1.0] - 2025-12-06

### Added - Token Optimization & Consolidation

- **NEW:** `docs/standards/` - Shared execution standards
  - `security-tiers.md` - T0-T3 definitions
  - `output-format.md` - Report structure
  - `command-execution.md` - Execution pillars
  - `anti-patterns.md` - Common mistakes by tool

- **NEW:** Hybrid pre-loading in `context_provider.py`
  - Always loads: security-tiers, output-format
  - On-demand: command-execution
  - **78% token reduction** per agent invocation

- **NEW:** QuickTriage scripts
  - `tools/fast-queries/cloud/aws/quicktriage_aws_troubleshooter.sh`
  - `tools/fast-queries/appservices/quicktriage_devops_developer.sh`

### Changed - Agent Optimization

- **agents/*.md** - All 6 agents reduced by 78%
  - platform-architect: 916 → 183 lines
  - gitops-operator: 1,238 → 217 lines
  - gcp-troubleshooter: 600 → 156 lines
  - aws-troubleshooter: 565 → 142 lines
  - devops-developer: 641 → 173 lines

### Removed - Session System Consolidation

- **REMOVED:** Session management system (consolidated into Episodic Memory)
  - `commands/save-session.md`
  - `commands/restore-session.md`
  - `commands/session-status.md`
  - `hooks/session_start.py`
  - `tools/5-task-management/session-manager.py`
  - `tools/5-task-management/create_current_session_bundle.py`
  - `tools/5-task-management/restore_session.py`

### Changed - Episodic Memory Enhanced

- **tools/4-memory/episodic.py** - Added `capture_git_state()` migrated from session system

### Fixed - Test Suite

- **359 tests passing (100%)**
- Fixed import in `test_commit_validator.py`
- Fixed import in `test_episodic_memory.py`
- Updated `test_agent_definitions.py` for meta-agents
- Changed `test_hook_blocks_docker_ps` to `test_hook_default_permit_for_docker_ps`
- Fixed 11 warnings (return → assert)

### Changed - Documentation

- **README.md & README.en.md** - Updated to v3.1.0, reduced 41%
- **All subdirectory READMEs** - Reduced 63% total (~2,025 lines removed)
- Eliminated all references to session system

---

## [3.0.0] - 2025-12-05

### Added - Agent Intelligence System (MAJOR)

- **NEW:** `tools/10-agent-intelligence/` module for intelligent agent optimization
  - `agent_writing_assistant.py` (24KB) - Assists in writing and improving agent definitions
  - `workflow_optimizer.py` (29KB) - Applies the 7 LLM Engineering Principles to optimize workflows
    - Binary Decision Trees
    - Guards Over Advice
    - Tool Contracts
    - Failure Paths
    - TL;DR First
    - References Over Duplication
    - Metrics Over Subjective Goals

- **NEW:** `tools/4-memory/` Episodic Memory System
  - `episodic.py` (23KB) - Persistent storage and retrieval of historical context
  - `demo.py` - Demonstration script for episodic memory
  - Features:
    - Automatic episode storage with keywords and classifications
    - Smart search with time decay and relevance scoring
    - Auto-classification of episode types (deployment, troubleshooting, etc.)
    - Index management with automatic trimming (1000 episode limit)
    - Audit trail with append-only JSONL file

- **NEW:** `tools/conversation/` Enhanced Conversation Management
  - `enhanced_conversation_manager.py` (21KB) - Advanced conversation state management
  - `agent_contract_builder.py` (19KB) - Dynamic agent contract generation
  - `progressive_disclosure.py` (17KB) - Progressive context disclosure for token optimization

- **NEW:** `tests/workflow/` directory for workflow-specific tests
- **NEW:** `tests/test_agent_contract_integration.py` - Agent contract validation tests
- **NEW:** `tools/agent_capabilities.json` - Centralized agent capabilities definition

### Changed - Agent Enhancements

- **agents/gaia.md** - Major refactoring (1707 lines changed)
  - Streamlined agent definition
  - Improved protocol definitions
  - Better integration with new intelligence modules

- **agents/gitops-operator.md** - Enhanced with 234 new lines
  - Improved Kubernetes operation patterns
  - Better Flux CD integration guidance
  - Enhanced troubleshooting protocols

- **agents/platform-architect.md** - Enhanced with 47 new lines
  - Improved Terragrunt support
  - Better module design guidance
  - Enhanced security scanning protocols

- **agents/gcp-troubleshooter.md** - Enhanced with 52 new lines
  - Improved GKE diagnostics
  - Better IAM analysis patterns
  - Enhanced networking troubleshooting

### Changed - Tools & Infrastructure

- **hooks/pre_tool_use.py** - Major enhancement (286+ lines)
  - Improved security validations
  - Better command blocking logic
  - Enhanced credential detection

- **hooks/subagent_stop.py** - Enhanced with 193 new lines
  - Better result packaging
  - Improved bundle generation
  - Enhanced session integration

- **tools/2-context/context_provider.py** - Enhanced (120+ lines changed)
  - Better provider detection
  - Improved contract validation
  - Enhanced error handling

- **tools/3-clarification/workflow.py** - Major enhancement (162+ lines)
  - Episodic memory integration
  - Improved ambiguity detection
  - Better context enrichment

- **tools/9-agent-framework/agent_orchestrator.py** - Enhanced (38+ lines)
  - Better phase management
  - Improved error recovery
  - Enhanced logging

### Changed - Fast Queries (Simplified)

- **tools/fast-queries/README.md** - Simplified documentation (185 lines changed)
- **tools/fast-queries/run_triage.sh** - Streamlined (152 lines changed)
- **tools/fast-queries/terraform/quicktriage_terraform_architect.sh** - Enhanced (90+ lines)
- **tools/fast-queries/gitops/quicktriage_gitops_operator.sh** - Enhanced (69+ lines)
- **tools/fast-queries/cloud/gcp/quicktriage_gcp_troubleshooter.sh** - Enhanced (99+ lines)

### Removed (BREAKING)

- **REMOVED:** `tools/fast-queries/USAGE_GUIDE.md` (369 lines) - Consolidated into README
- **REMOVED:** `tools/fast-queries/appservices/quicktriage_devops_developer.sh` (38 lines)
- **REMOVED:** `tools/fast-queries/cloud/aws/quicktriage_aws_troubleshooter.sh` (45 lines)

### Improved

- **Token Efficiency:** New progressive disclosure system reduces context by up to 70%
- **Agent Intelligence:** Workflows now validated against 7 engineering principles
- **Memory System:** Historical context improves routing accuracy over time
- **Conversation Management:** Multi-turn conversations with intelligent context carry-over
- **Test Coverage:** New workflow and integration tests

### Migration Guide for v3.0.0

**Breaking Changes:**
1. Removed `quicktriage_devops_developer.sh` - Use agent directly
2. Removed `quicktriage_aws_troubleshooter.sh` - Use agent directly
3. Removed `USAGE_GUIDE.md` - See README.md instead

**New Features to Adopt:**
```python
# Episodic Memory
from tools.4_memory.episodic import EpisodicMemory
memory = EpisodicMemory()
memory.store_episode(prompt="...", context={...})

# Workflow Optimizer
from tools.10_agent_intelligence.workflow_optimizer import WorkflowOptimizer
optimizer = WorkflowOptimizer()
result = optimizer.analyze(workflow_content)

# Enhanced Conversation
from tools.conversation.enhanced_conversation_manager import EnhancedConversationManager
manager = EnhancedConversationManager()
```

**Recommended Actions:**
- Review new agent definitions for improved patterns
- Enable episodic memory for better context over time
- Use workflow optimizer to validate custom workflows

---

## [2.6.2] - 2025-11-14

### Added - Absolute Paths Support

- **NEW:** `normalizePath()` function - Handles both absolute and relative paths transparently
- **NEW:** CLI option `--project-context-repo` - Specify git repository for project context in non-interactive mode
- **NEW:** Environment variable `CLAUDE_PROJECT_CONTEXT_REPO` - Alternative way to specify context repo

### Changed

- **`getConfiguration()`** - Now normalizes paths using `normalizePath()`
- **`validateAndSetupProjectPaths()`** - Enhanced to handle absolute paths correctly
- **CLI help and documentation** - Updated examples with absolute paths

### Improved

- Path handling is now more robust and user-friendly
- Better error messages for path-related issues
- Clearer documentation and examples

### Examples

```bash
# Absolute paths without context repo
npx gaia-init --non-interactive \
  --gitops /home/user/project/gitops \
  --terraform /home/user/project/terraform \
  --app-services /home/user/project/services

# Absolute paths with context repo
npx gaia-init --non-interactive \
  --gitops /path/to/gitops \
  --terraform /path/to/terraform \
  --project-context-repo git@bitbucket.org:org/repo.git
```

---

## [2.3.0] - 2025-11-11

### Added - Phase 0 Clarification Module

- **NEW:** `tools/clarification/` module for intelligent ambiguity detection before routing
  - `clarification/engine.py`: Core clarification engine (refactored from clarify_engine.py)
  - `clarification/patterns.py`: Ambiguity detection patterns (ServiceAmbiguityPattern, NamespaceAmbiguityPattern, etc.)
  - `clarification/workflow.py`: High-level helper functions for orchestrators (`execute_workflow()`)
  - `clarification/__init__.py`: Clean public API
- **Protocol G** in `agents/gaia.md`: Clarification system analysis and troubleshooting guide
- **Rule 5.0.1** in `templates/CLAUDE.template.md`: Phase 0 implementation guide with code examples
- **Phase 0 integration** in `/speckit.specify` command
- **Regression tests** in `tests/integration/test_phase_0_regression.py`
- **Clarification metrics** to Key System Metrics (target: 20-30% clarification rate)

### Changed - Module Restructuring (BREAKING)

- **BREAKING:** `clarify_engine.py` and `clarify_patterns.py` moved to `clarification/` module
  - **Old imports:** `from clarify_engine import request_clarification`
  - **New imports:** `from clarification import execute_workflow, request_clarification`
- Updated `application_services` structure in project-context.json:
  - Added `tech_stack` field (replaces `technology`)
  - Added `namespace` field for service location
  - **Removed** `status` field (dynamic state must be verified in real-time, not stored in SSOT)
- Service metadata now shows only static information: `tech_stack | namespace | port`

### Fixed

- Import paths in `tests/tools/test_clarify_engine.py` updated to new module structure
- Service metadata test updated to reflect removal of dynamic status field
- All 20 unit tests passing with new module structure

### Migration Guide for v2.3.0

```python
# Before (v2.2.x)
from clarify_engine import request_clarification, process_clarification

# After (v2.3.0)
from clarification import execute_workflow

# Simple usage
result = execute_workflow(user_prompt)
enriched_prompt = result["enriched_prompt"]
```

---

## [2.2.3] - 2025-11-11

### Fixed - Deterministic Project Context Location

- **context_provider.py**
  - Always reads `.claude/project-context/project-context.json` (no fallback to legacy paths)
  - Removed legacy auto-detection logic and unused imports
  - Prevents "Context file not found" errors when projects only use the new structure
- **templates/CLAUDE.template.md**
  - Rule 1 clarifies when to delegate vs. self-execute
  - Rule 2 explicitly documents the `context_provider.py --context-file .claude/project-context/project-context.json …` invocation
  - Workflow summary now references orchestration docs after the table (cleaner render)

### Changed - CLI Documentation & Version Alignment

- **README.md / README.en.md**
  - Documented the exact `npx` commands (`npx gaia-init` / `npx @jaguilar87/gaia-ops`) and clarified installation steps
  - Updated "Current version" badges to **2.2.3**
- **package.json**
  - Bumped package version to `2.2.3`

### Benefits

- No manual tweaks needed to point `context_provider.py` at the correct project context
- CLAUDE template now tells the orchestrator exactly how to invoke the context provider
- README instructions reflect the real CLI entry points, reducing confusion for new installs

---

## [2.2.2] - 2025-11-11

### Added - Pre-generated Semantic Embeddings

- **NEW:** Included pre-generated intent embeddings in package (74KB total)
  - `config/intent_embeddings.json` (55KB) - Semantic vectors for intent matching
  - `config/intent_embeddings.npy` (19KB) - Binary embeddings for fast loading
  - `config/embeddings_info.json` (371B) - Metadata about embeddings

### Changed - Semantic Routing Now Works Out-of-the-Box

- **Semantic matching enabled by default:** No manual setup required
- **Routing accuracy improved:** Ambiguous queries now route correctly using semantic similarity
- **Example improvement:**
  ```
  Query: "puede decirme el estado de los servicios de tcm?"
  Before: devops-developer (keyword "ci" - incorrect)
  After: gitops-operator (semantic matching - correct)
  ```

### Fixed - Directory Structure Consistency

- **Consolidated `configs/` into `config/`:** All configuration and data files now in single directory
- **Updated tool references:**
  - `tools/semantic_matcher.py`: Updated embeddings path (configs/ → config/)
  - `tools/generate_embeddings.py`: Updated output path (configs/ → config/)
  - All documentation updated to reference correct paths

### Fixed - Test Suite (254 tests, 100% passing)

- **tests/system/test_configuration_files.py:**
  - Updated to validate `templates/settings.template.json` (package contains template, not installed settings.json)
  - Tests now reflect npm package structure instead of installed project structure

- **tests/system/test_directory_structure.py:**
  - Completely rewritten for npm package validation
  - Tests now verify package directories (agents/, tools/, config/, templates/, bin/)
  - Removed tests for installed-project structure (session/, .claude/ name)
  - Added comprehensive tests for all package subdirectories (agents, tools, hooks, config, speckit)

- **tests/tools/test_clarify_engine.py:**
  - Fixed import paths (tests/tools → gaia-ops/tools)
  - Made emoji checks flexible (accepts any emoji, not just 📦)
  - All 32 clarify_engine tests now pass

- **tests/tools/test_context_provider.py:**
  - Updated troubleshooter contract test (application_services is optional, not required)
  - Fixed invalid_agent test expectation (now correctly exits with code 1)

- **tools/context_provider.py:**
  - Changed behavior for invalid agents: now exits with code 1 (was: warning + empty contract)
  - Better error messages: "ERROR: Invalid agent" instead of "Warning: No contract found"

### Benefits

- Zero configuration: Semantic routing works immediately after installation
- Better routing: Handles ambiguous queries with 6x higher confidence
- Consistent structure: All config files in one place (`config/`)
- Smaller package: Embeddings optimized for size (74KB vs 5MB unoptimized)
- Regeneration optional: Users can regenerate with `python3 .claude/tools/generate_embeddings.py` if needed
- Test coverage: 254 tests passing (0 failures)

---

## [2.2.1] - 2025-11-10

### Fixed - Documentation Consistency

- **README.md & README.en.md:**
  - Updated version numbers from 2.1.0 → 2.2.0
  - Corrected package structure (hooks/, templates/, commands/)
  - Fixed hooks/ listing: now shows actual Python files (pre_tool_use.py, post_tool_use.py, etc.) instead of non-existent pre-commit
  - Fixed templates/ listing: removed non-existent code-examples/, listed actual files (CLAUDE.template.md, settings.template.json)
  - Added context-contracts.gcp.json and context-contracts.aws.json to config/ section
  - Removed CLAUDE.md and AGENTS.md from package root (only templates exist)
  - Added speckit/ directory to structure

- **config/AGENTS.md:**
  - Updated all references: `.claude/docs/` → `.claude/config/`
  - Fixed quick links and support documentation paths

- **config/agent-catalog.md:**
  - Updated all 5 context contract references: `.claude/docs/` → `.claude/config/`

- **index.js:**
  - Deprecated `getDocPath()` function with console warning
  - Function now redirects to `config/` directory instead of non-existent `docs/`
  - Added JSDoc @deprecated annotation

- **README.en.md (Documentation section):**
  - Removed broken reference to `./CLAUDE.md` (file not in package)
  - Fixed all documentation links: `./docs/` → `./config/`
  - Updated to match actual config/ directory structure

- **speckit/README.en.md:**
  - Removed 3 non-existent commands: speckit.clarify, speckit.analyze-plan, speckit.constitution
  - Updated command count: 9 → 7 actual commands
  - Removed references to non-existent tasks-richer.py tool
  - Removed entire sections for non-existent templates (data-model-template.md, contracts-template.md)
  - Updated tool files list with actual tools (task_manager.py, clarify_engine.py, context_provider.py)
  - Fixed all code examples to use only existing commands

- **tools/context_provider.py:**
  - Added auto-detection for project-context.json location
  - Honors GAIA_CONTEXT_PATH environment variable
  - Falls back through common locations (.claude/project-context.json, .claude/project-context/project-context.json)
  - Fixes agent routing failures when project-context.json is in non-legacy location

- **package.json:**
  - Fixed `npm test` script (was calling non-existent pytest tests)
  - Now echoes informative message about fixture availability

- **Agent Branding Unification:**
  - Renamed `agents/claude-architect.md` → `agents/gaia.md` (aligns with gaia-ops package name)
  - Renamed `commands/gaina.md` → `commands/gaia.md` (unified as `/gaia` command)
  - Updated all references in README.md, README.en.md, and agents/gaia.md
  - Complete branding consistency: package name, agent name, and command name all use "gaia"

### Benefits

- Accurate documentation: All paths and structures match actual package contents
- No broken links: References point to existing files
- Clear API: Deprecated functions clearly marked
- User trust: Documentation matches reality
- npm test passes: No false failures

---

## [2.2.0] - 2025-11-10

### Added - Unified Settings Template & Auto-Installation

- **NEW:** Created unified `templates/settings.template.json` (214 lines)
  - Merged functionality from `settings.json` + `settings.local.json`
  - Includes all hooks (PreToolUse, PostToolUse, SubagentStop)
  - Complete permissions (75+ allow, 9 deny, 27 ask entries)
  - Full security tier definitions (T0-T3)
  - Environment configuration

- **Auto-Installation:** `gaia-init.js` now automatically generates `.claude/settings.json`
  - Added `generateSettingsJson()` function
  - Integrated into installation workflow (Step 6.5)
  - Projects get complete settings from day 1

### Removed - Dead Code Elimination

- **CLAUDE.md** from package root (only template exists now)
- **templates/code-examples/** (321 lines - never imported or executed)
  - `commit_validation.py`
  - `clarification_workflow.py`
  - `approval_gate_workflow.py`
- **templates/project-context.template.json** (126 lines - unused, installer generates programmatically)
- **templates/project-context.template.aws.json** (128 lines - never used)
- **package.json:** Removed `CLAUDE.md` from files array

### Changed - Package Consistency

- **templates/CLAUDE.template.md:**
  - Updated all references: `.claude/docs/` → `.claude/config/`
  - Updated package name: `@aaxis/claude-agents` → `@jaguilar87/gaia-ops`
  - Removed code-examples reference (no longer exists)

- **README.en.md:**
  - Updated API examples to use `@jaguilar87/gaia-ops`
  - Changed `getDocPath()` → `getConfigPath()` (correct function)

- **index.js:**
  - Updated header and JSDoc comments with new package name
  - Updated example usage

- **agents/gaia.md:**
  - Updated system paths to reflect gaia-ops package structure
  - Clarified symlink architecture and layout

### Improved - Package Quality

- **Reduced template bloat by 57%:** 882 lines → 378 lines (504 lines removed)
- **Single source of truth:** One settings template instead of scattered config
- **Cleaner architecture:** Only actual templates remain in `templates/`
- **Better defaults:** Projects start with complete, production-ready settings

### Benefits

- Unified configuration: Everything in one settings.json file
- Automatic setup: No manual settings configuration needed
- Smaller package: 57% reduction in template code
- Flexibility maintained: Users can still create `settings.local.json` for overrides
- Package consistency: All references use correct package name

---

## [2.1.0] - 2025-11-10

### Added - Provider-Specific Context Contracts

- **NEW:** Created separate contract files per cloud provider
  - `config/context-contracts.gcp.json` - GCP-specific contracts
  - `config/context-contracts.aws.json` - AWS-specific contracts
  - Ready for `context-contracts.azure.json` (future)

- **Auto-Detection:** `context_provider.py` now automatically:
  1. Detects cloud provider from `metadata.cloud_provider`
  2. Falls back to inferring from field presence (`project_id` → GCP, `account_id` → AWS)
  3. Loads the correct contract file
  4. Validates against provider-specific requirements

- **Test Fixtures:** Added sample contexts for testing
  - `tests/fixtures/project-context.gcp.json`
  - `tests/fixtures/project-context.aws.json`

### Changed

- **Context Provider:** Updated `tools/context_provider.py`
  - Added `detect_cloud_provider()` function
  - Added `load_provider_contracts()` function
  - Updated `get_contract_context()` to accept provider contracts
  - Legacy contracts remain for backward compatibility

- **Field Names:** Standardized provider-specific fields
  - GCP: `project_details.project_id` (no change)
  - AWS: `project_details.account_id` (was `aws_account`)
  - Installer updated to generate correct field names

- **Templates:** Created AWS-specific template
  - `templates/project-context.template.aws.json`
  - Matches AWS naming conventions (EKS, RDS, ECR, etc.)

- **Documentation:** Updated `config/context-contracts.md`
  - Added "Provider-Specific Contracts" section
  - Documented how provider detection works
  - Explained benefits of provider-specific approach
  - Version bumped to 2.1.0

### Benefits

- Clarity: Field names match cloud provider terminology
- Simplicity: No complex conditional validation logic in agents
- Extensibility: Adding Azure = create one JSON file (15 minutes)
- Agents Stay Agnostic: Agents use pattern discovery, don't need provider logic
- Single Source of Truth: Orchestrator selects the right contract

### Backward Compatibility

- Legacy support maintained: If provider-specific contracts don't exist, falls back to hardcoded contracts
- Existing projects: Continue to work without changes
- Migration: Optional, but recommended for clarity

---

## [1.4.0] - 2025-11-10

### Changed - BREAKING: Complete Installer Redesign

- **NEW FLOW:** Directories first, context second (much more logical!)
  1. Ask for directories (gitops, terraform, app-services) - ALWAYS
  2. Ask for project context repo - OPTIONAL
  3. If NO context: Ask basic questions to create project-context.json
  4. If YES context: Use that configuration and done!

### Improved

- **Clearer Purpose:** Context repo is now clearly optional
- **Better Fallback:** If no context exists, creates a basic one with minimal info
- **All Fields Optional:** Can leave everything empty if you don't know yet
- **Logical Order:** Ask for what you always need first (paths), then optional context

---

## [1.3.6] - 2025-11-10

### Fixed

- **Installer:** Skip questions when project context already has the answers
- **Smart Detection:** Only ask what's missing or needs confirmation (paths)
- **User Experience:** Show config summary when context is loaded
- **Directory Creation:** Auto-create missing directories without prompting

### Changed

- When project context loads successfully, only asks to confirm/adjust paths
- Cloud provider, credentials, region, and cluster name auto-applied from context
- Clearer feedback showing what was loaded from project context
- Missing directories (gitops, terraform, app-services) now created automatically

---

## [1.3.5] - 2025-11-10

### Added

- **Smart Installer Flow:** Project context repo now asked FIRST, with auto-population of all config
- **Input Sanitization:** Handles "git clone <url>" pastes automatically (extracts just URL)
- **Auto-Configuration:** Parses project-context.json and pre-fills all wizard questions
- **Better Error Messages:** Clear troubleshooting tips for git clone failures (SSH keys, access, URL)

### Changed

- **Wizard Question Order:** Project context moved from last to first question
- **User Experience:** Reduced manual input when project context exists
- **Clone Strategy:** Validates project context early, then sets up in final location
- **Error Handling:** Installation continues even if project context clone fails

---

## [1.3.4] - 2025-11-10

### Fixed

- **Installer:** Removed incorrect AGENTS.md symlink creation in project root during installation
- **Documentation:** AGENTS.md now only accessible via `.claude/config/AGENTS.md` as intended
- **Package Quality:** Excluded Python cache files (`__pycache__/`) from published package

### Changed

- **README.md:** Updated project structure documentation to reflect correct AGENTS.md location
- **README.en.md:** Updated project structure and corrected package references
- **Package Size:** Reduced from 911.7 kB (93 files) to 660.7 kB (77 files) - 27% reduction

### Added

- **Package Metadata:** Added `homepage` and `bugs` fields to package.json for better npm discovery
- **Badges:** Added npm version, license, and Node.js version badges to README files
- **CI/CD:** Created GitHub Actions workflow for automated npm publishing
- **.npmignore:** Added file to exclude development artifacts from package
- **Cleanup Script:** Added `npm run clean` to remove Python cache files automatically
- **Pre-publish Hook:** Added `prepublishOnly` script for automatic cleanup before publishing

---

## Versioning Policy

### Version Number Format: MAJOR.MINOR.PATCH

- **MAJOR:** Breaking changes to orchestrator behavior (requires agent updates, system changes)
- **MINOR:** New features, sections, or substantial improvements (backward compatible)
- **PATCH:** Bug fixes, clarifications, typos (backward compatible)

### Examples

- Adding new agent: MINOR (e.g., 2.0.0 → 2.1.0)
- Changing core principle: MAJOR (e.g., 2.1.0 → 3.0.0)
- Fixing typo in docs: PATCH (e.g., 2.1.0 → 2.1.1)
- Refactoring structure (like 2.0.0): MAJOR (changed from monolith to modular)

---

## Maintainers

- **Primary:** Jorge Aguilar (GitHub [@metraton](https://github.com/metraton))
- **Contributors:** Claude Code Agent Swarm

---

## License

Internal documentation for Aaxis RnD team. Not for external distribution.
