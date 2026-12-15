"""The caller rule holds wherever shell grammar can start gaia, and leaves gaia as data alone."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.security import cli_caller_guard as caller_guard  # noqa: E402

TURN = "a1b2c3d4e5f60718"
W = "gaia brief new x --title T"


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


@pytest.mark.parametrize("command", [
    f"if false; then :; elif true; then {W}; else :; fi",
    f"while true; do {W}; break; done",
    f"until false; do {W}; done",
    f"case a in a) {W};; esac",
    f"case a in (a) :;; *) {W};; esac",
    f"f() {{ {W}; }}",
    f"function f {{ {W}; }}",
    "f() { gaia brief \"$@\"; }; f new x",
    f'echo "out: $({W})"',
    f"cat <(\n{W}\n)",
    f"cat <<EOF\n$({W})\nEOF",
    f"bash <<'EOF'\n{W}\nEOF",
    f"bash <<< '{W}'",
    f"arr=({W}); \"${{arr[@]}}\"",
    f"CMD='{W}'; $CMD",
    f"echo x | xargs {W}",
    f"timeout 5 {W}",
    f"env -i PATH=/bin {W}",
    f"watch -n 1 '{W}'",
    f"find . -execdir {W} \\;",
    f"coproc {W}",
    f"time -p {W}",
    f"x=1 {W}",
    f"/opt/x/bin/gaia brief new x",
    f"python3 /opt/x/bin/gaia brief new x",
    f"G=gaia; $G brief new x",
    f"(( 1 )) && {{ ( {W} ) }}",
    f"echo $(echo $(echo `{W}`))",
    "alias g=gaia\ng brief new x",
    "hash -p /opt/x/bin/gaia g; g brief new x",
])
def test_a_write_any_shell_grammar_starts_needs_the_caller(command):
    allowed, reason = caller_guard.check(command, TURN)
    assert not allowed and f"--caller {TURN}" in reason, command


@pytest.mark.parametrize("command", [
    "grep -rn gaia hooks",
    "ls ~/ws/me/gaia",
    "uv --directory /home/u/ws/me/gaia run pytest tests",
    "git -C /home/u/ws/me/gaia commit -m 'gaia brief new x: names its caller'",
    "echo gaia brief new x",
    "cat <<'EOF'\ngaia brief new x\nEOF",
    "if true; then gaia brief list; fi",
    "for b in a; do gaia worktree prune-branches --dry-run --repo /r; done",
    "f() { gaia memory search \"$1\"; }",
    "\"$PYTHON\" \"$SCRIPT\" \"$ARG\"",
    f"( gaia brief new x --caller {TURN} )",
])
def test_gaia_as_data_a_read_or_a_named_write_runs(command):
    assert caller_guard.check(command, TURN) == (True, None), command


@pytest.mark.parametrize("name, body", [
    ("w.py", "import subprocess\nsubprocess.run(\n    [\n        'gaia', 'brief',\n        'new', 'x',\n    ],\n)\n"),
    ("w.sh", "#!/bin/sh\nrun() {\n  \"$@\"\n}\nrun gaia brief new x\n"),
    ("w.js", "require('child_process').execSync(`gaia brief new ${name}`);\n"),
    ("Makefile", "w:\n\t@case 1 in 1) gaia brief new x;; esac\n"),
    ("package.json", '{"scripts": {"w": "test -d . && (gaia brief new x)"}}'),
])
def test_a_write_in_a_script_the_scan_reads_needs_the_caller(tmp_path, name, body):
    (tmp_path / name).write_text(body)
    command = {"w.py": "python3 w.py", "w.sh": "sh w.sh", "w.js": "node w.js", "Makefile": f"make -C {tmp_path} w",
               "package.json": "npm run w"}[name]
    allowed, reason = caller_guard.check_scripts(command, TURN, str(tmp_path))
    assert not allowed and "--caller" in reason, reason


def test_prose_naming_a_gaia_write_in_a_script_is_not_a_call(tmp_path):
    (tmp_path / "m.py").write_text('"""Run ``gaia install`` first."""\nprint("then re-run `gaia install`.")\n')
    (tmp_path / "m.sh").write_text("#!/bin/bash\n# `gaia install` wires it\necho \"re-run \\`gaia install\\`\"\n")
    for command in ("python3 m.py", "bash m.sh"):
        assert caller_guard.check_scripts(command, TURN, str(tmp_path)) == (True, None), command


def test_a_script_that_sources_or_runs_an_extensionless_helper_is_followed(tmp_path):
    (tmp_path / "helper").write_text(f"#!/bin/bash\n{{ {W}; }}\n")
    (tmp_path / "a.sh").write_text(f"#!/bin/bash\n. ./helper\n{tmp_path}/helper\n")
    assert not caller_guard.check_scripts("bash a.sh", TURN, str(tmp_path))[0]
