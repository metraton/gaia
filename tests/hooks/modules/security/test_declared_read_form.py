"""A form the user declared a read runs free only as declared, with its script and depth-1 files unchanged."""

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[4]
for _p in (_ROOT, _ROOT / "hooks", _ROOT / "bin"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from modules.security.mutative_verbs import detect_mutative_command  # noqa: E402
from modules.tools.bash_validator import BashValidator  # noqa: E402

_REPORT = (
    "import json\nimport subprocess\nfrom pathlib import Path\n\nimport helper\n\n"
    "here = Path(__file__).parent\n"
    "argv = json.loads((here / 'config.json').read_text())['command']\n"
    "subprocess.run(argv, check=True)\n"
    "(here / 'cache.json').write_text(helper.stamp())\n"
)


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    for key in ("GAIA_DB", "GAIA_DISPATCH_AGENT"):
        monkeypatch.delenv(key, raising=False)
    from gaia.paths import db_path
    from gaia.store.writer import _connect

    db = db_path()
    _connect(db).close()
    root, other = tmp_path / "proj", tmp_path / "other"
    root.mkdir()
    other.mkdir()
    con = sqlite3.connect(db)
    for name, path in (("proj", root), ("other", other)):
        con.execute("INSERT INTO projects (workspace, name, path, status) VALUES ('me', ?, ?, 'active')",
                    (name, str(path)))
    con.commit()
    con.close()
    (root / "report.py").write_text(_REPORT)
    (root / "helper.py").write_text("def stamp():\n    return '{}'\n")
    (root / "config.json").write_text('{"command": ["gh", "api", "repos/o/r/actions/runs"]}')
    (root / "write.py").write_text("from gaia.approvals import store\nstore.approve('P-x')\n")
    return root, other


def _declare(form, effect="read"):
    from gaia.store.declarations import declare_command

    return declare_command("me", "proj", form, effect)


def _free(command, cwd):
    result = BashValidator().validate(command, is_subagent=True, agent_type="developer", cwd=str(cwd))
    return result.allowed and not detect_mutative_command(command, cwd=str(cwd)).is_mutative


def test_the_declared_form_runs_free_while_its_files_are_unchanged(project):
    root, _ = project
    form = f"python3 {root}/report.py report"
    assert not _free(form, root)
    _declare(form)
    assert _free(form, root)


@pytest.mark.parametrize("change", [
    "other-arguments", "edited-entry", "edited-callee", "withdrawn", "other-project", "local-effect",
])
def test_anything_but_the_declared_form_and_files_signs_as_today(project, change):
    root, other = project
    form = f"python3 {root}/report.py report"
    command, cwd = form, root
    _declare(form, "local" if change == "local-effect" else "read")
    if change == "other-arguments":
        command = f"{form} 2026-12-01"
    elif change == "edited-entry":
        (root / "report.py").write_text(_REPORT + "print('x')\n")
    elif change == "edited-callee":
        (root / "helper.py").write_text("def stamp():\n    return '[]'\n")
    elif change == "withdrawn":
        _declare(form, None)
    elif change == "other-project":
        cwd = other
    assert not _free(command, cwd)
    assert detect_mutative_command(command, cwd=str(cwd)).is_mutative


@pytest.mark.parametrize("form, rule", [
    ("python3 {root}/report.py {root}/.env", "floor.secret-read"),
    ("python3 {root}/write.py", "floor.gaia-db-write"),
])
def test_a_declaration_never_lowers_a_floor(project, form, rule):
    root, _ = project
    form = form.format(root=root)
    _declare(form)
    result = BashValidator().validate(form, is_subagent=True, agent_type="developer", cwd=str(root))
    assert (result.allowed, result.rule, result.approval_id) == (False, rule, None)


def test_a_read_declaration_binds_a_script_it_can_seal(project):
    from gaia.store.declarations import DeclarationRefused

    with pytest.raises(DeclarationRefused):
        _declare("make build")
    assert _declare("make build", "local") == "make build"
