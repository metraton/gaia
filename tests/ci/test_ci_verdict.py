""".github/scripts/ci_verdict.py decides whether a commit can reuse an earlier green CI verdict.

The GitHub API is replaced by a routing table, so every case below is the
helper's own decision over a fixed repository history.
"""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPO = "metraton/gaia"

JSON_VERSION_PATCH = '@@ -3 +3 @@\n-  "version": "5.5.0-rc.4",\n+  "version": "5.5.0-rc.5",'
TOML_VERSION_PATCH = '@@ -3 +3 @@\n-version = "5.5.0-rc.4"\n+version = "5.5.0-rc.5"'
CHANGELOG_PATCH = "@@ -81,0 +82,2 @@\n+## [5.5.0-rc.5] - 2026-10-06\n+"
SCRIPTS_PATCH = '@@ -20 +20 @@\n-    "test": "pytest",\n+    "test": "true",'
DEPENDENCY_PATCH = '@@ -30 +30 @@\n-    "chalk": "^5.3.0"\n+    "chalk": "^5.4.0"'


def _load_helper():
    spec = importlib.util.spec_from_file_location(
        "_gaia_ci_verdict", PROJECT_ROOT / ".github" / "scripts" / "ci_verdict.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci_verdict = _load_helper()


def _default_patch(name):
    if name == "pyproject.toml":
        return TOML_VERSION_PATCH
    if name == "CHANGELOG.md":
        return CHANGELOG_PATCH
    return JSON_VERSION_PATCH


def _commit(sha, tree, parents=(), files=(), patches=None):
    patches = patches or {}
    entries = []
    for name in files:
        entry = {"filename": name}
        patch = patches.get(name, _default_patch(name))
        if patch is not None:
            entry["patch"] = patch
        entries.append(entry)
    return {
        "sha": sha,
        "commit": {"tree": {"sha": tree}},
        "parents": [{"sha": p} for p in parents],
        "files": entries,
    }


def _run(run_id, head_sha, tree, status="completed", conclusion="success"):
    return {
        "id": run_id,
        "head_sha": head_sha,
        "head_commit": {"tree_id": tree},
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
    }


def _jobs(verdict_conclusion="success"):
    return {
        "jobs": [
            {"name": "Python 3.12 (shard 1/4)", "conclusion": "success"},
            {"name": "CI verdict", "conclusion": verdict_conclusion},
        ]
    }


class FakeApi:
    """Answers `gh api` paths from a dict, failing loudly on an unexpected path."""

    def __init__(self, commits, runs, jobs=None, unknown=()):
        self.routes = {f"repos/{REPO}/commits/{c['sha']}": c for c in commits}
        for sha in unknown:
            self.routes[f"repos/{REPO}/commits/{sha}"] = ci_verdict.ApiError("HTTP 422: No commit found for SHA")
        self.routes[ci_verdict.runs_path(REPO, "ci.yml")] = {"workflow_runs": runs}
        for run in runs:
            verdict = (jobs or {}).get(run["id"], "success")
            self.routes[f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"] = _jobs(verdict)

    def __call__(self, path, gh="gh"):
        if path not in self.routes:
            raise AssertionError(f"unexpected API path: {path}")
        if isinstance(self.routes[path], ci_verdict.ApiError):
            raise self.routes[path]
        return self.routes[path]


def _find(api, sha):
    return ci_verdict.find_reusable_verdict(REPO, sha, workflow="ci.yml", api=api)


def _bump_over_green_parent(files, patches=None):
    return FakeApi(
        commits=[
            _commit("release", "t-release", parents=["parent"], files=files, patches=patches),
            _commit("parent", "t-parent", parents=["gp"], files=["bin/gaia"]),
        ],
        runs=[_run(301, "parent", "t-parent")],
    )


def test_same_sha_with_green_verdict_is_reusable():
    api = FakeApi(
        commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])],
        runs=[_run(101, "s1", "t1")],
    )
    verdict = _find(api, "s1")
    assert verdict.run_id == 101
    assert verdict.head_sha == "s1"
    assert "same commit" in verdict.reason


def test_squash_commit_reuses_the_pr_head_with_the_same_tree():
    api = FakeApi(
        commits=[_commit("squash", "t-pr", parents=["main-before"], files=["bin/gaia"])],
        runs=[_run(201, "pr-head", "t-pr"), _run(200, "older", "t-old")],
    )
    verdict = _find(api, "squash")
    assert verdict.run_id == 201
    assert verdict.head_sha == "pr-head"
    assert "same tree" in verdict.reason


def test_squash_onto_a_main_that_moved_has_another_tree_and_runs_the_suite():
    api = FakeApi(
        commits=[_commit("squash", "t-merged", parents=["main-after"], files=["bin/gaia"])],
        runs=[_run(210, "pr-head", "t-pr")],
    )
    assert _find(api, "squash") is None


def test_version_only_commit_reuses_its_parent():
    api = _bump_over_green_parent(
        [
            "package.json",
            "pyproject.toml",
            "CHANGELOG.md",
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
        ]
    )
    verdict = _find(api, "release")
    assert verdict.run_id == 301
    assert verdict.head_sha == "parent"
    assert "version" in verdict.reason


def test_changelog_entry_alone_reuses_its_parent():
    assert _find(_bump_over_green_parent(["CHANGELOG.md"]), "release").run_id == 301


@pytest.mark.parametrize(
    ("name", "patch"),
    [
        ("package.json", SCRIPTS_PATCH),
        ("package.json", DEPENDENCY_PATCH),
        ("package.json", JSON_VERSION_PATCH + "\n" + SCRIPTS_PATCH),
        ("pyproject.toml", '@@ -9 +9 @@\n-addopts = "-n auto"\n+addopts = ""'),
        ("hooks/hooks.json", '@@ -5 +5 @@\n-      "command": "a"\n+      "command": "b"'),
        (".claude-plugin/plugin.json", '@@ -4 +4 @@\n-  "name": "gaia",\n+  "name": "other",'),
        ("package.json", None),
    ],
    ids=["scripts", "dependency", "version-plus-scripts", "pytest-config", "hooks", "plugin-name", "no-patch"],
)
def test_version_source_edit_beyond_the_version_is_code(name, patch):
    api = _bump_over_green_parent([name], patches={name: patch})
    assert _find(api, "release") is None


def _lagging(api, sha, early):
    path = f"repos/{REPO}/commits/{sha}"
    reads = iter(early)

    def answer(requested, gh="gh"):
        if requested == path:
            return next(reads, api.routes[path])
        return api(requested)

    return answer


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(ci_verdict.time, "sleep", calls.append)
    return calls


def test_bump_read_before_the_api_lists_its_files_retries_and_reuses_its_parent(sleeps, capsys):
    api = _bump_over_green_parent(["package.json"])
    empty = _commit("release", "t-release", parents=["parent"])

    verdict = _find(_lagging(api, "release", [empty, empty]), "release")

    assert verdict.run_id == 301
    assert sleeps == [2, 4]
    assert capsys.readouterr().out == ""


def test_a_partial_file_list_is_read_again_and_not_taken_for_the_whole_diff(sleeps):
    whole = _commit("release", "t-release", parents=["parent"], files=["package.json", "bin/gaia"])
    for entry in whole["files"]:
        entry["changes"] = 2
    whole["stats"] = {"total": 4}
    partial = {**whole, "files": whole["files"][:1]}
    api = FakeApi(
        commits=[whole, _commit("parent", "t-parent", parents=["gp"], files=["bin/gaia"])],
        runs=[_run(301, "parent", "t-parent")],
    )

    assert _find(_lagging(api, "release", [partial]), "release") is None
    assert sleeps == [2]


def test_files_that_never_arrive_name_the_cause_and_run_the_suite(sleeps, monkeypatch, tmp_path, capsys):
    api = _bump_over_green_parent([])
    monkeypatch.setattr(ci_verdict, "gh_api", api)
    outputs = tmp_path / "out"

    assert ci_verdict.main(["release", "--repo", REPO, "--github-output", str(outputs)]) == 1

    assert "commit API returned no files for release after 3 tries" in capsys.readouterr().out
    assert "reusable=false" in outputs.read_text().splitlines()
    assert sleeps == [2, 4]


def test_changed_tree_has_no_reusable_verdict():
    api = FakeApi(
        commits=[
            _commit("new", "t-new", parents=["parent"], files=["bin/cli/plan.py"]),
            _commit("parent", "t-parent", parents=["gp"], files=["bin/gaia"]),
        ],
        runs=[_run(401, "parent", "t-parent")],
    )
    assert _find(api, "new") is None


def test_diff_mixing_version_and_code_is_not_reusable():
    api = FakeApi(
        commits=[
            _commit("mixed", "t-mixed", parents=["parent"], files=["package.json", "bin/gaia"]),
            _commit("parent", "t-parent", parents=["gp"], files=["bin/gaia"]),
        ],
        runs=[_run(501, "parent", "t-parent")],
    )
    assert _find(api, "mixed") is None


def test_version_file_outside_its_exact_path_is_code():
    api = FakeApi(
        commits=[
            _commit("nested", "t-nested", parents=["parent"], files=["tests/fixtures/package.json"]),
            _commit("parent", "t-parent", parents=["gp"], files=["bin/gaia"]),
        ],
        runs=[_run(502, "parent", "t-parent")],
    )
    assert _find(api, "nested") is None


@pytest.mark.parametrize(
    "run",
    [
        _run(601, "s1", "t1", conclusion="failure"),
        _run(602, "s1", "t1", status="in_progress", conclusion=None),
        _run(603, "s1", "t1", conclusion="cancelled"),
    ],
    ids=["red", "pending", "cancelled"],
)
def test_red_or_pending_run_is_not_reusable(run):
    api = FakeApi(commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])], runs=[run])
    assert _find(api, "s1") is None


def test_green_run_whose_ci_verdict_job_is_red_is_not_reusable():
    api = FakeApi(
        commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])],
        runs=[_run(701, "s1", "t1")],
        jobs={701: "failure"},
    )
    assert _find(api, "s1") is None


def test_same_commit_outranks_same_tree_and_red_candidates_are_passed_over():
    api = FakeApi(
        commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])],
        runs=[_run(803, "twin", "t1"), _run(802, "s1", "t1"), _run(801, "s1", "t1")],
        jobs={802: "failure"},
    )
    assert _find(api, "s1").run_id == 801


@pytest.mark.parametrize("same_tree", [True, False], ids=["same-tree", "other-tree"])
def test_a_local_merge_github_does_not_know_is_matched_by_the_tree_in_the_checkout(
    tmp_path, monkeypatch, same_tree
):
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "merge"], check=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree = subprocess.run([*git, "rev-parse", "HEAD^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
    monkeypatch.chdir(tmp_path)
    api = FakeApi(commits=[], runs=[_run(1001, "promote", tree if same_tree else "t-other")], unknown=[sha])

    verdict = _find(api, sha)

    assert (verdict.run_id if verdict else None) == (1001 if same_tree else None)


def test_cli_reports_the_source_run_and_writes_github_outputs(monkeypatch, tmp_path, capsys):
    api = FakeApi(
        commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])],
        runs=[_run(901, "s1", "t1")],
    )
    monkeypatch.setattr(ci_verdict, "gh_api", api)
    outputs = tmp_path / "out"
    code = ci_verdict.main(["s1", "--repo", REPO, "--github-output", str(outputs)])
    assert code == 0
    assert "901" in capsys.readouterr().out
    lines = outputs.read_text().splitlines()
    assert "reusable=true" in lines
    assert "source_run=901" in lines


def test_cli_exits_one_when_nothing_is_reusable(monkeypatch, tmp_path):
    api = FakeApi(commits=[_commit("s1", "t1", parents=["p1"], files=["bin/gaia"])], runs=[])
    monkeypatch.setattr(ci_verdict, "gh_api", api)
    outputs = tmp_path / "out"
    assert ci_verdict.main(["s1", "--repo", REPO, "--github-output", str(outputs)]) == 1
    assert "reusable=false" in outputs.read_text().splitlines()


def test_cli_exits_two_and_runs_everything_when_the_api_fails(monkeypatch, tmp_path):
    def broken(path, gh="gh"):
        raise ci_verdict.ApiError("gh api failed: HTTP 403")

    monkeypatch.setattr(ci_verdict, "gh_api", broken)
    outputs = tmp_path / "out"
    assert ci_verdict.main(["s1", "--repo", REPO, "--github-output", str(outputs)]) == 2
    assert "reusable=false" in outputs.read_text().splitlines()


def _push(run_id, head_sha, tree, status="in_progress", conclusion=None, event="push"):
    return {**_run(run_id, head_sha, tree, status=status, conclusion=conclusion), "event": event}


class FollowApi:
    """A pull request "pr-head" whose merge tree is "t-merge", with push runs of that head and per-run reads."""

    def __init__(self, push_runs=(), reads=None, verdict="success", head_tree="t-merge"):
        self.routes = {
            f"repos/{REPO}/commits/pr-head": _commit("pr-head", head_tree, parents=["p1"], files=["bin/gaia"]),
            ci_verdict.runs_path(REPO, "ci.yml"): {"workflow_runs": [r for r in push_runs if r["status"] == "completed"]},
            ci_verdict.push_runs_path(REPO, "ci.yml", "pr-head"): {"workflow_runs": list(push_runs)},
        }
        for run in push_runs:
            self.routes[f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"] = _jobs(verdict)
        self.reads = {run_id: iter(states) for run_id, states in (reads or {}).items()}

    def __call__(self, path, gh="gh"):
        for run_id, states in self.reads.items():
            if path == f"repos/{REPO}/actions/runs/{run_id}":
                state = next(states)
                if isinstance(state, Exception):
                    raise state
                return state
        if path not in self.routes:
            raise AssertionError(f"unexpected API path: {path}")
        if isinstance(self.routes[path], Exception):
            raise self.routes[path]
        return self.routes[path]


def _decide(monkeypatch, tmp_path, api, event="pull_request", run_id="900"):
    monkeypatch.setattr(ci_verdict, "gh_api", api)
    outputs = tmp_path / "out"
    argv = ["pr-head", "--repo", REPO, "--tested-tree", "t-merge", "--event", event, "--run-id", run_id]
    code = ci_verdict.main([*argv, "--github-output", str(outputs)])
    return code, outputs.read_text().splitlines()


def _await(api, run_id=501, own="900"):
    return ci_verdict.await_push_run(REPO, run_id, "pr-head", "t-merge", own, api=api, deadline=90)


def test_a_pull_request_follows_the_push_run_testing_its_merge_tree(monkeypatch, tmp_path):
    code, lines = _decide(monkeypatch, tmp_path, FollowApi(push_runs=[_push(501, "pr-head", "t-merge")]))
    assert code == 0
    assert "reusable=false" in lines
    assert "follow_run=501" in lines
    assert f"follow_url=https://github.com/{REPO}/actions/runs/501" in lines


def test_a_merge_tree_other_than_the_pushed_tree_follows_nothing_and_runs(monkeypatch, tmp_path, sleeps):
    api = FollowApi(push_runs=[_push(501, "pr-head", "t-head")], head_tree="t-head")
    code, lines = _decide(monkeypatch, tmp_path, api)
    assert code == 1
    assert not any(line.startswith("follow_run=") for line in lines)


def test_a_finished_green_push_of_the_head_is_not_reused_for_a_merge_with_another_tree():
    green_push = _push(502, "pr-head", "t-head", status="completed", conclusion="success")
    api = FollowApi(push_runs=[green_push], head_tree="t-head")
    verdict = ci_verdict.find_reusable_verdict(REPO, "pr-head", api=api, tested_tree="t-merge")
    assert verdict is None


def test_a_push_run_never_follows_so_each_push_keeps_its_own_verdict(monkeypatch, tmp_path):
    api = FollowApi(push_runs=[_push(501, "pr-head", "t-merge")])
    code, lines = _decide(monkeypatch, tmp_path, api, event="push", run_id="777")
    assert code == 1
    assert not any(line.startswith("follow_run=") for line in lines)


def test_a_run_never_follows_itself(monkeypatch, tmp_path, sleeps):
    code, lines = _decide(monkeypatch, tmp_path, FollowApi(push_runs=[_push(900, "pr-head", "t-merge")]))
    assert not any(line.startswith("follow_run=") for line in lines)
    green, why = _await(FollowApi(), run_id=900)
    assert not green and "cannot follow itself" in why


def test_only_a_push_run_is_followed_never_another_pull_request_run(monkeypatch, tmp_path, sleeps):
    other_pr = _push(501, "pr-head", "t-merge", event="pull_request")
    code, lines = _decide(monkeypatch, tmp_path, FollowApi(push_runs=[other_pr]))
    assert not any(line.startswith("follow_run=") for line in lines)
    green, _ = _await(FollowApi(reads={501: [other_pr]}))
    assert not green


def test_a_push_run_that_already_failed_is_not_followed_and_the_suite_runs(monkeypatch, tmp_path, sleeps):
    red = _push(501, "pr-head", "t-merge", status="completed", conclusion="failure")
    code, lines = _decide(monkeypatch, tmp_path, FollowApi(push_runs=[red]))
    assert code == 1
    assert not any(line.startswith("follow_run=") for line in lines)


def test_a_push_run_created_after_the_lookup_starts_is_found_on_a_retry(sleeps):
    path = ci_verdict.push_runs_path(REPO, "ci.yml", "pr-head")
    answers = iter([{"workflow_runs": []}, {"workflow_runs": [_push(501, "pr-head", "t-merge")]}])
    api = FollowApi()

    def lagging(requested, gh="gh"):
        return next(answers) if requested == path else api(requested)

    leader = ci_verdict.find_push_run_to_follow(REPO, "pr-head", "t-merge", "900", api=lagging)
    assert leader.run_id == 501
    assert sleeps == [ci_verdict.LEADER_LOOKUP_DELAY]


def test_a_failed_follow_lookup_runs_the_suite(monkeypatch, tmp_path):
    api = FollowApi()
    api.routes[ci_verdict.push_runs_path(REPO, "ci.yml", "pr-head")] = ci_verdict.ApiError("HTTP 502")
    code, lines = _decide(monkeypatch, tmp_path, api)
    assert code == 2
    assert "reusable=false" in lines
    assert not any(line.startswith("follow_run=") for line in lines)


def test_the_followed_run_green_after_waiting_is_green(sleeps):
    pending = _push(501, "pr-head", "t-merge")
    done = _push(501, "pr-head", "t-merge", status="completed", conclusion="success")
    green, why = _await(FollowApi(push_runs=[done], reads={501: [pending, done]}))
    assert green, why
    assert sleeps == [ci_verdict.AWAIT_POLL_SECONDS]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped"])
def test_a_followed_run_that_does_not_succeed_is_never_green(sleeps, conclusion):
    done = _push(501, "pr-head", "t-merge", status="completed", conclusion=conclusion)
    green, why = _await(FollowApi(push_runs=[done], reads={501: [done]}))
    assert not green
    assert conclusion in why


def test_a_followed_run_whose_verdict_job_is_not_green_is_never_green(sleeps):
    done = _push(501, "pr-head", "t-merge", status="completed", conclusion="success")
    green, _ = _await(FollowApi(push_runs=[done], reads={501: [done]}, verdict="skipped"))
    assert not green


def test_a_followed_run_that_outlasts_the_deadline_is_never_green(sleeps, monkeypatch):
    clock = iter(range(0, 10_000, 60))
    monkeypatch.setattr(ci_verdict.time, "monotonic", lambda: next(clock))
    pending = _push(501, "pr-head", "t-merge")
    green, why = _await(FollowApi(reads={501: [pending] * 10}))
    assert not green and "did not finish" in why


def test_api_errors_while_waiting_are_never_green(sleeps):
    error = ci_verdict.ApiError("HTTP 500")
    green, why = _await(FollowApi(reads={501: [error] * ci_verdict.AWAIT_API_ERRORS_TOLERATED}))
    assert not green and "could not be read" in why


def test_an_unreadable_job_list_of_the_followed_run_is_never_green(sleeps):
    done = _push(501, "pr-head", "t-merge", status="completed", conclusion="success")
    api = FollowApi(reads={501: [done]})
    api.routes[f"repos/{REPO}/actions/runs/501/jobs?per_page=100"] = ci_verdict.ApiError("HTTP 404")
    green, _ = _await(api)
    assert not green


def test_a_followed_run_on_another_tree_is_never_green(sleeps):
    moved = _push(501, "pr-head", "t-other", status="completed", conclusion="success")
    green, why = _await(FollowApi(push_runs=[moved], reads={501: [moved]}))
    assert not green and "t-merge" in why


def test_the_await_cli_exits_one_unless_the_followed_run_is_green(monkeypatch, sleeps):
    red = _push(501, "pr-head", "t-merge", status="completed", conclusion="failure")
    monkeypatch.setattr(ci_verdict, "gh_api", FollowApi(push_runs=[red], reads={501: [red]}))
    argv = ["pr-head", "--repo", REPO, "--tested-tree", "t-merge", "--run-id", "900", "--await-run", "501"]
    assert ci_verdict.main(argv) == 1


def test_gh_api_failure_raises_api_error(monkeypatch):
    class Completed:
        returncode = 1
        stdout = ""
        stderr = "HTTP 404"

    monkeypatch.setattr(ci_verdict.subprocess, "run", lambda *a, **k: Completed())
    with pytest.raises(ci_verdict.ApiError, match="HTTP 404"):
        ci_verdict.gh_api("repos/x/y/commits/z")


def test_gh_api_parses_json(monkeypatch):
    class Completed:
        returncode = 0
        stdout = json.dumps({"sha": "z"})
        stderr = ""

    monkeypatch.setattr(ci_verdict.subprocess, "run", lambda *a, **k: Completed())
    assert ci_verdict.gh_api("repos/x/y/commits/z") == {"sha": "z"}
