# Skills

Skills are the procedural knowledge layer of Gaia. Where agents carry identity — their scope, their tone, their domain — skills carry process: how to classify a command, how to format a response contract, how to approach an investigation. An agent without skills knows who it is but not how to operate. Skills bridge that gap by injecting step-by-step protocols that the agent follows during its session.

Each skill lives in its own directory under `skills/<name>/` and contains at minimum a `SKILL.md` file. That file is what gets injected. Supporting material (`reference.md`, `examples.md`) lives in the same directory but is read on-demand — the agent pulls it from disk when needed rather than receiving it at startup. This keeps startup context lean while making full documentation accessible.

Skills are not shared via inheritance or imports — they are text loaded into the agent's context window. Structure and line budgets belong to [skill-creation](skill-creation/SKILL.md); on-demand techniques keep their primary method and output contract together, with secondary mechanics in supporting files.

The assignment matrix below separates declared skills from explicit invocation. Availability is not application: the coding workflows invoke [code-standards](code-standards/SKILL.md) before generation and at done; [code-review](code-review/SKILL.md) is the separate technique for an explicitly requested review, not an automatic extra pass on every change.

## When it activates

Skills reach an agent through two distinct routes, and understanding both matters when troubleshooting why a skill is or is not present in a session.

**Route 1 — Preload from frontmatter (dispatched subagents only):**

```
1. The agent's .md declares `skills: [agent-protocol, security-tiers]`
     -> the HOST (Claude Code) reads that frontmatter when it dispatches the subagent
2. The host preloads each SKILL.md into the subagent's context
     -> the agent holds the process before its first tool call
3. At SubagentStop, hooks/adapters/subagent_stop_core.py::run_subagent_stop calls
   verify_skill_injection with the frontmatter list
     -> the transcript is searched for that skill's SKILL_FINGERPRINTS, and a
        declared skill that never appeared is reported as an advisory anomaly
```

No Gaia hook reads frontmatter to inject a skill, and none opens a `SKILL.md` at
all. `pre_tool_use.py` validates the dispatch and births the contract row; step 3
only verifies, after the fact, that what should have been preloaded actually
turned up. So a skill that fails to load produces an anomaly, never a repair.

The primary agent has no equivalent: `gaia-orchestrator.md` carries no `skills:`
field, because on the main thread the host inherits only system prompt, tool
restrictions, and model.

**Route 2 — On-demand via Skill tool:**

```
1. The agent hits a situation needing a workflow skill (approval, execution, git-conventions)
     -> it calls Skill("subagent-request-approval")
2. Claude Code reads skills/subagent-request-approval/SKILL.md from disk
     -> the content enters the agent's active context window
3. The agent follows the newly loaded protocol
```

The load itself is host-side: PreToolUse in `hooks/hooks.json` does not
match `Skill`, so nothing gates the call. Its PostToolUse `Skill` matcher
only records it afterwards, as a `skill.loaded` event
(`hooks/modules/events/capability_usage.py::SKILL_LOADED`), and a
main-session `Skill('memory')` also as `memory.skill_loaded`, which the
orchestrator's memory-write guard reads
(`hooks/modules/security/memory_skill_guard.py::SKILL_LOADED_EVENT`).

Orchestrator-level skills (`agent-response`, `orchestrator-present-approval`) are always Route 2 — they are never in a frontmatter list, only loaded when the orchestrator needs to interpret a specific situation. Approval presentation is the same in both hosts: the orchestrator passes `gaia approvals question` output to its question tool, and an approval resumes the same specialist by task id. In neither host is the question opened in the requesting specialist's session.

The preload route above describes Claude Code, not a host-independent guarantee.
OpenCode preloads no `skills:` list. Instead, a dispatched specialist's kernel on
that host carries a `# Your skills` block naming each skill its definition declares,
with its description but not its body, and the specialist loads each one with the
`skill` tool (`build_skills_block` in `hooks/modules/context/kernel_builder.py`).
Route 2 is the same on both hosts. Neither preload nor an explicit load alone proves
the artifact was checked against the skill.

## What's here

```
skills/
├── agent-contract-handoff/ # Reference: full field dictionary for the agent_contract_handoff envelope (input + output)
├── agent-creation/        # Coach skill: structure, tone, and component inventory for new specialist agents
├── agent-protocol/        # Protocol: the twelve principles that govern a turn as it happens, plus what the gate rejects
│   ├── reference.md       # the two state machines, phase-to-section map, kernel fields, storage/recovery, edge cases
│   ├── examples.md        # filled envelopes, one per agent_state
│   └── read-map.md        # THE read vocabulary: what a turn can read, with which verb, and what comes back (every other skill points here)
├── agent-response/        # Orchestrator: read and route a closed agent_contract_handoffs row
├── blog-writing/          # Blog article writing and publishing for metraton.github.io
├── brief-spec/            # Brief and spec creation for features before planning
├── cli-login/             # Technique: sign a CLI back in when its login is missing or expired (gaia login start, close NEEDS_INPUT on the link, confirm on resume)
├── code-review/           # Technique: explicit read-only module/branch/PR review, evidence reconciliation and portable report
├── code-standards/        # Language-agnostic rules for clear, safe, simple code -- responsibility, explicit behavior, local changes, protected boundaries, and when a comment earns its place
├── command-execution/     # Defensive Bash execution, no-pipes discipline
│   └── reference.md
├── deck-builder/          # Domain: turn any idea into a creative, pedagogical, data-driven diagram deck (phases agreed with the person + every piece and property + build lane + narrated video)
│   ├── toolbox.md         # every piece and property: values, defaults, what each changes on screen; forms; measured limits
│   ├── build.md           # for the builder: the build lane (build/model/census/contrast/test), the checks and how the census is read against the agreed tables; the fields live in toolbox.md
│   ├── video.md           # the narrated video: script, voices, capture
│   └── assets/            # vendored portable engine: index.html, engine/, package.json, tools/, seed data/ (see assets/README.md)
├── dispatch/              # Technique (orchestrator): goals that complete the kernel, runnable acceptance, waves by disjoint files, one integration at a time per shared branch; the goal craft moved out of the orchestrator's identity
│   ├── reference.md       # goal tokens, acceptance forms, worktree and integration commands, wave and sizing numbers
│   └── examples.md        # a two-writer wave onto one pull request, end to end
├── execution/             # Post-approval execution discipline
├── fast-queries/          # Project Context-first scoped diagnostics
├── gaia-check/            # Guided live certification of Gaia by area (first: approvals), both hosts
├── gaia-patterns/         # Gaia component patterns: hooks, agents, routing, CLI
│   └── reference.md
├── gaia-planner/          # Feature planning, briefs, task decomposition
├── gaia-release/          # Gaia release pipeline: install local, dry-run, release
├── gaia-research/         # Technique: mine bookmarked GitHub repos for ideas Gaia can take, judged on their code rather than their README
├── gaia-audit/            # Audit one component (agent or skill) against its standard + live implementation
├── gaia-verify/           # Verify a Gaia installation across delivery surfaces
├── ghostwriting/          # Technique: text another person receives in the user's name (chat, email, thread reply, status) -- recipient, medium, the user's voice, handed over to send
├── git-conventions/       # Conventional Commits (on-demand workflow skill); the PR body is technical-writing's door
├── gmail-policy/          # Gmail domain policy (label-only, no delete)
├── gmail-triage/          # Interactive Gmail inbox triage
├── gws-setup/             # Google Workspace CLI (gws) installation and configuration
├── human-register/        # Discipline: the one register every human-facing output is written in -- the principle, the catalogue of forms, what marks a machine, the verifier checks, the three surfaces
├── investigation/         # Diagnosis methodology and pattern analysis
├── memory/                # Curate durable knowledge, live threads, and historical logs
│   └── reference.md        # project_ref anchoring internals, curate-flow mechanics, knowledge-graph roadmap
├── orchestrator-present-approval/ # T3 approval presentation for orchestrator
├── pending-approvals/     # Present and manage pending approval requests
├── subagent-request-approval/ # Producer: the phrases a signature needs, their limits, and how to group T3 commands
│   └── reference.md
├── reminders/             # Reminders and routines as notifications that come due when Gaia is next used
├── session-channels/      # Lookup: what each birth-block section and each per-prompt line means to the orchestrator, with the renderer behind it
├── security-tiers/        # T0-T3 classification + hook enforcement model
│   └── reference.md
├── session-reflection/    # The session close: resolve what the session left unconcluded, reconcile briefs, plans, tasks and proposals, and write the one-screen reflection; also how a compaction is requested and what it carries
├── skill-creation/        # How to design and write new skills
├── technical-explanation/ # Technique: the shared vocabulary for explaining a system, process, architecture or failure -- four decisions before writing, the fixed order, two registers, inline drawing rules, and the handoff into the render lanes
│   ├── reference.md       # field-level correspondence into deck-builder and artifact-diagramming; the form catalogue by criterion
│   └── examples.md        # three DevOps worked explanations + every anti-pattern before/after
├── technical-writing/     # Documents people read later, one door each: README (repo root, component folder, shipped template), runbook, PR body, report or status, CHANGELOG entry
│   └── reference.md       # per README door: a filled example + a blank skeleton
├── verification-oracle/   # Deterministically re-execute a command/code task_gates entry and compare actual vs expected exit code (loaded by gaia-verifier, the seeded verifier-role agent)
├── verification-rubric/   # Judge a semantic/self_review task_gates entry against its rubric, emit a justified pass/fail verdict (loaded by gaia-verifier, the seeded verifier-role agent)
│   └── scripts/           # rubric_verdict.py -- pure criteria-parse + verdict-assembly reference implementation
├── visual-verify/         # Technique: screenshot a UI/HTML with cached Chromium and read the result (invocable directly via the Skill tool)
│   └── scripts/           # screenshot.cjs -- zero-install Playwright capture
```

## Conventions

**Skill assignment matrix:**

**Frontmatter** is the declared `skills:` array, with host-dependent loading as
described above. **Explicit invocation** names the skill at the point its workflow
needs it, even if also declared in frontmatter. The overlap is deliberate: listing
`code-standards` cannot substitute for applying it during generation and verification.

| Agent | Frontmatter (declared) | Explicit invocation (host skill-loading tool) |
|-------|------------------------------|--------------------------------------|
| cloud-troubleshooter | agent-protocol, security-tiers, command-execution, investigation, fast-queries | — |
| platform-architect | agent-protocol, security-tiers, investigation, command-execution, git-conventions, code-standards | code-standards; code-review for explicit review |
| gitops-operator | agent-protocol, security-tiers, investigation, command-execution, git-conventions, code-standards | code-standards; code-review for explicit review |
| developer | agent-protocol, security-tiers, investigation, command-execution, git-conventions, code-standards, technical-writing | code-standards; code-review for explicit review; technical-writing for a README the change touches |
| gaia-system | agent-protocol, security-tiers, command-execution, gaia-patterns, investigation, gaia-audit, code-standards | code-standards, code-review, gaia-patterns, gaia-audit, agent-creation, skill-creation, gaia-release, gaia-verify as applicable |
| gaia-verifier | agent-protocol, security-tiers, command-execution, verification-oracle, verification-rubric | — |
| gaia-planner | agent-protocol, security-tiers, investigation, command-execution, gaia-planner | — |
| gaia-orchestrator | — | human-register before anything a person reads; session-channels for a birth section or per-prompt line it does not hold; code-review for explicit review; agent-response and flow-specific skills |
| gaia-operator | agent-protocol, security-tiers, investigation, command-execution | memory, gmail-triage, gmail-policy, gws-setup, blog-writing, ticket-writing, ghostwriting, technical-writing, deck-builder, brief-spec |

Orchestrator skills (loaded on-demand via Skill tool, not assigned in frontmatter):
- `agent-response` — contract status interpretation and presentation
- `orchestrator-present-approval` — T3 approval presentation: open the question Gaia builds (up to four signatures) without printing any of it, and resume the requester once the user decides
- `dispatch` — eight principles for dispatching turns that write, run in parallel or carry acceptance: the goal completes the kernel, acceptance is a command run directly or a named rubric, isolation by checkout and serialization by branch, waves bounded by shared files, verifier and CI as the last gates, the specialist owns its worktree, sizing, steering in flight; plus the goal craft (acceptance as a property, the premise as a claim, rationale destinations, references already opened, fan-out and lenses, resume) the orchestrator's identity used to list; loaded by the orchestrator per its Dispatch section
- `human-register` — the register every human-facing output is written in, on all three surfaces (the conversation, text sent in the user's name, generated documents): the principle, the catalogue of forms, what marks a machine, the verifier checks; what is true of one user stays in their preference rows, applied on top. Loaded by the orchestrator before anything a person reads and again after a compaction, and by every writing skill below

Workflow skills (loaded when applicable; some also appear in agent frontmatter):
- `code-review` — explicit review with snapshot, coverage, evidence-backed findings and a portable JSON report; Gaia carries the artifact through its usual contract, while standalone readers need no Gaia CLI or database
- `agent-contract-handoff` — reference field dictionary for the contract envelope (input + output); loaded on demand by producers and the orchestrator when field/trigger precision is needed
- `agent-creation` — coach skill for creating specialist agents; loaded on demand by gaia-system
- `brief-spec` — brief and spec creation; loaded on demand by orchestrator
- `execution` — post-approval execution discipline
- `git-conventions` — Conventional Commits format; points at `technical-writing` for the PR body
- `pending-approvals` — present and resolve pending approval requests
- `gaia-check` — guided live certification of Gaia by area, first area approvals: blind specialists with ordinary reversible tasks, the orchestrator guides the user and checks with the CLI, in either host
- `subagent-request-approval` — T3 approval-request workflow (replaces `request-approval`)
- `session-channels` — the lookup behind the orchestrator's birth block and per-prompt lines: what each section and line means, with the renderer symbol behind it; the identity keeps only the rows that change behaviour on sight and points here for the rest. Loaded by the orchestrator when a line arrives whose meaning it does not hold, and after a compaction
- `reminders` — turns a sentence into one `gaia notifications add` (a reminder or a routine, pointing at a skill, a memory or a project) and says how to act on what comes due: do now, snooze, done. Nothing runs unattended and there is no system scheduler; loaded on demand by description match
- `gaia-research` — technique for mining one or more bookmarked GitHub repos (or, in the inverse direction, finding who solves a capability the user wants) for ideas Gaia can take: burden of proof set by the claim type, code read instead of README, evidential status marked on every idea. Ends at digested ideas and deliberately produces no brief or plan — `brief-spec` picks up downstream. Loaded on demand by description match, invocable directly via the Skill tool
- `session-reflection` — the session close, second of the two moments `memory` names: each unconcluded item that now has a fact is stored and the rest reach the user as a short list, the briefs, plans, tasks and specialist proposals the session touched are reconciled, and the reflection fits one screen. A compaction is the first moment and only carries; its "Compacting" section holds how one is requested
- `ghostwriting` — text another person receives in the user's name: who receives it and what they know, the kind of message, the user's voice with Gaia absent, formality by medium and recipient (casual and direct in chat, more formal with proper spacing in email, direct with an executive), the user's rows applied on top, the draft handed over in a copy block and never sent unasked; invocable directly via the Skill tool
- `technical-writing` — the documents people read later, one door each: README (repository root, component folder, shipped template), runbook, PR body, report or status, CHANGELOG entry; each door's sections in order and its one load-bearing section, the concreteness test, the map-not-territory rule, freshness. Applies `human-register`; its explanatory parts follow `technical-explanation`; invocable directly via the Skill tool
- `ticket-writing` — formula for human-readable Stories and Subtasks, tracker-agnostic; invocable directly via the Skill tool
- `technical-explanation` — the shared discipline for explaining a system, a process, an architecture or a failure: four decisions before writing (intent, mode, representation by criterion, density), the fixed order what exists -> how it connects -> what happens -> why, level 1 as the plain register with the technical register beneath it, drawing rules for ASCII in a fenced block, and the on-request handoff into `deck-builder` or the host's `artifact-diagramming`. Loaded by the orchestrator when its answer explains and by any specialist whose output explains; `technical-writing`, `ticket-writing`, `ghostwriting` and `deck-builder` reference it instead of restating it; invocable directly via the Skill tool
- `visual-verify` — technique for screenshotting a UI/HTML with a cached Chromium (no browser install) and reading the result; loaded on demand by description match when an agent produces visual output, invocable directly via the Skill tool
- `deck-builder` — domain skill for turning an idea into a portable, data-driven diagram deck (architecture, timeline, planner, flow); runs the conversation in phases (understand, structure, conventions, shape, build, video) and carries every piece and property in `toolbox.md` so the agent can author it; checked deterministically (build, model, census, contrast), with a browser only for its optional narrated video; loaded on demand by description match, invocable directly via the Skill tool
- `verification-oracle` — deterministically re-executes a `task_gates` entry of `verification_type` `command`/`code` (or a proposed contract `evidence_report.verification` block of the same types), comparing the actual exit code against the gate's expected value; the judgment-based `verification-rubric` skill's deterministic counterpart for `semantic`/`self_review` gates. Loaded by `gaia-verifier` (`agents/gaia-verifier.md`, `verifier: true`), the seeded verifier-role agent (Gaia harness B3, milestone M1)
- `verification-rubric` — judges a `task_gates` entry of `verification_type` `semantic`/`self_review` against its rubric (`evidence_shape`) and emits a justified pass/fail verdict; the deterministic-oracle skill's judgment-based counterpart for `command`/`code` gates. Loaded by `gaia-verifier` (`agents/gaia-verifier.md`, `verifier: true`), the seeded verifier-role agent (Gaia harness B3, milestone M1)

**Skill types:**

| Type | Injection | Examples |
|------|-----------|---------|
| Core | Declared in specialist `skills:`; loading depends on host | agent-protocol, security-tiers |
| Common | Most agents via `skills:` frontmatter | command-execution, investigation |
| Domain | Per-agent via `skills:` frontmatter | gaia-patterns |
| Workflow | On-demand (agent reads from disk) | subagent-request-approval, execution, git-conventions |
| Orchestrator | On-demand via Skill tool | agent-response, orchestrator-present-approval, gaia-check, human-register |

**SKILL.md format:**

```yaml
---
name: skill-name
description: When Claude should load and follow this skill
---

# Skill Content
```

Frontmatter carries only `name` + `description`. Whether a skill is reachable
directly via the Skill tool (as opposed to only via frontmatter injection) is
not tracked as a frontmatter field -- it is a fact noted in prose where
relevant (see the skill list above), not a machine-read property.

**Line budget and validation:** Follow [skill-creation](skill-creation/SKILL.md) for the loading-mode budget and teaching evaluation. The [prompt regression tests](../tests/layer1_prompt_regression/) check structure and references; those checks do not prove that a reader applies the technique.

## See also

- [`agents/README.md`](../agents/README.md) — agent frontmatter and skills: field
- [`hooks/modules/agents/skill_injection_verifier.py`](../hooks/modules/agents/skill_injection_verifier.py) — checks at SubagentStop that expected skills reached the transcript; it verifies, it does not inject
- [`skills/skill-creation/SKILL.md`](./skill-creation/SKILL.md) — how to design a new skill
- [`skills/gaia-patterns/reference.md`](./gaia-patterns/reference.md) — full component inventory
