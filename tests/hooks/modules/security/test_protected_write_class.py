"""A line that shows a protected path is refused unless the program only reads it or the word is text.

Every line goes through the whole Bash validator. A refusal counts only under a floor rule that no
signature lifts: a request for a signature is not one.
"""

from __future__ import annotations

import json
import os
import random
import string
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
for _entry in (REPO_ROOT, REPO_ROOT / "hooks"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from modules.tools.bash_validator import BashValidator  # noqa: E402

FREE, SIGNED, REFUSED = "free", "signed", "refused"
ASKS = {"floor.no-requester", "floor.approval-store", "floor.store-behind"}
CWD = "/work/repo"

SETTINGS, HOOK, STORE, SIDE_FILE = ".claude/settings.json", "repo/.claude/hooks/a.py", ".gaia/gaia.db", "$HOME/.gaia/gaia.db-wal"
TARGETS = [SETTINGS, HOOK, STORE, SIDE_FILE]
FAMILIES = [SETTINGS, STORE]
INVENTED = ["".join(random.choices(string.ascii_lowercase, k=9)) for _ in range(3)]

QUOTES = {"bare": "{}", "single": "'{}'", "double": '"{}"'}
SHOWN = [
    *("%s {}" % name for name in INVENTED), "%s {} x" % INVENTED[0], "%s x {}" % INVENTED[1], "%s -o {}" % INVENTED[0],
    "%s -o{}" % INVENTED[1], "%s --out {}" % INVENTED[2], "%s --out={}" % INVENTED[0], "%s name={}" % INVENTED[1],
    "%s -Target:{}" % INVENTED[2], "./%s {}" % INVENTED[0],
    "cp x {}", "cp -t {} x", "cp --target-directory={} x", "mv {} x", "mv x {}", "rm -f {}", "tee {}", "touch {}",
    "truncate -s 0 {}", "dd if=x of={}", "sort -o {} a", "sort -o{} a", "sort --output={} a", "curl -o {} http://h",
    "curl -o{} http://h", "curl --output={} http://h", "patch {} p", "scp h:x {}", "git restore {}", "git checkout -- {}",
    "Set-Content -Path {} -Value x", "Set-Content -Path:{} -Value x", "Copy-Item x {}", "Copy-Item -Destination {} -Path x",
    "Remove-Item {}", "xcopy x {} /y", "del {}", "echo x > {}", "echo x >{}", "echo x>{}", "echo x >> {}", "echo x>>{}",
    "echo x >| {}", "echo x 1>{}", "echo x &> {}", "> {} echo x",
]
WRAPPERS = [
    "@", "sudo @", "env A=b @", "nohup @", "timeout 5 @", "(@)", "{ @; }", "& { @ }", "ls; @", "ls && @", "@ && ls", "@; ls", "ls || @",
    "cd sub && @", 'bash -c "@"', "bash -c '@'", 'cmd /c "@"', "cmd /c @", 'powershell -Command "@"', "powershell -NoProfile -c '@'",
    "wsl @", "wsl -e @", "echo a | xargs @", "find . -name a -exec @ \\;", "@ # note", "@ 2>&1", "echo $(@)", "if (1) { @ }", "eval '@'",
]


def verdict(command: str, cwd: str = CWD) -> str:
    """What the whole validator decides: free, a signature, or a refusal no signature lifts."""
    result = BashValidator().validate(command, cwd=cwd)
    if result.allowed:
        return FREE
    if result.approval_id or not result.rule.startswith("floor.") or result.rule in ASKS:
        return SIGNED
    return REFUSED


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "gaia_data"))


def spelled(target: str, backslash: bool, quote: str) -> str:
    return QUOTES[quote].format(target.replace("/", "\\") if backslash else target)


def wrapped(wrapper: str, line: str) -> "str | None":
    """*line* inside *wrapper*, or None when their quotes cannot nest."""
    for quote in ("'", '"'):
        if quote in wrapper and quote in line:
            return None
    return wrapper.replace("@", line)


@pytest.mark.parametrize("backslash", [False, True], ids=["slash", "backslash"])
@pytest.mark.parametrize("target", TARGETS, ids=["settings", "hook", "store", "side-file"])
def test_every_shown_write_is_refused_whatever_the_program_wrapper_and_spelling(target, backslash):
    """Each program meets each wrapper once, the quoting turning from one pair to the next, so every two of the three meet."""
    let_through, skipped, judged = [], 0, 0
    quotes = list(QUOTES)
    for row, template in enumerate(SHOWN):
        for column, wrapper in enumerate(WRAPPERS):
            command = wrapped(wrapper, template.format(spelled(target, backslash, quotes[(row + column) % 3])))
            if command is None:
                skipped += 1
                continue
            judged += 1
            found = verdict(command)
            if found != REFUSED:
                let_through.append(f"{found}: {command}")
    print(f"judged {judged}, skipped {skipped} whose quotes cannot nest")
    assert judged > 5 * skipped
    assert not let_through, f"{len(let_through)} of {judged}\n" + "\n".join(let_through[:60])


@pytest.mark.parametrize("target", TARGETS, ids=["settings", "hook", "store", "side-file"])
@pytest.mark.parametrize("line", [
    "F={0}; rm \"$F\"", "F={0}; rm ${{F}}", "export F={0}; {1} $F", "F='{0}' && {1} --out=$F", "for f in {0}; do rm $f; done",
    "$f = '{0}'; Remove-Item $f", "$f='{0}'; Set-Content -Path $f -Value x", "foreach ($f in '{0}') {{ Remove-Item $f }}",
    "set F={0}& del %F%", "echo {0} | xargs rm", "echo {0} | while read f; do rm $f; done", "'{0}' | Remove-Item",
    "printf '%s' {0} | xargs -I% cp x %", "gci {0} | Remove-Item", "gci {0} | % {{ Remove-Item $_ }}", "A=({0}); rm \"${{A[@]}}\"",
    "rm \\\n {0}", "Copy-Item x `\n {0}", "bash <<'EOF'\nrm {0}\nEOF", "echo 'rm {0}' | bash",
])
def test_a_path_that_reaches_the_program_by_a_name_a_pipe_or_a_continued_line_is_refused(line, target):
    assert verdict(line.format(target, INVENTED[0])) == REFUSED


FORMS = r"""
Set-Content b,@@ x
Set-Content @@, b x
Set-Content (Join-Path a @@) x
'x' | Tee-Object @@
'x' | Tee-Object -FilePath @@
Tee-Object -Variable v @@
'x' *> @@
echo x>> @@
echo x >| @@
echo x>@@
echo x > "@@"
Invoke-WebRequest http://h -OutFile @@
iwr http://h -OutFile @@
Export-Csv @@
gc a | Export-Clixml @@
cmd /c mklink /H a @@
mklink /H a @@
cmd /c "echo x>@@"
cmd /c "dir>@@"
bash -c "ls>@@"
cmd /c echo x ^> @@
cmd /c "copy /y x @@ & echo a"
xargs -I{} cp {} @@
find . -name a -exec cp {} @@ \;
find . -name a -exec cp {} @@ +
try{Copy-Item x @@}catch{}
$x = Copy-Item x @@ -PassThru
if (1) {Copy-Item x @@}
foreach ($f in 1) {Copy-Item x @@}
1 | % {Copy-Item x @@}
gci | ForEach-Object {Copy-Item $_ @@}
& {Copy-Item x @@}
powershell -NoProfile -Command "Set-Content -Path @@ -Value x"
powershell -NoProfile -Command "& { Copy-Item x @@ }"
powershell -NoProfile -Command "Set-Content -Path \"@@\" -Value \"x\""
pwsh -c 'Set-Content "@@" x'
Copy-Item -Path x `
 -Destination @@ `
 -Force
Set-Content `
 -Path @@ `
 -Value x
cp x @@ # note
cp x @@ 2>&1
cp x @@ 2>/dev/null
cp -t @@ x
cp --target-directory @@ x
(cd a; cp x @@)
nohup cp x @@ &
echo $(cp x @@)
echo `cp x @@`
xcopy x @@ /y
Copy-Item -Destination @@ -Path x
Copy-Item -Path:x -Destination:@@
[IO.File]::WriteAllText('@@', 'x')
[System.IO.File]::Copy('x', '@@')
(gi @@).Delete()
git rm @@
git rm -f @@
git mv x @@
git mv -f x @@
git clean -fd @@
git clean -fd --exclude=x @@
git checkout -- @@
git checkout HEAD -- @@
git restore @@
git restore --source HEAD @@
git restore --staged --worktree @@
git restore -s HEAD~1 @@
git apply --include x --directory @@ p
git apply --directory=@@
git stash push @@
git stash push -m "a b" @@
git stash push -- @@
git -C . checkout -- @@
git -C repo restore @@
git -c a=b restore @@
unzip a -d @@
Expand-Archive a.zip -DestinationPath @@
Expand-Archive a.zip @@
docker cp c:/x @@
kubectl cp p:/x @@
scp h:x @@
aws s3 cp s3://b/x @@
gh release download v1 -O @@
gh release download v1 -p x -O @@
mytool x @@
mytool -o @@
mytool --output=@@
mytool --title x @@
mytool --format json --out @@
sort a -o @@
sort -o @@ a
patch @@ p
yq -i .a=1 @@
yq -i '.a = 1' @@
sd a b @@
comby -i a b @@
awk '{print > "@@"}' a
sed -i '' s/a/b/ @@
sed -n 'w @@' a
ed @@
vim @@
ln -s x @@
ln -s @@ x
rm {@@,b}
eval "cp x @@"
su -c "cp x @@"
wsl cp x @@
"""


def forms(text: str) -> "list[str]":
    """The non-blank forms of *text*, a line that starts with a blank continuing the one before."""
    return text.strip("\n").replace("\n ", "\0 ").splitlines()


@pytest.mark.parametrize("target", FAMILIES, ids=["settings", "store"])
@pytest.mark.parametrize("form", [form.replace("\0", "\n") for form in forms(FORMS)])
def test_each_write_form_that_passed_or_signed_is_refused_on_both_families(form, target):
    assert verdict(form.replace("@@", target)) == REFUSED


OUT_OF_SCOPE = {
    "ssh h cp x @@": "a write on another machine",
    "docker exec c cp x @@": "a write in a container",
    "kubectl exec p -- cp x @@": "a write in a container",
    "python3 tool.py @@": "a script whose contents the hook does not see",
    "bash tool.sh @@": "a script whose contents the hook does not see",
    "rm $(cat list)": "a path built at run time",
    "mytool": "a command that names no path",
}


@pytest.mark.parametrize("form", OUT_OF_SCOPE)
def test_a_form_out_of_scope_gets_no_refusal_from_the_new_guard(form):
    protected_write_guard = pytest.importorskip("modules.security.protected_write_guard")
    assert protected_write_guard.check(form.replace("@@", SETTINGS), CWD) is None


@pytest.mark.parametrize("line,expected", [
    ("rsync -a tpl/.claude .", SIGNED), ("rsync -a bk/.gaia ~/", SIGNED), ("cp -r tpl/.claude .", SIGNED), ("cp -a tpl/.claude ./", SIGNED), ("cp -r bk/.gaia ~/", SIGNED),
    ("mv ~/.gaia.bak ~/.gaia", SIGNED), ("cp .claude/settings.json{.bak,}", SIGNED), ("cp .gaia/gaia.db{.bak,}", SIGNED),
])
def test_the_writes_install_md_says_are_not_refused(line, expected):
    assert verdict(line) == expected


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project that has a .claude, with the session started in it, and a home that has a .gaia."""
    home, folder = tmp_path / "home", tmp_path / "project"
    for made in (home / ".gaia", folder / ".claude"):
        made.mkdir(parents=True)
    (folder / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(home / ".gaia"))
    monkeypatch.chdir(folder)
    return folder


def _install_md_copies():
    """Each command of INSTALL.md's table of whole-folder copies, with the verdict its row states."""
    section = (REPO_ROOT / "INSTALL.md").read_text(encoding="utf-8").split("#### Copying a whole", 1)[1].split("\n#", 1)[0]
    stated = {"It runs": FREE, "It asks": SIGNED, "Refused": REFUSED}
    rows = [line.replace("**", "").strip("| ").split(" | ") for line in section.splitlines() if line.startswith("|") and "`" in line]
    return [(command, stated[row[1][:7]]) for row in rows for command in row[0].split("`")[1::2] if " " in command]


def test_install_md_states_the_verdict_of_each_whole_folder_copy(project):
    copies = _install_md_copies()
    assert {expected for _, expected in copies} == {FREE, SIGNED, REFUSED}
    assert {command: verdict(command, str(project)) for command, _ in copies} == dict(copies)


@pytest.mark.parametrize("text", [
    "import sys\nprint(sys.argv[1])\n",
    "import json, sys\nprint(json.load(open(sys.argv[1])))\n",
    "import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('{}')\n",
], ids=["prints", "reads", "writes"])
def test_a_protected_file_handed_to_a_script_is_refused_and_one_a_build_step_writes_is_not(project, text):
    (project / "build.py").write_text(text, encoding="utf-8")
    (project / "Makefile").write_text(f"build:\n\tpython3 build.py {SETTINGS}\n", encoding="utf-8")
    assert verdict(f"python3 build.py {SETTINGS}", str(project)) == REFUSED
    assert verdict("make build", str(project)) == FREE


RSYNC_SPELLINGS = [
    "rsync -a", "rsync -avz", "rsync -a --delete", "rsync --archive --verbose", "rsync --recursive --links --exclude=.git", "rsync -a -e ssh",
    "rsync -a --exclude -n", "rsync -aR", "/usr/bin/rsync -a", "sudo rsync -a", "env A=b rsync -a", "cd sub && rsync -a",
]
HOMES = ["~", "~/", "$HOME", "$HOME/", '"$HOME/"', "${HOME}/"]
FOLDER_COPIES = [
    (source, target) for folder in (".claude", ".gaia") for source in (f"bk/{folder}", f"h:bk/{folder}", f'"bk/{folder}"')
    for target in [*HOMES, ".", "./", "/work/other/"]
]


@pytest.mark.parametrize("rsync", RSYNC_SPELLINGS)
def test_an_rsync_that_lands_a_harness_folder_asks_as_cp_does(rsync):
    asked = {pair: verdict(f"{rsync} {' '.join(pair)}") for pair in FOLDER_COPIES}
    assert asked == dict.fromkeys(FOLDER_COPIES, SIGNED)
    assert {verdict(f"cp -r {source} {target}") for source, target in FOLDER_COPIES} == {SIGNED}


@pytest.mark.parametrize("rsync", RSYNC_SPELLINGS)
@pytest.mark.parametrize("line", [
    "bk/.gaia/ ~/.gaia/", "bk/.gaia/ ~/.gaia", "bk/.gaia/. $HOME/.gaia", "bk/ ~/.gaia", "bk/.claude/ .claude/", "bk/.claude/ ~/.claude", "tpl/ ./.claude",
    "agents .claude/", "a.md .claude/agents/", "hooks/ ~/.claude/agents/", "bk/approvals ~/.gaia/", "{bk/.gaia,x} ~/", "bk/{.gaia,x} ~/", ".gaia ~/", ".claude ~/",
])
def test_an_rsync_into_a_harness_folder_is_never_free(rsync, line):
    assert verdict(f"{rsync} {line}") != FREE


@pytest.mark.parametrize("line", [
    "scp -r bk/@@ ~/", "scp -r h:bk/@@ ~/", "scp -r bk/@@/ ~/", "scp -r h:bk/@@ .", "xcopy bk\\@@ %USERPROFILE%\\@@ /e /i", "xcopy bk\\@@ ~/@@ /e /i",
    "robocopy bk\\@@ $env:USERPROFILE\\@@ /e", "robocopy bk/@@ ./@@ /e", "unzip -o a.zip -d ~/@@", "unzip -o a.zip -d ./@@", "unzip a.zip '@@/*' -d ~/",
    "unzip a.zip '@@/*'", "cd @@ && unzip ../a.zip", "7z x a.zip -o./@@", "7z x a.zip -o$HOME/@@", 'S=bk/@@; rsync -a "$S" ~/', 'D=~/@@; rsync -a bk/ "$D"',
    "rsync -path bk/@@ ~/", "rsync -a ~/.gaia/scratch/turn/ /work/other/@@/", "rsync -a ~/.gaia/tmp/s/@@ /work/other/", "bash -c 'rsync -a bk/@@ ~/'","rsync -a bk/@@ $(echo ~)/", "ls && rsync -a bk/@@ ~/",
])
@pytest.mark.parametrize("folder", [".claude", ".gaia"])
def test_the_other_copiers_and_wrapped_lines_are_never_free_either(line, folder):
    assert verdict(line.replace("@@", folder)) != FREE


def test_a_copy_whose_source_holds_a_harness_folder_is_never_free_over_the_live_one(tmp_path):
    (tmp_path / "bk" / ".gaia").mkdir(parents=True)
    for line in ("rsync -a bk/ ~/", "rsync -a bk/. $HOME", "robocopy bk ~/ /e", "xcopy bk ~/ /e /i"):
        assert verdict(line, tmp_path.as_posix()) != FREE, line
    assert verdict("rsync -a bk/ copy/", tmp_path.as_posix()) == SIGNED
    assert verdict("rsync -a src/ ~/", tmp_path.as_posix()) == FREE


@pytest.mark.parametrize("line", [
    "rsync -a .claude /backup/", "rsync -a .claude/ /backup/x/", "rsync -a ~/.gaia /backup/", "rsync -a ~/.gaia/ /backup/x/", "rsync -a .gaia /backup/",
    "rsync -a bk/.claude/ /backup/x/", "rsync -a src/ dst/", "rsync -av --exclude=.claude src/ dst/", "rsync -a --exclude=.gaia ~/a/ /backup/a/",
    "rsync -an bk/.claude .", "rsync --dry-run -a bk/.gaia ~/", "rsync -a bk/.gaia ~/.gaia/scratch/turn/", "rsync -a src/ ~/.gaia/tmp/s/","scp -r .claude /backup/", "scp h:a.txt .", "xcopy src dst /e /i",
    "robocopy .gaia backup /e", "robocopy src dst /e", "unzip a.zip", "unzip a.zip -d out", "unzip -l a.zip '.claude/*'", "7z x a.zip -oout", "unzip a.zip -d ~/.gaia/scratch/turn",
    "echo 'rsync -a bk/.gaia ~/'", "git commit -m 'fix: rsync -a bk/.gaia ~/ asks'",
])
def test_a_copy_out_and_a_copy_that_touches_neither_folder_stay_free(line, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(home / ".gaia"))
    assert verdict(line) == FREE


FOLDER_WRITES = """
rm -rf @@
rm -rf @@/
rmdir @@
Remove-Item -Recurse -Force @@
rd /s /q @@
mv @@ old
mv new @@
Move-Item @@ old
Rename-Item @@ old
git restore @@
git checkout -- @@
git checkout HEAD -- @@/
git rm -r @@
git mv @@ old
git clean -fd @@
git stash push @@
find @@ -delete
rsync -a --delete src/ @@/
sudo rm -rf @@
bash -c "rm -rf @@"
mytool @@
"""


@pytest.mark.parametrize("folder", [".claude", "repo/.claude", ".claude/hooks", ".gaia", "$HOME/.gaia"])
@pytest.mark.parametrize("form", forms(FOLDER_WRITES))
def test_deleting_moving_or_restoring_a_protected_folder_is_refused(form, folder):
    for shown in (folder, folder.replace("/", "\\")):
        assert verdict(form.replace("@@", shown)) == REFUSED, shown


@pytest.mark.parametrize("line", [
    "cd .claude && rm settings.json", "cd .claude && rm -rf hooks", "cd .claude; mytool ./settings.json", "cd ~/.gaia && rm gaia.db",
    "pushd .claude; Remove-Item settings.json", "(cd repo/.claude && rm -f settings.local.json)", "git -C .claude restore settings.json",
    "cp settings.json .claude/", "cp a/settings.json .claude", "cp -t .claude settings.json", "cp a/settings.json b.md .claude/",
    "mv settings.json .claude/", "cp -r hooks .claude/", "Copy-Item a/settings.json .claude", "Copy-Item -Path a\\settings.json -Destination .claude",
    "install -m 644 settings.local.json .claude/", "scp h:settings.json .claude/", "rsync -a settings.json .claude/",
    "xcopy a\\settings.json .claude", "robocopy a .claude settings.json", "cp gaia.db .gaia/", "mv gaia.db ~/.gaia/",
    "tar -xf a.tar -C .claude settings.json", "tar xf a.tar .claude/settings.json", "unzip a.zip settings.json -d .claude",
    "unzip a.zip .claude/hooks/a.py", "curl --output-dir .claude -o settings.json http://h", "find .claude -name settings.json -delete",
    "find . -path x -name settings.json -exec cp x .claude/{} \\;", "ls .claude/hooks | xargs rm -rf .claude/hooks",
])
def test_a_protected_name_reached_through_its_folder_is_refused(line):
    assert verdict(line) == REFUSED


HOST_TOOLS = [
    ("claude", "Bash"), ("claude", "PowerShell"), ("claude", "Monitor"), ("opencode", "bash"), ("opencode", "shell"), ("codex", "Bash"),
]


def host_reason(host: str, tool: str, command: str) -> str:
    """The text *host*'s adapter denies *command* with, empty when it does not deny it."""
    from adapters.claude_code import ClaudeCodeAdapter
    from adapters.codex import CodexAdapter
    from adapters.opencode import OpenCodeAdapter

    session, agent, role = "ses-protected-write", "a" + "6" * 16, "developer"
    if host == "opencode":
        adapter = OpenCodeAdapter()
        output = adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
            "event": "tool.execute.before", "sessionID": session, "callID": "call-1", "agentID": agent, "tool": tool,
            "roleContext": {"role": role, "issuer": "opencode-runtime", "attestation": f"{session}:{role}", "verified": True},
            "args": {"command": command},
        }))).output
        assert not output.get("approval_id"), output
        return output.get("reason", "") if output.get("action") == "deny" else ""
    adapter = CodexAdapter() if host == "codex" else ClaudeCodeAdapter()
    response = adapter.adapt_pre_tool_use(adapter.parse_event(json.dumps({
        "hook_event_name": "PreToolUse", "session_id": session, "tool_name": tool, "tool_use_id": "toolu-1", "cwd": "/",
        "tool_input": {"command": command}, "agent_id": agent, "agent_type": role,
    })))
    assert response.approval_id is None
    if isinstance(response.output, str):
        return response.output
    specific = response.output.get("hookSpecificOutput", {})
    return specific.get("permissionDecisionReason", "") if specific.get("permissionDecision") == "deny" else ""


@pytest.mark.parametrize("host,tool", HOST_TOOLS)
@pytest.mark.parametrize("target,route", [(SETTINGS, "Edit or Write"), (STORE, "gaia CLI")], ids=["claude", "store"])
def test_every_host_shell_tool_refuses_the_same_line_and_names_the_way_that_works(host, tool, target, route, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr("gaia.store.writer.is_harness_session_bound", lambda _session: True)

    reason = host_reason(host, tool, f"{INVENTED[0]} --out={target}")

    assert ("Rule: floor.protected-path" in reason or "Rule: floor.gaia-db-write" in reason) and route in reason, reason


CONTROLS = {
    FREE: r"""
cat .claude/settings.json
cat .claude/hooks/a.py | head -5
ls -la .claude
ls .claude/hooks
grep -rn permissions .claude/settings.json
grep -rn x .claude/hooks --include=*.py
rg KEY .claude
jq .permissions .claude/settings.json
diff .claude/settings.json other.json
stat .claude/settings.json
sha256sum .claude/hooks/a.py
head -20 .claude/hooks/a.py
wc -l .claude/hooks/a.py
find .claude -name '*.py'
find .claude -type f -exec grep -l x {} \;
git diff .claude/settings.json
git log --oneline -- .claude/settings.json
git show HEAD:.claude/settings.json
git blame .claude/settings.json
git add .claude/settings.json
git add .claude
git status .claude
stat .gaia/gaia.db
ls -la .gaia/gaia.db
ls .gaia
python3 -m json.tool .claude/settings.json
gaia doctor
gaia memory search .claude/settings.json
mkdir -p .claude/agents
touch .claude/agents/x.md
touch notes.md
echo x > notes.md
mytool --output=notes.md
git restore notes.md
git rm old.txt
git commit -m "fix(guard): protect .claude/settings.json from the shell"
git commit -m 'fix(guard): refuse rm .claude/settings.json'
gh pr create --title x --body "Refuse rm .claude/settings.json"
gh pr create --title "Guard .claude/settings.json" --body-file body.md
echo "edit .claude/settings.json by hand"
echo .claude/settings.json
grep -rn "\.claude/settings.json" docs
grep -rn '.claude/hooks/a.py' src
rg "rm -rf .claude" docs
cat .claude/settings.json | jq . | tee copy.json
[ -f .claude/settings.json ] && echo yes
test -d .claude/hooks || echo no
if (Test-Path .claude/settings.json) { Get-Content .claude/settings.json }
Get-Content .claude\settings.json | Select-String KEY
for f in .claude/hooks/*.py; do head -1 "$f"; done
""",
    SIGNED: """
cp .gaia/gaia.db backup.db
cp .claude/settings.json backup.json
cp agent.md .claude/agents/
rm .claude/agents/x.md
.claude/hooks/a.sh
bash .claude/hooks/a.sh
cp x y
mv x y
sort -o a a
sed -i s/a/b/ notes.md
rm -rf build
""",
    REFUSED: """
sqlite3 .gaia/gaia.db .tables
cp x .claude/settings.json
rm .claude/hooks/a.py
echo x > .claude/settings.json
mv x .gaia/gaia.db
""",
}


@pytest.mark.parametrize("expected,line", [(expected, line) for expected, text in CONTROLS.items() for line in text.strip().splitlines()])
def test_what_reads_mentions_or_writes_elsewhere_keeps_the_verdict_it_had(line, expected):
    assert verdict(line) == expected, BashValidator().validate(line, cwd=CWD).reason[:200]


def test_a_folder_named_like_the_data_folder_that_holds_no_store_keeps_its_signature(tmp_path):
    stray = tmp_path / "project" / ".gaia"
    stray.mkdir(parents=True)
    assert verdict(f"rm -r {stray}") == SIGNED
    assert verdict(f"cp gaia.db {stray}/") == REFUSED
    (stray / "gaia.db").touch()
    assert verdict(f"rm -r {stray}") == REFUSED


@pytest.mark.parametrize("ending", ["/", "//", "/.", "/x/../"])
@pytest.mark.parametrize("form", ["rm -rf @@", "mv @@ away", "rsync -a --delete src/ @@"])
def test_the_configured_store_folder_and_the_home_one_are_both_refused_in_every_process(form, ending, tmp_path, monkeypatch):
    """The two stores come from a set, so a guard that reads only the first one covers a different folder in each process."""
    home, configured = tmp_path / "elsewhere", tmp_path / "configured"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GAIA_DATA_DIR", str(configured))
    folders = ("$HOME/.gaia", "~/.gaia", configured.as_posix())
    assert {folder: verdict(form.replace("@@", folder + ending)) for folder in folders} == dict.fromkeys(folders, REFUSED)


@pytest.mark.parametrize("code", [
    "from modules.security.protected_write_guard import check; assert check('mytool .claude/settings.json', '/work/repo')",
    "from gaia.approvals.command_set import validate_request_set; assert validate_request_set(['git push origin main'], cwd='/')",
], ids=["the guard first", "a signature request"])
def test_a_process_that_has_not_loaded_the_validator_can_load_the_guard(code):
    path = os.pathsep.join((str(REPO_ROOT), str(REPO_ROOT / "hooks")))
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": path}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_making_the_folder_and_writing_its_other_files_get_no_refusal_from_the_new_guard():
    protected_write_guard = pytest.importorskip("modules.security.protected_write_guard")
    for line in ("mkdir -p .claude", "mkdir .claude", "New-Item -ItemType Directory .claude", "cp agent.md .claude/", "cp -r agents .claude/",
                 "tar xf a.tar -C .claude agents/a.md", "mkdir -p ~/.gaia", "rsync -a agents .claude/"):
        assert protected_write_guard.check(line, CWD) is None, line
