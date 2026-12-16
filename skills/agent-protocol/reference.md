# Agent Protocol -- Reference

Mechanics behind `SKILL.md`: the argument standing behind each of the twelve
principles, the table of what the gate rejects, the two state machines, where
each moment's answer lands in the envelope, the dispatch kernel field by field,
how the contract is stored and recovered, and the edge cases. Read on demand;
the principles in `SKILL.md` are what a turn needs to run.

## What the gate will reject

| Rejected | Enforced by |
|---|---|
| An `agent_id` that is not `a` plus 16+ lowercase hex characters | `AGENT_ID_FORMAT` |
| An `agent_state` outside the six | `PLAN_STATUS`, against `VALID_PLAN_STATUSES` (`gaia/state/__init__.py`) |
| `COMPLETE` with a non-empty `pending_steps`, or `next_action` other than `"done"` | `COMPLETE_SHAPE` |
| `COMPLETE` whose `evidence_report.verification.result` is not `"pass"` | `VERIFICATION_RESULT` |
| `APPROVAL_REQUEST` without a non-empty `approval_request.exact_content` | `APPROVAL_REQUEST_SHAPE` |
| `COMPLETE` on a turn whose dispatch binding carries a `plan_task_id`, at both seams | `_blind_verification_required` (`hooks/adapters/subagent_stop_core.py`) and `cmd_finalize` (`bin/cli/contract.py`) |
| A close whose persisted contract is unfinalized, however complete the final message | `_resolve_subagent_stop_gate_full` (`hooks/adapters/subagent_stop_core.py`) |
| `finalize` on a draft still declaring `IN_PROGRESS` | `cmd_finalize` (`bin/cli/contract.py`) |

Unqualified names above are `FormErrorCode` members returned by `validate_form`
in `gaia/contract/validator.py`.

## The argument behind each principle

`SKILL.md` states each principle as its rule and its consequence -- what it asks
and what goes wrong when it is violated. What follows is the elaboration behind
it: the measured evidence, the worked cases, the extended why, keyed by the same
number. The twelve run the arc of a turn:

```
Ground   what already governs this -- injected context, memory, the code, the skills
Plan     what "done" means, what the pieces are, which exits need one signature
Work     write each finding as you reach it; progress is read from the record
Verify   close each increment verified; on failure, back to the sources
Close    declare a state, finalize, degrade honestly
```

Two doors open onto that arc. **A fresh dispatch** arrives with a kernel --
`# Your Contract`, `# Scope preferences`, `# Scope memory`, `# Project context`,
`# Environment`, `# Your CLI`. Your contract is named there, already open. Start at Ground.

**A resumed turn** arrives as a message from the orchestrator inside a turn that
already began. There is no second kernel: `# Your Contract` is rendered once, at
dispatch. What arrives instead is a `# Your Contract (resumed)` block. When the
contract you last wrote is still open, it names that one: read it back
(`gaia contract view --draft-id <contract_id>`) and pick the cycle up where your
last write left it. When it closed -- an `APPROVAL_REQUEST` the user has since
signed, a `NEEDS_INPUT` answered -- a new contract that continues it is already
open, and the block names both. Where the block sits depends on the host: Claude
Code delivers no start context to a run resumed with `SendMessage`, and Gaia
leaves the orchestrator's message as written, so the hook marks the resume
pending and the block arrives as context on your first tool call, which opens
the continuation when the contract closed
(`hooks/adapters/claude_code.py::ClaudeCodeAdapter._with_late_claim`); a host
that does deliver start context gets it at the start
(`hooks/modules/agents/dispatch_lifecycle.py::open_resumed_turn`). On Claude
Code, then, make your first call a read and adopt the contract it names. The resumption is a new turn: the
signed command, its checks and its close go on the new contract, and the closed
one keeps what it recorded, the approval it requested included. A write or
`finalize` addressed to the closed id still lands on the live one, and the CLI
names it on stderr (`[CONTINUATION already open]`).

### 1. The contract is the delivery; the final message only signals the end

Finishing means leaving the contract written. The check at the end reads the
finished contract, so its shape is already guaranteed by something other than
you. What no check can see is how the turn ran: a turn that wrote nothing until
its last second and then closed perfectly passes every validation. That is what
the skill owns. "The gate at the wall" below sets out the three cases the stop
gate decides between, and why the final message is not an input to it.

### 2. Adopt the contract you were born with

It exists before you read your goal. `# Your Contract` shows it to you, and your
first `gaia contract set/add/fill --draft-id <contract_id>` adopts it; there is
no separate adoption step. Pass `--draft-id` on every later call; the harness
stamps `agent_id`.

The gate checks that identifier's shape. Nothing checks that it is *yours*. A
`gaia contract init` run on a turn that already has a contract mints a second,
well-formed identity that passes every validation and that nobody is watching:
your evidence lands on it, while the contract your dispatch is bound to stays
open, is reaped unfinalized, and is what the orchestrator reads when it asks how
your turn went. `init` is only for a turn that received no contract at all --
see "No contract at dispatch" under Edge cases.

### 3. Grounding, in precedence

Ask what pattern already governs what you are about to do, in precedence: what
was injected (already paid for -- do not re-derive it with a tool call) ->
memory, which is queryable and not merely received, since what arrived at
session start is a sample and `gaia memory search` reaches the rest -> the code
already written, which decides over any description of it -> the skills ->
outside.

That order is cost and authority at once, both running the same direction. The
failure it prevents is not a wrong answer; it is a right answer in the wrong
idiom -- a solution the system already decided differently about, which whoever
reads it next now has to reconcile. Reading the injected memory sample as the
whole archive is the ordinary form of this: the turn concludes something the
substrate already recorded against.

The three moments principle 3 names exist because the pull does not happen on
its own. Measured over 1,114 dispatched turns (2026-10-23 to 2026-11-09): 60%
of `gaia memory show` calls opened a slug the goal had named, 6.2% of turns ran
a `gaia memory search`, and 1.6% opened an indexed row the goal did not name. A
specialist follows a coordinate it is handed and almost never goes looking, so
a kernel that preloads less is only a saving if the turn knows which moments
are worth one call. The moments are stated as situations, not as a step,
because a search with no question behind it returns rows nobody reads. The one
release is a goal that names its rows: the orchestrator then made the search
with the whole conversation in view, and the turn opens what it named. "The
task looks fully specified" is not a release, since it is the judgment the
numbers above show a turn making almost every time.

The search verb is written with `--workspace` for a reason that was observed,
not assumed: `gaia memory search` resolves its workspace from the directory it
runs in. From a dispatch whose shell sat outside the project's workspace
(2026-11-09), one query returned the on-topic project row first with the flag
and did not return it at all without it, and both runs exited 0. A slug opened
with `gaia memory show` does follow a project row into the workspace that holds
it (`read-map.md`); a search does not.

State no tool sequence and promise no reach. A sequence announced before the
first read is a commitment made by the part of the turn that knows least, and
reach claimed before it is exercised is read downstream as established.

### 4. One signature for what leaves the machine

Commit, write files, branch -- none of that needs a signature. Pushes, opening
the PR, applies and every other exit into the world go into one ordered set with
a single signature: a COMMAND_SET. Build it from what the plan already implies
and can be written out exactly in advance, never from what you discover as you
go. Keep it small and coherent -- one bounded operation.

Both halves have a cost. Asking per command turns the user into a
keystroke-approver, and consent granted that way has stopped being informed. But
grouping consent is not atomic execution: if the third of six fails, the grant is
terminal, the remaining three die with it, and you are back asking a second
signature for the remainder -- the interruption the set existed to prevent, now
with a half-applied change under it. A set spanning two goals therefore costs
more consent than two sets holding one each.

### 5. Cadence set by value at risk

If the turn is cut, only what you already wrote exists. A harness cut lands
mid-turn with no warning and no last message; the persister records it honestly
(`degraded` + `reaped`, in `hooks/modules/agents/handoff_persister.py`) and
cannot record work it never saw. Everything else survives in the transcript as
narrative and dies as evidence.

So the cadence is value at risk: write a finding the instant re-deriving it
would cost more than recording it, and before any step whose outcome you cannot
predict -- a long synthesis with no tool calls in it, an approval handoff, a
mutation, the final message -- confirm you are already complete enough to be
resumed from.

The same reason is why the close is not where the record gets composed: a
summary written from memory at the end is a second telling, produced under the
pressure that ends the turn, and it drops fields. What the contract already
holds gets queried later, at whatever granularity the question needs.

### 6. Progress read from the record, not announced

Half a turn is legible from outside only through what it already wrote: the
evidence lists, `pending_steps`, and the harness record of each tool call. A
turn observed mid-flight either reads as "four files in, two findings, one step
left" or as an opaque box, and that difference decides whether the orchestrator
waits or dispatches again over the top of you.

There is no phase field to set. A self-declared phase was never read by any
code, and a label written to satisfy a checklist states something the record
cannot back -- worse than a gap, because a reader cannot tell it from a true
one. Keep `pending_steps` naming what is left; the lists show what is done.

### 7. Verified increments, and which search a failure calls for

Close each piece verified before starting the next: compounding failures grow
exponentially, and separating two entangled failures costs far more than
verifying the first one did. Verify by result -- an exit code says the command
ran, not that the state changed.

The acceptance to verify against is already in hand: the `acceptance` lines of
`# Your Contract` on a plan-bound turn, the goal's own assertion otherwise. A
`command` gate is one you can run yourself, so run it before returning and again
after every fix until it holds; a gate you cannot make pass is declared in
`open_gaps`, never left for the verifier to discover. A `semantic` gate is a
rubric: judgment settles it, not a retry, so state what a reader should check
and let the independent verifier grade it.

On a failure, search before retrying; do not vary the attempt. Which search
depends on what failed, and the two pull opposite ways:

| What was rejected | What to do | Why |
|---|---|---|
| Your **contract** | Reissue it complete, without re-investigating. Two attempts, maximum. | A problem of form. The knowledge is already in the record; re-running the investigation burns the context principle 5 was protecting and changes nothing about the rejection. |
| An **operation** | Go back to the sources before retrying. | A problem of knowledge. Retrying with variations is guessing, and each variation leaves another unexplained state on top of the one you could not explain. |

### 8. The three doors before blocking

Three doors come first: is the answer already in the goal you received? is it in
context, or in memory you can query? is it a material choice only the user can
make -- then close `NEEDS_INPUT` naming the concrete options, which is how the
question reaches them.

Blocking is the fourth door and the costliest. It and `NEEDS_INPUT` both end the
turn, but not alike: an answered question comes back to you, and the resume
hands your own draft back unreset, so the turn continues with everything it
gathered. `BLOCKED` says an external obstacle stands in the way, so the
orchestrator routes it to whoever owns that obstacle -- a different agent, from
zero, with none of what you found. Take it when no answer would unblock you, not
when you have not asked.

### 9. Why a self-declared pass is worth nothing

Evidence is the command's output, not your assertion about it. On a `COMPLETE`
the gate requires the verification field to say `pass`; nothing checks whether
it is true, so a fabricated pass passes -- and at the wall it is
indistinguishable from a real one, which is exactly why its whole cost lands on
whoever trusts it next. A turn bound to a plan task cannot seal itself: it
closes `NEEDS_VERIFICATION` and an independent verifier promotes it.

### 10. The closing state

`IN_PROGRESS` (work can continue), `BLOCKED`, `NEEDS_INPUT`, `APPROVAL_REQUEST`,
`NEEDS_VERIFICATION`, `COMPLETE`. Only `COMPLETE` is terminal. Set the closing
state in the contract, then `gaia contract finalize --draft-id <contract_id>` as
your last tool call. A rejection at this seam is a form problem, repaired the
way principle 7 says a rejected contract is -- reissue complete, do not
re-investigate.

### 11. Why the costs of degrading and faking are not symmetric

What you could not do, what you did not verify and what stayed open are part of
the record too. A gap declared is routed: the orchestrator dispatches it or puts
it to the user. A gap hidden is found later by whoever already built on the
claim that it was closed.

The costs are not symmetric. A partial turn that says so is worth exactly its
evidence. A complete-looking turn with one invented field is worth nothing,
because a reader who catches one has no way to bound how many others there are.

### 12. Why worktree scope is not about disk cost

The read half of the rule is the one that is easy to skip, because staying on
the live tree feels like the path of least resistance. It is not a shortcut:
`gaia worktree create` checks out one branch at one commit, frozen at creation
time -- the remote's default branch as just fetched, or the `--base` given,
never the live tree's HEAD. Investigate inside it and every file read, every grep, every git status
reflects that frozen commit -- not the edits another turn has sitting
uncommitted in the main tree right now. A finding built on that view is a
finding about a repository state nobody currently occupies, and it is wrong in
the specific, silent way that is hardest to catch: it looks like the live
repo and is not.

The write half exists because the same repo directory is not safe to share.
`git`'s working tree and index are single-writer state: a `git checkout` in
one process changes what HEAD means for every other process still pointed at
that path, and two writers touching the index at once corrupt whichever one
loses the race. This repo measured both failure shapes before the rule
existed: a session's mid-turn branch checkout landed a concurrent session's
commit on the wrong branch, and a turn that believed itself the only occupant
of a shared tree ran `git stash push` -- a mutation, not the read-only probe it
thought it was -- into work another agent had in flight. `gaia worktree
create`/`release` (T0, see `security-tiers`) is the isolation that removes
both failure shapes at the source: one tree, one index, one writer.

## The state machine

**`agent_status.agent_state` -- the communication machine.** How the turn
currently reports back. It feeds routing and the finalize gate.

| State | Meaning |
|---|---|
| `IN_PROGRESS` | Work can continue. Not a closing state -- `finalize` refuses it. |
| `BLOCKED` | An external obstacle prevents progress. |
| `NEEDS_INPUT` | A material choice only the user can make. |
| `APPROVAL_REQUEST` | Exact T3 consent is handed off. Requires a non-empty `approval_request.exact_content`. |
| `NEEDS_VERIFICATION` | A plan-task-bound producer's result handed to an independent verifier; finalize refuses it on an unbound turn. |
| `COMPLETE` | Terminal, and the only terminal one. |

Canonical list: `VALID_PLAN_STATUSES` in `gaia/state/__init__.py`, re-exported
by `hooks/modules/agents/response_contract.py`.

The row column has one more value no agent writes: `DISPATCHED`, the birth
value of `agent_contract_handoffs.agent_state` (`gaia/store/schema.sql`).
Mirrored `set`/`add`/`fill` writes do not move it, so a row reads `DISPATCHED`
until `finalize`, the SubagentStop persister or the host-death reaper closes it;
`gaia contract list --state DISPATCHED` lists those rows.

A turn sits at `agent_state=IN_PROGRESS` through all of its work; where it
stands inside that work is read from the record (principle 6), not from a field.

## Where each moment's answer lands

The envelope is a form with one section active at a time. This maps a turn's
moments onto the sections they fill; several sections span more than
one moment, because the work does.

| Moment | Section |
|---|---|
| `framing` | No section of its own. Its output is one `evidence_report.key_outputs` note: the goal restated, and what the available context lets you do about it. |
| `investigating` | `evidence_report` -- `patterns_checked`, `files_checked`, `commands_run`, `key_outputs`, `verbatim_outputs`, `open_gaps`. Keeps accumulating once execution starts. |
| `planning` | `agent_status.pending_steps` (the ordered list of remaining pieces); `approval_request` when a COMMAND_SET is required -- opened here, plan-first. |
| `executing` | `evidence_report` continued, including `cross_layer_impacts` for what the change reaches outside the file it was sent to; the runtime's typed COMMAND_SET progress fields; `failure_report` when something breaks. |
| `verifying` | `evidence_report.verification`; `consolidation_report` for multi-surface work; the closing `agent_state`. |

`pending_steps` doubles as the progress meter. Retire an entry as its piece
finishes (`gaia contract set agent_status.pending_steps '[...]'` with the
remaining entries only): the list shrinking is what an observer polling the
contract mid-flight sees as progress, and `COMPLETE_SHAPE` requires it empty at
the close anyway.

Keep approval payloads inside `approval_request`; do not copy command text into
evidence fields.

## The dispatch kernel, field by field

`# Your Contract` names a contract that already exists -- as a row in gaia.db
and as an on-disk draft -- before you run anything.

| Field | Meaning |
|---|---|
| `contract_id` | The id passed as `--draft-id <contract_id>` on every `gaia contract` call. It addresses both the row and the draft. |
| `agent_id` | Stamped into `agent_status.agent_id` by the harness; the CLI refuses an agent write to it. Shape: `a` plus 16 or more lowercase hex characters. |
| `goal` | The assignment, whole and bounded. Nothing outside it belongs to this turn. |
| `role` / `surface` | The turn's relationship to the task, and the surface that owns it. |
| `project` | The project this turn is about, as `name (/abs/path)`. Dispatch data first (the orchestrator's `project=<name>` token), cwd resolution only as fallback. A name the substrate does not know yet appears bare, with no path suffix. Absent when the dispatch named no project and the cwd matched none. |
| `workflow` | Indented under `project`: how work lands in that project -- integration, target branch, channel -- as the `workflow` key of its `project_identity` entry declares it (`gaia/identity_shape.py::DECLARED_WORKFLOW_KEY`). A value to obey, not to rediscover. Present only when the entry declares one; a project that declares nothing gets no line and no guessed default. |
| `can_read` / `can_write` | The menu of project-knowledge sections this turn may pull on demand and cite, and the ones it may propose updates to. The `can_read` sections the dispatch project holds also arrive in `# Project context`: whole when they fit the budget, else one `gaia context get-contract` pointer per section. |
| `plan_task_id` + `acceptance` | Present only on a plan-task-bound turn: the binding and the verifiable floor the increment must clear -- the assertions principle 7 loops against. Such a turn cannot self-`COMPLETE`; it closes `NEEDS_VERIFICATION`. |

Five blocks follow `# Your Contract`, in this order. `# Scope preferences:
<chain> (N)` lists every live preference of the dispatch's workspace, group and
project, each line a title, `scope=` and the `ref=memory:...` that `gaia open`
opens. `# Scope memory: <chain>` is one line counting the chain's facts and
lessons and the project's other standing notes, none of them preloaded, with
the search and show verbs that read them
(`hooks/modules/context/kernel_builder.py::build_memory_block`). The user's own
rows never reach a kernel: the preferences that touch the output travel in the
goal. `# Project context` carries the dispatch project's `can_read`
sections: whole when they fit what the budget leaves, else one pointer line per
section naming its `gaia context get-contract` verb, else a single line naming
the sections
(`hooks/modules/context/kernel_builder.py::build_project_context_block`).
`# Environment` is one line capped at 400 chars, `<OS>; host <host>; gaia CLI
<path>; tools on PATH: <names>`, with no cwd (`session_manifest.build_environment_line`).
The names are Gaia's detected catalog, then the binaries of the user's detected
`kind=tool` rows. Under the line come at most five of those rows, each as
`tool=<binary> "<title>" [replaces=<cli>] ref=memory:user/<slug>`. `# Your CLI` is the index of what
the turn can look up on its own. A kernel still over the budget shrinks that
index to its contract verbs and `gaia --help`, then the preferences from the
end, counted as `+N more`; one that no shrink fits opens with a line saying
what overflowed and which read prints the goal whole
(`hooks/modules/context/kernel_builder.py::build_kernel_context`). Nothing else
of the scope's memory arrives, so a decision or thread the turn needs travels
as a reference in the goal; principle 3 names the moments that owe pulling the
rest, and the verbs.

### The agent_id floor is measured

`AGENT_ID_MIN_HEX = 16` in `gaia/contract/validator.py` is not a convention.
Cross-session handle collisions fall off a cliff with length, because a biased
model only collides where it can compress the digits it has to invent: 6 hex
collided on 27 of 82 handles (32.9%), 7 hex on 12 of 103 (11.7%), 17 hex on 0
of 2658 (0.0%). Sixteen is the smallest floor comfortably inside the
zero-collision regime, and is exactly what `secrets.token_hex(8)` produces --
which is what `gaia contract init` mints when no `--agent-id` is supplied.

The floor gates what an agent may mint for a NEW turn. Historical rows keyed by
a shorter handle are read back by exact string and never re-validated, so no
grandfathering window exists or is needed.

### Project knowledge arrives as far as the budget allows, the rest is pulled

`can_read` is a menu of section names. The kernel's `# Project context` block
injects the ones the dispatch project holds, whole when they fit and as
`gaia context get-contract` pointers when they do not; a pointer, and any
section of another project, is pulled when the goal needs it. Which verb reaches
those sections, why its sibling with the same `--section` flag does not, and
what each returns: `read-map.md`, "Project knowledge -- two namespaces".

An injected or pulled value is a claim about the world, not the world. When a
read this turn ran shows a different value, the turn proposes the correction
(principle 3); a guarded subset of those proposals is applied at the close
without the orchestrator, as `agent-contract-handoff` states.

## Storage and recovery

**Birth.** The `Task` PreToolUse hook creates the `agent_contract_handoffs` row
for the dispatch; SubagentStart claims it and renders the kernel. The row and
its draft are open before the agent's first token.

**Adoption.** `gaia contract set` / `add` / `fill --json --draft-id <id>` writes
the draft AND mirrors the partial envelope onto the born row, which is what
makes evidence reach the database while the turn is still running. There is no
separate adopt verb.

**Close.** `gaia contract finalize --draft-id <id>` validates and converges the
born row idempotently (add `--plan-task-id <id>` when the turn executes a plan
task). It accepts any closing state -- `APPROVAL_REQUEST`, `BLOCKED`,
`NEEDS_INPUT`, `NEEDS_VERIFICATION`, `COMPLETE` -- and refuses `IN_PROGRESS`,
the one state that says the turn has not ended. `gaia contract validate
--draft-id <id>` runs the same shape check without persisting.

Do not pass `--session-id` unless the dispatch handed one over -- to `gaia
contract`. The born contract row already carries the session attribution, and
an invented value (the literal `unknown`, say) corrupts it. An approval request
takes no identity flags at all: it is sealed to the session and agent from the
dispatch environment (`subagent-request-approval`).

**An approval request ends the turn.** Close `APPROVAL_REQUEST` and finalize;
do not plan to stay in the turn for the answer. The orchestrator presents it
and, once the user decides, resumes you to run it (`execution`).

**The gate at the wall.** `_resolve_subagent_stop_gate_full` in
`hooks/adapters/subagent_stop_core.py` resolves this turn's own dispatch row and
decides in three cases, all of them about the row -- nothing in the agent's
final-message text is read:

1. Row reachable and cleanly finalized -> its persisted envelope is validated
   (`GATE_SOURCE_ROW`).
2. Row reachable but not cleanly finalized -> reject
   (`GATE_SOURCE_ROW_UNFINALIZED`), softened to a non-rejecting
   `salvaged_truncation` verdict only when the stop was a harness truncation.
3. No row reachable at all -> reject (`GATE_SOURCE_ROW_MISSING`), softened the
   same way on a harness truncation.

A gate that raises yields a non-rejecting verdict recorded as `GATE_SOURCE_GATE_ERROR`, never as a missing row.

No fenced block is required in the final message: the fence was retired as an
input to the close, and the row is the only source the gate reads. The fence
survives solely as one of four identity lanes in
`hooks/modules/agents/handoff_persister.py::resolve_minted_agent_id` -- a hint
about WHICH row is this turn's own, which can never make an unclosed row read
as closed.

**The reaper is not a second way to close.** A turn that stops after its last
`fill` leaves the row where the draft left it: open. Two lanes stamp
`degraded` + `reaped`, forensic cleanup that records that `finalize` was never
called. The SubagentStop persister (`hooks/modules/agents/handoff_persister.py`)
does it when the stop event fires and the turn never recorded its own close. A
host that dies (SIGTERM) fires no stop event, so SessionStart runs the
host-death reaper (`hooks/modules/agents/dispatch_lifecycle.py::reap_stale_turn`,
called from `hooks/modules/session/session_lifecycle.py::run_start_maintenance`
with `gaia.store.writer.STALE_TURN_SECONDS`, two hours): a `DISPATCHED` row whose
harness agent recorded no tool call in that window, that no live attestation
ledger vouches for, and whose session the registry does not hold live (nor the
starting session after a compact or resume) is reaped. `gaia contract reap
--older-than-seconds N` runs it by hand. The two lanes leave different rows: the
stop-hook lane keeps the `agent_state` last mirrored, so its reaped row can read
`NEEDS_VERIFICATION` or `APPROVAL_REQUEST`; the host-death lane
(`gaia.store.writer.reap_stale_dispatched_handoffs`) writes `IN_PROGRESS` and
replaces the envelope with `degraded: true`, `reaped: true` and
`backstop: "dispatch_lifecycle.reap_stale_turn"`.
`agent_state` alone never says whether the turn is alive, the row's `cut_reason`
does. A reaped row never earns `COMPLETE`.

**Recovering a cut turn.** The verbs and their addressing modes are in
`read-map.md`, "The record of past turns"; what matters here is that recovery is
safe. `gaia contract view` never writes, so it may be pointed at any row --
historical, cut, or another agent's -- and it recovers accumulated evidence from
the row's `raw_handoff_json` when no draft file remains. `gaia contract list
--cut` is the filter that finds those rows in the first place.

**Four things the CLI does to your contract without being asked.** None is
silent: each is printed on stderr and carried in `--json`, because a write that
lands differently from what you sent is exactly what must not happen quietly.

1. **Canonicalization on write.** A validated value is persisted in its canonical
   spelling -- `agent_state: 'in_progress' -> 'IN_PROGRESS'`, reported under
   `canonicalized`. What you read back is the canonical form, not your input.
2. **Repair of an inherited draft.** A draft carrying a key from an older
   vocabulary would otherwise reject every write, including the one that would
   fix it. `_sanitize_inherited` drops the undeclared key on the way IN and says
   so (`[SANITIZED] removed <key> ...`, `sanitized` in `--json`). The read verbs
   pass `sanitize=False`: `validate` and `view` report the draft as it actually
   is.
3. **A continuation minted when you write over a closed contract.** A turn that
   already declared a close and writes again is a NEW turn: the write lands on a
   fresh contract recording which one it continues -- usually the one the
   resumption already opened and named in `# Your Contract (resumed)`
   (`agent_contract_handoffs.continues_handoff_id`), and the closed row is read,
   never written. A mint is reported in `--json`, on stderr, and as a
   `contract.continuation` harness event; a write or `finalize` that resolves a
   closed id to a link already open says so on stderr. Read the whole chain back
   from any link with `gaia contract chain`.
4. **A mirror that did not land.** `set`/`add`/`fill` reflect the partial
   envelope onto the born row best-effort. A draft with no born row mirrors to
   nothing, and the call still exits 0 -- so it reports `mirrored: false` with a
   `mirror_skipped_reason`. Treat that as evidence NOT reaching the database.

## Edge cases

**Build order for a terminal state.** Validation runs on every write against
the FULL envelope, not just the field being set. So fill the fields a terminal
state depends on FIRST -- `evidence_report.verification` for `COMPLETE`,
`approval_request.exact_content` for `APPROVAL_REQUEST` -- and set
`agent_status.agent_state` to the terminal value LAST. Reversing the order
rejects the `set agent_state COMPLETE` call with `VERIFICATION_RESULT`. A
rejected write leaves the draft at its last-known-good state, but a terminal row
is immutable once `finalize` persists it.

**The turn that never leaves framing.** A question answered entirely from
already-known context closes `COMPLETE` with short evidence lists, and that is
honest: only `COMPLETE_SHAPE` and `VERIFICATION_RESULT` gate it. `finalize`
still runs.

**An unresolved contract at dispatch.** Turns of one type dispatched in one
message share every key their start can see, so each arrives with a
`# Your Contract (unresolved)` block naming the candidate contracts. The first
tool call claims the turn's own row by the host's call id and brings
`# Your Contract` with it; adopt that. If it does not come, adopt with
`--draft-id` the candidate whose goal is yours, and never mint one with `init`.

**No contract at dispatch.** A dispatch outside this harness arrives with no
contract block at all. Then and only then: run bare `gaia contract init` (no
`--agent-id`), reuse the identity it mints, and work the protocol identically.
An unclaimed born row, if one exists, is closed by the stop-hook persister,
never by the agent.

**A failed COMMAND_SET is frozen.** Stop on the first non-zero or mismatched
result. Preserve the completed, failed and untouched indexes with the exact
command, exit status and stderr; do not claim the effect occurred. The grant is
terminal -- it cannot authorize a retry or any remaining index. Continuing
requires fresh read-only investigation and a new request-set for every retry or
remainder command still needed.

**Blind verification has two seams.** The SubagentStop gate
(`_blind_verification_required` in `hooks/adapters/subagent_stop_core.py`) and the CLI
finalize path (`cmd_finalize` in `bin/cli/contract.py`, resolving the binding
via `dispatched_binding_plan_task_id_by_contract`) apply the same decision, so
neither is a bypass of the other. The decision is a pure function of
`(agent_state, plan_task_id)` -- not of the agent's role, not of the turn's
kind. A turn with no `plan_task_id` (investigation, memory, a free-standing
verifier turn) is unbound and may self-`COMPLETE`.

**A verifier turn binds differently.** It carries `parent_handoff_id` and no
`plan_task_id` of its own; the binding reaches the task through its producer.
What a pass promotes is the task's gate (`gaia task gate set-status`), never the
producer's row, which stays as it closed; the Resume point settles a bound row
by the task's status (`gaia/session_snapshot.py::_open_contracts`). A fail
returns the task to the producer with evidence. An unbound turn has no task to
promote, which is why finalize refuses its `NEEDS_VERIFICATION`
(`gaia/contract/crosscheck.py::validate_verification_binding`).
