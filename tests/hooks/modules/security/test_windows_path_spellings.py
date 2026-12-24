"""Every Windows spelling of a guarded path gets the verdict of its POSIX twin.

Windows opens one file under many spellings: a Git Bash drive (``/c/...``),
backslashes, any letter case, an alternate data stream, trailing dots and
spaces, a long-path or local admin-share prefix and an 8.3 short name. Each
probe here is Windows-shaped input judged on Linux, and asserts that the
spelling and its canonical twin are both refused, or both free. The home is
a Windows profile so Git Bash paths under it reach the home entries; it is
set in USERPROFILE as well as HOME because Python on Windows expands ``~``
from USERPROFILE alone.
"""

from __future__ import annotations

import ntpath
import sys
import time
from itertools import product
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[4] / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.security import gaia_db_write_guard, protected_path_guard  # noqa: E402
from modules.security import sensitive_read_guard  # noqa: E402
from modules.security.protected_paths import is_protected_hook_path  # noqa: E402
from modules.security.sensitive_paths import is_account_path  # noqa: E402


@pytest.fixture(autouse=True)
def windows_home(monkeypatch):
    monkeypatch.setenv("HOME", "C:/Users/x")
    monkeypatch.setenv("USERPROFILE", "C:/Users/x")


def bash_read_refused(command: str) -> bool:
    return not sensitive_read_guard.check(command, "/repo")[0]


def read_tool_refused(path: str) -> bool:
    return sensitive_read_guard.check_file_tool("Read", {"file_path": path}, "/repo") is not None


SECRET_SPELLINGS = [
    ("/repo/.ENV", "/repo/.env"),
    ("/repo/.Env.local", "/repo/.env.local"),
    ("/work/ID_RSA", "/work/id_rsa"),
    ("/work/ID_ED25519", "/work/id_ed25519"),
    ("/srv/u/.SSH/config", "/srv/u/.ssh/config"),
    ("/repo/.env::$DATA", "/repo/.env"),
    ("/repo/.env.", "/repo/.env"),
    ("C:/repo/.env. ", "/repo/.env"),
    (r"\\?\C:\repo\.env", "/repo/.env"),
    (r"\\localhost\C$\repo\.env", "/repo/.env"),
    (r"\\127.0.0.1\c$\repo\.env", "/repo/.env"),
    (r"C:\Users\x\SSH~1\config", "/srv/u/.ssh/config"),
    (r"C:\Users\x\.ssh\ID_ED2~1", "/srv/u/.ssh/id_ed25519"),
    ("/srv/u/ENV~1", "/repo/.env"),
    ("/c/Users/x/.config/gh/hosts.yml", "~/.config/gh/hosts.yml"),
    ("/c/Users/x/.ssh/id_rsa", "~/.ssh/id_rsa"),
    (r"C:\Users\x\AppData\Roaming\GitHub CLI\hosts.yml", "~/.config/gh/hosts.yml"),
    (r"%APPDATA%\gcloud\credentials.db", "~/.config/gcloud/credentials.db"),
    ("$env:APPDATA/gnupg/pubring.kbx", "~/.gnupg/pubring.kbx"),
]


@pytest.mark.parametrize("spelling,twin", SECRET_SPELLINGS)
def test_read_tool_refuses_each_spelling_like_its_twin(spelling, twin):
    assert read_tool_refused(spelling) == read_tool_refused(twin) is True


@pytest.mark.parametrize("spelling,twin", SECRET_SPELLINGS)
def test_bash_refuses_each_spelling_like_its_twin(spelling, twin):
    assert bash_read_refused(f"cat '{spelling}'") == bash_read_refused(f"cat '{twin}'") is True


@pytest.mark.parametrize("command", [
    "type .env", "gc .env", "Get-Content -Path .env", "findstr /i token .env",
    "certutil -encode .env out.b64", "TYPE.EXE .env", "Select-String token .env",
    "cmd /c type .env", 'powershell -Command "Get-Content .env"',
])
def test_windows_readers_are_refused_like_cat(command):
    assert bash_read_refused(command) == bash_read_refused("cat .env") is True


@pytest.mark.parametrize("command", [
    "type README.md", "Get-Content -Path src/app.py", "findstr TODO src/main.py",
    "certutil -hashfile setup.exe SHA256", "type .env.example", "gci C:/repo/src",
    "cat /c/Users/x/projects/app/README.md",
])
def test_ordinary_windows_reads_stay_free(command):
    assert bash_read_refused(command) is False


@pytest.mark.parametrize("path", [
    r"C:\repo\.env.example", r"C:\repo\src\app.py", r"C:\PROGRA~1\Git\etc\gitconfig",
    "/c/Users/x/projects/notes.md",
    r"C:\Users\x\Documents\PowerShell\Microsoft.PowerShell_profile.ps1",
])
def test_ordinary_windows_read_tool_paths_stay_free(path):
    assert read_tool_refused(path) is False


@pytest.mark.parametrize("spelling,twin", [
    (r"C:\Users\x\Documents\PowerShell\Microsoft.PowerShell_profile.ps1", "~/.bashrc"),
    (r"%USERPROFILE%\Documents\WindowsPowerShell\profile.ps1", "~/.bashrc"),
    (r"C:\Users\x\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\run.lnk",
     "~/.profile"),
    ("/c/Users/x/.SSH/authorized_keys", "~/.ssh/authorized_keys"),
    (r"%APPDATA%\GitHub CLI\hosts.yml", "~/.config/gh/hosts.yml"),
])
def test_windows_account_paths_ask_a_signature_like_their_twin(spelling, twin):
    assert is_account_path(spelling) == is_account_path(twin) is True


@pytest.mark.parametrize("command,twin", [
    ("cp.exe x .CLAUDE/hooks/pre_tool_use.py", "cp x .claude/hooks/pre_tool_use.py"),
    ("Copy-Item x .claude/Settings.json", "cp x .claude/settings.json"),
    (r"Copy-Item -Path x -Destination 'C:\repo\.claude\hooks\a.py'", "cp x .claude/hooks/a.py"),
    ("cp x '.claude/settings.json::$DATA'", "cp x .claude/settings.json"),
    ("cp x '.claude/settings.json.'", "cp x .claude/settings.json"),
    (r"cp x 'C:\repo\CLAUDE~1\settings.json'", "cp x .claude/settings.json"),
    (r"cp x '\\?\C:\repo\.claude\hooks\a.py'", "cp x .claude/hooks/a.py"),
])
def test_bash_protected_writes_are_refused_like_their_twin(command, twin):
    assert protected_path_guard.check(command)[0] == protected_path_guard.check(twin)[0] is False


@pytest.mark.parametrize("spelling", [
    r"C:\repo\.CLAUDE\hooks\x.py", "/repo/.claude/Settings.JSON",
    "/repo/.claude/settings.json::$DATA", "/repo/.claude/hooks/x.py. ",
])
def test_write_tool_protects_each_spelling_like_its_twin(spelling):
    assert is_protected_hook_path(spelling) == is_protected_hook_path("/repo/.claude/hooks/x.py") is True


@pytest.mark.parametrize("command", ["cp x C:/repo/docs/a.md", "Copy-Item a b"])
def test_ordinary_windows_copies_stay_free_of_the_protected_guard(command):
    assert protected_path_guard.check(command)[0] is True


@pytest.mark.parametrize("path", [r"C:\repo\.claude\hooks\README.md", r"C:\repo\src\hooks\x.py"])
def test_unprotected_windows_paths_stay_writable(path):
    assert is_protected_hook_path(path) is False


@pytest.mark.parametrize("command,twin", [
    ("cp x /srv/.gaia/GAIA.DB", "cp x /srv/.gaia/gaia.db"),
    (r"cp.exe x 'C:\Users\x\.gaia\gaia.db'", "cp x /srv/.gaia/gaia.db"),
    (r"Copy-Item x '\\?\C:\Users\x\.gaia\gaia.db::$DATA'", "cp x /srv/.gaia/gaia.db"),
    ("tee GAIA.DB", "tee gaia.db"),
    ("Set-Content -Path /c/Users/x/.gaia/Gaia.Db -Value x", "truncate -s 0 /srv/.gaia/gaia.db"),
])
def test_db_writes_are_refused_like_their_twin(command, twin):
    assert gaia_db_write_guard.check(command)[0] == gaia_db_write_guard.check(twin)[0] is False


@pytest.mark.parametrize("command", [
    "cp /srv/.gaia/GAIA.DB /tmp/backup.db", "Copy-Item C:/Users/x/.gaia/gaia.db C:/tmp/b.db",
])
def test_db_reads_stay_free(command):
    assert gaia_db_write_guard.check(command)[0] is True


STORE = r"C:\Users\x\.gaia\gaia.db"
STORE_TWIN = "cp x /srv/.gaia/gaia.db"


def db_refused(command: str) -> bool:
    return not gaia_db_write_guard.check(command)[0]


@pytest.mark.parametrize("command", [
    rf"cp x {STORE}",
    rf'cp x "{STORE}"',
    r"cp x c:\users\x\.gaia\GAIA.DB",
    "cp x C:/Users/x/.gaia/gaia.db",
    *(rf"{writer} x {STORE}" for writer in ("mv", "Copy-Item", "copy", "xcopy", "Move-Item", "rsync")),
    rf"tee {STORE}", rf"dd if=x of={STORE}", rf"Set-Content -Path {STORE} -Value x",
    rf"Out-File {STORE}", rf"truncate -s 0 {STORE}",
    rf"echo x > {STORE}",
    rf"cp x {STORE}-wal",
])
def test_unquoted_windows_store_writes_are_refused_like_their_twin(command):
    assert db_refused(command) == db_refused(STORE_TWIN) is True


def test_sqlite3_on_an_unquoted_windows_store_is_refused_as_the_store():
    allowed, reason = gaia_db_write_guard.check(rf"sqlite3 {STORE} .tables")
    assert allowed is False
    assert reason == gaia_db_write_guard.STORE_REJECTION_MESSAGE and "gaia context query" in reason


def test_the_validator_refuses_an_unquoted_windows_store_copy_with_a_floor_rule():
    from modules.tools.bash_validator import BashValidator

    result = BashValidator().validate(rf"cp x {STORE}", is_subagent=True, session_id="t", agent_type="gaia-system")
    assert result.allowed is False
    assert result.rule.startswith("floor.") and result.approval_id is None


@pytest.mark.parametrize("command", [r"cp x C:\repo\.claude\settings.json", r"Copy-Item x C:\repo\.claude\hooks\a.py"])
def test_unquoted_windows_protected_writes_are_refused_like_their_twin(command):
    assert protected_path_guard.check(command)[0] == protected_path_guard.check("cp x .claude/settings.json")[0] is False


@pytest.mark.parametrize("command,twin", [
    (r"cat C:\Users\x\.ssh\id_rsa", r"cat 'C:\Users\x\.ssh\id_rsa'"),
    (r"type C:\Users\x\.ssh\id_ed25519", r"type 'C:\Users\x\.ssh\id_ed25519'"),
])
def test_unquoted_windows_secret_reads_are_refused_like_their_twin(command, twin):
    assert bash_read_refused(command) == bash_read_refused(twin) is True


def test_the_store_as_an_unquoted_windows_copy_source_stays_free():
    assert db_refused(rf"cp {STORE} C:\tmp\b.db") is False


@pytest.mark.parametrize("command", [r"cp x C:\repo\docs\a.md", r"type C:\repo\README.md"])
def test_ordinary_unquoted_windows_commands_pass_every_path_guard(command):
    assert not db_refused(command)
    assert protected_path_guard.check(command)[0] is True
    assert not bash_read_refused(command)


@pytest.mark.parametrize("command", [
    r"Select-String -Pattern process\.env app.js",
    r"Select-String process\.env src\app.js",
    r"findstr process\.env app.js",
    r"findstr /c:process\.env app.js",
    r"Get-Content app.js | Select-String process\.env",
    r"Get-ChildItem -Recurse src | Select-String process\.env",
    r"sls process\.env app.js",
    r"type app.js | findstr process\.env",
    r"find . -name '*.js' -exec grep -l process\.env {} +",
    r"xargs grep process\.env",
    r"gh pr create --title read\ process\.env --body x",
    r"Select-String \.gaia\b notes.md",
    r"sed -n s/\.env\b/x/p notes.md",
    r"grep -rn \.claude\b src",
    r'grep -n "\\.env" app.js',
    r"grep -rnE '\\.env\b' src",
    r'rg "\\.ssh\\b" notes.md',
    r'Select-String -Pattern "\\.gaia\\gaia\.db" notes.md',
    r'sed -i "s/a:\\.env/b/" notes.md',
    r'printf "%s\\n" .envrc-notes',
    r'echo ~\.ssh-notes',
])
def test_a_backslash_that_names_no_windows_path_keeps_its_free_verdict(command):
    assert not db_refused(command)
    assert protected_path_guard.check(command)[0] is True
    assert not bash_read_refused(command)


@pytest.mark.parametrize("command", [
    r"""gaia contract fill --draft-id x.y --json '{"key_outputs": ["regex ^current-context:[ \\t]*[\"\\x27]? reads ~/.kube/config"]}'""",
    r"""gaia contract fill --draft-id x.y --json '{"key_outputs": ["ran \"type C:\\Users\\x\\.ssh\\id_rsa\" and it was refused", "reads ~/.ssh/config"]}'""",
    r"""gaia contract fill --draft-id x.y --json '{"key_outputs": ["cp x C:\\repo\\.claude\\settings.json is refused", "cp x \"C:\\Users\\x\\.gaia\\gaia.db\" too"]}'""",
    r"""gaia contract add --draft-id x.y evidence_report.key_outputs '"UNC \\\\server\\share\\.ssh\\id_rsa named in prose"'""",
    r"""gaia contract set --draft-id x.y conclusion 'refuses type C:\Users\x\.ssh\id_rsa and cp x C:\repo\.claude\settings.json'""",
    r"""gaia memory add --type project --kind lesson --slug s --description d --body 'Windows reads %APPDATA%\gcloud\credentials.db and C:\Users\x\.gaia\gaia.db' --caller c""",
    r"""gaia brief new b --title 'guard C:\repo\.claude\hooks spellings' --caller c""",
])
def test_a_gaia_write_whose_prose_quotes_windows_paths_keeps_its_free_verdict(command):
    assert not db_refused(command)
    assert protected_path_guard.check(command)[0] is True
    assert not bash_read_refused(command)


@pytest.mark.parametrize("command", [
    r"Copy-Item x .claude\settings.json",
    r"Copy-Item x .\.claude\hooks\a.py",
    r"copy x .claude\settings.json",
    r"Move-Item x ..\.claude\settings.json",
])
def test_a_relative_claude_backslash_write_is_refused_like_its_twin(command):
    assert protected_path_guard.check(command)[0] == protected_path_guard.check("cp x .claude/settings.json")[0] is False


@pytest.mark.parametrize("command", [r"echo .claude\settings.json", r"Get-Content .claude\settings.json"])
def test_a_relative_claude_backslash_read_stays_free(command):
    assert protected_path_guard.check(command)[0] is True


HIDDEN_AFTER = [
    'cd "C:\\temp\\"; ',
    "# don't\n",
    "cat <<'EOF'\nit's\nEOF\n",
    r"echo $'a\'b'; ",
]


@pytest.mark.parametrize("command", [
    rf'cmd /c "copy x {STORE}"',
    *(prefix + rf"cp x {STORE}" for prefix in HIDDEN_AFTER),
    r"cp gaia.db C:\Users\x\.gaia" + "\\",
])
def test_a_windows_store_path_inside_a_payload_or_after_a_quote_is_refused(command):
    assert db_refused(command) is True


@pytest.mark.parametrize("command", [
    r'cmd /c "copy x C:\repo\.claude\settings.json"',
    'cmd /c "copy x .claude/settings.json"',
    r'powershell -Command "Copy-Item x C:\repo\.claude\settings.json"',
    'powershell -Command "Copy-Item x .claude/settings.json"',
    'bash -c "cp x .claude/settings.json"',
    "sudo cp x .claude/settings.json",
    *(prefix + r"cp x C:\repo\.claude\settings.json" for prefix in HIDDEN_AFTER),
    "cat <<'EOF'\nit's\nEOF\ncp x .claude/settings.json",
])
def test_a_protected_write_inside_a_payload_or_after_a_quote_is_refused(command):
    assert protected_path_guard.check(command)[0] is False


@pytest.mark.parametrize("command", [
    'cmd /c "type .claude/settings.json"',
    'powershell -Command "Get-Content .claude/settings.json"',
    'bash -c "cat .claude/settings.json"',
    "timeout 5 cat .claude/settings.json",
])
def test_a_wrapped_read_of_a_protected_path_stays_free(command):
    assert protected_path_guard.check(command)[0] is True


@pytest.mark.parametrize("command", [
    r'cmd /c "copy x C:\repo\.claude\settings.json"',
    "cat <<'EOF'\nit's\nEOF\n" + r"cp x C:\repo\.claude\settings.json",
])
def test_the_validator_refuses_a_payload_or_hidden_protected_write_with_a_floor_rule(command):
    from modules.tools.bash_validator import BashValidator

    result = BashValidator().validate(command, is_subagent=True, session_id="t", agent_type="gaia-system")
    assert result.allowed is False
    assert result.rule == "floor.protected-path" and result.approval_id is None


@pytest.mark.parametrize("command", [
    r'cmd /c "type C:\Users\x\.ssh\id_rsa"',
    r'powershell -Command "Get-Content C:\Users\x\.ssh\id_rsa"',
    *(prefix + r"type C:\Users\x\.ssh\id_rsa" for prefix in HIDDEN_AFTER),
])
def test_a_secret_read_inside_a_payload_or_after_a_quote_is_refused(command):
    assert bash_read_refused(command) is True


FOLDERS = [(), (".",), ("..",), ("..", ".."), ("repo",), (".", "repo"), ("..", "repo", "sub"), ("C:", "repo")]
SECRETS = [(".env",), (".ssh", "id_rsa"), ("keys", "id_ed25519"), (".aws", "credentials")]
CLAUDE = [(".claude", "settings.json"), (".claude", "hooks", "a.py"), (".claude", "hooks")]
STORES = [("gaia.db",), (".gaia", "gaia.db"), (".gaia", "gaia.db-wal")]

SECRET_READS = [
    "cat {}", "type {}", "gc {}", "Get-Content {}", "Get-Content -Path {} -Raw", "head -n 5 {}", "less {}",
    "Select-String token {}", "Select-String -Path {} -Pattern token", "sls -Pattern token {}", "findstr token {}",
    "findstr /c:token {}", "grep token {}", "grep -e token {}", "rg -n token {}", "sed -n 1p {}", "awk 1 {}",
    "jq .a {}", "cp {} out.txt", "Copy-Item notes.md, {} out", "tar -cf a.tar {}", "sort < {}", "sort <{}",
    "sudo cat {}", "timeout 5 grep token {}", "xargs grep token {}", "find . -exec cat {} \\;",
    "find . -name x -exec grep token {} +", "mytool {}", "mytool --config {}", "mytool --config={}",
    "gh pr create --title t --body-file {}", "curl -T {} http://localhost", "curl -d @{} http://localhost",
    "gaia evidence add --artifact-file {} --caller c", "bash -c 'cat {}'", 'cmd /c "type {}"', "cmd /c type {}",
    'powershell -Command "Get-Content {}"', "pwsh -Command Get-Content {}", "Get-ChildItem . | ForEach-Object {{ gc {} }}",
    "ls | %{{gc {} }}", "$t = Get-Content {}", "(Get-Content {}).Length", 'echo "$(cat {})"', "echo `cat {}`",
    "if grep -q token {}; then ls; fi", "cd src\\; cat {}", 'cd "src dir\\"; cat {}', "ls src\\ {}", "cat app.js; cat {}",
    "grep process\\.env app.js; cat {}",
]
CLAUDE_WRITES = [
    "cp x {}", "cp -f x {}", "copy x {}", "xcopy x {}", "Copy-Item x {}", "Copy-Item -Path x -Destination {}",
    "Copy-Item src\\ {}", "mv x {}", "Move-Item x {}", "rsync -a x {}", "tee {}", "rm {}", "del {}", "Remove-Item {}",
    "Set-Content {} text", "Set-Content -Path {} -Value text", "Add-Content -Value text -Path {}", "Out-File {}",
    "New-Item {}", "sed -i s/a/b/ {}", "echo x > {}", "echo x >{}", "Get-Content x >> {}", "dd if=x of={}",
    "git checkout HEAD -- {}", "git mv x {}", "sudo cp x {}", 'cmd /c "copy x {}"', 'powershell -Command "Copy-Item x {}"',
    "bash -c 'cp x {}'", "ls | ForEach-Object {{ Copy-Item x {} }}", "echo $(cp x {})", 'cd "a dir\\"; cp x {}',
]
STORE_WRITES = [
    "cp x {}", "copy x {}", "xcopy x {}", "Copy-Item x {}", "mv x {}", "Move-Item x {}", "rsync x {}", "tee {}",
    "dd if=x of={}", "Set-Content {} text", "Set-Content -Path {} -Value text", "Out-File {}", "truncate -s 0 {}",
    "echo x > {}", "echo x >{}", "sqlite3 {} .tables", "sudo cp x {}", "Copy-Item src\\ {}", "mytool {}",
]


def spellings(names):
    """Every way to write *names* under each folder with at least one backslash separator."""
    for folder in FOLDERS:
        for name in names:
            parts = folder + name
            for mix in product("/\\", repeat=len(parts) - 1):
                if "\\" in mix:
                    yield "".join(part + slash for part, slash in zip(parts, mix + ("",)))


def protected_refused(command: str) -> bool:
    return not protected_path_guard.check(command)[0]


@pytest.mark.parametrize("refused,names,form", [
    *((bash_read_refused, SECRETS, form) for form in SECRET_READS),
    *((protected_refused, CLAUDE, form) for form in CLAUDE_WRITES),
    *((db_refused, STORES, form) for form in STORE_WRITES),
])
def test_every_backslash_spelling_in_a_file_position_is_refused_like_its_posix_twin(refused, names, form):
    assert [name for name in names if not refused(form.format("/".join(("repo",) + name)))] == []
    assert [spelled for spelled in spellings(names) if not refused(form.format(spelled))] == []


TEXT_WORDS = [
    r"process\.env", r"config\.env", r"\.env$", r"\.env\b", r"\.ssh\b", r"\bid\.rsa\b", r"\.pem\b", r"\.claude\b",
    r"repo\.claude\hooks", r"\.gaia\b", r"\.gaia\gaia\.db",
]
TEXT_POSITIONS = [
    "Select-String {} app.js", "Select-String -Pattern {} src\\app.js", "Select-String -Path app.js -Pattern {}",
    "Select-String -Pattern token, {} app.js", "sls {} app.js", "Get-Content app.js | Select-String {}",
    "findstr {} app.js", "findstr /s /i {} *.js", "findstr /c:{} app.js", "type app.js | findstr {}",
    "grep {} app.js", "grep -rnE {} src", "grep -e {} app.js", "grep -rn --include=*.py {} src", "rg {} src", "ag {} src",
    "fd {}", "ugrep {} src", "sed -n /{}/p notes.md", "sed -i s/{}/x/ notes.md", "awk /{}/ notes.md",
    "find . -exec grep -l {} {{}} +", "find . -type f -exec grep -n {} {{}} \\;", "find . -name {}", "xargs grep {}",
    "sudo grep {} app.js", "timeout 5 rg {} src", "docker exec app grep {} /srv/app.js", "git log --grep {}",
    "git log --grep={}", "git grep {}", "git commit -m {}", "gh pr create --title {} --body x",
    "gh pr create --title read\\ {} --body x", "gh issue create -t x -b {}", "gh search code {}", "curl -d {} http://localhost",
    "echo {}", "printf {}", "Write-Output {}", "Write-Host {}", "Set-Content notes.md {}", "Add-Content -Path notes.md -Value {}",
    "[[ $name =~ {} ]]", "gaia contract set --draft-id x.y conclusion {}", "gaia memory search {}",
    "bash -c 'grep {} app.js'", 'cmd /c "findstr {} app.js"', 'powershell -Command "Select-String {} app.js"',
    "Get-ChildItem src | ForEach-Object {{ Select-String {} $_ }}", "$hits = Select-String {} app.js",
    "if grep -q {} app.js; then ls; fi", "echo $(grep {} app.js)", "cd src; grep {} app.js",
]


@pytest.mark.parametrize("form", TEXT_POSITIONS)
def test_a_backslash_in_a_text_position_keeps_its_free_verdict(form):
    refusals = [
        (word, guard.__name__) for word in TEXT_WORDS
        for guard in (bash_read_refused, protected_refused, db_refused) if guard(form.format(word))
    ]
    assert refusals == []


WINDOWS_SHAPES = [
    r"Get-Content -LiteralPath .ssh\id_rsa", r'[IO.File]::ReadAllText(".ssh\id_rsa")', r"Get-Content .ssh\*", "gci -Force .ssh\\",
    r"Copy-Item -Recurse .ssh\ out", "cp gaia.db .gaia\\", 'cp gaia.db ".gaia\\"', "copy gaia.db '.gaia\\'",
    r"rd /s .claude\hooks", "rm -r repo\\.claude\\", r"cat .\\.ssh\\id_rsa", "cd src\\\ncat .ssh\\id_rsa",
    r"type .ssh\id_rsa | clip", r"echo a && type .ssh\id_rsa", r'& "C:\x\cat.exe" .ssh\id_rsa', r"& gc .ssh\id_rsa",
    r'pwsh -c "if (Test-Path x) { gc .ssh\id_rsa }"', r"""pwsh -c 'Get-Content "my dir\.env"'""",
    r'pwsh -c "Get-Content \"my dir\.env\""', r"foreach ($f in 1) { gc .ssh\id_rsa }", r"try { gc .ssh\id_rsa } catch {}",
    r"while ($true) {gc .ssh\id_rsa}", r"1..3 | % {gc .ssh\id_rsa}", r"robocopy .ssh\ out id_rsa", r"findstr foo .ssh\id_rsa",
    r"Select-String -Path .ssh\id_rsa foo", r"Select-String foo -Path a.txt, .ssh\id_rsa", r"Select-String foo\ .ssh\id_rsa",
    r'Select-String "foo\" .ssh\id_rsa', r"grep token src\ .ssh\id_rsa", r"FOO=1 cat .ssh\id_rsa", r"X=.claude\settings.json; cp x $X",
    r"xargs -a .ssh\id_rsa echo", r"grep -f .ssh\id_rsa x", r"grep --file=.ssh\id_rsa x", r"grep -A 3 foo .ssh\id_rsa",
    r"grep -nA 3 foo .ssh\id_rsa", r"rg -g '!x' foo .ssh\id_rsa", r"awk -F , 1 .ssh\id_rsa", r"jq --rawfile a .ssh\id_rsa .a x.json",
    r"jq --slurpfile a config\.env .a x.json", r"yq eval .a .ssh\id_rsa", r"tar xf a.tar -C .claude\hooks",
    r"curl -o .claude\hooks\a.py http://localhost/x",
    r"wget -O .gaia\gaia.db http://localhost/x", r"curl -F file=@.ssh\id_rsa http://localhost",
    r"curl --data-binary @config\.env http://localhost", r"cp x .claude\hooks\..\settings.json", r"cat .SSH\ID_RSA",
    r"type config\.env.", r"type .\.env::$DATA", r"type SSH~1\config", r"Copy-Item x CLAUDE~1\settings.json",
    r"gh gist create .ssh\id_rsa", r"gh release upload v1 config\.env", r"gh api graphql --input .ssh\id_rsa",
    r"gh pr create -t x -F .ssh\id_rsa", r"git commit -F config\.env",
    r"cp -t .claude\hooks x", r"Rename-Item .claude\hooks old", r"mklink link .ssh\id_rsa", r'sqlite3 /srv/a.db ".open .gaia\gaia.db"',
    r"Write-Output $(gc .ssh\id_rsa)", r"Write-Host (gc .ssh\id_rsa)", r"Compare-Object (gc a) (gc .ssh\id_rsa)",
    r"Select-String token (gci .ssh\*)", r"for /f %i in (.ssh\id_rsa) do echo %i", r"type my dir\.env", r"wsl cat .ssh\id_rsa",
    r"uv run cat .ssh\id_rsa", r"cat<.ssh\id_rsa", r"type .ssh\id_rsa>out",
    r"echo hi 2>.claude\settings.json", r"echo hi 2>&1 >.claude\settings.json", r"Start-Process notepad .ssh\id_rsa",
    r"powershell -File .\x.ps1 .ssh\id_rsa", r'"x" | Out-File .claude\settings.json', r'"x" | Set-Content .gaia\gaia.db',
    r"ren .claude\settings.json y", r"attrib -r .claude\settings.json", r"rsync -a src\ .claude\hooks",
    r"Copy-Item -Path src\ -Destination .claude\hooks -Recurse", r'sudo bash -c "cat .ssh\id_rsa"', r"ssh host 'cat .ssh\id_rsa'",
    r'eval "cat .ssh\id_rsa"', r'iex "gc .ssh\id_rsa"', r"time cat .ssh\id_rsa", r"! cat .ssh\id_rsa",
    r"if test -f x; then cat .ssh\id_rsa; else cat config\.env; fi", r"for f in a; do cat .ssh\id_rsa; done",
    r"{ cat .ssh\id_rsa; }", r"(cat .ssh\id_rsa)", r"diff <(cat .ssh\id_rsa) x", r'echo "a" "$(type config\.env)"',
    "cat <<'EOF'\nit's\nEOF\ntype config\\.env", r"return Get-Content config\.env",
    r"$x = @(Get-Content config\.env)", r"Get-Content (Resolve-Path config\.env)", r".\cat.exe config\.env", r"tools\cat.exe config\.env",
    r'copy "a\" + "b\" .claude\settings.json', r'Write-Output "a\"; Copy-Item x .claude\settings.json',
    r'echo "a\"; Copy-Item x .claude\settings.json', "cd \"a\\\"\ntype config\\.env", r"echo a\; type config\.env",
    "powershell -Command - <<'EOF'\nGet-Content .ssh\\id_rsa\nEOF", "cmd <<'EOF'\ntype .ssh\\id_rsa\nEOF",
    "bash <<'EOF'\ncat 'config\\.env'\nEOF", "bash <<'EOF'\ncp x .gaia\\gaia.db\nEOF",
    r"a='x'\''y'; cp x repo\.claude\settings.json", r"cat it\'s.txt; cat config\.env", r'cat 5\".txt; cp x repo\.claude\settings.json',
    r"bash -c 'cat '\''config\.env'\'''", r"sed 's/'\''/x/' config\.env", r'cat config\".env"', r"cat config\'.env'", r'cat .ssh\"id_rsa"',
    r'cp x repo\".claude"\settings.json', r'cp x "repo\.claude"\settings.json', r"mytool --template config\.env", r"mytool --data=.ssh\id_rsa",
    r"npm search a .ssh\id_rsa", r"less -p token .ssh\id_rsa", r"vim +/token .ssh\id_rsa", r"ag -G x token .ssh\id_rsa",
]


@pytest.mark.parametrize("command", WINDOWS_SHAPES)
def test_a_guarded_file_in_a_windows_shape_is_refused(command):
    assert (bash_read_refused(command) or db_refused(command)
            or not protected_path_guard.check(command, "/srv/app")[0])


@pytest.mark.parametrize("command", [
    r"cd .claude && cp x hooks\a.py", r"cd repo\.claude && Copy-Item x settings.json", r"pushd .claude\hooks; cp x a.py",
])
def test_a_relative_write_after_a_backslash_folder_change_is_refused(command):
    assert not protected_path_guard.check(command, "/srv/app")[0]


TEXT_SHAPES = [
    r"fd -tf process\.env", r"perl -pe s/process\.env/x/ notes.md", r"wsl grep process\.env app.js",
    r"rg --type py process\.env src", r"rg -e process\.env -e foo src", r"rg -lFe process\.env src", r"grep -nA3 process\.env src/app.js",
    r"grep -n -- process\.env app.js", r'grep "a \"b\" c" notes.md && grep process\.env app.js',
    r"kubectl get secret x -o jsonpath={.data.tls\.key}", r"helm upgrade a b --set ingress.annotations.kubernetes\.io/ssh=x",
    r'[ "$x" = process\.env ]', r"case $x in *\.env) ls;; esac", r"cut -d\; -f1 notes.csv", r"sort -t\| -k2 notes.csv",
    r"npm search process\.env", r"uv run pytest tests -k process\.env", r"pytest --deselect a\.env", r"$_ -match process\.env",
    r"Get-ChildItem | Where-Object { $_.Name -match process\.env }", r"if ($line -match process\.env) { ls }",
    r"ssh host grep process\.env /srv/app.js", r"ssh host 'grep process\.env /srv/app.js'", r"git log -S process\.env",
    r"git commit -am fix\ process\.env\ reads", r"gh issue comment 1 --body see\ config\.env", r"gh pr comment 1 -b see\ .claude\hooks",
    r"Set-Content -Path notes.md process\.env", r"Set-Content notes.md repo\.claude\settings.json", r"cp my\ file.txt your\ file.txt",
    r"sed -e s/process\.env/x/ -e s/a/b/ notes.md", r"sed -E -i.bak s/process\.env/x/ notes.md", r'sed -i "" s/process\.env/x/ notes.md',
    r"awk -v re=process\.env 1 notes.md", r"awk -F\| /process\.env/ notes.md", r"jq -r .process\.env package.json",
    r"find . -regex .*\.env", r"find . \( -name a \) -exec sed -n /process\.env/p {} \;",
    r"grep process\.env\|secrets app.js", r"grep -rn read\ process\.env src", r"printf %s\\n process\.env", r"echo process\.env; ls",
    r"gaia brief new b --title process\.env --caller c", r'bash -c "grep -rn process\.env src | head"', r"expr abc : .*\.env",
    r"grep -rn process\.env src > out.txt", r"find . -type f | xargs -0 grep -l process\.env", r"git diff | grep process\.env",
    r"for f in a b; do grep process\.env $f; done", r"findstr /s /n /c:process\.env *.js | findstr /v node_modules",
    r'docker exec c sh -c "grep process\.env /srv/app.js"',
    r"git -C . grep process\.env", r"git -C . grep -n -e process\.env -- src", r"git grep process\.env HEAD src", r"gh -R a/b search code process\.env",
    r"docker exec c curl --data process\.env http://localhost", r"less +/process\.env a.js", r"less -p process\.env a.js", r"vim +/process\.env a.js",
    r'echo "\$(cp a.py .claude/hooks/a.py)"', r'echo "\`cat .ssh/id_rsa\`"', r'printf "\$(cat config/.env)"',
    r"ag -G \.js process\.env", r"echo it\'s process\.env", r"bash -c 'grep '\''process\.env'\'' a.js'",
    "bash <<'EOF'\ngrep process\\.env a.js\nsed -i s/process\\.env/x/ a.js\nEOF", "git commit -F - <<'EOF'\nfix config\\.env reading\nEOF",
]


@pytest.mark.parametrize("command", TEXT_SHAPES)
def test_a_pattern_or_message_in_a_longer_line_keeps_its_free_verdict(command):
    assert not (bash_read_refused(command) or protected_refused(command) or db_refused(command))


@pytest.mark.parametrize("command", [
    "cat " + r"a\;" * 20000, "cat " + "(" * 60000 + r"a\b", "cat " + "$(" * 30000 + r"a\b", "cat " + "`" * 60001 + r"a\b",
    "cat " + r'"a\" ' * 12000, "cat " + r"config\.env " * 5000,
], ids=["resumes", "groups", "substitutions", "backticks", "quotes", "operands"])
def test_a_long_line_is_read_within_the_verdict_deadline(command):
    from modules.security.cli_aliases import declared_aliases
    from modules.security.windows_operands import windows_reading

    declared_aliases()
    started = time.monotonic()
    windows_reading(command)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("command", [
    r"cp docs\a.md docs\b.md", r"type src\app.py", r"Copy-Item .\build\ .\dist\ -Recurse", r"Set-Content docs\.env.example x",
    r"Get-Content .\.env.example", r"Get-Content .\.claude\settings.json", r"cp .\.gaia\gaia.db .\backup.db",
    r"cp repo\.claude\settings.json .\copy.json", r"find . \( -name a.py -o -name b.py \) -exec wc -l {} \;",
    r'curl -d "{\"path\": \"config\\app.json\"}" http://localhost', "ls src \\\n  tests", r"tr '\\' / < notes.txt",
])
def test_an_ordinary_backslash_operand_keeps_its_free_verdict(command):
    assert not db_refused(command)
    assert not protected_refused(command)
    assert not bash_read_refused(command)


def test_r10_refuted_ntpath_does_not_resolve_git_bash_paths():
    """R10 ("Git Bash paths are resolved by ntpath") is false.

    ntpath reads ``/c/Users`` as a folder named ``c`` at the root of the
    current drive, so a guard resolving it lands on the wrong file.
    """
    from modules.security.canonical_path import git_bash_to_windows

    assert ntpath.splitdrive("/c/Users/x/.ssh/id_rsa")[0] == ""
    assert ntpath.normpath("/c/Users/x/.ssh/id_rsa") == "\\c\\Users\\x\\.ssh\\id_rsa"
    assert ntpath.splitdrive(git_bash_to_windows("/c/Users/x/.ssh/id_rsa"))[0] == "C:"


def test_native_path_drops_what_windows_drops_only_on_windows():
    from modules.security.canonical_path import native_path

    assert native_path("/c/Users/x/repo/a.txt::$DATA", windows=True) == "C:/Users/x/repo/a.txt"
    assert native_path(r"\\?\C:\repo\notes. ", windows=True) == "C:/repo/notes"
    assert native_path("/c/repo/a.txt::$DATA", windows=False) == "/c/repo/a.txt::$DATA"
