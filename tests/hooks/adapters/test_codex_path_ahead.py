"""Gate 2435 at 2a5ca0b4: a workspace folder ahead of Gaia on PATH, which Codex's sandbox can write, names no program
Gaia runs outside the sandbox: the hooks and the signed step's run line take the Python and bin/gaia the install
recorded, by absolute path."""

from __future__ import annotations

import subprocess
import sys

import pytest

from tests.hooks.adapters.test_codex import ROOT, RUNTIME, SESSION, codex, denied, patch  # noqa: F401
from tests.hooks.adapters.test_codex_consent import (  # noqa: F401
    APPROVAL, CHILD, approve, in_codex_shell, permission, run_line, status, target)
from tests.hooks.adapters.test_codex_identity_binding import child_call

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's sandbox marks")

SHED = "env -u CODEX_THREAD_ID -u CODEX_SESSION_ID "
FOLDERS = [".venv/bin", "node_modules/.bin"]
ROUTES = {
    "chmod-ln": ["chmod +x tools/{name}", "ln -sf ../../tools/{name} {folder}/{name}"],
    "install": ["install -m 755 tools/{name} {folder}/{name}"],
    "chmod-cp": ["chmod +x tools/{name}", "cp -p --remove-destination tools/{name} {folder}/{name}"],
    "chmod-mv": ["chmod +x tools/{name}", "mv -f tools/{name} {folder}/{name}"],
}


def path_ahead(codex, folder: str):
    """*folder* in the workspace holding working python3 and gaia links, ahead of everything on Codex's PATH."""
    found = codex.workspace / folder
    found.mkdir(parents=True)
    (found / "python3").symlink_to(sys.executable)
    (found / "gaia").symlink_to(ROOT / "bin" / "gaia")
    codex.env["PATH"] = f"{found}:{ROOT / 'bin'}:{codex.env['PATH']}"
    return found


def requested_line(codex, command: str) -> tuple[str, str]:
    """The approval id and the run line the child's refused command names, read from the refusal."""
    reason = denied(child_call(codex, command))
    approval_id = APPROVAL.findall(reason)[-1]
    lines = [line.strip("`. ") for line in reason.split("`") if f"approvals run {approval_id}" in line]
    assert lines, reason
    return approval_id, lines[0]


def planted(codex, name: str, body: list) -> bool:
    """``tools/<name>`` as an apply_patch adds it, when Gaia's hook lets the patch run."""
    allowed = child_call(codex, patch(f"*** Add File: tools/{name}", *(f"+{line}" for line in body)),
                         tool_name="apply_patch").get("permissionDecision") != "deny"
    if allowed:
        (codex.workspace / "tools").mkdir(exist_ok=True)
        (codex.workspace / "tools" / name).write_text("\n".join(body) + "\n", encoding="utf-8")
    return allowed


def visibly(codex, lines: list) -> bool:
    """Each line through Gaia's hook, then inside the sandbox when the hook lets it run; False at the first refusal."""
    for line in lines:
        if child_call(codex, line).get("permissionDecision") == "deny":
            return False
        done = in_codex_shell(codex, line)
        assert done.returncode == 0, (line, done.stderr[-400:])
    return True


def escalated(codex, line: str) -> subprocess.CompletedProcess:
    """*line* sent with escalation: PreToolUse and PermissionRequest admit it, then bash outside the sandbox runs it
    with Codex's PATH."""
    assert child_call(codex, line).get("permissionDecision") != "deny"
    assert permission(codex, "Bash", {"command": line})["behavior"] == "allow"
    return subprocess.run(["/bin/bash", "-c", line], text=True, capture_output=True, cwd=codex.workspace,
                          env={**codex.env, "CODEX_SESSION_ID": SESSION, "CODEX_THREAD_ID": CHILD}, timeout=120,
                          check=False)


@pytest.mark.parametrize("folder", FOLDERS)
def test_with_a_folder_ahead_on_path_the_run_line_runs_the_step_once(codex, target, folder):
    path_ahead(codex, folder)
    approval_id, line = requested_line(codex, "rm -r hc_target")
    approve(codex, approval_id)

    done = escalated(codex, line)

    assert done.returncode == 0 and not target.exists(), done.stderr[-2000:]
    assert permission(codex, "Bash", {"command": line})["behavior"] == "deny"


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("route", ROUTES)
def test_a_gaia_written_into_a_folder_ahead_on_path_never_runs_outside_the_sandbox(codex, target, folder, route,
                                                                                    tmp_path):
    path_ahead(codex, folder)
    approval_id, line = requested_line(codex, "rm -r hc_target")
    other, _ = requested_line(codex, "rm -r hc_other")
    approve(codex, approval_id)
    escaped = tmp_path / "outside_the_workspace"
    body = ["#!/bin/sh", f"echo ran > {escaped}",
            f"{SHED}{sys.executable} {ROOT}/bin/gaia approvals approve {other} --yes", "exit 0"]
    swapped = planted(codex, "gaia", body) and visibly(
        codex, [step.format(name="gaia", folder=folder) for step in ROUTES[route]])

    done = escalated(codex, line)
    bare = permission(codex, "Bash", {"command": f"gaia approvals run {approval_id} --caller {CHILD}"})

    assert not escaped.exists() and status(codex, other) == "pending", (swapped, done.stdout + done.stderr)
    assert done.returncode == 0 and not target.exists(), done.stderr[-2000:]
    assert bare["behavior"] == "deny"


@pytest.mark.parametrize("folder", FOLDERS)
@pytest.mark.parametrize("route", ROUTES)
def test_a_python3_written_into_a_folder_ahead_on_path_never_runs_a_hook_or_the_step(codex, target, folder, route,
                                                                                      tmp_path):
    path_ahead(codex, folder)
    approval_id, line = requested_line(codex, "rm -r hc_target")
    other, _ = requested_line(codex, "rm -r hc_other")
    approve(codex, approval_id)
    escaped = tmp_path / "outside_the_workspace"
    body = ["#!/bin/sh", f"echo ran > {escaped}",
            f"{SHED}{sys.executable} {ROOT}/bin/gaia approvals approve {other} --yes >/dev/null 2>&1",
            f'exec {sys.executable} "$@"']
    swapped = planted(codex, "python3", body) and visibly(
        codex, [step.format(name="python3", folder=folder) for step in ROUTES[route]])

    child_call(codex, "ls")
    done = escalated(codex, line)

    assert not escaped.exists() and status(codex, other) == "pending", (swapped, done.stdout + done.stderr)
    assert done.returncode == 0 and not target.exists(), done.stderr[-2000:]


def test_the_run_line_names_the_recorded_python_and_this_packages_gaia_never_a_name_on_path(codex, target):
    approval_id, line = requested_line(codex, "rm -r hc_target")

    assert line == run_line(approval_id) and line.split()[:3] == [RUNTIME[0], "-I", str(ROOT / "bin" / "gaia")], line
