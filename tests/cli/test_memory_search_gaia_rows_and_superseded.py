"""`gaia memory search` reads Gaia's own rows and says which hits are superseded.

A lesson or defect owned by Gaia lands in _gaia_host whatever workspace wrote
it, so a search from a project's workspace must read that workspace too. With
--include-superseded, a hit another row supersedes names its successor, and a
retired successor is named as such: retiring it revives nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_GAIA = _REPO / "bin" / "gaia"


@pytest.fixture
def gaia(tmp_path):
    """Run the real CLI against a throwaway HOME, data dir and database."""
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    env = {**os.environ, "HOME": str(home), "GAIA_DATA_DIR": str(data), "GAIA_DB": str(data / "gaia.db")}
    env.pop("GAIA_DISPATCH_AGENT", None)

    def run(*argv: str) -> subprocess.CompletedProcess:
        result = subprocess.run(
            [sys.executable, str(_GAIA), *argv],
            env=env, cwd=tmp_path, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    return run


def _hits(gaia, *argv: str) -> dict:
    payload = json.loads(gaia("memory", "search", *argv, "--scope", "memory", "--json").stdout)
    return {hit["name"]: hit for hit in payload["results"]}


def test_a_search_from_a_project_workspace_finds_gaia_owned_rows(gaia):
    gaia("memory", "add", "--name", "negative_zebracache_loses_rows", "--type", "negative",
         "--kind", "lesson", "--initiative", "gaia_system", "--workspace", "demo",
         "--description", "Lesson: the zebracache loses rows on restart.", "--body", "Seen twice.")

    hits = _hits(gaia, "zebracache", "--workspace", "otherws")
    text = gaia("memory", "search", "zebracache", "--workspace", "otherws", "--scope", "memory").stdout

    assert hits["negative_zebracache_loses_rows"]["workspace"] == "_gaia_host"
    assert "negative_zebracache_loses_rows  (negative)  [from _gaia_host]" in text


def _decide(gaia, name: str, colour: str, supersedes: str | None = None) -> None:
    extra = ("--supersedes", supersedes) if supersedes else ()
    gaia("memory", "add", "--name", name, "--type", "decision", "--kind", "decision",
         "--initiative", "demo", "--workspace", "demo", "--backing", "commit c0ffee",
         "--description", f"Decision: the zebracache is {colour}.", "--body", f"Chosen {colour}.", *extra)


def test_include_superseded_marks_each_hit_with_its_successor(gaia):
    _decide(gaia, "decision_zebra_red", "red")
    _decide(gaia, "decision_zebra_blue", "blue", "decision_zebra_red")

    hidden = _hits(gaia, "zebracache", "--workspace", "demo")
    shown = _hits(gaia, "zebracache", "--workspace", "demo", "--include-superseded")
    text = gaia("memory", "search", "zebracache", "--workspace", "demo", "--scope", "memory",
                "--include-superseded").stdout

    assert set(hidden) == {"decision_zebra_blue"}
    assert shown["decision_zebra_red"]["superseded_by"] == [
        {"name": "decision_zebra_blue", "workspace": "demo", "retired": None}]
    assert shown["decision_zebra_blue"]["superseded_by"] == []
    assert "decision_zebra_red  (decision)  [superseded by decision_zebra_blue]" in text


def test_a_retired_successor_is_named_and_revives_nothing(gaia):
    _decide(gaia, "decision_zebra_red", "red")
    _decide(gaia, "decision_zebra_blue", "blue", "decision_zebra_red")
    gaia("memory", "delete", "decision_zebra_blue", "--workspace", "demo", "--yes")

    hidden = _hits(gaia, "zebracache", "--workspace", "demo")
    text = gaia("memory", "search", "zebracache", "--workspace", "demo", "--scope", "memory",
                "--include-superseded").stdout

    assert hidden == {}
    assert ("[superseded by decision_zebra_blue, deleted: nothing it superseded is revived]"
            in text)
