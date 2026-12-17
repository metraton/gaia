# tests/opencode/fixtures/v2

Payloads recorded from a real OpenCode 2.5.1 host (2026-12-16), one file per probe run. They are the ground truth the V2 plugin and its tests are written against, in place of host events modelled on OpenCode 1.

- **Why a separate folder:** the drivers next door double an OpenCode 1 host; nothing here is doubled. Every line was written by a probe plugin loaded by the real binary, with a logged-in provider driving the model.
- **How to think about it:** a recording, not a fixture factory. A test reads a line and asserts the plugin handles that exact shape; it never edits the recording to make a case pass.
- **Who touches it:** a developer re-measuring after an OpenCode upgrade, by re-running the probe; tests only read.

## How it is wired in

Consumed: V2 tests load these files as host events. The recording breaks when an edit makes it stop matching what the host emits: hand-trimming a line, or keeping 2.5.1 files after the pinned OpenCode version moves. A new host version is a new recording, with the version in the file and in this README, not an edit to these.

How a `run*.jsonl` file was produced:

```
probe_plugin.ts copied to <ws>/.opencode/plugins/gaia-probe/index.ts
  -> opencode run --standalone --format json --auto "<probe prompt>"   (cwd <ws>, real provider login)
  -> the probe appends one JSON line per hook, wrapped execute and event to its log
  -> the log is copied here unchanged
```

Each line is `{t, kind, ...}`. `kind` names the source: `tool.execute.before|after`, `shell.create.before`, `wrap.execute|result|error` (the probe's `tool.transform` wrapper), `subagent.progress`, `session.prompt|context|idle.hook`, `event` (from `ctx.event.subscribe`), and the probe's own actions (`deny.*`, `birth.*`, `idle.synthetic`, `form.*.sent`). Shell `env` is recorded as a key count only.

## What's here

```
probe_plugin.ts                 the probe as it ran for run10 onward; run1-run9 ran the version in this file's first commit (its log path is the measuring machine's)
run1-shell.jsonl                two concurrent shell calls, env set in create.before, both deny routes
run2-subagent-objcreate.jsonl   negative control: a subagent context rebuilt with Object.create fails "Schema validation failed"
run3-subagent.jsonl             subagent dispatch: progress, background result, child session, idle hold
run4-birth-system.jsonl         superseded by run10: logs the context before the push and records no reply
run5-birth-variants.jsonl       session.synthetic in the prompt hook, kept on turn 2 (its system-part session is superseded by run10)
run6-form-reply.jsonl           question tool -> form.created -> form.reply -> form.replied
run7-form-cancel.jsonl          question tool -> form.created -> form.cancel -> form.cancelled
run8-plugins-key.json           the `plugins` config key with a bare package name and with a name@file: spec
run9-child-birth.jsonl          session.synthetic in a child session's prompt hook
run10-birth-system-once.jsonl   a system part pushed once: seen on turn 1, gone on turn 2 in the same mode, both replies recorded
```

What each recording shows:

| Question | File | What 2.5.1 did |
|---|---|---|
| Can `shell.create.before` be tied to its call? | run1 | It carries no session or call id. An `AsyncLocalStorage` entered in the wrapped `shell` execute is visible in `create.before` and names the right call under two concurrent calls; `env` set there reaches the command. |
| How does a subagent call bind its child? | run3 | `progress({sessionID: <child>, status: "running"})` fires before the result; the result metadata repeats it; `session.created` carries `parentID` and `agent`. The call returns at once and the parent later receives `<background-result kind="subagent" ...>`. |
| Does throwing deny a call? | run1 | Yes, in `execute.before` (no `execute.after` fires) and in the wrapped execute (`execute.after` fires with `status: "error"`). Neither command ran. |
| What do forms send? | run6, run7 | `form.created {form}` with `custom: true` even for fixed options; `form.replied {id, sessionID, answer}`; `form.cancelled {id, sessionID}`. |
| Does `experimental.idle` hold a child? | run3, run9 | A `session.synthetic` admitted from a child's idle hook runs another round; the parent only sees the result after it. |
| Where does birth context enter once? | run10, run5, run9 | A system part pushed on turn 1 only is answered (`OKAPI-77`) and absent from turn 2's system in the same mode (`NONE`): the host rebuilds it per request. `session.synthetic` from the prompt hook lands once, before the user message, and stays in the history. |
| Does `plugins` accept a package name? | run8 | A bare name is an npm registry spec (a 404 when unpublished; the workspace `node_modules` is not read). `name@file:/abs/dir` loads. |

## Conventions

- File names are `run<N>-<topic>.<ext>` in the order the probes ran; a re-measurement on another version goes in a sibling folder named after it.
- Recordings are copied unchanged. A test that needs a smaller shape builds it from a quoted line, not from an edited file.
- Nothing secret is recorded: the probe never writes `env` values, and a new probe must keep it that way.

## See also

- [`../v2-2.6.1/`](../v2-2.6.1/) -- the 2.6.1 re-measurement; the answers here stand for 2.6.1 where its re-run showed the same shapes.
- [`../../README.md`](../../README.md) -- the OpenCode 1 drivers these recordings are replacing.
- [`../../../../opencode/`](../../../../opencode/) -- the plugin source these shapes are for.
