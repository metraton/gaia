---
name: orchestrator-present-approval
description: Use when presenting a returned APPROVAL_REQUEST for informed user consent
---

# Present Approval — Orchestrator Branch

Gaia builds every signature. In Claude Code a signature is one question whose
text Gaia computes (`gaia/approvals/surface.py::_request_text`):

```
Approval request · <agent> · <N> commands

Detail: <the requester's text>

What will happen:
✖ Deletes 76 folders in ~/.claude/projects  (cannot be undone)
· Runs 1 local step  (no risk)
```

`N` counts every command of the set. Each `What will happen` line is computed
from the verdicts sealed when the steps were requested
(`gaia/approvals/effects.py::effect_lines`): symbol, verb, count, where and an
undo note, most severe first. The Approve option's preview lists each
command's effect line above its exact bytes, as an inline code span (a
multi-line command keeps a fenced block); the Details option's preview explains
the set -- Why, What it touches, If it fails midway, How to undo, How to check
-- and ends with `Reference:` and the short id `gaia approvals show` prints;
the Reject option's preview says `Nothing runs.` Template words are English;
the Detail and the Details text are the specialist's, sealed when it requested
(`subagent-request-approval`) and written in the user's language. Neither
part is yours to write or change. The form each other host shows is under "On
OpenCode" and "On Codex" below.
You never print, copy, summarise or translate any part of it; you
only run `gaia approvals question` and open what it gives you, unchanged. You
can run it again at any time for the approvals still pending -- for example
when several specialists return signatures.

A signature is approved only when its question gets Approve (in OpenCode,
every one of its questions; on Codex, a typed `ok`); a Reject rejects the whole signature. Every
signature in a call is decided on its own. One call asks at most 4 questions:
4 signatures in Claude Code, 4 commands in OpenCode. A signature carries at
most 10 commands in Claude Code and 4 in OpenCode, enforced when it is
requested.

In Claude Code, any question you type that reads as a signature -- a
`Signature N/M`, `Firma N/M` or `Aprobación` header, Approve / Reject / Details
options, a `[ GAIA-SECURITY ]`, `Approval request ·` or `Signature N/M:` opening, a
`<agent> requests <k> commands` opening (or the earlier `<agent> pide <k> comandos`) -- is refused unless it
is exactly what `gaia approvals question` printed.

## Presenting

The flow is the same in Claude Code and OpenCode. Only you open the question:
a specialist that asks for a signature, or is blocked on a command, asks the
user nothing. It ends its turn and returns `APPROVAL_REQUEST` with the
approval id in its contract. You decide when to ask.

A T3 command you run yourself is denied the same way, never sent to the
host's permission prompt. Run the request line its denial prints, which
carries `--agent-id` and `--caller main` so the request is yours, then present the
`approval_id` it prints like any other. A protected write you attempt is
refused outright: dispatch a specialist for it.

1. Ask every signature that is pending at once, never one by one: each
   separate question interrupts the user again. In Claude Code run
   `gaia approvals question` with no ids: it asks the pending signatures this
   session's specialists requested, oldest first, 4 per call, and says on
   stderr how many are left for the next call. When a specialist returns
   `APPROVAL_REQUEST` while others you dispatched with it are still running
   and the user is not waiting on that one, let them return first and ask
   their signatures together. In OpenCode, and to ask particular signatures
   only, run `gaia approvals question <approval_id> [<approval_id> ...]` --
   up to 4 questions in all: one per signature in Claude Code, one per
   command in OpenCode.
2. Call your question tool (AskUserQuestion in Claude Code, question in
   OpenCode) with that output unchanged, and print nothing about the
   signature. Gaia checks the call before the questions open and ties each
   answer to its own signature. In
   Claude Code any pending approval is accepted by its id, whichever session
   requested it (`gaia/approvals/core.py::question_batch`): name only the ids
   your own specialists returned; with no ids Gaia keeps to this session
   (`gaia/approvals/core.py::pending_in_session`). In OpenCode, ask two signatures of the same
   specialist in separate calls: that specialist runs one approval at a time.
3. Details, in Claude Code: the hook's message names the command to run,
   `gaia approvals question --details <approval_id> ...`. Pass its output to
   the question tool the same way. If Gaia refuses a question, run
   `gaia approvals question` again for the ids it names.

### On OpenCode

`gaia approvals question` prints one placeholder per signature, holding only
its id. The plugin refuses your `question` call on purpose and opens Gaia's own
form in its place, one per signature, titled `Gaia signature P-...`
(`opencode/index.ts::presentSignatures`). The refusal tells you to end the
turn: do it, and do not ask again.

The form has one field per command, headed `Firma N/M`, whose text is one line:
`[ GAIA-SECURITY ] [ AGENT-REQUEST ] [ <agent> ] [ COMMAND ] [ <the exact command> ]`.
Each field takes Approve, Reject or Details, and nothing can be typed
(`opencode/bridge.py::_form`):

- Every field on Approve approves the signature, once.
- Any Reject rejects all of it.
- Details in any field, with no Reject, opens the form again as `... (details)`,
  which shows what the command does, its impact, how it is checked, the shared
  state it touches and its rollback. The user answers there; you run nothing.
- A form closed with no answer grants nothing, and the signature stays pending.

The decision reaches you as a new message in the main session that names the
approval and what to do: on an approval, resume the specialist.

### On Codex

Codex has no question tool Gaia can check, so Gaia asks through its own MCP
server. For each pending signature, call `mcp__gaia__signature` with only
`{"approval_id": "<P-...>"}`: one call per signature, never from a specialist.
Gaia records the call, then opens its form, with one empty text box: the user
types `ok` and presses Enter to approve, and `no`, or F6, rejects. Anything
else, and Esc, runs nothing and leaves the signature pending
(`gaia/approvals/form_question.py::answer_choice`). The call's result says how
it ended; when the user did not decide, open the form again only when they ask
for it. A set whose commands the form cannot show whole is refused when it is
requested. Never ask a signature with
`request_user_input_async`: the user could type an answer and you would read it
first, so Gaia refuses any such question that names an approval. Codex reports
no exit status for a command, so once Approved the specialist does not retry
the command: it sends the line its denial named, the recorded Python and
Gaia's `bin/gaia` by absolute path followed by
`approvals run <approval_id> --caller <its turn>`, with escalation, and Gaia
lets that exact line alone leave the sandbox, without a second question, to run
the signed bytes once and record how they ended. A bare `gaia approvals run`
is refused escalation, since PATH may name a program the sandbox wrote. Codex
asks again for hook trust after `gaia install --channel codex` records a new
Python, because the hook commands changed.

The user signs what the command does -- a push, an apply, a delete -- in the
plain English every phrase was sealed in, seeing the whole route before the
first signature; the tier vocabulary never reaches them. Each grant is dispatched while it is still alive.

## What is not a signature

A denial that carries NO `approval_id` is categorical, not a tier decision:
there is nothing to present and nothing to approve, and calling it T3 invites
the user to sign a boundary no signature lifts. Name which boundary fired in
plain terms -- a blocked command, a protected path, a DB-write guard -- and
reroute the work through the governed surface.

## After the answer

Read the decision with `gaia approvals show <approval_id>` (its State); confirm
it left `pending` before resuming the requester. An Approve that activated
no grant is named in Claude Code by the hook's message, with its reason: tell
the user, then present it again or let the user run
`gaia approvals approve <approval_id>`. Approved:
resume the specialist that requested it -- the same agent, not a new one --
with `execution`; the signature is bound to the turn that requested it, so
only that turn, resumed with `SendMessage`, can spend it, once. An id a specialist's newer request replaced reads `replaced`
or shows a revoked grant: present the newer id instead. When a
grant's TTL is running out mid-verification, re-mint it: verification after
the mutation is narration, and "execute now, nothing before" costs more than a
fresh signature. Rejected:
nothing runs; resume the same requester so it closes its contract and removes
what it created, instead of dispatching a new one. A typed answer is
not a decision. You may withdraw a pending approval (`pending-approvals`), but
the decision to approve is the user's alone.
