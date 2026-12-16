# Session Reflection — Reference

Recovery and reconciliation mechanics for the session close. `SKILL.md` carries
the process and the reflection's shape; this holds the recovery pass, the
sweep detail, the reconcile inventory, the Gaia-improvement body, and the
milestone test.

## Recovery pass

Start from the latest summary's `## Unconcluded` and `## Backed changes not
yet stored` sections when the session was compacted, then walk what the
transcript still shows from its first turn and collect four independent
streams:

1. explicit acceptance, rejection, correction, deferral, and closure;
2. user reactions to specialist results;
3. durable work objects mentioned or changed;
4. contract findings from `cross_layer_impacts`, `open_gaps`, and
   `failure_report`.

Keep concluded and unconcluded disjoint. A topic discussed with no backing --
no fact, code, artifact or conclusion that settles it -- remains unconcluded,
and it reaches the user as a list item, never the store as a decision. A
specialist finding can become a Gaia improvement without being a decision.

The same walk collects the reflection's signals, each with the turn it
happened in: a correction the user made, something he repeated, work that was
redone, a question he was asked that a fact or a row already answered, a
command he refused. A signal that would recur for any user is a Gaia defect
(below), not a sentence of the reflection.

The transcript is only half the input. It shows what the session produced; it
cannot show what the session silently resolved, because a pending opened three
sessions ago is not mentioned by the turn that finally makes it moot. That half
comes from the sweep.

## The reverse sweep

For every initiative the harvest touched, read that initiative's whole live
corpus and triage it row by row:

```bash
gaia memory get-relevant --initiative=<key> --json
```

The mode is deliberately uncapped — the whole live-pending set with `body`
projected and `description` verbatim — because it answers a question the caller
asked rather than feeding the SessionStart budget. `memory/reference.md`
("Retrieval is cwd-INDEPENDENT") owns that contract; do not re-derive it here.

Four mechanics decide whether the sweep is complete:

- **The key is the stored initiative**, normalized at write time by
  `normalize_initiative`. Pass it as stored, not as the project's display name.
- **A project's initiative is read across every workspace.** The sweep
  resolves the key to the canonical project and returns every live-pending
  thread of it, whichever workspace wrote the row
  (`bin/cli/memory.py::_render_project_mode`,
  `gaia/store/reader.py::pending_threads_by_project`). An empty sweep of a
  project is a complete answer.
- **Rows with no initiative are their own bucket, and the only
  workspace-scoped one.** `--initiative=otros` targets the NULL-initiative
  rows of the caller's workspace plus the host and user sentinels
  (`bin/cli/memory.py::_fetch_pending_vivo`); skipping it leaves the
  least-owned pendings — the ones most likely to be stale — permanently
  unswept, and a no-initiative row of another workspace is not in the answer.
- **`gaia_system` is host-scoped, and its sweep is complete from any
  vantage.** Every `gaia_system` row is pinned to the sentinel workspace by
  the writer (`gaia/store/writer.py::apply_host_scope`,
  `HOST_SCOPED_INITIATIVES`), and the sweep reads it by key like any project.
  A `gaia memory search` from any workspace also returns Gaia's own lessons
  and defects, marked `from _gaia_host`, but only those its words match; the
  sweep is what returns the whole `gaia_system` worklist.

Ask of each returned row: did this session close it, advance it, invalidate it,
or leave it untouched? Only the last verdict produces no row in the reflection.

| Verdict | Operation | Lifecycle result |
|---|---|---|
| resolved, or no longer relevant | TRANSITION | `status=closed` |
| finished and left knowledge worth holding | TRANSITION | `status=graduated`, or `class=anchor` plus a `graduated_to` link from the thread |
| advanced but still open | APPEND | body grows, status unchanged |
| contradicted by what the session learned | TRANSITION + LINK | close or supersede, with the lineage recorded |
| untouched | none | stays as it is |

`memory/reference-curation.md` ("Move a note through its lifecycle") holds the exact
`reclassify` and `link` forms. Both verbs are non-mutative, so the only thing
that keeps a resolved thread open is failing to propose the row.

## Objective-state reconciliation

A `SKIP` is a claim about another system, so verify it against that system
before writing it:

- draft/open briefs and plans;
- task and gate status;
- blocked or needs-input contracts;
- approvals still in flight;
- existing curated memory on the same topic.

An item genuinely represented by one of these takes `SKIP` with the identifier
named. An item whose supposed owner turns out to be closed, missing, or about
something else is open work that has been hiding behind a reference.

A brief is closed with `gaia brief close <name>`, which is on the
orchestrator's `gaia` CLI lane beside `retire`
(`hooks/modules/security/gaia_cli_only_guard.py::ALLOWED_WRITE_PHRASES`). It
verifies against the closed state first and writes nothing when verify fails;
only then does it close the plan, sync the ACs that compute done and close the
brief (`gaia/briefs/store.py::close_brief_verified`). The bare status write is
not a route: on that lane `gaia brief set-status <name> closed` and
`gaia plan set-status <id> closed` are refused outright as a close without
verify (`hooks/modules/security/gaia_cli_only_guard.py::_validate_orchestrator_write`).
A brief whose work was overtaken is the user's call, then `gaia brief retire
<name> --reason <why>`.

## Reconcile inventory

What a close reads, and whether the read can be narrowed to this session. The
session id is the `session=` line of `## Environment`.

| Object | Read | Filters by session |
|---|---|---|
| Contracts | `gaia contract list --session <id>` | yes |
| Approvals | `gaia approvals list` | yes, this session by default |
| Memory rows this session wrote | `gaia session snapshot --session-id <id> --list written` | yes |
| Worktrees its agents opened | `gaia session snapshot --session-id <id> --list branches` | yes |
| Memory other sessions changed | `gaia signals` | from this session's last `~ ... changed:` line |
| Pending specialist proposals | `gaia session snapshot --session-id <id> --json`, its `proposals` list | yes: pending proposals of this session's turns |
| Tasks a turn ran | the same `--json`, its `plan_tasks` list (brief, plan, task and their status) | yes: tasks bound to this session's turns |
| Briefs and plans the orchestrator edited | `gaia brief list`, `gaia plan list`, `gaia task list <brief>` | no |

The ledger (`gaia/session_ledger.py::_plan_tasks`,
`gaia/session_ledger.py::_proposals`) sees a task only through a turn bound to
it and a proposal only through the turn that made it; the Resume point shows
three of each, and `snapshot --list` does not take either list, so the close
reads them whole from `--json`. A brief or plan the orchestrator itself edited
leaves no trace there, so it is recovered from the conversation and opened one
by one. Each proposal is settled with `gaia contract proposals accept <id>` or
`dismiss <id> --reason`, or a contract's at once with `--contract-id`; one left
pending is still pending for every later session.

## Gaia improvement shape

A persistable improvement has four recoverable fields:

- Symptom: observable behavior, not diagnosis.
- Component: one precise owner.
- Evidence: observed proof.
- Reproduction: exact repeatable route, or `unknown`.

All four go whole into the row's body, which is what a later session reads
instead of reopening this one. The reflection names the defect, in plain
words, in the one line of its first part; the evidence stays one question away.

It is materialized as a `feedback` live thread with `initiative=gaia_system`
and carry-forward lifecycle — `add` on a `feedback` row is autonomous under
the exception boundary in `memory/SKILL.md`. Those two values are what
make the corpus retrievable in one read —
`gaia memory get-relevant --initiative=gaia_system` — so a defect carrying the
project's own initiative, or another type, is absent from that answer. The exact
slug, CLI flags, and body headings are defined in
`memory/reference-defect-promotion.md`.

## Milestone test

Use `checkpoint` only when the session completed a durable arc that a future
reader would recognize as a project milestone. Number of turns, number of
dispatches, or merely reaching session end are not evidence of a milestone.

## Anti-patterns

- **Scoping the pass by something other than the whole arc:** a recent-turns
  window drops early decisions that were never revisited, and scoping it to
  what the next context needs drops precisely the items only memory can
  hold. Either way the user cannot tell an omission from a judgment.
- **Confusing findings with agreements:** specialist evidence can justify a
  Gaia improvement, but presenting it as a settled decision fabricates
  consent.
- **Advice with no moment:** a sentence of the reflection that names no moment
  of this session could close any session. The user learns to skip the part,
  and then the reflection.
- **Resolving at a compaction:** asking about an unconcluded item, or storing
  it, when the summary only had to carry it. The question takes over a
  conversation that was about something else, and the row records a choice
  nobody made.
- **Asserting a home instead of verifying it:** `SKIP — already tracked`,
  written without opening the brief, plan, or task, reads as filed and is
  indistinguishable from lost. A named home is a claim; check it before
  making it.
- **Curating in one direction only:** a reflection that only opens rows grows
  the corpus monotonically until every pending looks equally live and the
  worklist stops being read. Closing is half the work.
- **Duplicating canonical work:** memory created so the reflection reads
  self-contained becomes a second source of truth that goes stale.
- **Checkpoint by ritual:** only a durable arc a future reader would
  recognize as a milestone earns one; turn count and session end are not
  evidence.
- **Curating past the witness:** asserting a closure or a settled fact the
  session itself does not support. Autonomous curation removed the pre-write
  review that used to catch this; nothing else does. Every row in the report
  still needs the same evidence a reviewer would have demanded — the sweep
  result, the verified object state, the transcript agreement — not the
  confidence that it is probably fine.
- **Assumed cascade:** treating one object's status as evidence for a sibling
  object's closure — a plan marked `active` does not tell you anything about
  its tasks' individual status, and a closed task does not tell you its plan
  is done. There is no mechanical cascade between brief, plan, and task
  status; each is checked on its own. Measured: 38 of 60 plans in the
  substrate sit open while carrying no signal from their own task state that
  would resolve that on inspection alone.
