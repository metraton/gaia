"""On Windows, unregister a Codex process's sessions when the process ends, whether or not its SessionEnd hook ran.

Codex kills a SessionEnd hook 3 s after starting the PowerShell that runs it, which can pass before Gaia's code
starts. A SessionStart hook has no such limit, and Codex leaves a finished hook's descendants alone, so
SessionStart starts one watcher per Codex process: this file run with ``--watch <pid> <created>``. It waits for that
process to end and removes the registry rows that name it. It opens no store and runs no command.
"""

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_SNAPSHOT_PROCESSES = 0x2
_QUERY_LIMITED = 0x1000
_SYNCHRONIZE = 0x00100000
_ERROR_INVALID_PARAMETER = 87
_INFINITE = 0xFFFFFFFF
_ANCESTOR_DEPTH = 8
_RECHECK_SECONDS = 1.0


def _kernel32():
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = api.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenProcess.restype = wintypes.HANDLE
    api.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_uint64)] * 4)
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    return api


def _processes() -> dict:
    """Every process as ``{pid: (parent pid, executable name)}``."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    api = _kernel32()
    snapshot = api.CreateToolhelp32Snapshot(_SNAPSHOT_PROCESSES, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return {}
    try:
        entry, found = Entry(), {}
        entry.dwSize = ctypes.sizeof(Entry)
        more = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = api.Process32NextW(snapshot, ctypes.byref(entry))
        return found
    finally:
        api.CloseHandle(snapshot)


def _created(api, handle) -> Optional[int]:
    import ctypes

    times = [ctypes.c_uint64() for _ in range(4)]
    return times[0].value if api.GetProcessTimes(handle, *map(ctypes.byref, times)) else None


def codex_owner() -> Optional[dict]:
    """The nearest Codex above this hook as ``{"pid", "created"}``; None off Windows or when none is found."""
    if sys.platform != "win32":
        return None
    processes, pid = _processes(), os.getpid()
    for _ in range(_ANCESTOR_DEPTH):
        pid = processes.get(pid, (0, ""))[0]
        if "codex" in processes.get(pid, (0, ""))[1].lower():
            break
    else:
        return None
    api = _kernel32()
    handle = api.OpenProcess(_QUERY_LIMITED, False, pid)
    if not handle:
        return None
    try:
        created = _created(api, handle)
    finally:
        api.CloseHandle(handle)
    return {"pid": pid, "created": created} if created else None


def start_watch(owner: dict) -> int:
    """Start the detached watcher of *owner* and return its pid; it carries no right to write Gaia's store."""
    argv = [sys.executable, "-I", str(Path(__file__).resolve()), "--watch", str(owner["pid"]), str(owner["created"])]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
               "close_fds": True, "cwd": os.environ.get("SystemRoot") or None,
               "env": {k: v for k, v in os.environ.items() if k != "GAIA_STORE_ENTRY_POINT"}}
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options).pid
    except PermissionError:
        # A job around Codex may forbid leaving it; Codex still spares what a finished hook leaves behind.
        return subprocess.Popen(argv, creationflags=flags, **options).pid


def ended(owner: dict) -> bool:
    """Wait for *owner* to end; False when Windows cannot say, which leaves its rows to their heartbeat."""
    import ctypes

    api = _kernel32()
    handle = api.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, owner["pid"])
    if not handle:
        return ctypes.get_last_error() == _ERROR_INVALID_PARAMETER
    try:
        created = _created(api, handle)
        if created is None:
            return False
        return created != owner["created"] or api.WaitForSingleObject(handle, _INFINITE) == 0
    finally:
        api.CloseHandle(handle)


def watch(owner: dict) -> None:
    """Remove *owner*'s rows once it ends, again until none is left: a registry write in flight can restore one."""
    from modules.session.session_registry import unregister_owner

    if ended(owner):
        while unregister_owner(owner):
            time.sleep(_RECHECK_SECONDS)


if __name__ == "__main__" and sys.platform == "win32" and sys.argv[1:2] == ["--watch"]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    watch({"pid": int(sys.argv[2]), "created": int(sys.argv[3])})
