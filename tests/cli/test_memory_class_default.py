"""A project row written with no class reaches the project's card; a write that leaves a row log says no index lists it."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _path in (_REPO_ROOT, _REPO_ROOT / "bin"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from cli.context import _cmd_project  # noqa: E402

LOG_NOTICE = "indexed nowhere"


@pytest.fixture()
def demo_project():
    from gaia.store.writer import _connect

    con = _connect()
    try:
        con.execute(
            "INSERT INTO workspaces (name, identity, created_at) "
            "VALUES ('ws-a', 'ws-a', '2026-01-01T00:00:00Z')"
        )
        con.execute(
            "INSERT INTO projects (workspace, name, path, status, project_identity) "
            "VALUES ('ws-a', 'demo', '/repos/demo', 'active', 'github.com/org/demo')"
        )
        con.commit()
    finally:
        con.close()


def _add(capsys, *flags: str) -> str:
    import cli.memory as memory_mod

    parser = argparse.ArgumentParser()
    memory_mod.register(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(["memory", "add", "--body=the detail", *flags])
    assert args.func(args) == 0
    printed = capsys.readouterr()
    return printed.out + printed.err


def _add_to_demo(capsys, *flags: str) -> str:
    return _add(capsys, "--workspace=ws-a", "--project=demo", *flags)


def _card(capsys) -> dict:
    assert _cmd_project(argparse.Namespace(name="demo", workspace="ws-a", json=True)) == 0
    return json.loads(capsys.readouterr().out)


def _indexed(card: dict) -> set[str]:
    return {entry["ref"] for entry in card["memory_index"]}


def test_project_rows_written_without_a_class_reach_the_card(demo_project, capsys):
    written = _add_to_demo(
        capsys, "--name=atom_demo_port", "--type=atom", "--kind=fact",
        "--description=Fact: demo listens on 8080.",
    )
    written += _add_to_demo(
        capsys, "--name=decision_demo_sqlite", "--type=decision", "--kind=decision",
        "--description=Decision: demo keeps SQLite.",
    )
    written += _add_to_demo(
        capsys, "--name=decision_demo_utc", "--type=decision", "--kind=preference",
        "--description=Preference: Reports: UTC only.",
    )
    written += _add_to_demo(
        capsys, "--name=negative_demo_mocks", "--type=negative", "--kind=lesson",
        "--description=Lesson: mocks drift.",
    )

    card = _card(capsys)

    assert _indexed(card) == {
        "memory:ws-a/atom_demo_port",
        "memory:ws-a/decision_demo_sqlite",
        "memory:ws-a/decision_demo_utc",
    }
    assert card["lessons"]["count"] == 1
    assert LOG_NOTICE not in written


def test_an_explicit_log_row_stays_out_of_the_card_and_the_write_says_so(demo_project, capsys):
    written = _add_to_demo(
        capsys, "--name=atom_demo_audit", "--type=atom", "--kind=fact", "--class=log",
        "--description=Fact: demo was probed on 2026-12-11.",
    )

    assert LOG_NOTICE in written
    assert _indexed(_card(capsys)) == set()


def test_correcting_a_log_row_in_place_keeps_it_log_and_says_so(demo_project, capsys):
    flags = ("--name=atom_demo_audit", "--type=atom", "--kind=fact",
             "--description=Fact: demo was probed on 2026-12-11.")
    _add_to_demo(capsys, *flags, "--class=log")

    rewritten = _add_to_demo(capsys, *flags, "--replace")

    assert LOG_NOTICE in rewritten
    assert _indexed(_card(capsys)) == set()


def test_correcting_an_anchor_row_in_place_without_a_class_keeps_it_anchor(demo_project, capsys):
    from gaia.store.writer import _connect

    flags = ("--name=project_demo_rotate_key", "--type=project", "--kind=pending",
             "--description=Pending: rotate the demo signing key.")
    _add_to_demo(capsys, *flags, "--class=anchor")

    rewritten = _add_to_demo(capsys, *flags, "--replace")

    con = _connect()
    try:
        held = con.execute(
            "SELECT class FROM memory WHERE name = 'project_demo_rotate_key'"
        ).fetchall()
    finally:
        con.close()
    assert [row[0] for row in held] == ["anchor"]
    assert "class=anchor" in rewritten
    assert LOG_NOTICE not in rewritten


def test_a_user_row_is_still_born_anchor(capsys):
    from gaia.store.reader import user_memory_rows

    written = _add(
        capsys, "--name=user_fact_timezone", "--type=user", "--kind=fact",
        "--description=Fact: the user works in UTC-3.",
    )

    assert [row["name"] for row in user_memory_rows()] == ["user_fact_timezone"]
    assert LOG_NOTICE not in written
