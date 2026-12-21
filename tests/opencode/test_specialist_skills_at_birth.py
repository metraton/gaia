"""AC-9: a specialist dispatched in OpenCode is born with the skills its definition preloads.

OpenCode preloads no skill from an agent's definition, so the bridge names the
shipped skills the agent's ``skills:`` frontmatter lists, for the plugin to
attach to the child's first prompt, and the kernel carries each one within the
budget for after a compaction drops the bodies. Claude Code's kernel, whose
host preloads the bodies itself, stays as it was.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "hooks"))

from adapters.opencode import CLOSING_RULES_KERNEL, OpenCodeAdapter
from modules.context import kernel_builder
from tools.scan.seed_contract_permissions import _parse_frontmatter

CHILD = "ses-child"
AGENTS_DIR = REPO_ROOT / "agents"
SKILLS_DIR = REPO_ROOT / "skills"


def _frontmatter(path: Path) -> dict:
    return _parse_frontmatter(path.read_text(encoding="utf-8"))


def _preloading_agents() -> list[str]:
    return sorted(
        path.stem for path in AGENTS_DIR.glob("*.md")
        if _frontmatter(path).get("skills")
    )


def _declared_skills(agent: str) -> list[str]:
    return list(_frontmatter(AGENTS_DIR / f"{agent}.md")["skills"])


def _description(skill: str) -> str:
    return " ".join(str(_frontmatter(SKILLS_DIR / skill / "SKILL.md")["description"]).split())


def _row(prompt: str) -> dict:
    return {
        "contract_id": "a0123456789abcdef.beefcafe0123",
        "agent_id": "a0123456789abcdef",
        "dispatch_prompt": prompt,
        "kernel_sections": json.dumps({"role": "primary", "surface": "gaia_system"}),
    }


def _dispatched_prompt(monkeypatch, agent: str, prompt: str = "do the thing") -> str:
    """The kernel OpenCode 2's child receives from its first prompt, the row's claim and bind stubbed."""
    _stub_claim(monkeypatch, prompt)
    start = {"event": "subagent.start", "session_id": CHILD, "callID": "call-task-1", "agent": agent}
    return OpenCodeAdapter().adapt_subagent_start(start).additional_context


def _stub_claim(monkeypatch, prompt: str = "do the thing") -> None:
    monkeypatch.setattr("gaia.store.writer.claim_dispatch_row", lambda **kwargs: _row(prompt))
    monkeypatch.setattr("gaia.store.writer.bind_harness_child_session", lambda **kwargs: {"status": "applied"})
    monkeypatch.setattr(OpenCodeAdapter, "_link_resumed_row", staticmethod(lambda row, session: None))


def _bridge(event: dict) -> dict:
    sys.path.insert(0, str(REPO_ROOT / "opencode"))
    import bridge

    return bridge.handle(event)


@pytest.mark.parametrize("agent", _preloading_agents())
def test_specialist_skills_the_bridge_names_every_declared_skill_for_the_first_prompt(monkeypatch, agent):
    _stub_claim(monkeypatch)
    started = _bridge({"event": "subagent.start", "sessionID": CHILD, "callID": "call-task-1", "agent": agent})

    assert started["skills"] == _declared_skills(agent)
    assert started["additional_context"].startswith("# Your Contract")


def test_specialist_skills_a_start_that_wins_no_claim_attaches_none(monkeypatch):
    monkeypatch.setattr("gaia.store.writer.claim_dispatch_row", lambda **kwargs: None)
    started = _bridge({"event": "subagent.start", "sessionID": CHILD, "callID": "call-task-1", "agent": "developer"})

    assert "skills" not in started


def test_specialist_skills_shipped_agents_preload_skills():
    assert "gaia-system" in _preloading_agents()
    assert "developer" in _preloading_agents()


@pytest.mark.parametrize("agent", _preloading_agents())
def test_specialist_skills_every_declared_skill_rides_the_dispatch_kernel(monkeypatch, agent):
    prompt = _dispatched_prompt(monkeypatch, agent)
    block = prompt[prompt.index(kernel_builder.SKILLS_HEADING):prompt.index(CLOSING_RULES_KERNEL)]

    for skill in _declared_skills(agent):
        assert f"- {skill}: {_description(skill)}" in block
    assert prompt.index("# Your Contract") < prompt.index(kernel_builder.SKILLS_HEADING)


@pytest.mark.parametrize("agent", _preloading_agents())
def test_specialist_skills_block_fits_the_kernel_budget_inlined_bodies_do_not(agent):
    block = kernel_builder.build_skills_block(agent)
    bodies = sum(
        len((SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8"))
        for skill in _declared_skills(agent)
    )

    assert 0 < len(block) <= kernel_builder.SKILLS_BLOCK_BUDGET
    assert bodies > kernel_builder.SKILLS_BLOCK_BUDGET


def test_specialist_skills_over_budget_keeps_every_name(tmp_path, monkeypatch):
    agents_dir, skills_dir = tmp_path / "agents", tmp_path / "skills"
    agents_dir.mkdir()
    names = [f"skill-{index}" for index in range(5)]
    (agents_dir / "wide.md").write_text(
        "---\nname: wide\nskills:\n" + "".join(f"  - {n}\n" for n in names) + "---\n",
        encoding="utf-8",
    )
    for name in names:
        (skills_dir / name).mkdir(parents=True)
        (skills_dir / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {'long ' * 400}\n---\n", encoding="utf-8",
        )
    monkeypatch.setattr(kernel_builder, "SKILLS_BLOCK_BUDGET", 1_000)

    block = kernel_builder.build_skills_block("wide", agents_dir=agents_dir, skills_dir=skills_dir)

    assert len(block) <= 1_000
    for name in names:
        assert f"- {name}\n" in block + "\n"


def test_specialist_skills_absent_for_an_agent_that_preloads_none(monkeypatch):
    prompt = _dispatched_prompt(monkeypatch, "no-such-agent")

    assert kernel_builder.SKILLS_HEADING not in prompt
    assert prompt.endswith(CLOSING_RULES_KERNEL)


def test_specialist_skills_claude_code_kernel_is_unchanged(monkeypatch):
    monkeypatch.setattr(kernel_builder, "_read_scope_memory", lambda *_a, **_kw: kernel_builder._ScopeMemory())
    kernel = kernel_builder.build_kernel_context(_row("do the thing"), agent_name="gaia-system")

    assert kernel_builder.SKILLS_HEADING not in kernel


def _headers(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("# ")]


def test_specialist_skills_child_kernel_carries_the_claude_code_kernel(monkeypatch):
    monkeypatch.setattr(
        kernel_builder, "_read_scope_memory",
        lambda *_a, **_kw: kernel_builder._ScopeMemory(label="me", pointer="facts 1 — not preloaded"),
    )
    prompt = _dispatched_prompt(monkeypatch, "gaia-system")

    assert kernel_builder.build_kernel_context(_row("do the thing"), agent_name="gaia-system", caller=CHILD) in prompt
    assert _headers(prompt) == [
        kernel_builder.KERNEL_HEADING,
        f"{kernel_builder.MEMORY_HEADING}: me",
        kernel_builder.PROJECT_CONTEXT_HEADING,
        kernel_builder.ENVIRONMENT_HEADING,
        kernel_builder.CLI_HEADING,
        kernel_builder.SKILLS_HEADING,
        "# Closing this turn",
    ]


def test_specialist_skills_survive_child_compaction(monkeypatch):
    monkeypatch.setattr(
        "gaia.store.writer.find_dispatch_row_by_harness_agent_id",
        lambda session_id, **_kw: {**_row("do the thing"), "claimed_at": "2026-10-01T00:00:00Z"},
    )
    event = OpenCodeAdapter().parse_event(json.dumps({
        "event": "session.compacting", "sessionID": "ses-child", "agent": "gaia-system",
    }))

    context = "\n\n".join(OpenCodeAdapter().adapt_pre_compact(event).output["updated_input"]["context"])

    assert kernel_builder.build_skills_block("gaia-system") in context
    assert _headers(context)[:3] == [
        kernel_builder.KERNEL_HEADING, kernel_builder.PROJECT_CONTEXT_HEADING, kernel_builder.ENVIRONMENT_HEADING,
    ]

