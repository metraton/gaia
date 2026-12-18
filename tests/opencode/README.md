# tests/opencode

Tests for Gaia on OpenCode 2: the plugin entry `opencode/index.ts` under bun,
and `opencode/bridge.py` with the adapter it calls, driven in process. The
OpenCode host itself never runs in these suites; `index_entry.test.ts` stands
in a plugin context that records what the entry registers.

The OpenCode 1 plugin (`opencode/plugin.ts`) and its scenario drivers are gone.
What they covered -- the consent question, the tool gate, the dispatch
lifecycle, compaction -- comes back on OpenCode 2 hooks in plan 107 tasks 5 to
7, and `hooks/adapters/opencode_parity.py::PENDING_GAPS` lists each capability
with the task that closes it.

## What lives here

| File | Role |
|------|------|
| `index_entry.test.ts` | The OpenCode 2 entry against a stubbed bridge: the hooks and the compaction tool setup registers, the birth and lines sent as synthetic messages, compaction steering added to the summarizer's system parts, skill loads, a child session that never reaches the bridge, a failure reported on stderr. CI's bun job runs `bun test ./tests/opencode`. |
| `isolated_bridge.py` | Asserts the private workspace before running `bridge.py` in process. |
| `test_v2_session_context.py`, `test_v2_prompt_lines.py` | The main session on OpenCode 2 through the bridge: the birth once per session, once after a compaction and only the resume point on a new server; the V2 tool ids and input keys; AC-8's per-prompt lines, each news line once. |
| `test_*.py` | Bridge and adapter tests in process: start maintenance, compaction, the skills a specialist is born naming, the contract summary and events digest a dispatch carries, the SubagentStop close, the identity refusal audit. |
| `live/` | Opt-in smoke against a running OpenCode 1 `opencode serve`; stale, see below. |
| `fixtures/v2/` | Payloads recorded from a real OpenCode 2.5.1 host by a probe plugin, the shapes V2 tests are written against; see its README. |
| `fixtures/v2-2.6.1/` | The same probes re-run on OpenCode 2.6.1, the version Desktop runs, plus what 2.6.1 changed; see its README. |

## `live/` -- the smoke that needs a real host (stale)

`live/control_plane_smoke.ts` watched the `question.asked` / `question.replied`
/ `session.idle` lifecycle of an OpenCode 1 host while the removed plugin
presented consent. It is opt-in: without `OPENCODE_SMOKE_BASE_URL` it prints
`SKIP` and exits 0. `live/control_plane_smoke.test.ts` unit-tests only the
smoke's own helpers. Until a V2 smoke replaces it, the live consent check is
the `gaia-check` skill.
