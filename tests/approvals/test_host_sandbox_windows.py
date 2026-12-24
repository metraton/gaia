"""The Windows sandbox reading against the real token API: an ordinary process approves, a restricted token reads sandboxed."""

from __future__ import annotations

import ctypes
import sys

import pytest

from gaia.approvals import host_sandbox

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Windows token API")

TOKEN_DUPLICATE = 0x0002


class SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


def test_an_ordinary_windows_process_reads_unsandboxed_and_may_approve():
    assert host_sandbox.in_host_sandbox() is False
    host_sandbox.refuse_inside_sandbox("approving a test request")


def test_a_restricted_copy_of_this_processs_token_reads_sandboxed():
    advapi32, kernel32 = ctypes.windll.advapi32, ctypes.windll.kernel32
    own, restricted, everyone = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    assert advapi32.OpenProcessToken(ctypes.c_void_p(kernel32.GetCurrentProcess()),
                                     TOKEN_DUPLICATE | host_sandbox.TOKEN_QUERY, ctypes.byref(own))
    assert advapi32.ConvertStringSidToSidW("S-1-1-0", ctypes.byref(everyone))
    entry = SidAndAttributes(everyone, 0)
    try:
        assert advapi32.CreateRestrictedToken(own, 0, 0, None, 0, None, 1, ctypes.byref(entry),
                                              ctypes.byref(restricted)), kernel32.GetLastError()
        assert host_sandbox.restricting_sids(own) == 0
        assert host_sandbox.restricting_sids(restricted) == 1
    finally:
        for handle in (own, restricted):
            if handle.value:
                kernel32.CloseHandle(handle)
        kernel32.LocalFree(everyone)
