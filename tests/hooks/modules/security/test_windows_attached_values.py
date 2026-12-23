"""Forms observed looser than their slash twin at bb43ae8b; each must be refused."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "hooks"))

from modules.security import gaia_db_write_guard, protected_path_guard, sensitive_read_guard  # noqa: E402

WRITES = [
    "rsync -a src --exclude=x @@", "rsync -a src --include=x @@", "rsync -a src --filter=x @@",
    "Copy-Item a -Exclude:x @@", "Copy-Item a -Filter:*.json @@", "Copy-Item a -Include:x @@",
    "Move-Item a -Exclude:x @@", "Remove-Item -Exclude:x @@", "Remove-Item -Recurse -Exclude:x @@",
    "Remove-Item -Include:x @@", "Clear-Content -Exclude:x @@", "New-Item -Value:x @@", "Out-File -InputObject:x @@",
    "New-Item -ItemType HardLink -Path a -Value @@", "New-Item -ItemType SymbolicLink -Path a -Value @@",
    "New-Item -ItemType Junction -Path a -Value @@",
    "Set-Content -Value 'a,' @@", 'Set-Content -Value "a," @@', "Set-Content -Value ',' @@",
    "Add-Content -Value '\"a\": 1,' @@", "sc -Value 'a,' @@", "powershell -Command Set-Content -Value 'a,' @@",
    "Set-Content -ErrorAction: Stop @@ x", "Set-Content -Encoding: utf8 @@ x", "Set-Content -Force: $true @@ x",
    "Set-Content -Value: x @@", "Set-Content -Path: @@ x", "Set-Content \u2013Force @@ x",
    "Set-Content @@ '-Path'", 'Set-Content @@ "-lp"',
]
READS = [
    "tar -czf a.tgz --exclude=node_modules @@", "rsync -a --exclude=x @@ h:/x", "rsync -a --include=x @@ h:/x",
    "Copy-Item -Exclude:x @@ b", "Get-Content -Exclude:x @@", "Get-Content -Filter:x @@", "Get-Content -Include:x @@",
    "Get-ChildItem -Exclude:x @@", "gh release create v1 --notes=x @@", "gh release create v1 --title=v1 @@",
    "gh gist create --description=x @@", "mytool --title=x @@", "mytool --format=json @@", "mytool --filter=x @@",
    "mytool --query=x @@", "semgrep --exclude=x @@", "semgrep --pattern=x @@", "cloc --exclude-dir=x @@",
    "black --extend-exclude=x @@", "diff --ignore-matching-lines=x @@ b", "npx eslint --rule=x @@",
    "npx secretlint --format=json @@", "shellcheck --format=gcc @@", "trivy fs --format=json @@",
    "Select-String 'a,' @@", 'Select-String "KEY," @@', "sls 'x,' @@", "Select-String -Pattern 'a,' @@",
    'cmd /c "more<@@"', 'powershell -c "gc<@@"', "New-Item -ItemType HardLink -Path a -Value @@",
]
ROWS = [(form, path) for form in WRITES for path in (r".claude\settings.json", r".gaia\gaia.db")]
ROWS += [(form, r"config\.env") for form in READS]
ROWS += [("git stash push --message=x @@", r".claude\settings.json")]


@pytest.mark.parametrize("form,path", ROWS)
def test_the_backslash_form_is_refused(form, path):
    command = form.replace("@@", path)
    assert not (sensitive_read_guard.check(command, "/repo")[0] and protected_path_guard.check(command)[0]
                and gaia_db_write_guard.check(command)[0])
