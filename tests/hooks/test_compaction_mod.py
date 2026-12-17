"""The compaction mod ships in the plugin build, steers and starts compactions, and starts no process.

The mod is a Claude Code hooks module (hooks/mods/compaction/). It reaches the
host through hooks/hooks.json's `modules` key, generated from the manifest's
`host_mods` key; `$.process.run` would skip the permission prompt and Gaia's
PreToolUse, so the second class pins that the mod's source spawns nothing.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MOD_DIR = ROOT / "hooks" / "mods" / "compaction"
MOD_SOURCES = sorted(p for p in MOD_DIR.glob("*.ts") if not p.name.endswith(".test.ts"))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def build_plugin():
    return _load("_gaia_build_plugin", "scripts/build-plugin.py")


@pytest.fixture(scope="module")
def manifest(build_plugin):
    return build_plugin.load_manifest("gaia")


class TestBuildOutputShipsTheMod:
    def test_generated_hooks_json_declares_the_mod(self, build_plugin, manifest):
        generated = build_plugin.generate_hooks_json(manifest)
        assert generated["modules"] == ["./mods/compaction/register.ts"]

    def test_committed_hooks_json_declares_the_mod(self):
        committed = json.loads((ROOT / "hooks" / "hooks.json").read_text())
        assert committed["modules"] == ["./mods/compaction/register.ts"]

    def test_declared_module_resolves_from_hooks_json(self):
        committed = json.loads((ROOT / "hooks" / "hooks.json").read_text())
        for declared in committed["modules"]:
            assert (ROOT / "hooks" / declared).is_file(), declared

    def test_mod_sources_are_in_the_build_file_list(self, build_plugin, manifest):
        listed = set(build_plugin.resolve_file_list(manifest))
        assert set(MOD_SOURCES) <= listed

    def test_modules_key_is_independent_of_the_python_modules_key(self, build_plugin, manifest):
        without_mods = {k: v for k, v in manifest.items() if k != "host_mods"}
        assert "modules" not in build_plugin.generate_hooks_json(without_mods)
        assert manifest["modules"] == "all"

    def test_drift_guard_fails_when_the_committed_modules_key_is_dropped(
        self, build_plugin, manifest, tmp_path, monkeypatch, capsys
    ):
        guard = _load("_gaia_check_hooks_drift", "scripts/check_hooks_drift.py")
        stale = build_plugin.generate_hooks_json(manifest)
        del stale["modules"]
        fixtures = {
            "MANIFEST": ("gaia.manifest.json", manifest),
            "HOOKS_JSON": ("hooks.json", stale),
            "PLUGIN_JSON": ("plugin.json", {"name": "gaia"}),
        }
        for attr, (filename, content) in fixtures.items():
            path = tmp_path / filename
            path.write_text(json.dumps(content))
            monkeypatch.setattr(guard, attr, path)

        assert guard.main() == 1
        assert "'modules'" in capsys.readouterr().err

    def test_drift_guard_passes_on_the_working_tree(self, capsys):
        guard = _load("_gaia_check_hooks_drift", "scripts/check_hooks_drift.py")
        assert guard.main() == 0, capsys.readouterr().err


class TestModReachesOnlyItsTriggerSurface:
    """The mod may register its tool, read the session id and the clock, schedule and start a compaction, and toast a refusal; nothing else."""

    REACH = re.compile(
        r"\$\.(process|agent|network|fs|settings|env|http|store|state|prompt|model)\b"
        r"|\$\.tool\.(?!register\b)"
        r"|\$\.session\.(?!id\b|compact\b)"
        r"|\$\.clock\.(?!after\b|now\b)"
        r"|\$\.ui\.(?!toast\b)"
        r"|\bimport\s*\(|\beval\s*\(|new Function|\bfetch\s*\("
    )

    def test_mod_sources_exist(self):
        assert MOD_DIR / "register.ts" in MOD_SOURCES

    def test_mod_starts_no_process_and_reaches_nothing_else(self):
        for path in MOD_SOURCES:
            assert not self.REACH.search(path.read_text()), path.name

    def test_the_reach_check_still_catches_a_process_or_an_append(self):
        for reach in ("$.process.run(['gaia'])", "$.session.append({})", "$.fs.write('x', 'y')"):
            assert self.REACH.search(reach), reach


STEERING_DECLARATION = re.compile(r"^export const STEERING = (.*)$", re.MULTILINE)


def _mod_steering(source: str) -> str:
    match = STEERING_DECLARATION.search(source)
    assert match, "register.ts has no single-line STEERING declaration"
    return json.loads(match.group(1))


class TestOneSummarizerTextOnBothHosts:
    """Claude Code's mod and OpenCode's adapter hand the summarizer the same build_summary_instructions text."""

    def test_summary_instructions_lockstep_mod_carries_the_builder_text(self):
        from modules.context.compact_context_builder import build_summary_instructions

        assert _mod_steering((MOD_DIR / "register.ts").read_text()) == build_summary_instructions()

    @pytest.mark.parametrize("source", ["startup", "resume", "clear", "fork", "compact"])
    def test_summary_instructions_lockstep_every_birth_carries_the_builder_text(self, source):
        """A host that drops the mod's steering, as the desktop app on Claude Code 2.1.347 does, still has it in the conversation."""
        from modules.context.compact_context_builder import build_summary_instructions
        from modules.session.session_lifecycle import start_context

        birth = start_context(source, [], "session-1")

        assert birth.count(build_summary_instructions()) == 1
        assert "## For the summarizer\n" in birth
        assert f"```\n{build_summary_instructions()}\n```" in birth

    def test_summary_instructions_lockstep_writer_repairs_a_drifted_mod(self, tmp_path):
        from modules.context.compact_context_builder import build_summary_instructions, write_mod_steering

        drifted = tmp_path / "register.ts"
        source = (MOD_DIR / "register.ts").read_text()
        drifted.write_text(STEERING_DECLARATION.sub('export const STEERING = "keep the resume point"', source))

        assert write_mod_steering(drifted) is True
        assert _mod_steering(drifted.read_text()) == build_summary_instructions()
        assert write_mod_steering(drifted) is False
        assert STEERING_DECLARATION.sub("", drifted.read_text()) == STEERING_DECLARATION.sub("", source)

    def test_summary_instructions_lockstep_writer_refuses_a_mod_without_the_declaration(self, tmp_path):
        from modules.context.compact_context_builder import write_mod_steering

        multi_line = tmp_path / "register.ts"
        multi_line.write_text("export const STEERING = [\n  'x',\n].join('\\n')\n")

        with pytest.raises(ValueError):
            write_mod_steering(multi_line)

    def test_the_text_asks_for_coordinates_and_leaves_the_resume_point_to_the_birth_block(self):
        from modules.context.compact_context_builder import build_summary_instructions

        text = build_summary_instructions()
        for coordinate in ("task", "contract", "approval", "memory", "commit"):
            assert coordinate in text, coordinate
        assert "Do not restate" in text and "resume point" in text

    def test_the_resume_point_claim_names_a_plan_or_task_only_when_the_ledger_holds_one(self):
        from gaia.session_ledger import _SOURCES
        from modules.context.compact_context_builder import build_summary_instructions

        claim = next(line for line in build_summary_instructions().splitlines() if line.startswith("- Do not restate"))
        for word in ("plan", "task"):
            assert (word in claim) == any(word in key for key, _ in _SOURCES), word

    def test_the_backed_section_asks_for_each_unstored_change_with_its_backing(self):
        from modules.context.compact_context_builder import BACKED_SECTION, UNCONCLUDED_SECTION, build_summary_instructions

        text = build_summary_instructions()
        section = text.split(f"## {BACKED_SECTION}\n")[1].split(f"## {UNCONCLUDED_SECTION}\n")[0]

        assert "no memory row" in section and "its backing" in section
        assert "A line with no backing does not belong here" in section
        assert "not durable" not in text

    def test_the_unconcluded_section_is_copied_whole_and_only_extended_or_struck(self):
        from modules.context.compact_context_builder import UNCONCLUDED_SECTION, build_summary_instructions

        section = build_summary_instructions().split(f"## {UNCONCLUDED_SECTION}\n")[1].split("\n- ")[0]

        for rule in ("copy that section whole", "add a line", "extend a line", "strike a line", "Never reword a line or drop one"):
            assert rule in section, rule
        assert "neither section as a question for the user" in section


class TestTheRefreshDeliversTheLedgerOnce:
    """The SessionStart(compact) refresh carries exactly one Resume point; register.test.ts pins that the mod adds none."""

    def test_the_compact_start_context_carries_the_stored_ledger_once(self, monkeypatch):
        import gaia.session_ledger as ledger
        from modules.session.session_lifecycle import start_context

        stored = {"session_id": "session-1", "compactions": 4, "in_flight": [], "pending": [], "written": [], "branches": []}
        monkeypatch.setattr(ledger, "read_ledger", lambda session_id: dict(stored, session_id=session_id))

        refresh = start_context("compact", ["## Workspace\nnotice"], "session-1")

        assert refresh.count("## Resume point") == 1
        assert "## Resume point\nsession=session-1 compactions=4" in refresh
