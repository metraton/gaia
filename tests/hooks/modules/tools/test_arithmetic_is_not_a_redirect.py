"""A `>` or `<` inside `(( ))` or `$(( ))` is arithmetic, and a redirect beside it is still one."""

import subprocess
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).parent.parent.parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS_DIR))


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def _validate(command, cwd):
    from modules.tools.bash_validator import BashValidator

    return BashValidator().validate(
        command, is_subagent=True, session_id="t", agent_type="developer", cwd=str(cwd),
    )


@pytest.mark.parametrize("command", [
    "(( x > 0 ))",
    "(( a < b ))",
    "(( n >= 3 )) && echo big",
    "x=5; (( x >> 1 ))",
    "echo $(( x > 0 ))",
    "echo $(( 1 << 2 ))",
    "if (( count > 10 )); then echo many; fi",
])
def test_a_comparison_or_shift_in_arithmetic_runs_free(repo, command):
    result = _validate(command, repo)
    assert result.allowed, (result.rule, result.reason)


@pytest.mark.parametrize("command", [
    "(( x > 0 )) && echo yes > out.txt",
    "(( x > 0 )) > out.txt",
    "echo $(( x > 0 )) > out.txt",
    "echo $(( 1 << 2 )) >> out.txt",
    "( echo hi > out.txt )",
    "( (echo hi) > out.txt )",
    "((echo hi) > out.txt)",
    "echo $(( $(echo 1 > out.txt) + 1 ))",
    "(( `echo 1 > out.txt` ))",
])
def test_a_redirect_beside_arithmetic_is_still_refused(repo, command):
    result = _validate(command, repo)
    assert not result.allowed
    assert result.rule == "floor.shell-write"
    assert str(repo / "out.txt") in result.reason


def test_a_comparison_on_a_subscript_holding_a_substitution_keeps_evals_verdict(repo):
    result = _validate("x='a[$(id)]'; (( x > 1 ))", repo)
    assert not result.allowed
    assert result.rule == "floor.indirect-execution"
