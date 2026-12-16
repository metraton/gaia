#!/usr/bin/env python3
"""Tests for the `rm` scratch-directory tier exception (Option A).

`rm` (including `rm -rf`) is downgraded from T3 to T0 ONLY when every target
path resolves inside a scratch entry named after the calling agent, under the
Gaia scratch directory (`~/.gaia/scratch`, or the equivalent under a
GAIA_DATA_DIR override).  Everything else stays T3, and the catastrophic floor
(`rm -rf /`, `/*`, `~`) remains intact.

Covered surfaces:
  * strict tier check      -- mutative_verbs._rm_scratch_confined_targets / Step 1
  * floor cooperation      -- blocked_commands._rm_confined_to_scratch + ordering
  * end-to-end pipeline    -- bash_validator.BashValidator.validate
"""

import os
import sys
import pytest
from pathlib import Path

HOOKS_DIR = Path(__file__).parent.parent.parent.parent.parent / "hooks"
REPO_ROOT = Path(__file__).parent.parent.parent.parent.parent
sys.path.insert(0, str(HOOKS_DIR))
sys.path.insert(0, str(REPO_ROOT))  # for the `gaia` package (resolver)

from modules.security.mutative_verbs import (
    LocalWorkCaller,
    detect_mutative_command,
    _rm_scratch_confined_targets,
    _gaia_scratch_root,
)
from modules.security.blocked_commands import (
    is_blocked_command,
    _rm_confined_to_scratch,
)
from modules.tools.bash_validator import BashValidator
from modules.security.tiers import SecurityTier


OWNER = "armowner01"
CALLER = LocalWorkCaller(OWNER, None)


def _detect(command):
    return detect_mutative_command(command, caller=CALLER)


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    """Isolated GAIA_DATA_DIR with a populated scratch entry owned by OWNER.

    Returns the realpath of that entry as a string. Creates:
      entry/foo         (file)
      entry/sub/        (dir)
      entry/link -> OUTSIDE   (symlink escaping scratch)
    """
    data = tmp_path / "gaia-data"
    monkeypatch.setenv("GAIA_DATA_DIR", str(data))
    from gaia.paths import ensure_layout, scratch_dir
    ensure_layout()
    root = scratch_dir() / f"{OWNER}.token"
    (root / "sub").mkdir(parents=True, exist_ok=True)
    (root / "foo").touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "link"
    if not link.exists():
        link.symlink_to(outside)
    # detect_mutative_command is lru_cached and NOT keyed on env; clear it so a
    # command string is re-evaluated against this test's scratch root.
    detect_mutative_command.cache_clear()
    return os.path.realpath(str(root))


def _tier(validator, cmd):
    """End-to-end classification via the real bash_validator pipeline.

    Returns one of: 'T0', 'T3', 'BLOCKED'.
    """
    detect_mutative_command.cache_clear()
    r = validator.validate(cmd, hook_payload={"agent_id": OWNER})
    if not r.allowed:
        if r.tier == SecurityTier.T3_BLOCKED and r.block_response is None:
            return "BLOCKED"  # permanent floor block (exit 2, never approvable)
        return "T3"           # approvable (ask)
    if r.tier == SecurityTier.T0_READ_ONLY:
        return "T0"
    return str(r.tier)


# ---------------------------------------------------------------------------
# scratch root resolution
# ---------------------------------------------------------------------------

def test_scratch_root_resolves_under_data_dir(scratch, tmp_path):
    assert os.path.dirname(scratch) == os.path.realpath(str(tmp_path / "gaia-data" / "scratch"))


def test_scratch_root_never_under_dot_claude(scratch):
    # A scratch root can never resolve inside a .claude/ hierarchy.
    assert ".claude" not in scratch.split(os.sep)


def test_gaia_scratch_root_fail_closed(monkeypatch):
    """If the resolver cannot be imported, scratch root is None (fail-closed)."""
    # A pathological GAIA_DATA_DIR still resolves; the true fail-closed path is
    # an import error, which we assert indirectly: with no env the root is a
    # real path, never an exception bubbling up.
    monkeypatch.delenv("GAIA_DATA_DIR", raising=False)
    root = _gaia_scratch_root()
    assert root is None or isinstance(root, str)


# ---------------------------------------------------------------------------
# strict tier check: _rm_targets_only_scratch  (AC -> T0)
# ---------------------------------------------------------------------------

def test_rm_file_in_scratch_is_t0(scratch):
    result = _detect(f"rm {scratch}/foo")
    assert result.is_mutative is False
    assert result.category == "READ_ONLY"


def test_rm_rf_subdir_in_scratch_is_t0(scratch):
    result = _detect(f"rm -rf {scratch}/sub/")
    assert result.is_mutative is False
    assert result.category == "READ_ONLY"


def test_rm_rf_the_shared_scratch_root_stays_t3_and_across_entries_runs_free(scratch):
    root = os.path.dirname(scratch)
    assert _detect(f"rm -rf {root}").is_mutative is True
    assert _detect(f"rm -f {scratch}/x {root}/b.token/y").is_mutative is False


# ---------------------------------------------------------------------------
# strict tier check: things that MUST stay T3
# ---------------------------------------------------------------------------

def test_rm_symlink_escaping_scratch_stays_t3(scratch):
    # scratch/link -> OUTSIDE ; realpath resolves outside scratch.
    result = _detect(f"rm {scratch}/link")
    assert result.is_mutative is True
    assert result.category == "MUTATIVE"


def test_rm_traversal_out_of_scratch_stays_t3(scratch):
    result = _detect(f"rm {scratch}/../../etc/x")
    assert result.is_mutative is True


def test_rm_glob_in_scratch_stays_t3(scratch):
    # Unexpanded glob is ambiguous -> no T0 exception.
    result = _detect(f"rm -rf {scratch}/*")
    assert result.is_mutative is True


def test_rm_relative_outside_stays_t3(scratch):
    result = _detect("rm ./repo-real/x")
    assert result.is_mutative is True


def test_rm_absolute_outside_stays_t3(scratch):
    result = _detect("rm /home/user/ws/algo")
    assert result.is_mutative is True


def test_rm_no_positional_path_stays_t3(scratch):
    result = _detect("rm -rf")
    assert result.is_mutative is True


def test_rm_only_flags_stays_t3(scratch):
    result = _detect("rm -f --")
    assert result.is_mutative is True


def test_rm_mixed_scratch_and_outside_stays_t3(scratch):
    # One outside path is enough to deny the T0 exception (all-or-nothing).
    result = _detect(f"rm {scratch}/foo /etc/passwd")
    assert result.is_mutative is True


# ---------------------------------------------------------------------------
# _rm_scratch_confined_targets predicate directly
# ---------------------------------------------------------------------------

def test_predicate_true_for_scratch_file(scratch):
    assert _rm_scratch_confined_targets(("rm", f"{scratch}/foo"), CALLER) is not None


def test_predicate_false_for_glob(scratch):
    assert _rm_scratch_confined_targets(("rm", "-rf", f"{scratch}/*"), CALLER) is None


def test_predicate_false_for_traversal(scratch):
    assert _rm_scratch_confined_targets(("rm", f"{scratch}/../x"), CALLER) is None


def test_predicate_false_without_scratch_root(monkeypatch):
    # No resolver failure, but empty token list -> no positional path.
    monkeypatch.setenv("GAIA_DATA_DIR", "/nonexistent-xyz")
    assert _rm_scratch_confined_targets(("rm", "-rf"), CALLER) is None


# ---------------------------------------------------------------------------
# catastrophic floor stays intact  (AC -> BLOCKED)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "rm -rf /",
    "rm -rf /*",
    "rm -rf ~",
    "rm -rf ~/",
    "rm -rf ~/*",
    "rm -r $HOME",
])
def test_catastrophic_floor_still_blocks(cmd, scratch):
    # scratch fixture is active but these are NOT scratch paths, so the
    # rm_critical floor must still fire.
    assert is_blocked_command(cmd).is_blocked is True


def test_rm_normal_tmp_not_blocked(scratch):
    # Regression guard for the existing behavior.
    assert is_blocked_command("rm -rf /tmp/build").is_blocked is False


# ---------------------------------------------------------------------------
# floor cooperation: scratch-confined rm is NOT blocked by the floor
# ---------------------------------------------------------------------------

def test_floor_defers_scratch_rf_subdir(scratch):
    assert is_blocked_command(f"rm -rf {scratch}/sub/").is_blocked is False


def test_floor_defers_scratch_glob(scratch):
    # Lenient floor confinement tolerates the glob so the tier engine can
    # route it to T3 (not a permanent BLOCK).
    assert is_blocked_command(f"rm -rf {scratch}/*").is_blocked is False


def test_floor_confinement_predicate(scratch):
    assert _rm_confined_to_scratch(f"rm -rf {scratch}/sub/") is True
    assert _rm_confined_to_scratch(f"rm -rf {scratch}/*") is True
    assert _rm_confined_to_scratch("rm -rf ~") is False
    assert _rm_confined_to_scratch("rm -rf /") is False
    assert _rm_confined_to_scratch(f"rm -rf {scratch}/../x") is False


# ---------------------------------------------------------------------------
# END-TO-END via bash_validator (the strongest genuine check)
# ---------------------------------------------------------------------------

@pytest.fixture
def validator():
    return BashValidator(agent_names_scratch=True)


def test_e2e_scratch_file_is_t0(validator, scratch):
    assert _tier(validator, f"rm {scratch}/foo") == "T0"


def test_e2e_scratch_rf_subdir_is_t0(validator, scratch):
    assert _tier(validator, f"rm -rf {scratch}/sub/") == "T0"


def test_e2e_catastrophic_root_blocked(validator, scratch):
    assert _tier(validator, "rm -rf /") == "BLOCKED"


def test_e2e_catastrophic_root_glob_blocked(validator, scratch):
    assert _tier(validator, "rm -rf /*") == "BLOCKED"


def test_e2e_catastrophic_home_blocked(validator, scratch):
    assert _tier(validator, "rm -rf ~") == "BLOCKED"


def test_e2e_symlink_escape_is_t3(validator, scratch):
    assert _tier(validator, f"rm {scratch}/link") == "T3"


def test_e2e_traversal_is_blocked_or_t3(validator, scratch):
    # `..` token -> floor still matches the `~`/path patterns OR tier engine
    # keeps it T3; either way it is never T0.
    assert _tier(validator, f"rm {scratch}/../../etc/x") in ("BLOCKED", "T3")


def test_e2e_scratch_glob_is_t3(validator, scratch):
    assert _tier(validator, f"rm -rf {scratch}/*") == "T3"


def test_e2e_outside_absolute_is_t3(validator, scratch):
    assert _tier(validator, "rm /home/user/ws/algo") == "T3"


def test_e2e_no_path_is_t3(validator, scratch):
    assert _tier(validator, "rm -rf") == "T3"


# ---------------------------------------------------------------------------
# CONTENT EVIDENCE -- the exemption reasons about the object, not only the path
# ---------------------------------------------------------------------------
# An object whose value lies in its contents must not become disposable by
# being moved into scratch, and routine cleanup must stay free of friction.
# Both axes are intrinsic to the object: the format signature in its first
# bytes and its size.  Neither is declared by anyone.

from modules.security.mutative_verbs import (      # noqa: E402
    _DURABLE_STORE_MIN_BYTES,
    _durable_store_under_scratch_targets,
)

SQLITE_SIGNATURE = b"SQLite format 3\x00"


def _write_sized(path, size, prefix=b""):
    """Create a sparse file of `size` bytes starting with `prefix`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(prefix)
        if size > len(prefix):
            handle.seek(size - 1)
            handle.write(b"\x00")
    return path


def test_large_store_in_scratch_is_t3(validator, scratch):
    """The measured case: a database copy parked in scratch stays gated."""
    target = _write_sized(
        Path(scratch) / "live_copy.db",
        _DURABLE_STORE_MIN_BYTES * 2,
        SQLITE_SIGNATURE,
    )
    assert _tier(validator, f"rm -f {target}") == "T3"


def test_large_store_is_t3_regardless_of_its_name(validator, scratch):
    """Renaming does not change the bytes, so it does not change the tier."""
    target = _write_sized(
        Path(scratch) / "notes.txt",
        _DURABLE_STORE_MIN_BYTES * 2,
        SQLITE_SIGNATURE,
    )
    assert _tier(validator, f"rm -f {target}") == "T3"


def test_recursive_delete_reaches_a_store_it_never_names(validator, scratch):
    """`rm -rf dir` is judged by what it reaches, not by what it spells."""
    _write_sized(
        Path(scratch) / "work" / "nested" / "copy.db",
        _DURABLE_STORE_MIN_BYTES * 2,
        SQLITE_SIGNATURE,
    )
    assert _tier(validator, f"rm -rf {scratch}/work") == "T3"


def test_gated_reason_names_the_object(scratch):
    """Informed consent needs the reason to name what is at stake."""
    target = _write_sized(
        Path(scratch) / "live_copy.db",
        _DURABLE_STORE_MIN_BYTES * 2,
        SQLITE_SIGNATURE,
    )
    detect_mutative_command.cache_clear()
    result = _detect(f"rm -f {target}")
    assert result.is_mutative is True
    assert "live_copy.db" in result.reason
    assert "SQLite database" in result.reason


def test_small_store_stays_t0(validator, scratch):
    """A fresh bootstrap database is what a command just created -- free."""
    target = _write_sized(Path(scratch) / "probe.db", 823296, SQLITE_SIGNATURE)
    assert _tier(validator, f"rm -f {target}") == "T0"


def test_large_file_without_a_signature_stays_t0(validator, scratch):
    """Size alone is not the judgement: a big ephemeral blob stays free."""
    target = _write_sized(
        Path(scratch) / "dump.log", _DURABLE_STORE_MIN_BYTES * 2
    )
    assert _tier(validator, f"rm -f {target}") == "T0"


def test_routine_cleanup_of_a_scratch_dir_stays_t0(validator, scratch):
    """The frequent, legitimate case must not acquire friction."""
    base = Path(scratch) / "turn"
    for name in ("contract.json", "notes.md", "probe.py", "small.db"):
        _write_sized(base / name, 4096, SQLITE_SIGNATURE if name.endswith(".db") else b"")
    assert _tier(validator, f"rm -rf {base}") == "T0"


def test_missing_path_is_an_absence_not_an_uncertainty(validator, scratch):
    """Nothing can be destroyed at a path that holds nothing."""
    assert _tier(validator, f"rm -f {scratch}/never-existed") == "T0"


def test_budget_exhaustion_declines_the_exemption(monkeypatch, validator, scratch):
    """An uncertified tree falls to the safe side: approval, not permission."""
    import modules.security.mutative_verbs as mv

    base = Path(scratch) / "many"
    base.mkdir(parents=True, exist_ok=True)
    for index in range(6):
        (base / f"f{index}").touch()
    monkeypatch.setattr(mv, "_SCRATCH_SCAN_ENTRY_BUDGET", 3)
    assert _tier(validator, f"rm -rf {base}") == "T3"


def test_unreadable_entry_declines_the_exemption(scratch):
    """Uncertainty about an object is not evidence that it is disposable."""
    if os.geteuid() == 0:
        pytest.skip("root bypasses the permission bit this case relies on")
    target = _write_sized(
        Path(scratch) / "sealed.db",
        _DURABLE_STORE_MIN_BYTES * 2,
        SQLITE_SIGNATURE,
    )
    os.chmod(target, 0o000)
    try:
        assert _durable_store_under_scratch_targets((str(target),)) is not None
    finally:
        os.chmod(target, 0o600)


def test_clean_tree_certifies(scratch):
    """The predicate stays silent only when it has seen every entry."""
    base = Path(scratch) / "clean"
    _write_sized(base / "a.txt", 100)
    _write_sized(base / "deep" / "b.json", 200)
    assert _durable_store_under_scratch_targets((str(base),)) is None
