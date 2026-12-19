# tests/opencode

Tests for Gaia on OpenCode 2: the plugin entry `opencode/index.ts` under bun,
and `opencode/bridge.py` with the adapter it calls, driven in process. The
OpenCode host itself never runs in these suites; `index_entry.test.ts` stands
in a plugin context that records what the entry registers.

The OpenCode 1 plugin (`opencode/plugin.ts`) and its scenario drivers are gone.
What they covered -- the consent question, the tool gate, the dispatch
lifecycle, compaction -- came back on OpenCode 2 hooks in plan 107 tasks 5, 6
and 7; `hooks/adapters/opencode_parity.py::PENDING_GAPS` is empty.

## What lives here

| File | Role |
|------|------|
| `index_entry.test.ts` | The OpenCode 2 entry against a stubbed bridge: the hooks and the compaction tool setup registers, the birth and lines sent as synthetic messages, a fork naming its source, compaction steering added to the summarizer's system parts, the wrapped subagent tool (attested, gated, sent as written, its child started from the call), a child's tool results recorded with their notes appended, a child's close repaired in the child or reported to its parent, a failure reported on stderr. CI's bun job runs `bun test ./tests/opencode`. |
| `isolated_bridge.py` | Asserts the private workspace before running `bridge.py` in process. |
| `test_v2_session_context.py`, `test_v2_prompt_lines.py` | The main session on OpenCode 2 through the bridge: the birth once per session, once after a compaction and only the resume point on a new server; a specialist compacted mid-turn told to keep its contract id; the V2 tool ids and input keys; AC-8's per-prompt lines, each news line once. |
| `test_v2_dispatch.py` | A subagent dispatch on OpenCode 2 through the bridge: gated and sent unchanged, the child born once with its kernel and bound to its session, the launch and `state=` lines, the repair prompt, a resume on a new contract, the ceiling notice and the recorded calls in the finalized contract, a fork's resume point. |
| `test_v2_consent_identity.py` | Consent and identity on OpenCode 2 through the bridge: a child's T3 shell refused before the signature, the signature form built from the real command, the grant spent once in the requesting child, another child or a second run refused, a host refusal leaving the grant unspent, the command never changed, a CLI write attributed to the child's turn, temporaries under `~/.gaia/tmp`. |
| `test_v2_gate_coverage.py` | Every tool id gated: an unnamed id refused, secret paths refused on read, glob and grep, OpenCode's own registration (`opencode.json`, `.opencode/plugins`) protected, the main session's T3 asking with `--caller main`. |
| `test_*.py` | Bridge and adapter tests in process: start maintenance, compaction, the skills a specialist is born naming, the contract summary a dispatch result carries, the SubagentStop close, the identity refusal audit. |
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
