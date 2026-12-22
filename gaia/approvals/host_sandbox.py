"""Whether this process runs inside a host's sandbox, whose mark every descendant inherits and cannot shed."""

from __future__ import annotations

import os
import sys

TOKEN_QUERY = 0x0008
TOKEN_RESTRICTED_SIDS = 11
PR_GET_SECCOMP = 21
PR_GET_NO_NEW_PRIVS = 39
INITIAL_USER_NAMESPACE = 0xEFFFFFFD
MARKS = {
    "linux": "no_new_privs together with a seccomp filter, in a child user namespace or beside a recorded Codex "
             "session",
    "darwin": "a Seatbelt profile",
    "win32": "a token with restricting SIDs",
}


class SandboxRefused(ValueError):
    """An act only the user or the host may take was tried from inside a host's sandbox."""


def in_host_sandbox() -> bool:
    """True inside a host's sandbox, and whenever this process's state cannot be read to say otherwise.

    On Linux both marks are also what a container started with no-new-privileges carries, so under both the user
    namespace decides: Codex's bubblewrap sandbox runs in a child one, a rootful container in the initial one. In
    the initial one the record decides, since Codex can sandbox without a namespace: a Codex session in the
    session registry, or a registry that cannot be read, is read as sandboxed.
    """
    try:
        if sys.platform.startswith("linux"):
            no_new_privs, seccomp = _linux_marks()
            if no_new_privs == 0 or seccomp == 0:
                return False
            return not _initial_user_namespace() or _codex_recorded()
        if sys.platform == "darwin":
            return _seatbelt_applies()
        if sys.platform == "win32":
            return _token_restricted()
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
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


def _initial_user_namespace() -> bool:
    """Whether this process runs in the kernel's initial user namespace, whose inode number is fixed."""
    return os.stat("/proc/self/ns/user").st_ino == INITIAL_USER_NAMESPACE


def _codex_recorded() -> bool:
    """Whether a session registry beside the store, or in Gaia's data folder, records a Codex session; a registry
    that exists and cannot be read raises, which reads as sandboxed."""
    import json

    from gaia.paths import data_dir, db_path

    for folder in {db_path().parent, data_dir()}:
        try:
            text = (folder / "session_registry.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        sessions = json.loads(text)["sessions"]
        if not isinstance(sessions, dict):
            raise ValueError("the session registry holds no sessions table")
        if any(isinstance(row, dict) and row.get("host") == "codex" for row in sessions.values()):
            return True
    return False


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
