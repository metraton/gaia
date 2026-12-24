# tests/opencode/fixtures/v2-2.6.1

Payloads recorded from a real OpenCode 2.6.1 host (2026-12-17), the version OpenCode Desktop runs. This is the re-measurement of [`../v2/`](../v2/) (2.5.1) that its conventions call for: a new host version gets a sibling folder, and the 2.5.1 files stay as they were.

- **Why a separate folder:** a recording is tied to the host version that produced it. Tests that target 2.6.1 read these files; the 2.5.1 answers still stand where a 2.6.1 re-run showed the same shapes.
- **How to think about it:** a recording, not a fixture factory. A test reads a line and asserts the plugin handles that exact shape; it never edits the recording.
- **Who touches it:** a developer re-measuring after an OpenCode upgrade, by re-running a probe; tests only read.

## How it is wired in

Consumed: V2 tests load these files as host events. Each `run*.jsonl` was written by a probe plugin loaded by the real 2.6.1 binary with a logged-in provider, then copied here unchanged:

```
<probe>.ts copied to <ws>/.opencode/plugins/<dir>/index.ts
  -> a session on a 2.6.1 server for <ws>: OpenCode Desktop's sidecar, or opencode run --standalone
  -> the probe appends one JSON line per hook, wrapped execute and event to its log
  -> the log is copied here unchanged
```

Each line is `{t, kind, ...}`; `kind` names the source as in `../v2/README.md`. A probe's `setup` line records the host `version`, and the Desktop probes also record the server's `pid` and `argv`, which tie the recording to the server that loaded it.

## What's here

```
form_probe_plugin.ts            the form probe: three plugin-created forms in sequence (pick, text, cancel), each awaited up to 5 min
run1-form-headless-cancel.jsonl the form probe under opencode run --standalone: the run client cancels every form it cannot answer
run2-form-desktop.jsonl         the form probe in the server OpenCode Desktop 2.6.1 started (pid 204659, port 40773): forms answered and cancelled by a person
run3-shell.jsonl                re-run of ../v2 run1 (../v2/probe_plugin.ts, only its log path changed): two concurrent shell calls, env, both deny routes
run4-birth-system-once.jsonl    re-run of ../v2 run10: a system part pushed once, seen on turn 1, gone on turn 2
run5-birth-synth.jsonl          re-run of the session.synthetic session of ../v2 run5: lands once, kept on turn 2
probe_plugin.ts                 the 2.6.1 probe for run6-run9: subagent binding with depth, experimental.idle and experimental.step holds, the compaction hook, all session events
run6-depth2-idle.jsonl          root -> subagent -> subagent, a synthetic from each child's experimental.idle
run7-depth2-step.jsonl          the same tree, a message pushed from each child's first experimental.step
run8-depth2-join.jsonl          the same tree under OPENCODE_FLAGS=subagent_join, no hold
run9-compaction.jsonl           a manual compaction from ctx.session.compact, then a turn on the summary
mcp_probe_plugin.ts             the MCP probe tests/integration/test_mcp_host_payloads.py runs on the real binary: what a hook, the tool registry and the server list say about an MCP call (its answers are in tests/hooks/adapters/fixtures/mcp_host_payloads.json)
run10-plugins-key.json          which plugins entries load: workspace config in the server Desktop started (run dc00ce23, pid 269195, port 45025), workspace and global config in a stand-in serve
```

What each recording shows:

| Question | File | What 2.6.1 did |
|---|---|---|
| Can a plugin create a form? | run1, run2 | `ctx.session.form.create` returns the form at once (it does not wait for the answer) and the host emits `form.created`. |
| What happens to a form under `opencode run`? | run1 | The run client cancels it within 40 ms ("Cancelled a request for input this run cannot answer"); `form.cancelled` carries only `{id, sessionID}`. |
| Does a plugin form work in Desktop? | run2 | It renders, stays open after the model's turn ends, and a pick (`{pick: "alpha"}`), a typed text (`{text: "alpha"}`) and a person's cancel reach the plugin as `form.replied` / `form.cancelled`. A cancel does not say who cancelled; only its delay and the absence of `session.execution.interrupted` tell a person from the run client. |
| Do the 2.5.1 answers hold on 2.6.1? | run3, run4, run5 | Yes for these three: the re-runs show the same hook kinds and host payload keys as `../v2` run1, run10 and run5. `shell.create.before` carries `{command, cwd, timeout, shell, env}` and no call id; an `AsyncLocalStorage` entered in the wrapped `shell` execute names the right call under two concurrent calls; `env` set there reaches the command. Throwing in `execute.before` denies with no `execute.after`; throwing in the wrapped execute denies with `execute.after` status `error`. A system part pushed once is answered on turn 1 (`OKAPI-77`) and gone on turn 2 (`NONE`); a prompt-hook `session.synthetic` is answered on both turns (`ZEBRA-41`). |
| How does a subagent call bind its child at depth 2? | run6, run7, run8 | At every depth `progress({sessionID: <child>, status: "running"})` fires before the call returns, the result metadata repeats it, and `session.created` carries `parentID` and `agent`. `experimental.subagent_depth` defaults to 2, so root -> child -> grandchild is allowed. |
| When is the parent told? | run6, run8 | By default a child reports each time it goes idle: a child waiting on its own subagent sends the parent `<background-result ... state="running">` with "Background work still running", then a second result `state="completed"`. Under `subagent_join` the parent gets one `state="completed"` result after the whole subtree finished. |
| Does `experimental.idle` hold a child? | run6 | Yes, as on 2.5.1: a `session.synthetic` from a child's idle hook runs one more round before the parent is told, at depth 1 and 2. |
| Does `experimental.step` hold a child? | run7 | No. It fires before each step (`{sessionID, first, messages}`, `first: true` at the start of an execution), never after the last text. A message pushed there is published as `session.synthetic` and answered in that same execution. |
| What does a compaction emit? | run9 | `session.compaction.started {sessionID, reason, inputID}`, the `compaction` hook (`{sessionID, model, system, messages, options, agent, tools}`), `session.compaction.delta` events, `session.compaction.ended {sessionID, reason, model, credentialID, text, tokens, cost}`; the next turn's context starts from the summary. |
| Which `plugins` entries load? | run10 | In the server Desktop started (`desktop`): an absolute directory under `plugins` or the V1 key `plugin` in the workspace config, and `name@file:<dir>`. A bare package name goes to the npm registry (the workspace `node_modules` is not read), and a file path is rejected ("configured plugin path must be a directory"). The global config case is measured only on the stand-in serve (`stand_in`), where it loads; Desktop's server reads `~/.config/opencode` as its global config folder. |
| How does a plugin tell an MCP call? | `mcp_host_payloads.json` | `execute.before` carries no mark. `ctx.tool.list()` names the tool's `options.namespace`, which is the server's name from `ctx.mcp.list()` with every character outside `[A-Za-z0-9_-]` written as `_`; OpenCode's own tools carry a namespace too, but their `input` is a function and an MCP tool's is a JSON Schema object. |
| How does a permission name an MCP tool? | host-contract cell C12 | As the tool's id: `<server>_<tool>`, each part with every character outside `[A-Za-z0-9_-]` written as `_` (`odd srv-1.x_` and `get.me` give `odd_srv-1_x__get_me`; the raw spelling matches nothing). A rule for a server that is not configured logs nothing. An agent whose map says `"*": "deny"` ignores an allow in the global config or at the top level of `opencode.json`; an agent rule in `.opencode/opencode.json` is merged over `opencode.json` and applies. C12 pins the plain names; the rest was measured by hand on 2026-12-23. |
| What follows a refused MCP call? | `mcp_host_payloads.json` | A no at OpenCode's own `ask` prompt sends `execute.after` with `error.error._tag` `Permission.CorrectedError`. A `deny` rule withholds the tool: `execute.before` still fires and nothing follows. |
| Can `opencode run --server` drive a serve? | run10 | Yes, on the stand-in, with the server's password in `OPENCODE_PASSWORD`; the session runs in the CLI's cwd. Without it the run fails with "requires a password", on the stand-in and on Desktop's server (port 45025). |

## Conventions

- File names are `run<N>-<topic>.<ext>` in the order the probes ran.
- Recordings are copied unchanged, local paths and ids included. A test that needs a smaller shape builds it from a quoted line.
- Nothing secret is recorded: the probes never write `env` values or server passwords.

## See also

- [`../v2/`](../v2/) -- the 2.5.1 recordings and the probe these re-runs used.
- [`../../README.md`](../../README.md) -- the OpenCode test folder.
