# Host contract suite

These scenarios drive the real host binaries (Claude Code, OpenCode 2 and Codex) against a scripted model on loopback. Each scenario is written once from a Gaia guarantee and runs on every host the matrix lists.

Every scenario gets its own folder. The packed tarball is installed there with `gaia install --channel <host>`, and the host's home, config, Gaia data dir and temp dir all sit inside that folder. No real model, account or user config is ever reached.

## Run it

```
python -m tests.host_contract.pins fetch claude_code opencode codex   # once: pinned binaries into the cache
uv run pytest tests/host_contract -n 8 --host opencode -k C1         # one scenario on one host
uv run pytest tests/host_contract -m host_contract -n 8 --hc-results tests/host_contract/out/results.json
uv run python -m tests.host_contract.verdict tests/host_contract/out/results*.json
```

The third line runs every cell on every host and leg. The run's header prints the version each host's binary reports. The verdict line fails when a declared cell did not run, or ended other than declared: a `run` cell must pass, and a `pending` cell must end xfailed. `out/` is ignored by git.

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
| `verdict.py` | Judges a run's results files against the matrix. |
| `coverage.md` | One mark for every guarantee row of the OpenCode and Codex maps. |
| `fixtures/` | Helpers a scenario starts, such as the MCP server whose tool writes a canary file. |

CI runs one `host-contract` job per host: Claude Code, OpenCode and Codex on Ubuntu, plus Codex on Windows. Each job fetches the pinned binary with `pins.py` and runs this suite against the packed tarball. It then runs `verdict.py`, and the release-gate tests that need the same binary.

## Debugging a cell

`GAIA_HOST_CONTRACT_DUMP=<dir>` writes one JSON file per cell. It holds every request the mock received, with its full body, plus the store's `harness_events` and contract rows, the session registry, and the data files. Point the dump at a scratch folder; it is never committed.
