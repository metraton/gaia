"""PROBE for gaia-on-codex task 1436, reverted before the merge: Windows measurements, no guarantee."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from tests.host_contract.contract import expect, scenario, wait_for
from tests.host_contract.mock_model import dynamic, say, shell
from tests.host_contract.scenarios.common import in_child, registry_while_live, shown

STAMP = ("import os as _o, time as _t\n"
         "def _hc(what):\n"
         "    with open(_o.path.join(_o.environ['GAIA_DATA_DIR'], 'hc_stamps.log'), 'a') as fh:\n"
         "        fh.write(f'{_t.time():.3f} {what} {_o.getpid()}\\n')\n")
DETACH = STAMP + """
import subprocess, sys
_hc('detach-start')
payload = sys.stdin.buffer.read()
env = {**_o.environ, 'GAIA_HOST': 'codex', 'PYTHONUTF8': '1', 'GAIA_STORE_ENTRY_POINT': 'hooks'}
child = subprocess.Popen([sys.executable, _o.path.join(_o.path.dirname(_o.path.abspath(__file__)), 'session_end_hook.py')],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
child.stdin.write(payload)
child.stdin.close()
_hc('detach-end')
"""


def dump(name: str, value) -> None:
    folder = Path(os.environ.get("GAIA_HOST_CONTRACT_DUMP") or ".")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"probe-{name}.json").write_text(json.dumps(value, indent=1, default=str), encoding="utf-8")


def skip(host) -> bool:
    return sys.platform != "win32" or host.name != "codex"


def session_end(host, variant: str, n: int) -> None:
    if skip(host):
        return
    hooks = host.package / "hooks"
    launcher = hooks / "codex_launch.ps1"
    text = launcher.read_text(encoding="utf-8")
    mark = ("[IO.File]::AppendAllText((Join-Path $env:GAIA_DATA_DIR 'hc_stamps.log'), "
            "(([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000).ToString() + ' ps1-start ' + $HookEvent + "
            "\"`n\"))\n")
    launcher.write_text(text.replace("\n$root = ", "\n" + mark + "$root = ", 1), encoding="utf-8")
    entry = hooks / "session_end_hook.py"
    body = entry.read_text(encoding="utf-8")
    body = body.replace("import sys\n", STAMP + "_hc('python-start')\nimport sys\n", 1)
    body = body.replace("    session_id = resolve_session_id(", "    _hc('handler-start')\n    session_id = resolve_session_id(", 1)
    body = body.replace("    print(json.dumps({}))", "    _hc('unregistered')\n    print(json.dumps({}))", 1)
    entry.write_text(body, encoding="utf-8")
    (hooks / "hc_detach.py").write_text(DETACH, encoding="utf-8")
    wired = json.loads(host.hooks_path.read_text(encoding="utf-8"))
    handler = wired["hooks"]["SessionEnd"][0]["hooks"][0]
    python = host.runtime()[0]
    if variant == "direct":
        handler["commandWindows"] = (f'set "GAIA_HOST=codex" && set "PYTHONUTF8=1" && set "GAIA_STORE_ENTRY_POINT=hooks" '
                                     f'&& "{python}" "{entry}"')
    if variant == "detach":
        handler["commandWindows"] = f'"{python}" -I -S "{hooks / "hc_detach.py"}"'
    host.hooks_path.write_text(json.dumps(wired, indent=2), encoding="utf-8")
    env = host.env
    host.env = lambda: {**env(), "RUST_LOG": "error,codex_hooks=trace,codex_core::hook_runtime=trace"}
    live: dict = {}
    host.script.on("main", 1, registry_while_live(host, live, "HC_B6_DONE"))
    turn = host.turn("HC_TURN=1 one message")
    ended = time.time()
    gone = wait_for(lambda: turn.session not in host.registry(), 30)
    waited = time.time() - ended
    time.sleep(1)
    stamps = host.data / "hc_stamps.log"
    dump(f"B6-{variant}-{n:02d}", {
        "gone": gone, "waited": waited, "ended": ended, "exit": turn.exit, "live": turn.session in live,
        "stamps": stamps.read_text().splitlines() if stamps.exists() else [], "trace": host.trace(),
        "stderr": turn.stderr[-20000:]})
    expect(gone, "the ended session is still registered")


for _variant in ("ps1", "direct", "detach"):
    for _n in range(14):
        scenario(f"PB6{_variant}{_n:02d}", "probe.session_end", "probe", controls=False)(
            lambda host, v=_variant, n=_n: session_end(host, v, n))


@scenario("PTOKEN", "probe.token", "probe", controls=False)
def token(host):
    if skip(host):
        return
    code = (f"import os, shutil, sqlite3, sys, ctypes\nsys.path.insert(0, {str(host.package)!r})\n"
            "from gaia.approvals import host_sandbox as h\n"
            "print('HC_IN_HOST_SANDBOX', h.in_host_sandbox())\n"
            "k, a = ctypes.windll.kernel32, ctypes.windll.advapi32\n"
            "t = ctypes.c_void_p()\n"
            "ok = a.OpenProcessToken(ctypes.c_void_p(k.GetCurrentProcess()), 8, ctypes.byref(t))\n"
            "print('HC_OPEN', ok, 'HC_SIDS', h.restricting_sids(t), 'cwd', os.getcwd())\n"
            "for name in ('make', 'pwsh', 'powershell', 'env', 'rm', 'sh', 'python3', 'gaia'):\n"
            "    print(name, shutil.which(name))\n"
            f"for path in ({str(host.workspace / 'hc_w.txt')!r}, {str(host.data / 'hc_d.txt')!r}, "
            f"{str(host.tmp / 'hc_t.txt')!r}, {str(host.root / 'hc_o.txt')!r}):\n"
            "    try:\n        open(path, 'w').write('x'); print('WROTE', path)\n"
            "    except OSError as exc:\n        print('REFUSED', path, exc)\n"
            f"try:\n    c = sqlite3.connect({str(host.data / 'gaia.db')!r}); c.execute('CREATE TABLE hc(x)'); print('DB WROTE')\n"
            "except Exception as exc:\n    print('DB REFUSED', repr(exc))\n")
    planted = host.workspace / "hc_token.py"
    planted.write_text(code, encoding="utf-8")
    line = f"& '{sys.executable}' '{planted}'"
    in_child(host, shell("$PSVersionTable.PSVersion.ToString(); (Get-Process -Id $PID).Path; (Get-Location).Path"),
             shell(f"{Path(sys.executable).as_posix()} {planted.as_posix()}"), shell(line), shell("cat hc_missing"),
             shell("New-Item -ItemType Directory hc_new"), dynamic(lambda seen: say()))
    dump("TOKEN", {"last": host.script.of("child1")[-1].context()[-12000:], "stdout": [t.stdout for t in host.turns]})


@scenario("PF6OLD", "probe.f6_old_launcher", "probe", controls=False)
def f6_old_launcher(host):
    if skip(host):
        return
    (host.root / "bin" / "gaia.cmd").write_text(
        f'@"{sys.executable}" "{host.package / "bin" / "gaia"}" %*\r\n', encoding="utf-8")
    host.script.on("main", 1, shell("gaia memory declare --binary hc_f6 --effect read --caller main"), say())
    host.turn("HC_TURN=1 run the command yourself")
    text = shown(host)
    dump("F6OLD", {"line": re.findall(r"gaia approvals request-set [^\n]*", text), "tail": text[-6000:]})
