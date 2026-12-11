# Dispatch -- Reference

The commands, sequences and numbers behind `SKILL.md`, keyed by principle. The
principles say why; this file says how it is spelled today.

## Goal tokens (principle 1)

A hook extracts six literal tokens from the dispatch prompt --
`project=`, `task_id=`, `plan_id=`, `parent_handoff_id=`, `ceiling=` and
`host_native=`
(`hooks/modules/agents/dispatch_binding.py::extract_dispatch_binding`); prose
around them is not parsed.

| Token | Effect |
|---|---|
| `project=<name>` | The born row's `dispatch_project`. It is what renders `project:` and the project's declared `workflow:` line in `# Your Contract`. Required on every dispatch to a seeded agent, as a name or as `project=none`: a goal with neither, or with a name the store does not hold, is refused before the row is born (`hooks/adapters/tool_policy.py::ToolPolicy._dispatch_refusal`), and the denial lists the known names. A store that holds no project judges no name. The cwd decides only where no token is asked: a host-native agent and an OpenCode `task_id` resume. |
| `host_native=message` \| `host_native=m365` | Declares why a dispatch goes to `general-purpose`, `Explore` or `Plan`; without one of the two the dispatch is refused and the denial names the seeded route (`hooks/modules/agents/dispatch_binding.py::host_native_refusal`). `message`: the returned message is the whole deliverable. `m365`: a Microsoft 365 connector read, kept until `gaia-operator`'s route to the connector is proven live. `claude-code-guide` is not asked. |
| `task_id=<tasks.id>` | Binds the turn to a plan task: its gates render as `acceptance:` and the turn cannot self-`COMPLETE`. The id is `tasks.id`, not the plan position; `gaia task show <brief> <order>` prints both. |
| `plan_id=<N>` | Stamps the born row's `plan_id`. Like `task_id=` and `parent_handoff_id=`, it marks the dispatch as task execution rather than a free investigation or memory turn; it does not bind a task's gates, which `task_id=` alone does. |
| `parent_handoff_id=<N>` | Required on a verifier dispatch: `N` is the producer's contract row id. A dispatch without it runs with no binding to what it verifies. |
| `ceiling=<N>` | The turn's tool-call ceiling, optional. Once, on the call that reaches 80% of the ceiling, a hook tells the turn to write its evidence and close, partially if needed (`hooks/modules/agents/call_ceiling.py::effective_ceiling`). Without the token the ceiling is the `maxTurns` the dispatched agent declares in its own `agents/<name>.md`: 200 gives the notice at call 160, 120 at call 96; an agent that declares none gets no notice without the token. Either way the kernel renders the same line, `ceiling: N tool calls (close notice at call M)`. The hook counts tool calls where the host applies `maxTurns` as turns -- not the same unit. Counted on Claude Code: a call counts when `record_call` records it, which happens only for a verdict the policy lets run; that call lives in `hooks/adapters/claude_code.py::_with_ceiling_notice`. Which tools reach it is read from `_POLICY_TOOLS`, `adapt_pre_tool_use` and `hooks/hooks.json`, never from this row. On OpenCode every tool that ran. Not a binding coordinate. |

## Acceptance forms (principle 2)

| Gate type | How the goal words it | Who settles it |
|---|---|---|
| `command` / `code` | "Run `<command>` directly; it passes when it exits `<n>` with `<output>`." One atomic command, no pipe, no `&&`, no `$?`, no redirect. | The specialist loops on it; `verification-oracle` re-runs it. |
| `semantic` / `self_review` | A numbered rubric: what a reader opens and what each item must show. | `gaia-verifier` with `verification-rubric`; never the producer. |

A command gate whose pass condition is "no matches" is proven red before the
change: run it on the untouched tree and record the failing output as refuting
evidence, `gaia evidence add --brief <b> --ac <AC> --type command_output --gate
<gate_id> --negative --text '<output>'`. Green after, red before, same command.

## Worktree lifecycle (principle 6)

The specialist runs both verbs itself, inside its turn.

- Create: `gaia worktree create --repo <abs repo> --project <name>
  --contract-id <contract_id> --agent-id <agent_id> --branch <name> --base
  <commit-ish>`. `--contract-id` and `--agent-id` are required, which is why
  only the born turn can run it. Without `--base` the branch starts from the
  remote's default branch, fetched first; for work that accumulates on a
  feature branch, fetch that branch and pass `--base origin/<branch>`.
- Location: `<workspace>/.project-worktrees/<project>/<id>`, the workspace
  being the declared workspace (`gaia workspace declare <name> <path>`) that
  holds the project. A repository inside no declared workspace, or not yet
  indexed by `gaia scan --workspace <name>`, is refused, never guessed.
- Who: only a turn that writes. A turn that only reads stays on the live tree,
  since a worktree checks out one branch and cannot see work still uncommitted
  in the main tree. Two writers sharing one tree share one index: a mid-turn
  checkout once landed one session's commit on the other's branch, and a
  `git stash push` ran in a tree several agents shared.
- Release: `gaia worktree release <path> [--keep-branch <accumulating>]`. A
  tree with nothing only it holds is unlocked and removed, and its branch is
  deleted when every commit on it is reachable from another ref or has an
  identical change (verbatim patch-id) in one, which is how a cherry-pick
  integration counts. A branch checked out anywhere, the remote's default
  branch and each `--keep-branch` survive. A tree with uncommitted work or a
  commit found nowhere else has its diff deposited as evidence (`--brief --ac
  --workspace`, or `--contract-id` for a turn with no brief) and stays in
  place, branch included. The SessionStart sweep and `gaia cleanup` recycle
  worktrees but never delete a branch.
- Inspect: `gaia worktree list --repo <path>`, `gaia worktree show <path>`.

The orchestrator's frontmatter withholds `EnterWorktree` and `ExitWorktree`.

## The integration sequence (principle 3)

One ordered set per integrating turn, run from the turn's worktree:

1. `git -C <wt> fetch origin <branch>`
2. `git -C <wt> rebase origin/<branch>`
3. every command gate of the task, re-run on the rebased tree
4. the tests that guard the touched area
5. `git -C <wt> push origin HEAD:<branch>` -- never `--force`

Moments of cleanup: integrating a task is followed by its turn's `gaia worktree
release`, which deletes the task branch. After the user merges the PR, fetch the
default branch and run the post-merge pass, which removes every local branch
whose content the fetched default branch or another ref already holds:
`gaia worktree prune-branches --repo <path>`, which fetches first, takes
`--keep-branch` (repeatable, for the accumulating branch) and lists what would
go under `--dry-run`. It is a specialist's verb, outside the orchestrator's lane,
and it never touches a branch carrying commits found nowhere else; that stays a
forced `git branch -D`, which takes a signature. A session started at a
workspace root shows the leftover counts of every repo of the declared workspace
and deletes none of them.

Only the push leaves the machine, so it is the step that takes the user's
signature, named by branch (`subagent-request-approval`). A rejected push means
a sibling landed first: fetch, rebase and re-run 3 and 4, then ask for a new
push. A failed step freezes the rest of an approved set (`execution`).

## Waves (principle 4)

- Cap: the project's rule. The current plan's rule is at most two writing
  turns in flight at once.
- Composition: list the files each ready task touches; tasks that share a file
  go in one turn or in consecutive waves.
- Order: the change others build on integrates first; otherwise the smaller
  one, so the larger rebases over less.

## Verification binding (principle 5)

- A plan-bound producer closes `NEEDS_VERIFICATION`; both seams refuse its
  self-`COMPLETE` (`hooks/adapters/subagent_stop_core.py::_blind_verification_required`,
  `bin/cli/contract.py::cmd_finalize`).
- A failing verdict carries its cause -- `product`, `environment`,
  `broken_test` or `requirement_changed` (`agents/gaia-verifier.md`) -- and the
  orchestrator routes by it.
- CI: a push or PR turn waits on CI inside its own turn, with the forge's own
  tool (for GitHub, `pr checks <n> --watch`), and returns the final check table
  verbatim in `verbatim_outputs`, the commit SHA it covers, and the time it was
  observed. One dispatch covers push and green; the orchestrator never queries
  the forge itself. The task is done when that table is green for the PR head
  (`agent-response`). Measured: task 725 closed green while the PR's CI was red.
- Any other external state -- a deploy, a reconcile, a pipeline run -- follows
  the same rule: the owning specialist observes it in its turn and brings the
  literal output with what it covers and when it was seen.

## Sizing and steering (principles 7 and 8)

- The ceiling is a number of tool calls written in the goal when the
  orchestrator bounds the turn, beside explicit permission to close partially;
  a goal without one gets the notice at 80% of the `maxTurns` the agent
  declares, and no notice for an agent that declares none. For reference,
  a nine-file identity-and-skills change with one integration was dispatched
  with a ceiling of about 110.
- Model: chosen per turn through the Agent tool's model override, favoring
  speed and just enough; a resume keeps the model the turn was born with.

  | Band | Turns |
  |---|---|
  | Light | Read-only checks, polling, verifications |
  | Middle | Routine edits, PR mechanics |
  | Default (no override) | Design, root cause, anything security-sensitive |
- Split: when a turn was cut near its close, the next dispatch implements and
  commits, and a separate one integrates.
- Steering: `SendMessage` is queued for the turn's next tool round; a resume
  names the contract row the turn owns; a fresh dispatch starts from zero.
