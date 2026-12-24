---
name: session-reflection
description: Use when the user asks to close a session, to reflect on it, or to compact it -- "cerremos la sesión", "cierra la sesión", "reflexionemos", "reflexionemos sobre la sesión", "cerremos esto", "guardemos lo que aprendimos", "compactemos", "compacta", "close the session", "let's close this session", "let's reflect on this session", "wrap up this session", "compact the session" -- or when substantial work ends and what it left open needs a home. Closing and compacting are two acts, and asked only to compact, only the "Compacting" section applies.
---

# Session Reflection

Session reflection is the session close: the moment the user says the session
is over and everything it left unconcluded gets resolved. It reclassifies what
now has a fact behind it without asking, hands him the short list of what
still needs him, reconciles this session's briefs, plans, tasks and pending
specialist proposals, and ends in a reflection that fits one screen.

It is the second of the two moments `memory` names ("Curating: one rule, two
moments"). The first is compaction, which only carries: its summary lists the
changes with backing for the next context to store in silence, copies the
unconcluded items forward, and asks the user nothing. The close is where those
items end. A compaction needs no reflection first and is safe at any time
("Compacting").

Upstream are the transcript, the latest summary's `## Backed changes not yet
stored` and `## Unconcluded` sections when the session was compacted, and the
specialists' contracts. Downstream are the store, which must end up saying
what holds now, and the user, who reads the reflection once.

## Process

1. **Gather what is unconcluded.** Start from the latest summary's
   `## Unconcluded` section when there is one: it was copied whole across
   every compaction, so it holds items the transcript no longer shows. Add
   what the conversation since left open and every change with backing not
   stored yet. Then recover the arc from the session opening for what neither
   holds -- recency is not weight, and a contract's `open_gaps`,
   `cross_layer_impacts` and `failure_report` count even where the user never
   reacted (`reference.md`, "Recovery pass").
2. **Resolve each item by `memory`'s hierarchy.** An item that now has a
   fact, code, an artifact or a conclusion behind it is reclassified without
   asking: it stops being unconcluded and is stored as what it concluded, a
   new row written with `--backing` that supersedes what it changes, or the
   closure of the thread it settles. An item with no backing is not stored as
   a decision; it goes on the short list the user gets. Two backed readings
   that cannot both hold, where the wrong pick would cost him, are the one
   thing he is asked, and this is the only moment it is asked.
3. **Reconcile this session's work objects.** Briefs, plans, tasks,
   approvals and the pending proposals of this session's specialists are read
   from the store, never from the conversation, which cannot close an object
   the store still shows open. Accept or dismiss each pending proposal of this
   session's contracts, close a brief that verifies, and leave a task's
   promotion to `gaia-verifier`.
   `reference.md` ("Reconcile inventory") gives the read for each object and
   says which reads filter by session.
4. **Sweep each initiative the session touched, in reverse.**
   `gaia memory get-relevant --initiative=<key>` returns that whole pending
   set uncapped, with bodies; ask of each row whether this session closed,
   advanced or invalidated it. A search only answers whether your own phrasing
   has a row, and the closure you owe is worded as the problem looked when it
   opened. A session that produced any Gaia improvement touched `gaia_system`,
   whatever project it was working on (`reference.md`, "The reverse sweep").
5. **Run the curation, closures included.** `memory` ("Process" step 5) holds
   the boundary: nearly everything is decided and written directly. Each
   change is one `add`, with `--supersedes` when it replaces a row; a closure
   is a `reclassify`, which is non-mutative, so nothing but omission keeps a
   resolved thread open. `checkpoint` is only for an arc that passes the
   milestone test in `reference.md`, and it never carries the ordinary rows of
   a close. When it runs, it names the arc's owner with `--project <name>` or
   `--initiative <key>`, since a workspace alone cannot hold a `pending`.
6. **Write the reflection** ("Output"), then read back the rows it names.

### Working table

One internal row per item before anything is written, so no item is resolved
twice or dropped. It never reaches the user.

| Item | Backing, or none | Home | Operation |
|---|---|---|---|
| the matter, in the user's words | the commit, file, contract or words that settle it | slug, brief/plan/task id, or initiative | SAVE, APPEND, TRANSITION, LINK, SKIP, LIST or ASK |

`SAVE`, `APPEND`, `TRANSITION`, `LINK` and `SKIP` are adjudicated by `memory`;
a closure or graduation is a `TRANSITION` materialized as `reclassify`, and
`SKIP` is a home only when it names the canonical object that already owns
the item. `LIST` is an item with no backing, handed to the user unresolved.
`ASK` is the conflict of step 2. A Gaia improvement takes the four-field shape
in `reference.md` ("Gaia improvement shape") and is a `SAVE` under
`gaia_system`.

## Output

The reflection is what the user reads, once, to know the session is closed. It
fits one screen and has four parts in this order, each left out when empty:

1. **Saved.** One line: what was stored, closed and filed, in plain names, his
   own rows first. When the names would not fit the line, they are counted and
   only the ones he would act on or veto are named; the rest stays one
   question away.
2. **Still open, and yours.** The unconcluded items with no backing, one short
   line each: what is undecided, and what he would have to decide. A conflict
   is put as its two options.
3. **Orchestration.** At most two sentences on how the orchestrator could have
   run this session better.
4. **For you.** At most two sentences on what he could do differently.

Each sentence of parts 3 and 4 names one real moment of this session and one
action for next time. That is an after-action review joined to feedforward: it
says what happened and what to do when it comes up again, and it never grades
the session or the person. The moments are drawn from signals the transcript
holds: a correction he had to make, something he repeated, work that was
redone, a question he should not have been asked, a command he refused. No
signal means no sentence, and a sentence that could close any session is cut.
What any user would want is not advice for him and is never left as a
sentence: it is a Gaia defect, filed under `gaia_system` and named in part 1.

The form follows `human-register`. The point opens the text: the session is
closed, and whether anything needs him. Things go by their plain names, and
an id appears only where he needs it to open or veto a row. No working table,
no CLI verb, no recap of what he just read. `examples.md` shows a whole one at
that length.

## Compacting

A compaction is the first moment: it carries and never resolves. Before every
compaction, manual or automatic, the PreCompact hook writes this session's
ledger from the database -- its open contracts, its pending signatures, the
memory it wrote, the worktrees its agents opened -- and the birth that follows
renders it as `## Resume point`. The summary itself ends with two fixed
sections
(`hooks/modules/context/compact_context_builder.py::build_summary_instructions`),
asked of the summarizer by the compaction mod and again by every birth's
`## For the summarizer` section, which reaches it where a host drops the mod's
copy:

- `## Backed changes not yet stored`: each thing the conversation changed or
  settled that no row, brief, plan or task holds, with its backing.
- `## Unconcluded`: each matter discussed and not concluded, copied whole from
  the previous summary's section and only extended or struck.

The birth after a compaction then carries one line saying to store the first
section in silence and leave the second as it is
(`hooks/modules/session/session_manifest.py::build_after_compaction_line`).
Do exactly that: load `memory`, write each backed line as its row, and go on
with what the user was doing, with no question and no report. The rows show
in the reflection at close. Nothing in `## Unconcluded` is asked, stored or
answered until the user closes the session; a session that ends with no close
loses that list, and that is accepted.

When the user asks to compact, the session id is the `session=` line of the
`## Environment` block:

1. **Request the compaction.** Call the host's compaction tool once:
   `mcp__gaia__compact_when_idle` in Claude Code, `gaia_compact_when_idle` in
   OpenCode. It schedules the compaction for when the current turn ends, never
   mid-turn. The host can still refuse it.
2. **Optionally leave a hand note.** Only what comes next and no row holds --
   the exact next action, the active files: `gaia session resume-point set
   --session-id <id> --text "<text>" --caller main`, at most 2000 characters. It
   appears as `note:` only in this session's Resume point; the ledger already
   carries the contracts, signatures, memory and branches, so do not restate them.
3. **End the turn** with a line saying the compaction was requested -- not
   that it will happen.

If the next turn carries a note that the compaction did not start, tell the
user so, name the host's reason, and ask them to type `/compact`.

Compact when the user asks, whether or not a close ever ran: do not offer a
reflection first and do not hold the compaction for one. The ledger carries
the durable state, the summary's two sections carry the rest, and the hand
note is where the exact next action goes.

**Without the tool** -- a headless Claude Code session (the desktop app, `-p`,
the SDK), where the host cannot compact from a mod, Claude Code with mods
disabled or older than 2.1.287, or any host that does not list it -- nothing
the orchestrator runs can start the compaction. Skip step 1, optionally leave
the hand note (step 2), and end the turn asking the user to type `/compact`.
Never report a compaction you did not start.

When the user types `/compact` without asking to compact first, nothing above
runs: the PreCompact hook still writes the ledger, the summary still ends with
its two sections, and the hand note appears only if one was written for this
session.

## Ownership and consent

Only the orchestrator curates: it resolves, reconciles and writes, a
specialist's `memory_delta` or `update_contracts` is a proposal it accepts or
dismisses, and `gaia-operator` materializes an instruction already decided.
Consent mechanics belong to `memory`; an operation that needs a signature is
delegated through its approval flow and never autoexecuted. Independent
operations are best-effort, so a partial result is reported per operation and
never as a closed session. The reflection itself is not a durable object.

## Handoffs

- Load `memory` for the hierarchy, the exception boundary and the verbs.
- Load `human-register` before writing the reflection.
- `reference.md` holds the recovery pass, the reverse sweep, the reconcile
  inventory, the Gaia improvement shape and the anti-patterns.
- `examples.md` holds a whole close and a compaction, in Claude Code.
