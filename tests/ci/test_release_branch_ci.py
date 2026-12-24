"""CI tests a pull request into a release branch, every push to one, and keeps a pre-release off main."""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
JOBS = CI["jobs"]
# PyYAML reads the bare workflow key ``on`` as the boolean True.
TRIGGERS = CI[True]


def _load_guard():
    spec = importlib.util.spec_from_file_location(
        "_gaia_main_version_guard", ROOT / ".github" / "scripts" / "main_version_guard.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(root, version, **overrides):
    versions = {"package.json": version, "plugin": version, "pyproject.toml": version}
    versions.update(overrides)
    (root / ".claude-plugin").mkdir()
    (root / "package.json").write_text(json.dumps({"version": versions["package.json"]}), encoding="utf-8")
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": versions["plugin"]}), encoding="utf-8")
    (root / "pyproject.toml").write_text(f'[project]\nversion = "{versions["pyproject.toml"]}"\n', encoding="utf-8")
    return root


def test_pull_requests_into_release_branches_run_ci_like_pushes_to_them():
    assert "release/**" in TRIGGERS["pull_request"]["branches"]
    assert "main" in TRIGGERS["pull_request"]["branches"]
    assert TRIGGERS["push"]["branches"] == TRIGGERS["pull_request"]["branches"]


def test_a_push_to_a_release_branch_is_never_superseded_by_the_next_one():
    concurrency = CI["concurrency"]
    assert "startsWith(github.ref, 'refs/heads/release/')" in concurrency["group"]
    assert "github.sha" in concurrency["group"]
    assert concurrency["cancel-in-progress"] is True


def test_the_reuse_decision_still_looks_up_the_pull_request_head():
    (lookup,) = [s for s in JOBS["decide"]["steps"] if s.get("id") == "lookup"]
    assert lookup["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert "if" not in JOBS["decide"]


def test_the_main_guard_runs_for_main_only_and_reaches_the_verdict():
    condition = JOBS["main-version-guard"]["if"]
    assert "github.base_ref == 'main'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "release" not in condition
    assert "decide" not in JOBS["main-version-guard"].get("needs", [])
    assert "main-version-guard" in JOBS["ci-verdict"]["needs"]


WINDOWS_PROBES = [
    "tests/hooks/adapters/test_shell_channel_gate.py",
    "tests/hooks/modules/security/test_windows_path_spellings.py",
    "tests/hooks/modules/security/test_windows_operand_forms.py",
    "tests/hooks/modules/security/test_windows_attached_values.py",
    "tests/hooks/modules/security/test_windows_executable_identity.py",
    "tests/hooks/adapters/test_powershell_command_positions.py",
    "tests/hooks/modules/security/test_install_channel_identity.py",
    "tests/approvals/test_host_sandbox_windows.py",
    "tests/hooks/adapters/test_codex_launch_windows.py",
    "tests/hooks/modules/session/test_session_watch.py",
    "tests/hooks/modules/security/test_path_shell_guard.py",
    "tests/hooks/modules/security/test_path_shell_routes.py",
    "tests/hooks/modules/security/test_patch_reader.py",
]


def _run_scripts(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_the_windows_probes_run_on_their_own_runner_without_waiting_for_pack():
    job = JOBS["windows-security"]
    assert job["runs-on"] == "windows-latest"
    assert "pack" not in job.get("needs", [])
    (python,) = [s for s in job["steps"] if s.get("uses", "").startswith("actions/setup-python")]
    assert python["with"]["python-version"] == "3.12"
    scripts = _run_scripts(job)
    assert "pytest==8.3.5" in scripts and "pyyaml" in scripts and "pytest-xdist" in scripts
    (probe_run,) = [line for line in scripts.splitlines() if "-m pytest" in line]
    assert [word for word in probe_run.split() if word.startswith("tests/")] == WINDOWS_PROBES
    compat = _run_scripts(JOBS["windows-compat"])
    assert not any(path in compat for path in WINDOWS_PROBES)
    assert "tests/cli/test_release_install_smoke.py" in compat


def test_the_verdict_fails_unless_the_windows_probes_succeeded():
    verdict = JOBS["ci-verdict"]
    assert "windows-security" in verdict["needs"]
    (check,) = [s for s in verdict["steps"] if "needs.windows-security.result" in s.get("if", "")]
    assert "!= 'success'" in check["if"]
    assert check["run"].strip() == "exit 1"


@pytest.mark.parametrize("job", ["test-python", "test-opencode", "upgrade", "sandbox-install", "windows-security", "windows-compat"])
def test_a_run_that_follows_a_push_run_skips_every_heavy_job(job):
    assert "decide" in JOBS[job]["needs"]
    assert "needs.decide.outputs.follow_run == ''" in JOBS[job]["if"]


def test_the_reuse_decision_is_given_the_tree_the_jobs_test():
    (lookup,) = [s for s in JOBS["decide"]["steps"] if s.get("id") == "lookup"]
    assert "git rev-parse 'HEAD^{tree}'" in lookup["run"]
    assert '--tested-tree "$tree"' in lookup["run"]
    assert "follow_run" in JOBS["decide"]["outputs"]


def test_a_followed_push_run_must_be_awaited_green_for_the_verdict_to_pass():
    follow = JOBS["follow-push"]
    assert follow["needs"] == "decide"
    assert follow["if"] == "${{ needs.decide.outputs.follow_run != '' }}"
    assert follow["timeout-minutes"] <= 60
    assert '--await-run "$FOLLOW_RUN"' in _run_scripts(follow)
    verdict = JOBS["ci-verdict"]
    assert "follow-push" in verdict["needs"]
    (check,) = [s for s in verdict["steps"] if "needs.follow-push.result" in s.get("if", "")]
    assert "needs.decide.outputs.follow_run != ''" in check["if"]
    assert "!= 'success'" in check["if"]
    assert check["run"].strip() == "exit 1"


def test_a_stable_tree_passes_the_main_guard(tmp_path, capsys):
    assert _load_guard().main(["--root", str(_tree(tmp_path, "5.8.0"))]) == 0


@pytest.mark.parametrize(
    "source", ["package.json", "plugin", "pyproject.toml"], ids=["package", "plugin", "pyproject"]
)
def test_a_pre_release_in_any_version_source_fails_the_main_guard(tmp_path, capsys, source):
    root = _tree(tmp_path, "5.8.0", **{source: "5.8.0-rc.1"})
    assert _load_guard().main(["--root", str(root)]) == 1
    assert "5.8.0-rc.1" in capsys.readouterr().err
