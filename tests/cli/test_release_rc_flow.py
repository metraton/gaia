"""A stable is promoted only from a published RC that passed the live smoke, and `rc` names the next candidate."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "bin"))

from cli import release  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch, _isolate_gaia_data_dir):
    """A checkout whose origin holds an annotated v5.7.2-rc.1 tag on its tip."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    (work / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.2-rc.1"}))
    (work / "main.py").write_text("print('rc')\n")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "rc")
    _git(work, "tag", "-a", "v5.7.2-rc.1", "-m", "rc")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "origin", "HEAD:refs/heads/main", "refs/tags/v5.7.2-rc.1")
    return work


def _record(version: str) -> None:
    record = release.live_smoke_record(version)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}")


def _installed(root: Path, version: str) -> Path:
    root.mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"version": version}))
    return root.resolve()


def test_the_live_smoke_takes_the_plugin_cache_and_the_npm_folder_and_ignores_a_global_copy(tmp_path, monkeypatch):
    version = "5.8.0-rc.2"
    plugins = tmp_path / "home" / ".claude" / "plugins"
    marketplace = _installed(plugins / "cache" / "gaia-marketplace" / "gaia" / version, version)
    npm_folder = tmp_path / "npm-folder"
    local = _installed(npm_folder / "node_modules" / "@jaguilar87" / "gaia", version)
    _installed(tmp_path / "npm-global" / "lib" / "node_modules" / "@jaguilar87" / "gaia", version)
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(tmp_path / "npm-global"))
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_CACHE_DIR", str(plugins))

    channels = release.live_channels(version, npm_folder)

    assert [(c.name, c.root) for c in channels] == [("marketplace", marketplace), ("npm-local", local)]


def test_the_live_smoke_without_the_npm_folder_names_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_PLUGIN_CACHE_DIR", str(tmp_path / "plugins"))

    result = release.run_live_smoke("5.8.0-rc.2", None)

    assert result["status"] == "FAIL" and "--workspace <the folder that installed it with npm>" in result["detail"]


def test_a_stable_without_an_rc_tag_is_refused(repo):
    error = release._check_promoted_from_rc(repo, "5.8.0")
    assert "no v5.8.0-rc.N tag" in error


def test_an_rc_without_a_live_smoke_is_refused(repo):
    error = release._check_promoted_from_rc(repo, "5.7.2")
    assert "5.7.2-rc.1 has no passed live smoke" in error
    assert "gaia release smoke --live --version 5.7.2-rc.1" in error


def test_a_live_smoked_rc_whose_tree_head_keeps_is_promoted(repo):
    _record("5.7.2-rc.1")
    (repo / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.2"}))
    _git(repo, "commit", "-am", "bump")
    assert release._check_promoted_from_rc(repo, "5.7.2") is None


def test_code_changed_after_the_rc_is_refused(repo):
    _record("5.7.2-rc.1")
    (repo / "main.py").write_text("print('untested')\n")
    _git(repo, "commit", "-am", "untested change")
    assert "main.py" in release._check_promoted_from_rc(repo, "5.7.2")


def test_an_rc_from_a_deleted_release_branch_is_fetched_and_promoted(repo, tmp_path):
    """The RC commit lives only behind its tag (release branch merged by squash and deleted), absent from the clone."""
    _git(repo, "checkout", "-b", "release/5.7.3")
    (repo / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.3-rc.1"}))
    (repo / "main.py").write_text("print('rc.1 of 5.7.3')\n")
    _git(repo, "commit", "-am", "rc")
    _git(repo, "tag", "-a", "v5.7.3-rc.1", "-m", "rc")
    _git(repo, "push", "origin", "HEAD:refs/heads/release/5.7.3", "refs/tags/v5.7.3-rc.1")
    _git(repo, "push", "origin", ":refs/heads/release/5.7.3")
    clone = tmp_path / "promote"
    subprocess.run(["git", "clone", "--no-tags", "--branch", "main", str(tmp_path / "origin.git"), str(clone)], check=True, capture_output=True)
    (clone / "main.py").write_text("print('rc.1 of 5.7.3')\n")
    (clone / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.3"}))
    _git(clone, "commit", "-am", "squash-merge release/5.7.3 and bump")
    _record("5.7.3-rc.1")
    assert release._check_promoted_from_rc(clone, "5.7.3") is None


def test_a_prerelease_needs_no_rc(repo):
    assert release._check_promoted_from_rc(repo, "5.7.3-rc.1") is None


@pytest.mark.parametrize(("current", "tagged", "expected"), [
    ("5.7.2-rc.1", False, "5.7.2-rc.2"),
    ("5.7.2", False, "5.7.2-rc.1"),
    ("5.7.2", True, "5.7.3-rc.1"),
])
def test_rc_names_the_next_candidate(tmp_path, current, tagged, expected):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "package.json").write_text(json.dumps({"version": current}))
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "x")
    if tagged:
        _git(tmp_path, "tag", f"v{current}")
    assert release.resolve_publish_version(tmp_path, "rc") == (expected, None)


_FAKE_PREPARE = (
    "import fs from 'fs';\n"
    "const pkg = JSON.parse(fs.readFileSync('package.json'));\n"
    "pkg.version = process.argv[2];\n"
    "fs.writeFileSync('package.json', JSON.stringify(pkg));\n"
)


@pytest.fixture
def release_branch(tmp_path, _isolate_gaia_data_dir):
    """origin holds main at 5.7.1 and release/5.7.2 at 5.7.2-rc.1; the checkout sits on its own branch at the RC."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    _git(work, "config", "user.name", "t")
    _git(work, "config", "user.email", "t@t.invalid")
    (work / "scripts").mkdir()
    (work / "scripts" / "release-prepare.mjs").write_text(_FAKE_PREPARE)
    (work / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.1"}))
    _git(work, "add", ".")
    _git(work, "commit", "-m", "5.7.1")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "origin", "HEAD:refs/heads/main")
    _git(work, "checkout", "-b", "wt/stable")
    (work / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.2-rc.1"}))
    _git(work, "commit", "-am", "rc")
    _git(work, "push", "origin", "HEAD:refs/heads/release/5.7.2")
    return work


def _origin_version(repo: Path, branch: str) -> str:
    return json.loads(_git(repo.parent / "origin.git", "show", f"{branch}:package.json"))["version"]


def test_set_stable_moves_the_release_branch_to_its_stable_and_leaves_main(release_branch):
    main_before = _git(release_branch.parent / "origin.git", "rev-parse", "main")

    results = release.run_release_set_stable(release_branch)

    assert [r["status"] for r in results] == ["PASS"] * len(results), results
    assert _origin_version(release_branch, "release/5.7.2") == "5.7.2"
    assert _git(release_branch.parent / "origin.git", "rev-parse", "main") == main_before


@pytest.mark.parametrize(("version", "branch", "expected"), [
    ("5.7.3", None, "5.7.3"),
    (None, "main", "release/5.7.2"),
])
def test_set_stable_refuses_another_version_or_main(release_branch, version, branch, expected):
    main_before = _git(release_branch.parent / "origin.git", "rev-parse", "main")

    results = release.run_release_set_stable(release_branch, version, branch=branch)

    assert len(results) == 1 and results[0]["status"] == "FAIL" and expected in results[0]["detail"]
    assert _origin_version(release_branch, "release/5.7.2") == "5.7.2-rc.1"
    assert _git(release_branch.parent / "origin.git", "rev-parse", "main") == main_before


def test_set_stable_reads_head_and_refuses_a_dirty_tree(release_branch):
    (release_branch / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.3-rc.1"}))

    results = release.run_release_set_stable(release_branch)

    assert results[0]["status"] == "FAIL" and "differs from HEAD (package.json)" in results[0]["detail"]
    assert results[0]["stable"] == "5.7.2"
    assert _origin_version(release_branch, "release/5.7.2") == "5.7.2-rc.1"


@pytest.mark.parametrize("content", ["{not json", json.dumps({"name": "@jaguilar87/gaia"})])
def test_an_unreadable_version_is_a_fail_not_a_crash(release_branch, content):
    (release_branch / "package.json").write_text(content)
    _git(release_branch, "commit", "-am", "broken version")

    assert release.run_release_set_stable(release_branch)[0]["status"] == "FAIL"
    assert "package.json at HEAD declares no readable version" in release._check_stable_at_main_tip(release_branch, "5.7.2")


def test_set_stable_refuses_a_branch_not_at_a_candidate(release_branch):
    (release_branch / "package.json").write_text(json.dumps({"name": "@jaguilar87/gaia", "version": "5.7.2"}))
    _git(release_branch, "commit", "-am", "already stable")

    results = release.run_release_set_stable(release_branch)

    assert results[0]["status"] == "FAIL" and "not an x.y.z-rc.N candidate" in results[0]["detail"]


def _merged_to_main(release_branch: Path) -> Path:
    assert release.run_release_set_stable(release_branch)[-1]["status"] == "PASS"
    _git(release_branch, "push", "origin", "HEAD:refs/heads/main")
    return release_branch


def test_a_stable_publishes_from_main_tip_when_main_declares_it(release_branch):
    assert release._check_stable_at_main_tip(_merged_to_main(release_branch), "5.7.2") is None


def test_a_stable_is_refused_when_main_declares_another_version(release_branch):
    error = release._check_stable_at_main_tip(_merged_to_main(release_branch), "5.7.3")
    assert "package.json declares 5.7.2" in error and "set-stable" in error


def test_a_stable_is_refused_when_head_is_not_main_tip(release_branch):
    repo = _merged_to_main(release_branch)
    _git(repo, "commit", "--allow-empty", "-m", "unpushed")
    assert "is not origin/main's tip" in release._check_stable_at_main_tip(repo, "5.7.2")


def test_a_stable_pushes_only_its_tag_at_main_tip(release_branch):
    repo = _merged_to_main(release_branch)
    origin = repo.parent / "origin.git"
    main_before = _git(origin, "rev-parse", "main")
    _git(repo, "tag", "-a", "v5.7.2", "-m", "Release v5.7.2")

    result = release.step_git_push(repo, "5.7.2", None)

    assert result["status"] == "PASS", result
    assert _git(origin, "rev-parse", "main") == main_before == _git(origin, "rev-parse", "v5.7.2^{commit}")


def test_a_stable_publish_neither_bumps_nor_commits(monkeypatch):
    calls = []
    monkeypatch.setattr(release, "preflight_publish", lambda *a, **k: {"status": "PASS", "push_branch": "main"})
    for name in ("step_node_deps", "step_release_prepare", "step_sandbox_install", "gate_tests",
                 "step_git_commit", "step_git_tag", "step_git_push", "step_gh_release_create"):
        monkeypatch.setattr(release, name, lambda *a, _n=name, **k: calls.append((_n, a[2:])) or {"status": "PASS"})

    release.run_release_publish(Path("/nonexistent"), "5.7.2")

    assert [n for n, _ in calls] == ["step_node_deps", "step_sandbox_install", "gate_tests", "step_git_tag",
                                     "step_git_push", "step_gh_release_create"]
    assert ("step_git_push", (None,)) in calls


def test_a_stable_folds_its_own_section_and_its_candidates_into_one(tmp_path):
    changelog = (
        "# Changelog\n\n## [Unreleased]\n\n## [5.7.2-rc.1] - 2026-11-07\n\n"
        "## [5.7.2] - 2026-11-07\n\n### Added\n\n- smoke\n\n## [5.7.1] - 2026-11-07\n\n- old\n"
    )
    script = (
        "import(process.argv[1]).then(m => process.stdout.write("
        "m.bumpChangelogText(process.argv[2], '5.7.2', '2026-11-08').text))"
    )
    module = (_REPO_ROOT / "scripts" / "changelog-bump.mjs").as_uri()
    out = subprocess.run(["node", "-e", script, module, changelog], check=True, capture_output=True, text=True).stdout
    assert out.count("## [5.7.2]") == 1
    assert "5.7.2-rc.1" not in out
    assert "- smoke" in out and "## [5.7.1]" in out
