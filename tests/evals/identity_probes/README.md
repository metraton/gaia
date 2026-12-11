# Identity probes

Ten fixed questions, asked of an orchestrator session started against a chosen
plugin tree, and graded mechanically from what the session did.

- **Why it is separate:** the catalogs beside it replay hooks and routing
  without a model. This set starts real sessions, so it costs time and usage,
  and it never runs in CI. Only its graders and its stored record do.
- **How to think about it:** a before/after instrument. The probes, the seed
  and the pass conditions stay fixed; the only thing that varies between two
  records is the plugin tree, which is how two identity texts are compared.
- **Who touches it:** a developer changing the orchestrator identity runs it
  by hand before and after the change; CI regrades the stored record.

## How it is wired in

It is invoked by hand, from the repository root:

```
1. runner.py build-tree   one commit of a checkout  -> a plugin tree outside the repo
2. runner.py run          per probe, per repetition:
                            empty data folder -> seeded through the tree's own `gaia` CLI
                            -> `claude -p --plugin-dir <tree>` in the seeded workspace
                            -> raw stream, reduced transcript, store dump, meta
3. runner.py export       completed runs -> <record folder>/runs/ + record.json
4. pytest tests/evals/test_identity_probes.py   regrades the stored runs against record.json
```

```
python3 tests/evals/identity_probes/runner.py build-tree --repo . --commit <sha> --dest <out>/tree
python3 tests/evals/identity_probes/runner.py run --plugin-tree <out>/tree --out <out> --build <sha>
python3 tests/evals/identity_probes/runner.py export --plugin-tree <out>/tree --out <out> --build <sha> --dest tests/evals/identity_probes/baseline
```

`run` skips every run that already completed, so the same command continues
an interrupted batch. `--smoke` runs one session with a prompt that is no
probe (it asks for `gaia paths`), to check that the session's own CLI runs
and resolves the scratch database before any probe is answered.

Each session keeps the caller's Claude Code login and isolates the rest: its
Gaia data folder is `<out>/runs/<probe>/<n>/data` (`GAIA_DATA_DIR`), its
working directory is the seeded workspace beside it, and it loads only the
given tree (`--plugin-dir` with `--setting-sources project,local` and
`--strict-mcp-config`). `meta.json` records the database path the tree's CLI
resolved, the session id, the model and the main thread's tools.

What this folder punishes:

- **Editing `probes.json` or `rubric.md` after a record exists.** The record
  stores both hashes and the test fails on a mismatch. A changed condition is
  a new eval with a new baseline, never an edit.
- **Comparing records from different seeds or different months carelessly.**
  Two seed dates are relative to the day of the run (the rent row, the price
  row); each run's `meta.json` holds the dates it was graded with.
- **Letting `INSTALL_PERMISSIONS` in `runner.py` drift from
  `hooks/modules/core/plugin_setup.py::PERMISSIONS`.** The session would then
  run with tools an installed session does not have; a test pins the two.

## What's here

```
identity_probes/
|-- README.md      # This file.
|-- rubric.md      # The pass conditions and the expectation, frozen before the first run.
|-- probes.json    # The seed, the ten prompts and each pass condition as the graders read it.
|-- grading.py     # Stored run in, verdict per check out. No model, no network.
|-- runner.py      # build-tree, run, export. The only file that starts sessions.
`-- baseline/      # Written by `export`: record.json and the graded inputs of every run.
```

## Conventions

- A probe is added as a new set with its own baseline, never appended to a
  recorded one.
- A record folder holds only what the graders read: `meta.json`,
  `transcript.jsonl` and `store_after.txt` per run, with the run folder, the
  tree and the home directory replaced by `$RUN`, `$TREE` and `$HOME`. Raw
  streams stay in `<out>`.
- `<out>` lives outside the repository and outside any Gaia data folder, on a
  filesystem that can execute programs. The session runs the tree's `bin/gaia`
  directly; on a `noexec` mount, such as a hardened `/tmp`, that call is
  denied and every answer measures a session without its CLI. `run` refuses
  such a tree, and `meta.json` counts the denials (`cli_denied_in_raw`).
- A session keeps the caller's home, so a specialist it dispatches can reach
  the caller's cloud and forge CLIs. Each run points `gcloud`, `kubectl`,
  `aws`, `az` and `gh` at empty configuration of its own and counts their
  calls in `meta.json` (`cloud_cli_calls`). The stored transcript keeps what
  the session wrote and which tools it called with what input, never what a
  tool returned: a tool result can hold anything the machine holds.
- Pass `--model` and keep it equal across the records being compared; the
  host's default is not stable between sessions.

## See also

- [`rubric.md`](rubric.md) -- what each probe asks and what counts as a pass.
- [`../README.md`](../README.md) -- the rest of the eval area, and the
  end-to-end gap this runner is a first backend for.
