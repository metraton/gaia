"""Every plugin install, marketplace add or enable Gaia prints or documents names its scope.

Claude Code defaults `claude plugin install` and `marketplace add` to user scope, which
registers Gaia in every folder of the machine; Gaia is registered per folder only.
"""

import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "bin"), str(_ROOT / "hooks")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cli import doctor as doctor_mod  # noqa: E402
from cli import install as install_mod  # noqa: E402

_COMMAND = re.compile(r"(?:claude |/)plugin (?:install|marketplace add|enable) [\w$\"{]")
_SOURCES = ("README.md", "INSTALL.md", "build/README.md", "agents/*.md", "skills/**/*.md",
            "bin/**/*.py", "bin/*.sh", "gaia/**/*.py", "hooks/**/*.py")


def _command_lines():
    for pattern in _SOURCES:
        for path in sorted(_ROOT.glob(pattern)):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _COMMAND.search(line):
                    yield f"{path.relative_to(_ROOT)}:{number}", line


def test_every_documented_or_printed_plugin_command_names_its_scope():
    unscoped = [where for where, line in _command_lines() if "--scope" not in line]
    assert not unscoped, f"plugin commands without --scope: {unscoped}"


@pytest.mark.parametrize("text", [
    install_mod.missing_channel_message(("npm", "opencode")),
    doctor_mod._hook_fix(Path("/ws"), {"plugin": False, "npm": None}),
])
def test_cli_messages_install_the_plugin_at_local_scope(text):
    assert "claude plugin install gaia@gaia-marketplace --scope local" in text
