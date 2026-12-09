"""
Capture-before-recycle for agentic worktrees (AC-9).

Brief: lo-que-gaia-crea-gaia-lo-limpia-evidencia-copiada-scratch-ensenado-
retencion-por-estado.

The property under test, stated once: a worktree carrying uncommitted
changes or commits no remote holds is NEVER recycled before its full diff
is durably deposited through the evidence producer lane opened in task 3 --
and, per the corrected design (see gaia/retention/worktree_reclaim.py's
module docstring), such a worktree is never auto-force-removed at all,
because no unforgeable, content-bound exemption for that currently exists.
Only an ALREADY-CLEAN worktree gets removed, through the existing,
unconditionally safe task-11 exemption. The adversarial half is what turns
"we tried to be careful" into a guarantee: if the deposit fails for any
reason, the worktree must come out of the attempt byte-for-byte as it went
in.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True,
    ).stdout


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def _seed_brief(workspace: str = "me", name: str = "wt-reclaim-test") -> int:
    from gaia.briefs.store import upsert_brief

    return upsert_brief(workspace, name, {
        "title": "seed", "objective": "seed",
        "acceptance_criteria": [{"ac_id": "AC-9", "description": "the work is captured"}],
    })["brief_id"]


def _dirty_agentic_worktree(repo_path: Path, branch: str) -> Path:
    """A locked agentic worktree (mirrors real creation, task 12) made dirty
    with one tracked-file edit and one untracked file."""
    from gaia.worktree import create_agentic_worktree

    worktree = create_agentic_worktree(
        repo_path, f"a{branch}deadbeefdeadbeef.cafef00d", f"a{branch}deadbeefdeadbeef",
        branch=branch,
    )
    (worktree / "README.md").write_text("hello\nedited by the agent\n", encoding="utf-8")
    (worktree / "scratch-note.txt").write_text("untracked note content\n", encoding="utf-8")
    return worktree


def _snapshot(worktree: Path) -> dict:
    return {
        str(p.relative_to(worktree)): p.read_bytes()
        for p in worktree.rglob("*")
        if p.is_file()
    }


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "gaia.worktree.workspace_worktrees_root", lambda _repo: tmp_path / ".project-worktrees"
    )
    return _init_repo(tmp_path)


# ---------------------------------------------------------------------------
# (a)+(b): capture happens and lands under the canonical root. (c), the
# corrected reading: a dirty worktree is captured and then deliberately
# left in place rather than force-removed -- see the module docstring for
# why an automatic force-remove is not offered.
# ---------------------------------------------------------------------------

def test_dirty_worktree_is_captured_and_left_in_place(repo):
    import gaia.retention.worktree_reclaim as wr
    from gaia.evidence.store import get_evidence
    from gaia.paths import evidence_dir

    _seed_brief()
    worktree = _dirty_agentic_worktree(repo, "wt1")

    result = wr.reclaim_worktree(
        repo, worktree,
        workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
        created_by_agent="gaia-system",
    )

    assert result["status"] == "captured_pending_removal"
    assert result["recycled"] is False
    assert result["captured"] is True
    assert result["reason"]

    # (a): a new evidence row exists whose blob carries the full diff.
    row = get_evidence(result["evidence_id"])
    assert row is not None
    artifact_path = Path(row["artifact_path"])
    assert artifact_path.exists()
    diff_text = artifact_path.read_text(encoding="utf-8")
    assert "edited by the agent" in diff_text, "tracked-file edit missing from the diff"
    assert "untracked note content" in diff_text, "untracked file content missing from the diff"

    # (b): the blob lives under the canonical evidence root.
    root = evidence_dir().resolve()
    resolved = artifact_path.resolve()
    assert resolved == root or root in resolved.parents

    # The corrected (c): captured work is left in place, not force-removed.
    assert worktree.exists()
    assert (worktree / "README.md").read_text(encoding="utf-8") == "hello\nedited by the agent\n"
    assert (worktree / "scratch-note.txt").exists()


def test_committed_but_unpushed_work_is_captured_and_left_in_place(repo):
    """Uncommitted changes are only half of AC-9 -- a commit no remote holds
    is exactly as much at risk, and must be captured (then left in place)
    the same way."""
    from gaia.worktree import create_agentic_worktree
    import gaia.retention.worktree_reclaim as wr
    from gaia.evidence.store import get_evidence

    _seed_brief()
    worktree = create_agentic_worktree(
        repo, "aunpushedbeefdeadbeefdead.f00dcafe", "aunpushedbeefdeadbeefdead",
        branch="wt-unpushed",
    )
    (worktree / "new_file.txt").write_text("brand new committed content\n", encoding="utf-8")
    _git(worktree, "add", "new_file.txt")
    _git(worktree, "commit", "-q", "-m", "unpushed work")

    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result["status"] == "captured_pending_removal"
    assert result["captured"] is True
    row = get_evidence(result["evidence_id"])
    diff_text = Path(row["artifact_path"]).read_text(encoding="utf-8")
    assert "brand new committed content" in diff_text
    assert worktree.exists()


def test_clean_worktree_recycles_without_capturing_anything(repo):
    """The negative case: a worktree with nothing to capture uses the
    existing, unconditionally safe exemption and is actually removed."""
    from gaia.worktree import create_agentic_worktree
    import gaia.retention.worktree_reclaim as wr

    _seed_brief()
    worktree = create_agentic_worktree(
        repo, "aclean0011223344deadbeef.abc123", "aclean0011223344deadbeef",
        branch="wt-clean",
    )

    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result == {
        "status": "recycled",
        "recycled": True, "captured": False, "evidence_id": None, "reason": None,
    }
    assert not worktree.exists()


def test_worktree_needs_capture_reflects_dirtiness(repo):
    from gaia.worktree import create_agentic_worktree
    import gaia.retention.worktree_reclaim as wr

    worktree = create_agentic_worktree(
        repo, "acheck0011223344deadbeef.aa11bb", "acheck0011223344deadbeef",
        branch="wt-check",
    )
    assert wr.worktree_needs_capture(worktree) is False

    (worktree / "README.md").write_text("hello\nchanged\n", encoding="utf-8")
    assert wr.worktree_needs_capture(worktree) is True


# ---------------------------------------------------------------------------
# (d) ADVERSARIAL: a failed capture must leave the worktree untouched.
# ---------------------------------------------------------------------------

def test_evidence_insert_failure_leaves_worktree_untouched(repo, monkeypatch):
    """The deposit's row-insert half fails -- the worktree must not move."""
    import gaia.retention.worktree_reclaim as wr
    from gaia.paths import evidence_dir
    from gaia.store.writer import _connect

    _seed_brief()
    worktree = _dirty_agentic_worktree(repo, "wt2")
    before = _snapshot(worktree)

    def failing_insert(*args, **kwargs):
        raise RuntimeError("simulated evidence-store outage")

    # The lazy `from gaia.evidence.store import insert_evidence` inside
    # _deposit_diff_evidence resolves the name at call time, so patching the
    # attribute on gaia.evidence.store (not a name already bound in
    # worktree_reclaim's own namespace) is what that import actually sees.
    monkeypatch.setattr("gaia.evidence.store.insert_evidence", failing_insert)

    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result["status"] == "deposit_failed"
    assert result["recycled"] is False
    assert result["captured"] is False
    assert result["evidence_id"] is None
    assert "evidence deposit failed" in result["reason"]

    # The hard property: directory and contents are exactly as found.
    assert worktree.exists()
    assert _snapshot(worktree) == before

    # No orphan blob -- the write-then-insert-then-cleanup-on-reject
    # guarantee from the producer lane (task 3) must hold here too.
    assert list(evidence_dir().rglob("*.diff")) == []

    con = _connect()
    try:
        count = con.execute("select count(*) from evidence").fetchone()[0]
    finally:
        con.close()
    assert count == 0


def test_blob_write_failure_leaves_worktree_untouched(repo, monkeypatch):
    """The deposit's blob-write half fails instead -- same guarantee."""
    import gaia.retention.worktree_reclaim as wr

    _seed_brief()
    worktree = _dirty_agentic_worktree(repo, "wt3")
    before = _snapshot(worktree)

    def failing_write_blob(*args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr("gaia.evidence.fs.write_blob", failing_write_blob)

    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result["status"] == "deposit_failed"
    assert result["captured"] is False
    assert result["evidence_id"] is None
    assert "evidence deposit failed" in result["reason"]
    assert worktree.exists()
    assert _snapshot(worktree) == before


def test_diff_capture_failure_leaves_worktree_untouched(repo, monkeypatch):
    """The capture step itself fails (before any evidence-store call at
    all) -- the worktree must still be completely untouched."""
    import gaia.retention.worktree_reclaim as wr

    _seed_brief()
    worktree = _dirty_agentic_worktree(repo, "wt4")
    before = _snapshot(worktree)

    def failing_capture(_worktree_path):
        raise subprocess.CalledProcessError(1, ["git", "diff"])

    monkeypatch.setattr(wr, "capture_worktree_diff", failing_capture)

    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result["status"] == "capture_failed"
    assert result["captured"] is False
    assert result["evidence_id"] is None
    assert "diff capture failed" in result["reason"]
    assert worktree.exists()
    assert _snapshot(worktree) == before


def test_reclaiming_captured_worktree_is_idempotent(repo):
    """A repeated cleanup reuses the original evidence row and blob."""
    import gaia.retention.worktree_reclaim as wr
    from gaia.evidence.store import list_evidence_for_ac
    from gaia.paths import evidence_dir

    brief_id = _seed_brief()
    worktree = _dirty_agentic_worktree(repo, "wt-idempotent")

    first = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9"
    )
    rows_after_first = list_evidence_for_ac(brief_id, "AC-9")
    artifact_path = Path(rows_after_first[0]["artifact_path"])
    original_bytes = artifact_path.read_bytes()

    second = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9"
    )

    assert first["status"] == second["status"] == "captured_pending_removal"
    assert first["evidence_id"] == second["evidence_id"]
    assert list_evidence_for_ac(brief_id, "AC-9") == rows_after_first
    assert list(evidence_dir().rglob("*.diff")) == [artifact_path]
    assert artifact_path.read_bytes() == original_bytes
    assert worktree.exists()


# ---------------------------------------------------------------------------
# Metadata-sidecar exemption: a worktree is not dirty merely for existing.
# ---------------------------------------------------------------------------

def test_untouched_canonical_worktree_releases_clean_with_no_brief_or_ac(repo):
    """An unused canonical worktree is clean and recycles with no brief or AC."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr

    metadata = create_canonical_worktree(repo, "gaia", "cX.untouched", "aXuntouched", base="HEAD", branch="wt-untouched")
    worktree = Path(metadata.path)

    assert wr.worktree_needs_capture(worktree) is False

    result = wr.reclaim_worktree(repo, worktree)

    assert result == {
        "status": "recycled",
        "recycled": True, "captured": False, "evidence_id": None, "reason": None,
    }
    assert not worktree.exists()


def test_forged_metadata_file_counts_as_dirty_and_is_not_ignored(repo):
    """A `.gaia-worktree.json` whose content is NOT valid metadata for this
    worktree is ordinary untracked work -- the exemption is bound to content,
    never to the filename, or an agent could hide work behind it."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr

    metadata = create_canonical_worktree(repo, "gaia", "cX.forged", "aXforged", base="HEAD", branch="wt-forged")
    worktree = Path(metadata.path)
    (worktree / ".gaia-worktree.json").write_text('{"not": "valid metadata"}\n', encoding="utf-8")

    assert wr.worktree_needs_capture(worktree) is True

    _seed_brief()
    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )
    assert result["status"] == "captured_pending_removal"
    assert result["captured"] is True
    assert worktree.exists()


def test_real_work_alongside_valid_metadata_is_captured_and_metadata_excluded(repo):
    """A canonical worktree that carries real work still deposits its full
    diff before anything is touched; the exemption only removes Gaia's own
    accounting file from the capture, never real content."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr
    from gaia.evidence.store import get_evidence

    metadata = create_canonical_worktree(repo, "gaia", "cX.realwork", "aXrealwork", base="HEAD", branch="wt-realwork")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nreal agent work\n", encoding="utf-8")

    _seed_brief()
    result = wr.reclaim_worktree(
        repo, worktree, workspace="me", brief_slug="wt-reclaim-test", ac_id="AC-9",
    )

    assert result["status"] == "captured_pending_removal"
    row = get_evidence(result["evidence_id"])
    diff_text = Path(row["artifact_path"]).read_text(encoding="utf-8")
    assert "real agent work" in diff_text
    assert ".gaia-worktree.json" not in diff_text
    assert worktree.exists()


def test_dirty_worktree_missing_capture_args_leaves_worktree_untouched(repo):
    """The CLI-level property: a dirty worktree released with no
    workspace/brief/ac fails loudly and touches nothing -- it does not fall
    back to a partial or silent capture."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr

    metadata = create_canonical_worktree(repo, "gaia", "cX.missingargs", "aXmissingargs", base="HEAD", branch="wt-missingargs")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nedited\n", encoding="utf-8")
    before = _snapshot(worktree)

    result = wr.reclaim_worktree(repo, worktree)

    assert result["status"] == "capture_args_missing"
    assert result["recycled"] is False
    assert result["captured"] is False
    assert worktree.exists()
    assert _snapshot(worktree) == before


# ---------------------------------------------------------------------------
# contract_id fallback: a dirty worktree from a turn with no brief -- the
# fix under test. Every turn is born with an agent_contract_handoffs row
# (insert_dispatched_handoff mirrors that birth); the brief triple is never
# supplied here on purpose.
# ---------------------------------------------------------------------------

def _seed_dispatched_contract(contract_id: str, agent_id: str) -> None:
    from gaia.store.writer import insert_dispatched_handoff

    insert_dispatched_handoff(contract_id, agent_id, "me")


def test_dirty_worktree_with_no_brief_captures_onto_contract_row_and_is_recoverable(repo):
    """AC-scoped: an ad-hoc turn's worktree (no brief/AC) still deposits its
    diff -- onto its own contract row -- and that diff is readable back
    afterwards, not merely "deposited"."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr
    from gaia.evidence.fs import read_blob
    from gaia.store.writer import get_contract_worktree_capture

    contract_id = "cXnobrief.deadbeef"
    _seed_dispatched_contract(contract_id, "aXnobriefdeadbeefdead")

    metadata = create_canonical_worktree(repo, "gaia", contract_id, "aXnobriefdeadbeefdead", base="HEAD", branch="wt-nobrief")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nad-hoc turn's real work\n", encoding="utf-8")

    result = wr.reclaim_worktree(repo, worktree, contract_id=contract_id)

    assert result["status"] == "captured_pending_removal"
    assert result["captured"] is True
    assert result["evidence_id"] is None, "no brief -> no evidence-table row"
    assert result["contract_capture_path"]
    assert worktree.exists(), "dirty worktree is left in place, same as the brief path"

    # Recoverable through the DEDICATED read API, independent of this call's
    # own return value -- the property the task demands is "deposited AND
    # recoverable later", not merely "the call said it worked".
    capture = get_contract_worktree_capture(contract_id)
    assert capture is not None
    assert capture["artifact_path"] == result["contract_capture_path"]
    assert capture["size_bytes"] > 0

    diff_bytes = read_blob(capture["artifact_path"])
    assert diff_bytes is not None
    diff_text = diff_bytes.decode("utf-8")
    assert "ad-hoc turn's real work" in diff_text


def test_contract_capture_is_idempotent(repo):
    """A second release of the still-dirty worktree reuses the same blob,
    exactly like the brief-based path already does."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr
    from gaia.paths import evidence_dir

    contract_id = "cXidempotent.deadbeef"
    _seed_dispatched_contract(contract_id, "aXidempotentdeadbeefde")

    metadata = create_canonical_worktree(repo, "gaia", contract_id, "aXidempotentdeadbeefde", base="HEAD", branch="wt-nobrief-idem")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nidempotent capture\n", encoding="utf-8")

    first = wr.reclaim_worktree(repo, worktree, contract_id=contract_id)
    second = wr.reclaim_worktree(repo, worktree, contract_id=contract_id)

    assert first["status"] == second["status"] == "captured_pending_removal"
    assert first["contract_capture_path"] == second["contract_capture_path"]
    contract_blobs = list((evidence_dir() / "_contracts" / contract_id).glob("*.diff"))
    assert len(contract_blobs) == 1
    assert worktree.exists()


def test_contract_capture_deposit_failure_leaves_worktree_untouched(repo, monkeypatch):
    """Forcing the blob write to fail: the hard property holds on the
    contract_id path exactly like it does on the brief path -- nothing moves
    until deposit succeeds."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr

    contract_id = "cXfails.deadbeef"
    _seed_dispatched_contract(contract_id, "aXfailsdeadbeefdeadbee")

    metadata = create_canonical_worktree(repo, "gaia", contract_id, "aXfailsdeadbeefdeadbee", base="HEAD", branch="wt-nobrief-fail")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nshould never be lost\n", encoding="utf-8")
    before = _snapshot(worktree)

    def failing_write_contract_blob(*args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr("gaia.evidence.fs.write_contract_blob", failing_write_contract_blob)

    result = wr.reclaim_worktree(repo, worktree, contract_id=contract_id)

    assert result["status"] == "deposit_failed"
    assert result["recycled"] is False
    assert result["captured"] is False
    assert result["evidence_id"] is None
    assert "contract capture deposit failed" in result["reason"]

    # The hard property: directory and contents are exactly as found.
    assert worktree.exists()
    assert _snapshot(worktree) == before

    from gaia.store.writer import get_contract_worktree_capture
    assert get_contract_worktree_capture(contract_id) is None


def test_contract_capture_attach_failure_leaves_worktree_and_blob_untouched(repo, monkeypatch):
    """The row-attach half fails instead of the blob-write half -- the
    orphan-blob cleanup guarantee must hold here too."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr
    from gaia.paths import evidence_dir

    contract_id = "cXattachfails.deadbeef"
    _seed_dispatched_contract(contract_id, "aXattachfailsdeadbeefd")

    metadata = create_canonical_worktree(repo, "gaia", contract_id, "aXattachfailsdeadbeefd", base="HEAD", branch="wt-nobrief-attachfail")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nattach should fail cleanly\n", encoding="utf-8")
    before = _snapshot(worktree)

    def failing_attach(*args, **kwargs):
        raise RuntimeError("simulated handoff-write outage")

    monkeypatch.setattr("gaia.store.writer.attach_worktree_capture_to_contract", failing_attach)

    result = wr.reclaim_worktree(repo, worktree, contract_id=contract_id)

    assert result["status"] == "deposit_failed"
    assert worktree.exists()
    assert _snapshot(worktree) == before
    assert list((evidence_dir() / "_contracts" / contract_id).glob("*.diff")) == []


def test_no_attribution_at_all_is_still_capture_args_missing(repo):
    """Neither the brief triple nor contract_id: unchanged behavior."""
    from gaia.worktree import create_canonical_worktree
    import gaia.retention.worktree_reclaim as wr

    metadata = create_canonical_worktree(repo, "gaia", "cX.neither", "aXneither", base="HEAD", branch="wt-neither")
    worktree = Path(metadata.path)
    (worktree / "README.md").write_text("hello\nedited\n", encoding="utf-8")
    before = _snapshot(worktree)

    result = wr.reclaim_worktree(repo, worktree, contract_id=None)

    assert result["status"] == "capture_args_missing"
    assert worktree.exists()
    assert _snapshot(worktree) == before


def test_reclaiming_absent_worktree_is_idempotent(repo, tmp_path):
    """An already-removed worktree has converged on the recycled state."""
    import gaia.retention.worktree_reclaim as wr

    result = wr.reclaim_worktree(
        repo,
        tmp_path / "already-absent",
        workspace="me",
        brief_slug="wt-reclaim-test",
        ac_id="AC-9",
    )

    assert result == {
        "status": "recycled",
        "recycled": True,
        "captured": False,
        "evidence_id": None,
        "reason": "worktree is already absent",
    }


def _release_args(path: str, repo: Path) -> "object":
    import argparse

    return argparse.Namespace(
        path=path, repo=str(repo), json=True, created_by=None, contract_id=None,
        workspace=None, brief=None, ac=None, task_id=None, keep_branch=[],
    )


def test_release_by_bare_id_releases_the_live_worktree(repo, tmp_path, monkeypatch, capsys):
    import json

    sys.path.insert(0, str(_REPO_ROOT / "bin"))
    from cli import worktree as worktree_cli
    from gaia.worktree import create_canonical_worktree

    metadata = create_canonical_worktree(repo, "gaia", "cB.bare", "aBbare", base="HEAD", branch="wt-bare")
    worktree = Path(metadata.path)
    monkeypatch.chdir(tmp_path)

    assert worktree_cli._cmd_release(_release_args(worktree.name, repo)) == 0

    assert json.loads(capsys.readouterr().out)["reason"] is None
    assert not worktree.exists()


def test_release_by_unknown_bare_id_refuses_instead_of_reporting_absent(repo, tmp_path, monkeypatch, capsys):
    import json

    sys.path.insert(0, str(_REPO_ROOT / "bin"))
    from cli import worktree as worktree_cli

    monkeypatch.chdir(tmp_path)

    assert worktree_cli._cmd_release(_release_args("0123456789abcdef", repo)) == 1
    assert "no worktree of" in json.loads(capsys.readouterr().out)["error"]
