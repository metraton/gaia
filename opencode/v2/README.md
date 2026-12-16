# OpenCode 2 preview

Tested on Windows with @opencode/cli-windows-x64 2.0.32 and Bun 1.4.5.
Use the Gaia build from this branch in a clean workspace. Put a direct Python 3
interpreter on PATH. Launchers that change the parent PID cannot carry the
host's attestation across calls.

```powershell
$env:GAIA_OPENCODE_MAJOR = "2"
gaia install --channel opencode
Remove-Item Env:GAIA_OPENCODE_MAJOR
```

The installer writes the v2 directory into the existing opencode.json plugin
list. OpenCode 2.0.32 migrates this configuration when reading it. It also
translates the agent permissions. Fresh installs default to v1. Reinstall
with the variable set to 1 to return to the file entry point. Use a separate
workspace for native v2-only configuration.

## Verification on 2026-12-16

- Ran the real Windows CLI with an isolated home, a packaged copy of Gaia,
  the Python policy bridge, and a scripted OpenAI-compatible model on loopback.
  No external model or interactive user was involved.
- Confirmed plugin liveness, session context, verified orchestrator identity,
  read of sample.txt and the matching before/after events. The model received
  the file text. Gaia rejected a shell redirect and no target file appeared.
- A missing project token blocked delegation. With project=gaia, the developer
  session received a separate attestation and returned its reply to the parent.
- The CLI cancelled an ordinary question in noninteractive mode. The observed
  form had custom text enabled even with custom set to false. This adapter
  rejects signature requests before presenting them. It cannot grant consent.
- The CLI printed the final answer but did not reliably exit on Windows.
  The harness timed out after output, including runs without the Gaia adapter.
  Interactive approvals, a live provider, successful shell execution, automatic
  idle compaction and background task completion remain unverified. The v1
  gaia_compact_when_idle tool is not registered by this preview.
- bun test ./tests/opencode passed 65 tests. The new adapter tests cover
  context, compaction, cleanup, identity checks, denial and concurrent shells.
- Python selection below gave 154 passes, 46 failures and 38 errors. The same
  selection without the two new tests on f1153afe gave 152 passes, 46 failures
  and 38 errors. Failing test cases matched after normalizing checkout paths.
  These include Windows symlink privileges, path expectations and bridge errors.

```sh
python -m pytest -o addopts= -q tests/cli/test_opencode_v2.py tests/cli/test_opencode_install.py tests/cli/test_doctor_install_state.py tests/hooks/adapters -k "opencode or install_state"
```
