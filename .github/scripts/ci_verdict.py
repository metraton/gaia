#!/usr/bin/env python3
"""Find an earlier green "CI verdict" that a commit can reuse instead of testing its tree again.

A completed CI run whose "CI verdict" job succeeded is reusable for SHA when its
head commit is, in order of preference:

  1. SHA itself;
  2. another commit with SHA's tree -- the PR head a squash merge reproduces;
  3. SHA's only parent, when parent..SHA changes version declarations only
     (the chore(release) commit).

When the caller tests another tree than SHA's -- a pull request's merge with a
base that moved -- only a push run of that very tree is reusable.

A pull_request run whose tree a push run of the same head is testing right now
follows that run instead of testing the tree again: --await-run then waits for
it and succeeds only on its green "CI verdict". A push run never follows, so
every push keeps a verdict of its own and no two runs can wait on each other.

Everything is read through the GitHub API with `gh api`, so the answer does not
depend on how much history the caller's checkout holds; only a SHA GitHub does
not know, such as an unpushed merge, has its tree read from the checkout and
can match by tree alone.

Exit status: 0 a verdict is reusable or a run is followed, 1 neither, 2 the API
could not answer. With --await-run: 0 the followed run is green, 1 it is not or
could not be confirmed.
"""

import argparse
import functools
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass

VERDICT_JOB = "CI verdict"

VERSION_FILES = frozenset({"package.json", "pyproject.toml", "CHANGELOG.md", "hooks/hooks.json"})
VERSION_DIRS = (".claude-plugin/",)

# These files also carry scripts, dependencies, test options and hook commands,
# so a name in them proves nothing: only a changed line that is the version
# declaration itself leaves the tested code as it was.
VERSION_LINE = re.compile(r'^\s*(?:"version"\s*:\s*"[^"]+",?|version\s*=\s*"[^"]+")\s*$')
# CHANGELOG.md is prose: any edit to it leaves the tested code as it was.
PROSE_FILE = "CHANGELOG.md"

# Seconds after a push the commit API can answer with an empty or partial file
# list, which would hide a version-only diff from the parent rule.
FILE_LIST_TRIES = 3
FILE_LIST_FIRST_DELAY = 2

# The push and pull_request runs of one push are created seconds apart, in
# either order, so a pull_request run looks for its push run more than once.
LEADER_LOOKUP_TRIES = 3
LEADER_LOOKUP_DELAY = 5

AWAIT_POLL_SECONDS = 30
AWAIT_DEADLINE_SECONDS = 50 * 60
AWAIT_API_ERRORS_TOLERATED = 3


class ApiError(RuntimeError):
    """`gh api` failed or returned something that is not JSON."""


@dataclass(frozen=True)
class Verdict:
    run_id: int
    url: str
    head_sha: str
    reason: str


def gh_api(path, gh="gh"):
    """Return the decoded JSON body of `<gh> api <path>`, raising ApiError on failure."""
    result = subprocess.run([gh, "api", path], capture_output=True, text=True)
    if result.returncode != 0:
        raise ApiError(f"gh api {path} failed: {result.stderr.strip()}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ApiError(f"gh api {path} returned invalid JSON: {exc}") from exc


def runs_path(repo, workflow):
    """API path listing the workflow's 100 most recent successful runs."""
    return f"repos/{repo}/actions/workflows/{workflow}/runs?status=success&per_page=100"


def _edits_only_the_version(entry):
    name = entry["filename"]
    if name == PROSE_FILE:
        return True
    if name not in VERSION_FILES and not name.startswith(VERSION_DIRS):
        return False
    edits = [
        line[1:]
        for line in (entry.get("patch") or "").splitlines()
        if line.startswith(("+", "-"))
    ]
    return bool(edits) and all(VERSION_LINE.match(line) for line in edits)


def is_version_only(files):
    """True when a non-empty diff changes version declarations and nothing else.

    *files* are the commit API's file entries; one without a patch (too large
    or binary) cannot be shown to change only the version, so it is not.
    """
    return bool(files) and all(_edits_only_the_version(entry) for entry in files)


def _verdict_is_green(repo, run_id, api):
    jobs = api(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")["jobs"]
    return any(job["name"] == VERDICT_JOB and job["conclusion"] == "success" for job in jobs)


def local_tree(sha):
    """Return the tree of SHA in the checkout of the current directory, or None when git cannot read it."""
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{sha}^{{tree}}"], capture_output=True, text=True
    )
    return result.stdout.strip() if result.returncode == 0 else None


def find_reusable_verdict(repo, sha, workflow="ci.yml", api=gh_api, tested_tree=None):
    """Return the Verdict SHA can reuse, or None when the tree under test still needs testing.

    *tested_tree* is the tree the caller's jobs check out when it is not SHA's
    own, as with a pull request's merge.
    """
    try:
        commit = api(f"repos/{repo}/commits/{sha}")
    except ApiError:
        tree = local_tree(sha)
        if tree is None:
            raise
        rules = [(lambda run: run["head_commit"]["tree_id"] == tree, "same tree, read from the local checkout")]
    else:
        tree = commit["commit"]["tree"]["sha"]
        if not tested_tree or tested_tree == tree:
            rules = _commit_rules(repo, sha, commit, api)
    if tested_tree and tested_tree != tree:
        rules = [(lambda run: _is_push_of_tree(run, tested_tree), "a push run tested the tree of this merge")]

    runs = [
        run
        for run in api(runs_path(repo, workflow))["workflow_runs"]
        if run["status"] == "completed" and run["conclusion"] == "success"
    ]
    for matches, reason in rules:
        for run in runs:
            if matches(run) and _verdict_is_green(repo, run["id"], api):
                return Verdict(run["id"], run["html_url"], run["head_sha"], reason)
    return None


def _is_push_of_tree(run, tree):
    return run.get("event") == "push" and run["head_commit"]["tree_id"] == tree


def push_runs_path(repo, workflow, sha):
    """API path listing the workflow's push runs of SHA."""
    return f"repos/{repo}/actions/workflows/{workflow}/runs?event=push&head_sha={sha}&per_page=100"


def _can_lead(run, sha, tested_tree, own_run_id):
    return (
        _is_push_of_tree(run, tested_tree)
        and run["head_sha"] == sha
        and str(run["id"]) != str(own_run_id)
        and (run["status"] != "completed" or run["conclusion"] == "success")
    )


def find_push_run_to_follow(repo, sha, tested_tree, own_run_id, workflow="ci.yml", api=gh_api):
    """Return the push run of SHA that tests TESTED_TREE and has not failed, or None."""
    for attempt in range(LEADER_LOOKUP_TRIES):
        if attempt:
            time.sleep(LEADER_LOOKUP_DELAY)
        runs = api(push_runs_path(repo, workflow, sha))["workflow_runs"]
        leaders = [run for run in runs if _can_lead(run, sha, tested_tree, own_run_id)]
        if leaders:
            leader = max(leaders, key=lambda run: run["id"])
            return Verdict(leader["id"], leader["html_url"], leader["head_sha"], "push run of the same tree")
    return None


def await_push_run(repo, run_id, sha, tested_tree, own_run_id, api=gh_api, deadline=AWAIT_DEADLINE_SECONDS):
    """Wait for push run RUN_ID to finish; return (green, explanation).

    Green only when that run is a push of SHA with TESTED_TREE, is not this run,
    and concluded with a successful "CI verdict" job. A failure, cancellation,
    the deadline, or AWAIT_API_ERRORS_TOLERATED API errors in a row answer
    not green.
    """
    if str(run_id) == str(own_run_id):
        return False, f"run {run_id} is this run; a run cannot follow itself"
    started = time.monotonic()
    errors = 0
    while True:
        try:
            run = api(f"repos/{repo}/actions/runs/{run_id}")
        except ApiError as exc:
            errors += 1
            if errors >= AWAIT_API_ERRORS_TOLERATED:
                return False, f"run {run_id} could not be read {errors} times in a row: {exc}"
        else:
            errors = 0
            if not (_is_push_of_tree(run, tested_tree) and run["head_sha"] == sha):
                return False, f"run {run_id} is not a push of {sha} with tree {tested_tree}"
            if run["status"] == "completed":
                if run["conclusion"] != "success":
                    return False, f"run {run_id} concluded {run['conclusion']}"
                try:
                    green = _verdict_is_green(repo, run_id, api)
                except ApiError as exc:
                    return False, f"the jobs of run {run_id} could not be read: {exc}"
                if not green:
                    return False, f'run {run_id} has no successful "{VERDICT_JOB}" job'
                return True, f"run {run_id} passed this tree"
        if time.monotonic() - started >= deadline:
            return False, f"run {run_id} did not finish within {deadline} s"
        time.sleep(AWAIT_POLL_SECONDS)


def _file_list_gap(commit):
    files = commit.get("files") or []
    if not files:
        return "no files"
    total = (commit.get("stats") or {}).get("total")
    if total is None or not all("changes" in entry for entry in files):
        return None
    listed = sum(entry["changes"] for entry in files)
    return f"files covering {listed} of {total} changed lines" if listed < total else None


def _settled_files(repo, sha, commit, api):
    gap = _file_list_gap(commit)
    tries = 1
    while gap and tries < FILE_LIST_TRIES:
        time.sleep(FILE_LIST_FIRST_DELAY * 2 ** (tries - 1))
        commit = api(f"repos/{repo}/commits/{sha}")
        gap = _file_list_gap(commit)
        tries += 1
    if gap:
        print(f"commit API returned {gap} for {sha} after {tries} tries", flush=True)
        return []
    return commit["files"]


def _commit_rules(repo, sha, commit, api):
    tree = commit["commit"]["tree"]["sha"]
    rules = [
        (lambda run: run["head_sha"] == sha, "same commit"),
        (lambda run: run["head_commit"]["tree_id"] == tree, "same tree"),
    ]
    parents = commit["parents"]
    if len(parents) != 1:
        return rules
    files = _settled_files(repo, sha, commit, api)
    if is_version_only(files):
        changed = [entry["filename"] for entry in files]
        parent_sha = parents[0]["sha"]
        parent_tree = api(f"repos/{repo}/commits/{parent_sha}")["commit"]["tree"]["sha"]
        rules.append(
            (
                lambda run: run["head_commit"]["tree_id"] == parent_tree,
                f"parent {parent_sha} differs only in version sources ({', '.join(changed)})",
            )
        )
    return rules


def _write_outputs(path, verdict, leader=None):
    fields = {"reusable": "true" if verdict else "false"}
    if verdict:
        fields.update(source_run=verdict.run_id, source_url=verdict.url, reason=verdict.reason)
    if leader:
        fields.update(follow_run=leader.run_id, follow_url=leader.url)
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in fields.items():
            handle.write(f"{key}={value}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sha", help="commit whose tree is about to be tested")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="OWNER/NAME (default: $GITHUB_REPOSITORY)",
    )
    parser.add_argument("--workflow", default="ci.yml", help="workflow file whose runs count")
    parser.add_argument(
        "--gh",
        default="gh",
        metavar="PROGRAM",
        help="gh-compatible program the API calls run through (default: gh)",
    )
    parser.add_argument(
        "--github-output",
        metavar="PATH",
        help="also append reusable/source_run/source_url/reason/follow_run/follow_url as step outputs",
    )
    parser.add_argument("--tested-tree", metavar="TREE", help="tree the caller's jobs test, when not SHA's own")
    parser.add_argument(
        "--event",
        default=os.environ.get("GITHUB_EVENT_NAME"),
        help="event of the calling run; only pull_request follows a push run (default: $GITHUB_EVENT_NAME)",
    )
    parser.add_argument(
        "--run-id",
        default=os.environ.get("GITHUB_RUN_ID"),
        help="id of the calling run, never followed (default: $GITHUB_RUN_ID)",
    )
    parser.add_argument(
        "--await-run",
        metavar="RUN_ID",
        help="wait for this followed push run and exit 0 only on its green verdict for --tested-tree",
    )
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo is required outside GitHub Actions")
    api = functools.partial(gh_api, gh=args.gh)

    if args.await_run:
        if not args.tested_tree:
            parser.error("--await-run needs --tested-tree")
        try:
            green, why = await_push_run(args.repo, args.await_run, args.sha, args.tested_tree, args.run_id, api=api)
        except KeyError as exc:
            green, why = False, f"run {args.await_run} answered without {exc}"
        print(f"{'Green' if green else 'Not green'}: {why}", file=sys.stdout if green else sys.stderr)
        return 0 if green else 1

    leader = None
    try:
        verdict = find_reusable_verdict(args.repo, args.sha, args.workflow, api=api, tested_tree=args.tested_tree)
        if not verdict and args.event == "pull_request" and args.tested_tree:
            leader = find_push_run_to_follow(args.repo, args.sha, args.tested_tree, args.run_id, args.workflow, api=api)
    except (ApiError, KeyError) as exc:
        print(f"No CI verdict lookup for {args.sha}: {exc}. The suite runs.", file=sys.stderr)
        verdict, leader, status = None, None, 2
    else:
        status = 0 if verdict or leader else 1
        if verdict:
            print(
                f"Reusable CI verdict for {args.sha}: run {verdict.run_id} "
                f"on {verdict.head_sha} ({verdict.reason}) {verdict.url}"
            )
        elif leader:
            print(f"Following push run {leader.run_id}, which tests this same tree: {leader.url}")
        else:
            print(f"No reusable CI verdict for {args.sha}: its tree has not passed. The suite runs.")

    if args.github_output:
        _write_outputs(args.github_output, verdict, leader)
    return status


if __name__ == "__main__":
    sys.exit(main())
