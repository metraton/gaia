---
name: subagent-request-approval
description: Use when a T3 command was blocked or a predictable ordered T3 set must be requested before execution
---

# Request Approval — Producer Branch

You ask for a signature by writing a few short phrases. Gaia builds everything
the user sees -- in Claude Code one question per signature, with Approve /
Reject / Details, and behind Details a second question that explains it. No
model writes or copies any of it, and Gaia never changes what you requested:
the user signs the exact bytes, which run as written.

## What you write

Every phrase is required: Gaia refuses a request that lacks one, or has one
over its limit, and names the flag. Write them in English, in full sentences,
for someone who does not read commands: Gaia shows each phrase verbatim inside
its own English frame.

| Flag | What it says | Limit |
|------|--------------|-------|
| `--what` | The title: what the request does, in human words, with no commands, flags, paths or IDs. | 120 characters |
| `--question` | The short question the user answers. | 60 characters |
| `--does` | Once per `--command`, in order: what that command does. | 100 characters |
| `--impact` | Once per `--command`, in order: what changes for the user, and whether it can be undone. | 100 characters |
| `--rollback` | Once per request: how to undo it, as a sentence, not a command -- or, when it cannot be undone, a sentence that says so plainly. | one line |
| `--verification` | Once per `request-set`: how you will confirm the result. | one line |
| `--shared-state` | Once per `request-set`: whether it rewrites state other people rely on (a shared branch, a cluster, a registry) and which -- or that it touches none. | one line |

In Claude Code the question's first screen is computed by Gaia, not written
by you: who asks and the signature's short id, your `--what` under the label
`Requester says:`, and for each step the verdict Gaia sealed for it (verb,
effect in words, whether it can be undone, target) above the step itself, or,
for a step over 100 characters, its operand count, common folder and first
and last operand (`gaia/approvals/surface.py::_request_text`). So `--what`
must describe the whole set. The exact bytes are in the Approve option's
preview and in Details. `--does`, `--impact`, `--verification`,
`--shared-state` and `--rollback` are what the user reads in Details, each
labelled as yours (`Requester says it does:`, `Requester's undo:`).
`--question` stays with the signature for whoever reviews it later. OpenCode's
question is being rebuilt for OpenCode 2 (brief `gaia-on-opencode-2`); this
skill describes Claude Code's.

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
undeclared non-zero exit freezes it and the rest needs a new request. The user
sees each declared exit on that step's verdict line, as `allowed exit: 1`.
Details names a command's folder when it runs somewhere other
than where you asked from, or when the command uses relative paths.

A long step is summarised on the first screen, never cut: a 76-folder
`rm -r` reads as its head, `76 operands in ~/repo`, and its first and last
operand (`gaia/approvals/surface.py::_operand_summary`). Only the display
changes: the signature binds each full command and its sealed folder, and the
preview and Details show it whole.

One request holds at most 10 signed commands in Claude Code, which lists them
one per line in a single question, and at most 4 in OpenCode, which asks each
signed command as its own question and shows at most 4 at a time
(`gaia/approvals/surface.py::command_cap`, applied by `surface.check_phrases`
when you request). More than that goes in another request.

A step of the same plan that is not T3 -- a local `git commit` between two
pushes, a test run -- goes in the request in its position, with its own
`--does` and `--impact`. Gaia seals it unsigned: the user sees it in order,
its verdict line reading `unsigned step: runs inside the set, asks no
signature`, but
it asks nothing of its own and holds no place in the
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
signature. A sealed command that is itself a gaia write names the same caller,
or it fails after the user signs it.

Example -- the request, from the turn `a1b2c3d4e5f60718`, a two-step set whose
first step is not T3:

```
gaia approvals request-set \
  --command 'mkdir /home/me/.claude/projects/gaia-sign-probe-206' \
  --command 'rm -r /home/me/.claude/projects/gaia-sign-probe-206' \
  --what 'Create an empty test folder in your Claude projects folder, then delete it, to prove signed commands run unchanged.' \
  --question 'Run the signing test?' \
  --does 'Creates an empty folder.' \
  --does 'Deletes that folder.' \
  --impact 'Adds one empty folder; nothing else changes.' \
  --impact 'Removes the folder the first step made; it cannot be undone.' \
  --verification 'The folder is gone afterwards.' \
  --shared-state 'No: only your Claude projects folder.' \
  --rollback 'Nothing to undo: the second command already removes the only thing the first one creates.' \
  --caller a1b2c3d4e5f60718
```

-- and what the user then sees in Claude Code, built by Gaia. This is a real
question of that shape (P-c034ff61). The first line carries its title and
short id, because the desktop app does not show the question's header, and
counts only the signed step; each verdict line carries what the classifier
sealed, or says the step is unsigned:

```
Signature 1/1 · P-c034ff61: gaia-system requests 1 command
Requester says: Create an empty test folder in your Claude projects folder, then delete it, to prove signed commands run unchanged.

1. unsigned step: runs inside the set, asks no signature
   mkdir /home/me/.claude/projects/gaia-sign-probe-206
2. rm: destroys data · undoable: no · target: none
   rm -r /home/me/.claude/projects/gaia-sign-probe-206

Exact bytes: the Approve preview, and Details.
```

with Approve ("Authorizes exactly this command", its preview the command byte
for byte: one numbered line per command as an inline code span, a multi-line
command in a fenced block; `gaia/approvals/surface.py::exact_preview`) /
Reject / Details. Details asks again:

```
Details 1/1 · P-c034ff61: gaia-system requests 1 command
Requester says: Create an empty test folder in your Claude projects folder, then delete it, to prove signed commands run unchanged.

1. mkdir /home/me/.claude/projects/gaia-sign-probe-206 (unsigned step)
   Requester says it does: Creates an empty folder.
   Requester says its impact: Adds one empty folder; nothing else changes.
2. rm -r /home/me/.claude/projects/gaia-sign-probe-206
   Requester says it does: Deletes that folder.
   Requester says its impact: Removes the folder the first step made; it cannot be undone.

Requester's verification: The folder is gone afterwards.
Requester's shared state: No: only your Claude projects folder.
Requester's undo: Nothing to undo: the second command already removes the only thing the first one creates.
```

For a `git worktree remove --force`, Details adds a `Captured:` line naming
the diff `gaia worktree release` already deposited, its size and a
files/lines summary, or stating that no capture is recorded.

A protected-path write is requested the same way with
`gaia approvals request-file-write --path <absolute path> --caller <your turn id>`,
one `--does` and `--impact` for the edit, and its `--rollback`.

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
order, with one `--does` and one `--impact` each:

```
gaia approvals request-set \
  --command 'git -C /repo push origin main' \
  --command 'git -C /repo push origin v1.4.0' \
  --what 'Publish the main branch and version 1.4.0.' \
  --question 'Publish version 1.4.0?' \
  --does 'Pushes the main branch to the remote repository.' \
  --impact 'Others see the changes; reverted with another commit.' \
  --does 'Publishes the v1.4.0 tag.' \
  --impact 'Triggers the package release; cannot be undone.' \
  --verification 'git ls-remote shows main and v1.4.0 on the remote.' \
  --shared-state 'Yes: the main branch and the tags of the remote.' \
  --rollback 'The branch is reverted with another commit; the published version cannot be undone.' \
  --caller a1b2c3d4e5f60718
```

Claude Code asks one question, `Signature 1/1 · P-<id>: gaia-system requests
2 commands`, with a verdict line and the whole command for each step:
`git -C /repo push origin main`, then `git -C /repo push origin v1.4.0`.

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
  --does 'Merges pull request 42 into main.' \
  --impact 'main receives the changes; reverted with another commit.' \
  --does 'Deletes the feature/demo-login branch from the remote.' \
  --impact 'The branch no longer exists on GitHub; it can be pushed again from the local clone.' \
  --verification 'gh pr view 42 shows the PR merged; git ls-remote no longer lists the branch.' \
  --shared-state 'Yes: the main branch and the branches of the remote.' \
  --rollback 'Revert the merge commit on main and push the branch again.' \
  --caller a1b2c3d4e5f60718
```

In Claude Code the user gets one question, `Signature 1/1`, showing both
steps. Only the deletion's Details names its folder (`Folder:
<workspace>/demo-repo`), because only the deletion runs elsewhere.

When one Claude Code question call asks several signatures, each is its own
question, `Signature 1/2` and `Signature 2/2`, approved or rejected on its own.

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
