"""Provenance of the OpenCode control-plane claim: issuance, the delegation ceiling and resolution against host state.

The negatives are synthetic on purpose -- an arbitrary writer on the bridge's
stdin really can emit them, and that is exactly what must be refused.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_HOOKS_DIR = _REPO / "hooks"
if str(_HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(_HOOKS_DIR))

from adapters.opencode import OpenCodeAdapter
from modules.orchestrator.delegate_mode import SessionRole, classify_session_role
from modules.security.host_attestation import (
    ATTESTATION_SCHEME,
    MAX_DELEGATION_DEPTH,
    AttestationDenied,
    host_run_id,
    issue,
    ledger_path,
    resolve,
)

_BRIDGE = _REPO / "tests" / "opencode" / "isolated_bridge.py"
_ISSUER = "opencode-runtime"


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    """Point issuance and resolution at a ledger this test owns."""
    from gaia.paths import data_dir, db_path

    assert data_dir().resolve().is_relative_to(tmp_path.resolve())
    assert db_path().resolve() == (data_dir() / "gaia.db").resolve()
    monkeypatch.setenv("GAIA_OPENCODE_ATTESTATION_DIR", str(tmp_path / "ledger"))
    from tests.conftest import IsolatedRuntimeEnv
    env = IsolatedRuntimeEnv(tmp_path)
    env.prepare_hook_workspace()
    monkeypatch.setenv("WORKSPACE", str(tmp_path))
    return tmp_path


def bare_gaia_on_path(tmp_path, monkeypatch):
    """Put this checkout's CLI on PATH as bare ``gaia``, the spelling the classifier reads as Gaia's own.

    A checkout's ``bin/gaia`` named by path is judged as a script and signs, so
    a verdict on that spelling cannot show the control-plane lane letting a read through.
    """
    bindir = tmp_path / "gaia-bin"
    bindir.mkdir()
    (bindir / "gaia").symlink_to(_REPO / "bin" / "gaia")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")


def _policy_payload(emitted):
    adapter = OpenCodeAdapter()
    return adapter.build_policy_payload(adapter.parse_event(json.dumps(emitted)))


def test_an_attested_parent_cannot_mint_an_attested_control_plane_child():
    """The laundering route: presence-only retention let a name be re-let."""
    root = issue(
        host_run="run-chain",
        session_id="ses-root",
        role="gaia-orchestrator",
        issuer=_ISSUER,
    )

    with pytest.raises(AttestationDenied, match="control-plane child"):
        issue(
            host_run="run-chain",
            session_id="ses-child",
            role="gaia-orchestrator",
            issuer=_ISSUER,
            parent_attestation=root.token,
        )


def test_concurrent_issuance_keeps_every_claim(ledger):
    """The host fires tool calls in parallel and each bridge call is its own process; no mint may be lost or fail."""
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from modules.security.host_attestation import issue;"
        "print(issue(host_run='run-parallel', session_id=sys.argv[2], role='developer', issuer='opencode-runtime').token)"
    )
    runs = [
        subprocess.Popen([sys.executable, "-c", script, str(_HOOKS_DIR), f"ses-{index}"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dict(os.environ))
        for index in range(8)
    ]
    tokens = {}
    for index, run in enumerate(runs):
        out, err = run.communicate(timeout=60)
        assert run.returncode == 0, err
        tokens[f"ses-{index}"] = out.strip()

    for session_id, token in tokens.items():
        assert resolve(host_run="run-parallel", token=token, session_id=session_id,
                       role="developer", issuer=_ISSUER) is not None, session_id


def test_the_ledger_attests_each_parentless_control_plane_session_once():
    """A serve hosts every root the user opens; each gets its own depth-0 claim, once."""
    first = issue(
        host_run="run-many-roots",
        session_id="ses-root",
        role="gaia-orchestrator",
        issuer=_ISSUER,
    )
    second = issue(
        host_run="run-many-roots",
        session_id="ses-other",
        role="gaia-orchestrator",
        issuer=_ISSUER,
    )

    assert first.token != second.token
    assert (second.depth, second.granted_by) == (0, None)
    assert resolve(
        host_run="run-many-roots", token=second.token, session_id="ses-other",
        role="gaia-orchestrator", issuer=_ISSUER,
    ) == second
    assert issue(
        host_run="run-many-roots", session_id="ses-root", role="gaia-orchestrator", issuer=_ISSUER,
    ) == first
    with pytest.raises(AttestationDenied, match="already attested"):
        issue(host_run="run-many-roots", session_id="ses-root", role="developer", issuer=_ISSUER)


def test_a_delegation_chain_stops_at_the_declared_ceiling():
    parent = issue(
        host_run="run-depth", session_id="ses-0", role="gaia-orchestrator", issuer=_ISSUER
    )
    for depth in range(1, MAX_DELEGATION_DEPTH + 1):
        parent = issue(
            host_run="run-depth",
            session_id=f"ses-{depth}",
            role="developer",
            issuer=_ISSUER,
            parent_attestation=parent.token,
        )
        assert parent.depth == depth
        assert parent.granted_by == f"ses-{depth - 1}"

    with pytest.raises(AttestationDenied, match="exceeds the ceiling"):
        issue(
            host_run="run-depth",
            session_id="ses-over",
            role="developer",
            issuer=_ISSUER,
            parent_attestation=parent.token,
        )


def test_a_grant_from_an_unresolvable_parent_is_refused():
    with pytest.raises(AttestationDenied, match="does not resolve against host state"):
        issue(
            host_run="run-orphan",
            session_id="ses-child",
            role="developer",
            issuer=_ISSUER,
            parent_attestation=ATTESTATION_SCHEME + "f" * 32,
        )


def test_resolution_rejects_a_record_beyond_the_ceiling(monkeypatch):
    """The ceiling is enforced again at the boundary, not only at issuance."""
    issued = issue(
        host_run="run-lowered", session_id="ses-0", role="developer", issuer=_ISSUER
    )
    parent = issue(
        host_run="run-lowered",
        session_id="ses-1",
        role="developer",
        issuer=_ISSUER,
        parent_attestation=issued.token,
    )
    monkeypatch.setattr(
        "modules.security.host_attestation.MAX_DELEGATION_DEPTH", parent.depth - 1
    )

    assert (
        resolve(
            host_run="run-lowered",
            token=parent.token,
            session_id="ses-1",
            role="developer",
            issuer=_ISSUER,
        )
        is None
    )


def test_the_bridge_mints_in_the_namespace_of_the_process_that_started_it(ledger):
    """The issuing namespace traces to host state, not to the request.

    The bridge is spawned here, so the process that started it is this test
    process and the namespace it must derive is this process's own identity.
    The request nominates a different one, and that name must reach nothing.
    """
    request = {
        "event": "identity.attest",
        "hostRun": "run-planted",
        "sessionID": "ses-root",
        "role": "gaia-orchestrator",
        "issuer": _ISSUER,
    }
    from tests.conftest import bridge_runtime_env
    result = subprocess.run(
        [sys.executable, str(_BRIDGE)],
        input=json.dumps(request),
        text=True,
        capture_output=True,
        env=bridge_runtime_env(),
        cwd=os.environ["WORKSPACE"],
    )
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["action"] == "allow", response

    stems = sorted(path.stem for path in (ledger / "ledger").glob("*.json"))

    assert len(stems) == 1, stems
    assert stems[0].startswith(f"host-{os.getpid()}-")
    assert "run-planted" not in stems
    recorded = json.loads(ledger_path(stems[0]).read_text())["records"]
    assert recorded[response["attestation"]]["session_id"] == "ses-root"


def test_a_claim_minted_in_another_host_run_does_not_resolve_in_this_one():
    """A genuine claim from another run is still refused this run's lane.

    The payload nominates exactly the namespace the token is bound in, which is
    what the shipped resolution read: verifying a token against a ledger the
    claimant names establishes that the pair agrees with itself, never where the
    token came from. Resolution answers from this process's own host run, so the
    nomination reaches nothing.
    """
    issued = issue(
        host_run="run-elsewhere",
        session_id="ses-root",
        role="gaia-orchestrator",
        issuer=_ISSUER,
    )
    presented = {
        "event": "tool.execute.before",
        "hostRun": "run-elsewhere",
        "sessionID": "ses-root",
        "callID": "call-1",
        "tool": "bash",
        "args": {"command": "gaia plan show brief"},
        "agent": "gaia-orchestrator",
        "roleContext": {
            "role": "gaia-orchestrator",
            "capabilities": [],
            "issuer": _ISSUER,
            "attestation": issued.token,
            "verified": True,
        },
    }
    claimed = dict(
        token=issued.token,
        session_id="ses-root",
        role="gaia-orchestrator",
        issuer=_ISSUER,
    )

    assert resolve(host_run="run-elsewhere", **claimed) is not None
    assert resolve(host_run=host_run_id(), **claimed) is None

    response = OpenCodeAdapter().adapt_pre_tool_use(
        OpenCodeAdapter().parse_event(json.dumps(presented))
    )

    assert response.output["action"] == "deny"
    assert classify_session_role(_policy_payload(presented)) is not SessionRole.ORCHESTRATOR
