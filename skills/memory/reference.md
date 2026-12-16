# Memory — Reference

Exact mechanics for the `memory` technique. Load this when materializing,
debugging, or auditing memory; the judgment and ownership flow stays in
`SKILL.md`. This file holds the write path (scope, the write form and its
warnings), preference surfaces and caps, what each read reaches, tool rows,
moving and batching rows, and retrieval; three sibling files hold the rest,
each loaded only when its subject is the question:

- `reference-access-telemetry.md` -- the three read counters, which surface
  bumps which, and what reads them back.
- `reference-defect-promotion.md` -- the `gaia_system` initiative shape for a
  defect that must outlive the 90-day anomaly floor.
- `reference-curation.md` -- the curate flow (lifecycle, links, dedup, pruning,
  splitting), the `append` / `add --replace` / `checkpoint` worked forms,
  accepting a proposal, reading a chain of changes, history coverage, and graph
  behavior.

## Project-scoped memory: reference `project_ref`, not the workspace

Memory rows are keyed by `(workspace, name)`, but a workspace is a
container that can be renamed, split, or hold a project that later
moves elsewhere (scan-v2: a project row re-keyed by a `movido`
adjudication carries `superseded_by`, but the memory row stays under
its original `workspace` key unless a human runs `move-memory`). A
`project_*` note that means "this is true of project X" should record
that fact durably rather than only implicitly through the workspace it
happens to live in today.

Folding a whole workspace into another is `gaia workspace retire <source>
--into <target>` (T3; `--dry-run` reports per table first). It re-keys every
curated row: `type=user` to `_gaia_user`, host-scoped to `_gaia_host`, the
rest to the target, with the links whose endpoints land together; a link
whose endpoints land in different scopes is dropped into the undo ledger.
Episodes and the other history rows keep the source name and are read
through the recorded alias, and a reader's `--workspace <source>` then
resolves to the target -- except `gaia scan`, which takes the name as given.
The source keeps its `workspaces` row but releases its root, so a scan of the
target's root adopts the repos that sat under it; re-running the retire
releases a root an earlier retire left behind. A name collision aborts the
whole retire unless `--on-conflict memory=keep-target|keep-source` settles it;
`--undo <ledger>` reverses it, giving the root back while the source's own
root is still empty.

`memory.project_ref` (schema v25, scan-v2 SV1) is the stable anchor for
this: it should hold the project's `project_identity` -- the same
vantage-independent identity scan writes onto `projects.project_identity`
(git-common-dir realpath > normalized remote > realpath path). A note keyed
this way remains correctly attributed even after the project physically
moves workspace -- the `project_ref` value does not change on a move, only
the `projects` row's `(workspace, name)` does. A `project_*` note about the
workspace as a whole (not a single project within it) legitimately leaves
`project_ref` NULL.

**Required scope (deterministic, no guessing).** `gaia memory add` requires
**at least one** explicit scope flag -- `--project` (preferred) or
`--workspace`. It never writes with project and workspace both empty: that
would leave `project_ref` NULL purely for lack of input. The function does
**not** infer scope from the cwd and does **not** fall back silently. Scope
inference from natural language ("the century project") is the
**orchestrator's** job, not the function's -- the function only accepts
explicit, resolvable scope.

- `--project=<name>` resolves the name within `--workspace` to that project's
  `projects.project_identity` and persists it as `memory.project_ref`:

  ```bash
  gaia memory add --name=project_x_status --type=project \
    --project=x --workspace=me --body="..." --caller main
  ```

- `--project-ref=<identity>` anchors directly to a known identity string
  (scripting across workspaces); mutually exclusive with `--project`.
- `--workspace=<ws>` alone (no project flag, no `--initiative`) places the
  row on owner workspace, with `project_ref` NULL and exit 0: a fact,
  preference or decision true of everything in that workspace. The write
  warns `workspace_owner`, naming the flags that place it on one project or
  group instead, since every group and project in the workspace receives it.

**Errors are structured and machine-parseable** so the orchestrator can run
the command, read the failure, and *manage* it deterministically instead of
guessing. Every failure exits non-zero (1) and, with `--json`, prints
`{"error": "...", "code": "<code>", ...}` (text mode prints
`Error [<code>]: ...` to stderr). On any of them the row is **not** written --
there is no partial or silent-NULL write:

| `code` | Cause | How the orchestrator manages it |
|--------|-------|---------------------------------|
| `missing_scope` | Neither `--project` nor `--workspace` given | Re-run with `--workspace` (degraded lane), or resolve a project and re-run with `--project`. |
| `project_unresolved` | `--project=<name>` does not exist in the workspace | Ask the user which project, or list `projects` and retry. |
| `project_workspace_mismatch` | `--project` exists, but under a different workspace (see `found_in`) | Re-run with a workspace from `found_in`, or correct the project name. |
| `project_no_identity` | Project exists but has no `project_identity` yet | `gaia scan` first, then retry. |
| `name_exists` | A row of that name already exists and `--replace` was not given | A changed agreement: new row plus `link <new> <old> --kind=supersedes`. An error in the row: repeat with `--replace` (T3). |
| `verb_retired` | `gaia memory edit` was called | Same two paths as `name_exists`. |

When `--project` resolves, the note is anchored: `memory.project_ref` = the
project's durable identity.

## The write form and its warnings

The shape `SKILL.md` asks of a row is taught by the CLI at write time;
every number and list here is read from the symbol named, so one edit moves
both. `gaia map memory` renders the whole model from
`gaia/store/memory_placement.py::model_page`, and `gaia memory add --help`
renders the kind list and the owner matrix from
`gaia/store/memory_placement.py::kinds_text` and
`gaia/store/memory_placement.py::owner_matrix_text`.

- **Kind** -- `--kind` is required and closed to
  `gaia/store/memory_placement.py::MEMORY_KINDS`; `_cmd_add` refuses a
  missing one with `kind_required` and an unknown one with `kind_unknown`,
  both printing the list.
- **Owner** -- derived from the scope flags by
  `gaia/store/memory_placement.py::derive_owner_level`: `--type=user` is the
  user, a host-scoped initiative is gaia, a project anchor or a registered
  project's key is the project, another `--initiative` is a group, and
  `--workspace` alone is the workspace. A kind the owner may not hold
  (`gaia/store/memory_placement.py::KINDS_BY_OWNER`) is refused with the
  right home by `gaia/store/memory_placement.py::placement_refusal`, the same
  rule the `trg_memory_placement_*` triggers in `gaia/store/schema.sql`
  enforce.
- **`until`** -- a preference only, parsed by
  `gaia/store/memory_placement.py::parse_until`: an ISO date, or
  `memory:<ws>/<slug>` (`user` and `gaia` name the user and host scopes).
  `gaia/store/memory_placement.py::until_holds` drops the row from injection
  once the date passes or the named row is closed, graduated, superseded or
  deleted.
- **Tool columns** -- `--binary` and `--replaces` belong to `kind=tool`
  alone; `gaia/store/memory_placement.py::tool_refusal` requires the binary
  on PATH at write, a `--replaces` CLI the classifier models, and a title of
  at most `gaia/store/memory_placement.py::TOOL_TITLE_MAX` characters. The
  Environment line comes from `hooks/modules/context/user_sections.py::tool_lines`,
  at birth and in the kernel, and the hooks read `replaces` through
  `hooks/modules/security/cli_aliases.py::declared_aliases`.
- **Supersedes** -- `gaia memory link <new> <old> --kind=supersedes` is
  refused between rows of different owner or kind, and on a cycle
  (`gaia/store/writer.py::_supersedes_refusal`). `gaia memory add --supersedes=<old>`
  applies the same rule to a row not stored yet
  (`gaia/store/writer.py::_supersedes_target_refusal`), refuses an absent or
  deleted target, and writes the row and the link in one transaction, so a
  refusal leaves nothing. It exists for the user's preference cap
  (`gaia/store/memory_placement.py::USER_PREFERENCES_MAX`): a preference that
  supersedes a live one is counted without it, and the same write with no
  `--supersedes` is refused with the cap message.
- **Birth class** -- `gaia/store/memory_placement.py::default_class`: a new row
  with no `--class` is born `thread` with `status=open` when it is a pending or
  a defect (`gaia/store/writer.py::upsert_memory` stamps the status), so
  `gaia memory get-relevant --initiative <key>` lists it; `anchor` when it is
  the user's, or a fact, preference, decision or lesson of a workspace, group or
  project; any other row (a lesson owned by gaia) is born `log`. This holds on
  every write path, `gaia contract proposals accept` included, since it lands a
  row through `gaia memory add`. An explicit `--class` wins, and a later `add`
  over the same row never changes its class.
  `gaia memory add` prints the class the row holds, and warns
  `log_indexed_nowhere` when that class is `log`.
- **Delivery** -- the user's live facts and preferences reach the birth block
  through `gaia/store/reader.py::user_memory_rows`, the user's tools through
  `gaia/store/reader.py::user_tool_rows`, and a kernel's scope chain through
  `gaia/store/reader.py::scope_memory_rows`; no user row reaches a kernel
  except as a tool line.
- **Warnings** -- `bin/cli/memory.py::_add_warnings` and the supersedes check
  in `bin/cli/memory.py::_cmd_link`. Each prints `warning: ...` to stderr (with
  `--json`, a `warnings: [{code, message}]` list) and the row is still
  written; the refusals above are unchanged.

| `code` | When | Threshold / reason |
|--------|------|--------------------|
| `description_long` | description over `bin/cli/memory.py::_DESCRIPTION_WARN_CHARS` | listings and the birth block show only the description |
| `body_long` | body over `bin/cli/memory.py::_BODY_WARN_CHARS` | a body is injected whole or dropped |
| `workspace_owner` | a non-user row with neither a project nor an initiative | the workspace owns the row and every group and project in it receives it; names `--project` and `--initiative` for a narrower owner |
| `rewrite_in_place` | `add --replace` with another body | a change is a new row plus `link <new> <old> --kind=supersedes` |
| `preference_or_bug` | a `type=user` row written with `--kind=preference` | asks whether it is his difference or a rule any user would want, which belongs to the harness |
| `tool_without_kind` | a `type=user` row of another kind whose description names an executable the user authored | a program built for him is `--kind=tool --binary=<name>` |
| `measurement_unstamped` | a description whose first word is `Measured` (or `Medido`; `gaia/store/memory_claims.py::claims_measurement`) written without both `--measured-at` and `--method` | a measured fact says when and how it was measured; the two columns are shown by `show` and `get-relevant --initiative` |
| `supersedes_reversed` | `link --kind=supersedes` whose dst was born after its src | the arrow goes from the new row to the old |
| `decision_unbacked` | a `--kind=decision` row written without `--backing` | a decision says what concluded it; one still being worked on is not a decision yet. `show`, `list --json` and `story` print the backing |

Every text-mode write (`add`, `append`, `reclassify`, `link`) closes
with `bin/cli/memory.py::_WRITE_POINTER`, the write-side twin of the read
pointer. Whether a preference is really a harness rule is left to the
writer's judgment: no check reads the body for it.

## Preference surfaces and caps

A conversation preference travels beside every prompt and is never cut from
the birth block; an existing row gains a surface with `gaia memory reclassify
<slug> --surface=<s>`. At most four conversation preferences travel with every
prompt, and the write that would mark a fifth is refused, naming the four:
unmark one with `--surface=null` or retire it. The user keeps at most 25 live
preferences (anchor, not superseded, not expired); the 26th is refused with the
oldest listed, to merge into one rule with a `supersedes` link or retire. A
changed rule is written at the cap with `add --supersedes=<old>`, which counts
the row without the one it replaces (the "Supersedes" bullet above).

## Where a read reaches

- **`get-relevant --initiative=<key>`** reads every workspace by the canonical
  project key (`gaia/store/reader.py::pending_threads_by_project`), so an
  empty answer is complete for that project.
- **`search`** reads one workspace (`--workspace`, else the one holding the
  current folder) plus the user's rows in `_gaia_user` and Gaia's own lessons
  and defects in `_gaia_host`, each of the last marked `[from _gaia_host]`
  (`gaia/store/writer.py::_search_memory_curated`,
  `bin/cli/memory.py::_hit_marks`). A row of another workspace is not in it.
  Superseded rows stay out; under `--include-superseded` each is marked
  `[superseded by <successor>]`, with `, deleted: nothing it superseded is
  revived` when that successor is retired, and each `--json` hit carries
  `workspace` and `superseded_by`.
- **A slug verb** (`show`, `append`, `reclassify`, `link` and the rest) without
  `--workspace` also reaches a project's row stored under another workspace
  (`bin/cli/memory.py::_workspace_holding`), refusing with `ambiguous_slug`
  when two other workspaces hold it. A named `--workspace` is never swapped
  for another, and `delete` never makes that jump: it refuses with
  `workspace_not_named` and names the `--workspace` to sign.

## Tool rows

A program built for the user is written the turn it is built:

```bash
gaia memory add --name=user_tool_<binary> --type=user --kind=tool \
  --binary=<binary> [--replaces=<cli>] \
  --description='<how to invoke it, when>' --body='<what it is and why>' --caller main
```

The binary must be on PATH when the row is written, and one live row describes
each binary. Environment shows the line while the binary is detected.
`--replaces=<cli>` makes the hooks judge the binary as that CLI, so it meets
every gate the CLI meets; it is refused for a CLI the classifier does not
model. The checks behind each of these are the "Tool columns" bullet above.

## Moving a row to its owner

`gaia memory move` (`bin/cli/memory.py::_cmd_move`, writer
`gaia/store/writer.py::move_memory`) re-homes a live row in one transaction.
The target is an owner spec -- `user`, `gaia`, `workspace:<ws>`,
`group:<ws>/<key>`, `project:<ws>/<name>` -- or `add`'s scope flags; `--from`
names the workspace the row sits in now (default: found as `show` finds it).
The writer derives the owner with `memory_placement.py::derive_owner_level`, so
a spec that names `group` for a registered project is refused as
`owner_mismatch`. One UPDATE re-keys `workspace`, `type`, `initiative`,
`project_ref`, `owner_level` and `kind`; `trg_memory_history` records the old
coordinates, and `_rekey_memory_neighbours` points the row's earlier history
rows and both ends of its links at the new workspace first. A type=user row
leaving the user names its new `--type`; a curated slug prefix (`atom_`,
`decision_`, `negative_`) binds its type, so such a row never becomes the
user's. Refusal codes, one per row in a batch: `not_found`, `kind_refused`,
`name_collision`, `slug_type_mismatch`, `type_required`, `owner_mismatch`,
`kind_change_alone`, `bad_owner_spec`, `bad_line`, `target_unresolved`,
`ambiguous_slug`, `write_forbidden`. A batch exits 1 when any line was refused.
`memory_history` has no kind column, so a kind changed by a move is not in the
history; the old owner is. `move` sits on the orchestrator's lane beside
`reclassify`, is refused to every specialist but `gaia-operator`, and is T0.

## Batch reclassify and link

`reclassify --from-file` (`bin/cli/memory.py::_reclassify_batch`) and
`link --from-file` (`_link_batch`) share move's batch reader and report
(`_read_batch`, `_batch_rows`, `_emit_batch`): blank and `#` lines skipped,
`-` reads stdin, JSON `{status: applied|partial|failed, counts, results}` with
the line number on each result. A reclassify line is
`slug<TAB>class=<c>[,status=<s>][<TAB>note]`; `status=null` clears, and
`writer.py::reclassify_memory(note=...)` appends the note to the body before
the commit that sets class and status, so both land or neither does.
`--from` is an alias of reclassify's `--workspace`. A link line is
`from<TAB>to<TAB>kind`, each end found as the single form finds it, written by
`insert_memory_link`, which applies `_supersedes_refusal` (owner and kind, no
self-link, no loop). Refusal codes: `bad_line`, `bad_spec`, `invalid` (the
writer's message), `ambiguous_slug`, `write_forbidden`. `--from-file` refuses a
positional slug, `--class`/`--status`, `--kind` and `--delete` beside it. Both
verbs keep their single form's lane, memory-skill guard and specialist refusal.

Anchoring is **forward-only, by design**. Rows written before this
mechanism existed stay `project_ref IS NULL` -- the memory-row-to-project
mapping is genuinely ambiguous whenever a workspace hosts more than one
project, so no backfill can guess it. A `project_*` row gets anchored only
by an explicit `--project` / `--project-ref` at write time.
`gaia/store/writer.py::upsert_memory` treats `project_ref` with coalesce-or-omit discipline:
omitting it on a later update never clobbers a previously-set anchor back to
NULL (a later `add` that re-supplies only `--workspace` keeps the prior
anchor).

**Retrieval is cwd-INDEPENDENT (schema v32, commit `d2fba1c`).** An earlier
form of `gaia memory get-relevant` (`_cmd_get_relevant`) resolved an "active
project" from the launch directory and used it to restrict/reorder results
(`project_ref = active` prioritized, a *different* project's rows dropped
out). That cwd-based project inference has been **removed** -- the launch
directory no longer filters, restricts, or reorders anything. `_cmd_get_relevant`
now dispatches on explicit flags only, workspace-scoped, never per-project by
cwd:

- **(no flag, the default)** -- the TRANSVERSAL DIGEST (`_render_digest`): a
  cross-project worklist of live-pending threads (`class=thread`, `status` in
  `carry_forward`/`open`), grouped by the canonical `memory.initiative` key,
  identical regardless of the directory the session started in. This is the
  orchestrator's SessionStart view.
- **`--sections=carry_forward,anchor,thread_open`** -- the class/status
  SECTION renderer (`_render_sections`); this is the subagent-dispatch path
  (`--sections=anchor` gives a dispatched subagent only the durable "About
  you / What I know" anchors). Workspace-scoped, never filtered or
  prioritized by the launch directory.
- **`--initiative=X`** -- PROJECT MODE (`_render_project_mode`): the explicit
  replacement for the old implicit cwd guess. Rather than inferring which
  project is "active" from where the command was launched, the caller names
  the initiative directly (normalized the same way the write side stores it,
  via `normalize_initiative`); the special value `otros` targets the
  NULL-initiative bucket. Returns the WHOLE live-pending corpus of that one
  initiative -- no top-N cap, no overflow footer, `body` projected alongside
  `class`/`status`, and `description` verbatim (uncapped, no ellipsis).
  `--max-chars` is accepted and ignored here. The attention cap that governs
  the digest and section renderers exists because THEY feed an unrequested
  SessionStart block, where the budget is scarce; applying the same cap to a
  corpus the caller explicitly asked for, for triage, would silently
  withhold part of the answer it was asked to return. This is deliberate --
  do not reintroduce the cap here to make the two modes "consistent."
- **`--types=...`** -- the legacy per-type flow (`_cmd_get_relevant_by_type`),
  kept verbatim for back-compat; also workspace-scoped only.

The *workspace* itself (not the project within it) may still be cwd-inferred
when `--workspace` is omitted -- `_resolve_workspace` falls back to
`gaia/project.py::current`, same as the write side's default -- but that is
workspace identity, not project-level filtering/reordering, and it was never
the "active project" mechanism this note is about.

This closes an asymmetry the earlier form had: read-side cwd inference used
to be justified as "read-only and deliberate... a wrong guess only re-ranks
what is shown," in contrast with the write side, which has always refused to
infer project scope from the cwd (see "Required scope" above). With the cwd
guess removed from retrieval too, both sides now share the same discipline:
neither infers project scope from the launch directory -- `add` demands an
explicit `--project`/`--project-ref`/`--workspace`, and `get-relevant` demands
an explicit `--initiative` to narrow to one project's pending work.

## Digest and anchor budgets: query mechanics

`class=anchor` and `class=thread status=carry_forward` surface through
two separate SessionStart queries, each with its own budget. `SKILL.md`
keeps the practical consequence -- an anchor never reaches the digest;
this section holds the query mechanics behind it.

- **The digest (`carry_forward`/`open`) never carries anchors at all.**
  Its query filters `class='thread' AND status IN ('carry_forward',
  'open')`, so an `anchor` row is invisible to it regardless of budget.
  Its own overflow mechanism trims whole initiatives from the tail
  (top-K initiatives, with a global "+N more projects" and a
  per-initiative "+N more in X" hint) when the ~1500-char cap is exceeded -- it never
  competes with anchors for that budget.
- **The anchor call (`sections=["anchor"]`) never carries pendings at
  all.** Its query filters `class='anchor'` only, and is additionally
  capped at a small fixed quota (`_RELEVANT_PER_CLASS_QUOTA["anchor"]`,
  identity anchors pinned first, then most-recently-updated) before it
  is even rendered -- independent of and much tighter than the
  digest's own worklist budget.
- **A three-way, single-call trim order also exists in the CLI** --
  `gaia memory get-relevant --sections=carry_forward,anchor,thread_open`
  (one call, all three sections) trims one bullet at a time in the
  fixed order `thread_open` → `anchor` → `carry_forward` when the
  combined render overflows the char cap. No live caller requests that
  three-section combination today; it is reachable only by an explicit
  manual invocation.
