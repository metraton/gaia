---
name: execution
description: Use when the specialist that requested a T3 operation or COMMAND_SET is resumed after the user granted it
---

# Approved Execution

The approved work runs in the specialist that requested it, resumed by the
orchestrator; the signature is bound to the turn that requested it (the
`--caller` its request named), so only that turn, resumed, can spend it, and
each signed command runs once (`gaia/store/writer.py::_sealed_item_binds`). Approval does not turn the
orchestrator into an executor and does not broaden scope.

## Source boundary

For Gaia components, edit only the canonical `gaia/` source tree. Never write,
copy, generate, or stage anything under `.claude/`; installation propagates
source changes. The same prohibition applies to fixtures and bulk operations.

## Ordered execution

1. Read the approval with `gaia approvals show <approval_id>`: its state, its
   commands in order, their directory, and how much of the grant's window is
   left. The window measures idle time: it does not close while an item of the
   set is running, and an item's run time is added to it when the item reports
   success, so an item that starts late because an earlier one ran long is
   still signed (`gaia/store/writer.py::settle_plan_command`).
2. Run exactly one command per tool call using `command-execution`, byte for
   byte as requested, in its sealed directory. When that directory is not the
   one your Bash runs in, run exactly `cd <sealed directory> && <sealed command>`,
   the only compound accepted. `request-set` prints that line for each such
   step, and a call refused for running in another folder names it; copy it as
   printed, since the directory is shell-quoted when it needs quoting. Never
   join commands otherwise, skip an index, substitute an equivalent spelling,
   or add an unapproved command. A
   still-pending approval is not a reason to stop: attempt the command. If
   Gaia refuses it because the user has not answered yet, end the turn with
   `APPROVAL_REQUEST` and the same approval id; the orchestrator asks the
   user and resumes you after the answer. This is the same in Claude Code and
   OpenCode, and nothing is asked in your session.
   On Codex you do not send the signed command itself: Codex reports no exit
   status for a call, so Gaia refuses that retry with `[CODEX_SIGNED_STEP]`,
   spends nothing, and names the line to run instead,
   `<python> -I <package>/bin/gaia approvals run <approval_id> --caller <your turn>`,
   where `<python>` is the interpreter `gaia install` recorded and `<package>`
   the installed Gaia, both absolute paths, since the line runs outside the
   sandbox and a folder on PATH may be one the sandbox writes. Send that line
   exactly as printed, never as a bare `gaia approvals run`, as its own shell
   call with escalation
   (`sandbox_permissions: "require_escalated"`), never from a script, a make
   target or a line with anything added: Gaia lets only that line leave
   Codex's sandbox, and a step never runs inside it. It runs the sealed bytes
   once, in their sealed folder, and exits with their own exit status, which
   it records. A run inside the sandbox, a second run, one under another
   turn's `--caller`, or one that is not your own call of the exact line, is
   refused with `[GAIA_STEP_REFUSED]` and runs nothing.
3. After every result, checkpoint the exact command, index and exit status
   on the contract `# Your Contract (resumed)` names, and close that one. In
   Claude Code that block arrives as context on your first tool call
   (`agent-protocol`, principle 2). The contract that requested the approval is closed and keeps it; a
   write addressed to it lands on the live one and the CLI names that one.
4. A command that exits with a code its request declared with `--expect-exit`
   has succeeded for the set: continue with the next index. Only a declaration
   made when the set was requested counts; you cannot declare one now. Any other failure
   stops the set; apply `command-execution`'s COMMAND_SET fail-fast rule, then
   use `agent-protocol` to reconcile the result for its consumer.
   An unsigned step of the set (`gaia approvals show` marks it
   `"signed": false`) runs in its position like any other command of yours:
   it holds no index, so it neither spends nor advances the signature.
5. A call the host refused before running it (Claude Code's
   `Permission to use Bash ... has been denied`) spends nothing: the item
   keeps its index, and Claude Code's `PermissionDenied` event releases its
   reservation at once and records the host's reason on the approval. Retry the same sealed bytes once, as a new call; if the
   host refuses again, stop and report the refusal with the approval id
   instead of requesting anew. A call that never reports back is recorded as
   no result, not as a failure, and does not advance the set. Its item stays
   reserved for 10 minutes and refuses a retry meanwhile; after that a new
   call may run the same sealed bytes under the same signature while its
   window lasts (`gaia/store/writer.py::reserve_plan_command`). No result is
   not proof that the command did not run: read the target's state before
   retrying.
   A request made with `request-set` is a set even with one command, so its
   first undeclared non-zero exit freezes it. You may run the frozen command
   again without a new signature only if its failure proves nothing landed: a
   `git push` of one ref, or one `gh` call, by `gh` or a tool declared to
   replace it (`pr merge|close|reopen|ready|comment`,
   `issue close|reopen|comment`, `workflow run`, `run rerun|cancel`) without
   `--delete-branch` (`gaia/approvals/retry.py::failure_proves_no_effect`). The
   same applies to a step that never started because the signature expired
   unused. Either way the retry has to be the same sealed bytes, from your own
   turn (a resumed turn counts), within 30 minutes after the signature's own
   30 minutes (`gaia/approvals/core.py::reopen_for_retry`), and the rest of the
   set then runs in order. Any other failed command -- a script, a test or
   build runner, a pipeline, an apply, a push of several refs -- and any
   command that already succeeded needs a new request. A signature decided on
   the request a block sealed by itself -- the user's
   `gaia approvals approve <id>` from a terminal -- is a single-command one:
   under the same rule on what a failure proves, its command is given back once,
   while its window lasts (`gaia/store/writer.py::retry_db_semantic_grant`).
   To leave a stalled set behind, request what still has to run: the new
   request revokes the old signature (`subagent-request-approval`).
6. After successful mutations, verify desired state with separate read-only
   checks. Success exit codes alone are insufficient.
7. Checkpoint verification and emit `NEEDS_VERIFICATION` for a plan-task-bound
   producer; only an eligible unbound turn/verifier may reach `COMPLETE`.

This skill sequences the approved work; it does not duplicate the failure rule
or the consumer reconciliation owned by those two skills.
