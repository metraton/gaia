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
```

What each recording shows:

| Question | File | What 2.6.1 did |
|---|---|---|
| Can a plugin create a form? | run1, run2 | `ctx.session.form.create` returns the form at once (it does not wait for the answer) and the host emits `form.created`. |
| What happens to a form under `opencode run`? | run1 | The run client cancels it within 40 ms ("Cancelled a request for input this run cannot answer"); `form.cancelled` carries only `{id, sessionID}`. |
| Does a plugin form work in Desktop? | run2 | It renders, stays open after the model's turn ends, and a pick (`{pick: "alpha"}`), a typed text (`{text: "alpha"}`) and a person's cancel reach the plugin as `form.replied` / `form.cancelled`. A cancel does not say who cancelled; only its delay and the absence of `session.execution.interrupted` tell a person from the run client. |

## Conventions

- File names are `run<N>-<topic>.<ext>` in the order the probes ran.
- Recordings are copied unchanged, local paths and ids included. A test that needs a smaller shape builds it from a quoted line.
- Nothing secret is recorded: the probes never write `env` values or server passwords.

## See also

- [`../v2/`](../v2/) -- the 2.5.1 recordings and the probe these re-runs used.
- [`../../README.md`](../../README.md) -- the OpenCode test folder.
