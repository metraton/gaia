"""OpenCode major selection, migration and ownership."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
from cli import _install_helpers, _manifest  # noqa: E402


def test_opencode_major_switch(tmp_path, monkeypatch):
    config = tmp_path / "opencode.json"
    config.write_text(json.dumps({"plugin": ["foreign"], "theme": "dark"}))
    install = _install_helpers.configure_opencode_plugin
    for major, target in [("1", "plugin.ts"), ("2", "v2"), ("1", "plugin.ts")]:
        monkeypatch.setenv("GAIA_OPENCODE_MAJOR", major)
        assert install(tmp_path, ROOT)["action"] == "updated"
        actual = json.loads(config.read_text(encoding="utf-8"))
        entry = str(ROOT / "opencode" / target)
        assert actual["plugin"] == ["foreign", entry]
        assert actual["theme"] == "dark"
        assert _manifest._gaia_opencode_root(entry) == str(ROOT)
        monkeypatch.delenv("GAIA_OPENCODE_MAJOR")
        assert install(tmp_path, ROOT)["action"] == "noop"


def test_invalid_version_leaves_workspace_untouched(tmp_path, monkeypatch):
    before = set(tmp_path.iterdir())
    monkeypatch.setenv("GAIA_OPENCODE_MAJOR", "9")
    assert _install_helpers.configure_opencode_plugin(tmp_path, ROOT)["action"] == "error"
    assert set(tmp_path.iterdir()) == before
