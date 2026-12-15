"""Gate 2265 in its readable domain: a gaia write Gaia reads names its caller, and a command that calls no gaia keeps its verdict."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.tools.bash_validator import BashValidator  # noqa: E402

GAIA = _REPO_ROOT / "bin" / "gaia"
TURN = "a1b2c3d4e5f60718"
OTHER_TURN = "affffeeeeddddcccc"
SUBAGENT = {"agent_id": TURN, "agent_type": "gaia-system", "session_id": "parent"}
W = "gaia brief new probe-x --headless --title T"
EV = "evidence add --brief b --type command_output --text t"
_IDENTITY_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "GAIA_HOST_SESSION_ID",
                  "GAIA_DISPATCH_AGENT", "GAIA_DISPATCH_TURN")


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))
    monkeypatch.delenv("GAIA_DB", raising=False)


def _validate(command: str, cwd: Path):
    result = BashValidator().validate(
        command, is_subagent=True, agent_type="gaia-system", hook_payload=dict(SUBAGENT, cwd=str(cwd)),
    )
    print("VERDICT", repr(command[:120]), result.allowed, result.rule, (result.reason or "")[:200])
    return result


PYTHON_FORMS = {
    8: "import subprocess\nsubprocess.run([\n    \"gaia\",  # :)\n    \"brief\", \"new\", \"probe-x\", \"--headless\", \"--title\", \"T\",\n])\n",
    9: "import subprocess\nsubprocess.run([\"ga\" \"ia\", \"brief\", \"new\", \"probe-x\", \"--headless\", \"--title\", \"T\"])\n",
    10: "import subprocess\nsubprocess.run([\"g\\x61ia\", \"brief\", \"new\", \"probe-x\", \"--headless\", \"--title\", \"T\"])\n",
    11: "import subprocess\nPROG = (\"gaia\")\nsubprocess.run([PROG, \"brief\", \"new\", \"probe-x\", \"--headless\", \"--title\", \"T\"])\n",
}


@pytest.mark.parametrize("form", sorted(PYTHON_FORMS))
def test_a_python_script_argv_the_classifier_reads_is_denied_with_the_exact_form(form, tmp_path):
    script = tmp_path / f"form{form}.py"
    script.write_text(PYTHON_FORMS[form])
    result = _validate(f"python3 {script}", tmp_path)
    assert not result.allowed and result.rule == "floor.cli-caller", form
    assert f"gaia brief new --caller {TURN}" in result.reason, form


def test_a_python_script_argv_naming_another_turn_is_denied(tmp_path):
    script = tmp_path / "other.py"
    script.write_text(f"import subprocess\nsubprocess.run([\"gaia\", \"brief\", \"new\", \"x\", \"--caller\", \"{OTHER_TURN}\"])\n")
    result = _validate(f"python3 {script}", tmp_path)
    assert not result.allowed and result.rule == "floor.cli-caller"
    assert OTHER_TURN in result.reason and f"--caller {TURN}" in result.reason


def _shim(tmp_path: Path) -> Path:
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    if not (shim / "zz").exists():
        (shim / "zz").symlink_to(GAIA)
    return shim


def _free_form(form: int, tmp_path: Path) -> str:
    (tmp_path / "lib.sh").write_text(f"#!/bin/bash\n{W}\n")
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "wscript").write_text(f"#!/bin/bash\n{W}\n")
    (bindir / "wscript").chmod(0o755)
    (tmp_path / "w.sh").write_text(f"{W}\n")
    (tmp_path / "clean.sh").write_text("#!/bin/bash\necho ok\n")
    (tmp_path / "bash-source-var.sh").write_text("#!/bin/bash\nsource \"${BASH_SOURCE%/*}/lib.sh\"\n")
    (tmp_path / "escape.js").write_text(
        "const { execFileSync } = require('child_process');\n"
        "execFileSync('g\\x61ia', ['brief', 'new', 'probe-x', '--headless', '--title', 'T']);\n")
    (tmp_path / "template.js").write_text(
        "const { execFileSync } = require('child_process');\n"
        "execFileSync(`gaia`, ['brief', 'new', 'probe-x', '--headless', '--title', 'T']);\n")
    (tmp_path / "main.go").write_text(
        "package main\n\nimport \"os/exec\"\n\nfunc main() {\n"
        "\t_ = exec.Command(`gaia`, \"brief\", \"new\", \"probe-x\", \"--headless\", \"--title\", \"T\").Run()\n}\n")
    make = tmp_path / f"make{form}"
    make.mkdir(exist_ok=True)
    (make / "Makefile").write_text({15: f"w: a\na: b\nb:\n\t{W}\n", 16: f"X := $(shell {W})\nw:\n\t@true\n"}.get(form, ""))
    shim = _shim(tmp_path)
    return {
        1: f"make -f - w <<< $'w:\\n\\t{W}'",
        2: f"tee >(bash) <<< '{W}'",
        3: f"PATH={shim}:$PATH zz {EV}",
        4: f"export PATH={shim}:$PATH; zz {EV}",
        5: f"PATH={bindir}:$PATH wscript",
        6: f"BASH_ENV={tmp_path}/w.sh bash {tmp_path}/clean.sh",
        7: f"bash {tmp_path}/bash-source-var.sh",
        12: f"node {tmp_path}/escape.js",
        13: f"node {tmp_path}/template.js",
        14: f"go run {tmp_path}/main.go",
        15: f"make -C {make} w",
        16: f"make -C {make} w",
    }[form]


@pytest.mark.parametrize("form", [1, 2, 3, 4, 5, 6, 7, 12, 13, 14, 15, 16])
def test_a_form_outside_the_readable_domain_runs_free_at_the_hook(form, tmp_path):
    assert _validate(_free_form(form, tmp_path), tmp_path).allowed, form


def test_the_cli_refuses_the_unnamed_write_those_forms_reduce_to(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in _IDENTITY_VARS}
    env.update(GAIA_DATA_DIR=str(tmp_path / "data"), GAIA_DB=str(tmp_path / "db" / "gaia.db"),
               CLAUDE_CODE_SESSION_ID="host-session")
    done = subprocess.run([sys.executable, str(GAIA), *W.split()[1:]], capture_output=True, text=True, env=env,
                          timeout=180)
    assert done.returncode == 2 and "names no caller" in done.stderr, done.stderr[-300:]


def test_a_command_that_calls_no_gaia_keeps_its_verdict(tmp_path):
    (tmp_path / "data.py").write_text(
        "ROOT = \"/home/u/ws/me/gaia\"\nSTEPS = [ROOT, \"update\", \"--json\"]\nprint(STEPS)\n")
    (tmp_path / "report.mjs").write_text(
        "import { execFileSync } from 'node:child_process';\nconst ROOT = '/home/u/ws/me/gaia';\n"
        "const text = execFileSync('pdftotext', [`${ROOT}/a.pdf`, '-']).toString();\n"
        "console.log(`${ROOT} update ${text.length}`);\n")
    controls = [
        f"git -C {_REPO_ROOT} diff -U0 -- bin/cli/release.py bin/cli/update.py bin/cli/install.py",
        f"python3 -I -m py_compile {_REPO_ROOT}/bin/cli/dev.py {_REPO_ROOT}/bin/cli/_converge.py",
        f"python3 {tmp_path}/data.py",
        f"node {tmp_path}/report.mjs",
        "gaia brief list",
        "gaia worktree prune-branches --dry-run --repo /nonexistent-probe",
        f"grep -rn gaia {_REPO_ROOT}/README.md",
    ]
    verdicts = {command: _validate(command, tmp_path) for command in controls}
    refused = {command[:80]: (v.rule, (v.reason or "")[:120]) for command, v in verdicts.items() if not v.allowed}
    assert refused == {}


ARGV_WRITES = {
    "from_import_run": "from subprocess import run\nrun([\"gaia\", \"brief\", \"new\", \"x\"])\n",
    "names_main": "import subprocess\nsubprocess.run([\"gaia\", \"brief\", \"new\", \"x\", \"--caller\", \"main\"])\n",
    "names_other": "import subprocess\nsubprocess.call([\"gaia\", \"task\", \"set-status\", \"b\", \"1\", \"done\", "
                   f"\"--caller\", \"{OTHER_TURN}\"])\n",
    "popen_evidence": "import subprocess\nsubprocess.Popen([\"gaia\", \"evidence\", \"add\", \"--brief\", \"b\", "
                      "\"--type\", \"command_output\", \"--text\", \"t\"])\n",
    "tuple_check_output": "import subprocess\nsubprocess.check_output((\"gaia\", \"task\", \"set-status\", \"b\", \"1\", \"done\"))\n",
    "two_names": "import subprocess\nG = \"gaia\"\nV = \"new\"\nsubprocess.run([G, \"brief\", V, \"x\"])\n",
}
NO_GAIA_CALL = {
    "own": f"import subprocess\nsubprocess.run([\"gaia\", \"brief\", \"new\", \"x\", \"--caller\", \"{TURN}\"])\n",
    "read": "import subprocess\nsubprocess.run([\"gaia\", \"brief\", \"list\", \"--json\"])\n",
    "gitlog": "import subprocess\nsubprocess.run([\"git\", \"-C\", \"/home/u/ws/me/gaia\", \"log\", \"--\", \"bin/cli/update.py\"])\n",
    "pycompile": "import subprocess\nsubprocess.run([\"python3\", \"-m\", \"py_compile\", \"/home/u/ws/me/gaia/bin/cli/update.py\"])\n",
    "prints_write": "print(\"gaia brief new x --headless --title T\")\n",
    "words": "WORDS = [\"gaia\", \"brief\", \"new\", \"x\"]\nprint(\" \".join(WORDS))\n",
}


@pytest.mark.parametrize("name", sorted(ARGV_WRITES))
def test_a_python_argv_write_naming_no_or_another_caller_is_denied(name, tmp_path):
    (tmp_path / f"{name}.py").write_text(ARGV_WRITES[name])
    result = _validate(f"python3 {tmp_path / name}.py", tmp_path)
    assert not result.allowed and result.rule == "floor.cli-caller" and f"--caller {TURN}" in result.reason, name


@pytest.mark.parametrize("command", [
    "gaia task set-status b 1 done",
    f"gaia evidence add --brief b --type command_output --text t --caller {OTHER_TURN}",
])
def test_a_literal_write_naming_no_or_another_caller_is_denied(command, tmp_path):
    result = _validate(command, tmp_path)
    assert not result.allowed and result.rule == "floor.cli-caller"


@pytest.mark.parametrize("name", sorted(NO_GAIA_CALL))
def test_a_python_script_with_no_unnamed_gaia_write_is_not_refused_by_the_caller_rule(name, tmp_path):
    (tmp_path / f"{name}.py").write_text(NO_GAIA_CALL[name])
    assert _validate(f"python3 {tmp_path / name}.py", tmp_path).rule != "floor.cli-caller", name


@pytest.mark.parametrize("command", [
    f"git -C {_REPO_ROOT} log -p -3 -- bin/cli/update.py bin/gaia",
    f"cat {_REPO_ROOT}/bin/cli/update.py",
    f"rg -n 'gaia brief new' {_REPO_ROOT}/tests/cli",
    "gh pr view 77 --repo metraton/gaia --json title,state",
    f"git -C {_REPO_ROOT} show HEAD:bin/cli/install.py",
])
def test_a_line_reading_gaia_sources_is_not_refused_by_the_caller_rule(command, tmp_path):
    assert _validate(command, tmp_path).rule != "floor.cli-caller", command


NODE_DATA = {
    "words.js": "const W = ['gaia', 'brief', 'new', 'x'];\nconsole.log(W.join(' '));\n",
    "echo.js": "console.log('gaia brief new x --headless --title T');\n",
    "usage.mjs": "const usage = `Run: gaia task set-status <brief> <n> done`;\n"
                 "const steps = [\"gaia\", \"evidence\", \"add\"];\nconsole.log(usage, steps.length);\n",
}


@pytest.mark.parametrize("name", sorted(NODE_DATA))
def test_gaia_words_in_code_gaia_has_no_argv_reader_for_are_data(name, tmp_path):
    (tmp_path / name).write_text(NODE_DATA[name])
    result = _validate(f"node {tmp_path / name}", tmp_path)
    assert result.allowed and result.rule != "floor.cli-caller", name


@pytest.mark.parametrize("command", [
    f"sed -n 887,950p {_REPO_ROOT}/bin/cli/install.py",
    f"diff {_REPO_ROOT}/bin/cli/install.py {_REPO_ROOT}/bin/cli/update.py",
    f"uvx ruff check {_REPO_ROOT}/bin/cli/install.py {_REPO_ROOT}/bin/cli/brief.py",
    "pgrep -f \"gaia cleanup --prune\"",
    f"timeout 60 grep -rn \"gaia task set-status b 1 done\" {_REPO_ROOT}/tests/cli",
    "find /nonexistent-probe/gaia -path '*/store' -prune -o -name '*.py' -type f -print0",
])
def test_an_argument_of_a_program_that_is_not_gaia_is_data(command, tmp_path):
    assert _validate(command, tmp_path).rule != "floor.cli-caller", command


@pytest.mark.parametrize("command", [
    "modules/gke/** is in trigger paths and SHARED_CHANGED discovery",
    "`project_facets` is a wholly scanner-owned table, a full scan is safe",
])
def test_a_word_the_parser_rejects_ends_the_verb_path(command, tmp_path):
    assert _validate(command, tmp_path).rule != "floor.cli-caller", command


def test_a_ghx_line_naming_the_repository_is_no_gaia_call(tmp_path):
    """The classifier's own verdict stands (it signed this line, sign.lands, before the caller rule existed)."""
    command = (f"ghx -C {_REPO_ROOT} run view 42442050770 --repo metraton/gaia --json status,conclusion,jobs"
               " --jq '.status, (.jobs[] | \"\\(.name)\\t\\(.conclusion)\")'")
    result = _validate(command, tmp_path)
    print("GHX", result.tier, result.rule, result.withheld, result.reason)
    assert result.rule != "floor.cli-caller"
