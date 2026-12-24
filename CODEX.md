# Gaia on Codex

Gaia runs on Codex in the one folder where you install it. This guide takes you from checking what you need to a first session, daily use and removing it again.

Two things to know before you start:

- **On Windows, nobody has confirmed it on a user's machine yet.** The install works there and Gaia's tests pass in CI, with one of Codex's sandbox modes. `gaia install` and `gaia doctor` say this too. See [What is not confirmed yet](#what-is-not-confirmed-yet).
- **Your signature on Codex can be bypassed by a script Gaia does not see.** Read [the limit of a signature on Codex](./INSTALL.md#the-limit-of-a-signature-on-codex) before you open a repository whose scripts you do not trust.

## What you need

| What | Linux | Windows | How to check |
|---|---|---|---|
| Codex 0.178.0 or later | yes | yes | `codex --version` |
| Python 3.12 or later | yes | yes | `python3 --version` |
| Node.js 18 or later, with npm or pnpm | yes | yes | `node --version` |
| `sh` and `timeout` | yes | no | `command -v sh timeout` prints two paths |
| PowerShell 7 | no | yes | `pwsh --version` |

- **An older Codex is refused.** `gaia install` names the version it found and writes nothing. [Upgrade Codex](#upgrade-codex) and run it again. With no `codex` on `PATH` the install goes ahead, and `gaia doctor` warns.
- **Python has to live outside the folder.** Gaia's hooks, the checks Codex runs before each tool call, run outside Codex's sandbox. So Gaia records a Python, and on Linux a `timeout`, that the sandbox cannot replace. A virtual environment inside the folder is fine as long as its Python links to one outside. If Gaia finds none, it says so and writes nothing.
- **PowerShell 7 matters for safety on Windows.** Codex takes the first `pwsh` it finds on `PATH` as its own shell. Without a real one there, it would take any file with that name.

### Upgrade Codex

`codex --version` prints the version of the `codex` that your terminal finds first on `PATH`, which is the one Gaia checks. To upgrade it, use the way you installed it. These are the update commands in [OpenAI's Codex CLI page](https://learn.chatgpt.com/docs/codex/cli):

| Installed with | Command |
|---|---|
| OpenAI's installer, Linux and macOS | `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` |
| OpenAI's installer, Windows | `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 \| iex"` |
| npm | `npm install -g @openai/codex` |
| Homebrew | `brew upgrade --cask codex` |

OpenAI's installer ends by asking `Start Codex now?`. Answer no: Codex has to be opened in the folder where Gaia is installed.

Then open a new terminal and run `codex --version` again. If it still prints the old version, another copy comes first on `PATH`: `which -a codex` lists them on Linux, `where.exe codex` on Windows.

## Install it in one folder

Run these from the folder you will open Codex in:

1. Install the package:
   ```bash
   npm install @jaguilar87/gaia@<version> --save-exact
   ```
   `<version>` is the exact release, `5.10.0` or later: earlier ones do not run on Codex.
2. Connect it to Codex:
   ```bash
   npx gaia install --channel codex
   ```
3. Tell Gaia which folder holds your git repositories, and let it find them:
   ```bash
   npx gaia workspace declare <name> <path>
   npx gaia scan --workspace <name> <path>
   ```
   If that folder holds no git repository yet, the scan says `Nothing to index yet` and which command to run once it does. That is not an error: go on.

With pnpm, use `pnpm add` in step 1 and `pnpm exec gaia` for `npx gaia` everywhere in this guide.

The second step writes one folder, `.codex/`:

```
.codex/
├── hooks.json           the 11 Codex events Gaia listens to; this is what Codex asks you to trust
├── config.toml          the default permissions below, and Gaia's server, which shows you signatures
├── agents/              one file per Gaia specialist, so Codex can start them
├── skills/              Gaia's skills, from the package
└── gaia-manifest.json   what was written, so uninstall can take it back; in .claude/ when Gaia
                         is also installed there for Claude Code
```

- **Your own files are safe.** If `.codex/` already holds a `hooks.json`, a `config.toml` or an agent file that Gaia did not write, the install stops and names it. Move it aside and run the install again. A `.codex` that is a link is refused too.
- **Nothing is registered for the whole machine.** Gaia writes nothing to `~/.codex`. The only thing outside the folder is Gaia's data folder, `~/.gaia`, which every Gaia folder on the machine shares.
- **Open Codex in exactly that folder.** Codex opened in another folder runs without Gaia, and so does Codex opened in a git repository nested inside it. It gives no warning. To use Gaia in a second folder, install it there.

### Default permissions

| Setting in `.codex/config.toml` | What it means |
|---|---|
| `approval_policy = "on-request"` | Codex asks before a command leaves its sandbox. Gaia answers those requests: only a step you signed gets out |
| `sandbox_mode = "workspace-write"` | A command can write in the folder and in the temp folder |
| `writable_roots = ["<Gaia's data folder>"]` | It can also write in Gaia's data folder, where Gaia keeps its records |
| `network_access = true` | It can reach the network |
| `web_search = "disabled"` | Codex's own web search is off |

## First start

1. Open Codex in the folder: `codex`.
2. Codex asks `Trust this folder?`. Choose `1. Trust and continue`. Until you do, Codex ignores the folder's `.codex/`.
3. Codex then shows `Hooks need review` by itself and says that 11 hooks are new or changed. They are the 11 commands in `.codex/hooks.json`, and each one runs a file of the Gaia package in this folder. Choose `2. Trust all and continue`.
   - `1. Review hooks` shows them first.
   - Esc or `3. Continue without trusting` starts Codex without Gaia, and the next start asks again.
4. Go on in that same session: hooks trusted on that screen run in it, with no need to leave Codex and open it again.
5. From another terminal in the same folder, run `npx gaia doctor` and find the `Codex` line. It should say `project trust trusted` and count the hook trust entries.
6. Ask in Codex: "Which version of Gaia are you running, and on which host?" Gaia hands that to the session at the start, so the answer should name the version you installed and `codex`.

**If you skip the hooks, Codex works without Gaia.** No command is checked and no signature is asked. What Gaia still does by itself is refuse its own writes from that session, with a message telling you to trust the folder and start again.

Reinstalling with a different Python changes the hook commands, so Codex asks you to trust them again. That is expected.

## Daily use

You talk to one agent, the orchestrator. It answers, reads, and sends the work to a specialist; it does not edit files itself.

**Specialists.** The orchestrator starts them for you. Codex's own `default`, `worker` and `explorer` agents are refused, because their work would leave no record in Gaia. Two specialists of the same kind start one after the other.

**Signatures.** Reading runs freely. A command that changes something waits for you:

```
a specialist tries a command that changes something
   -> Gaia stops it and records a request
   -> the orchestrator opens Gaia's form in Codex
   -> you type one word and press Enter
        ok             approves -> the specialist runs that exact command, once, outside the sandbox
        no             rejects  -> it never runs
        anything else           -> nothing runs, and the request stays pending
```

- Capitals and spaces around the word do not matter. Enter on the empty box does nothing. Esc closes the form and leaves the request pending; ask the orchestrator when you want to see it again. F6, Codex's own key to decline, rejects.
- No single key approves, and nothing comes filled in. The form opens where you type, though: if you were writing `ok` to the orchestrator just then, Enter approves. Look at the screen before you press it.
- With Codex's approvals turned off (`approval_policy = "never"`), Codex can decline the form without showing it, and the request ends rejected.
- It says who asks and what the request does, then shows each exact command whole, with its own effect. Below come a summary of the effects, why, what happens if it fails, how to undo it and how to check it. Read the commands: they are what runs.
- Codex cuts the form at the height of your terminal and does not scroll it. Gaia keeps the commands within what a terminal of 80 columns by 24 lines shows, so use one at least that large; make it taller to see the rest. A request with more or longer commands than that is refused, and the specialist splits it. One command too long for the form is left for your own terminal, where `npx gaia approvals show <id>` prints it whole.
- Gaia's own words are in English; the specialist's are as it wrote them.
- A signature covers the exact command, once, for the specialist that asked. A second run, one more space or another specialist asks again.
- You can also answer from your own terminal, in the same folder: `npx gaia approvals pending` lists what waits, then `npx gaia approvals approve <id>` or `npx gaia approvals reject <id>`.
- `gaia approvals approve` does not work from a shell inside Codex. It is also refused in a container that runs with both `no-new-privileges` and a seccomp filter; answer in the form there.
- Codex's own approval prompt never replaces Gaia's form. Gaia denies any other request to leave the sandbox.

**MCP servers.** A call that only reads runs freely. A call that changes something, or whose name does not say which it is, waits for your signature on that server, that tool and those exact arguments. A call whose arguments carry a password or a token Gaia recognizes is refused. If a signed call then fails, Codex does not report it to Gaia: the signature counts as used, and Gaia tells the specialist to check the server before trying again.

**What no signature allows.** Some commands are refused outright, such as one that overwrites Gaia's settings, reads a file of secrets or puts a false shell on `PATH`. [INSTALL.md](./INSTALL.md#what-gaia-refuses-and-what-it-asks-you-to-sign) lists them, with what gets past each check.

**If a check fails, the call does not run.** When Gaia's hook breaks or takes longer than 55 seconds, Codex gets a refusal with the reason.

**Keep Codex's approvals on.** In a session started with them turned off, Gaia says so under your first message, in a line that starts with `Hook`. Nothing shows before you write.

### Ordinary commands Gaia refuses by mistake

On Codex, Gaia refuses a command that seems to put a file with a shell's name, such as `bash` or `sh`, in a folder on `PATH`. Codex could run that file in place of its real shell. The check goes by the words of the command, so it also stops some that write no such file. The message starts with `[PATH_SHELL]`, and no signature lifts it.

In these examples `tools` is a folder on your `PATH`, and Gaia cannot tell which folder `$REPO` is. The other form passes this check; one that changes something still asks for your signature.

| Refused | Use instead |
|---|---|
| `git -C "$REPO" checkout -b fix/bash`, `git -C "$REPO" checkout bash`, `git -C "$REPO" switch bash` | The folder written out: `git -C ../site checkout -b fix/bash` |
| `git -C "$REPO" stash push -m bash` | The same: `git -C ../site stash push -m bash` |
| `zip -j out/a.zip tools/bash`, `7z a out/a.7z tools/bash`, `aws s3 cp tools/bash s3://b/bash` | A copy of the file: `cp tools/bash out/bash`, then `zip -j out/a.zip out/bash` |
| `rsync -av --exclude=bash src/ tools/` | The files to copy, by name: `rsync -av src/run.py src/lib tools/` |
| `pytest --rootdir=tools -k bash` | `pytest tools -k bash` |
| `cargo test -p tools bash` | `cargo test --manifest-path tools/Cargo.toml bash` |
| `mytool completions --shell bash --out-dir tools` | A folder that is not on `PATH`: `mytool completions --shell bash --out-dir out` |
| `just --working-directory tools bash` | `just --justfile tools/justfile bash` |
| `conda run --cwd tools bash run.sh` | `conda run bash tools/run.sh` |
| `gh workflow run bash -f dir=tools` | The workflow's file name: `gh workflow run bash.yml -f dir=tools` |

For another command that names the folder, such as `codex exec -C tools bash`, start Codex from a terminal without that folder on `PATH`. The check then lets it through, unless the folder is a virtual environment's or `node_modules/.bin`.

## What `gaia doctor` tells you

Run `npx gaia doctor` from the folder. The last line is the summary: `HEALTHY`, `ISSUES FOUND` for warnings, or `CRITICAL` when something is broken. With Codex alone in the folder, the checks that only concern Claude Code say `not checked`.

| `Workspace initialized` says | What to do |
|---|---|
| `Gaia-aware workspace for codex` | Nothing: every file the install wrote is there |
| `missing:` and a list of files | Run `npx gaia install --channel codex` again |

Two more lines are about Codex.

| `Codex` says | What to do |
|---|---|
| `no .codex folder: Codex is not wired here` | You are in another folder, or Gaia is not installed here for Codex |
| `.codex/hooks.json does not register Gaia's hooks` | Run `npx gaia install --channel codex` again |
| `codex not on PATH`, or a version below 0.178.0 | Install or [upgrade Codex](#upgrade-codex) |
| `project trust not recorded`, or `0 hook trust entries` | Open Codex in this folder and trust the project and its hooks. Until then no Gaia check runs |
| `Codex does not work with Gaia here` (Linux) | Install the `sh` or `timeout` it names |
| `nobody has confirmed it on a user's machine yet` (Windows) | Nothing: it is the notice at the top of this guide |

`Codex shells` looks at the `PATH` of the terminal you run it from, so run it from the one you start Codex in. The folders `npx` puts on `PATH` for its own run do not count. The session start shows the same warnings.

| `Codex shells` says | What to do |
|---|---|
| A file `has a shell's name in a folder on PATH that Codex can write` | Delete it, unless you put it there. Codex could run it in place of the real shell, outside its sandbox |
| `Codex can write <folder>, which PATH lists before the real` shells | Start Codex from a terminal without that folder on `PATH`, for example with the virtual environment deactivated, or put it after the system folders |
| `No PowerShell 7 (pwsh) is on PATH` (Windows) | Install PowerShell 7, or add its folder, usually `C:\Program Files\PowerShell\7`, to `PATH`. Then restart Codex |

## Update

From the folder:

```bash
npm install @jaguilar87/gaia@<version> --save-exact
npx gaia update
```

Then start a new Codex session. Codex does not ask you to trust the hooks again unless their commands changed. [INSTALL.md, Update Process](./INSTALL.md#update-process) covers the database and folders with more than one host.

## Uninstall

From the folder, before you remove the package:

```bash
npx gaia uninstall --channel codex --dry-run   # shows what it would take back
npx gaia uninstall --channel codex
```

It takes back every file it wrote in `.codex/` and leaves the ones you added. If no other host uses Gaia in the folder, the package goes too. A session opened there afterwards runs without Gaia.

What stays:

- **Gaia's data folder, `~/.gaia`**, with its database and a new copy of it in `snapshots/`. Your other folders share it. Delete it yourself if you want the memory gone.
- **Codex's record that you trusted the folder and its hooks**, in Codex's own `config.toml`. Codex wrote it, so Gaia leaves it.

## What is not confirmed yet

Gaia is tested against the real Codex, 0.178.0 and 0.180.0 on Linux and 0.178.0 on Windows, with a scripted model. These wait for a person to sit down with them:

- **How long Codex keeps the signature form open:** it was seen on 0.180.0, open for at least 2 minutes and 15 seconds. Its longest time was not measured.
- **A real model:** that it sends work to specialists and asks for signatures the way this guide describes.
- **Windows on a user's machine:** the tests pass in CI with the sandbox mode Codex calls `unelevated`. The other two, `elevated` and `mxc`, have not been measured with Gaia, and Gaia sets no mode. [OpenAI's page](https://learn.chatgpt.com/docs/windows/windows-sandbox) recommends `mxc` where the device supports it, and says Codex prefers `elevated` when you select none.
