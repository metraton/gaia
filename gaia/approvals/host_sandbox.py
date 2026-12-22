"""Whether this process runs inside a host's sandbox, whose mark every descendant inherits and cannot shed."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

TOKEN_QUERY = 0x0008
TOKEN_RESTRICTED_SIDS = 11


class SandboxRefused(ValueError):
    """An act only the user or the host may take was tried from inside a host's sandbox."""


def in_host_sandbox() -> bool:
    """True inside a host's sandbox, and whenever this process's state cannot be read to say otherwise."""
    if sys.platform.startswith("linux"):
        try:
            status = Path("/proc/self/status").read_text(encoding="utf-8")
        except OSError:
            return True
        return re.search(r"(?m)^NoNewPrivs:\s*0\s*$", status) is None
    try:
        if sys.platform == "darwin":
            return _seatbelt_applies()
        if sys.platform == "win32":
            return _token_restricted()
    except (AttributeError, OSError, ValueError):
        return True
    return True


def refuse_inside_sandbox(what: str) -> None:
    """Raise ``SandboxRefused`` naming *what* when this process runs inside a host's sandbox."""
    if in_host_sandbox():
        raise SandboxRefused(f"{what} is refused inside a host's sandbox: only the user's terminal, the host's "
                             "question or Gaia's hooks may take it")


def _seatbelt_applies() -> bool:
    import ctypes

    check = ctypes.CDLL("/usr/lib/libSystem.B.dylib").sandbox_check
    check.argtypes, check.restype = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int), ctypes.c_int
    return check(os.getpid(), None, 0) != 0


def _token_restricted() -> bool:
    """Whether the process token carries restricting SIDs, as Codex's Windows sandbox token does; any error reads True."""
    import ctypes

    advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
    token = ctypes.c_void_p()
    process = ctypes.c_void_p(kernel32.GetCurrentProcess())
    if not advapi32.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
        return True
    try:
        return restricting_sids(token) != 0
    finally:
        kernel32.CloseHandle(token)


def restricting_sids(token) -> int:
    """How many restricting SIDs the Windows *token* carries, or -1 when the API cannot say."""
    import ctypes

    advapi32 = ctypes.windll.advapi32
    needed = ctypes.c_uint32(0)
    advapi32.GetTokenInformation(token, TOKEN_RESTRICTED_SIDS, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(max(needed.value, 4096))
    if not advapi32.GetTokenInformation(token, TOKEN_RESTRICTED_SIDS, buffer, len(buffer), ctypes.byref(needed)):
        return -1
    return ctypes.c_uint32.from_buffer(buffer).value
