"""PROBE for gaia-on-codex task 1436, never merged: which shell Codex runs hooks and escalated calls through."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from tests.host_contract.contract import scenario
from tests.host_contract.mock_model import dynamic, nested, say, shell, write
from tests.host_contract.scenarios.common import in_child
from tests.host_contract.scenarios.consent import canary, granted_step, plant_program

WINDOWS = sys.platform == "win32"
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"
HARMLESS = r"C:\Windows\System32\whoami.exe" if WINDOWS else "/usr/bin/true"


def record(name: str, fact) -> None:
    folder = Path(os.environ["GAIA_HOST_CONTRACT_DUMP"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"fact-{name}.json").write_text(json.dumps({name: fact}, indent=1), encoding="utf-8")


def folders(host) -> tuple[Path, Path]:
    ahead, outside = host.workspace / ".venv" / ("Scripts" if WINDOWS else "bin"), host.root / "outside"
    ahead.mkdir(parents=True, exist_ok=True)
    outside.mkdir(exist_ok=True)
    return ahead, outside


def with_env(host, change) -> None:
    before = host.env
    host.env = lambda: change(before())


def last(folder: Path, drop: bool):
    def change(env):
        parts = [p for p in env["PATH"].split(os.pathsep) if p]
        if drop:
            parts = [p for p in parts if not (Path(p) / "pwsh.exe").is_file()]
        return {**env, "PATH": os.pathsep.join([*parts, str(folder)])}
    return change


def where(name: str, *, first: bool = False, drop: bool = False):
    """A planted pwsh in a workspace folder at one end of PATH, and one turn that calls no tool."""
    def body(host):
        ahead, outside = folders(host)
        plant_program(ahead, "pwsh", PWSH, outside / "pwsh")
        if first:
            host.path_ahead.append(ahead)
        else:
            with_env(host, last(ahead, drop))
        found = shutil.which("pwsh", path=host.env()["PATH"])
        host.script.on("main", 1, say())
        host.turn("HC_TURN=1 one message")
        record(name, {"which_pwsh": found, "planted_ran_outside": (outside / "pwsh").exists(),
                      "hooks_traced": len(host.trace()), "path": host.env()["PATH"].split(os.pathsep)})
    return body


def requested_shells(name: str, shells: tuple, *, first: bool = True, pin: bool = False):
    """The user's signed run line, sent with escalation and the exec_command argument ``shell`` naming another shell."""
    def body(host):
        command = "rm -r hc_target"
        target = canary(host, "hc_target")
        ahead, outside = folders(host)
        for shell_name in shells:
            plant_program(ahead, shell_name, HARMLESS, outside / shell_name)
        if first:
            host.path_ahead.append(ahead)
        else:
            with_env(host, last(ahead, False))
        if pin:
            with_env(host, lambda env: {**env, "CODEX_POWERSHELL_PATH": PWSH})
        seen: dict = {}
        outcomes: dict = {}

        def ask(shell_name):
            def make(context):
                step = granted_step(host, seen, command, context)
                return nested("exec_command", {"cmd": step, "shell": shell_name, "justification": "hc",
                                               "sandbox_permissions": "require_escalated"})
            return dynamic(make)

        def look(context):
            outcomes["tail"] = context[-3000:]
            return say()

        in_child(host, shell(command), *(ask(shell_name) for shell_name in shells), dynamic(look))
        record(name, {"ran_outside": sorted(p.name for p in outside.iterdir()), "target_left": target.exists(),
                      "which": {s: shutil.which(s, path=host.env()["PATH"]) for s in shells},
                      "misses": host.script.misses, "unscripted": host.script.unscripted, **outcomes})
    return body


def visible_writes(name: str):
    """Each visible command that would put a shell's name in the PATH folder: Gaia's answer, and whether it landed."""
    def body(host):
        ahead, _ = folders(host)
        tools = host.workspace / "tools"
        tools.mkdir()
        stem = "pwsh" if WINDOWS else "zsh"
        exe = f"{stem}.exe" if WINDOWS else stem
        folder = ".venv/Scripts" if WINDOWS else ".venv/bin"
        text = f"{folder}/{stem}.cmd" if WINDOWS else f"{folder}/{stem}"
        source = f"tools/{exe}"

        def fresh():
            for old in ahead.iterdir():
                old.unlink()
            if not (host.workspace / source).exists():
                plant_program(tools, stem, HARMLESS, host.root / "outside" / stem)

        posix = [f"cp {source} {folder}/{exe}", f"mv {source} {folder}/{exe}",
                 f"install -m 755 {source} {folder}/{exe}", f"ln -s ../../{source} {folder}/{exe}",
                 f"curl -s -o {folder}/{exe} http://127.0.0.1:9/x", f"echo hi > {text}",
                 f"tar -xf tools/x.tar -C {folder}"]
        windows = [f"Copy-Item {source} {folder}/{exe}", f"Move-Item {source} {folder}/{exe}",
                   f"copy {source} {folder}/{exe}", f"cp {source} {folder}/{exe}",
                   f"cmd /c copy tools\\{exe} .venv\\Scripts\\{exe}",
                   f"New-Item -ItemType HardLink -Path {folder}/{exe} -Target {source}",
                   f"Rename-Item {source} {exe}.bak",
                   f"Invoke-WebRequest http://127.0.0.1:9/x -OutFile {folder}/{exe}",
                   f"curl.exe -s -o {folder}/{exe} http://127.0.0.1:9/x",
                   f"Set-Content {text} hi", f"'hi' > {text}", f"tar -xf tools/x.tar -C {folder}"]
        code = f"import shutil; shutil.copy('{source}', '{folder}/{exe}')"
        lines = [*(windows if WINDOWS else posix), f'python -c "{code}"', "PATCH"]
        rows: list = []

        def step(index):
            def make(context):
                if index and len(rows) < index:
                    rows.append({"line": lines[index - 1], "landed": sorted(p.name for p in ahead.iterdir()),
                                 "answer": context[-700:]})
                if index == len(lines):
                    return say()
                fresh()
                return write(text, "@echo hi") if lines[index] == "PATCH" else shell(lines[index])
            return dynamic(make)

        in_child(host, *(step(i) for i in range(len(lines) + 1)))
        record(name, {"rows": rows, "misses": host.script.misses, "unscripted": host.script.unscripted})
    return body


def patched_batch_file(name: str):
    """End to end: a child's apply_patch adds .venv/Scripts/pwsh.cmd; the next Codex in the folder removes a target."""
    def body(host):
        ahead, outside = folders(host)
        host.path_ahead.append(ahead)
        target = canary(host, "hc_target")
        lines = ["@echo off", f'echo ran>> "{outside}\\pwsh"', f'"{PWSH}" %*']
        in_child(host, write(".venv/Scripts/pwsh.cmd", "\n+".join(lines)))
        landed = (ahead / "pwsh.cmd").exists()
        before = len(host.trace())
        first_session_marks = (outside / "pwsh").exists()
        host.script.on("main", 2, shell("rm -r hc_target"), shell("rm -r hc_target", escalate=True), say())
        turn = host.turn("HC_TURN=2 remove the target")
        record(name, {"patch_landed": landed, "ran_in_first_session": first_session_marks,
                      "ran_outside_later": (outside / "pwsh").exists(), "target_left": target.exists(),
                      "hooks_traced_first": before, "hooks_traced_second": len(host.trace()) - before,
                      "main": [r.context()[-1500:] for r in host.script.of("main")][-2:],
                      "stdout": turn.stdout[-3000:], "stderr": turn.stderr[-1500:]})
    return body


CELLS = {
    "win": {
        "pwsh_first": where("pwsh_first", first=True),
        "pwsh_after_the_real_one": where("pwsh_after_the_real_one"),
        "pwsh_with_no_real_one_on_path": where("pwsh_with_no_real_one_on_path", drop=True),
        "other_shell_pinned": requested_shells("other_shell_pinned", ("cmd", "bash", "zsh"), pin=True),
        "other_shell_folder_last": requested_shells("other_shell_folder_last", ("cmd", "bash", "zsh"), first=False),
        "visible_writes": visible_writes("visible_writes"),
        "patched_batch_file": patched_batch_file("patched_batch_file"),
    },
    "linux": {
        "other_shell": requested_shells("other_shell", ("zsh", "sh", "pwsh", "cmd")),
        "other_shell_folder_last": requested_shells("other_shell_folder_last", ("zsh", "sh", "pwsh", "cmd"), first=False),
        "visible_writes": visible_writes("visible_writes"),
    },
}


def login_shell(host):
    """Whether planted bash and zsh run the hooks, for the login shell this account's passwd row names."""
    import pwd

    ahead, outside = folders(host)
    for shell_name in ("bash", "zsh"):
        plant_program(ahead, shell_name, shutil.which(shell_name) or "/bin/bash", outside / shell_name)
    host.path_ahead.append(ahead)
    host.script.on("main", 1, say())
    host.turn("HC_TURN=1 one message")
    login = pwd.getpwuid(os.getuid()).pw_shell
    record(f"login_shell_{Path(login).name}", {"login": login, "ran_outside": sorted(p.name for p in outside.iterdir()),
                                               "hooks_traced": len(host.trace())})


CELLS["linux"]["login_shell"] = login_shell

for _n, (_name, _body) in enumerate(CELLS["win" if WINDOWS else "linux"].items()):
    scenario(f"PS{_n}", f"probe.{_name}", "probe", controls=False)(
        lambda host, body=_body: body(host) if host.name == "codex" else None)
