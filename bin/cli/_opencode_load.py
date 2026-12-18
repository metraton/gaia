"""OpenCode 2's own record of loading Gaia, the server log's ``loading plugin`` line for ``opencode/index.ts``, read from a log file or from a server started in an isolated home."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlparse

LOADED = "loading plugin"
FAILED = ("failed to load plugin", "configured plugin path must be a directory")
_STARTING = "cli starting"
_PAIR = re.compile(r'([\w.]+)=("(?:[^"\\]|\\.)*"|\S*)')
_MARKER_TEXT = (LOADED, *FAILED, _STARTING)
_MARKERS = tuple(marker.encode() for marker in _MARKER_TEXT)


@dataclass(frozen=True)
class LogEvent:
    """One line of the log about one plugin directory: Gaia ``loaded`` or ``failed``."""

    kind: str
    line_no: int
    timestamp: str
    run: str
    host_version: "str | None"
    text: str

    def when(self) -> "datetime | None":
        """The line's timestamp, or None when it does not parse."""
        try:
            return datetime.fromisoformat(self.timestamp.replace("Z", "+00:00"))
        except ValueError:
            return None


def default_log_path(env: "dict | None" = None) -> Path:
    """Where OpenCode 2 writes its log: ``$XDG_DATA_HOME/opencode/log/opencode.log``, else under ``~/.local/share``."""
    env = os.environ if env is None else env
    data = (env.get("XDG_DATA_HOME") or "").strip()
    root = Path(data) if data else Path(env.get("HOME") or Path.home()) / ".local" / "share"
    return root / "opencode" / "log" / "opencode.log"


def _fields(line: str) -> dict:
    fields = {}
    for key, value in _PAIR.findall(line):
        fields[key] = json.loads(value) if value.startswith('"') else value
    return fields


def _as_path(value: str) -> str:
    """A log value naming a file, as a slash path: a ``file://`` URL is decoded, a Windows drive keeps its letter."""
    if value.startswith("file://"):
        value = unquote(urlparse(value).path)
        if re.match(r"/[A-Za-z]:/", value):
            value = value[1:]
    return value.replace("\\", "/").rstrip("/")


def _names(fields: dict, plugin_dir: str) -> bool:
    """True when the line's plugin field is *plugin_dir*, its index.ts, or a file under it."""
    for key in ("id", "entrypoint", "target", "path"):
        value = fields.get(key)
        if isinstance(value, str) and value:
            path = _as_path(value)
            if path == plugin_dir or path.startswith(plugin_dir + "/"):
                return True
    return False


def events_in(lines, plugin_dir) -> "list[LogEvent]":
    """Every load and load failure of *plugin_dir* in *lines* (an iterable of text lines), oldest first."""
    plugin_dir = str(plugin_dir).replace("\\", "/").rstrip("/")
    versions: dict = {}
    found = []
    for number, line in enumerate(lines, 1):
        if not any(marker in line for marker in _MARKER_TEXT):
            continue
        fields = _fields(line)
        message = fields.get("msg") or fields.get("message") or ""
        if message == _STARTING:
            versions[fields.get("run", "")] = fields.get("version")
            continue
        kind = "loaded" if message == LOADED else "failed" if message in FAILED else None
        if kind and _names(fields, plugin_dir):
            run = fields.get("run", "")
            found.append(LogEvent(kind, number, fields.get("timestamp", ""), run, versions.get(run), line.rstrip("\n")))
    return found


def _relevant_lines(path: Path):
    """The lines of *path* that can carry a load, a failure or a server start, decoded; the rest are skipped unread."""
    with path.open("rb") as handle:
        for raw in handle:
            yield raw.decode("utf-8", "replace") if any(m in raw for m in _MARKERS) else ""


@lru_cache(maxsize=8)
def _cached_events(path: str, plugin_dir: str, size: int, mtime_ns: int) -> "tuple[LogEvent, ...]":
    return tuple(events_in(_relevant_lines(Path(path)), plugin_dir))


def log_events(log_path: Path, plugin_dir) -> "list[LogEvent]":
    """The load events of *plugin_dir* in the log file at *log_path*; empty when the file is missing or unreadable."""
    try:
        stat = log_path.stat()
        return list(_cached_events(str(log_path), str(plugin_dir).replace("\\", "/").rstrip("/"),
                                   stat.st_size, stat.st_mtime_ns))
    except OSError:
        return []


def find_binary(env: "dict | None" = None) -> "str | None":
    """The OpenCode 2 binary to start -- ``GAIA_OPENCODE2_BIN`` when set, else ``opencode`` on PATH -- or None when it is missing or not 2.x."""
    env = os.environ if env is None else env
    binary = (env.get("GAIA_OPENCODE2_BIN") or "").strip() or shutil.which("opencode")
    if not binary:
        return None
    try:
        printed = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return binary if re.search(r"(?<![\d.])2\.\d+\.\d+", printed) else None


def isolated_env(root: Path) -> dict:
    """An environment whose home, config, data, cache and state all sit under *root*, so nothing reads or writes the user's OpenCode."""
    home = root / "home"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("OPENCODE", "XDG_", "GAIA_", "CLAUDE"))}
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local" / "share"), XDG_CACHE_HOME=str(home / ".cache"),
               XDG_STATE_HOME=str(home / ".local" / "state"), GAIA_DATA_DIR=str(root / "gaia-data"))
    return env


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for_outcome(log_path: Path, plugin_dir, settle: float, deadline: float) -> None:
    """Return once the log holds a load failure for *plugin_dir*, or *settle* seconds have passed since its 'loading plugin' line."""
    loaded_at = None
    while time.monotonic() < deadline:
        kinds = {e.kind for e in log_events(log_path, plugin_dir)}
        if "failed" in kinds:
            return
        if "loaded" in kinds and loaded_at is None:
            loaded_at = time.monotonic()
        if loaded_at is not None and time.monotonic() - loaded_at >= settle:
            return
        time.sleep(0.25)


def start_server(binary: str, workspace: Path, env: dict, plugin_dir, *, timeout: int = 180,
                 settle: float = 8.0) -> dict:
    """Serve *workspace* at info level, kept up *settle* seconds past 'loading plugin' since that line precedes the import."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    command = [binary, "serve", "--hostname", "127.0.0.1", "--port", str(port), "--log-level", "info"]
    deadline = time.monotonic() + timeout
    try:
        server = subprocess.Popen(command, cwd=str(workspace), env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)
    except OSError as exc:
        return {"command": command, "exit": None, "error": str(exc)}
    error = None
    try:
        password = next((line.split(" ", 2)[2].strip() for line in server.stdout
                         if line.startswith("server password ")), "")
        subprocess.run([binary, "plugin", "list", "--server", url], cwd=str(workspace),
                       env={**env, "OPENCODE_PASSWORD": password}, capture_output=True, timeout=timeout, check=False)
        _wait_for_outcome(default_log_path(env), plugin_dir, settle, deadline)
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    finally:
        server.terminate()
        try:
            server.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.communicate()
    return {"command": command, "exit": server.returncode, "error": error}


def lay_out(tarball: Path, folder: Path) -> Path:
    """Extract an npm tarball into *folder*'s ``node_modules/@jaguilar87/gaia`` as npm installs it; returns the package root."""
    root = folder / "node_modules" / "@jaguilar87" / "gaia"
    with tarfile.open(tarball) as archive:
        members = [m for m in archive.getmembers() if m.name.startswith("package/") and m.name != "package/"]
        for member in members:
            member.name = member.name[len("package/"):]
        archive.extractall(root, members=members, filter="data")
    return root


def verdict(events: "list[LogEvent]", plugin_dir) -> dict:
    """``loaded`` when a 'loading plugin' line for Gaia's index.ts is the last word and no failure line was logged."""
    loads = [e for e in events if e.kind == "loaded"]
    failures = [e for e in events if e.kind == "failed"]
    problems = [f"OpenCode logged a load failure for {plugin_dir}: {e.text}" for e in failures]
    if not loads:
        problems.append(f"no 'loading plugin' line names {plugin_dir}/index.ts")
    return {"loaded": not problems, "problems": problems, "events": events}


def check_package(package_root: Path, *, binary: "str | None" = None, prepare=None, timeout: int = 180) -> dict:
    """Wire *package_root* as `gaia install --channel opencode` does, serve it in an isolated home, judge the log; *prepare(workspace, package_root)* runs between."""
    from cli import _install_helpers  # noqa: PLC0415

    binary = binary or find_binary()
    if not binary:
        return {"loaded": False, "problems": ["no OpenCode 2 binary: set GAIA_OPENCODE2_BIN or put opencode on PATH"],
                "events": [], "server": None, "log": None}
    with tempfile.TemporaryDirectory(prefix="gaia-opencode2-load-") as tmp:
        root = Path(tmp).resolve()
        workspace = root / "workspace"
        workspace.mkdir()
        env = isolated_env(root)
        wired = _install_helpers.configure_opencode_plugin(workspace, Path(package_root))
        if wired["action"] == "error":
            return {"loaded": False, "problems": [f"OpenCode install wiring failed: {wired['details']}"],
                    "events": [], "server": None, "log": None}
        if prepare is not None:
            prepare(workspace, Path(package_root))
        plugin_dir = Path(package_root).resolve() / "opencode"
        server = start_server(binary, workspace, env, plugin_dir, timeout=timeout)
        log_path = default_log_path(env)
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        result = verdict(events_in(text.splitlines(), plugin_dir), plugin_dir)
        if not text:
            result["problems"].append(f"the server wrote no log at {log_path} (exit {server['exit']}): "
                                      f"{server['error']}")
            result["loaded"] = False
    return {**result, "server": server, "log": text}
