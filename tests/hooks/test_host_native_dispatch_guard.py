"""A host-native dispatch declares its exception; research and unowned reads have a seeded route."""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT), str(_REPO_ROOT / "tools" / "context")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from modules.agents.dispatch_binding import extract_dispatch_binding  # noqa: E402
from surface_router import classify_surfaces, load_surface_routing_config  # noqa: E402
from tests.fixtures.db_helpers import (  # noqa: E402
    bootstrap_gaia_schema,
    seed_surface_routing_from_agents,
)

SESSION = "sess-host-native"
GUARDED = ("general-purpose", "Explore", "Plan")
EXCEPTIONS = ("host_native=message", "host_native=m365")
TOKEN_FIELDS = {
    "project": "project",
    "task_id": "plan_task_id",
    "parent_handoff_id": "parent_handoff_id",
    "ceiling": "ceiling",
    "host_native": "host_native",
}


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia-data"))
    monkeypatch.delenv("GAIA_DB", raising=False)
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    monkeypatch.setattr(ClaudeCodeAdapter, "CONTEXT_CACHE_DIR", tmp_path / "ctx")
    monkeypatch.setattr(ClaudeCodeAdapter, "RESUME_MAP_CACHE_DIR", tmp_path / "resume-map")
    ClaudeCodeAdapter._maybe_birth_dispatched_row({"prompt": "bootstrap"}, "gaia-system", "sess-boot")


def _dispatch(agent: str, prompt: str):
    adapter = ClaudeCodeAdapter()
    return adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
        "hook_event_name": "PreToolUse", "session_id": SESSION, "tool_use_id": "toolu_native",
        "tool_name": "Agent",
        "tool_input": {"subagent_type": agent, "description": "dispatch", "prompt": prompt},
    })))


def _born(tmp_path) -> int:
    con = sqlite3.connect(str(tmp_path / "gaia-data" / "gaia.db"))
    try:
        return con.execute(
            "SELECT COUNT(*) FROM agent_contract_handoffs WHERE dispatch_tool_use_id = 'toolu_native'",
        ).fetchone()[0]
    finally:
        con.close()


@pytest.mark.parametrize("agent", GUARDED)
def test_an_undeclared_host_native_dispatch_is_denied_naming_the_seeded_route(tmp_path, agent):
    response = _dispatch(agent, "find out which vector databases support hybrid search")

    assert response.exit_code == 2, response.output
    assert "gaia-operator" in response.output
    for declaration in EXCEPTIONS:
        assert declaration in response.output
    assert _born(tmp_path) == 0, "a refused dispatch births no row"


@pytest.mark.parametrize("agent", GUARDED)
@pytest.mark.parametrize("declaration", EXCEPTIONS)
def test_a_declared_exception_is_allowed(agent, declaration):
    response = _dispatch(agent, f"{declaration} say in two lines what a vector database is")

    assert response.exit_code == 0, response.output


def test_an_unknown_declaration_is_denied_like_none():
    response = _dispatch("general-purpose", "host_native=research find the papers")

    assert response.exit_code == 2
    assert "host_native=research" in response.output


@pytest.mark.parametrize("prompt", [
    "Research on the web which vector databases support hybrid search and what each costs",
    "Read the latest messages of my Teams chat through the Microsoft 365 connector",
])
def test_research_and_a_connector_read_route_to_gaia_operator(tmp_path, prompt):
    db = tmp_path / "routing.db"
    bootstrap_gaia_schema(db)
    seed_surface_routing_from_agents(db)

    routing = classify_surfaces(prompt, routing_config=load_surface_routing_config(db))

    assert routing["recommended_agents"] == ["gaia-operator"], routing


def test_each_token_line_of_the_identity_dispatch_cell_parses_to_its_value():
    identity = (_REPO_ROOT / "agents" / "gaia-orchestrator.md").read_text(encoding="utf-8")
    cell = next(line for line in identity.splitlines() if line.startswith("| A dispatch |"))
    examples = [
        match.group(1)
        for line in cell.split("<br>")
        if (match := re.match(r"\s*`([a-z_]+=[A-Za-z0-9._\-]+)`", line))
    ]

    parsed = {}
    for example in examples:
        key, value = example.split("=", 1)
        binding = extract_dispatch_binding({"prompt": example, "subagent_type": "developer"})
        assert str(binding[TOKEN_FIELDS[key]]) == value, example
        parsed.setdefault(key, set()).add(value)

    assert set(parsed) == set(TOKEN_FIELDS)
    assert "none" in parsed["project"] and len(parsed["project"]) == 2
    assert parsed["host_native"] == {"message", "m365"}
