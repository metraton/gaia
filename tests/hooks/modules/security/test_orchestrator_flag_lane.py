"""The orchestrator lane is closed by default at flag level, not only at verb level.

An admitted phrase matches by prefix, so what follows it is the verb's own
argparse grammar. ``_KNOWN_SAFE_FLAGS`` lists, per admitted phrase, the options
vetted for the orchestrator; any other option is refused. The table is pinned
against the LIVE parsers in bin/cli/*.py, so a flag added to a verb tomorrow
fails here until someone either vets it or withholds it.
"""

import importlib.machinery
import importlib.util
import argparse
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "hooks"))

from modules.security import gaia_cli_only_guard as guard  # noqa: E402
from modules.security.gaia_cli_only_guard import (  # noqa: E402
    ALLOWED_PHRASES,
    _KNOWN_SAFE_FLAGS,
    _validate_known_safe_flags,
)

TRUSTED = "/trusted/node_modules/gaia/bin/gaia"

# Options argparse defines for an admitted phrase that the orchestrator must not
# carry. The first three are signed operations; the others sweep or override.
WITHHELD = {
    ("doctor",): {"--fix"},
    ("migrate", "plan"): {"--db"},
    ("migrate", "diagnose"): {"--db"},
    ("memory", "add"): {"--replace"},
    ("memory", "link"): {"--delete"},
    ("approvals", "reject"): {"--all"},
    ("approvals", "request-set"): {"--session-id"},
    ("task", "set-status"): {"--override", "--reason"},
    ("notifications", "ack"): {"--all-workspaces"},
}

BASELINES = {
    ("brief", "new"): "brief new demo --headless --title=T",
    ("brief", "edit"): "brief edit demo --headless --field=title --content=X",
    ("context", "accept"): "context accept c1",
    ("brief", "close"): "brief close demo",
    ("brief", "retire"): "brief retire demo --reason=r",
    ("brief", "set-status"): "brief set-status demo open",
    ("brief", "set-project"): "brief set-project demo proj",
    ("brief", "ac", "add"): "brief ac add demo --id=AC-1",
    ("brief", "ac", "edit"): "brief ac edit demo --id=AC-1",
    ("brief", "ac", "remove"): "brief ac remove demo --id=AC-1",
    ("brief", "decision", "add"): "brief decision add demo --text=T",
    ("plan", "set-status"): "plan set-status demo active",
    ("plan", "pause"): "plan pause demo --reason=r",
    ("plan", "resume"): "plan resume demo",
    ("plan", "change", "request"): "plan change request demo --reason=r",
    ("plan", "change", "approve"): "plan change approve demo 1",
    ("plan", "change", "withdraw"): "plan change withdraw demo 1 --reason=r",
    ("task", "gate", "reverify"): "task gate reverify demo 1 2 --reason=r",
    ("task", "set-status"): "task set-status demo 1 done",
    ("session", "resume-point", "set"): "session resume-point set --session-id=s --text=t",
    ("notifications", "ack"): "notifications ack 12",
    ("notifications", "add"): "notifications add --kind=reminder --headline=h --at=2030-01-01T10:00:00Z",
    ("notifications", "snooze"): "notifications snooze 3 --for=1h",
    ("notifications", "cancel"): "notifications cancel 3",
    ("memory", "add"): "memory add --name=x",
    ("memory", "append"): "memory append x",
    ("memory", "reclassify"): "memory reclassify x",
    ("memory", "link"): "memory link a b",
    ("approvals", "reject"): "approvals reject 5",
    ("approvals", "revoke"): "approvals revoke 5",
}

# Command lines the orchestrator identity and skills show it running today
# (agents/gaia-orchestrator.md and the skills it loads): each must keep passing.
USED_TODAY = [
    "brief ac add demo --id=AC-1 --description=d",
    "brief ac edit demo --id=AC-1 --description=d",
    "brief decision add demo --text=t --rationale=r",
    "brief edit demo --headless --field=title --content=X",
    "brief new demo --headless --title=T --status=draft",
    "brief show demo --json",
    "context accept c1 --workspace me --dry-run --json",
    "context get --section stack",
    "context get-contract --section project_identity",
    "contract view --draft-id d",
    "contract view --harness-id h",
    "doctor --workspace me",
    "doctor --channels --json --workspace /w",
    "doctor --target 5.8.0-rc.2 --json",
    "migrate plan --json",
    "evidence list --brief demo",
    "memory add --name x --type feedback --body-file - --project p",
    "memory append x --body-file -",
    "memory checkpoint --file f",
    "memory get-relevant --initiative i --sections anchor --json",
    "memory link a b --kind supersedes",
    "memory reclassify x --class thread --status closed",
    "memory reclassify --from-file f --from me --json",
    "memory link --from-file - --workspace me",
    "memory search q --scope curated",
    "memory show x --links --workspace me --json",
    "memory add --name x --body '- a bullet that starts with a dash'",
    "notifications add --kind reminder --headline h --at 2030-01-01T10:00:00Z",
    "notifications list --upcoming",
    "notifications snooze 3 --for 1h",
    "plan change request demo --reason r",
    "plan pause demo --reason r",
    "query --surface memory",
    "scan --workspace me",
    "session resume-point set --session-id s --text t",
    "session snapshot --session-id s",
    "usage show --plan 3",
    "worktree list --repo /r",
    "approvals history --status pending",
    "approvals question 1 --details",
    "--json brief show demo",
]


@pytest.fixture
def run_guard(monkeypatch):
    monkeypatch.setattr(guard, "is_trusted_gaia_binary", lambda _binary: True)

    def _run(argline: str):
        return guard.check(f"{TRUSTED} {argline}", {"session_id": "s"})

    return _run


def _baseline(phrase) -> str:
    return BASELINES.get(phrase, " ".join(phrase))


def _live_parser():
    path = ROOT / "bin" / "gaia"
    loader = importlib.machinery.SourceFileLoader("gaia_cli_entry", str(path))
    spec = importlib.util.spec_from_loader("gaia_cli_entry", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module._build_parser(module._discover_plugins())


def _leaf(parser, phrase):
    for token in phrase:
        subparsers = next(
            a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        parser = subparsers.choices[token]
    return parser


def _option_actions(leaf):
    return [
        action for action in leaf._actions
        if action.option_strings
        and not isinstance(action, (argparse._HelpAction, argparse._SubParsersAction))
    ]


def _live_options(leaf) -> set:
    return {option for action in _option_actions(leaf) for option in action.option_strings}


def _live_valueless(leaf) -> set:
    return {
        option for action in _option_actions(leaf) if action.nargs == 0
        for option in action.option_strings
    }


def _live_fixed_positionals(leaf):
    """The positional count argparse demands exactly, or None when it varies."""
    if any(isinstance(a, argparse._SubParsersAction) for a in leaf._actions):
        return None
    if any(a.nargs not in (None, 0) for a in _option_actions(leaf)):
        return None
    positionals = [a for a in leaf._actions if not a.option_strings]
    if any(a.nargs is not None for a in positionals):
        return None
    return len(positionals)


@pytest.fixture(scope="module")
def live_leaves():
    parser = _live_parser()
    return {phrase: _leaf(parser, phrase) for phrase in ALLOWED_PHRASES}


@pytest.fixture(scope="module")
def live_options(live_leaves):
    return {phrase: _live_options(leaf) for phrase, leaf in live_leaves.items()}


PHRASES = sorted(ALLOWED_PHRASES)


def test_table_covers_exactly_the_admitted_phrases() -> None:
    assert set(_KNOWN_SAFE_FLAGS) == set(ALLOWED_PHRASES)


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_table_equals_the_live_parser_minus_the_withheld(live_options, phrase) -> None:
    withheld = WITHHELD.get(phrase, set())
    assert withheld <= live_options[phrase]
    assert set(_KNOWN_SAFE_FLAGS[phrase]) == live_options[phrase] - withheld


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_valueless_table_equals_the_live_parser(live_leaves, phrase) -> None:
    live = _live_valueless(live_leaves[phrase]) & _KNOWN_SAFE_FLAGS[phrase]
    assert guard._VALUELESS_FLAGS[phrase] == live


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_fixed_positional_table_equals_the_live_parser(live_leaves, phrase) -> None:
    live = _live_fixed_positionals(live_leaves[phrase])
    assert guard._FIXED_POSITIONALS.get(phrase) == live


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_every_known_safe_flag_passes(live_leaves, live_options, phrase) -> None:
    safe = live_options[phrase] - WITHHELD.get(phrase, set())
    valueless = _live_valueless(live_leaves[phrase])
    for flag in sorted(safe):
        assert _validate_known_safe_flags(phrase + (flag,), phrase) is None, flag
        given_a_value = _validate_known_safe_flags(phrase + (f"{flag}=v",), phrase)
        assert (given_a_value is None) is (flag not in valueless), flag


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_every_known_safe_flag_passes_the_whole_guard_on_a_read_verb(
    run_guard, live_options, phrase
) -> None:
    if phrase in guard.ALLOWED_WRITE_PHRASES:
        pytest.skip("write shapes constrain which flags combine; covered by USED_TODAY")
    for flag in sorted(live_options[phrase] - WITHHELD.get(phrase, set())):
        assert run_guard(f"{_baseline(phrase)} {flag}") == (True, None), flag


@pytest.mark.parametrize("phrase", PHRASES, ids=" ".join)
def test_unknown_flag_is_refused_under_every_admitted_verb(run_guard, phrase) -> None:
    assert run_guard(_baseline(phrase)) == (True, None)
    for spelling in ("--zz-unknown", "--zz-unknown=1"):
        allowed, reason = run_guard(f"{_baseline(phrase)} {spelling}")
        assert allowed is False, spelling
        assert reason and "not approvable" in reason


@pytest.mark.parametrize("phrase,flags", sorted(WITHHELD.items()), ids=lambda v: " ".join(v) if isinstance(v, tuple) else "")
def test_withheld_flags_stay_outside_the_lane(run_guard, phrase, flags) -> None:
    for flag in sorted(flags):
        for spelling in (flag, f"{flag}=x"):
            assert run_guard(f"{_baseline(phrase)} {spelling}")[0] is False, spelling


@pytest.mark.parametrize("argline", USED_TODAY)
def test_flags_the_orchestrator_uses_today_still_pass(run_guard, argline) -> None:
    assert run_guard(argline) == (True, None)


@pytest.mark.parametrize("argline", [
    "memory add --name user_pref_x --type user --kind preference --description d --body b",
    "memory add --name user_pref_x --type user --kind preference --until 2026-12-31 "
    "--description d --body b",
    "memory add --name user_tool_ghx --type user --kind tool --binary ghx --replaces gh "
    "--description d --body b",
    "memory add --name atom_x --type atom --kind fact --project gaia --workspace me --body b",
    "memory list --kind preference",
    "memory list --type user --kind tool --json",
])
def test_the_kind_model_writes_and_reads_pass_the_lane(run_guard, argline) -> None:
    assert run_guard(argline) == (True, None)


@pytest.mark.parametrize("argline, admitted", [
    ("brief retire demo --reason 'overtaken by the app suite' --workspace me", True),
    ("brief retire demo --reason=r --json", True),
    ("brief retire demo", False),
    ("brief retire demo --reason=", False),
    ("plan set-status demo closed", False),
    ("brief set-status demo closed", False),
])
def test_the_orchestrator_retires_with_a_reason_and_never_closes_without_verify(
    run_guard, argline, admitted
) -> None:
    allowed, reason = run_guard(argline)
    assert allowed is admitted, reason
    if "set-status" in argline:
        assert "gaia brief retire demo --reason" in reason


@pytest.mark.parametrize("argline, admitted", [
    ("migrate diagnose", True),
    ("migrate diagnose --json", True),
    ("migrate backup", False),
    ("migrate apply", False),
    ("migrate apply --consent-chain v1..v2", False),
    ("migrate restore --from backup.db.gz", False),
])
def test_the_orchestrator_diagnoses_a_migration_and_writes_none(run_guard, argline, admitted) -> None:
    assert run_guard(argline)[0] is admitted


@pytest.mark.parametrize("argline", [
    "memory add --name user_pref_x --type user --kind preference --audience any --body b",
    "memory list --audience executor",
])
def test_the_retired_audience_flag_is_refused(run_guard, argline) -> None:
    assert run_guard(argline)[0] is False


@pytest.mark.parametrize(
    "argline",
    [
        "brief show demo --workspac me",
        "brief show demo -- --json",
        "brief show demo -j",
        "memory search q -l 5",
        "--zz brief show demo",
        "--workspace=me brief show demo",
    ],
)
def test_abbreviations_separators_and_foreign_leading_flags_are_refused(run_guard, argline) -> None:
    assert run_guard(argline)[0] is False
