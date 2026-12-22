"""Whether this process runs inside a host's sandbox, whose mark every descendant inherits and cannot shed."""

from __future__ import annotations

import os
import sys

TOKEN_QUERY = 0x0008
TOKEN_RESTRICTED_SIDS = 11
PR_GET_SECCOMP = 21
PR_GET_NO_NEW_PRIVS = 39
MARKS = {
    "linux": "no_new_privs together with a seccomp filter, as Codex's sandbox and a container started with "
             "no-new-privileges set both carry",
    "darwin": "a Seatbelt profile",
    "win32": "a token with restricting SIDs",
}


class SandboxRefused(ValueError):
    """An act only the user or the host may take was tried from inside a host's sandbox."""


def in_host_sandbox() -> bool:
    """True inside a host's sandbox, and whenever this process's state cannot be read to say otherwise."""
    try:
        if sys.platform.startswith("linux"):
            no_new_privs, seccomp = _linux_marks()
            return no_new_privs != 0 and seccomp != 0
        if sys.platform == "darwin":
            return _seatbelt_applies()
        if sys.platform == "win32":
            return _token_restricted()
    except (AttributeError, OSError, ValueError):
        return True
    return True


def refuse_inside_sandbox(what: str) -> None:
    """Raise ``SandboxRefused`` naming *what*, the mark that refused it and where it can be taken."""
    if in_host_sandbox():
        mark = next((text for name, text in MARKS.items() if sys.platform.startswith(name)), "an unknown platform")
        raise SandboxRefused(f"{what} is refused here: this process carries {mark}, or its marks cannot be read. "
                             "Approve from a terminal that carries neither, or answer the host's question")


def _linux_marks() -> tuple[int, int]:
    """``(no_new_privs, seccomp mode)`` read by syscall, which a mount over /proc cannot fake."""
    import ctypes

    prctl = ctypes.CDLL(None, use_errno=True).prctl
    marks = (prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0), prctl(PR_GET_SECCOMP, 0, 0, 0, 0))
    if -1 in marks:
        raise OSError(ctypes.get_errno(), "prctl cannot read this process's marks")
    return marks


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
