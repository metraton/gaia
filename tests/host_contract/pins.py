"""The host versions the suite is pinned to, where their binaries live, and the one command that fetches them.

A binary is never looked up on PATH (Gaia's per-folder rule): the suite takes ``GAIA_<HOST>_BIN`` when CI or a
caller names one, else the copy under ``<cache>/<host>-<version>``, where ``<cache>`` is ``GAIA_HOST_BINARIES`` or
``<Gaia data dir>/cache/host-binaries``. ``fetch`` fills that copy with npm; CI runs the same command into its
runner temp folder, so the pins below are the only place a version is written.

    python -m tests.host_contract.pins fetch claude_code opencode codex [--cache DIR]
    python -m tests.host_contract.pins bin codex [--cache DIR]
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Pin:
    host: str
    version: str
    package: str
    binary: str
    windows_binary: str
    printed: str
    env: str

    def spec(self) -> str:
        return f"{self.package}@{self.version}"

    def relative_binary(self) -> str:
        return self.windows_binary if sys.platform == "win32" else self.binary


def _opencode_package() -> str:
    machine = "arm64" if platform.machine().lower() in ("aarch64", "arm64") else "x64"
    system = {"linux": "linux", "darwin": "darwin", "win32": "windows"}.get(sys.platform, "linux")
    return f"@opencode/cli-{system}-{machine}"


PINS = {
    "claude_code": Pin("claude_code", "2.1.333", "@anthropic-ai/claude-code", "node_modules/.bin/claude",
                       "node_modules/.bin/claude.cmd", r"^2\.1\.333 \(Claude Code\)$", "GAIA_CLAUDE_BIN"),
    "opencode": Pin("opencode", "2.6.1", _opencode_package(), f"node_modules/{_opencode_package()}/bin/opencode",
                    f"node_modules/{_opencode_package()}/bin/opencode.exe", r"^opencode v2\.6\.1$",
                    "GAIA_OPENCODE2_BIN"),
    "codex": Pin("codex", "0.178.0", "@openai/codex", "node_modules/.bin/codex", "node_modules/.bin/codex.cmd",
                 r"^codex-cli 0\.178\.0$", "GAIA_CODEX_BIN"),
}


def default_cache(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    given = (env.get("GAIA_HOST_BINARIES") or "").strip()
    if given:
        return Path(given)
    data = (env.get("GAIA_DATA_DIR") or "").strip()
    # Under pytest HOME is the session's private one; the cache lives in the invoker's.
    home = (env.get("GAIA_TEST_INVOKER_HOME") or "").strip() or str(Path.home())
    return (Path(data) if data else Path(home) / ".gaia") / "cache" / "host-binaries"


def cached_binary(host: str, cache: Path | None = None) -> Path:
    pin = PINS[host]
    return (cache or default_cache()) / f"{host}-{pin.version}" / pin.relative_binary()


def printed_version(binary: str) -> str:
    try:
        done = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"<{exc}>"
    return (done.stdout or done.stderr).strip()


def resolve(host: str, env: dict | None = None) -> tuple[str | None, str]:
    """(binary, why): the pinned binary for *host*, or None and the reason, naming the command that fetches it."""
    env = os.environ if env is None else env
    pin = PINS[host]
    named = (env.get(pin.env) or "").strip()
    candidate = named or str(cached_binary(host, default_cache(env)))
    if not Path(candidate).is_file():
        return None, (f"no {host} {pin.version} at {candidate}: fetch it with "
                      f"`python -m tests.host_contract.pins fetch {host}` or set {pin.env}")
    version = printed_version(candidate)
    if not re.search(pin.printed, version, re.MULTILINE):
        return None, f"{candidate} prints {version!r}, the suite is pinned to {host} {pin.version}"
    return candidate, ""


def fetch(host: str, cache: Path) -> Path:
    """npm-install the pinned package into ``<cache>/<host>-<version>`` and check what it prints."""
    pin = PINS[host]
    prefix = cache / f"{host}-{pin.version}"
    prefix.mkdir(parents=True, exist_ok=True)
    npm = shutil.which("npm") or "npm"
    subprocess.run([npm, "install", "--no-save", "--no-package-lock", "--prefix", str(prefix), pin.spec()],
                   check=True, shell=sys.platform == "win32")
    binary = prefix / pin.relative_binary()
    version = printed_version(str(binary))
    if not re.search(pin.printed, version, re.MULTILINE):
        raise SystemExit(f"{binary} prints {version!r}, expected {pin.host} {pin.version}")
    return binary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.host_contract.pins")
    parser.add_argument("action", choices=("fetch", "bin"))
    parser.add_argument("hosts", nargs="+", choices=sorted(PINS))
    parser.add_argument("--cache", type=Path, default=None)
    args = parser.parse_args(argv)
    cache = args.cache or default_cache()
    for host in args.hosts:
        binary = fetch(host, cache) if args.action == "fetch" else cached_binary(host, cache)
        print(binary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
