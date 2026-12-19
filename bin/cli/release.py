"""
gaia release -- release-flow CLI group: `gaia release check`, `publish`,
`smoke` and `set-stable`.

`gaia release check [--functional]` runs the gaia-release skill's Layer 2
runbook as ONE local/offline command. It first installs the locked Node
dependencies when one is missing (`step_node_deps`, publish's step 1), then
runs, in order, the gates the `gaia-release` skill documents as Layer 2 --
"prove a clean install works on BOTH surfaces, reproducing CI" -- plus the
shared drift-free convergence gate:

  1. pre-publish:validate  -- the version-drift / manifest gate
     (`bin/pre-publish-validate.js --validate-only`).
  2. gaia:verify-install:local -- installs the tarball of the CURRENT source
     tree (packed once, after gate 1, via the shared
     `_pack_helpers.pack_tarball`, the same primitive `gaia dev` uses) into a throwaway sandbox
     (`bin/validate-sandbox.sh --tarball <tgz> --target sandbox`). This
     proves the npm/pnpm surface of exactly what `npm publish` would ship.
  3. gaia:plugin-dryrun -- packs the tarball again (bin/plugin-dryrun.sh
     does its own internal `npm pack`, so this is a wrap, not a second use of
     `pack_tarball`), extracts it, runs structural checks on the extracted
     root and validates it with `claude plugin validate`. `--functional`
     forwards to the script's opt-in `claude --plugin-dir` live probe. SKIPs
     (not fails) when the `claude` binary is not on PATH.
  4. tests -- PASS on a green "CI verdict" for HEAD's tree, found by
     `.github/scripts/ci_verdict.py`, citing the CI run; otherwise (tree not
     pushed or changed locally, CI red or pending, no network) `npm test`,
     the L1 pytest suite CI runs. `--local-suite` always runs `npm test`.
  5. convergence -- the SAME drift-free convergence `gaia dev` runs, but with
     the origin being the release ARTIFACT (this repo's package.json version)
     rather than the local source. It reuses `cli/_converge` to inspect the
     destination's 5 install surfaces and applies the schema-DIRECTION guard:
     a live DB NEWER than the artifact's schema (reverse-direction drift) is a
     hard FAIL, because installing that artifact would be REFUSED by bootstrap
     (never ship code older than the DB). This is what makes `gaia release` as
     drift-safe as `gaia dev`.
  6. opencode:surface -- the OpenCode channel rides the npm package, so this
     inspects the SAME tarball gate 2 installs, without starting OpenCode: it
     extracts it, wires it into a throwaway workspace through the wiring
     `gaia install --channel opencode` uses (`_install_helpers.configure_opencode_plugin`),
     and FAILs naming whatever is missing -- opencode/index.ts, a file it
     resolves relative to itself (./bridge.py, an imported module), an
     inventoried agent or `{file:...}` prompt, a skill link. The
     live OpenCode run stays a manual check.

Gates 1-4 are each a subprocess call to the EXISTING script/binary -- this
module never reimplements pre-publish-validate.js, validate-sandbox.sh, or
plugin-dryrun.sh; gate 5 is an in-process, read-only inspection via the shared
`cli/_converge` inspector (no reimplementation of the direction guard either),
and gate 6 an in-process inspection confined to temporary directories.
All seven gates always run (no short-circuit) so the summary reports a complete
PASS/FAIL/SKIP picture per gate.

No npm registry publish and no external repo. The only network reads are the
GitHub API lookups of gate 4 (read-only, bounded, and a failure just means
the local suite runs) and what npm pack/install reach for against the local
registry cache.

`gaia release publish [version]` is the separate Layer-3 trigger sequence -- it TRIGGERS a release, it does
not run the local confidence gate. Before step 1 it runs a read-only (T0)
preconditions gate (`preflight_publish`) that fails EARLY, loud, and
actionably rather than mid-sequence: it verifies the account the `--gh`
program runs as has push/admin on metraton/gaia, that tag `v<version>` does
not already exist (local or remote), that pytest-xdist is importable (`npm
test` uses `-n auto`), and that the origin branch the push targets can be
fast-forwarded to HEAD -- for a stable, HEAD must be `main`'s tip already
declaring it (`set-stable` moved the release branch there before its PR
merged), steps 2 and 5 are skipped and step 7 pushes only the tag. If any
precondition fails, NO step runs. Then it runs, strictly
in order and stopping at the first failure (these steps are causally
dependent, unlike `check`'s always-run-all-gates design):

  1. node deps -- `npm ci --ignore-scripts` when a declared dependency is
     missing from node_modules (a fresh worktree has none), so
     `release:prepare` can import chalk.
  2. `release:prepare <version>` (`scripts/release-prepare.mjs`) -- the
     atomic multi-source version bump + manifest regen + validate.
  3. sandbox install -- pack the bumped tree and install it with
     `bin/validate-sandbox.sh --target sandbox`, the gate
     `.github/workflows/publish.yml` runs after the release exists; refused
     when the tree differs from HEAD outside the version sources.
  4. tests -- the same `gate_tests` as check's gate 4. HEAD is now the
     parent of the version-only bump commit step 5 makes, so its green CI
     verdict covers the tree being released; only the version sources
     `release:prepare` just rewrote may differ from HEAD.
  5. `git add` + `git commit` -- LOCAL-SAFE (see `GIT_LOCAL_SAFE_SUBCOMMANDS`
     in `hooks/modules/security/mutative_verbs.py`), not Tier 3.
  6. `git tag -a v<version>` -- a NEW, force-free tag; never moves one.
  7. `git push --atomic origin HEAD:refs/heads/<branch> refs/tags/v<version>`
     -- mutates the remote; never forced, so a non-fast-forward is refused
     by git itself.
  8. `<gh> release create v<version>` -- triggers
     `.github/workflows/publish.yml` in CI.

Steps 7 and 8 run in-process: the single signature on `gaia release publish`
is their consent, with no per-step approval.

Every gh call (the push-permission check, the CI-verdict lookup, the release)
runs through the `--gh` program with the repository as cwd. That is how the
GitHub account is chosen per process: a wrapper that resolves it from the
origin owner sets GH_TOKEN for its own process only, so the command
stays one signable program and gh's active account is never switched.

Steps 7-8 are the only Tier-3 operations and are deliberately last and
separable: the hook layer will block them and require the user's approval
at runtime, and that is the intended, expected behaviour -- this module
never retries around it. This module NEVER invokes npm's own
registry-publish command itself: that command runs only inside
`publish.yml`, which publishes through npm trusted publishing (OIDC). See
`tests/cli/test_release.py` for the invocation-shape assertion that
guarantees this module never constructs that argv.

`--dry-run` prints the eight-step sequence (with the resolved version, push
target and gh account, and the Tier-3 steps called out) without mutating
anything: it runs only the read-only lookups that name the target and the
account, so nothing to approve.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

# bin/cli/release.py -> bin/cli -> bin -> gaia/ (the tree THIS module lives in).
# NOTE: when `bin/gaia` is invoked via the installed launcher, __file__ resolves
# to the slim installed copy under node_modules -- NOT the source checkout. That
# copy lacks the dev-only files a release gate must validate (build/gaia.manifest.json,
# tests/, devDependencies). `release check`/`publish` therefore resolve the
# canonical SOURCE via `resolve_source_root()` below, not this raw path.
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent

if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from cli import _converge  # type: ignore  # noqa: E402
from cli import _install_helpers  # type: ignore  # noqa: E402
from cli import _install_state  # type: ignore  # noqa: E402
from cli import _install_smoke  # type: ignore  # noqa: E402
from cli import _opencode_load  # type: ignore  # noqa: E402
from cli import _codex_load  # type: ignore  # noqa: E402
from cli import _pack_helpers  # type: ignore  # noqa: E402
from cli._pack_helpers import _is_source_checkout  # type: ignore  # noqa: E402

# How much of a gate's combined stdout+stderr each gate function keeps (from
# the END -- see the gate_* functions below). A gate's own summary/RESULT
# line is always the LAST thing it prints, so slicing from the end is what
# keeps that line in frame; slicing from the start would keep only whatever
# ran first and lose the actual verdict.
_DETAIL_TAIL = 4000

# How much of that captured tail `_report()` actually prints for a FAILED
# gate. Must stay well below `_DETAIL_TAIL` so there is always more captured
# than displayed by default, and large enough that a failing gate's own
# summary line (e.g. plugin-dryrun.sh's "RESULT: FAIL", validate-sandbox.sh's
# per-check [FAIL] lines) survives the print, not just whatever text happens
# to fall in an arbitrary 300-char window.
_REPORT_DETAIL_TAIL = 2000

# Mirrors SEMVER_RE in scripts/release-prepare.mjs -- a bare semver, no
# leading "v" (the tag adds it, the sources never carry it).
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_BUMP_KEYWORDS = ("patch", "minor", "major")

# npm-test gate timeout: 1800s by default, overridable per run with the
# GAIA_RELEASE_NPM_TEST_TIMEOUT env var (a positive integer number of seconds).
# On expiry the gate reports "TIMEOUT after Ns" rather than the raw
# TimeoutExpired, which reads like a test failure.
_NPM_TEST_TIMEOUT_ENV = "GAIA_RELEASE_NPM_TEST_TIMEOUT"
_DEFAULT_NPM_TEST_TIMEOUT = 1800

# The GitHub repo a Layer-3 publish targets -- the preconditions gate
# verifies the `--gh` program's account has push/admin here before any step runs.
_PUBLISH_REPO = "metraton/gaia"
_PUSH_REMOTE = "origin"
_DEFAULT_GH = "gh"

_GH_ACCOUNT_FIX = (
    "Pass `--gh <program>` naming a gh wrapper that sets GH_TOKEN for the right "
    "account in its own process only (one that maps the origin owner to an "
    "account); `gh auth status` lists the accounts and "
    "`gh auth login` adds a missing one. Do NOT `gh auth switch` -- the active "
    "account is global state shared with every other session on this machine."
)

_GH_OPTION_HELP = (
    "gh-compatible program every gh call runs through, with the repository as "
    "cwd (default: gh). Name a wrapper that picks the account per process "
    "to keep gh's active account out of the release"
)

# A gh failure carrying one of these is the network, not the account: the
# permission check reports it as unverified instead of blocking the release.
_GH_TRANSPORT_MARKERS = ("could not resolve host", "timeout", "timed out", "connection", "network", "tls", "eof")

# The files `release:prepare` rewrites. Keep this set inside ci_verdict.py's
# VERSION_FILES/VERSION_DIRS: CI lets the bump commit reuse its parent's
# verdict only when the bump touches nothing else, and that parent verdict is
# the one `gate_tests` cites here.
_VERSION_SOURCES = (
    "package.json",
    "pyproject.toml",
    ".claude-plugin/marketplace.json",
    ".claude-plugin/plugin.json",
    "hooks/hooks.json",
    "CHANGELOG.md",
)

# The helper is a standalone script, not a package module, and `gh api` in it
# has no timeout of its own; it is run as a subprocess against its exit-status
# contract (0 reusable, 1 none, 2 API error).
_CI_VERDICT_HELPER = Path(".github") / "scripts" / "ci_verdict.py"
_CI_VERDICT_TIMEOUT = 60

_NODE_DEPS_INSTALL = ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _run(
    cmd: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None
) -> tuple[int | None, str, str]:
    """Run *cmd*, never raising. Returns (returncode, stdout, stderr).

    returncode is None when the subprocess failed to invoke or timed out --
    callers treat that the same as a hard FAIL, with the exception detail
    carried in stderr. *env* replaces the inherited environment when given.
    """
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=env,
        )
        return result.returncode, (result.stdout or ""), (result.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, "", str(exc)


# `gaia release check`/`publish` validate what will be PUBLISHED, which lives
# only in the source checkout: the pre-publish validator needs devDependencies
# (chalk), the plugin-dryrun/pack steps need build/gaia.manifest.json, and
# `npm test` needs tests/. The npm-packed install copy excludes all three, so
# these commands resolve the source tree whichever copy of `bin/gaia` the
# launcher invoked, and fail when it cannot be located.

def _git_toplevel(start: Path) -> Path | None:
    """Return the git worktree root containing *start*, or None."""
    rc, out, _ = _run(
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        cwd=start,
        timeout=10,
    )
    if rc == 0 and out.strip():
        return Path(out.strip()).resolve()
    return None


def resolve_source_root() -> tuple[Path | None, str | None]:
    """Resolve the canonical Gaia SOURCE checkout for release operations.

    Order (first hit wins):
      1. The executing copy itself, when it IS a source checkout -- this is the
         `python3 <checkout>/bin/gaia release check` path (the common developer
         invocation), where __file__ already lands inside the source tree.
      2. The git worktree root of the executing copy, when that root is a source
         checkout.

    Returns (root, None) on success, or (None, error) when no source checkout is
    reachable -- the caller surfaces the error and refuses to validate the slim
    installed copy.
    """
    if _is_source_checkout(_PACKAGE_ROOT):
        return _PACKAGE_ROOT, None

    top = _git_toplevel(_PACKAGE_ROOT)
    if top is not None and _is_source_checkout(top):
        return top, None

    return None, (
        "no Gaia source checkout found. `release check`/`publish` validate what "
        "will be PUBLISHED, which lives only in the source tree (the installed "
        "package is a slim copy without build/gaia.manifest.json or tests/). "
        "Run from the source checkout, e.g. "
        "`python3 <checkout>/bin/gaia release check`."
    )


def gate_pre_publish_validate(repo_root: Path, *, timeout: int = 180) -> dict[str, Any]:
    """Gate 1: `node bin/pre-publish-validate.js --validate-only`.

    The version-drift / manifest gate (`validate-manifests` in CI). Read-only
    -- `--validate-only` never bumps a version or touches node_modules.
    """
    t0 = _now_ms()
    name = "pre-publish:validate"
    script = repo_root / "bin" / "pre-publish-validate.js"
    if not script.is_file():
        return {"name": name, "status": "FAIL", "detail": f"script not found: {script}", "duration_ms": _now_ms() - t0}

    rc, out, err = _run(["node", str(script), "--validate-only"], cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    if rc is None:
        return {"name": name, "status": "FAIL", "detail": err, "duration_ms": duration}
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def gate_npm_sandbox(repo_root: Path, pack: dict[str, Any], *, timeout: int = 600) -> dict[str, Any]:
    """Gate 2: `bin/validate-sandbox.sh --tarball <tgz> --target sandbox` on the
    tarball `run_release_check` packed (`_pack_helpers.pack_tarball`).

    Proves the npm/pnpm surface of exactly what `npm publish` would ship,
    installed into a throwaway sandbox that the script removes on exit. The
    harness never sees the operator's GAIA_DB or GAIA_DATA_DIR: GAIA_DB
    outranks the data dir the harness exports, so an inherited one would
    receive the sandbox's seed and install writes.
    """
    t0 = _now_ms()
    name = "gaia:verify-install:local"
    if pack["action"] == "error":
        return {
            "name": name, "status": "FAIL",
            "detail": f"npm pack failed: {pack['details']}",
            "duration_ms": _now_ms() - t0,
        }

    script = repo_root / "bin" / "validate-sandbox.sh"
    sandbox_env = {k: v for k, v in os.environ.items() if k not in ("GAIA_DB", "GAIA_DATA_DIR")}
    rc, out, err = _run(
        ["bash", str(script), "--tarball", str(pack["tarball"]), "--target", "sandbox"],
        cwd=repo_root,
        timeout=timeout,
        env=sandbox_env,
    )

    duration = _now_ms() - t0
    if rc is None:
        return {"name": name, "status": "FAIL", "detail": err, "duration_ms": duration}
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def gate_plugin_dryrun(
    repo_root: Path,
    *,
    functional: bool = False,
    timeout: int = 600,
    claude_available: bool | None = None,
) -> dict[str, Any]:
    """Gate 3: `bin/plugin-dryrun.sh [--functional]`.

    Packs the tarball itself (its own internal `npm pack`, deliberately not
    routed through `_pack_helpers` -- see module docstring), extracts it, and
    mounts the extracted root in Claude Code via `claude plugin validate` /
    the opt-in `claude --plugin-dir` functional probe.

    SKIPs (does not FAIL) when `claude` is not on PATH: the gate exists
    specifically to exercise the plugin loader, and with no `claude` binary
    there is nothing meaningful left of that gate to run.
    """
    t0 = _now_ms()
    name = "gaia:plugin-dryrun"
    available = shutil.which("claude") is not None if claude_available is None else claude_available

    if not available:
        return {
            "name": name,
            "status": "SKIP",
            "detail": "claude CLI not on PATH -- skipping the plugin-loader dry-run (bin/plugin-dryrun.sh)",
            "duration_ms": _now_ms() - t0,
        }

    script = repo_root / "bin" / "plugin-dryrun.sh"
    cmd = ["bash", str(script)]
    if functional:
        cmd.append("--functional")

    rc, out, err = _run(cmd, cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    if rc is None:
        return {"name": name, "status": "FAIL", "detail": err, "duration_ms": duration}
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def _resolve_npm_test_timeout(explicit: int | None = None) -> int:
    """Resolve the npm-test gate timeout in seconds.

    Precedence: an explicit argument wins; else GAIA_RELEASE_NPM_TEST_TIMEOUT
    (a positive integer number of seconds); else _DEFAULT_NPM_TEST_TIMEOUT.
    A malformed or non-positive env value is ignored (falls through to the
    default) rather than raising.
    """
    if explicit is not None:
        return explicit
    raw = os.environ.get(_NPM_TEST_TIMEOUT_ENV)
    if raw:
        try:
            value = int(raw.strip())
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return _DEFAULT_NPM_TEST_TIMEOUT


def gate_npm_test(repo_root: Path, *, timeout: int | None = None) -> dict[str, Any]:
    """`npm test` -- the L1 pytest suite CI runs; `gate_tests`' local fallback.

    `npm test` runs the L1 suite under pytest-xdist (`-n auto`, wired into the
    `test`/`test:layer1` package.json scripts). The default timeout is
    _DEFAULT_NPM_TEST_TIMEOUT (1800s), overridable per run via the
    GAIA_RELEASE_NPM_TEST_TIMEOUT env var (see `_resolve_npm_test_timeout`).

    Unlike the other gates, this one calls `subprocess.run` directly rather than
    via `_run` so it can distinguish a TIMEOUT from any other invocation error:
    on expiry it returns an explicit "TIMEOUT after Ns" message that names the
    env-var lever and pytest-xdist, instead of the raw TimeoutExpired string
    (which reads like a test failure and hides the real, actionable cause).
    """
    t0 = _now_ms()
    name = "npm test"
    effective = _resolve_npm_test_timeout(timeout)
    try:
        result = subprocess.run(
            ["npm", "test"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
            timeout=effective,
        )
    except subprocess.TimeoutExpired:
        return {
            "name": name,
            "status": "FAIL",
            "detail": (
                f"TIMEOUT after {effective}s -- the L1 suite did not finish. This is a "
                f"TIMEOUT, not a test failure. Raise the cap via "
                f"{_NPM_TEST_TIMEOUT_ENV}=<seconds>, or check that pytest-xdist "
                f"(`-n auto`) is actually parallelizing the run."
            ),
            "duration_ms": _now_ms() - t0,
        }
    except OSError as exc:
        return {"name": name, "status": "FAIL", "detail": str(exc), "duration_ms": _now_ms() - t0}

    rc, out, err = result.returncode, (result.stdout or ""), (result.stderr or "")
    duration = _now_ms() - t0
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def _changed_paths(repo_root: Path) -> list[str] | None:
    """Paths whose working-tree state differs from HEAD, untracked included;
    None when git cannot tell."""
    rc, out, _ = _run(["git", "status", "--porcelain"], cwd=repo_root, timeout=30)
    if rc != 0:
        return None
    paths: list[str] = []
    for line in out.splitlines():
        paths.extend(line[3:].split(" -> "))
    return paths


def find_ci_verdict(
    repo_root: Path, *, allowed_changes: tuple[str, ...] = (), gh: str = _DEFAULT_GH
) -> tuple[bool, str]:
    """Ask `.github/scripts/ci_verdict.py` whether CI already passed HEAD's tree.

    Returns (True, citation of the CI run) when a green "CI verdict" covers
    what would be tested, or (False, why the local suite must run). The helper
    judges commits only, so a working-tree change outside *allowed_changes*
    rules reuse out before it is asked.
    """
    helper = repo_root / _CI_VERDICT_HELPER
    if not helper.is_file():
        return False, f"{_CI_VERDICT_HELPER} not found"

    changed = _changed_paths(repo_root)
    if changed is None:
        return False, "git status failed, so the tree cannot be matched to HEAD"
    local_only = [path for path in changed if path not in allowed_changes]
    if local_only:
        return False, "working tree differs from HEAD: " + ", ".join(local_only[:5])

    rc, head, err = _run(["git", "rev-parse", "HEAD"], cwd=repo_root, timeout=10)
    if rc != 0 or not head.strip():
        return False, f"git rev-parse HEAD failed: {err.strip()}"

    rc, out, err = _run(
        [sys.executable, str(helper), head.strip(), "--repo", _PUBLISH_REPO, "--gh", gh],
        cwd=repo_root,
        timeout=_CI_VERDICT_TIMEOUT,
    )
    lines = (out + err).strip().splitlines()
    if rc == 0:
        return True, lines[-1]
    return False, lines[-1] if lines else f"{_CI_VERDICT_HELPER} exited {rc}"


def gate_tests(
    repo_root: Path,
    *,
    local_suite: bool = False,
    allowed_changes: tuple[str, ...] = (),
    gh: str = _DEFAULT_GH,
) -> dict[str, Any]:
    """Check's gate 4 and publish's step 4: PASS on a green CI verdict for the
    tree about to ship, citing the run; otherwise, or with *local_suite*, the
    local `npm test`."""
    t0 = _now_ms()
    if local_suite:
        return gate_npm_test(repo_root)

    reused, message = find_ci_verdict(repo_root, allowed_changes=allowed_changes, gh=gh)
    if reused:
        return {
            "name": "CI verdict",
            "status": "PASS",
            "detail": f"{message} -- local suite not run",
            "duration_ms": _now_ms() - t0,
            "reused": True,
        }
    result = gate_npm_test(repo_root)
    return {**result, "detail": f"no reusable CI verdict ({message}); ran the local suite\n{result['detail']}"}


def gate_convergence(repo_root: Path, *, workspace: Path | None = None) -> dict[str, Any]:
    """Gate 5: report the five install surfaces `cli/_converge` inspects (PATH gaia,
    wired hooks, workspace node_modules, global npm, DB schema) against the
    version in this repo's `package.json`.

    FAILs only on reverse-direction schema drift (the live `~/.gaia/gaia.db`
    is newer than EXPECTED_SCHEMA_VERSION and its min_code_version does not
    admit this code), which bootstrap would refuse to install over. Stale or absent surfaces are reported without failing, and an
    inspection error is a SKIP. Read-only.
    """
    t0 = _now_ms()
    name = "convergence"
    ws = Path(workspace) if workspace is not None else repo_root

    try:
        origin_version = json.loads((repo_root / "package.json").read_text())["version"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        origin_version = None

    from cli.doctor import EXPECTED_SCHEMA_VERSION, _active_channels  # noqa: PLC0415

    report = _converge.run_convergence_report(
        ws,
        origin_version=origin_version,
        expected_version=EXPECTED_SCHEMA_VERSION,
        db_path=_converge.default_db_path(),
        plugin_channel=_active_channels(Path(ws))["plugin"],
        quiet=True,
    )
    duration = _now_ms() - t0

    if report.get("error"):
        return {
            "name": name,
            "status": "SKIP",
            "detail": f"convergence inspection unavailable: {report['error']}",
            "duration_ms": duration,
        }

    detail = "\n".join(_converge.format_convergence_report(report, origin_version)).strip()
    if report.get("reverse_direction"):
        return {"name": name, "status": "FAIL", "detail": detail, "duration_ms": duration}
    return {"name": name, "status": "PASS", "detail": detail or "ok", "duration_ms": duration}


# index.ts and the modules it imports reach the files beside them in two ways:
# `new URL(<ref>, import.meta.url)` for the files they spawn (./bridge.py), and
# `from <ref>` for the modules they import, which Bun resolves without an extension.
_TS_RELATIVE_REF = re.compile(
    r"""new\s+URL\(\s*["'](\.{1,2}/[^"']+)["']\s*,\s*import\.meta\.url"""
    r"""|from\s+["'](\.{1,2}/[^"']+)["']"""
)
_TS_IMPORT_SUFFIXES = ("", ".ts", ".js")


def gate_opencode_surface(pack: dict[str, Any]) -> dict[str, Any]:
    """Gate 6: the OpenCode surface of the tarball gate 2 installs, checked without starting OpenCode.

    FAILs naming each missing or broken piece; `_opencode_surface_problems` lists what is checked.
    """
    t0 = _now_ms()
    name = "opencode:surface"
    if pack["action"] == "error":
        return {
            "name": name, "status": "FAIL",
            "detail": f"npm pack failed: {pack['details']}",
            "duration_ms": _now_ms() - t0,
        }

    with tempfile.TemporaryDirectory(prefix="gaia-release-check-opencode-") as tmp:
        root = Path(tmp).resolve()
        try:
            with tarfile.open(pack["tarball"]) as archive:
                archive.extractall(root, filter="data")
        except (OSError, tarfile.TarError) as exc:
            problems = [f"cannot extract {pack['tarball']}: {exc}"]
        else:
            workspace = root / "workspace"
            workspace.mkdir()
            problems = _opencode_surface_problems(root / "package", workspace)

    detail = "\n".join(problems) or "index.ts, the files it resolves, agents and skills all present"
    return {"name": name, "status": "FAIL" if problems else "PASS", "detail": detail, "duration_ms": _now_ms() - t0}


def gate_opencode_load(pack: dict[str, Any]) -> dict[str, Any]:
    """Gate 8: gate 2's tarball laid out in a folder loads in a real OpenCode 2 started in an isolated home (`_opencode_load.check_package`).

    SKIPs only when no OpenCode 2 binary is found (``GAIA_OPENCODE2_BIN`` or ``opencode`` on PATH).
    """
    t0 = _now_ms()
    name = "opencode:load"
    if pack.get("action") == "error":
        return {"name": name, "status": "FAIL", "detail": f"npm pack failed: {pack.get('details')}", "duration_ms": _now_ms() - t0}
    binary = _opencode_load.find_binary()
    if binary is None:
        return {"name": name, "status": "SKIP", "duration_ms": _now_ms() - t0,
                "detail": "no OpenCode 2 binary (GAIA_OPENCODE2_BIN or opencode on PATH); the load is unchecked"}
    with tempfile.TemporaryDirectory(prefix="gaia-release-check-load-") as tmp:
        try:
            package = _opencode_load.lay_out(Path(pack["tarball"]), Path(tmp).resolve())
        except (OSError, tarfile.TarError) as exc:
            return {"name": name, "status": "FAIL", "detail": f"cannot extract {pack['tarball']}: {exc}",
                    "duration_ms": _now_ms() - t0}
        result = _opencode_load.check_package(package, binary=binary)
    loads = [e for e in result["events"] if e.kind == "loaded"]
    detail = ("\n".join(result["problems"]) if not result["loaded"]
              else f"OpenCode {loads[-1].host_version or '?'} logged: {loads[-1].text}")
    return {"name": name, "status": "PASS" if result["loaded"] else "FAIL", "detail": detail,
            "duration_ms": _now_ms() - t0}


def gate_codex_load(pack: dict[str, Any]) -> dict[str, Any]:
    """Gate 9: gate 2's tarball installed for Codex runs one turn whose session row names host codex and whose SessionStart left a hook trace line (`_codex_load.check_tarball`).

    SKIPs only when no Codex at the pinned minimum is found (``GAIA_CODEX_BIN`` or ``codex`` on PATH).
    """
    t0 = _now_ms()
    name = "codex:load"
    if pack.get("action") == "error":
        return {"name": name, "status": "FAIL", "detail": f"npm pack failed: {pack.get('details')}", "duration_ms": _now_ms() - t0}
    binary = _codex_load.find_binary()
    if binary is None:
        return {"name": name, "status": "SKIP", "duration_ms": _now_ms() - t0,
                "detail": "no Codex binary (GAIA_CODEX_BIN or codex on PATH); the load is unchecked"}
    try:
        result = _codex_load.check_tarball(Path(pack["tarball"]), binary=binary)
    except (OSError, tarfile.TarError) as exc:
        return {"name": name, "status": "FAIL", "detail": f"cannot install {pack['tarball']}: {exc}",
                "duration_ms": _now_ms() - t0}
    hooks = sorted({line.get("hook") for line in result.get("trace", []) if line.get("session") == result.get("thread")})
    detail = ("\n".join(result["problems"]) if not result["loaded"]
              else f"session {result['thread']} registered with host codex; traced hooks: {', '.join(hooks)}")
    return {"name": name, "status": "PASS" if result["loaded"] else "FAIL", "detail": detail,
            "duration_ms": _now_ms() - t0}


def gate_install_smoke(pack: dict[str, Any]) -> dict[str, Any]:
    """Gate 7: the tarball laid out as every install channel passes the session smoke set (`_install_smoke.smoke`)."""
    t0 = _now_ms()
    name = "install:smoke"
    if pack.get("action") == "error":
        return {"name": name, "status": "FAIL", "detail": f"npm pack failed: {pack.get('details')}", "duration_ms": _now_ms() - t0}
    problems, passed = _install_smoke.smoke(Path(pack["tarball"]), str(pack.get("version") or "0.0.0"))
    detail = "\n".join(problems) or f"{', '.join(passed)}: every session command runs free and works"
    return {"name": name, "status": "FAIL" if problems else "PASS", "detail": detail, "duration_ms": _now_ms() - t0}


def live_channels(version: str, workspace: Path | None) -> list[_install_smoke.Channel]:
    """The installs of *version* on this machine: the marketplace plugin cache, shared by every plugin folder, and the npm copy in *workspace*."""
    found = [("marketplace", _install_state.claude_plugins_dir() / "cache" / "gaia-marketplace" / "gaia" / version, None)]
    if workspace is not None:
        modules = workspace / "node_modules"
        found.append(("npm-local", modules / "@jaguilar87" / "gaia", modules / ".bin"))
    return [
        _install_smoke.installed_channel(name, root.resolve(), path_dir)
        for name, root, path_dir in found
        if _installed_version(root) == version
    ]


def _installed_version(root: Path) -> str | None:
    try:
        return json.loads((root / "package.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None


def live_smoke_record(version: str) -> Path:
    """Where a passed live smoke of *version* on this machine is recorded."""
    from gaia.paths import state_dir  # noqa: PLC0415

    return state_dir() / "release-smoke" / f"{version}.json"


def run_live_smoke(version: str, workspace: Path | None) -> dict[str, Any]:
    """Drive the installed copies of *version* through the smoke set and record a pass that covers marketplace and npm."""
    t0 = _now_ms()
    name = "install:smoke (live)"
    channels = live_channels(version, workspace)
    names = [channel.name for channel in channels]
    missing = [need for need in ("marketplace", "npm-local") if need not in names]
    if missing:
        detail = (
            f"{version} is not installed through {' and '.join(missing)} (found: {', '.join(names) or 'none'}). "
            "The plugin and npm refuse each other in one folder, so install it in two folders as users do, "
            f"with the steps `gaia doctor --target {version}` names in each, and re-run with "
            "--workspace <the folder that installed it with npm>."
        )
        return {"name": name, "status": "FAIL", "detail": detail, "duration_ms": _now_ms() - t0}
    problems, passed = _install_smoke.smoke_installed(channels, version)
    if problems:
        return {"name": name, "status": "FAIL", "detail": "\n".join(problems), "duration_ms": _now_ms() - t0}
    record = live_smoke_record(version)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({
        "version": version, "channels": {c.name: str(c.root) for c in channels},
        "passed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2) + "\n", encoding="utf-8")
    return {"name": name, "status": "PASS", "detail": f"{', '.join(passed)} passed; recorded {record}",
            "duration_ms": _now_ms() - t0}


def _opencode_surface_problems(package: Path, workspace: Path) -> list[str]:
    """Wire *package* into *workspace* as `gaia install --channel opencode` does and name what does not resolve.

    Checked: opencode/index.ts and every relative reference it (or a module it
    imports) resolves; every agent the inventory names, since the wiring skips a
    missing one silently; opencode.json's plugins[] directory entry and each
    `{file:...}` agent prompt; one .opencode/skills link per packaged skill.
    """
    plugin_dir = package / "opencode"
    entry = plugin_dir / "index.ts"
    if not entry.is_file():
        return ["opencode/index.ts is missing from the package"]

    problems = _missing_plugin_references(package, entry)
    problems += [
        f"{source.relative_to(package).as_posix()} (named by the OpenCode agent inventory) is missing from the package"
        for source in _install_helpers._opencode_agent_sources(package)
        if not source.is_file()
    ]

    wired = _install_helpers.configure_opencode_plugin(workspace, package)
    if wired["action"] == "error":
        return [*problems, f"OpenCode install wiring failed: {wired['details']}"]
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))

    if not any(Path(item).resolve() == plugin_dir.resolve() for item in config.get("plugins", [])):
        problems.append(f"opencode.json plugins[] does not point at the packaged opencode/ directory: {config.get('plugins')}")
    for agent, spec in config.get("agent", {}).items():
        prompt = spec.get("prompt", "")
        target = re.fullmatch(r"\{file:(.+)\}", prompt)
        if target is None or not Path(target.group(1)).is_file():
            problems.append(f"opencode.json agent {agent}: prompt {prompt!r} is not an existing file")

    skills = sorted(path.parent.name for path in (package / "skills").glob("*/SKILL.md"))
    if not skills:
        problems.append("the package ships no skills/*/SKILL.md")
    problems += [
        f".opencode/skills/{skill} does not resolve to the packaged skills/{skill}/SKILL.md"
        for skill in skills
        if not (workspace / ".opencode" / "skills" / skill / "SKILL.md").is_file()
    ]
    return problems


def _missing_plugin_references(package: Path, plugin: Path) -> list[str]:
    """Name each relative reference of *plugin*, or of a module it imports, that is not a file."""
    problems: list[str] = []
    pending, seen = [plugin], set()
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        for url_ref, import_ref in _TS_RELATIVE_REF.findall(module.read_text(encoding="utf-8")):
            ref = url_ref or import_ref
            suffixes = _TS_IMPORT_SUFFIXES if import_ref else ("",)
            target = next(
                (candidate for suffix in suffixes if (candidate := module.parent / f"{ref}{suffix}").is_file()),
                None,
            )
            if target is None:
                problems.append(f"{ref} (resolved by {module.relative_to(package).as_posix()}) is missing from the package")
            elif import_ref:
                pending.append(target.resolve())
    return problems


def resolve_publish_version(repo_root: Path, version_arg: str) -> tuple[str | None, str | None]:
    """Resolve *version_arg* to a bare semver.

    Accepts either an explicit semver (the pattern `scripts/release-prepare.mjs`
    checks) or one of the bump keywords "patch"/"minor"/"major", computed from
    the CURRENT `package.json` version.

    Returns (version, None) on success or (None, error_message) on failure.
    Never raises.
    """
    if _SEMVER_RE.match(version_arg):
        return version_arg, None

    if version_arg not in (*_BUMP_KEYWORDS, "rc"):
        return None, (
            f'"{version_arg}" is not a valid semver and not one of the bump '
            f"keywords {'/'.join(_BUMP_KEYWORDS)}/rc."
        )
    if version_arg == "rc":
        return _next_rc(repo_root)

    pkg = repo_root / "package.json"
    try:
        current = json.loads(pkg.read_text())["version"]
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        return None, f"could not read current version from {pkg}: {exc}"

    base = current.split("-")[0].split("+")[0]
    parts = base.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None, f"current version {current!r} in {pkg} is not a plain MAJOR.MINOR.PATCH"

    major, minor, patch = (int(p) for p in parts)
    if version_arg == "major":
        major, minor, patch = major + 1, 0, 0
    elif version_arg == "minor":
        minor, patch = minor + 1, 0
    else:
        patch += 1
    return f"{major}.{minor}.{patch}", None


def _next_rc(repo_root: Path) -> tuple[str | None, str | None]:
    try:
        current = json.loads((repo_root / "package.json").read_text())["version"]
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        return None, f"could not read current version from {repo_root / 'package.json'}: {exc}"
    candidate = re.fullmatch(r"(\d+\.\d+\.\d+)-rc\.(\d+)", current)
    if candidate:
        return f"{candidate.group(1)}-rc.{int(candidate.group(2)) + 1}", None
    if not re.fullmatch(r"\d+\.\d+\.\d+", current):
        return None, f"current version {current!r} is neither a stable nor an -rc.N candidate"
    rc, _, _ = _run(["git", "rev-parse", "-q", "--verify", f"refs/tags/v{current}"], cwd=repo_root, timeout=30)
    if rc != 0:
        return f"{current}-rc.1", None
    patch, _ = resolve_publish_version(repo_root, "patch")
    return f"{patch}-rc.1", None


def _rc_tags(repo_root: Path, version: str, *, timeout: int = 30) -> dict[str, str] | None:
    listing = _git_out(repo_root, ["ls-remote", "--tags", _PUSH_REMOTE, f"refs/tags/v{version}-rc.*"], timeout=timeout)
    if listing is None:
        return None
    tags: dict[str, str] = {}
    for sha, _, ref in (line.partition("\t") for line in listing.splitlines()):
        name = ref.removeprefix("refs/tags/v").removesuffix("^{}")
        if ref.endswith("^{}") or name not in tags:
            tags[name] = sha
    return dict(sorted(tags.items(), key=lambda item: int(item[0].rsplit(".", 1)[-1])))


def _check_promoted_from_rc(repo_root: Path, version: str, *, timeout: int = 30) -> str | None:
    """Why stable *version* cannot be promoted from a published, live-smoked RC whose tree HEAD keeps; None when it can."""
    if _is_prerelease(version):
        return None
    tags = _rc_tags(repo_root, version, timeout=timeout)
    if tags is None:
        return f"could not list the v{version}-rc.N tags on {_PUSH_REMOTE}, so no RC can be shown to precede {version}"
    if not tags:
        return (
            f"stable {version} is promoted only from a published RC, and {_PUSH_REMOTE} has no "
            f"v{version}-rc.N tag: publish one (`gaia release publish rc`), install it through the "
            f"marketplace and npm on this machine, pass `gaia release smoke --live --version "
            f"{version}-rc.N`, then promote."
        )
    candidate, commit = next(reversed(tags.items()))
    if not live_smoke_record(candidate).is_file():
        return (
            f"RC {candidate} has no passed live smoke on this machine: install it through the "
            f"marketplace in one folder and npm in another as users do, then run `gaia release smoke --live "
            f"--version {candidate} --workspace <the npm folder>`."
        )
    changed = _git_out(repo_root, ["diff", "--name-only", commit, "HEAD"], timeout=timeout)
    if changed is None:
        _git_out(repo_root, ["fetch", "--no-tags", _PUSH_REMOTE, f"refs/tags/v{candidate}"], timeout=timeout)
        changed = _git_out(repo_root, ["diff", "--name-only", commit, "HEAD"], timeout=timeout)
    if changed is None:
        return f"cannot compare HEAD with RC {candidate} ({commit[:12]}); fetch its tag and re-run"
    drift = [path for path in changed.splitlines() if path not in _VERSION_SOURCES]
    if drift:
        return (
            f"HEAD differs from RC {candidate} outside the version sources ({', '.join(drift[:5])}); "
            f"what was smoke-tested is not what would ship. Publish a new RC and test it live."
        )
    return None


def _git_commit_paths(repo_root: Path) -> list[str]:
    """Return the `_VERSION_SOURCES` that exist, so `git add` names exactly those
    paths and never sweeps an unrelated dirty file into the release commit."""
    return [p for p in _VERSION_SOURCES if (repo_root / p).is_file()]


def step_node_deps(repo_root: Path, *, timeout: int = 600) -> dict[str, Any]:
    """Step 1 of publish, and check's first step: install the locked Node
    dependencies unless every one declared in package.json is already in
    node_modules.

    `npm ci` installs exactly package-lock.json and refuses one out of sync
    with package.json. `--ignore-scripts` is safe because the root declares
    no install lifecycle script.
    """
    t0 = _now_ms()
    name = "node deps"
    install = " ".join(_NODE_DEPS_INSTALL)
    try:
        manifest = json.loads((repo_root / "package.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return {"name": name, "status": "FAIL", "detail": f"could not read package.json: {exc}", "duration_ms": _now_ms() - t0}

    declared = sorted({**manifest.get("dependencies", {}), **manifest.get("devDependencies", {})})
    missing = [dep for dep in declared if not (repo_root / "node_modules" / dep / "package.json").is_file()]
    if not missing:
        return {
            "name": name, "status": "PASS",
            "detail": f"all {len(declared)} declared dependencies already installed",
            "duration_ms": _now_ms() - t0,
        }
    if not (repo_root / "package-lock.json").is_file():
        return {
            "name": name, "status": "FAIL",
            "detail": (
                f"{', '.join(missing)} not installed and package-lock.json is missing from "
                f"{repo_root}, so `{install}` cannot install the locked versions. Restore "
                f"package-lock.json from git and re-run."
            ),
            "duration_ms": _now_ms() - t0,
        }

    rc, out, err = _run(_NODE_DEPS_INSTALL, cwd=repo_root, timeout=timeout)
    output = (out + err).strip()[-_DETAIL_TAIL:]
    if rc == 0:
        return {
            "name": name, "status": "PASS",
            "detail": f"`{install}` installed the locked dependencies ({', '.join(missing)} were missing)",
            "duration_ms": _now_ms() - t0,
        }
    return {
        "name": name, "status": "FAIL",
        "detail": (
            f"`{install}` failed in {repo_root}; fix what npm reports, run `{install}` "
            f"there until it passes, and re-run:\n{output}"
        ),
        "duration_ms": _now_ms() - t0,
    }


def step_sandbox_install(repo_root: Path, *, timeout: int = 600) -> dict[str, Any]:
    """Step 3: pack the bumped tree and install the tarball into a throwaway
    sandbox with `bin/validate-sandbox.sh`, the gate publish.yml runs only
    after the tag and the GitHub release exist (check's gate 2).

    The tag will hold HEAD plus the version sources, so a working tree that
    differs anywhere else would prove an artifact nobody publishes; it is
    refused instead.
    """
    t0 = _now_ms()
    name = "sandbox install"
    changed = _changed_paths(repo_root)
    if changed is None:
        return {
            "name": name, "status": "FAIL",
            "detail": "git status failed, so the packed tree cannot be matched to the tag",
            "duration_ms": _now_ms() - t0,
        }
    unreleased = [path for path in changed if path not in _VERSION_SOURCES]
    if unreleased:
        return {
            "name": name, "status": "FAIL",
            "detail": (
                f"working tree differs from HEAD outside the version sources: {', '.join(unreleased[:5])}. "
                f"The tag would not hold them, so the sandbox cannot prove what gets published. "
                f"Commit or remove them and re-run."
            ),
            "duration_ms": _now_ms() - t0,
        }

    with tempfile.TemporaryDirectory(prefix="gaia-release-publish-pack-") as tmp:
        pack = _pack_helpers.pack_tarball(repo_root, dest_dir=Path(tmp))
        result = gate_npm_sandbox(repo_root, pack, timeout=timeout)
        if result["status"] == "PASS":
            result = gate_install_smoke(pack)
    return {**result, "name": name, "duration_ms": _now_ms() - t0}


def step_release_prepare(repo_root: Path, version: str, *, timeout: int = 600) -> dict[str, Any]:
    """Step 2: `node scripts/release-prepare.mjs <version>`.

    The atomic bump: writes every hand-owned version source, regenerates the
    root plugin manifests, then runs `pre-publish:validate` internally --
    see `scripts/release-prepare.mjs`. This module wraps it via subprocess and
    never reimplements the bump logic.
    """
    t0 = _now_ms()
    name = "release:prepare"
    script = repo_root / "scripts" / "release-prepare.mjs"
    if not script.is_file():
        return {"name": name, "status": "FAIL", "detail": f"script not found: {script}", "duration_ms": _now_ms() - t0}

    rc, out, err = _run(["node", str(script), version], cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    if rc is None:
        return {"name": name, "status": "FAIL", "detail": err, "duration_ms": duration}
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def step_git_commit(repo_root: Path, version: str, *, timeout: int = 60) -> dict[str, Any]:
    """Step 5: `git add <version sources>` + `git commit`. LOCAL-SAFE, not
    Tier 3 (see `GIT_LOCAL_SAFE_SUBCOMMANDS` in `mutative_verbs.py` -- add
    and commit only touch the working tree and local refs).

    Idempotent: re-running `gaia release publish` against a tree already at
    the target version (nothing changed since a prior `release:prepare`)
    reports PASS with "nothing to commit", not a failure.
    """
    t0 = _now_ms()
    name = "git commit"
    paths = _git_commit_paths(repo_root)
    if not paths:
        return {"name": name, "status": "FAIL", "detail": "no version-source files found to commit", "duration_ms": _now_ms() - t0}

    rc, out, err = _run(["git", "add"] + paths, cwd=repo_root, timeout=timeout)
    if rc != 0:
        return {
            "name": name, "status": "FAIL",
            "detail": f"git add exited {rc}: {(out + err).strip()[-_DETAIL_TAIL:]}",
            "duration_ms": _now_ms() - t0,
        }

    message = f"chore(release): v{version}"
    rc, out, err = _run(["git", "commit", "-m", message], cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    combined = (out + err).strip()
    if rc == 0:
        return {"name": name, "status": "PASS", "detail": combined[-_DETAIL_TAIL:] or "ok", "duration_ms": duration}
    if "nothing to commit" in combined.lower():
        return {
            "name": name, "status": "PASS",
            "detail": "nothing to commit -- sources already at target version",
            "duration_ms": duration,
        }
    return {"name": name, "status": "FAIL", "detail": combined[-_DETAIL_TAIL:], "duration_ms": duration}


def step_git_tag(repo_root: Path, version: str, *, timeout: int = 30) -> dict[str, Any]:
    """Step 6: `git tag -a v<version>`. LOCAL-SAFE, force-free -- it passes no
    `-f`, so an existing tag is never moved.

    Idempotent: if the tag already exists AND points at the current HEAD
    (the release commit just made in step 5), this is treated as a PASS/skip,
    not a FAIL -- so a re-run after a LATE failure (git push or gh release
    create) advances through the tag to the gh-release step instead of dying on
    it. If the tag exists but points at a DIFFERENT commit, this is a clear FAIL
    -- the tag is never moved silently. `--force` is never used.
    """
    t0 = _now_ms()
    name = "git tag"
    tag = f"v{version}"
    rc, out, err = _run(["git", "tag", "-a", tag, "-m", f"Release {tag}"], cwd=repo_root, timeout=timeout)
    combined = (out + err).strip()
    if rc == 0:
        return {"name": name, "status": "PASS", "detail": combined[-_DETAIL_TAIL:] or f"created {tag}", "duration_ms": _now_ms() - t0}

    if "already exists" not in combined.lower():
        return {"name": name, "status": "FAIL", "detail": combined[-_DETAIL_TAIL:], "duration_ms": _now_ms() - t0}

    rc_tag, tag_sha, _ = _run(["git", "rev-list", "-n", "1", tag], cwd=repo_root, timeout=timeout)
    rc_head, head_sha, _ = _run(["git", "rev-parse", "HEAD"], cwd=repo_root, timeout=timeout)
    tag_sha, head_sha = tag_sha.strip(), head_sha.strip()
    if rc_tag == 0 and rc_head == 0 and tag_sha and tag_sha == head_sha:
        return {
            "name": name,
            "status": "PASS",
            "detail": f"{tag} already exists at the release commit ({head_sha[:12]}) -- idempotent skip",
            "duration_ms": _now_ms() - t0,
        }
    return {
        "name": name,
        "status": "FAIL",
        "detail": (
            f"tag {tag} already exists but points at a DIFFERENT commit "
            f"({tag_sha[:12] or 'unknown'}) than the current release HEAD "
            f"({head_sha[:12] or 'unknown'}); NOT moving it. Delete the tag "
            f"(`git tag -d {tag}`) and re-run to recreate it, or publish the "
            f"existing tag with `gh release create {tag}`."
        ),
        "duration_ms": _now_ms() - t0,
    }


def _push_command(version: str | None, branch: str | None) -> list[str]:
    if branch and version:
        return ["git", "push", "--atomic", _PUSH_REMOTE, f"HEAD:refs/heads/{branch}", f"refs/tags/v{version}"]
    if branch:
        return ["git", "push", _PUSH_REMOTE, f"HEAD:refs/heads/{branch}"]
    return ["git", "push", _PUSH_REMOTE, f"refs/tags/v{version}"]


def step_git_push(repo_root: Path, version: str | None, branch: str | None, *, timeout: int = 180) -> dict[str, Any]:
    """Push HEAD to origin's *branch*, tag ``v<version>``, or both atomically. TIER 3.

    An RC publish pushes both, a stable publish only its tag, `set-stable` only
    the branch. The refspec names the remote branch, so the local branch may be called
    anything (a Gaia worktree always sits on its own). It carries no `+` and no
    `--force`: git refuses a non-fast-forward.
    """
    t0 = _now_ms()
    name = "git push"
    rc, out, err = _run(_push_command(version, branch), cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


def step_gh_release_create(
    repo_root: Path, version: str, *, gh: str = _DEFAULT_GH, timeout: int = 180
) -> dict[str, Any]:
    """Step 8: `<gh> release create v<version>`. TIER 3 -- creates the GitHub
    Release that triggers `.github/workflows/publish.yml` in CI.

    This is the ONLY step that reaches the registry-publish pipeline --
    the workflow itself runs npm's own registry-publish command through
    npm trusted publishing (OIDC, no npm token); this module never constructs
    that invocation. RC/beta/alpha versions are marked `--prerelease`.
    """
    t0 = _now_ms()
    name = "gh release create"
    tag = f"v{version}"
    prerelease = _is_prerelease(version)
    cmd = [gh, "release", "create", tag, "--title", tag, "--generate-notes"]
    if prerelease:
        cmd.append("--prerelease")

    rc, out, err = _run(cmd, cwd=repo_root, timeout=timeout)
    duration = _now_ms() - t0
    detail = (out + err).strip()[-_DETAIL_TAIL:]
    return {"name": name, "status": "PASS" if rc == 0 else "FAIL", "detail": detail or "ok", "duration_ms": duration}


# Publish preconditions gate (T0, read-only). It runs before step 1 of
# run_release_publish so a missing permission or dependency fails before any
# step mutates. Nothing here writes a ref or anything remote.

def _check_gh_push_permission(
    repo_root: Path, *, gh: str = _DEFAULT_GH, repo: str = _PUBLISH_REPO, timeout: int = 30
) -> str | None:
    """Return an actionable error when the account *gh* runs as definitively
    lacks push/admin on *repo*, or cannot be resolved at all; None when push is
    confirmed or the check could not reach GitHub.

    The release must not abort on a transient network failure -- that would
    make the gate itself flaky -- but every other failure is one step 8
    (`<gh> release create`) would hit after the tag is pushed, so it blocks
    here: a missing program, an account the program cannot resolve or has no
    token for, an unauthenticated gh, and a confirmed `push:false`.
    """
    if shutil.which(gh) is None:
        return f"gh program {gh!r} was not found. {_GH_ACCOUNT_FIX}"
    rc, out, err = _run(
        [gh, "api", f"repos/{repo}", "-q", ".permissions.push"],
        cwd=repo_root,
        timeout=timeout,
    )
    if rc is None:
        return None
    if rc == 0:
        if out.strip().lower() == "false":
            return f"the account `{gh}` runs as does NOT have push access to {repo}. {_GH_ACCOUNT_FIX}"
        return None
    combined = (out + err).strip()
    if any(marker in combined.lower() for marker in _GH_TRANSPORT_MARKERS):
        return None
    reason = combined.splitlines()[-1] if combined else f"exit {rc}"
    return f"`{gh}` could not act on {repo} for this repository: {reason}. {_GH_ACCOUNT_FIX}"


def _gh_login(repo_root: Path, gh: str, *, timeout: int = 30) -> str:
    """Name the account *gh* runs as in *repo_root*, or why it cannot be named."""
    if shutil.which(gh) is None:
        return f"unresolved: gh program {gh!r} not found"
    rc, out, err = _run([gh, "api", "user", "-q", ".login"], cwd=repo_root, timeout=timeout)
    if rc == 0 and out.strip():
        login = out.strip()
        if gh == _DEFAULT_GH:
            return f"{login} (gh's active account, global state; pass --gh <wrapper> to choose it per process)"
        return f"{login} (resolved by {gh} for this repository)"
    combined = (out + err).strip()
    return f"unresolved: {combined.splitlines()[-1] if combined else f'{gh} exited {rc}'}"


def _git_out(repo_root: Path, args: list[str], *, timeout: int) -> str | None:
    rc, out, _ = _run(["git", *args], cwd=repo_root, timeout=timeout)
    return out.strip() if rc == 0 else None


def resolve_push_branch(
    repo_root: Path, explicit: str | None = None, *, timeout: int = 30
) -> tuple[str | None, str | None]:
    """Name the origin branch the release pushes to: *explicit*, else the
    current branch's origin upstream, else the single origin branch whose tip
    is HEAD (a Gaia worktree is cut there on a branch of its own). Returns
    (branch, None) or (None, why it cannot be named)."""
    if explicit:
        return explicit, None
    upstream = _git_out(
        repo_root, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], timeout=timeout
    )
    if upstream and upstream.startswith(f"{_PUSH_REMOTE}/"):
        return upstream[len(_PUSH_REMOTE) + 1:], None
    head = _git_out(repo_root, ["rev-parse", "HEAD"], timeout=timeout)
    heads = _git_out(repo_root, ["ls-remote", _PUSH_REMOTE, "refs/heads/*"], timeout=timeout)
    if head is None or heads is None:
        return None, f"could not read HEAD or the branches on {_PUSH_REMOTE}; pass --branch <name>"
    at_head = sorted(
        ref.removeprefix("refs/heads/")
        for sha, _, ref in (line.partition("\t") for line in heads.splitlines())
        if sha == head
    )
    if len(at_head) == 1:
        return at_head[0], None
    found = ", ".join(at_head) if at_head else "none"
    return None, (
        f"cannot tell which {_PUSH_REMOTE} branch this release pushes to: the current "
        f"branch has no {_PUSH_REMOTE} upstream and the {_PUSH_REMOTE} branches at HEAD "
        f"are {found}. Pass --branch <name>."
    )


def _check_push_fast_forward(repo_root: Path, branch: str, *, timeout: int = 30) -> str | None:
    """Return an actionable error unless origin's *branch* exists and HEAD
    descends from its tip, so the never-forced branch push is a fast-forward."""
    remote = _git_out(repo_root, ["ls-remote", _PUSH_REMOTE, f"refs/heads/{branch}"], timeout=timeout)
    if remote is None:
        return f"could not read {_PUSH_REMOTE}/{branch} (git ls-remote failed)"
    tip = remote.split("\t", 1)[0]
    if not tip:
        return f"branch {branch} does not exist on {_PUSH_REMOTE}; pass --branch <name> of an existing one"
    rc, _, _ = _run(["git", "merge-base", "--is-ancestor", tip, "HEAD"], cwd=repo_root, timeout=timeout)
    if rc == 0:
        return None
    return (
        f"pushing HEAD to {_PUSH_REMOTE}/{branch} is not a fast-forward: its tip "
        f"{tip[:12]} is not in HEAD's history. Fetch it and merge it into this "
        f"branch (merge, not rebase), then re-run."
    )


def _check_tag_absent(repo_root: Path, version: str, *, remote: str = "origin", timeout: int = 30) -> str | None:
    """Return an actionable error when tag ``v<version>`` already exists locally
    or on *remote*; return None when it is absent. The local check is
    authoritative and offline; a remote that cannot be reached simply does not
    add a remote-exists finding (never a false block)."""
    tag = f"v{version}"
    rc_local, _, _ = _run(
        ["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
        cwd=repo_root,
        timeout=timeout,
    )
    local_exists = rc_local == 0
    rc_remote, out_remote, _ = _run(
        ["git", "ls-remote", "--tags", remote, tag],
        cwd=repo_root,
        timeout=timeout,
    )
    remote_exists = rc_remote == 0 and bool((out_remote or "").strip())
    if not (local_exists or remote_exists):
        return None
    where = " and ".join(w for w, exists in (("local", local_exists), ("remote", remote_exists)) if exists)
    delete_hint = f"`git tag -d {tag}`" + (f" and `git push {remote} :refs/tags/{tag}`" if remote_exists else "")
    return (
        f"tag {tag} already exists ({where}); a previous release may have "
        f"half-completed. To COMPLETE it, run `gh release create {tag}`. To REDO "
        f"it, delete the tag first ({delete_hint}) and re-run."
    )


def _is_prerelease(version: str) -> bool:
    """Whether *version* is an rc/beta/alpha pre-release rather than a stable."""
    return any(marker in version for marker in ("-rc.", "-beta.", "-alpha."))


def _check_release_branch(version: str, push_branch: str | None) -> str | None:
    """Why *version* may not be pushed to *push_branch* -- a stable anywhere but
    ``main``, a pre-release to ``main`` -- or None.

    A stable reaches `latest` everywhere, so it ships only what main holds; the
    marketplace serves main (`source: "."`, no ref) to every plugin user, so an
    RC there reaches all of them. Reads the push target `resolve_push_branch` names.
    """
    if _is_prerelease(version):
        if push_branch != "main":
            return None
        return (
            f"pre-release {version} cannot be published to main: the marketplace serves "
            f"main to every plugin user, so the RC would reach all of them. Publish it "
            f"from a release branch (`--branch release/<x.y.z>`, pushed first); testers "
            f"install it from its tag."
        )
    if push_branch == "main":
        return None
    shown = push_branch or "an origin branch that could not be resolved"
    return (
        f"stable version {version} can only be published to main, but this "
        f"release would push to {shown}. Merge to main and publish from there, "
        f"or publish a pre-release instead (`gaia release publish {version}-rc.N`)."
    )


def _version_at_head(repo_root: Path, path: str, *, timeout: int = 30) -> tuple[str | None, str | None]:
    """The version *path* declares in HEAD's tree: (version, None), (None, why it is unreadable), or (None, None) when absent."""
    text = _git_out(repo_root, ["show", f"HEAD:{path}"], timeout=timeout)
    if text is None:
        return None, None
    try:
        data = tomllib.loads(text)["project"] if path.endswith(".toml") else json.loads(text)
        version = data["version"]
    except (ValueError, KeyError, TypeError) as exc:
        return None, f"{path} at HEAD declares no readable version ({type(exc).__name__}: {exc})"
    if not isinstance(version, str):
        return None, f"{path} at HEAD declares a version that is not a string: {version!r}"
    return version, None


def _check_stable_at_main_tip(repo_root: Path, version: str, *, timeout: int = 30) -> str | None:
    """Why stable *version* cannot be tagged on HEAD -- HEAD is not origin/main's tip, or does not declare it -- or None."""
    if _is_prerelease(version):
        return None
    problems = []
    for path in ("package.json", ".claude-plugin/plugin.json", "pyproject.toml"):
        declared, error = _version_at_head(repo_root, path, timeout=timeout)
        if error:
            problems.append(error)
        elif declared is None and path == "package.json":
            problems.append("package.json is missing from HEAD")
        elif declared is not None and declared != version:
            problems.append(f"{path} declares {declared}, not {version}")
    if problems:
        return (
            f"{'; '.join(problems)}: run `gaia release set-stable {version}` on release/{version}, "
            f"let its CI pass and merge its PR into main, then publish from main's tip."
        )
    head = _git_out(repo_root, ["rev-parse", "HEAD"], timeout=timeout)
    tip = (_git_out(repo_root, ["ls-remote", _PUSH_REMOTE, "refs/heads/main"], timeout=timeout) or "").split("\t", 1)[0]
    if not head or head != tip:
        return (
            f"HEAD {(head or 'unknown')[:12]} is not {_PUSH_REMOTE}/main's tip {tip[:12] or 'unknown'}: "
            f"a stable is tagged on what main holds and never pushes main. Check out {_PUSH_REMOTE}/main and re-run."
        )
    return None


def _xdist_available() -> bool:
    """Whether pytest-xdist is importable (the `xdist` module). pyproject.toml's
    pytest `addopts` carry `-n auto`, which cannot start without it."""
    return importlib.util.find_spec("xdist") is not None


def _check_xdist_importable() -> str | None:
    """Return an actionable error when pytest-xdist is not importable; None when
    it is. Catches the missing-dependency failure in ~1s here instead of after
    the full npm-test timeout, where it masquerades as a test failure."""
    if _xdist_available():
        return None
    return (
        "pytest-xdist is not importable, but `npm test` runs pytest with `-n auto` "
        "and cannot start without it. Install it (e.g. `pip install pytest-xdist`) "
        "so the suite fails in ~1s here, not after the full npm-test timeout."
    )


def preflight_publish(
    repo_root: Path,
    version: str,
    *,
    gh: str = _DEFAULT_GH,
    branch: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """T0 read-only preconditions gate, run BEFORE step 1 of the publish
    sequence. Aggregates every definite blocker into ONE actionable FAIL so a
    release stops early -- before any mutation -- rather than mid-sequence.
    It writes no ref and nothing remote; check 6 may fetch an RC's objects by
    its tag. The result carries ``push_branch``, the origin branch it resolved.

    Checks:
      1. the account *gh* runs as has push/admin on ``metraton/gaia``;
      2. tag ``v<version>`` does not already exist (local or remote);
      3. pytest-xdist is importable (`npm test` uses `-n auto`);
      4. the push target resolves and HEAD fast-forwards it;
      5. a stable version pushes to ``main``, a pre-release to any other branch;
      6. a stable version is promoted from a published, live-smoked RC;
      7. a stable version is what HEAD declares, and HEAD is origin/main's tip.
    """
    t0 = _now_ms()
    name = "preconditions"
    push_branch, branch_error = resolve_push_branch(repo_root, branch, timeout=timeout)
    problems = [
        p
        for p in (
            _check_gh_push_permission(repo_root, gh=gh, timeout=timeout),
            _check_tag_absent(repo_root, version, timeout=timeout),
            _check_xdist_importable(),
            branch_error or _check_push_fast_forward(repo_root, push_branch, timeout=timeout),
            _check_release_branch(version, push_branch),
            _check_promoted_from_rc(repo_root, version, timeout=timeout),
            _check_stable_at_main_tip(repo_root, version, timeout=timeout),
        )
        if p
    ]
    duration = _now_ms() - t0
    if problems:
        detail = "release preconditions not met -- fix and re-run:\n" + "\n".join(f"  - {p}" for p in problems)
        return {"name": name, "status": "FAIL", "detail": detail, "duration_ms": duration, "push_branch": push_branch}
    return {
        "name": name,
        "status": "PASS",
        "detail": (
            f"gh push access via {gh}, tag availability, pytest-xdist, and a "
            f"fast-forward push to {_PUSH_REMOTE}/{push_branch} all confirmed"
        ),
        "duration_ms": duration,
        "push_branch": push_branch,
    }


def run_release_publish(
    repo_root: Path,
    version: str,
    *,
    local_suite: bool = False,
    gh: str = _DEFAULT_GH,
    branch: str | None = None,
) -> list[dict[str, Any]]:
    """Run the Layer-3 publish trigger sequence in order, STOPPING at the
    first failure.

    A read-only preconditions gate (`preflight_publish`) runs BEFORE step 1: if
    it fails, this returns just that one FAIL result and NO step runs. On PASS
    the returned list holds only the eight steps.

    Unlike `run_release_check`'s always-run-all-gates design, these steps
    are causally dependent: tagging an untested tree, or pushing before the
    tag exists, is actively harmful, not just incomplete reporting. Nothing
    irreversible precedes the sandbox install of the bumped tree. Step 4 is
    check's `gate_tests`, with the bumped version sources allowed to differ
    from HEAD.
    """
    preflight = preflight_publish(repo_root, version, gh=gh, branch=branch)
    if preflight["status"] != "PASS":
        return [preflight]
    push_branch = preflight.get("push_branch")

    if _is_prerelease(version):
        steps = (
            lambda: step_node_deps(repo_root),
            lambda: step_release_prepare(repo_root, version),
            lambda: step_sandbox_install(repo_root),
            lambda: gate_tests(repo_root, local_suite=local_suite, allowed_changes=_VERSION_SOURCES, gh=gh),
            lambda: step_git_commit(repo_root, version),
            lambda: step_git_tag(repo_root, version),
            lambda: step_git_push(repo_root, version, push_branch),
            lambda: step_gh_release_create(repo_root, version, gh=gh),
        )
    else:
        steps = (
            lambda: step_node_deps(repo_root),
            lambda: step_sandbox_install(repo_root),
            lambda: gate_tests(repo_root, local_suite=local_suite, gh=gh),
            lambda: step_git_tag(repo_root, version),
            lambda: step_git_push(repo_root, version, None),
            lambda: step_gh_release_create(repo_root, version, gh=gh),
        )
    return _run_until_failure(steps)


def _run_until_failure(steps) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for step in steps:
        result = step()
        results.append(result)
        if result["status"] == "FAIL":
            break
    return results


def preflight_set_stable(
    repo_root: Path, version: str | None = None, *, branch: str | None = None, timeout: int = 30
) -> dict[str, Any]:
    """Read-only gate of `set-stable`: a clean tree whose HEAD declares an x.y.z-rc.N of *version*, pushed to release/x.y.z."""
    t0 = _now_ms()
    current, error = _version_at_head(repo_root, "package.json", timeout=timeout)
    candidate = re.fullmatch(r"(\d+\.\d+\.\d+)-rc\.\d+", current or "")
    stable = candidate.group(1) if candidate else None
    problems = []
    if error or current is None:
        problems.append(error or "package.json is missing from HEAD")
    elif not stable:
        problems.append(
            f"package.json declares {current}, not an x.y.z-rc.N candidate: set-stable moves a release "
            f"branch from its candidate to the stable it promotes"
        )
    elif version and version != stable:
        problems.append(f"the branch holds candidates of {stable}, not {version}; name {stable} or none")
    changed = _changed_paths(repo_root)
    if changed is None:
        problems.append("git status failed, so the tree cannot be shown to match HEAD")
    elif changed:
        problems.append(
            f"the working tree differs from HEAD ({', '.join(changed[:5])}); the stable commit would "
            f"carry it. Commit or remove it and re-run."
        )
    push_branch, branch_error = resolve_push_branch(repo_root, branch, timeout=timeout)
    expected = f"release/{stable or '<x.y.z>'}"
    if branch_error:
        problems.append(branch_error)
    elif push_branch != expected:
        problems.append(
            f"set-stable pushes only to {expected}, not {push_branch}: main receives the stable "
            f"through the release PR, never from this command"
        )
    elif stable:
        fast_forward_error = _check_push_fast_forward(repo_root, push_branch, timeout=timeout)
        if fast_forward_error:
            problems.append(fast_forward_error)
    status = "FAIL" if problems else "PASS"
    detail = "\n".join(f"  - {p}" for p in problems) or f"{current} on {_PUSH_REMOTE}/{push_branch} becomes {stable}"
    return {"name": "preconditions", "status": status, "detail": detail, "duration_ms": _now_ms() - t0,
            "stable": stable, "push_branch": push_branch}


def run_release_set_stable(
    repo_root: Path, version: str | None = None, *, branch: str | None = None
) -> list[dict[str, Any]]:
    """Move origin's release/x.y.z from x.y.z-rc.N to x.y.z -- bump, commit, push that branch only -- so its PR may reach main."""
    preflight = preflight_set_stable(repo_root, version, branch=branch)
    if preflight["status"] != "PASS":
        return [preflight]
    stable, push_branch = preflight["stable"], preflight["push_branch"]
    return [preflight] + _run_until_failure((
        lambda: step_node_deps(repo_root),
        lambda: step_release_prepare(repo_root, stable),
        lambda: step_git_commit(repo_root, stable),
        lambda: step_git_push(repo_root, None, push_branch),
    ))


def build_publish_plan(
    version: str,
    *,
    local_suite: bool = False,
    gh: str = _DEFAULT_GH,
    push_branch: str | None = None,
) -> list[dict[str, str]]:
    """Describe the Layer-3 trigger sequence WITHOUT executing anything --
    the `--dry-run` preview. Builds no subprocess, so nothing to approve; an
    unresolved *push_branch* shows as ``<branch>``.
    """
    tag = f"v{version}"
    if local_suite:
        tests = {"name": "npm test", "cmd": "npm test (--local-suite)", "tier": "local"}
    else:
        tests = {
            "name": "CI verdict or local suite",
            "cmd": f"green CI verdict for HEAD ({_CI_VERDICT_HELPER} --gh {gh}), else npm test",
            "tier": "read-only, else local",
        }
    prerelease = _is_prerelease(version)
    release_cmd = [gh, "release", "create", tag, "--title", tag, "--generate-notes"]
    if prerelease:
        release_cmd.append("--prerelease")
    plan = [
        {
            "name": "node deps",
            "cmd": f"{' '.join(_NODE_DEPS_INSTALL)}, unless node_modules holds every declared dependency",
            "tier": "local",
        },
        {
            "name": "release:prepare",
            "cmd": f"node scripts/release-prepare.mjs {version}",
            "tier": "local (bump + validate)",
        },
        {
            "name": "sandbox install",
            "cmd": "npm pack, then bash bin/validate-sandbox.sh --tarball <packed> --target sandbox",
            "tier": "local",
        },
        tests,
        {
            "name": "git commit",
            "cmd": f"git commit -m 'chore(release): {tag}', after git add of the version sources",
            "tier": "local-safe",
        },
        {"name": "git tag", "cmd": f"git tag -a {tag} -m 'Release {tag}'", "tier": "local-safe"},
        {
            "name": "git push",
            "cmd": " ".join(_push_command(version, (push_branch or "<branch>") if prerelease else None)),
            "tier": "T3",
        },
        {"name": "gh release create", "cmd": " ".join(release_cmd), "tier": "T3"},
    ]
    if prerelease:
        return plan
    return [step for step in plan if step["name"] not in ("release:prepare", "git commit")]


def run_release_check(
    repo_root: Path, *, functional: bool = False, local_suite: bool = False, gh: str = _DEFAULT_GH
) -> list[dict[str, Any]]:
    """Install the locked Node dependencies, then run the full Layer-2
    pre-release gate in order and return the install result plus all 6 gates.

    A failed install is returned alone: the pack and every gate need those
    dependencies, and six failures sharing one cause would bury it.

    Every gate runs regardless of earlier gate outcomes -- the summary must
    report a complete pass/fail/skip picture per gate, not stop at the first
    red light. The 5th gate (`gate_convergence`) runs the same
    drift-free convergence `gaia dev` runs, applying the schema-direction guard
    so a release is refused when the live DB is newer than the artifact.
    Gates 2 and 6 inspect ONE `npm pack` of the tree, packed after gate 1, so
    the npm and OpenCode surfaces are judged on the same artifact.
    """
    node_deps = step_node_deps(repo_root)
    if node_deps["status"] == "FAIL":
        return [node_deps]
    results = [node_deps, gate_pre_publish_validate(repo_root)]
    with tempfile.TemporaryDirectory(prefix="gaia-release-check-pack-") as tmp:
        pack = _pack_helpers.pack_tarball(repo_root, dest_dir=Path(tmp))
        results += [
            gate_npm_sandbox(repo_root, pack),
            gate_plugin_dryrun(repo_root, functional=functional),
            gate_tests(repo_root, local_suite=local_suite, gh=gh),
            gate_convergence(repo_root),
            gate_opencode_surface(pack),
            gate_install_smoke(pack),
            gate_opencode_load(pack),
            gate_codex_load(pack),
        ]
    return results


def _report(
    results: list[dict[str, Any]],
    *,
    quiet: bool = False,
    title: str = "gaia release check -- Layer 2 pre-release gate (local/offline)",
) -> None:
    if not quiet:
        print(f"\n  {title}\n")
        for r in results:
            print(f"  [{r['status']:<4}] {r['name']:<28} ({r['duration_ms']}ms)")
            if r["status"] != "PASS" or r.get("reused"):
                # The tail of the detail: a gate prints its verdict last.
                detail = r["detail"][-_REPORT_DETAIL_TAIL:]
                for line in detail.splitlines() or [detail]:
                    print(f"           {line}")

    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    skipped = sum(1 for r in results if r["status"] == "SKIP")

    print("\n  === Summary ===")
    print(f"  Passed:  {passed}")
    print(f"  Failed:  {failed}")
    print(f"  Skipped: {skipped}")
    print(f"\n  RESULT: {'FAIL' if failed else 'PASS'}\n")


def _report_publish_plan(
    version: str,
    plan: list[dict[str, str]],
    *,
    push_target: str,
    account: str,
    quiet: bool = False,
) -> None:
    """Print the `--dry-run` preview of the Layer-3 trigger sequence, headed
    by the origin branch step 7 pushes to and the account the gh calls run as."""
    if quiet:
        return
    print(f"\n  gaia release publish -- Layer 3 trigger sequence (DRY RUN, v{version})\n")
    print(f"  push target: {push_target}")
    print(f"  gh account:  {account}\n")
    for i, step in enumerate(plan, start=1):
        marker = " [T3 -- requires approval]" if step["tier"] == "T3" else ""
        print(f"  {i}. {step['name']:<26} {step['cmd']}{marker}")
    tier3 = [(i, step["name"]) for i, step in enumerate(plan, start=1) if step["tier"] == "T3"]
    numbers = "-".join(str(i) for i, _ in tier3)
    names = ", ".join(name for _, name in tier3)
    print(
        f"\n  DRY RUN -- nothing executed. Steps {numbers} ({names}) are\n"
        "  Tier-3 remote mutations and will require your approval when actually run.\n"
        "  This flow never runs npm's own registry-publish step directly -- that\n"
        "  happens in CI (.github/workflows/publish.yml), through npm trusted publishing (OIDC).\n"
    )


def register(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the 'release' subcommand group with the root parser."""
    p = subparsers.add_parser(
        "release",
        help="Local pre-release gates and the release-trigger sequence",
        description="Run the offline gaia-release Layer 2 gate, or trigger the Layer 3 publish sequence.",
    )
    sub = p.add_subparsers(dest="release_cmd", metavar="SUBCOMMAND")
    sub.required = True

    p_check = sub.add_parser(
        "check",
        help="Run the full local/offline pre-release gate (gaia-release Layer 2)",
        description=(
            "Runs, in order, as ONE local/offline command:\n"
            "  0. node deps                  -- npm ci --ignore-scripts from\n"
            "                                    package-lock.json when a declared\n"
            "                                    dependency is missing; a failure stops here\n"
            "  1. pre-publish:validate       -- drift/manifest gate\n"
            "                                    (bin/pre-publish-validate.js --validate-only)\n"
            "  2. gaia:verify-install:local  -- npm-surface sandbox install\n"
            "                                    (pack + bin/validate-sandbox.sh --target sandbox)\n"
            "  3. gaia:plugin-dryrun         -- plugin-surface dry-run via `claude plugin\n"
            "                                    validate` / `claude --plugin-dir`\n"
            "                                    (bin/plugin-dryrun.sh); SKIPs when the `claude`\n"
            "                                    binary is not on PATH\n"
            "  4. tests                      -- PASS citing the CI run when a green\n"
            "                                    \"CI verdict\" covers HEAD's tree\n"
            "                                    (.github/scripts/ci_verdict.py); else npm\n"
            "                                    test, the L1 pytest suite (tree not pushed\n"
            "                                    or changed locally, CI red or pending, no\n"
            "                                    network). --local-suite always runs npm test\n"
            "  5. convergence                -- the same drift-free convergence `gaia dev`\n"
            "                                    runs (shared cli/_converge), origin = the\n"
            "                                    release artifact; FAILs on reverse-direction\n"
            "                                    schema drift (live DB newer than the artifact)\n"
            "  6. opencode:surface           -- the OpenCode surface of gate 2's tarball,\n"
            "                                    without starting OpenCode: wires it into a\n"
            "                                    temp workspace as `gaia install --channel\n"
            "                                    opencode` does and FAILs naming what is\n"
            "                                    missing (opencode/index.ts, ./bridge.py,\n"
            "                                    an agent {file:...}, a skill link)\n"
            "  7. install:smoke               -- gate 2's tarball laid out as every install\n"
            "                                    channel (marketplace cache, npm in the folder\n"
            "                                    with its node_modules/.bin, dev-plugin); each\n"
            "                                    copy's own hooks must let the orchestrator and\n"
            "                                    a subagent run --version, now, doctor, memory\n"
            "                                    show, approvals question and contract finalize\n"
            "                                    from a workspace, and its prompt hook must name\n"
            "                                    the seeded conversation preference\n"
            "  8. opencode:load               -- gate 2's tarball laid out in a folder, served\n"
            "                                    by a real OpenCode 2 in an isolated home: PASS\n"
            "                                    on its log's 'loading plugin' line for\n"
            "                                    opencode/index.ts with no load failure; SKIPs\n"
            "                                    with no OpenCode 2 (GAIA_OPENCODE2_BIN or PATH)\n"
            "  9. codex:load                  -- gate 2's tarball installed with --channel codex\n"
            "                                    in an isolated home, one codex exec turn against\n"
            "                                    a loopback scripted model: PASS when its session\n"
            "                                    row names host codex and SessionStart left a\n"
            "                                    hook trace line; SKIPs with no Codex\n"
            "                                    (GAIA_CODEX_BIN or PATH)\n"
            "\n"
            "No npm publish and no external repo. Gate 4 reads the GitHub API; the\n"
            "other gates reach only what npm pack/install already reach for.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_check.add_argument(
        "--functional",
        action="store_true",
        default=False,
        help=(
            "Also run the opt-in live functional probe of the plugin "
            "in gate 3 (needs Claude auth/tokens; never implicit)"
        ),
    )
    p_check.add_argument(
        "--local-suite",
        dest="local_suite",
        action="store_true",
        default=False,
        help="Run npm test in gate 4 even when a green CI verdict covers HEAD",
    )
    p_check.add_argument("--gh", default=_DEFAULT_GH, metavar="PROGRAM", help=_GH_OPTION_HELP)
    p_check.add_argument(
        "--quiet",
        action="store_true",
        default=False,
        help="Suppress per-gate progress output; only print the final summary",
    )
    p_check.set_defaults(func=cmd_release_check)

    p_smoke = sub.add_parser(
        "smoke",
        help="Run the install smoke set on a packed tarball, or live on the installs of an RC",
        description=(
            "Without --live: lay a tarball (--tarball, else a fresh pack of this tree) out as\n"
            "every install channel in a throwaway home and run the smoke set, as release check\n"
            "gate 7 does.\n"
            "\n"
            "With --live --version <rc>: run the same set on the copies of <rc> installed on\n"
            "this machine: the marketplace plugin (installed in one folder) and npm in\n"
            "--workspace (a second folder: the two refuse each other in one), and record the pass. A stable is promoted only from an RC that\n"
            "was published to the rc channel, installed that way, and passed here.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_smoke.add_argument("--tarball", default=None, metavar="PATH", help="Packed tarball to lay out (default: pack this tree)")
    p_smoke.add_argument("--live", action="store_true", default=False, help="Drive the installed copies of --version")
    p_smoke.add_argument("--version", default=None, metavar="VERSION", help="With --live: the installed version to drive")
    p_smoke.add_argument("--workspace", default=None, metavar="PATH",
                         help="With --live: the folder whose node_modules holds the npm-local install")
    p_smoke.add_argument("--quiet", action="store_true", default=False, help="Only print the final summary")
    p_smoke.set_defaults(func=cmd_release_smoke)

    p_publish = sub.add_parser(
        "publish",
        help=(
            "Trigger the Layer-3 release pipeline "
            "(deps -> bump -> sandbox -> test -> commit -> tag -> push -> gh release create)"
        ),
        description=(
            "Runs, in order, the gaia-release Layer 3 trigger sequence -- STOPS at the\n"
            "first failure (unlike `check`'s always-run-all-gates design). A read-only\n"
            "preconditions gate runs first: push access for the --gh account, tag\n"
            "v<version> absent, pytest-xdist importable, and a fast-forward push to\n"
            "the origin branch (--branch) -- a stable version (no -rc/-beta/-alpha)\n"
            "publishes only to main, a pre-release only to another branch (a release\n"
            "branch: main is what every marketplace user receives):\n"
            "  1. node deps                  -- npm ci --ignore-scripts from\n"
            "                                    package-lock.json when a declared\n"
            "                                    dependency is missing (fresh worktree)\n"
            "  2. release:prepare <version>  -- atomic multi-source version bump +\n"
            "                                    manifest regen + validate\n"
            "                                    (scripts/release-prepare.mjs)\n"
            "  3. sandbox install            -- pack the bumped tree and install it with\n"
            "                                    bin/validate-sandbox.sh --target sandbox,\n"
            "                                    the gate publish.yml runs; refused when\n"
            "                                    the tree differs from HEAD outside the\n"
            "                                    version sources\n"
            "  4. CI verdict or local suite  -- PASS citing the CI run when a green\n"
            "                                    \"CI verdict\" covers HEAD, the parent of\n"
            "                                    the version-only bump commit; else npm\n"
            "                                    test (--local-suite forces it)\n"
            "  5. git commit                 -- local-safe; the bumped version sources\n"
            "  6. git tag                    -- a NEW, force-free v<version> tag\n"
            "  7. git push --atomic origin   -- Tier 3; HEAD to <branch> plus the tag,\n"
            "                                    never forced\n"
            "  8. <gh> release create        -- Tier 3, triggers\n"
            "                                    .github/workflows/publish.yml\n"
            "\n"
            "This command never runs npm's own registry-publish step directly -- that\n"
            "stays in CI, which publishes through npm trusted publishing (OIDC). Steps 7-8 are\n"
            "Tier-3 remote mutations; the hook layer will require your approval before\n"
            "they run -- that is expected, not a bug.\n"
            "\n"
            "<version> accepts a bare semver (e.g. 5.0.5, 5.1.0-rc.1) or one of the bump\n"
            "keywords patch/minor/major, computed from the current package.json version,\n"
            "or rc: the next -rc.N of the version being released. Defaults to patch.\n"
            "\n"
            "A stable is promoted only from an RC: origin must hold a v<version>-rc.N tag,\n"
            "that RC must have passed `gaia release smoke --live` on this machine after\n"
            "being installed through the marketplace plugin and npm, and HEAD must hold\n"
            "the RC's tree (version sources aside). The preconditions gate refuses otherwise.\n"
            "\n"
            "A stable publishes from main's tip, which must already declare <version>\n"
            "(`gaia release set-stable` on the release branch, CI green, PR merged): it\n"
            "skips steps 2 and 5, tags HEAD and pushes only the tag -- never main.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_publish.add_argument(
        "version",
        nargs="?",
        default="patch",
        help="Target version: a bare semver, or patch/minor/major/rc (default: patch)",
    )
    p_publish.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=False,
        help="Show the trigger sequence without executing anything (no mutation, nothing to approve)",
    )
    p_publish.add_argument(
        "--local-suite",
        dest="local_suite",
        action="store_true",
        default=False,
        help="Run npm test in step 4 even when a green CI verdict covers HEAD",
    )
    p_publish.add_argument("--gh", default=_DEFAULT_GH, metavar="PROGRAM", help=_GH_OPTION_HELP)
    p_publish.add_argument(
        "--branch",
        default=None,
        metavar="NAME",
        help=(
            "origin branch step 7 fast-forwards (default: the current branch's origin "
            "upstream, else the one origin branch whose tip is HEAD)"
        ),
    )
    p_publish.add_argument(
        "--quiet",
        action="store_true",
        default=False,
        help="Suppress step-by-step progress output; only print the final summary",
    )
    p_publish.set_defaults(func=cmd_release_publish)

    p_stable = sub.add_parser(
        "set-stable",
        help="Move a release branch from x.y.z-rc.N to the stable x.y.z before its PR merges into main",
        description=(
            "The step between the last RC and the stable publish. HEAD's package.json must\n"
            "declare x.y.z-rc.N and the push target must be origin's release/x.y.z (never\n"
            "main). Then: node deps, release:prepare x.y.z (bumps every version source and\n"
            "folds the CHANGELOG), git commit, and a fast-forward push of HEAD to\n"
            "release/x.y.z with no tag. Next: CI green, merge the PR into main, then\n"
            "`gaia release publish x.y.z` from main's tip.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_stable.add_argument(
        "version", nargs="?", default=None,
        help="The stable x.y.z; refused unless the branch holds candidates of it (default: read from package.json)",
    )
    p_stable.add_argument(
        "--branch", default=None, metavar="NAME",
        help="origin release branch to push (default: resolved as publish resolves it; must be release/x.y.z)",
    )
    p_stable.add_argument("--quiet", action="store_true", default=False, help="Only print the final summary")
    p_stable.set_defaults(func=cmd_release_set_stable)

    return p


def cmd_release_check(args: argparse.Namespace) -> int:
    """Execute `gaia release check`."""
    functional = bool(getattr(args, "functional", False))
    local_suite = bool(getattr(args, "local_suite", False))
    quiet = bool(getattr(args, "quiet", False))

    root, err = resolve_source_root()
    if err:
        print(f"gaia release check: {err}", file=sys.stderr)
        return 1

    gh = getattr(args, "gh", None) or _DEFAULT_GH
    results = run_release_check(root, functional=functional, local_suite=local_suite, gh=gh)
    _report(results, quiet=quiet)

    return 1 if any(r["status"] == "FAIL" for r in results) else 0


def cmd_release_smoke(args: argparse.Namespace) -> int:
    """Execute `gaia release smoke`: the install smoke on a tarball, or `--live` on this machine's installs."""
    quiet = bool(getattr(args, "quiet", False))
    if getattr(args, "live", False):
        version = getattr(args, "version", None)
        if not version:
            print("gaia release smoke: --live needs --version <the installed rc>", file=sys.stderr)
            return 1
        workspace = getattr(args, "workspace", None)
        result = run_live_smoke(version, Path(workspace).expanduser().resolve() if workspace else None)
    else:
        tarball = getattr(args, "tarball", None)
        with tempfile.TemporaryDirectory(prefix="gaia-release-smoke-pack-") as tmp:
            if tarball:
                pack = {"action": "created", "tarball": Path(tarball).resolve(), "version": _tarball_version(Path(tarball))}
            else:
                root, err = resolve_source_root()
                if err:
                    print(f"gaia release smoke: {err}", file=sys.stderr)
                    return 1
                pack = _pack_helpers.pack_tarball(root, dest_dir=Path(tmp))
            result = gate_install_smoke(pack)
    _report([result], quiet=quiet, title="gaia release smoke -- the install smoke set")
    return 1 if result["status"] == "FAIL" else 0


def _tarball_version(tarball: Path) -> str:
    try:
        with tarfile.open(tarball) as archive:
            member = archive.extractfile("package/package.json")
            if member is None:
                return "0.0.0"
            return json.loads(member.read()).get("version") or "0.0.0"
    except (OSError, tarfile.TarError, KeyError, ValueError):
        return "0.0.0"


def cmd_release_publish(args: argparse.Namespace) -> int:
    """Execute `gaia release publish [version]`.

    Resolves the version, then either prints the dry-run plan (no
    subprocess spawned) or runs the eight-step trigger sequence for real via
    `run_release_publish`, stopping at the first failure. This function
    itself never invokes npm's own registry-publish command -- see the
    module docstring and `tests/cli/test_release.py`.
    """
    version_arg = getattr(args, "version", None) or "patch"
    dry_run = bool(getattr(args, "dry_run", False))
    local_suite = bool(getattr(args, "local_suite", False))
    quiet = bool(getattr(args, "quiet", False))
    gh = getattr(args, "gh", None) or _DEFAULT_GH
    branch = getattr(args, "branch", None)

    root, src_err = resolve_source_root()
    if src_err:
        print(f"gaia release publish: {src_err}", file=sys.stderr)
        return 1

    version, err = resolve_publish_version(root, version_arg)
    if err:
        print(f"gaia release publish: {err}", file=sys.stderr)
        return 1

    if dry_run:
        push_branch, branch_error = resolve_push_branch(root, branch)
        push_target = f"{_PUSH_REMOTE}/{push_branch}" if push_branch else f"unresolved: {branch_error}"
        refusal = push_branch and _check_release_branch(version, push_branch)
        if refusal:
            push_target += f" -- REFUSED: {refusal}"
        plan = build_publish_plan(version, local_suite=local_suite, gh=gh, push_branch=push_branch)
        _report_publish_plan(version, plan, push_target=push_target, account=_gh_login(root, gh), quiet=quiet)
        return 0

    results = run_release_publish(root, version, local_suite=local_suite, gh=gh, branch=branch)
    _report(results, quiet=quiet, title=f"gaia release publish -- Layer 3 trigger sequence (v{version})")

    return 1 if any(r["status"] == "FAIL" for r in results) else 0


def cmd_release_set_stable(args: argparse.Namespace) -> int:
    """Execute `gaia release set-stable [version]`."""
    root, src_err = resolve_source_root()
    if src_err:
        print(f"gaia release set-stable: {src_err}", file=sys.stderr)
        return 1
    results = run_release_set_stable(root, getattr(args, "version", None), branch=getattr(args, "branch", None))
    _report(results, quiet=bool(getattr(args, "quiet", False)), title="gaia release set-stable -- the release branch's stable")
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


def cmd_release(args: argparse.Namespace) -> int:
    """Top-level dispatcher for 'gaia release'.

    Called by bin/gaia which invokes cmd_{subcommand}(args). For grouped
    subcommands like release, this delegates to the specific handler set
    via set_defaults(func=...) in register() -- mirrors bin/cli/approvals.py.
    """
    func = getattr(args, "func", None)
    if func is not None:
        return func(args)
    return _release_default(args)


def _release_default(args: argparse.Namespace) -> int:
    """Default handler when no sub-subcommand is given."""
    print("Usage: gaia release SUBCOMMAND [options]")
    print("")
    print("  check [--functional] [--local-suite] [--gh PROGRAM]  -- run the full pre-release gate")
    print("  smoke [--tarball PATH] | --live --version RC [--workspace PATH]")
    print("                                                       -- the install smoke set; --live records an RC's pass")
    print("  publish [version] [--dry-run] [--local-suite] [--gh PROGRAM] [--branch NAME]")
    print("                                                       -- trigger the Layer 3 release pipeline")
    print("  set-stable [version] [--branch NAME]                 -- move release/x.y.z from its RC to the stable")
    print("")
    print("Run 'gaia release --help' for more information.")
    return 0
