"""CODEX.md walked with its own commands in a real Codex: npm install, `npx gaia install`, the first start, `npx gaia doctor`, update and uninstall.

Trust is given through Codex's app server, which lists each hook with the hash Codex checks; how the terminal words that question is not covered here.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _codex_install, _codex_load  # noqa: E402
from tests.host_contract.hosts.base import admit_user  # noqa: E402

REQUIRED = os.environ.get("GAIA_REQUIRE_CODEX") == "1"
WINDOWS = sys.platform == "win32"
GUIDE = (REPO / "CODEX.md").read_text(encoding="utf-8")


class Walk:
    """One person's folder: an isolated home, the packed Gaia and the real Codex."""

    def __init__(self, root: Path, binary: str, tarball: Path):
        self.root, self.binary, self.tarball = root, binary, tarball
        self.folder = root / "my project"
        self.folder.mkdir()
        self.env = _codex_load.isolated_env(root, binary)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _codex_load.ScriptedModel)
        self.config = root / "codex_home" / "config.toml"
        text = _codex_load._codex_config(self.folder, self.server.server_port)
        self.config.write_text(re.sub(r'(?m)^\[projects\..*\]\ntrust_level = .*\n', "", text), encoding="utf-8")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def run(self, command: str, *, code: int = 0) -> str:
        """Run *command* as the guide prints it, which must hold it; `<…>` placeholders are filled by the caller."""
        done = subprocess.run(command, shell=True, cwd=str(self.folder), env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                              check=False)
        assert done.returncode == code, (command, done.stdout[-3000:], done.stderr[-3000:])
        return done.stdout

    def doctor(self, *, code: int = 0) -> dict:
        report = json.loads(self.run("npx gaia doctor --json", code=code))
        return {**report, "by_name": {check["name"]: check for check in report["checks"]}}

    def app_server(self, *calls: tuple) -> list:
        """The result of each (method, params) call on one `codex app-server` process."""
        process = subprocess.Popen([self.binary, "app-server"], cwd=str(self.folder), env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="utf-8")
        watchdog = threading.Timer(120, process.kill)
        watchdog.start()

        def call(number, method, params):
            process.stdin.write(json.dumps({"id": number, "method": method, "params": params}) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                message = json.loads(line)
                if message.get("id") == number and "method" not in message:
                    assert "error" not in message, (method, message)
                    return message["result"]
            raise AssertionError(f"codex app-server ended before it answered {method}")

        try:
            call(0, "initialize", {"clientInfo": {"name": "gaia_guide_walk", "version": "1"}})
            process.stdin.write(json.dumps({"method": "initialized"}) + "\n")
            return [call(number, *each) for number, each in enumerate(calls, start=1)]
        finally:
            watchdog.cancel()
            process.stdin.close()
            process.kill()
            process.wait()

    def hooks(self) -> list:
        listed, = self.app_server(("hooks/list", {"cwds": [str(self.folder)]}))
        return [hook for entry in listed["data"] for hook in entry["hooks"]]

    def write_config(self, key: str, value: dict) -> None:
        self.app_server(("config/batchWrite",
                         {"edits": [{"keyPath": key, "mergeStrategy": "upsert", "value": value}]}))

    def codex(self) -> dict:
        """One Codex session in the folder with no trust bypass: whether Gaia's birth reached the model, and its trace."""
        trace = self.root / "data" / "logs" / "hook-trace.jsonl"
        before = len(_codex_load._lines(trace))
        self.server.state = {"lock": threading.Lock(), "requests": [], "shell_sent": False, "live_sessions": {},
                             "registry": self.root / "data" / "session_registry.json",
                             "shell_step": _codex_load.SHELL_STEP}
        done = subprocess.run([self.binary, "exec", "--skip-git-repo-check", "--json", "-C", str(self.folder),
                               _codex_load.PROMPT], cwd=str(self.folder), env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                              check=False)
        requests = self.server.state["requests"]
        assert done.returncode == 0 and requests, (done.stdout[-2000:], done.stderr[-2000:])
        return {"born": "host=codex" in json.dumps(requests[0]),
                "hooks": {line.get("hook") for line in _codex_load._lines(trace)[before:]}}


@pytest.fixture(scope="module")
def walk(tmp_path_factory):
    binary = _codex_load.find_binary()
    if binary is None:
        if REQUIRED:
            pytest.fail("GAIA_REQUIRE_CODEX=1 but no Codex 0.178.0 or later (GAIA_CODEX_BIN or codex on PATH)")
        pytest.skip("no Codex 0.178.0 or later; CI's host-contract codex jobs run this with a pinned 0.178.0")
    given = os.environ.get("GAIA_CODEX_TARBALL")
    if given:
        tarball = Path(given)
    else:
        out = tmp_path_factory.mktemp("pack")
        packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out),
                                 str(REPO)], capture_output=True, text=True, timeout=300, check=False, shell=WINDOWS)
        assert packed.returncode == 0, packed.stderr
        tarball = next(out.glob("*.tgz"))
    with tempfile.TemporaryDirectory(prefix="gaia-codex-guide-", ignore_cleanup_errors=True) as made:
        root = Path(made).resolve()
        admit_user(root)
        person = Walk(root, binary, tarball)
        yield person
        person.server.shutdown()
        person.server.server_close()


def _in_guide(command: str) -> str:
    assert command in GUIDE, f"CODEX.md no longer shows: {command}"
    return command


def test_the_guide_works_from_install_to_uninstall(walk):
    codex_dir = walk.folder / ".codex"
    package = "@jaguilar87/gaia@<version>"
    install = _in_guide(f"npm install {package} --save-exact").replace(package, f'"{walk.tarball}"')

    walk.run(install)
    printed = walk.run(_in_guide("npx gaia install --channel codex"))
    assert "Open Codex in this folder and trust its project and its hooks" in printed
    projects = walk.root / "projects"
    subprocess.run(["git", "init", "-q", str(projects / "app")], check=True, env=walk.env, timeout=60)
    for command in ("npx gaia workspace declare <name> <path>", "npx gaia scan --workspace <name> <path>"):
        walk.run(_in_guide(command).replace("<name>", "walk").replace("<path>", f'"{projects}"'))

    assert {"hooks.json", "config.toml", "agents", "skills", "gaia-manifest.json"} == {
        entry.name for entry in codex_dir.iterdir()}
    assert not (walk.folder / ".claude").exists()
    assert not (walk.root / "home" / ".codex").exists() and "hooks" not in walk.config.read_text(encoding="utf-8")

    report = walk.doctor()
    assert report["status"] != "critical", report["checks"]
    assert report["by_name"]["Codex"]["severity"] == "warning"
    assert "project trust not recorded" in report["by_name"]["Codex"]["detail"]
    assert walk.codex() == {"born": False, "hooks": set()}

    walk.write_config("projects", {str(walk.folder): {"trust_level": "trusted"}})
    listed = walk.hooks()
    assert len(listed) == len(_codex_install.HOOK_ENTRIES) == int(re.search(r"the (\d+) Codex events", GUIDE)[1])
    assert {hook["trustStatus"] for hook in listed} == {"untrusted"}
    assert walk.codex() == {"born": False, "hooks": set()}, "a session whose hooks were skipped runs without Gaia"
    assert "0 hook trust entries" in walk.doctor()["by_name"]["Codex"]["detail"]

    walk.write_config("hooks.state", {hook["key"]: {"trusted_hash": hook["currentHash"]} for hook in listed})
    assert {hook["trustStatus"] for hook in walk.hooks()} == {"trusted"}
    session = walk.codex()
    assert session["born"] and {"session_start", "pre_tool_use"} <= session["hooks"]

    report = walk.doctor()
    codex_line = report["by_name"]["Codex"]
    assert codex_line["severity"] == ("info" if WINDOWS else "pass"), codex_line
    assert "project trust trusted" in codex_line["detail"]
    assert f"{len(listed)} hook trust entries name this folder" in codex_line["detail"]
    assert str(walk.folder / "node_modules" / ".bin") not in report["by_name"]["Codex shells"]["detail"]
    assert not [check for check in report["checks"] if check["severity"] == "error"]
    assert walk.run(_in_guide("npx gaia approvals pending")) is not None

    walk.run(install)
    walk.run(_in_guide("npx gaia update"))
    assert {hook["trustStatus"] for hook in walk.hooks()} == {"trusted"}, "an update asks for no new trust"

    own = codex_dir / "agents" / "mine.toml"
    own.write_text('name = "mine"\n', encoding="utf-8")
    uninstall = _in_guide("npx gaia uninstall --channel codex")
    walk.run(_in_guide(f"{uninstall} --dry-run"))
    assert (codex_dir / "hooks.json").is_file()
    walk.run(uninstall)
    assert [path.relative_to(codex_dir).as_posix() for path in codex_dir.rglob("*") if path.is_file()] == [
        "agents/mine.toml"]
    assert (walk.root / "data" / "gaia.db").is_file() and list((walk.root / "data" / "snapshots").iterdir())
    assert "trusted_hash" in walk.config.read_text(encoding="utf-8")
    assert walk.codex() == {"born": False, "hooks": set()}
