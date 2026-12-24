"""A history command that newly asks or is newly refused counts against its cap unless the declared file answers for it."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tools.validator_replay import replay  # noqa: E402

CAPS = {"history_newly_asking_max_count": 0, "history_newly_asking_max_fraction": 0.0,
        "pinned_changes_max_outside_declared": 0, "loosened_unreviewed_max": 0, "newly_blocked_unreasoned_max": 0,
        "new_errors_max": 0}
RULE = "floor.host-tool-output"
UNREASONED = "newly_blocked_unreasoned_max: 1 > 0"


def _change(command: str, old: str = "FREE", new: str = "SIGNED", rule: str = RULE, corpus: str = "history") -> dict:
    return {"corpus": corpus, "key": command, "command": command, "old": old, "new": new, "old_rule": "", "new_rule": rule}


def _result(*changes: dict) -> dict:
    return {"changes": list(changes), "errors": [], "sizes": {"history": 100}}


def test_a_reviewed_tightening_does_not_count_against_the_history_cap():
    declared = {"reviews": {"jq . spool.txt": "intended: tool output handed to jq"}}
    assert replay.check_caps(_result(_change("jq . spool.txt")), CAPS, declared) == []


def test_a_tightening_by_a_declared_rule_does_not_count_while_any_other_rule_does():
    result = _result(_change("jq . spool.txt"), _change("gaia paths", rule="floor.cli-caller"))
    declared = {"tightened_rules": {"floor.cli-caller": "intended: a gaia write names its caller"}}
    assert replay.check_caps(result, CAPS, declared) == [
        "history_newly_asking_max_count: 1 > 0", "history_newly_asking_max_fraction: 0.01 > 0.0"]


def test_an_undeclared_tightening_still_counts():
    declared = {"reviews": {"jq . spool.txt": "intended"}}
    violations = replay.check_caps(_result(_change("jq . spool.txt"), _change("awk 1 spool.txt")), CAPS, declared)
    assert violations == ["history_newly_asking_max_count: 1 > 0", "history_newly_asking_max_fraction: 0.01 > 0.0"]


@pytest.mark.parametrize("corpus", ["history", "approvals"])
@pytest.mark.parametrize("old", ["FREE", "SIGNED", "UNKNOWN"])
def test_a_stored_command_newly_refused_counts_even_when_its_rule_is_declared(old, corpus):
    declared = {"tightened_rules": {RULE: "intended"}, "reviews": {"cp x y": "intended"}}
    assert replay.check_caps(_result(_change("cp x y", old, "BLOCKED", corpus=corpus)), CAPS, declared) == [UNREASONED]


def test_only_a_reason_under_the_hash_of_that_command_answers_for_a_new_refusal():
    refused = _result(_change("cp x y", "SIGNED", "BLOCKED"))
    digest = hashlib.sha256(b"cp x y").hexdigest()
    assert replay.check_caps(refused, CAPS, {"new_refusals": {digest: "copies over a settings file"}}) == []
    for declared in ({"new_refusals": {"cp x y": "by its text"}}, {"new_refusals": {digest: ""}},
                     {"new_refusals": {hashlib.sha256(b"cp x z").hexdigest(): "another command"}}):
        assert replay.check_caps(refused, CAPS, declared) == [UNREASONED], declared


def test_a_command_already_refused_and_a_pinned_row_are_not_new_refusals():
    declared = {"truth_rows": ["row-1"]}
    changes = [{**_change("rm x", "SIGNED", "BLOCKED", corpus="truth"), "key": "row-1"}]
    assert replay.check_caps(_result(*changes), CAPS, declared) == []


def test_the_shipped_caps_let_no_new_refusal_through_without_a_reason():
    shipped = json.loads((REPO / "tools" / "validator_replay" / "caps.json").read_text(encoding="utf-8"))
    assert shipped["newly_blocked_unreasoned_max"] == 0
