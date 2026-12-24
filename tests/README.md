# Tests

The test suite is built as a three-layer pyramid, and understanding the pyramid matters before running anything. Each layer exercises a different part of Gaia — and each layer costs more to run than the one below it. Layer 1 is fast, deterministic pytest that runs on every commit. Layer 2 is LLM evaluation that takes minutes and burns tokens. Layer 3 is end-to-end with real Claude Code sessions, reserved for pre-release verification.

The default CI path runs Layer 1 only. It covers hooks, modules, routing, context contracts, and the security pipeline — everything that can be verified without calling an LLM. Layer 2 and Layer 3 are opt-in: you run them when you are validating agent behavior, not code behavior.

The practical rule: if you changed a hook module, a config file, or a utility function, Layer 1 is sufficient. If you changed an agent's scope, an agent's skills, or a prompt injection path, Layer 2 catches regressions that Layer 1 cannot see. Layer 3 exists for the final check before publishing — it confirms the packaged plugin works when installed from the registry.

## When it runs

The test suite activates through explicit invocation — either by a developer at the terminal or by the CI pipeline. It is not triggered by Claude Code events.

```
Developer runs: pytest tests/
        |
    Layer 1 runs by default (fast, deterministic, no LLM calls)
        |
Developer opts into higher layers:
        |
    pytest tests/layer2_llm_evaluation/ -m llm    <- LLM behavior checks
    pytest tests/layer3_e2e/ -m e2e               <- Full Claude Code session
```

```
CI pipeline triggered on push/PR
        |
Runs Layer 1 only (testpaths minus LAYER1_EXCLUDED in conftest.py)
        |
Nightly workflow runs NIGHTLY_ONLY (mutant kills, eval harness, slow integration)
        |
Pre-release pipeline additionally runs Layer 3 against published artifact
```

**When to run each layer:**

| Layer | When to run | Cost |
|-------|-------------|------|
| Layer 1 | Every commit, every PR | Seconds, no external calls |
| Layer 2 | Changed agent behavior, skills, or prompt injection | Minutes, LLM tokens |
| Layer 3 | Before publishing a release (beta or stable) | Minutes, full session spawn |

## What's here

```
tests/
├── conftest.py                      # Shared fixtures and markers
├── promptfoo.yaml                   # Promptfoo evaluation config (Layer 2)
├── test_*.py                        # Top-level cross-cutting suites (smoke hook pipeline,
│                                    #   state-machine permissions, verifier registry/e2e,
│                                    #   store writer invariants, …) and test_layer1_admission.py,
│                                    #   the check that refuses a new layer-1 test pinning prose
├── hooks/                           # Layer 1: hook and security module tests
│   └── modules/
│       ├── security/                # mutative_verbs, blocked_commands, tiers
│       ├── tools/                   # bash_validator, shell_parser, task_validator
│       ├── core/                    # paths, state
│       └── context/                 # context_writer
├── approvals/                       # Layer 1: approval core, request phrases, grant activation and retry
├── context/                         # Layer 1: dispatch kernel rendering (workflow, environment line, user rows)
├── memory/                          # Layer 1: memory kinds and owners, tool rows, birth rendering
├── store/                           # Layer 1: store writer and reader (project keys, links, relocation)
├── opencode/                        # OpenCode adapter: TypeScript plugin drivers and tests; live/ needs a running host
├── unit/                            # Layer 1: focused unit tests (context_provider, helpers, …)
├── contract/                        # Layer 1: agent_contract_handoff validation + finalize/store tests
├── integration/                     # Layer 1: context enrichment and subagent lifecycle
├── orchestrator/                    # Layer 1: orchestrator behavior (sealed-payload relay, …)
├── project/                         # Layer 1: project-context / workspace identity tests
├── paths/                           # Layer 1: path resolution and layout tests
├── retention/                       # Layer 1: scratch/tmp/cache + worktree/branch retention rules
├── snapshots/                       # Layer 1: scanner output snapshot tests
├── skills/                          # Layer 1: the read-map verbs a skill names are real CLI verbs
├── docs/                            # Layer 1: the texts that state the migration rule carry it word for word, and install commands pin a version
├── evals/                           # grader / trace tests of the eval harness (some nightly)
├── layer1_prompt_regression/        # Layer 1: routing-table regression
├── layer2_llm_evaluation/           # Layer 2: LLM behavior evaluation (manual, uses LLM tokens)
├── layer3_e2e/                      # Layer 3: end-to-end with real Claude Code session (pre-release)
├── ci/                              # CI-only smoke (e.g. windows_smoke.py)
├── performance/                     # Performance benchmarks
├── host_contract/                   # Real Claude Code, OpenCode and Codex binaries against a loopback
│                                    #   mock model; run by name (-m host_contract), CI job host-contract
├── replay/                          # Validator replay: old vs working-tree Bash validator held to
│                                    #   tools/validator_replay/caps.json; skipped unless -m replay
├── system/                          # Layer 1: agent definitions and fixture-precondition audit
├── tools/                           # Layer 1: context_provider, episodic tests +
│                                    #   route_agent_id_constants.py (codemod, not collected)
├── cli/                             # CLI subcommand tests
├── e2e/                             # E2E installation and lifecycle tests
└── fixtures/                        # JSON fixtures (project-context AWS/GCP/full) +
                                     #   agent_ids.py (minted conforming agent_id handles) +
                                     #   comment_repo.py (throwaway git repos with a known comment count;
                                     #   used by test_comment_lint.py and hooks/modules/security/test_comment_push_gate.py)
```

## Conventions

### OpenCode transport delivery boundary

The OpenCode adapter's real-plugin drivers, stubbed-host boundary, and opt-in
real-host limitation are documented in [`opencode/README.md`](./opencode/README.md).
The Python suite does not start a real OpenCode host; `tests/opencode/live/`
requires an already running `opencode serve` and explicit environment variables.

[Early-child and resume coverage](integration/test_opencode_early_child_attestation.py)
keeps three successful calls, one dispatch handle (the child session) across resumes, authentic identity, stale-binding
denial, and exact new-row binding unconditional. Its unmarked fixture runs before the
narrow compaction regression: only `EmptyCompactionContext` for an exactly empty list
is expected to fail, with `strict=True`. Setup errors and nonempty incorrect context
remain failures; restored current-contract context is an unexpected pass requiring graduation.

The deferred debt is `feedback_opencode_compaction_contexto_ambiguo_tras_resume`.
A one-off comparison against baseline `c407aadd643051d320a3fc90ffbcbe3fdf75cb5a`
(a commit that exists on no remote) observed empty compaction context in both
plugins; the test now runs
only the current plugin. Transport delivery does not claim that context recovery
is healthy. Deferring this specific debt does not waive transport or grant failures.

**Running the pyramid:**

```bash
# Layer 1 — default, the same selection npm test and CI run: testpaths in
# pyproject.toml (tests/ and tools/scan/tests/) minus LAYER1_EXCLUDED in conftest.py
python3 -m pytest

# Layer 1 as CI runs it: one of four pytest-split shards, partitioned by the
# committed .test_durations (requires pytest-split from the [dev] extra)
python3 -m pytest --splits 4 --group 1 --splitting-algorithm least_duration

# Layer 1 by category
python3 -m pytest tests/system/ -v
python3 -m pytest tests/hooks/ -v
python3 -m pytest tests/tools/ -v

# Layer 2 — LLM evaluation (opt-in)
python3 -m pytest tests/layer2_llm_evaluation/ -v -m llm

# Layer 3 — end-to-end (pre-release)
python3 -m pytest tests/layer3_e2e/ -v -m e2e

# Validator replay (opt-in, before landing a validator change; see tools/validator_replay/README.md)
python3 -m pytest tests/replay/test_validator_replay_diff.py -m replay

# Coverage report (Layer 1)
python3 -m pytest tests/ --cov=hooks --cov=tools --cov-report=term
```

**Markers:** Layer 2 tests use `@pytest.mark.llm`, Layer 3 tests use `@pytest.mark.e2e`. The default pytest run ignores both — you must opt in with `-m` or by pointing pytest directly at the layer directory. The validator replay uses `@pytest.mark.replay`, registered in `tests/replay/conftest.py`; the default run collects it and skips it, because it reads the real store's history and runs for minutes, so it runs only with `-m replay`.

**Durations:** `.test_durations` at the repo root is what CI partitions the shards by; a test missing from it counts as the average, so a stale file unbalances the shards without dropping a test. Every CI run publishes a fresh merged copy as the `test-durations` artifact: refresh the committed file with `gh run download <run-id> --repo metraton/gaia --name test-durations --dir .`.

**Fixtures:** Shared fixtures live in `conftest.py`. JSON test data (project-context variants) lives in `fixtures/`. Any test that needs a valid `agent_id` must mint it with `valid_agent_id()` from [`fixtures/agent_ids.py`](./fixtures/agent_ids.py) instead of hand-writing a literal — the helper reads `AGENT_ID_MIN_HEX` from the validator, so handles keep conforming when the floor is raised. Tests that assert REJECTION of a malformed handle keep their invalid literal inline: there, the bad value is the subject of the assertion.

**Codemods:** [`tools/route_agent_id_constants.py`](./tools/route_agent_id_constants.py) is a rewriter, not a test — pytest does not collect it (the name does not match `test_*.py`). It rewrites a module-level `AGENT_ID = "a1234abcd"` constant into `valid_agent_id("a1234abcd")` and reports every short handle it left alone, so a raised floor can be applied across the suite without the residual being guessed. It lives here rather than in `scripts/` because its blast radius is the test tree only, mirroring `ci/windows_smoke.py` as a non-collected helper that lives beside what it operates on.

**New tests:** Place in the directory matching the component under test (`hooks/modules/security/`, `tools/`, `cli/`, etc.). A layer-1 test protects a behavior a user or a release would feel and says which in its docstring; `test_layer1_admission.py` refuses one that does not, and the rule is written in `skills/gaia-patterns/reference.md`. If the test calls an LLM, it belongs in `layer2_llm_evaluation/`. If it spawns a Claude Code session, it belongs in `layer3_e2e/`.

**Dependencies:**

```bash
pip install pytest pytest-cov
```

## See also

- [`hooks/README.md`](../hooks/README.md) — code under test in Layer 1
- [`agents/README.md`](../agents/README.md) — behavior under test in Layer 2
- [`bin/cli/doctor.py`](../bin/cli/doctor.py) — `gaia doctor` health check, invoked during Layer 3
- [`conftest.py`](./conftest.py) — shared pytest fixtures and markers
- [`opencode/README.md`](./opencode/README.md) — adapter drivers and real-host smoke limitation
