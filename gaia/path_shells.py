"""The shells Codex takes by name from PATH, and the PATH folders where a sandboxed process could put one."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Iterable, Mapping

# codex-rs/shell-command/src/shell_detect.rs, rust-v0.178.0.
SHELL_NAMES = frozenset({"bash", "sh", "zsh", "pwsh", "powershell", "cmd"})
_WINDOWS_SHELLS_IN_USE = ("pwsh", "powershell", "cmd")
_POSIX_SHELLS_IN_USE = ("bash", "sh")
_PROGRAM_SUFFIXES = frozenset({
    "com", "exe", "bat", "cmd", "vbs", "vbe", "js", "jse", "wsf", "wsh", "msc", "ps1",
})
_ANCESTOR_DEPTH = 12
# @npmcli/run-script lib/set-path.js, npm 11.6.2.
_NPM_LAST_ENTRY = "node-gyp-bin"


def names_shell(name: str) -> bool:
    """Whether a file called *name* answers to a shell's name, in any case and with any suffix Windows runs."""
    stem, dot, suffix = name.split(":", 1)[0].rstrip(". ").lower().partition(".")
    return stem in SHELL_NAMES and (not dot or suffix in _PROGRAM_SUFFIXES)


def on_codex() -> bool:
    """Whether this process is a Gaia hook Codex runs, or a shell Codex started."""
    return os.environ.get("GAIA_HOST") == "codex" or bool(os.environ.get("CODEX_THREAD_ID"))


def _is_powershell_home(folder: str) -> bool:
    return os.path.isfile(os.path.join(folder, "System.Management.Automation.dll")) or \
        os.path.normcase(folder).rstrip("\\").endswith(os.path.normcase("WindowsPowerShell\\v1.0"))


def _codex_ancestor_path() -> str | None:
    pid = os.getppid()
    for _ in range(_ANCESTOR_DEPTH):
        if pid <= 1:
            return None
        try:
            started = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0]
            if os.path.basename(started).startswith(b"codex"):
                for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                    if entry.startswith(b"PATH="):
                        return os.fsdecode(entry[5:])
            pid = int(Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            return None
    return None


def codex_path() -> str:
    """The PATH Codex looks its shells up in, which the shell that runs a hook has changed: a Linux login shell
    may reset it, and each PowerShell puts its own folder first."""
    own = os.environ.get("PATH", "")
    if sys.platform == "win32":
        entries = own.split(os.pathsep)
        while entries and _is_powershell_home(entries[0]):
            entries.pop(0)
        return os.pathsep.join(entries)
    return _codex_ancestor_path() or own


def terminal_path(env: Mapping[str, str]) -> str:
    """The PATH of the terminal that ran `gaia`: when npx or an npm script ran it, without the entries npm put first.

    npm closes its own entries with one ``node-gyp-bin`` folder, and the terminal's PATH follows it whole, so a
    ``node_modules/.bin`` the user added stays. Inside a shell npm opened, npm's entries are that terminal's.
    """
    path = env.get("PATH", "")
    script = env.get("npm_lifecycle_script", "").split()
    if not script or script[0].strip("\"'") != "gaia":
        return path
    entries = path.split(os.pathsep)
    closing = next((i for i, entry in enumerate(entries) if os.path.basename(entry) == _NPM_LAST_ENTRY), None)
    return path if closing is None else os.pathsep.join(entries[closing + 1:])


def path_folders(path: str, cwd: str) -> list[str]:
    """The folders *path* names, absolute against *cwd*, which an empty entry stands for."""
    return [os.path.join(cwd, entry.strip('"')) for entry in path.split(os.pathsep)] if path else []


def _identity(folder: str) -> str:
    return os.path.normcase(os.path.realpath(folder))


def _activation_adds(folder: str) -> bool:
    parent, name = os.path.split(folder)
    return (name.lower() in ("bin", "scripts") and os.path.isfile(os.path.join(parent, "pyvenv.cfg"))) or \
        (name == ".bin" and os.path.basename(parent) == "node_modules")


def is_path_folder(folder: str, cwd: str, path: str) -> bool:
    """Whether *folder* is on *path*, or one that activating its project puts there."""
    real = _identity(folder)
    return _activation_adds(real) or real in {_identity(entry) for entry in path_folders(path, cwd)}


def sandbox_writable(workspace: Path, data_folder: Path, env: dict | None = None) -> list[Path]:
    """The folders Gaia's Codex config lets a sandboxed process write: the workspace, Gaia's data folder and temp."""
    env = dict(os.environ) if env is None else env
    roots = [workspace, data_folder, Path(tempfile.gettempdir()), Path("/tmp")]
    roots += [Path(env[key]) for key in ("TMPDIR", "TEMP", "TMP") if env.get(key)]
    return [Path(os.path.realpath(root)) for root in roots]


def _files(folder: str) -> list[str]:
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def _named(folders: Iterable[str]) -> str:
    return ", ".join(dict.fromkeys(folders))


def exposure(workspace: Path, data_folder: Path, path: str, platform: str = sys.platform) -> str:
    """What on *path* lets a sandboxed process stand in for a shell Codex runs, and what to do; "" when nothing does."""
    folders = path_folders(path, str(workspace))
    writable = sandbox_writable(workspace, data_folder)
    can_write = {folder for folder in folders
                 if any(Path(os.path.realpath(folder)).is_relative_to(root) for root in writable)}
    in_use, suffix = (_WINDOWS_SHELLS_IN_USE, ".exe") if platform == "win32" else (_POSIX_SHELLS_IN_USE, "")
    real_at = {shell: next((i for i, folder in enumerate(folders) if folder not in can_write
                            and os.path.isfile(os.path.join(folder, shell + suffix))), len(folders)) for shell in in_use}
    findings = []
    planted = [os.path.join(folder, name) for folder in dict.fromkeys(folders) if folder in can_write
               for name in _files(folder) if names_shell(name)]
    if planted:
        findings.append(
            f"{_named(planted)} has a shell's name in a folder on PATH that Codex can write, so Codex can run it in "
            "place of the real shell, outside its sandbox and before Gaia's hooks. Delete it unless you put it there.")
    ahead = [folder for i, folder in enumerate(folders) if folder in can_write and i < max(real_at.values())]
    if ahead:
        findings.append(
            f"Codex can write {_named(ahead)}, which PATH lists before the real {', '.join(in_use)}. A file with a "
            "shell's name put there would run outside Codex's sandbox. Start Codex from a terminal where that folder "
            "is not on PATH, for example with the venv deactivated, or list it after the system folders.")
    if platform == "win32" and real_at["pwsh"] == len(folders):
        findings.append(
            "No PowerShell 7 (pwsh) is on PATH, so Codex would take one from any folder on it. Install PowerShell 7, "
            "or add its folder, usually C:\\Program Files\\PowerShell\\7, to PATH, and restart Codex.")
    return " ".join(findings)
