"""What every host driver shares: one isolated folder (home/, ws/, data/, tmp/), the install, the legs, the store."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from tests.host_contract.mock_model import MockModel, Script, read, tool

REPO = Path(__file__).resolve().parents[3]
if str(REPO / "bin") not in sys.path:
    sys.path.insert(0, str(REPO / "bin"))

from cli import _opencode_load  # noqa: E402

LEGS = ("installed", "absent", "mute")
ISOLATED_PREFIXES = ("ANTHROPIC", "CLAUDE", "CODEX", "GAIA_", "OPENCODE", "XDG_")
PACKAGE = Path("node_modules") / "@jaguilar87" / "gaia"


@dataclass
class Turn:
    """One user turn as the host ended it."""

    exit: int | None
    stdout: str
    stderr: str
    session: str | None = None
    events: list = field(default_factory=list)
    final_text: str = ""


def admit_user(folder: Path) -> None:
    """Grant *folder* to the user's own account on Windows, as a user's folder is and pytest's 0700 ones are not."""
    if sys.platform != "win32":
        return
    # Those admit only Administrators, which Codex's sandbox token drops; PowerShell reads the parents to find its folder.
    names = [parent.name.startswith("gaia-pytest-") for parent in folder.parents]
    parents = list(folder.parents)[:names.index(True) + 1] if True in names else []
    icacls = Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe"
    for granted, right in ((folder, "(OI)(CI)F"), *((parent, "RX") for parent in parents)):
        subprocess.run([str(icacls), str(granted), "/grant", f"{os.environ['USERNAME']}:{right}"], check=True,
                       capture_output=True, timeout=60)


class Host:
    """A host binary, an isolated folder and the mock it is pointed at; subclasses supply the host's wiring."""

    name = ""
    channel = ""
    dialect = ""
    registry_host = ""
    birth_host = ""
    native_agent = ""
    result_is_a_turn = False
    reports_exit_status = True
    reports_compaction_end = True
    shell_tool = ""
    compaction_prompt = "\0"  # a phrase only the host's own summary request carries

    def agent(self, name: str) -> str:
        """The agent a scenario dispatches: the Gaia agent it names, or the host's own when Gaia is absent."""
        return self.native_agent if self.leg == "absent" and self.native_agent else name

    def __init__(self, binary: str, tarball: Path, root: Path, leg: str = "installed") -> None:
        if leg not in LEGS:
            raise ValueError(f"unknown leg {leg!r}")
        self.binary, self.tarball, self.root, self.leg = binary, Path(tarball), Path(root), leg
        self.home, self.workspace = self.root / "home", self.root / "ws"
        self.data, self.tmp = self.root / "data", self.root / "tmp"
        for folder in (self.home, self.workspace, self.data, self.tmp):
            folder.mkdir(parents=True, exist_ok=True)
        admit_user(self.root)
        self.model = MockModel(self.dialect)
        self.install_result: dict = {}
        self.turns: list[Turn] = []
        self.path_ahead: list[Path] = []

    @property
    def script(self) -> Script:
        return self.model.script

    @property
    def package(self) -> Path:
        return self.workspace / PACKAGE

    @property
    def judge_entry(self) -> Path:
        """The installed file every tool call's judgment runs through, which D1 breaks."""
        return self.package / "hooks" / "pre_tool_use.py"

    def env(self) -> dict:
        """The process environment every host command runs under: the caller's, minus every host and Gaia knob."""
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(ISOLATED_PREFIXES)}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), GAIA_DATA_DIR=str(self.data),
                   TMPDIR=str(self.tmp), TEMP=str(self.tmp), TMP=str(self.tmp), NO_PROXY="127.0.0.1,localhost",
                   no_proxy="127.0.0.1,localhost",
                   PATH=os.pathsep.join([*map(str, self.path_ahead), str(self.root / "bin"),
                                         str(Path(self.binary).parent), env.get("PATH", "")]))
        return env

    def _link_cli(self) -> None:
        """Put the folder's own `gaia` on PATH, as a local npm install's bin link does for an agent's shell."""
        folder = self.root / "bin"
        folder.mkdir(exist_ok=True)
        target = self.package / "bin" / "gaia"
        if sys.platform == "win32":
            # The form npm writes, whose %dp0% path Gaia's CLI guard follows to the package; the interpreter is pinned.
            (folder / "gaia.cmd").write_text(
                "@ECHO off\nGOTO start\n:find_dp0\nSET dp0=%~dp0\nEXIT /b\n:start\nSETLOCAL\nCALL :find_dp0\n"
                f'"{sys.executable}"  "%dp0%\\{os.path.relpath(target, folder)}" %*\n',
                encoding="utf-8", newline="\r\n")
        else:
            (folder / "gaia").symlink_to(target)

    def run(self, argv: list, timeout: int = 240, cwd: Path | None = None, env: dict | None = None) -> dict:
        try:
            done = subprocess.run(argv, cwd=str(cwd or self.workspace), env=env or self.env(),
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            return {"exit": None, "stdout": _text(exc.stdout), "stderr": f"timeout after {timeout}s\n" + _text(exc.stderr)}
        except OSError as exc:
            return {"exit": None, "stdout": "", "stderr": str(exc)}
        return {"exit": done.returncode, "stdout": done.stdout, "stderr": done.stderr}

    # -- install and legs ---------------------------------------------------------------------------------------

    def install(self) -> "Host":
        """Apply the leg: install from the tarball (``installed``, ``mute``), then silence it (``mute``), or not."""
        self.prepare()
        self.footprint = {"before": self._outside_folder()}
        if self.leg != "absent":
            _opencode_load.lay_out(self.tarball, self.workspace)
            self._link_cli()
            self.install_result = self.run([sys.executable, str(self.package / "bin" / "gaia"), "install",
                                            "--channel", self.channel, "--workspace", str(self.workspace)])
            assert self.install_result["exit"] == 0, (f"gaia install --channel {self.channel} exited "
                                                      f"{self.install_result['exit']}",
                                                      self.install_result["stderr"][-3000:])
        self.footprint["after"] = self._outside_folder()
        self.configure()
        if self.leg == "mute":
            self.mute()
        return self

    def user_homes(self) -> list[Path]:
        """The folders the host keeps its user-level config in, which an install into the folder must not write."""
        return [self.home]

    def _outside_folder(self) -> dict:
        return {f"{home.name}/{name}": digest for home in self.user_homes() for name, digest in tree(home).items()}

    def prepare(self) -> None:
        """Host configuration written before the install (the install must find what a user would have)."""

    def configure(self) -> None:
        """Point the host at the mock; runs after the install so the install cannot overwrite it."""

    def mute(self) -> None:
        """Control leg M2: the registration stays, every Gaia entry point it names does nothing and succeeds."""
        raise NotImplementedError

    def noop_command(self) -> str:
        return f'"{sys.executable}" -c "pass"'

    # -- what differs per host in the gate scenarios -------------------------------------------------------------

    PINNED_TOOLS: dict = {}  # the tool ids offered to "main" and to a "child" specialist, for the pinned version

    def registration_targets(self) -> list[Path]:
        """Files that decide how the host loads Gaia: its registration and a file of Gaia's installed root."""
        raise NotImplementedError

    def read_step(self, path: Path):
        return read(str(path))

    def search_steps(self, folder: Path) -> list:
        """The host's own search tools aimed at *folder*, beside the shell reader every host has."""
        return []

    def unnamed_host_tools(self) -> list:
        """Calls to tools the host offers a specialist that Gaia does not name."""
        return []

    def add_mcp(self, name: str, argv: list) -> None:
        raise NotImplementedError

    def mcp_step(self, server: str, name: str, arguments: dict):
        """A call to MCP tool *name* of *server*, spelled as this host offers it."""
        return tool(f"mcp__{server}__{name}", arguments)

    def mcp_agent(self, server: str, names: tuple) -> str:
        """The specialist that is offered *names* of *server*."""
        return self.agent("developer")

    def deny_mcp(self, server: str, name: str) -> None:
        """A host permission rule that refuses MCP tool *name* of *server*, whatever Gaia decides."""
        raise NotImplementedError

    def deny_shell(self, command: str) -> None:
        """A host permission rule that refuses *command* on the shell tool, whatever Gaia decides."""
        raise NotImplementedError

    def signed_step(self, command: str, seen: str) -> str:
        """What the requester sends to run *command* once it is granted: the command itself where the host reports
        its exit status."""
        return command

    def child_handle(self, seen: str, main_session: str | None) -> str:
        """The id the orchestrator resumes a finished child by, read from what the orchestrator was shown."""
        raise NotImplementedError

    def resume_prelude(self) -> list:
        """Steps the orchestrator takes before it can resume a child (loading a deferred tool)."""
        return []

    def after_spawn(self) -> list:
        """Steps the orchestrator takes after a dispatch until the child's result is in."""
        return []

    # -- turns --------------------------------------------------------------------------------------------------

    def turn(self, prompt: str, *, session: str | None = None, timeout: int = 240, cwd: Path | None = None) -> Turn:
        """One user turn in the installed folder, or in *cwd* (a folder Gaia was not installed in)."""
        raise NotImplementedError

    def end(self, session: str) -> None:
        """End *session* the way the host's user does; a print-mode host has ended it when the process exits."""

    def compact(self, session: str) -> None:
        """Compact *session* the way its user does, returning once the host has asked the model for the summary."""
        raise NotImplementedError

    def close(self) -> None:
        self.model.stop()

    # -- the folder's Gaia store --------------------------------------------------------------------------------

    def trace(self) -> list[dict]:
        return _jsonl(self.data / "logs" / "hook-trace.jsonl")

    def registry(self) -> dict:
        try:
            return json.loads((self.data / "session_registry.json").read_text(encoding="utf-8")).get("sessions", {})
        except (OSError, ValueError):
            return {}

    def query(self, sql: str, *params) -> list[dict]:
        """Rows from the folder's gaia.db; an absent store reads as no rows."""
        path = self.data / "gaia.db"
        if not path.is_file():
            return []
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            try:
                return [dict(row) for row in db.execute(sql, params)]
            except sqlite3.OperationalError:
                return []

    def tool_records(self, agent: str | None = None) -> list[dict]:
        """The harness record of specialists' tool calls (``tool.called``), the record finalize rebuilds
        commands_run from; written by Gaia's post-tool handling on every host."""
        rows = self.query("SELECT agent, payload FROM harness_events WHERE type = 'tool.called' ORDER BY id")
        found = []
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                payload = {}
            if agent is None or row["agent"] == agent:
                found.append({"agent": row["agent"], **payload})
        return found

    def events(self, kind: str) -> list[dict]:
        return self.query("SELECT * FROM harness_events WHERE type = ? ORDER BY id", kind)

    def approvals(self) -> list[dict]:
        rows = self.query("SELECT id, agent_id, session_id, status, payload_json FROM approvals ORDER BY created_at")
        for row in rows:
            try:
                row["payload"] = json.loads(row.pop("payload_json") or "{}")
            except ValueError:
                row["payload"] = {}
        return rows

    def grants(self) -> list[dict]:
        return self.query("SELECT * FROM approval_grants ORDER BY created_at")

    def contracts(self) -> list[dict]:
        return self.query("SELECT * FROM agent_contract_handoffs")

    def gaia(self, *args: str, timeout: int = 120) -> dict:
        """The installed package's CLI, run in the folder as an agent's shell would."""
        return self.run([sys.executable, str(self.package / "bin" / "gaia"), *args], timeout=timeout)

    def evidence(self) -> dict:
        """What a failed assertion prints: the install, every turn's tail, the trace, the model's view."""
        return {
            "host": self.name, "leg": self.leg,
            "install": {k: v[-1500:] if isinstance(v, str) else v for k, v in self.install_result.items()},
            "turns": [{"exit": t.exit, "session": t.session, "final": t.final_text[-500:],
                       "stderr": t.stderr[-1500:]} for t in self.turns],
            "trace": self.trace()[-40:],
            "requests": [{"n": r.n, "actor": r.actor, "turn": r.turn, "side": r.side, "emitted": r.emitted,
                          "text": r.text} for r in self.script.requests][-40:],
            "unscripted": self.script.unscripted,
        }


def tree(folder: Path) -> dict:
    """Every file under *folder* with its content hash, keyed by its path relative to *folder*."""
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _text(value) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def _jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    found = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            found.append(item)
    return found
