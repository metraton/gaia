"""A decision names what concluded it, and every reader of the row sees it.

`gaia memory add --backing` stores the commit, artifact, fact row or contract
conclusion a decision rests on; `show`, `list --json` and `story` print it. A
decision written without one is still written, with a `decision_unbacked`
warning.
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

_BASE = ("--type", "decision", "--kind", "decision", "--initiative", "demo", "--workspace", "demo")


@pytest.fixture
def gaia(tmp_path):
    """Run the real CLI against a throwaway HOME, data dir and database."""
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    env = {**os.environ, "HOME": str(home), "GAIA_DATA_DIR": str(data), "GAIA_DB": str(data / "gaia.db")}
    env.pop("GAIA_DISPATCH_AGENT", None)

    def run(*argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(_GAIA), *argv],
            env=env, cwd=tmp_path, capture_output=True, text=True, check=False,
        )

    return run


def _add(gaia, name: str, *extra: str) -> subprocess.CompletedProcess:
    result = gaia(
        "memory", "add", "--name", name, *_BASE,
        "--description", "Decision: the cache is red.", "--body", "Chosen over blue.",
        *extra, "--json",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _codes(result: subprocess.CompletedProcess) -> set[str]:
    return {w["code"] for w in json.loads(result.stdout).get("warnings", [])}


def test_a_backed_decision_prints_its_backing_in_show_and_list(gaia):
    assert "decision_unbacked" not in _codes(_add(gaia, "decision_cache_red", "--backing", "commit 6c4ed7f3"))

    text = gaia("memory", "show", "decision_cache_red", "--workspace", "demo").stdout
    shown = json.loads(gaia("memory", "show", "decision_cache_red", "--workspace", "demo", "--json").stdout)
    listed = json.loads(gaia("memory", "list", "--workspace", "demo", "--json").stdout)

    assert "# backing: commit 6c4ed7f3" in text
    assert shown["backing"] == "commit 6c4ed7f3"
    assert [r["backing"] for r in listed if r["name"] == "decision_cache_red"] == ["commit 6c4ed7f3"]


def test_a_decision_without_backing_warns_and_is_still_written(gaia):
    assert "decision_unbacked" in _codes(_add(gaia, "decision_cache_unbacked"))

    text = gaia("memory", "show", "decision_cache_unbacked", "--workspace", "demo").stdout
    assert "Decision: the cache is red." in text
    assert "# backing:" not in text


def test_only_a_decision_is_asked_for_backing(gaia):
    result = gaia(
        "memory", "add", "--name", "feedback_cache_fact", "--type", "feedback", "--kind", "fact",
        "--initiative", "demo", "--workspace", "demo",
        "--description", "Fact: the cache is red.", "--body", "Seen in the dashboard.", "--json",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "decision_unbacked" not in _codes(result)
