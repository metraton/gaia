---
name: subagent-request-approval
description: Use when a T3 command was blocked or a predictable ordered T3 set must be requested before execution
---

# Request Approval — Producer Branch

You ask for a signature by writing a few short phrases that explain the set
as a whole. Gaia builds everything the user sees -- in Claude Code one
question per signature, with Approve / Reject / Details -- and computes what
each command does from the verdict it sealed for it. No model writes or
copies any of it, and Gaia never changes what you requested: the user signs
the exact bytes, which run as written.

## What you write

Write every phrase in the language the user writes to you in, in full
sentences, for someone who does not read commands. Gaia's own words around
them -- labels, options, the computed effects -- stay in English, and commands
are never translated. Gaia refuses a request that lacks a required phrase, or
has one over its limit, and names the flag.

| Flag | What it says | Shown as | Required |
|------|--------------|----------|----------|
| `--what` | What the whole set does, in human words, with no commands, flags, paths or IDs; 120 characters. | `Detail:` on the first screen | yes |
| `--question` | The short question the user answers; 60 characters. Kept with the signature for whoever reviews it. | -- | yes |
| `--rationale` | Why the set is needed. | `Why:` in Details | no, but write it |
| `--shared-state` | What the set touches that other people rely on (a shared branch, a cluster, a registry) -- or that it touches nothing shared. | `What it touches:` | yes, for `request-set` |
| `--if-fails` | What a failure midway leaves behind, and how to recover. Without it, a set of several commands says that Gaia stops at the failed command. | `If it fails midway:` | no, but write it for a set |
| `--rollback` | How to undo it, as a sentence, not a command -- or, when it cannot be undone, a sentence that says so plainly. | `How to undo:` | yes |
| `--verification` | How you will confirm the result. | `How to check:` | yes, for `request-set` |
| `--does`, `--impact` | Once per `--command`, in order: what that command does and its impact; 100 characters each. | OpenCode only | no |

Write set-level explanations, not one sentence per command: the first screen
already says, per effect, what will happen, where, how many and whether it can
be undone, computed by Gaia. A `--does` that restates a command ("Deletes the
folder.") repeats that line; leave it out in Claude Code.

In Claude Code the question's first screen is computed by Gaia, not written
by you (`gaia/approvals/surface.py::_request_text`): who asks and how many
commands the set holds, your `--what` labelled `Detail:`, and under
`What will happen:` one line per effect, most severe first, so a destructive
step never hides among harmless ones
(`gaia/approvals/effects.py::effect_lines`): a symbol (`✖` deletes, `↑`
publishes, `⚠` changes, migrates or runs code, `+` creates, `·` a local step
that needs no signature), the verb, the count, where, and an undo note. No
command bytes appear there, and the first screen keeps its size however long
a command is. The Approve option's preview lists each command's effect line
above its exact bytes; the Details option's preview explains the set with your
phrases and ends with `Reference: P-xxxxxxxx`, the short id
`gaia approvals show` prints; the Reject option's preview says `Nothing runs.`
OpenCode shows Gaia's own form instead: one `Firma N/M` field per command, with
your agent name and the exact command on one line, answered Approve, Reject or
Details. Details adds your `--does`, `--impact`, `--verification`,
`--shared-state` and `--rollback`.

The rollback is never optional. If the change can be undone, say how
("Delete the branch from the remote."). If it cannot, write that it cannot and why
("Cannot be undone: the published version stays published."). A request
without `--rollback` is refused, and the refusal says what to write. A
`request-set` without `--verification` or `--shared-state` is refused the same
way.

The signature covers what the command executes, not only its text. The content
of each file a command runs or reads -- an interpreter's script (`bash
deploy.sh`), a program given as a path, a `--<name>-file` value, a
`-f`/`--file`/`--filename`/`--values` value -- is sealed when you request. So
write the file first: a script or `--<name>-file` that does not exist yet is
refused, as is a directory. A `-f` value that is not a
file yet (it may be a word, as in `git push -f origin`) is sealed as absent.
An ELF binary or a file over 64 MiB is sealed by its identity (device, inode,
size, modification and change times) instead of its content, so replacing or
rewriting it breaks the match all the same.
If a sealed file changes before the command runs -- or an absent one appears
-- the command no longer matches the signature and is blocked; request it
again. One exception: when an earlier step of the same signed set finishes, a
later step's changed file is sealed again if its real path is one only a signed
call can write (an installed Gaia, a `.claude` hook tree), because only the
signed step before it could have changed it; the approval records that
(`gaia/approvals/command_set.py::reseal_protected_files`).

Optional, per command:
`--cwd` (the existing directory it must run in, once for all or once per
command; the default is where you run the request) and
`--expect-exit POSITION=CODES` (non-zero exits that still let the set go on,
e.g. `2=1`; repeat the flag, or list codes with commas, for more than one code).
Declare it for every command whose non-zero exit is part of its normal contract
-- a `git rebase` that stops on a conflict you will resolve, a `git cherry-pick`
likewise -- because only a declaration made here lets the set go on; an
undeclared non-zero exit freezes it and the rest needs a new request.
Details names a command's folder (`Runs in:`) when it runs somewhere other
than where you asked from, or when the command uses relative paths.

A long step is counted on the first screen, never cut: a 76-folder `rm -r`
reads `✖ Deletes 76 folders in ~/.claude/projects  (cannot be undone)`. Only
the display changes: the signature binds each full command and its sealed
folder, and the Approve preview shows it whole.

One request holds at most 10 signed commands in Claude Code, which asks them
in a single question, and at most 4 in OpenCode, which asks each
signed command as its own question and shows at most 4 at a time
(`gaia/approvals/surface.py::command_cap`, applied by `surface.check_phrases`
when you request). More than that goes in another request.

A step of the same plan that is not T3 -- a local `git commit` between two
pushes, a test run -- goes in the request in its position. Gaia seals it
unsigned: the user sees it counted in the set and on its own line marked
`(no risk)`, but it asks nothing of its own and holds no place in the
signature, so you run it like any other command of yours. A request with no
T3 step at all is refused.

A command sealed in another directory than the one your Bash runs in is run
as exactly `cd <sealed directory> && <sealed command>`, with the directory and
the command byte for byte as sealed. It is the only compound Gaia accepts; any
other directory, command or chain is refused.

The request, like every gaia write, names its caller: `--caller` and the turn
id your kernel's CLI block gives (`main` from the main session). A request
from a dispatched shell that names none is refused before anything is sealed
(`bin/cli/approvals.py::_requesting_turn`), because no turn could spend its
signature. A sealed command that is itself a gaia write names the same caller:
one that names none is refused at request time, with the `--caller` form to
run (`hooks/modules/security/cli_caller_guard.py::unnamed_write_refusal`), and
one that names another turn fails after the user signs it.

Example -- the request, from the turn `a1b2c3d4e5f60718` for a user who writes
in Spanish, a two-step set whose first step is not T3:

```
gaia approvals request-set \
  --command 'mkdir /home/me/.claude/projects/gaia-sign-probe-206' \
  --command 'rm -r /home/me/.claude/projects/gaia-sign-probe-206' \
  --what 'Crear una carpeta de prueba vacía y borrarla, para probar que lo firmado corre sin cambios.' \
  --question '¿Corro la prueba de firma?' \
  --rationale 'Comprueba en vivo que Gaia no reescribe un comando firmado.' \
  --shared-state 'Nada compartido: solo tu carpeta de proyectos de Claude.' \
  --if-fails 'Si el borrado falla, la carpeta vacía queda; se borra a mano.' \
  --rollback 'No hay nada que deshacer: el segundo paso quita lo único que crea el primero.' \
  --verification 'La carpeta ya no existe al terminar.' \
  --caller a1b2c3d4e5f60718
```

-- and what the user then sees in Claude Code, built by Gaia
(`gaia/approvals/surface.py::render_signature`). The question:

```
Approval request · gaia-system · 2 commands

Detail: Crear una carpeta de prueba vacía y borrarla, para probar que lo firmado corre sin cambios.

What will happen:
✖ Deletes 1 folder in ~/.claude/projects  (cannot be undone)
+ Creates 1 folder there  (no risk)
```

Approve ("Authorizes exactly these 2 commands") previews each command's effect
line and then its bytes as an inline code span, literal and wrapping with the
panel; a multi-line command is fenced (`surface.py::approve_preview`):

```
Step 1: + Creates 1 folder in ~/.claude/projects  (no risk)

`mkdir /home/me/.claude/projects/gaia-sign-probe-206`

Step 2: ✖ Deletes 1 folder in ~/.claude/projects  (cannot be undone)

`rm -r /home/me/.claude/projects/gaia-sign-probe-206`
```

Details previews the set explained (`surface.py::details_body`):

```
Why: Comprueba en vivo que Gaia no reescribe un comando firmado.

What it touches: Nada compartido: solo tu carpeta de proyectos de Claude.

If it fails midway: Si el borrado falla, la carpeta vacía queda; se borra a mano.

How to undo: No hay nada que deshacer: el segundo paso quita lo único que crea el primero.

How to check: La carpeta ya no existe al terminar.

Reference: P-c034ff61
```

and Reject previews `Nothing runs.` A user who chooses Details instead of
reading its preview is asked again, the same question with that explanation
under it.

For a `git worktree remove --force`, Details adds a `Captured before removal:`
line naming the diff `gaia worktree release` already deposited, its size and a
files/lines summary, or stating that no capture is recorded.

A protected-path write is requested the same way with
`gaia approvals request-file-write --path <absolute path> --caller <your turn id>`,
one `--does` and `--impact` for the edit (both required there), and its
`--rollback`.

Pass no `--session-id` or `--agent-id` from a dispatched turn; the request
refuses them. It is sealed to the host session, the agent your contract row
records, and the turn `--caller` names. The signature is bound to that turn:
only it, resumed, can spend it, and each signed command runs once
(`gaia/store/writer.py::_sealed_item_binds`). Another agent of the same name
cannot.

## When a command was blocked first

A T3 command you ran without asking comes back denied, and the denial carries
a `gaia approvals request-set` (or `request-file-write`) line with the exact
command or path already in it, ending with `--caller` and your turn id.
Replace each `<...>` with your phrases and run that line. Your request replaces the one the block sealed without phrases:
Gaia withdraws that automatic one by itself and prints `Withdrew <id>` for it,
so you do not reject it. Do not retry the command, reword it, or reach its
effect another way.

## A new request retires the older one

One command has one live authority. When you request a command that an older
request of yours still holds -- pending, or approved and not yet run, in the
same directory -- Gaia withdraws that pending request or revokes that approved
signature in the same step and prints `Withdrew <id>` for it
(`gaia/approvals/core.py::_persist_replacing`). The whole older request goes,
including the commands the new one does not repeat. This is how you leave a
stalled set behind: request what still has to run, and report the new id. The
old id can no longer run anything, even if the user was already asked about it.
A request for a different command, by another agent, or in another directory
is untouched.

## How many requests

One request is one purpose. It groups only the commands that serve that one
purpose -- the steps of one change the user decides as a whole; in Claude Code
they are one question and one answer. Commands that serve unrelated purposes
(another repository, another service, another change) go as separate requests,
each its own signature and its own question, so the user can approve one and
reject the other. Gaia does not detect a mixed set for you: the grouping is
yours.

Within one purpose, ask for the fewest signatures your knowledge allows.
Before the first step runs, write down the whole route of your task and put
every T3 step you can already write byte for byte into one request, in the
order it must run, with the free steps between them as unsigned steps: a
step you know now never waits for the one before it to finish. Only a step
whose exact form depends on a result you have not seen yet -- a commit hash,
an id a command prints -- waits for a later request. Never request a command
you cannot yet write byte for byte. Asking step by step is what makes the
user sign over and over: in Gaia's 2026 history, most signatures that came
within 30 minutes of another were the same specialist asking its next step.

### One T3 alone

One push: one request with one `--command`.

### A known batch

Push a branch and its tag: both are known now, so they go in one request, in
order, explained once for the pair:

```
gaia approvals request-set \
  --command 'git -C /repo push origin main' \
  --command 'git -C /repo push origin v1.4.0' \
  --what 'Publish the main branch and version 1.4.0.' \
  --question 'Publish version 1.4.0?' \
  --rationale 'The release is reviewed and merged; the tag starts the package release.' \
  --shared-state 'The main branch and the tags of the remote, which everyone pulls.' \
  --if-fails 'If the tag push fails, main is published without the release; push the tag again.' \
  --rollback 'The branch is reverted with another commit; the published version cannot be undone.' \
  --verification 'git ls-remote shows main and v1.4.0 on the remote.' \
  --caller a1b2c3d4e5f60718
```

Claude Code asks one question, `Approval request · gaia-system · 2 commands`,
whose `What will happen:` names each publication, and whose Approve preview
holds `git -C /repo push origin main`, then `git -C /repo push origin v1.4.0`.

### Batches in sequence

Merge a pull request, then publish its version: the tag needs the merge
commit, which only exists after the merge. Pushing the feature branch and
opening the PR run free (`security-tiers`), so they are run, never requested.
Request the merge and the deletion of the merged branch now; after they run
and you read the merge commit, request the tag push in a new request. The
first request, run from `<workspace>` with the deletion sealed in the
repository:

```
gaia approvals request-set \
  --command 'gh pr merge 42 --repo metraton/demo --squash' \
  --cwd <workspace> \
  --command 'git push origin --delete feature/demo-login' \
  --cwd <workspace>/demo-repo \
  --what 'Merge the demo branch PR and delete the branch.' \
  --question 'Merge the PR and delete the branch?' \
  --rationale 'The PR is approved and its checks are green.' \
  --shared-state 'The main branch and the branches of the remote.' \
  --if-fails 'If the deletion fails, the merged branch stays on the remote; delete it again.' \
  --verification 'gh pr view 42 shows the PR merged; git ls-remote no longer lists the branch.' \
  --rollback 'Revert the merge commit on main and push the branch again.' \
  --caller a1b2c3d4e5f60718
```

In Claude Code the user gets one question showing both effects. Details names
the deletion's folder (`Runs in: <workspace>/demo-repo`), because only the
deletion runs elsewhere.

When one Claude Code question call asks several signatures, each is its own
question (header `Signature 1/2`, `Signature 2/2`), approved or rejected on
its own.

## After requesting

The command prints the canonical `approval_id`. Set `agent_state` to
`APPROVAL_REQUEST`, fill `approval_request` (`agent-contract-handoff`) with that
id copied verbatim and the commands exactly as requested, set `pending_steps`
to the execution after consent, finalize, and stop. The orchestrator presents
it (`orchestrator-present-approval`); the approved work runs under `execution`.
This is the same in Claude Code and OpenCode: nothing is asked in your
session, neither when you request nor when your turn ends. The orchestrator
reads the approval id from your contract and decides when to ask the user.
A request that failed is not resumed, whether it holds one command or several:
`request-set` always seals a set, and its first undeclared non-zero exit
freezes it (`gaia/approvals/core.py::close_command`). After fresh
investigation, request what still has to run as a new request. One exception
needs no request: you rerun the same sealed bytes from your own turn, the
failed command's class proves nothing landed, or the step never started
because the signature expired unused (`execution`, step 5).
