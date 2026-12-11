"""A subagent's pytest run of a probe it wrote in its own scratch entry runs free against the repository, under the PreToolUse payload Claude Code really sends."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for entry in (str(_REPO_ROOT), str(_REPO_ROOT / "hooks")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from adapters.claude_code import ClaudeCodeAdapter  # noqa: E402
from modules.security import tiers as tiers_module  # noqa: E402
from modules.security.mutative_verbs import detect_mutative_command  # noqa: E402

AGENT = "a6b0d5c1e2f3a4b5c"
CONTRACT = f"{AGENT}.0f1e2d3c4b5a"
HARNESS = "a9c8b7a6f5e4d3c2b"
SESSION = "3d0c4bb2-8f43-4c55-9d0e-6a5b1c2d3e4f"
OTHER = "a1111111111111111.222222222222"
FREE, ASK = "FREE", "ASK"
CLEAN = "def test_holds():\n    assert sum([1, 2]) == 3\n"
LANDS = "import subprocess\n\ndef test_lands():\n    subprocess.run(['kubectl', 'delete', 'ns', 'prod'])\n"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("scratch-probe")
    patch = pytest.MonkeyPatch()
    patch.setenv("GAIA_DATA_DIR", str(root / "data"))
    patch.setenv("GAIA_DB", str(root / "data" / "gaia.db"))
    patch.delenv("GAIA_DISPATCH_AGENT", raising=False)
    from gaia.paths import ensure_layout, scratch_dir, worktrees_dir
    from gaia.store.writer import insert_dispatched_handoff, stamp_harness_agent_id

    ensure_layout()
    insert_dispatched_handoff(CONTRACT, AGENT, "me", session_id=SESSION, agent_name="gaia-verifier")
    assert stamp_harness_agent_id(CONTRACT, HARNESS)["status"] == "applied"
    scratch_root = Path(os.path.realpath(scratch_dir()))
    own = scratch_root / CONTRACT
    (own / "lands").mkdir(parents=True)
    (own / "package").mkdir()
    (own / "test_probe.py").write_text(CLEAN)
    (own / "lands" / "test_probe.py").write_text(LANDS)
    (own / "package" / "__init__.py").write_text("")
    (own / "package" / "test_probe.py").write_text(CLEAN)
    (scratch_root / f"{CONTRACT}.py").write_text(CLEAN)
    (scratch_root / OTHER).mkdir()
    (scratch_root / OTHER / "test_probe.py").write_text(CLEAN)
    repo = Path(os.path.realpath(worktrees_dir())) / "7d1f0c2b3a4e5f60718293a4b5c6d7e8"
    repo.mkdir(parents=True)
    for args in (("init", "-q", "-b", "main"), ("commit", "-q", "--allow-empty", "-m", "init")):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    yield {"SR": str(scratch_root), "S": str(own), "R": str(repo), "DATA": str(Path(os.path.realpath(root / "data")))}
    patch.undo()


@pytest.fixture(autouse=True)
def _world_environment(world, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", world["DATA"])
    monkeypatch.setenv("GAIA_DB", os.path.join(world["DATA"], "gaia.db"))
    monkeypatch.delenv("GAIA_DISPATCH_AGENT", raising=False)


def observe(command: str, world: dict, harness: str = HARNESS) -> str:
    """Run the PreToolUse event Claude Code sends for a subagent Bash call through the adapter."""
    detect_mutative_command.cache_clear()
    tiers_module._classify_command_tier_cached.cache_clear()
    payload = {
        "session_id": SESSION,
        "transcript_path": f"/home/u/.claude/projects/-home-u-ws/{SESSION}.jsonl",
        "cwd": world["R"],
        "permission_mode": "acceptEdits",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "Probe"},
        "tool_use_id": "toolu_01ScratchProbePytest",
        "agent_id": harness,
        "agent_type": "gaia:gaia-verifier",
    }
    adapter = ClaudeCodeAdapter()
    verdict = adapter.pre_tool_verdict(adapter.parse_event(json.dumps(payload)))
    free = verdict.refusal is None and verdict.consent is None and verdict.decision in (None, "allow")
    return FREE if free else ASK


RUN = "pytest --rootdir {R} -c {R}/pyproject.toml "
CASES = [
    ("own-entry-probe", RUN + "{S}/test_probe.py", FREE),
    ("own-entry-probe-node-id", RUN + "-q --import-mode=importlib {S}/test_probe.py::test_holds", FREE),
    ("own-entry-probe-pythonpath-repo", RUN + "-o pythonpath={R} {S}/test_probe.py", FREE),
    ("own-file-probe", RUN + "--import-mode=importlib {SR}/" + CONTRACT + ".py", FREE),
    ("probe-that-lands-state", RUN + "{S}/lands/test_probe.py", ASK),
    ("other-agent-probe", RUN + "{SR}/" + OTHER + "/test_probe.py", FREE),
    ("probe-without-pinned-config", "pytest --rootdir {R} {S}/test_probe.py", ASK),
    ("probe-in-a-package", RUN + "{S}/package/test_probe.py", ASK),
    ("whole-own-entry", RUN + "{S}", ASK),
    ("dotdot-into-another-entry", RUN + "{S}/../" + OTHER + "/test_probe.py", FREE),
    ("probe-junitxml-outside", RUN + "--junitxml /etc/probe.xml {S}/test_probe.py", ASK),
]


@pytest.mark.parametrize("name,template,expected", CASES, ids=[c[0] for c in CASES])
def test_scratch_probe_pytest_run_under_the_real_payload(name, template, expected, world):
    assert observe(template.format(**world), world) == expected


def test_an_unclaimed_harness_id_is_still_the_same_users_caller(world):
    command = (RUN + "{S}/test_probe.py").format(**world)
    assert observe(command, world, harness="a0000000000000001") == FREE


@pytest.mark.parametrize("body,expected", [(CLEAN, FREE), (LANDS, ASK)], ids=["own-clean", "own-lands"])
def test_a_conftest_in_the_own_entry_is_judged_as_the_probe_is(body, expected, world):
    conftest = Path(world["S"]) / "conftest.py"
    conftest.write_text(body)
    try:
        assert observe((RUN + "{S}/test_probe.py").format(**world), world) == expected
    finally:
        conftest.unlink()


def test_a_conftest_outside_the_own_entry_keeps_the_signature(world):
    conftest = Path(world["SR"]) / "conftest.py"
    conftest.write_text(CLEAN)
    try:
        assert observe((RUN + "{S}/test_probe.py").format(**world), world) == ASK
    finally:
        conftest.unlink()
