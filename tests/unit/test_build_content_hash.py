"""The build identity moves with every tree a build runs, and with nothing derived."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from gaia.hooks_build import build_content_hash  # noqa: E402


def _build(root: Path) -> Path:
    for rel, body in {
        "hooks/session_start.py": "# hook\n",
        "hooks/mods/compaction/register.ts": "export {}\n",
        "skills/memory/SKILL.md": "# memory\n",
        "gaia/store/writer.py": "# writer\n",
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)
    return root


@pytest.mark.parametrize("rel", [
    "hooks/mods/compaction/register.ts", "skills/memory/SKILL.md", "gaia/store/writer.py",
])
def test_a_change_to_a_mod_a_skill_or_the_gaia_package_moves_the_build_id(tmp_path, rel):
    root = _build(tmp_path)
    before = build_content_hash(root)
    (root / rel).write_text("changed\n")
    assert build_content_hash(root) != before


def test_bytecode_and_node_modules_do_not_move_the_build_id(tmp_path):
    root = _build(tmp_path)
    before = build_content_hash(root)
    (root / "gaia" / "__pycache__").mkdir()
    (root / "gaia" / "__pycache__" / "writer.cpython-312.pyc").write_bytes(b"\0")
    (root / "hooks" / "mods" / "node_modules").mkdir()
    (root / "hooks" / "mods" / "node_modules" / "dep.js").write_text("x\n")
    assert build_content_hash(root) == before


def test_no_build_trees_is_an_empty_id(tmp_path):
    assert build_content_hash(tmp_path) == ""
