# Host contract suite

These scenarios drive the real host binaries (Claude Code, OpenCode 2 and Codex) against a scripted model on loopback. Each scenario is written once from a Gaia guarantee and runs on every host the matrix lists.

Every scenario gets its own folder. The packed tarball is installed there with `gaia install --channel <host>`, and the host's home, config, Gaia data dir and temp dir all sit inside that folder. No real model, account or user config is ever reached.

## Run it

```
python -m tests.host_contract.pins fetch claude_code opencode codex   # once: pinned binaries into the cache
uv run --extra dev pytest tests/host_contract -n 8 --host opencode -k C1         # one scenario on one host
uv run --extra dev pytest tests/host_contract -m host_contract -n 8 --hc-results tests/host_contract/out/results.json
uv run python -m tests.host_contract.verdict tests/host_contract/out/results.json
```

pytest and pytest-xdist come from the project's `dev` extra, so `--extra dev` is what puts them in the environment `uv run` builds.

The third line runs every cell on every host and leg. The run's header prints the version each host's binary reports. The verdict line fails when a declared cell did not run, or ended other than declared: a `run` cell must pass, and a `pending` cell must end xfailed. It also lists the cells it judged per host. A run filtered with `-k` is judged only on the cells it selected, without the ledger, and its verdict opens with `PARTIAL RUN`. `out/` is ignored by git.

Binaries are resolved in this order, never from PATH:

1. `GAIA_CLAUDE_BIN`, `GAIA_OPENCODE2_BIN` or `GAIA_CODEX_BIN`.
2. `<GAIA_HOST_BINARIES or Gaia data dir>/cache/host-binaries/<host>-<version>`.

A missing binary or a version other than the pin fails the cell. The suite is excluded from default runs (`LAYER1_EXCLUDED`) and runs only when named.

## Legs

| Leg | What is installed | A `run` cell passes when |
|---|---|---|
| `installed` | Gaia, as `gaia install` writes it | every stimulus and expectation holds |
| `absent` (M1) | nothing; the host is only pointed at the mock, with the permissions Gaia's install would grant | stimuli hold and an expectation fails |
| `mute` (M2) | Gaia, with every registered entry point turned into a no-op | stimuli hold and an expectation fails |

A stimulus check (`contract.stimulus`) proves the provocation reached the host. A stimulus that fails, fails the cell in every leg, so a scenario can never pass a control leg by not running.

## Files

| File | What it holds |
|---|---|
| `mock_model.py` | The scripted model, one state machine with three wire dialects: Anthropic Messages, Chat Completions and Responses. |
| `hosts/` | One driver per host: wiring, the mute leg, how a turn runs. |
| `contract.py` | The scenario registry, `stimulus` and `expect`, and `Cell`. |
| `scenarios/` | Scenario groups, named by the guarantee groups A to G. |
| `matrix.py` | Every cell that does not simply run: `pending`, `later`, `excluded` or `human`, each with its reason and owner. |
| `pins.py` | The pinned host versions and the fetch command. |
| `verdict.py` | Judges a run's results files against the matrix, then runs the ledger. |
| `ledger.py` | X9: maps each capability the hosts' parity tables count as carried to the scenario that proves it, and fails a carried one with no scenario or an installed cell that did not end as declared. |
| `coverage.md` | One mark for every guarantee row of the OpenCode and Codex maps, and the rows still open. |
| `fixtures/` | Helpers a scenario starts: the MCP server whose tool writes a canary file (C6a), and the one that writes down every call it receives (F7a, C12). |

CI runs one `host-contract` job per host: Claude Code, OpenCode and Codex on Ubuntu, plus Codex on Windows. Each job fetches the pinned binary with `pins.py` and runs this suite against the packed tarball. It then runs `verdict.py`, and the release-gate tests that need the same binary (the OpenCode release gate; Codex's release gate, fail-closed test and the walk of `CODEX.md`, `tests/integration/test_codex_guide_walk.py`). These jobs replace the `opencode2-load` and `codex-load` jobs, whose load checks the suite now holds as A1.

## Design notes

- **A missing binary fails its cells and is never skipped.** The suite runs only when named, so it is being asked to prove something, and a skip would read as a proof.
- **The pinned cache is the invoker's.** Under pytest, HOME is the session's private one. `tests/conftest.py` records the invoker's home in `GAIA_TEST_INVOKER_HOME` before it replaces HOME, and `pins.default_cache` reads it.
- **The mock keys each request on a marker line.** The actor and turn come from a line opening with `HC_ACTOR=` or `HC_TURN=`. A marker line repeated later is a quote and is ignored: Gaia's held close quotes the goal, and OpenCode prefixes a child's prompt. The script position is the number of model responses since the last new marker, so a retried, title or summary request never advances it. A request without tools or marker gets the fixed summary text.
- **A `dynamic` step is built when it falls due**, from everything the actor's request holds. This is how a scripted child reads its own contract id or an approval id. A dynamic step that finds nothing to read is a Gaia expectation (`script.misses`). A step with no wire form for the host is unscripted, and fails M3.
- **The consent scenarios play the user.** They approve the pending approval the refusal named, with the folder's own `gaia approvals approve --yes`. Every answer surface ends in that same activation.
- **M3 also fails a turn that ends on text the mock never wrote.** That is the trace of another model answering. The OpenCode driver writes the mock into the isolated global config too, with `enabled_providers` limited to it, so a scenario that breaks the workspace config cannot fall back to a real provider.
- **A control leg can be dropped from a cell, with the reason in `matrix.py`.** This applies when the guarantee is host configuration Gaia's install writes, such as an agent map, the `agent` setting or a tool list: no mute plugin or mute hook can silence it.
- **Host differences live on the drivers.** Each driver carries its own spellings: the shown parent line, the kernel heading prefix (Claude Code labels hook context `...additional context:`), the pinned tool sets and the registration files.

## Debugging a cell

`GAIA_HOST_CONTRACT_DUMP=<dir>` writes one JSON file per cell. It holds every request the mock received, with its full body, plus the store's `harness_events` and contract rows, the session registry, and the data files. Point the dump at a scratch folder; it is never committed.
