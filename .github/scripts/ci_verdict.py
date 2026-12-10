#!/usr/bin/env python3
"""Find an earlier green "CI verdict" that a commit can reuse instead of testing its tree again.

A completed CI run whose "CI verdict" job succeeded is reusable for SHA when its
head commit is, in order of preference:

  1. SHA itself;
  2. another commit with SHA's tree -- the PR head a squash merge reproduces;
  3. SHA's only parent, when parent..SHA changes version declarations only
     (the chore(release) commit).

Everything is read through the GitHub API with `gh api`, so the answer does not
depend on how much history the caller's checkout holds; only a SHA GitHub does
not know, such as an unpushed merge, has its tree read from the checkout and
can match by tree alone.

Exit status: 0 a verdict is reusable, 1 none is, 2 the API could not answer.
"""

import argparse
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


def find_reusable_verdict(repo, sha, workflow="ci.yml", api=gh_api):
    """Return the Verdict SHA can reuse, or None when its tree still needs testing."""
    try:
        commit = api(f"repos/{repo}/commits/{sha}")
    except ApiError:
        tree = local_tree(sha)
        if tree is None:
            raise
        rules = [(lambda run: run["head_commit"]["tree_id"] == tree, "same tree, read from the local checkout")]
    else:
        rules = _commit_rules(repo, sha, commit, api)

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


def _write_outputs(path, verdict):
    fields = {"reusable": "true" if verdict else "false"}
    if verdict:
        fields.update(source_run=verdict.run_id, source_url=verdict.url, reason=verdict.reason)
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
        help="also append reusable/source_run/source_url/reason as step outputs",
    )
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo is required outside GitHub Actions")

    try:
        verdict = find_reusable_verdict(args.repo, args.sha, args.workflow, api=lambda path: gh_api(path, args.gh))
    except (ApiError, KeyError) as exc:
        print(f"No CI verdict lookup for {args.sha}: {exc}. The suite runs.", file=sys.stderr)
        verdict, status = None, 2
    else:
        status = 0 if verdict else 1
        if verdict:
            print(
                f"Reusable CI verdict for {args.sha}: run {verdict.run_id} "
                f"on {verdict.head_sha} ({verdict.reason}) {verdict.url}"
            )
        else:
            print(f"No reusable CI verdict for {args.sha}: its tree has not passed. The suite runs.")

    if args.github_output:
        _write_outputs(args.github_output, verdict)
    return status


if __name__ == "__main__":
    sys.exit(main())
