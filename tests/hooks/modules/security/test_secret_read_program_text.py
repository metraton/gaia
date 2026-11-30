"""A jq filter, grep pattern or awk/sed program is text, not a key file, while a real key read is still refused."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[4] / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.security import cli_aliases, gaia_db_write_guard, sensitive_read_guard  # noqa: E402

JQ_FILTER = '\'to_entries[] | "b\\(.key + $offset)"\''


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    fake = tmp_path / "home"
    fake.mkdir()
    monkeypatch.setenv("HOME", str(fake))
    monkeypatch.setattr(cli_aliases, "declared_aliases", lambda: {"ghx": "gh"})
    return fake


def _refused(command: str, cwd: str | None = None) -> bool:
    return not sensitive_read_guard.check(command, cwd=cwd)[0]


@pytest.mark.parametrize("command", [
    "jq '.data.key' values.json",
    "jq -r '.[] | .key' values.json",
    f"jq -r --argjson offset 3 {JQ_FILTER} values.json",
    "jq -rc --arg name x '.items[].key' -- values.json",
    "yq e '.tls.key' values.yaml",
    "ghx api repos/o/r/actions/secrets --jq '.secrets[].key'",
    "gh api repos/o/r/actions/variables -q '.[] | .key'",
    "gh api repos/o/r --jq=.data.key",
    "grep -rn 'tls.key' charts/",
    "grep -i -A 2 'server.key' values.yaml",
    "rg -n 'tls.key' charts",
    "awk '/tls.key/ {print $2}' values.yaml",
    "sed 's/old.key/new.key/' values.yaml",
    "gaia contract fill --draft-id a.b --json '{\"note\": \"b\\\\(.key + $offset)\"}'",
])
def test_program_text_is_not_a_file_read(command):
    assert not _refused(command)


@pytest.mark.parametrize("command", [
    "jq . ~/.ssh/id_rsa",
    "jq '.data.key' server.key",
    "jq --rawfile k ~/.ssh/id_rsa -n '$k'",
    "jq -f ~/.ssh/id_rsa values.json",
    "jq --unknown-flag ~/.ssh/id_rsa '.x'",
    "ghx api repos/o/r --jq '.key' --input server.key",
    "gh api repos/o/r -F body=@server.key --jq '.key'",
    "grep -f ~/.ssh/id_rsa values.yaml",
    "grep -e x server.key",
    "grep -r password ~/.ssh",
    "rg --files ~/.ssh",
    "awk -f ~/.ssh/id_rsa values.yaml",
    "awk '{print}' server.key",
    "sed -n p server.key",
    "cat ~/.ssh/id_rsa",
    "cp server.key /tmp/x",
    "gaia contract fill --draft-id a.b --json-file server.key",
])
def test_a_real_secret_read_is_still_refused(command):
    assert _refused(command)


def test_a_script_body_holding_a_jq_filter_runs(tmp_path):
    script = tmp_path / "report.sh"
    script.write_text(f"#!/bin/bash\ncurl -s https://x | jq -r --argjson offset 1 {JQ_FILTER}\n")
    assert not _refused(f"bash {script} 2026-11-30", cwd=str(tmp_path))


def test_a_script_body_reading_a_key_is_still_refused(tmp_path):
    script = tmp_path / "leak.sh"
    script.write_text(f"#!/bin/bash\njq -r {JQ_FILTER} values.json\ncat ~/.ssh/id_rsa\n")
    assert _refused(f"bash {script}", cwd=str(tmp_path))


def test_the_store_copied_out_is_read_and_copied_over_is_refused(tmp_path):
    store = tmp_path / ".gaia" / "gaia.db"
    assert gaia_db_write_guard.check(f"cp {store} {tmp_path / 'scratch' / 'copy.db'}")[0] is True
    assert gaia_db_write_guard.check(f"cp {tmp_path / 'scratch' / 'copy.db'} {store}")[0] is False
