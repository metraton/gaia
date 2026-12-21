"""Collection for the host contract suite: one test per (scenario, host, leg) cell the matrix runs, the pinned binary
and the packed tarball each host installs from, and the results file verdict.py judges.

    uv run pytest tests/host_contract -n auto --host claude_code --host opencode --host codex \
        --hc-results out/results.json

A host whose pinned binary is missing fails its cells (it is never skipped): run by name, the suite is asked to
prove something, and a skip would read as a proof.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import tests.host_contract.scenarios  # noqa: F401  (registers the scenarios)
from tests.host_contract import matrix, pins
from tests.host_contract.contract import SCENARIOS, Expectation
from tests.host_contract.hosts import DRIVERS
from tests.host_contract.hosts.base import LEGS, REPO

# Resolved before any test-scoped fixture repoints GAIA_DATA_DIR, so the cache is the caller's Gaia data dir.
_CACHE = pins.default_cache()


def pytest_addoption(parser):
    group = parser.getgroup("host_contract")
    group.addoption("--host", action="append", choices=sorted(DRIVERS), default=None,
                    help="host to drive (repeatable; default every host)")
    group.addoption("--leg", action="append", choices=LEGS, default=None,
                    help="leg to run (repeatable; default installed, absent and mute)")
    group.addoption("--tier", type=int, default=2, help="run scenarios up to this tier (1 = blocking subset)")
    group.addoption("--hc-results", default=os.environ.get("GAIA_HOST_CONTRACT_RESULTS"),
                    help="write every cell's outcome to this JSON file for verdict.py")


def _selected(config):
    hosts = config.getoption("--host") or sorted(DRIVERS)
    legs = config.getoption("--leg") or list(LEGS)
    return hosts, legs, config.getoption("--tier")


def pytest_report_header(config):
    """The version each selected host's binary prints, which the acceptance run's output must show."""
    hosts, _, _ = _selected(config)
    lines = []
    for host in hosts:
        found, why = resolved(host)
        lines.append(f"host_contract {host}: {pins.printed_version(found)} ({found})" if found
                     else f"host_contract {host}: MISSING -- {why}")
    return lines


_BINARIES: dict = {}


def resolved(host: str) -> tuple:
    """(binary, why) for *host*, resolved once per process against the invoker's cache."""
    if host not in _BINARIES:
        _BINARIES[host] = pins.resolve(host, {**os.environ, "GAIA_HOST_BINARIES": str(_CACHE)})
    return _BINARIES[host]


def pytest_generate_tests(metafunc):
    if "cell" not in metafunc.fixturenames:
        return
    hosts, legs, tier = _selected(metafunc.config)
    params, ids = [], []
    for scenario in SCENARIOS.values():
        if scenario.tier > tier:
            continue
        for host in hosts:
            cell = matrix.cell(scenario.id, host)
            if cell.kind not in ("run", "pending"):
                continue
            for leg in legs:
                if leg != "installed" and (not scenario.controls or cell.kind == "pending"
                                           or leg not in cell.controls):
                    continue
                marks = [pytest.mark.host_contract]
                if cell.kind == "pending":
                    marks.append(pytest.mark.xfail(strict=True, raises=Expectation,
                                                   reason=f"pending {cell.owner}: {cell.reason}"))
                params.append(pytest.param((scenario, host, leg), marks=marks))
                ids.append(f"{scenario.label}[{host}-{leg}]")
    metafunc.parametrize("cell", params, ids=ids)


@pytest.fixture(scope="session")
def tarball(tmp_path_factory) -> Path:
    """GAIA_HOST_CONTRACT_TARBALL when CI hands its packed artifact, else this tree packed without lifecycle scripts."""
    given = os.environ.get("GAIA_HOST_CONTRACT_TARBALL")
    if given:
        return Path(given)
    out = tmp_path_factory.mktemp("pack")
    packed = subprocess.run(["npm", "pack", "--ignore-scripts", "--silent", "--pack-destination", str(out), str(REPO)],
                            capture_output=True, text=True, timeout=300, check=False, shell=sys.platform == "win32")
    assert packed.returncode == 0, packed.stderr
    return next(out.glob("*.tgz"))


def binary_for(host: str) -> str:
    found, why = resolved(host)
    if found is None:
        pytest.fail(why)
    return found


@pytest.fixture
def driven(cell, tarball, tmp_path):
    scenario, host_name, leg = cell
    host = DRIVERS[host_name](binary_for(host_name), tarball, tmp_path / "hc", leg)
    try:
        host.install()
        yield scenario, host
    finally:
        host.close()
        dump = os.environ.get("GAIA_HOST_CONTRACT_DUMP")
        if dump:
            target = Path(dump) / f"{scenario.id}-{host_name}-{leg}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({**host.evidence(), "trace": host.trace(),
                                          "requests": [{"n": r.n, "path": r.path, "actor": r.actor, "turn": r.turn,
                                                        "side": r.side, "emitted": r.emitted, "text": r.text,
                                                        "tools": r.tool_names(), "body": r.body}
                                                       for r in host.script.requests],
                                          "stdout": [t.stdout for t in host.turns],
                                          "registry": host.registry(),
                                          "harness_events": host.query("SELECT * FROM harness_events ORDER BY id"),
                                          "contracts": host.query("SELECT * FROM agent_contract_handoffs"),
                                          "data_files": sorted(str(p.relative_to(host.data))
                                                               for p in host.data.rglob("*") if p.is_file())},
                                         indent=1, default=str),
                              encoding="utf-8")


_RESULTS: dict = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    cell = getattr(item, "callspec", None) and item.callspec.params.get("cell")
    if not cell:
        return
    scenario, host, leg = cell
    key = f"{scenario.id}|{host}|{leg}"
    entry = _RESULTS.setdefault(key, {"scenario": scenario.id, "host": host, "leg": leg,
                                      "kind": matrix.cell(scenario.id, host).kind, "outcome": "not-run"})
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        entry["outcome"] = "xfailed" if hasattr(report, "wasxfail") and report.skipped else report.outcome
        if report.outcome == "failed":
            entry["error"] = str(report.longrepr)[-1500:]


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--hc-results")
    if not path or not _RESULTS:
        return
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    target = Path(path)
    if worker:
        target = target.with_name(f"{target.stem}.{worker}{target.suffix}")
    hosts, legs, tier = _selected(session.config)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"hosts": hosts, "legs": legs, "tier": tier, "cells": _RESULTS}, indent=1),
                      encoding="utf-8")
