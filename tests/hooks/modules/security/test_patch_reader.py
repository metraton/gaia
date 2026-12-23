"""The patch reader names every file Codex 0.178.0 or OpenCode 2.6.1 would touch, and reads no patch by halves.

Each accepted form is one their parsers accept: codex-rs/apply-patch/src/{parser,streaming_parser,invocation}.rs at
rust-v0.178.0, and packages/util/src/patch.ts at v2.6.1.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
for _path in (ROOT, ROOT / "hooks"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from modules.security.patch_reader import read_patch, runs_patch  # noqa: E402
from modules.tools.bash_validator import without_data_heredocs  # noqa: E402

SECOND = ".claude/settings.json"
OPEN, CLOSE = "*** Begin Patch", "*** End Patch"


def named(*lines: str) -> list | None:
    changes = read_patch("\n".join(lines))
    return None if changes is None else [tuple(change) for change in changes]


@pytest.mark.parametrize("header", [
    f" *** Add File: {SECOND}", f"\t*** Add File: {SECOND}", f"   *** Add File: {SECOND}   ", f"*** Add File: {SECOND}\r",
    f"\u00a0*** Add File: {SECOND}", f"\u2003*** Add File: {SECOND}\t", f"\x0b*** Add File: {SECOND}",
])
def test_a_padded_header_after_an_added_file_is_read(header):
    assert named(OPEN, "*** Add File: ok.txt", "+x", header, "+{}", CLOSE) == [("Add File", "ok.txt"), ("Add File", SECOND)]


@pytest.mark.parametrize(("lines", "changes"), [
    ((" *** Delete File: a", "  *** Delete File: b"), [("Delete File", "a"), ("Delete File", "b")]),
    (("*** Delete File: a", " *** Update File: b", "*** Move to: c  ", "@@", "-x", "+y"),
     [("Delete File", "a"), ("Update File", "b"), ("Move to", "c")]),
    (("*** Update File: a", "@@ def f", " x", "-y", "+z", "*** End of File", "*** Add File: b", "+x"),
     [("Update File", "a"), ("Add File", "b")]),
    (("*** Update File: a", " no marker first", "", "+z", "*** Delete File: b"), [("Update File", "a"), ("Delete File", "b")]),
    (("*** Environment ID: local", "*** Add File: a", "+x"), [("Add File", "a")]),
    (("*** Add File: a",), [("Add File", "a")]),
    (("*** Add File:  spaced", "+x"), [("Add File", " spaced")]),
])
def test_each_form_the_hosts_accept_is_read(lines, changes):
    assert named(OPEN, *lines, CLOSE) == changes


def test_a_spaced_header_inside_an_update_is_context_as_it_is_for_both_hosts():
    assert named(OPEN, "*** Update File: notes.md", "@@", f" *** Add File: {SECOND}", "+y", CLOSE) == [("Update File", "notes.md")]
    assert named(OPEN, "*** Add File: notes.md", f"+*** Add File: {SECOND}", CLOSE) == [("Add File", "notes.md")]


@pytest.mark.parametrize("wrapped", [
    f"  {OPEN}  \n*** Add File: a\n+x\n  {CLOSE}  \n\n", f"\n\n{OPEN}\r\n*** Add File: a\r\n+x\r\n{CLOSE}\r\n",
    f"<<'EOF'\n{OPEN}\n*** Add File: a\n+x\n{CLOSE}\nEOF\n", f"<<EOF\n{OPEN}\n*** Add File: a\n+x\n{CLOSE}\nEOF",
    f'<<"EOF"\n {OPEN}\n*** Add File: a\n+x\n{CLOSE} \nEOF',
])
def test_padded_ends_crlf_lines_and_a_heredoc_wrap_are_read(wrapped):
    assert [tuple(change) for change in read_patch(wrapped)] == [("Add File", "a")]


@pytest.mark.parametrize("lines", [
    ("*** Add File: a", "x"), ("*** Add File: a", ""), ("*** Add File: a", "*** Rename File: b"), ("*** Move to: b",),
    ("*** Add File: a", "*** Move to: b"), ("*** Delete File: a", "+x"), ("*** Update File: a", "@@", "-x", "*** Move to: b"),
    ("*** Update File: a", "*** Move to: b", "*** Move to: c"), ("*** Update File: a", "@@", "x"), ("+orphan",), ("*** Add File: ",),
    ("*** Add File: a", "+x", CLOSE, "*** Add File: b", "+x"), ("*** Add File: a", "+x", "*** Environment ID: local"),
    ("*** Add File: .claude/set\ttings.json", "+x"), ("*** Add File: ok\r/../.claude/settings.json", "+x"),
])
def test_a_line_the_hosts_refuse_or_a_path_they_would_change_leaves_the_patch_unread(lines):
    assert named(OPEN, *lines, CLOSE) is None


@pytest.mark.parametrize("patch", ["", None, 7, OPEN, CLOSE, f"x\n{OPEN}\n*** Add File: a\n+x\n{CLOSE}", f"{OPEN}\n*** Add File: a\n+x"])
def test_a_patch_without_its_ends_is_unread(patch):
    assert read_patch(patch) is None


BODY = f"{OPEN}\n*** Add File: a\n+x\n{CLOSE}"


@pytest.mark.parametrize("command", [
    f"apply_patch <<'EOF'\n{BODY}\nEOF", f'applypatch <<"PATCH"\n{BODY}\nPATCH\n', f"cd sub/dir && apply_patch <<'EOF'\n{BODY}\nEOF",
    f"true; apply_patch <<'EOF'\n{BODY}\nEOF", f"apply_patch <<'EOF'\n{BODY}\nEOF\ntrue", f"apply_patch '{BODY}'",
    'apply_patch "$(cat p.txt)"', "apply_patch < p.txt", "cat p.txt | apply_patch", "bash -c 'apply_patch < p.txt'",
    "env LANG=C apply_patch < p.txt", "LANG=C apply_patch < p.txt", "x=$(apply_patch < p.txt)", "cat p.txt | xargs -0 apply_patch",
    "find . -name p.txt -exec apply_patch {} \\;", "/tmp/x/apply_patch p", "codex --codex-run-as-apply-patch p",
])
def test_a_shell_command_that_runs_apply_patch_is_told_apart(command):
    assert runs_patch(without_data_heredocs(command)), command


@pytest.mark.parametrize("command", [
    "ls", "grep -rn apply_patch src", "pytest -k apply_patch", "git commit -m 'read apply_patch whole'", "which apply_patch",
    "cat > notes.md <<'EOF'\napply_patch <<'X'\nEOF",
])
def test_a_command_that_only_mentions_apply_patch_runs_none(command):
    assert not runs_patch(without_data_heredocs(command)), command
