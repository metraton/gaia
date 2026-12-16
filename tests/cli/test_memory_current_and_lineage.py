"""One read gives the current value of a supersedes chain and how it got there.

Every change is a new row, so red, then blue, then red again is three rows.
`gaia memory story <any row of the chain>` opens with the head (the row nothing
supersedes), its description and backing, then the chain oldest first with each
row's created date and description, the head marked; `show` of a superseded
row names its successor without --links. A retired head revives nothing it
superseded: the read says there is no current value and which row a restoring
write supersedes.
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
_SCOPE = ("--initiative", "demo", "--workspace", "demo")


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


def _decide(gaia, name: str, colour: str, backing: str, supersedes: str | None = None) -> None:
    extra = ("--supersedes", supersedes) if supersedes else ()
    result = gaia(
        "memory", "add", "--name", name, "--type", "decision", "--kind", "decision", *_SCOPE,
        "--description", f"Decision: the cache is {colour}.", "--body", f"Chosen {colour}.",
        "--backing", backing, *extra,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def red_blue_red(gaia):
    _decide(gaia, "decision_cache_red", "red", "commit aaa1")
    _decide(gaia, "decision_cache_blue", "blue", "commit bbb2", "decision_cache_red")
    _decide(gaia, "decision_cache_red_again", "red", "contract:x.1", "decision_cache_blue")
    return gaia


@pytest.mark.parametrize("seed", ["decision_cache_red", "decision_cache_blue", "decision_cache_red_again"])
def test_story_from_any_row_prints_the_head_and_the_ordered_chain(red_blue_red, seed):
    text = red_blue_red("memory", "story", seed, "--workspace", "demo").stdout
    chain = json.loads(red_blue_red("memory", "story", seed, "--workspace", "demo", "--json").stdout)["chain"]

    assert "  Current: decision_cache_red_again" in text
    assert "    backing: contract:x.1" in text
    order = [text.index(f"  decision_cache_{n}  ") for n in ("red", "blue", "red_again")]
    assert order == sorted(order)
    assert "decision_cache_red_again  Decision: the cache is red.  <- head" in text
    assert chain["current"] == "decision_cache_red_again"
    assert [i["name"] for i in chain["items"]] == [
        "decision_cache_red", "decision_cache_blue", "decision_cache_red_again"]
    assert [i["head"] for i in chain["items"]] == [False, False, True]
    assert [i["backing"] for i in chain["items"]] == ["commit aaa1", "commit bbb2", "contract:x.1"]
    assert all(i["created_at"] and i["description"] for i in chain["items"])


def test_show_names_the_successor_of_a_superseded_row_without_links(red_blue_red):
    text = red_blue_red("memory", "show", "decision_cache_blue", "--workspace", "demo").stdout
    payload = json.loads(red_blue_red("memory", "show", "decision_cache_blue", "--workspace", "demo", "--json").stdout)
    head = json.loads(red_blue_red("memory", "show", "decision_cache_red_again", "--workspace", "demo", "--json").stdout)

    assert "# superseded by: decision_cache_red_again -- `gaia memory story decision_cache_blue`" in text
    assert payload["superseded_by"] == [
        {"name": "decision_cache_red_again", "workspace": "demo", "retired": None}]
    assert head["superseded_by"] == []


def test_a_retired_head_revives_nothing_and_says_so(red_blue_red):
    gone = red_blue_red("memory", "delete", "decision_cache_red_again", "--workspace", "demo", "--yes")
    assert gone.returncode == 0, gone.stdout + gone.stderr

    text = red_blue_red("memory", "story", "decision_cache_red", "--workspace", "demo").stdout
    chain = json.loads(red_blue_red("memory", "story", "decision_cache_red", "--workspace", "demo", "--json").stdout)["chain"]
    shown = red_blue_red("memory", "show", "decision_cache_blue", "--workspace", "demo").stdout
    listed = json.loads(red_blue_red("memory", "list", "--workspace", "demo", "--json").stdout)

    assert chain["current"] is None
    assert chain["head"] == "decision_cache_red_again"
    assert chain["newest_live"] == "decision_cache_blue"
    assert "Current: none -- the head decision_cache_red_again is deleted" in text
    assert "--supersedes decision_cache_blue" in text
    assert "(deleted; nothing it superseded is revived)" in shown
    assert "decision_cache_blue" not in {r["name"] for r in listed}
