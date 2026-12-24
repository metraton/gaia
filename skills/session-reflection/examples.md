# Session Reflection — Examples

One session, in order: a compaction that carries, then the close that
resolves.

## Compacting, in Claude Code

The session changed the surface-routing matcher. The user says "compactemos".
Compacting needs no reflection, and none has run: two matters are still open.
The orchestrator calls `mcp__gaia__compact_when_idle`, which answers with
session `3f9c...`, then writes the optional hand note:

```text
gaia session resume-point set --session-id 3f9c... --text "Next: re-run tests/routing after the matcher change. Plan 7 task 42 stays open; no approvals in flight." --caller main
```

It ends the turn with "I requested the compaction; it runs once this turn
ends." It asks nothing about the two open matters: the summary carries them.
When the compaction runs, the summary ends with:

```text
## Backed changes not yet stored
- Routing has one source of truth, the agent frontmatter the seeder reads. Backing: commit 4c1e9a2, tools/scan/seed_surface_routing.py.

## Unconcluded
- Whether the three agent files keep their keywords block until the next release or lose it now.
- Whether routing should score an artifact above a command when both match.
```

The birth that follows shows the hand note as `note:` under "Resume point",
and then one line:

```text
After this compaction: store in silence each line under your summary's "Backed changes not yet stored", and leave its "Unconcluded" section as it is.
```

The orchestrator loads `memory` and writes the one backed line as its row,
with the backing the summary named:

```bash
gaia memory add --name=decision_routing_frontmatter_is_source --type=decision \
  --kind=decision --project=gaia --workspace=me \
  --description="Routing: the agent frontmatter the seeder reads is its one source of truth." \
  --body="..." --backing="commit 4c1e9a2, tools/scan/seed_surface_routing.py" --caller main
```

Then it answers what the user asks next. It does not announce the row and
does not raise the two unconcluded matters. A second compaction later copies
that `## Unconcluded` section whole and lists `none` above it.

If the host refuses the compaction, the user sees a notice and the next turn
carries "[gaia] The compaction you requested did not start: ..."; the
orchestrator then says it did not happen and asks the user to type /compact.
With mods disabled, no tool is listed: the turn ends with "Type /compact to
compact the session; I cannot start it here."

## The close that resolves what the compactions carried

User: `cerremos la sesión`.

Since the last summary the first unconcluded matter concluded: the user said
"take them out now" and commit 9d02f1c removed the blocks. The second never
did. Step 4 sweeps the two initiatives the session touched:

```bash
gaia memory get-relevant --initiative=gaia --json
gaia memory get-relevant --initiative=gaia_system --json
```

The `gaia` corpus returns `thread_routing_keywords_decision`, opened before the
matcher stopped scoring keywords. No turn of this session mentions it; the
sweep finds it, and the code settles it.

The working table (internal, never shown):

```text
| Item | Backing, or none | Home | Operation |
| Routing has one source of truth: the agent frontmatter | commit 4c1e9a2 | decision_routing_frontmatter_is_source, written after the compaction | SKIP |
| The keywords blocks leave the three agent files now | "take them out now", commit 9d02f1c | the commit | SKIP |
| "Decide whether keywords stay a routing signal" | the matcher change, commit 4c1e9a2 | thread_routing_keywords_decision | TRANSITION -> closed |
| Migrate the remaining surfaces | task 42, opened and still pending | plan 7, task 42 | SKIP |
| Artifact above command when both match | none | the user | LIST |
| The seeder accepts a keywords block and drops it with no warning | three surface_routing rows seeded without the key | feedback_seed_surface_routing_silent_keywords | SAVE under gaia_system |
| A force push was proposed on a branch another writer shares | the user refused the command; nothing in the dispatch said the branch was shared | feedback_dispatch_omits_shared_branch | SAVE under gaia_system |
```

Four things carry the shape:

- The first unconcluded matter left the list because a fact concluded it, and
  it needed no row: the commit already holds it, so it is a `SKIP` naming the
  commit.
- The second has no backing, so nothing is stored. It is not a decision, and
  writing it as one would bind later work to a choice nobody made.
- The `TRANSITION` exists only because of the sweep, and closing that thread
  is what keeps the worklist from accumulating.
- The `SKIP` on task 42 was verified by opening the task. Had it shown `done`,
  the same item would have been a `TRANSITION`.

Nothing here is a conflict between two backed readings, so the user is asked
nothing. The transcript holds three signals: the matcher's tests ran in a
second turn that re-read what the first had read; the user named the three
agent files twice; and he refused a `git push --force` the orchestrator
proposed on the shared branch. The first is the orchestrator's, the second
his. The third would happen to any user, because nothing told the
orchestrator the branch was shared, so it is the last row of the table, a
Gaia defect, and never a sentence. What he reads is the reflection, whole:

```text
The session is closed. One thing is still yours to decide.

Saved: routing now has one source of truth, the old keywords question is closed, and two Gaia defects are filed (the seeder drops keywords silently; a force push was proposed on a shared branch).

Still open, and yours
- Whether an artifact should score above a command when both match. Nothing was stored; it needs your call before the next routing change.

Orchestration
- I sent the matcher change and its tests as two turns, and the second redid the first one's reading; next time one turn carries both.

For you
- You named the three agent files twice; putting them in your first message saves that round.
```

"Saved" is one line. Its first name is the row written in silence after the
compaction: the close is where it is reported. Each sentence under the last
two headings names a moment of this session and an action for next time; a
sentence such as "communication could be clearer" names neither and is cut.
