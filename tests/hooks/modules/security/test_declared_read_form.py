"""A declaration never frees a command: a declared form classifies exactly as it does undeclared."""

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
    root = tmp_path / "proj"
    root.mkdir()
    con = sqlite3.connect(db)
    con.execute("INSERT INTO projects (workspace, name, path, status) VALUES ('me', 'proj', ?, 'active')",
                (str(root),))
    con.commit()
    con.close()
    (root / "report.py").write_text(_REPORT)
    (root / "helper.py").write_text("def stamp():\n    return '{}'\n")
    (root / "config.json").write_text('{"command": ["gh", "api", "repos/o/r/actions/runs"]}')
    (root / "write.py").write_text("from gaia.approvals import store\nstore.approve('P-x')\n")
    return root


def _declare(form, effect):
    from gaia.store.declarations import declare_command

    return declare_command("me", "proj", form, effect)


def _verdict(command, cwd):
    validated = BashValidator().validate(command, is_subagent=True, agent_type="developer", cwd=str(cwd))
    classified = detect_mutative_command(command, cwd=str(cwd))
    return validated.allowed, validated.rule, classified.is_mutative, classified.verb


@pytest.mark.parametrize("effect", ["read", "local", "runs-project-code", "withdrawn"])
def test_a_declared_form_with_its_files_unchanged_signs_as_undeclared(project, effect):
    form = f"python3 {project}/report.py report"
    undeclared = _verdict(form, project)
    assert undeclared[0] is False and undeclared[2] is True
    if effect == "withdrawn":
        _declare(form, "read")
    assert _declare(form, None if effect == "withdrawn" else effect) == form
    assert _verdict(form, project) == undeclared


@pytest.mark.parametrize("form, rule", [
    ("python3 {root}/report.py {root}/.env", "floor.secret-read"),
    ("python3 {root}/write.py", "floor.gaia-db-write"),
])
def test_a_declaration_never_lowers_a_floor(project, form, rule):
    form = form.format(root=project)
    _declare(form, "read")
    result = BashValidator().validate(form, is_subagent=True, agent_type="developer", cwd=str(project))
    assert (result.allowed, result.rule, result.approval_id) == (False, rule, None)
