# Gaia Installation Guide

This guide will help you install and configure Gaia in your project. The process is non-invasive and takes less than 5 minutes.

## 🎯 What is Gaia?

Gaia is a system of specialized AI agents that automate DevOps tasks. Think of it as having a team of experts (Terraform, Kubernetes, GCP, AWS) working together, coordinated by an intelligent orchestrator.

Gaia ships as a **single, unified plugin** named `gaia` — one artifact carrying the full orchestrator, all agents, all skills, all hooks, all tools, and all config. It is distributed as the `@jaguilar87/gaia` npm package; that same package root IS the Claude Code plugin (declared in `.claude-plugin/marketplace.json` with `source: "."` -- the repository root -- and no version in the entry; the version is the one in `.claude-plugin/plugin.json`), so there is no separate `dist/` bundle.

---

## 🚀 Installation

Gaia reaches an install folder through **four channels**, the same four [README.md](./README.md) lists: the npm/pnpm package wired into Claude Code with `gaia install` (Surface 1), the Claude Code plugin from `gaia-marketplace` (Surface 2), OpenCode on the same package (Surface 3), and Codex on the same package (Surface 4). Pick the one that matches the host you run.

`gaia install` run without `--channel` picks the channel itself and never asks. It reuses the channels the install manifest recorded. If none are recorded it wires `npm`. Either way it adds `opencode` when the folder has an `opencode.json`, and `codex` when it has a `.codex` folder. When the Gaia plugin is enabled for the folder, the plugin owns Claude Code: install wires no `npm` channel and removes the npm hook entries left in `.claude/settings.local.json`. `gaia dev` still takes `--channel` explicitly, and an explicit `--channel` overrides the choice above. The package channel (`npm`) and the plugin exclude each other in one install folder, because each registers Gaia's hooks with Claude Code: installing one where the other is present fails, naming the channel it found and the command that removes it (`claude plugin uninstall <plugin> --scope <scope>` for the plugin, `gaia uninstall --workspace <folder>` for the package, with `--channel npm` when OpenCode is recorded beside it). OpenCode and Codex join either, and `gaia uninstall --channel opencode` or `--channel codex` removes one on its own.

**Upgrading from 5.3 or 5.4.** Install the new package version, then run `gaia install` once with no options. It does everything in that one run:

- **Database.** It backs up the database to `backups/` beside it and checks the copy: `integrity_check` must pass and every table must hold the same row count. It prints the backup's path, then applies the pending migrations in one transaction, including the ones that rewrite existing rows. No consent command is needed. If the backup does not check out, nothing is migrated. If a migration fails, the transaction rolls back and the database stays exactly as it was. A database newer than the package is refused and left untouched. When another install on the machine already migrated `gaia.db` past this one, every session of the older install opens with one line saying it is behind the database, whether it still writes or refuses every write, and the update command for its channel.
- **Old data.** Files 5.x kept under `.claude/logs`, `.claude/events`, `.claude/memory` and `.claude/session` move into the Gaia data dir. A file that already exists there with different content stays where it is, and so does its folder. The 5.x JSON grants under `.claude/cache/approvals/` are deleted; other files in that folder are kept.
- **Old launcher.** Install writes no `~/.local/bin/gaia` launcher and leaves one an earlier install wrote where it is: `gaia doctor` names it under "Stale launcher" with the command that removes it, and `gaia uninstall` removes it when it runs this folder's copy. A file there that Gaia did not write is never touched.

Your shell profile is never edited, and only one install runs at a time (`install.lock` beside the database). Running `gaia install` again changes nothing. `gaia migrate apply` on its own still asks for `--consent-chain` before a migration that rewrites existing rows.

### Surface 1: npm / pnpm

Requires `python3` >= 3.12 on `PATH` (the CLI and every hook run on it). On Windows, Claude Code's hooks also need Git for Windows, whose `sh` starts them. Gaia finds it even when `sh` is not on the PowerShell `PATH`: `CLAUDE_CODE_GIT_BASH_PATH` (in the environment or a settings file's `env`), `git` on `PATH`, or the standard Git for Windows folders; `gaia install`, `gaia update` and `gaia doctor` print the `sh` they found and how. An OpenCode-only install does not need Git Bash.

From the folder you install in, install the package, then wire that folder with `gaia install --channel npm`. Installing is one step; declaring a workspace is another, run afterwards (see [Declare a workspace, then scan it](#declare-a-workspace-then-scan-it)). A local install puts the CLI in `node_modules/.bin/`, not on your `PATH`, so it is invoked through the package manager:

```bash
npm install @jaguilar87/gaia@<version> --save-exact   # or: pnpm add @jaguilar87/gaia@<version> --save-exact
npx gaia install --channel npm    # or: pnpm exec gaia install --channel npm
```

`<version>` is the exact release, such as `5.10.0`; `--save-exact` keeps `package.json` on it instead of a range. Gaia puts no `gaia` on your terminal's `PATH`: a session in this folder puts its own `bin/gaia` first on the `PATH` of the commands it runs, and from a terminal the folder's copy is `npx gaia`, the form the examples below write.

**There is no `postinstall` hook.** The install is deliberately non-invasive (npm and pnpm both handle it identically — pnpm ignores lifecycle scripts by default, so relying on `postinstall` would have been fragile). Two things bootstrap on demand instead:

- The database `~/.gaia/gaia.db` is created **lazily on the first `gaia` CLI use** (`_ensure_db_bootstrapped` in `bin/gaia`). You do not have to run anything special — the first `gaia` command you run seeds it.
- The install folder's `.claude/` structure (symlinks + `settings.local.json` + registry + `gaia-manifest.json`) is written by `gaia install`. Once Gaia's hooks run in a folder, SessionStart also writes there on every session (`run_first_time_setup` in `hooks/modules/core/plugin_setup.py`): it creates `plugin-registry.json` if missing, in the plugin data dir (`CLAUDE_PLUGIN_DATA`, else `.claude/`), merges Gaia's permissions and attribution into `.claude/settings.local.json`, and syncs the npm channel's hook entries into that same file. The only link it creates or repairs is `.claude/hooks` (`ensure_workspace_hooks_link` in `hooks/modules/core/workspace_bootstrap.py`).

After install, `npx gaia doctor` verifies the result. If a bootstrap or wire-up step fails, `~/.gaia/last-install-error.json` is written with the diagnostic.

### Surface 2: Claude Code plugin

Claude Code consumes the plugin from GitHub: the marketplace is the `metraton/gaia` repository and its `gaia` entry has `source: "."`, so the plugin is the code of whatever branch or tag you add the marketplace from (`metraton/gaia#v<version>` for a release; the default branch when no ref is given). From the folder you install in, add the marketplace (`gaia-marketplace`) and install the single plugin:

```bash
claude plugin marketplace add metraton/gaia --scope local
claude plugin install gaia@gaia-marketplace --scope local
```

Both commands need `--scope local`: Claude Code's default scope is your user, which would register Gaia in every folder of the machine. Local scope records the marketplace and the plugin in the folder's `.claude/settings.local.json`.

The marketplace route loads the agents, skills and hooks, and it does write into the install folder (it declares no workspace): the plugin's first session merges Gaia's permission set (the `permissions` allow list; it writes no ask or deny rule, and removes the deny rules releases up to 5.5 wrote while keeping yours), the hidden `attribution` setting and, when the file does not set it, `autoCompactEnabled: true` into `.claude/settings.local.json` (`setup_project_permissions` in `hooks/modules/core/plugin_setup.py`), links `.claude/hooks`, then asks for `/reload-plugins` or a restart. Its sessions record those writes in `.claude/gaia-manifest.json`, the same manifest `gaia install` keeps, so `gaia uninstall` reverts them (see Uninstallation). What the plugin does **not** do is put the `gaia` CLI on your terminal's `PATH` (the orchestrator runs the plugin's own `bin/gaia`) or create the other `.claude/` links and `opencode.json`: those come from Surfaces 1 and 3. The hooks run as `sh "${CLAUDE_PLUGIN_ROOT}/hooks/launch.sh" "${CLAUDE_PLUGIN_ROOT}/hooks/<entrypoint>.py"`; the launcher uses the first of `python3`, `python` or `py -3` that is Python 3, so a Python >= 3.12 under any of those names must be on `PATH` on this route too.

Auto-update is off by default for third-party marketplaces, so a new release does not reach you on its own. Take it as described in [Update Process](#update-process): a marketplace pinned to a tag stays on that tag until its declared ref changes, so `claude plugin marketplace update` alone may install nothing new.

For a pre-release dry-run of the plugin surface without publishing, pack the exact tarball and validate the extracted root headless:

```bash
npm run gaia:plugin-dryrun   # pack -> temp extract -> structural asserts + `claude plugin validate`
```

On the plugin surface, Claude Code reads hooks from the package root's `hooks/hooks.json`; `.claude-plugin/plugin.json` carries the plugin's identity and version, not the hooks. Both are generated from `build/gaia.manifest.json` at pack time, and neither is read from `settings.local.json`.

### Surface 3: OpenCode

OpenCode runs on the same package as Surface 1. From the folder you install in (declaring a workspace is a separate step afterwards):

```bash
npm install @jaguilar87/gaia@<version> --save-exact   # or: pnpm add @jaguilar87/gaia@<version> --save-exact
npx gaia install --channel opencode
```

`--channel opencode` writes `opencode.json` pointing at the packaged `opencode/` directory, whose `index.ts` OpenCode 2 loads, instead of touching `.claude/`, so it can be added beside either Claude Code channel. A new release arrives the same way as on Surface 1: install the new package version, then `npx gaia update`, which re-wires every channel `gaia install` recorded in `.claude/gaia-manifest.json` and fails naming `gaia install` when none is recorded. Running `gaia install` itself instead also works: it reuses the recorded channels and picks one when none is recorded.

Each Gaia agent in `opencode.json` carries a permission map that denies every tool its Gaia definition does not list. To give an agent another tool, such as one of your MCP servers', write the rule in `.opencode/opencode.json`, which OpenCode merges over `opencode.json` and Gaia never writes:

```json
{"agent": {"developer": {"permission": {"tracker_get_issue": "allow"}}}}
```

An MCP tool's name there is `<server>_<tool>`, with every character other than a letter, a digit, `_` or `-` written as `_`. A rule you add to a Gaia agent in `opencode.json` itself is also kept by `gaia install`, `gaia update`, `gaia dev` and `gaia uninstall`, and so is a rule of Gaia's you made stricter; one you made looser returns to Gaia's value, and to yours when you uninstall. The exception is the first install over a release that kept no record of what it wrote (5.9 and earlier, in a folder with OpenCode alone): there only the rules for tools Gaia never named, such as MCP tools, are kept.

`gaia-operator` lists the Microsoft 365 reads. OpenCode offers them when the server is named `claude_ai_Microsoft_365` under `mcp` in your OpenCode configuration; without that server nothing is offered and nothing is reported. Offering a tool does not sign it: an MCP call that changes something still asks for your signature each time.

OpenCode 1.18.32 runs subagents in the background only when its environment carries `OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true` (or the `OPENCODE_EXPERIMENTAL=true` umbrella); there is no `opencode.json` key for it. Gaia does not edit your shell profile, so add this line to your shell profile (`~/.bashrc`, `~/.zshrc`) and open a new shell before starting OpenCode:

```bash
export OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS=true
```

Without it subagents run in the foreground and resuming a subagent by `task_id` still works. `gaia install --channel opencode` prints the same line, and `gaia doctor` names it, without failing, while the variable is missing.

### Surface 4: Codex

Codex 0.178.0 or later runs on the same package as Surface 1, from Gaia 5.10.0 on. From the folder you will open Codex in:

```bash
npm install @jaguilar87/gaia@<version> --save-exact   # or: pnpm add @jaguilar87/gaia@<version> --save-exact
npx gaia install --channel codex
```

This writes the folder's `.codex/` and nothing in `~/.codex`. Then open Codex in exactly that folder and trust the project and its hooks: until you do, Codex runs without Gaia. Codex opened in another folder, or in a git repository nested inside this one, also runs without Gaia.

On Windows the install works and Gaia's tests with Codex pass in CI, but nobody has confirmed it on a user's machine yet. `gaia install` and `gaia doctor` say so there.

**[CODEX.md](./CODEX.md) is the guide for this host**: what you need on Linux and Windows, the first start, how you sign, what each `gaia doctor` warning asks of you, and how to remove it.

#### The limit of a signature on Codex

**On Codex, a script whose contents Gaia's hooks do not see can forge your approval.** It can write Gaia's database, record an approval you never gave, and so get a command run outside Codex's sandbox. Do not use Gaia on Codex with a repository whose scripts you do not trust.

Why it is possible:

- **Gaia's data folder is writable inside the sandbox.** Gaia's own commands run there and keep their records in it, your approvals included.
- **Gaia checks the command Codex is about to run, not what a program does once it is running.** A build step or a test can start other code that no hook sees.
- **The same script can change other things Gaia relies on:** its list of open sessions, the copy of Gaia installed in the folder, which runs outside the sandbox, or an approval you did give, by using it before the specialist does.

Claude Code and OpenCode have the same direct write to the database. There is no sandbox to escape there: Gaia sets none up, and a script already runs with your user's permissions.

**A false shell is a second way out of the sandbox.** Codex looks up its shell by name on `PATH`, before any Gaia hook runs. A file named `bash`, `sh`, `zsh`, `pwsh`, `powershell` or `cmd`, in a `PATH` folder that Codex can write, can run in place of the real shell, outside the sandbox, and even around a command you signed.

- Gaia refuses a command or an edit that visibly puts such a file there. `gaia doctor` and the start of each session warn when one is already there, or when `PATH` leaves room for one.
- Gaia does not stop a file that a script writes out of its sight, one inside a folder copied or moved whole, one that arrives with a clone, a checkout, an archive or a package install, or one that was there before.
- A few rare commands also get past it: a build that takes the folder and the file name through separate options Gaia does not know, or a runner that enters the `PATH` folder and runs other code there. They are accepted for 5.10.0, because each extra rule also stopped ordinary commands and still left other forms open.
- It already refuses some ordinary commands by mistake. [CODEX.md](./CODEX.md#ordinary-commands-gaia-refuses-by-mistake) lists them, with another form for each.

What still holds, when none of this has happened: a command that changes something, and that Gaia's hooks see, needs your signature. It runs once, exactly as you signed it, for the specialist that asked. A shell inside the sandbox cannot approve through Gaia's own commands.

**On Windows**, tests in CI with Codex's `unelevated` sandbox and a scripted model showed that signed commands run once and only as signed, and that a planted `pwsh` ran outside the sandbox. The forged approval was measured on Linux only; assume it works on Windows too. Codex's other two sandboxes there, `elevated` and `mxc`, have not been measured with Gaia.

This limit is accepted for 5.10.0. Closing it is later work, with no version or date set.

### What Gaia refuses, and what it asks you to sign

Before an agent runs a command, edits a file or calls an MCP server, Gaia reads that call. It lets it run, waits for your signature, or refuses it. A refusal has no signature to give: the message says what to do instead.

| What the agent tries | On which hosts | What happens |
|---|---|---|
| A command that changes something shared or hard to undo: a deletion, a `cp` or `mv`, a change to a cloud service | Claude Code, OpenCode, Codex | It waits for your signature, then runs once, exactly as you signed it |
| An MCP call that changes something, or whose name does not say whether it does | all three | You sign the server, the tool and those exact arguments, for one call. If the arguments carry a password or a token Gaia recognizes, it is refused |
| An edit, with the host's edit tool, of a file that connects Gaia to the host: settings or hooks in `.claude`, `opencode.json`, `.codex/hooks.json` or `.codex/config.toml` | all three | It waits for your signature |
| A shell command that names one of those files, Gaia's database, the `.claude` folder or Gaia's data folder | all three | Refused, unless Gaia knows the program only reads it. The exceptions are below |
| Reading or listing secrets: `.env` files, private keys, the login files of cloud and coding tools | all three | Refused |
| A command or an edit that puts a file with a shell's name in a folder on `PATH` | Codex only, the one that takes its shell from there | Refused |

When a shell command on Gaia's own files is refused:

- **To read one,** use `cat`, `grep`, `jq` or the host's read tool. For the database, use `gaia context query`.
- **To change a file in `.claude`,** use the host's edit tool, which asks for your signature.
- **To change the database,** use the `gaia` command that does it.

**What gets past these checks.** Gaia reads the call, not what a program does once it runs. These stay open in 5.10.0:

- **Scripts.** A build step or a program can change one of these files, or the database, from its own code. If the command shows neither the file nor the change, as with `make build`, Gaia does not stop it. On Codex that also gets around the sandbox, as [the limit above](#the-limit-of-a-signature-on-codex) says. A command that does name the file, such as `python3 build.py .claude/settings.json`, is refused, even when the script only reads it.
- **Commands that run on another machine or in a container,** and paths a command builds while it runs.
- **A whole `.claude` or `.gaia` folder copied over the one in use.** Most of these copies ask or are refused, and a few run. [The table below](#copying-a-whole-claude-or-gaia-folder) says which.
- **A backup put back in short form,** such as `cp .claude/settings.json{.bak,}`. Gaia asks for your signature instead of refusing. Before you sign one, check that you know what the copy holds.
- **Some copies over your other files.** `cp` and `mv` ask. `rsync`, `scp`, `robocopy`, `xcopy` and `unzip` run without asking, even when they overwrite a file.
- **Some reads of secrets.** An ordinary command that hands a secrets file to another program can still run. This version closed the writes first, because one of those can turn Gaia's checks off. Closing these reads is planned for the next version. Until then, keep secrets an agent must not see out of the folders it works in.

#### Copying a whole `.claude` or `.gaia` folder

A copy that lands on the folder in use replaces your settings and hooks, or Gaia's database. In these examples the folder you work in has a `.claude`, and your home has Gaia's `.gaia`.

| What the command does | What happens |
|---|---|
| Brings the folder in, and shows it: `cp -r tpl/.claude .`, `rsync -a tpl/.claude .`, `cp -r bk/.gaia ~/`, `rsync -a bk/.gaia ~/` | It asks for your signature. Before you sign, check what the copy holds |
| Writes onto your `.claude` by its name, or moves one: `cp -r tpl/.claude/. .claude`, `robocopy tpl/.claude ./.claude /e`, `unzip a.zip -d .claude`, `mv tpl/.claude .` | Refused |
| Brings the folder in through a wildcard of `rsync` or `scp`: `rsync -a bk/.* ~/`, `scp -r h:bk/.* ~/` | **It runs without asking** |
| Unpacks, with `unzip`, `7z` or `pax`, an archive that holds the folder: `unzip bk.zip -d ~/`, `7z x bk.zip -o$HOME`, `pax -r -f bk.pax` | **It runs without asking:** the command does not show what the archive holds |
| Takes a copy out with `rsync`: `rsync -a .claude backup/`, `rsync -a ~/.gaia backup/` | It runs |
| Takes a copy out with `cp` or `tar`: `cp -r .claude backup/`, `tar -cf backup.tar .claude` | It asks for your signature |
| Takes `.claude` out with another program: `zip -r backup.zip .claude`, `scp -r .claude /backup/`, `robocopy .claude backup /e`, `xcopy .claude backup /e /i` | Refused, by mistake: use `rsync` or `cp` |
| Leaves `.claude` out of a copy, with a space: `rsync -a --exclude .claude src/ dst/` | Refused, by mistake: write `--exclude=.claude` |

### Footprint

Gaia is registered per folder. A host opened in a folder where Gaia is not installed loads nothing of it, and `gaia install`, `gaia dev` and the plugin's first session refuse the home folder, any folder above it, and the hosts' own user configuration (`~/.claude`, `~/.config/opencode`, `~/.codex`).

| Where | What | Who writes it |
|---|---|---|
| The install folder | `.claude/` links and `settings.local.json`, `.claude/gaia-manifest.json`, `opencode.json`, `.opencode/`, `.codex/`, `node_modules/` | Gaia (`gaia uninstall` reverts it) |
| Gaia's data home, `~/.gaia` | the one database every install folder shares, its backups, the install lock, the session registry, scratch, logs and caches | Gaia |
| The host's own storage | Claude Code's `plugins/` folder (marketplace clones, plugin cache, `installed_plugins.json`) | Claude Code, for any scope |
| The host's own storage | Codex's `~/.codex/config.toml`: that you trusted the folder and its hooks | Codex, when you say so; `gaia uninstall` leaves it |

`gaia doctor` warns when Gaia is registered at user or global scope (a user-scope plugin or marketplace, a global npm copy, a Gaia entry in the global OpenCode config) and names the move into the folder; `gaia doctor --target` plans that move instead of upgrading the global registration.

### Declare a workspace, then scan it

Installing wires the host; it declares no workspace and scans nothing, and neither does the plugin's first session. A workspace exists only when you declare it, and its projects are found by the scanner:

```bash
npx gaia workspace declare <name> <path>            # e.g. npx gaia workspace declare personal ~/code/personal
npx gaia scan --workspace <name> <path>             # <path> defaults to the current directory
npx gaia scan --workspace <name> <path> --dry-run   # reports the classification, writes nothing
```

Outside every declared workspace, `gaia install` and the session start print `<folder> is not inside a declared workspace.` followed by `Declare one with: gaia workspace declare <name> <path>`. `gaia scan` only indexes: it never installs Gaia, creates links or declares a workspace, and applying it to an undeclared name is refused. What counts as a project, a group and the owning workspace, and what happens when a repository moves or is cloned twice, is in [README.md, Workspaces, groups and projects](./README.md#workspaces-groups-and-projects).

---

## 🔄 How Installation Works

### Installation Flow

```
User runs: npm install @jaguilar87/gaia@<version> --save-exact
           (or: pnpm add @jaguilar87/gaia@<version> --save-exact)
        ↓
(no postinstall — nothing runs automatically)
        ↓
User runs: npx gaia install --channel npm    (nothing else wires the folder)
        ↓
[Bootstrap] first `gaia` use runs scripts/bootstrap_database.py (lazy)
   - Seeds ~/.gaia/gaia.db with current schema
   - Seeds agent rows and permissions
        ↓
[Install] creates .claude/ structure
   Creates 6 directory symlinks to the gaia package:
     .claude/agents   → node_modules/.../agents
     .claude/tools    → node_modules/.../tools
     .claude/hooks    → node_modules/.../hooks
     .claude/config   → node_modules/.../config
     .claude/skills   → node_modules/.../skills
     .claude/opencode → node_modules/.../opencode
   Plus a file link:
     .claude/CHANGELOG.md → node_modules/.../CHANGELOG.md
        ↓
[Install] merges config files:
   - settings.local.json (hooks + permissions, union merge)
   - plugin-registry.json (installed[].name = "gaia")
        ↓
Validates installation:
  ✅ Symlinks correct
  ✅ DB bootstrapped
  ✅ Valid configuration
        ↓
Ready! Run: npx gaia doctor
Then declare a workspace: npx gaia workspace declare <name> <path>
and index its repositories: npx gaia scan --workspace <name> <path>
```

### Real Installation Example

```
Example: Install + scan in a project with GitOps and Terraform

1. User: pnpm add @jaguilar87/gaia@5.8.0 --save-exact   (no postinstall runs)
   ↓
2. User: pnpm exec gaia install --channel npm
   ✅ ~/.gaia/gaia.db bootstrapped (lazy, on first `gaia` use)
   ✅ .claude/ created
   ✅ 6 directory symlinks + CHANGELOG.md link created
      (agents, tools, hooks, config, skills, opencode)
   ✅ settings.local.json merged
   ✅ plugin-registry.json written (name: gaia)
   ✅ workspace: the declared workspace holding the folder,
      or "Declare one with: gaia workspace declare <name> <path>"
   ↓
3. Result -- next steps:
   1. Run: pnpm exec gaia doctor
   2. Run: pnpm exec gaia workspace declare work ~/work
      and: pnpm exec gaia scan --workspace work ~/work
   3. Run: claude
   4. Ask: "Show me GKE clusters"
```

---

## ⚙️ Installation Options

The options each command accepts are the ones its `--help` prints; the ones this guide uses:

```
gaia install [--channel {npm,opencode,codex}] [--workspace W]
                                 # bootstrap DB + wire the install folder (no postinstall)
gaia update                      # re-wires the recorded channels after a package upgrade
gaia workspace declare NAME PATH # declare a workspace rooted at PATH
gaia scan --workspace NAME [--dry-run] [root]
                                 # index the git repositories under root
gaia project move PROJECT --into WORKSPACE [--from WORKSPACE] [--dry-run]
                                 # move a project into another declared workspace
gaia uninstall [--channel npm|plugin|opencode|codex] [--workspace W] [--dry-run] [--no-backup]
                                 # revert what install wrote (see Uninstallation)
gaia doctor [--workspace PATH] [--fix]
```

---

## 📦 What Gets Installed?

### Created Structure

```
your-project/
├── .claude/                       ← Created by gaia install
│   ├── agents/ (symlink)          → Agent definitions
│   ├── skills/ (symlink)          → Skill modules
│   ├── tools/ (symlink)           → Orchestration tools
│   ├── hooks/ (symlink)           → Security validations
│   ├── config/ (symlink)          → Configuration (contracts, rules)
│   ├── opencode/ (symlink)        → OpenCode plugin
│   ├── CHANGELOG.md (file link)    → Package changelog
│   ├── gaia-manifest.json         ← Every file, link and key install wrote (uninstall reverts it)
│   ├── plugin-registry.json       ← installed[].name = "gaia"
│   └── settings.local.json        ← Merged hooks + permissions + env
└── node_modules/
    └── @jaguilar87/gaia/          ← npm package (single unified plugin)

~/.gaia/                           ← The data home (GAIA_DATA_DIR relocates it; `gaia paths` prints it)
├── gaia.db                        ← Canonical context, memory, approvals and contracts (SQLite)
├── backups/                       ← Verified copies: before a migration or restore, and `gaia migrate backup`
├── snapshots/                     ← gzip snapshots: uninstall, and SessionStart at most once per 24 h
└── logs/                          ← Hook audit logs, shared by every channel
```

Six directory symlinks (`agents`, `tools`, `hooks`, `config`, `skills`, `opencode`) plus one `CHANGELOG.md` file link — the canonical list is `_SYMLINK_NAMES` + `_SYMLINK_FILES` in `bin/cli/_install_helpers.py`. Pending approvals are rows in `~/.gaia/gaia.db`, read with `gaia approvals pending`; nothing about them is written under `.claude/`.

Project context (stack, GitOps layout, Terraform layout, etc.) lives in `~/.gaia/gaia.db`, not in `.claude/project-context/`. `npx gaia scan --workspace <name>` re-indexes it and `npx gaia context show` inspects it.

**Wire-up verification:** after install, the same checklist applies to every install mode (live, npm-sandbox, plugin, registry). See `skills/gaia-verify/SKILL.md` → "Wire-up checklist".

---

## 📚 Documentation Available After Installation

Once installed, you have access to **complete documentation** in each directory:

### Directory READMEs

```
.claude/
├── agents/README.md      the orchestrator and 8 specialists (platform-architect, gitops-operator, etc.)
├── skills/README.md      40 skills
├── config/README.md      Contracts, git standards, surface routing
├── hooks/README.md       Hook scripts (primary + event handlers)
└── tools/                Context, memory, validation, review

node_modules/@jaguilar87/gaia/
└── bin/README.md         The gaia CLI and its subcommands (bin/ is not linked into .claude/)
```

---

## ✅ Post-Installation

### 1. Verify Installation

```bash
# Check created structure
ls -la .claude/

# Should show symlinks:
# agents -> ../node_modules/@jaguilar87/gaia/agents
# tools -> ../node_modules/@jaguilar87/gaia/tools
```

### 2. Review Generated Configuration

```bash
# View project context (stored in DB)
npx gaia context show

# View settings
cat .claude/settings.local.json
```

### 3. Start Claude Code

```bash
claude
```

### 4. Test the System

```bash
# In Claude Code, try:
"Show me GKE clusters"
"List deployments in production namespace"

# Or, from the terminal, refresh the project context:
npx gaia scan --workspace <name>
```

---

## 🔄 Package Updates

### ⚠️ Files That Get Overwritten

When you update `@jaguilar87/gaia`, these files are **regenerated from templates**:

| File / Store | Behavior | Recommended Action |
|------|----------|-------------------|
| `.claude/settings.local.json` | ✅ **Union merged** -- never removes user config | Safe |
| `~/.gaia/gaia.db` | ✅ **Migrated in place** -- schema bumped, data preserved | Safe |
| `.claude/logs/` | ✅ **Preserved** | Safe |
| Other `.claude/` files | ✅ **Auto-updated via symlinks** | Safe |

Orchestrator identity lives in `agents/gaia-orchestrator.md` and is activated via `settings.json: { "agent": "gaia-orchestrator" }` -- no `CLAUDE.md` is generated.

### Update Process

On one machine Gaia should be one version, from one declared source, in every channel present, all on one database. Gaia reads that state and names the steps; it runs none of them:

```bash
gaia doctor --channels --workspace <folder>        # declared, registered, installed, running per channel
gaia doctor --target <version> --workspace <folder>  # each gap and the host command or edit that closes it
# run those steps, one at a time, from the folder each names
gaia doctor --channels --workspace <folder>        # exit 0 aligned, 1 leftovers, 2 split
```

- **One route for a release candidate and a stable.** The plugin is pinned to the tag `v<version>` and npm installs the exact `<version>` (`--save-exact`). Never use `@latest` or `@rc`: for several minutes after a publish they still name the previous release.
- **The plugin moves by its declared ref.** The view names the settings edit and a `claude plugin marketplace add` spelled exactly as declared, then `claude plugin update <key> --scope <scope>` at each install's scope from its project folder. Never remove the marketplace to update it: that deletes the cache running sessions load from and uninstalls the plugin.
- **npm, OpenCode and Codex.** After the exact install, the new copy's own `gaia update` re-wires the channels the install manifest recorded. For OpenCode that regenerates `opencode.json`'s agent block as well as the plugin entry.
- **The data.** Every upgrade of gaia.db first writes a verified backup, then runs the whole chain in one transaction. A chain that only adds structure applies on its own. A chain that reaches rows that already exist applies on its own under `gaia install` and `gaia update` once the backup verifies; the plugin's session start and a plain `gaia migrate apply` stop on it and name `gaia migrate apply --consent-chain vA..vB`. A chain with a breaking migration is refused by `gaia install` and `gaia update` while another Gaia copy on the machine would be left unable to write the database; the refusal names each copy and the `gaia doctor --target <version>` steps that upgrade it, and `--accept-stranding` migrates anyway. `gaia migrate plan` shows the chain, the consent it needs and the backups on hand, and `gaia migrate restore --from <backup>` puts one back.

Then restart the host, or `/reload-plugins` for the plugin.

### When the update fails

Usually the reader here is an agent installing Gaia for a user. A failed step is where its work continues, not where it ends: every failure of `gaia install`, `gaia update` and `gaia migrate` names the next command, and the agent runs it.

1. **A refusal to strand another copy.** Run the `gaia doctor --target <version>` steps it names for each copy, then re-run the refused command.
2. **A failure on the database: diagnose, with no signature.** `gaia migrate diagnose` opens the database read-only, replays the pending chain on a verified scratch copy inside a transaction that is always rolled back, and prints each step's result, the failing step (`vN-1->vN` and its file), the SQLite error and the commands left. It exits non-zero when the chain cannot apply; `--json` prints the same as one object.
3. **Back up.** `gaia migrate backup` writes one verified copy that is never pruned and prints its path; it asks for a signature, like `apply` and `restore`.
4. **Take the route diagnose printed.** `gaia migrate apply`, with `--consent-chain vA..vB` when it names one, when the chain applies on the copy. A Gaia at the schema it names when the database is ahead of this install, through `gaia doctor --target <version>`. `gaia migrate restore --from <backup>` where a failure names a backup to put back.
5. **Check and report.** `gaia doctor --channels` shows where each channel ended. The report says what ran, where each channel is now and where the backup is.

When diagnose finds no automatic route, the database is left as it was. Keep the backup from step 3 and the ones `gaia migrate plan` lists, and report with the output of `gaia migrate diagnose --json`. No Gaia command yet rebuilds a clean database from a backup; until one does, the backup is what holds the data, and the report says so.

### Upgrading from an older Gaia

Moving from an older release, take it out cleanly and install the new one fresh. Your memory, briefs and plans live in the database and carry over.

1. Keep a verified copy of the database: `gaia migrate backup` prints where it wrote it (`backup written and verified (...): <path>`). A Gaia older than this command has none: its next `gaia install` writes the `pre-migrate` backup in step 4 instead.
2. In each folder Gaia is wired into, run `gaia uninstall`. Then remove the old package with `npm uninstall @jaguilar87/gaia` in that folder (and `npm uninstall -g @jaguilar87/gaia` if an older guide had you install it globally). On the plugin, run `claude plugin uninstall gaia@gaia-marketplace --scope local` from the folder instead.
3. Install the new version in each folder, exactly: `npm install @jaguilar87/gaia@<version> --save-exact`, or `claude plugin install gaia@gaia-marketplace --scope local` from the folder on the plugin with the marketplace pinned to `v<version>`.
4. In each folder, run `gaia install`. It backs up the database, checks the backup, updates the database to the new version and prints where the backup is (`backup written and verified: <path>`).

To go back, put the backup back while the new version is still installed: `gaia migrate restore --from <backup>` checks it with `integrity_check` and keeps the database it replaces as a verified `pre-restore` backup. Then install the old version exactly in the folder (`npm install @jaguilar87/gaia@<old version> --save-exact`) and run `gaia install` there. Never copy `gaia.db` by hand: live sessions hold it open, and `restore` copies under the database's lock.

---

## 🛠️ Claude Code Management

### Avoiding Multiple Installations

Gaia **automatically detects** if you already have Claude Code installed and **does NOT reinstall it**.

#### Installation Verification

```bash
# See where Claude Code is installed
which claude

# Should show ONE location:
# ✅ /usr/local/bin/claude (native - recommended)
```

#### If You Have Multiple Installations

Remove the extra copy by hand. (`gaia cleanup` is not for this: it removes Gaia's own links and markers from the install folder and runs data retention.)

```bash
# Remove npm global installation (if exists)
npm -g uninstall @anthropic-ai/claude-code

# Verify only one remains
which claude
claude --version
```

---

## 🐛 Troubleshooting

### Problem: Claude Code Not Found

**Solution:**
```bash
# Verify installation
which claude

# If not found, install via npm
npm install -g @anthropic-ai/claude-code
```

---

### Problem: Multiple Claude Code Installations

**Solution:** remove the extra copy by hand, as in "If You Have Multiple Installations" above.

---

### Problem: Permission Denied on npm global

**Solution (recommended):**
```bash
mkdir ~/.npm-global
npm config set prefix '~/.npm-global'
export PATH=~/.npm-global/bin:$PATH
echo 'export PATH=~/.npm-global/bin:$PATH' >> ~/.bashrc
```

---

### Problem: Symlinks Not Created

**Solution:**
```bash
# Check the diagnostic marker first
cat ~/.gaia/last-install-error.json

# Re-run install (idempotent, re-entrant)
npx gaia install --channel npm

# Or, if the DB itself is missing, just run any gaia command
# (lazy bootstrap re-creates it):
npx gaia doctor
```

For the full symptom → cause → fix table, see `skills/gaia-release/reference.md` → "Diagnostic guide".

---

## 🧹 Uninstallation

Each channel takes back only what it wrote, and `~/.gaia/gaia.db` is never touched: delete `~/.gaia/` yourself if you want the memory gone too.

### Package (Surface 1), OpenCode (Surface 3) and Codex (Surface 4)

Run `gaia uninstall` **before** removing the package, while the CLI still exists. `npm uninstall` does not do it for you: npm >= 7 does not run a package's `preuninstall` script, and pnpm does not run lifecycle scripts by default.

```bash
npx gaia uninstall --dry-run          # shows what reverts, changes nothing
npx gaia uninstall                    # takes back everything in this folder
npx gaia uninstall --channel opencode # beside the plugin: takes back OpenCode only
npx gaia uninstall --channel codex    # takes back Codex only
npm uninstall @jaguilar87/gaia        # or: pnpm remove @jaguilar87/gaia
```

Without `--channel`, `gaia uninstall` takes back every channel the manifest records. `--channel npm|plugin|opencode|codex` takes back one and leaves the others recorded: OpenCode owns `opencode.json` and `.opencode/`, Codex owns `.codex/`, npm or the plugin the rest of the manifest, and the package copy under `node_modules` stays while a remaining channel runs from it. A channel the manifest does not record fails, naming the recorded ones, and changes nothing.

`gaia uninstall` reverts `.claude/gaia-manifest.json`: every file, link and settings key `gaia install` wrote returns to its prior state (`opencode.json` included, and a `~/.local/bin/gaia` launcher an earlier install wrote for this folder's copy), files Gaia did not create are never removed, and a gzip snapshot of the database goes to `~/.gaia/snapshots/` unless `--no-backup`. In a folder with only OpenCode or Codex the manifest is in `.opencode/` or `.codex/`. Do not delete `.claude/` by hand: it also holds your own settings and anything else you or other tools put there.

It also removes what the package manager and `gaia dev` left, which the manifest cannot record: the Gaia package under `node_modules` and its `.bin` shim, Gaia's line in `package.json` and `package-lock.json` (your other dependencies stay), the tarballs `gaia dev` cached for the install folder, and hook scratch state. After `gaia dev --channel plugin`, this run and `gaia uninstall --channel plugin` also take back that channel's setup: `gaia@gaia-dev` and the `gaia-dev` marketplace are removed from local scope through the `claude` CLI, `gaia@gaia-dev` leaves `.claude/settings.local.json`, and the build extracted under Gaia's cache (`dev-plugin/<workspace>`) is deleted. Without the `claude` CLI, the two commands to run are listed as left in place and the build stays, so the marketplace never points at a deleted folder. `gaia@gaia-marketplace` gets back the entry it had before `gaia dev` disabled it only when `gaia dev` recorded that entry (a `gaia dev` older than this release did not) and the entry is still the `false` it wrote; otherwise it is left as it is and listed as left in place with the command that enables it, `claude plugin enable gaia@gaia-marketplace --scope local`. A `gaia@gaia-dev` entry with neither the build nor that record is yours and stays. What it cannot fix itself is listed as left in place, with the reason: a `pnpm-lock.yaml` or `yarn.lock` is regenerated by its own package manager, and `.claude/logs` is history you may want. Once it has run, the `npm uninstall` line above finds nothing left to remove. `--dry-run` lists exactly what the real run does.

### Claude Code plugin (Surface 2)

Run `gaia uninstall` in the install folder **before** `claude plugin uninstall`, while the plugin's `gaia` still exists. The plugin does not put `gaia` on your terminal's `PATH`, so run its own copy: `claude plugin list --json` prints an `installPath` for each `gaia@gaia-marketplace` install; take the one installed for this folder (a local-scope install names it in `projectPath`) and run `<installPath>/bin/gaia uninstall` from a terminal in the install folder -- it needs only Python on `PATH`. Inside a Claude Code session in the install folder the same `bin/gaia` is on the Bash tool's `PATH`, so Gaia can run `gaia uninstall` there for you; with the package installed too, `npx gaia uninstall` does the same.

```bash
<installPath>/bin/gaia uninstall --dry-run          # shows what reverts, changes nothing
<installPath>/bin/gaia uninstall                    # reverts the plugin's writes into the install folder
claude plugin uninstall gaia@gaia-marketplace
claude plugin marketplace remove gaia-marketplace   # optional, only to leave Gaia: deletes the cache
```

The plugin's sessions record what they write into the install folder in `.claude/gaia-manifest.json` -- the permissions and `attribution` merged into `.claude/settings.local.json`, the `.claude/hooks` link -- so `gaia uninstall` reverts them, restores the user entries the merge replaced, and keeps what you added since. A plugin install folder from before that record is recognized by Gaia's permissions and attribution.

With OpenCode installed in the same install folder, `gaia uninstall` without a channel removes OpenCode too. Use `gaia uninstall --channel plugin` to take back only the Claude Code side and keep OpenCode, or `--channel opencode` to remove OpenCode and keep the plugin. npm and the plugin share `.claude/`, so uninstalling either takes back every Claude Code entry in the manifest; a plugin still enabled re-records its own writes on its next session.

---

## 💡 Design Principles

Gaia is designed with these principles:

✅ **Minimal** - Only creates what's needed, no duplicates  
✅ **Adaptive** - Auto-detects existing installations  
✅ **Non-invasive** - No postinstall; bootstrap is lazy, works under npm and pnpm alike  
✅ **Safe** - Validates paths and skips reinstalls  
✅ **Clear** - Explicit feedback on each step  
✅ **Documented** - Complete documentation in each directory  

---

## 📞 Support

### Resources

- **Documentation:** [README.md](./README.md), and the README of each folder: [`agents/`](./agents/README.md), [`skills/`](./skills/README.md), [`hooks/`](./hooks/README.md), [`gaia/`](./gaia/README.md), [`config/`](./config/README.md), [`build/`](./build/README.md), [`bin/`](./bin/README.md), [`tests/`](./tests/README.md)
- **Issues:** https://github.com/metraton/gaia/issues
- **Contact:** GitHub [@metraton](https://github.com/metraton) or LinkedIn (linked from the GitHub profile)

### Frequently Asked Questions

**Q: Can I use Gaia in multiple projects?**  
A: Yes. Every git repository is a project, and one install serves them all. Gather them under workspaces you declare (`npx gaia workspace declare <name> <path>`) and index each with `npx gaia scan --workspace <name> <path>`; a repository belongs to the nearest declared workspace that contains it. One database, `~/.gaia/gaia.db`, holds every workspace. See [README.md, Workspaces, groups and projects](./README.md#workspaces-groups-and-projects).

**Q: Do symlinks work on Windows?**  
A: Symlinks need Windows developer mode, the Create symbolic links privilege, or an administrator shell. Without them, `gaia install` copies each directory into `.claude/` instead and records the package version of each copy in `.claude/.gaia-symlink-fallback.json`. On that layout the hooks still reach the database: `hooks/launch.sh` declares every hook it starts a writer of the store, so approvals, the specialists' contracts and the session record work as on a linked install. The next `gaia install` or `gaia update` refreshes a copy whose recorded version differs from the package. `gaia update` also tries a link first for a copy at the package version: once links can be created it replaces the copy with a link and clears its record (`--dry-run` lists it as `copy to link`). While copies remain, `gaia doctor`'s `Symlinks freshness` check warns, naming them and `gaia update`. A Windows junction is treated as a link.

**Q: How do I update only documentation without changing code?**
A: Take the new version as in [Update Process](#update-process); the `.claude/` links point at the new copy once its `gaia update` runs.

---

**Version:** the current release (`version` in `package.json`)
**Last updated:** 2026-12-23
**Maintained by:** Jorge Aguilar
