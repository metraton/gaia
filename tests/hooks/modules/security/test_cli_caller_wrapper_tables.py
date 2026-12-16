"""Gate 2265: a gaia write behind any program the classifier's tables read as running its argument is the call it spells; the forms are generated from those tables."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_REPO_ROOT / "hooks"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from modules.security import cli_caller_guard as guard  # noqa: E402
from modules.security import mutative_verbs as classifier  # noqa: E402
from modules.security import nested_executors  # noqa: E402

TURN = "a1b2c3d4e5f60718"
CALL = "gaia brief new x"
DATA = "echo 'gaia brief new x'"


def _wrapper_form(name: str, payload: str) -> str:
    grammar = classifier._COMMAND_WRAPPERS[name]
    head = [name, *sorted(grammar.terminators)[:1], *["1"] * grammar.positionals]
    return " ".join([*head, payload])


def _executor_forms(name: str, payload: str):
    grammar = classifier.COMMAND_EXECUTORS[name]
    hosts = ["h"] * grammar.positionals
    if grammar.trailing:
        yield " ".join([name, *hosts, payload])
    if grammar.command_option:
        yield " ".join([name, *hosts, "-c", f'"{payload}"'])


def _runner_forms(payload: str):
    for runner, subcommands in classifier._PREFIX_RUNNER_SUBCOMMANDS.items():
        for subcommand in sorted(subcommands) if subcommands else [None]:
            yield " ".join([runner, *([subcommand] if subcommand else []), payload])


def _nested_forms(payload: str):
    for name in sorted(classifier.NESTED_EXECUTOR_PROGRAMS):
        for grammar in nested_executors._GRAMMARS[name]:
            head = [name, *grammar.path, *["t"] * grammar.targets]
            if grammar.payload == nested_executors.COMMAND_OPTION:
                yield " ".join([*head, "--command", f'"{payload}"'])
            else:
                yield " ".join([*head, *([] if grammar.dashdash == "none" else ["--"]), payload])


def _reader_forms(payload: str):
    for name, grammar in classifier.READER_GRAMMARS.items():
        yield from (f'{name} {option} "{payload}"' for option in sorted(grammar.runs))
        yield from (f"{name} {option} {payload}" for option in sorted(grammar.runs_rest))


def _forms(payload: str):
    forms = [_wrapper_form(name, payload) for name in classifier._COMMAND_WRAPPERS]
    forms += [form for name in classifier.COMMAND_EXECUTORS for form in _executor_forms(name, payload)]
    return forms + list(_runner_forms(payload)) + list(_nested_forms(payload)) + list(_reader_forms(payload))


FIXTURES = {
    "argv_write.py": 'import subprocess\nsubprocess.run(["gaia", "brief", "new", "x"])\n',
    "argv_bash_c.py": 'import subprocess\nsubprocess.run(["bash", "-c", "gaia task set-status b 1 done"])\n',
    "argv_wrapper.py": ('import subprocess\nsubprocess.run(["timeout", "30", "gaia", "evidence", "add", "--brief", "b",'
                        ' "--type", "text", "--text", "t"])\n'),
    "argv_own.py": f'import subprocess\nsubprocess.run(["gaia", "brief", "new", "x", "--caller", "{TURN}"])\n',
    "w.sh": "#!/bin/bash\nset -e\nnice -n 5 gaia brief new x\n",
    "data.py": 'CMD = ["gaia", "brief", "new", "x"]\nprint("run: gaia task set-status b 1 done", CMD)\n',
    "data.sh": "#!/bin/bash\necho \"next: gaia brief new x\"\ngrep -rn 'gaia task set-status' .\n",
    "data.js": "const W = ['gaia', 'brief', 'new', 'x'];\nconsole.log(`run gaia task set-status b 1 done ${W.length}`);\n",
}

VERIFIER_READ = {
    "bare": "gaia brief new x", "other-turn": "gaia brief new x --caller affffeeeeddddcccc",
    "env": "env FOO=1 gaia brief new x", "usr-bin-env": "/usr/bin/env gaia brief new x",
    "nice": "nice -n 5 gaia brief new x", "timeout": "timeout 10 gaia brief new x", "nohup": "nohup gaia brief new x",
    "time": "time gaia brief new x", "command": "command gaia brief new x", "exec": "exec gaia brief new x",
    "setsid": "setsid gaia brief new x", "stdbuf": "stdbuf -oL gaia brief new x", "ionice": "ionice -c 3 gaia brief new x",
    "sudo": "sudo -u bob gaia brief new x", "xargs": "echo x | xargs gaia brief new",
    "find-exec": "find . -maxdepth 0 -exec gaia brief new x \\;", "watch": "watch -n 1 gaia brief new x",
    "flock": "flock /tmp/l gaia brief new x", "flock-c": "flock /tmp/l -c 'gaia brief new x'",
    "runuser": "runuser -u bob -- gaia brief new x", "su-c": "su -c 'gaia brief new x' bob",
    "bash-c": "bash -c 'gaia brief new x'", "sh-c-chain": "sh -c 'cd /tmp && gaia brief new x'",
    "bash-lc": "bash -lc 'gaia brief new x'", "env-bash-c": "env bash -c 'gaia brief new x'",
    "subshell": "(gaia brief new x)", "group": "{ gaia brief new x; }", "if": "if true; then gaia brief new x; fi",
    "subst": "echo $(gaia brief new x)", "background": "gaia brief new x &", "pipe-tail": "echo a | gaia brief new x",
    "shell-heredoc": "bash <<'EOF'\ngaia brief new x\nEOF", "entry-by-python": "python3 {REPO}/bin/gaia brief new x",
    "entry-by-path": "{REPO}/bin/gaia brief new x", "set-status": "gaia task set-status b 1 done",
    "evidence": "gaia evidence add --brief b --type text --text t", "py-argv": "python3 {FX}/argv_write.py",
    "py-argv-bash-c": "python3 {FX}/argv_bash_c.py", "py-argv-wrapper": "python3 {FX}/argv_wrapper.py",
    "py-inline-argv": "python3 -c 'import subprocess; subprocess.run([\"gaia\", \"brief\", \"new\", \"x\"])'",
    "sh-file": "bash {FX}/w.sh", "taskset": "taskset 1 gaia brief new x", "chronic": "chronic gaia brief new x",
    "unbuffer": "unbuffer gaia brief new x", "uv-run": "uv run gaia brief new x",
    "poetry-run": "poetry run gaia brief new x", "env-S": "env -S 'gaia brief new x'",
    "env-S-attached": "env -S'gaia brief new x'", "env-S-attached-double": 'env -S"gaia brief new x"',
    "env-split-string-attached": "env --split-string='gaia brief new x'",
    "timeout-env-S-attached": "timeout 5 env -S'gaia brief new x'",
    "timeout-env-S-attached-double": 'timeout 5 env -S"gaia brief new x"',
    "timeout-env-split-string-attached": "timeout 5 env --split-string='gaia task set-status b 1 done'",
}

VERIFIER_DATA = {
    "echo": "echo gaia brief new x", "printf": "printf '%s\\n' 'gaia brief new x'",
    "grep": "grep -rn 'gaia brief new x' {REPO}/tests/cli", "git-log-grep": "git -C {REPO} log --grep 'gaia brief new x' -1",
    "node-e": "node -e \"console.log('gaia brief new x')\"", "jq": "jq -n '\"gaia brief new x\"'",
    "pgrep": "pgrep -af 'gaia brief new x'", "sed-bin-cli": "sed -n 1,5p {REPO}/bin/cli/brief.py",
    "cat-heredoc-data": "cat <<'EOF'\ngaia brief new x\nEOF", "py-data": "python3 {FX}/data.py",
    "sh-data": "bash {FX}/data.sh", "node-data": "node {FX}/data.js", "own-caller": f"gaia brief new x --caller {TURN}",
    "py-argv-own": "python3 {FX}/argv_own.py", "read": "gaia brief list",
    "dry-run": "gaia worktree prune-branches --dry-run --repo /nonexistent", "help": "gaia brief new --help",
    "ghx": "ghx -C {REPO} run view 1 --repo metraton/gaia --json status",
    "rg-type": "rg -n 'gaia task set-status' -g '*.py' /nonexistent", "awk": "awk 'BEGIN { print \"gaia brief new x\" }'",
    "runuser-echo": "runuser -u bob -- echo gaia brief new x",
    "runuser-grep": "runuser -u bob -- grep -rn gaia brief new x",
    "runuser-printf": "runuser -u bob -- printf '%s ' gaia task set-status b 1 done",
}


def _refusal(command: str, cwd=None):
    allowed, reason = guard.check(command, TURN, cwd)
    if allowed and cwd is not None:
        allowed, reason = guard.check_scripts(command, TURN, cwd)
    print("VERDICT", repr(command), "free" if allowed else "refused", (reason or "")[:120])
    return None if allowed else reason


def _verifier_case(text: str, tmp_path: Path):
    for name, body in FIXTURES.items():
        (tmp_path / name).write_text(body)
    return _refusal(text.replace("{REPO}", str(_REPO_ROOT)).replace("{FX}", str(tmp_path)), str(tmp_path))


@pytest.mark.parametrize("command", _forms(CALL))
def test_a_gaia_write_behind_every_program_the_classifier_reads_as_running_its_argument_is_refused(command):
    reason = _refusal(command)
    assert reason is not None and f"gaia brief new --caller {TURN}" in reason, command


@pytest.mark.parametrize("command", _forms(DATA))
def test_data_behind_the_same_programs_stays_free(command):
    assert _refusal(command) is None, command


@pytest.mark.parametrize("name", sorted(VERIFIER_READ))
def test_the_verifier_calls_are_refused_by_name(name, tmp_path):
    assert _verifier_case(VERIFIER_READ[name], tmp_path) is not None, name


@pytest.mark.parametrize("name", sorted(VERIFIER_DATA))
def test_the_verifier_data_stays_free_by_name(name, tmp_path):
    assert _verifier_case(VERIFIER_DATA[name], tmp_path) is None, name
