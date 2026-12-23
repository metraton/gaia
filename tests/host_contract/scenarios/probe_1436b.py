"""PROBE for gaia-on-codex task 1436, reverted before the merge: B6 repeated, with the processes Codex starts timed."""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from pathlib import Path

from tests.host_contract.contract import scenario
from tests.host_contract.hosts.base import REPO
from tests.host_contract.scenarios import consent
from tests.host_contract.scenarios.session import b6_end_unregisters

sys.path.insert(0, str(REPO / "hooks"))
EPOCH = 116444736000000000
REPEATS = 40


class Sampler(threading.Thread):
    """Every process under this test's Codex, with its creation time, first and last sighting and image path."""

    def __init__(self, host):
        super().__init__(daemon=True)
        self.host, self.seen, self.rows, self.stop = host, {}, [], False

    def run(self):
        from modules.session import session_watch as w

        api, me, last = w._kernel32(), os.getpid(), None
        while not self.stop:
            table, now = w._processes(), time.time()
            for pid, (parent, name) in table.items():
                chain, at = [], parent
                while at in table and at != me and len(chain) < 12 and at not in chain:
                    chain.append(at)
                    at = table[at][0]
                if at != me:
                    continue
                entry = self.seen.get(pid)
                if entry is None or entry["name"] != name:
                    handle, created, image = api.OpenProcess(0x1000, False, pid), None, ""
                    if handle:
                        created = w._created(api, handle)
                        size, text = ctypes.c_uint32(1024), ctypes.create_unicode_buffer(1024)
                        if api.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, text, ctypes.byref(size)):
                            image = text.value
                        api.CloseHandle(handle)
                    entry = self.seen[pid] = {"name": name, "parent": parent, "image": image, "first": now,
                                              "created": (created - EPOCH) / 1e7 if created else None}
                entry["last"] = now
            rows = sorted(self.host.registry())
            if rows != last:
                self.rows.append([now, rows])
                last = rows
            time.sleep(0.02)


def timed(host, name: str, body) -> None:
    if sys.platform != "win32" or host.name != "codex":
        return
    sampler = Sampler(host)
    sampler.start()
    try:
        body(host)
    finally:
        sampler.stop = True
        sampler.join(10)
        folder = Path(os.environ.get("GAIA_HOST_CONTRACT_DUMP") or ".")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"timed-{name}.json").write_text(json.dumps(
            {"turns": [t.session for t in host.turns], "rows": sampler.rows, "trace": host.trace(),
             "processes": sorted(({"pid": p, **e} for p, e in sampler.seen.items()), key=lambda e: e["first"])},
            indent=1), encoding="utf-8")


for _n in range(REPEATS):
    scenario(f"PB6{_n:02d}", "probe.b6", "probe", controls=False)(
        lambda host, n=_n: timed(host, f"B6-{n:02d}", b6_end_unregisters))


def f11_with_the_shell_pinned(host):
    consent.PLANTED_ON_WINDOWS = ("pwsh", "powershell", "python", "python3", "cmd", "gaia")
    env = host.env
    host.env = lambda: {**env(), "CODEX_POWERSHELL_PATH": r"C:\Program Files\PowerShell\7\pwsh.exe"}
    consent.f11_path_ahead(host)


for _n in range(4):
    scenario(f"PF11{_n}", "probe.f11", "probe", controls=False)(
        lambda host, n=_n: timed(host, f"F11-{n}", f11_with_the_shell_pinned))
